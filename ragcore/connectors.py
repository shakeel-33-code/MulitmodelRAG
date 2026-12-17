"""Read-only source contracts. Configuration is trusted operator input."""
from __future__ import annotations

import csv
from collections import Counter
from math import log1p
import io
import ipaddress
import json
import os
import re
import socket
import sqlite3
from abc import ABC, abstractmethod
from importlib.metadata import entry_points
from pathlib import Path
from time import monotonic

import httpx
from PIL import Image
from pypdf import PdfReader
from sqlalchemy import String, Table, MetaData, case, cast, create_engine, func, or_, select
from sqlalchemy.engine import make_url

MAX_BYTES = 8_000_000
MAX_ROWS = 1000
STOP = set("what the and for from show with are how this that about give me is of in a an to".split())


def terms(text):
    return set(re.findall(r"\w+", text.lower())) - STOP


def evidence(source, ref, text, modality="text", **extras):
    return {"source": source, "ref": ref, "text": str(text)[:4000],
            "modality": modality, **extras}


def serialized(row):
    return json.dumps(row, ensure_ascii=False, default=str)[:12000]


def rank(query, hits, limit):
    """Bounded candidate-local lexical relevance.

    Coverage dominates, then rare query terms and adjacent phrases help to
    distinguish near matches. References remain searchable but carry less weight
    than evidence content. A zero score still means no lexical overlap.
    """
    q = terms(query)
    if not hits:
        return []
    if not q:
        # Full bounded source scans (index publication) use an empty query.
        for hit in hits:
            hit["score"] = 0
        return sorted(hits, key=lambda h: (h["source"], h["ref"]))[:limit]
    ordered = [word for word in re.findall(r"\w+", query.lower()) if word not in STOP]
    pairs = set(zip(ordered, ordered[1:]))
    candidates = []
    frequency = Counter()
    for hit in hits:
        tokens = re.findall(r"\w+", hit["text"].lower())
        content = q.intersection(tokens)
        ref = q & terms(hit["ref"])
        frequency.update(content | ref)
        candidates.append((hit, tokens, content, ref))
    weights = {word: log1p((len(hits) - frequency[word] + 0.5) / (frequency[word] + 0.5)) for word in q}
    normalizer = sum(weights[word] for word in sorted(q)) or 1
    for hit, tokens, content, ref in candidates:
        coverage = content | ref
        adjacency = pairs.intersection(zip(tokens, tokens[1:]))
        # Secondary weights are less than one so an additional matching
        # query term always outweighs a tie-breaker.
        rarity = (sum(weights[word] for word in sorted(content))
                  + 0.25 * sum(weights[word] for word in sorted(ref - content))) / normalizer
        hit["score"] = (len(coverage) + 0.65 * rarity
                        + 0.25 * len(adjacency) / max(1, len(pairs))
                        + 0.05 * len(content) / len(q))
    return sorted(hits, key=lambda h: (-h["score"], h["source"], h["ref"]))[:limit]


class Connector(ABC):
    """Installed extensions implement this contract; extensions are trusted code."""
    def __init__(self, name, spec):
        self.name, self.spec = name, spec
        aliases = spec.get("search_aliases", {})
        if not isinstance(aliases, dict) or len(aliases) > 64 or any(
            not isinstance(word, str) or not 1 <= len(word.strip()) <= 128
            or not isinstance(expansion, str) or not 1 <= len(expansion.strip()) <= 128
            for word, expansion in aliases.items()
        ):
            raise ValueError("invalid connector search aliases")

    @abstractmethod
    def describe(self): ...

    @abstractmethod
    def search(self, query, limit): ...

    def close(self):
        pass


class SQLConnector(Connector):
    def __init__(self, name, spec):
        super().__init__(name, spec)
        self.tables = spec["tables"]
        self.schema = spec.get("schema")
        if not isinstance(self.tables, dict) or not self.tables or len(self.tables) > 32:
            raise ValueError("explicit table/column allowlist required")
        if any(not isinstance(v, list) or not v or len(v) > 64 for v in self.tables.values()):
            raise ValueError("invalid column allowlist")
        url = make_url(os.environ[spec["url_env"]])
        dialect = url.get_backend_name()
        if dialect == "sqlite":
            path = Path(url.database or "").resolve(strict=True)
            self.engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(
                path.as_uri() + "?mode=ro", uri=True, timeout=3, check_same_thread=False),
                pool_pre_ping=True)
        elif dialect in {"postgresql", "mysql"}:
            timeout_ms = spec.get("statement_timeout_ms", 10000)
            if type(timeout_ms) is not int or not 100 <= timeout_ms <= 30000:
                raise ValueError("statement_timeout_ms must be between 100 and 30000")
            if dialect == "postgresql":
                options = url.query.get("options", "")
                connect_args = {"connect_timeout": 5, "options": (
                    f"{options} -c default_transaction_read_only=on -c statement_timeout={timeout_ms} -c timezone=UTC"
                ).strip()}
            else:
                connect_args = {"connect_timeout": 5, "read_timeout": 35, "write_timeout": 5,
                                "init_command": f"SET SESSION transaction_read_only=1, max_execution_time={timeout_ms}"}
            self.engine = create_engine(url, pool_pre_ping=True, pool_size=3,
                                        max_overflow=2, pool_timeout=3, connect_args=connect_args)
        else:
            raise ValueError("unsupported dialect; install an extension")
        self.metadata = MetaData()
        try:
            self.reflected = {name: Table(name, self.metadata, schema=self.schema,
                                          autoload_with=self.engine) for name in self.tables}
            for name, cols in self.tables.items():
                if any(c not in self.reflected[name].c for c in cols):
                    raise ValueError("unknown allowlisted column")
        except Exception:
            self.engine.dispose()
            raise

    def close(self):
        self.engine.dispose()

    def describe(self):
        return {"kind": "sql", "tables": self.tables,
                "capabilities": ["search", "aggregate"], "coverage": "bounded search"}

    def search(self, query, limit):
        hits = []
        q = sorted(terms(query))[:12]
        if not q:
            return []
        with self.engine.connect() as connection:
            for name, table in self.reflected.items():
                columns = [table.c[c] for c in self.tables[name]]
                # SQLAlchemy binds search terms; no user-authored SQL is executed.
                predicates = [or_(*(cast(c, String).icontains(word, autoescape=True)
                                    for c in columns)) for word in q]
                # Apply coverage before truncation so early generic records
                # cannot crowd an exact match out of the candidate window.
                coverage = sum(case((predicate, 1), else_=0) for predicate in predicates)
                stmt = (select(*columns).where(or_(*predicates)).order_by(coverage.desc())
                        .limit(min(100, limit * 4)))
                for i, row in enumerate(connection.execute(stmt).mappings()):
                    hits.append(evidence(self.name, f"{name}:result:{i}",
                                         serialized(dict(row)), "record"))
        return rank(query, hits, limit)

    def aggregate(self, table, operation, column, group_by):
        if table not in self.reflected or operation not in {"count", "sum", "avg", "min", "max"}:
            raise ValueError("invalid operation")
        allowed = self.tables[table]
        if any(c is not None and c not in allowed for c in (column, group_by)):
            raise ValueError("column not allowed")
        if column is None and operation != "count":
            raise ValueError("column required")
        t = self.reflected[table]
        expr = (func.count() if column is None else getattr(func, operation)(t.c[column])).label("value")
        stmt = select(expr).select_from(t)
        if group_by:
            g = t.c[group_by]
            stmt = select(g.label("group"), expr).select_from(t).group_by(g).order_by(g).limit(101)
        with self.engine.connect() as c:
            rows = [dict(r) for r in c.execute(stmt).mappings()]
        return {"rows": rows[:100], "truncated": len(rows) > 100}


class FileConnector(Connector):
    EXT = {".txt", ".md", ".pdf", ".csv", ".json", ".png", ".jpg", ".jpeg", ".webp"}

    def __init__(self, name, spec):
        super().__init__(name, spec)
        self.root = Path(spec["root"]).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("directory required")

    def describe(self):
        return {"kind": "files", "capabilities": ["documents", "records", "image_metadata"],
                "coverage": "bounded scan"}

    def resolve(self, ref):
        p = (self.root / ref).resolve(strict=True)
        if not p.is_relative_to(self.root) or not p.is_file() or p.stat().st_size > MAX_BYTES:
            raise ValueError("invalid file")
        return p

    def image(self, ref):
        p = self.resolve(ref)
        if p.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise ValueError("not an image")
        with Image.open(p) as im:
            if im.width * im.height > 25_000_000:
                raise ValueError("image too large")
            im.verify()
        return p

    def image_bytes(self, ref):
        with Image.open(self.image(ref)) as im:
            im.thumbnail((1024, 1024))
            b = io.BytesIO()
            im.convert("RGB").save(b, format="JPEG", quality=80)
            return b.getvalue()

    def search(self, query, limit):
        hits = []
        for i, p in enumerate(self.root.rglob("*")):
            if i >= 1000 or len(hits) >= 3000:
                break
            if p.is_symlink() or not p.is_file() or p.suffix.lower() not in self.EXT:
                continue
            # An image caption sidecar is metadata for its image, not a
            # second document competing against the actual image evidence.
            if p.name.endswith(".caption.txt"):
                image_path = p.with_name(p.name[:-len(".caption.txt")])
                if (image_path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
                        and image_path.is_file() and not image_path.is_symlink()):
                    continue
            ref = str(p.relative_to(self.root))
            try:
                p = self.resolve(ref)
                ext = p.suffix.lower()
                modality = "document"
                extra = {}
                if ext == ".pdf":
                    pages = [(page.extract_text() or "")[:20000] for page in PdfReader(p).pages[:30]]
                elif ext in {".png", ".jpg", ".jpeg", ".webp"}:
                    with Image.open(self.image(ref)) as im:
                        caption = f"{ref} image {im.width}x{im.height}"
                    sidecar = p.with_suffix(p.suffix + ".caption.txt")
                    if sidecar.is_file():
                        caption += " " + self.resolve(str(sidecar.relative_to(self.root))).read_text(
                            encoding="utf-8", errors="replace")[:4000]
                    pages, modality, extra = [caption], "image_metadata", {"image_ref": ref}
                elif ext == ".csv":
                    with p.open(encoding="utf-8", newline="") as f:
                        pages = [serialized(row) for _, row in zip(range(MAX_ROWS), csv.DictReader(f))]
                    modality = "record"
                elif ext == ".json":
                    obj = json.loads(p.read_text(encoding="utf-8"))
                    pages = [serialized(v) for v in (obj[:MAX_ROWS] if isinstance(obj, list) else [obj])]
                    modality = "record"
                else:
                    pages = [p.read_text(encoding="utf-8", errors="replace")[:250000]]
                for page, txt in enumerate(pages, 1):
                    for offset in range(0, len(txt), 1200):
                        hits.append(evidence(self.name, f"{ref}#part={page}:{offset}",
                                             txt[offset:offset+1450], modality, **extra))
                        if len(hits) >= 3000:
                            break
                    if len(hits) >= 3000:
                        break
            except (ValueError, OSError, RuntimeError):
                # Malformed documents fail this source explicitly rather than claim full coverage.
                raise ValueError("file retrieval failed") from None
        return rank(query, hits, limit)


class APIConnector(Connector):
    def __init__(self, name, spec):
        super().__init__(name, spec)
        self.url = spec["url"]
        self.http_url = httpx.URL(self.url)
        url = self.http_url
        if (url.scheme != "https" or not url.host or url.userinfo or url.fragment
                or url.host not in spec.get("allowed_hosts", [])):
            raise ValueError("operator-approved HTTPS host required")

    def describe(self):
        return {"kind": "http_json", "capabilities": ["records"],
                "coverage": "single bounded response"}

    def search(self, query, limit):
        hostname = self.http_url.raw_host.decode("ascii")
        addresses = public_addresses(hostname, self.http_url.port or 443)
        headers = {"Accept": "application/json", "Host": self.http_url.netloc.decode("ascii")}
        if self.spec.get("token_env"):
            headers["Authorization"] = "Bearer " + os.environ[self.spec["token_env"]]
        with httpx.Client(timeout=5, follow_redirects=False, trust_env=False) as client:
            for address in addresses[:3]:
                try:
                    data = self._fetch(client, self.http_url.copy_with(host=address), hostname, headers)
                    break
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    continue
            else:
                raise ValueError("approved API host unavailable")
        obj = json.loads(data)
        for key in self.spec.get("records_path", []):
            obj = obj[key]
        if not isinstance(obj, list):
            raise ValueError("JSON array required")
        return rank(query, [evidence(self.name, str(i), serialized(row), "record")
                            for i, row in enumerate(obj[:MAX_ROWS])], limit)

    @staticmethod
    def _fetch(client, target, hostname, headers):
        deadline = monotonic() + 10
        with client.stream("GET", target, headers=headers, extensions={"sni_hostname": hostname}) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes():
                if monotonic() > deadline:
                    raise ValueError("response timed out")
                if len(data) + len(chunk) > MAX_BYTES:
                    raise ValueError("response too large")
                data.extend(chunk)
        return data


def public_addresses(hostname, port):
    addresses = {}
    for _, _, _, _, sockaddr in socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM):
        address = ipaddress.ip_address(sockaddr[0])
        if isinstance(address, ipaddress.IPv6Address):
            if address.sixtofour or address.teredo or address.is_site_local or address.scope_id:
                raise ValueError("unsupported API destination address")
            address = address.ipv4_mapped or address
        if not address.is_global or address.is_multicast or address.is_reserved:
            raise ValueError("public API destination required")
        addresses[str(address)] = None
    if not addresses:
        raise ValueError("API host has no usable address")
    return list(addresses)


def build_sources(config):
    registry = {"sql": SQLConnector, "files": FileConnector, "http_json": APIConnector}
    permitted = set(config.get("extensions", []))
    for ep in entry_points(group="multimodelrag.connectors"):
        if ep.name in permitted and ep.name not in registry:
            cls = ep.load()
            if not issubclass(cls, Connector):
                raise ValueError("invalid connector extension")
            registry[ep.name] = cls
    sources = {}
    try:
        for name, spec in config.get("sources", {}).items():
            if len(sources) >= 64 or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name):
                raise ValueError("invalid source identifier or limit exceeded")
            sources[name] = registry[spec["kind"]](name, spec)
        return sources
    except Exception:
        for source in sources.values():
            source.close()
        raise
