"""Bounded, tenant-scoped retrieval service."""
from __future__ import annotations

import hmac
import json
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import ExitStack, asynccontextmanager, contextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
from pydantic import BaseModel, Field
from .connectors import build_sources, SQLConnector, FileConnector
from .models import rerank, synthesize
from .http import RequestEnvelope
from .ingestion_api import register_ingestion
from .ingestion_jobs import IngestionQueue
from .state import StateStore
from .telemetry import trace_provider
from .embedding_cache import cache_from_environment
from .vector_index import index_from_environment
from .platform_api import register
from .reranking import LocalReranker
from .enterprise.api import register_enterprise
from .enterprise.traces import TraceStore
from .enterprise.visual import CLIP
from .enterprise.tenant import validate as validate_tenants, may_reload, tenant
from .enterprise.ops_api import register_ops
from .runtime import scoped, revision
from .control_api import register_control
from .model_usage import configuration, register_usage
from .runtime import submit_with_policy
from fastapi.staticfiles import StaticFiles

log = logging.getLogger("ragcore")


class Chat(BaseModel):
    question: str = Field(min_length=2, max_length=4000)
    sources: list[str] | None = Field(default=None, max_length=16)
    limit: int = Field(default=8, ge=1, le=20)


class Analytics(BaseModel):
    source: str
    table: str
    operation: Literal["count", "sum", "avg", "min", "max"]
    column: str | None = None
    group_by: str | None = None


class Snapshot:
    def __init__(self, config):
        validate_tenants(config)
        self.config = config
        self.users = {}
        tokens = set()
        for name, user in config["users"].items():
            token = os.environ[user["token_env"]]
            if len(token) < 24 or token in tokens:
                raise ValueError("unique API tokens of at least 24 characters required")
            tokens.add(token)
            if not set(user["sources"]) <= set(config.get("sources", {})):
                raise ValueError("unknown source grant")
            self.users[name] = (token, frozenset(user["sources"]), bool(user.get("admin")))
        if not self.users:
            raise ValueError("at least one user required")
        self.sources = build_sources(config)
        self.refs = 0
        self.retired = False

    def close(self):
        for source in self.sources.values():
            try:
                source.close()
            except Exception:
                log.warning("connector close failed")


class Registry:
    """Atomic reload with reference-counted retirement of old connection pools."""
    def __init__(self, config):
        self.lock = threading.Lock()
        self.current = Snapshot(config)

    def acquire(self, snapshot=None):
        with self.lock:
            snap = snapshot or self.current
            snap.refs += 1
            return snap

    def release(self, snap):
        with self.lock:
            snap.refs -= 1
            close = snap.retired and snap.refs == 0
        if close:
            snap.close()

    @contextmanager
    def lease(self):
        snap = self.acquire()
        try:
            yield snap
        finally:
            self.release(snap)

    def swap(self, replacement):
        with self.lock:
            old = self.current
            self.current = replacement
            old.retired = True
            close = old.refs == 0
        if close:
            old.close()


def create_app(config=None):
    def read_config():
        return config if config is not None else json.loads(Path(os.environ["RAG_CONFIG"]).read_text())

    @asynccontextmanager
    async def lifespan(app):
        state = app.state
        with ExitStack() as resources:
            state_url = os.getenv("RAG_STATE_URL")
            state.store = StateStore(state_url) if state_url else None
            if state.store is not None:
                resources.callback(state.store.close)
            state.model_prices, state.provider_slots = configuration()
            state.telemetry = trace_provider()
            if state.telemetry is not None:
                resources.callback(state.telemetry.shutdown)
            state.registry = Registry(read_config())
            resources.callback(lambda: state.registry.current.close())
            state.cache = cache_from_environment()
            if state.cache is not None:
                resources.callback(state.cache.close)
            state.index = index_from_environment(state.store, state.cache)
            resources.callback(state.index.close)
            state.jobs = IngestionQueue(state.store, state.index.namespace) if os.getenv("RAG_QDRANT_URL") else None
            state.pool = ThreadPoolExecutor(max_workers=8)
            resources.callback(state.pool.shutdown, wait=True, cancel_futures=True)
            state.slots = threading.BoundedSemaphore(8)
            state.requests = threading.BoundedSemaphore(8)
            state.reload = threading.Lock()
            state.index_lock = threading.Lock()
            state.traces = TraceStore(store=state.store)
            state.clip = CLIP()
            reranker_model = os.getenv("RAG_LOCAL_RERANK_MODEL")
            state.reranker = LocalReranker(reranker_model) if reranker_model else None
            state.schema_lock = threading.Lock()
            state.schema_digests = {}
            state.ready = True
            try:
                yield
            finally:
                state.ready = False

    app = FastAPI(title="MultiModelRAG", version="0.7.0", lifespan=lifespan)
    app.add_middleware(RequestEnvelope)

    def principal(request: Request, authorization: str = Header(default="")):
        with request.app.state.registry.lease() as snap:
            match = None
            for name, (token, grants, admin) in snap.users.items():
                if hmac.compare_digest(authorization.encode(), ("Bearer " + token).encode()):
                    match = (name, grants, admin)
            if match is None:
                raise HTTPException(401, "Unauthorized")
            request.state.actor = match[0]
            request.state.tenant = tenant(snap.config["users"][match[0]])
            yield snap, match

    def authorized(auth, name):
        snap, (_, grants, _) = auth
        if name not in grants:
            raise HTTPException(404, "Source not found")
        return snap.sources[name]

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/ready")
    def readiness(request: Request):
        state = request.app.state
        if not getattr(state, "ready", False):
            return JSONResponse({"status": "unavailable"}, status_code=503)
        if state.store is not None:
            try:
                state.store.ping()
            except Exception:
                return JSONResponse({"status": "unavailable", "state": "unavailable"}, status_code=503)
        probe = getattr(state.index, "ping", None)
        if probe is not None:
            try:
                probe()
            except Exception:
                return {"status": "degraded", "vector_index": "unavailable"}
        if state.cache is not None:
            try:
                state.cache.ping()
            except Exception:
                return {"status": "degraded", "embedding_cache": "unavailable"}
        return {"status": "ready"}

    @app.get("/sources")
    def sources(auth=Depends(principal)):
        snap, (_, grants, _) = auth
        return {n: snap.sources[n].describe() for n in sorted(grants)}

    @app.post("/admin/reload")
    def reload(request: Request, auth=Depends(principal)):
        if not auth[1][2] or not may_reload(auth[0].config, auth[1][0]):
            raise HTTPException(403, "Administrator required")
        if not request.app.state.reload.acquire(blocking=False):
            raise HTTPException(409, "Reload already in progress")
        try:
            replacement = Snapshot(read_config())
            request.app.state.registry.swap(replacement)
            return {"status": "reloaded", "sources": len(replacement.sources)}
        except Exception:
            log.warning("configuration reload rejected")
            raise HTTPException(400, "Invalid configuration; previous registry retained") from None
        finally:
            request.app.state.reload.release()

    @app.post("/chat")
    @scoped
    def chat(body: Chat, request: Request, auth=Depends(principal)):
        state = request.app.state
        if not state.requests.acquire(blocking=False):
            raise HTTPException(429, "Service busy")
        try:
            snap, (_, grants, _) = auth
            names = list(dict.fromkeys(body.sources if body.sources is not None else sorted(grants)))
            if len(names) > 16:
                raise HTTPException(400, "Select at most 16 sources")
            for name in names:
                authorized(auth, name)
            futures, errors, hits = {}, [], []
            for name in names:
                if not state.slots.acquire(blocking=False):
                    errors.append({"source": name, "status": "busy"})
                    continue
                state.registry.acquire(snap)
                try:
                    f = submit_with_policy(state.pool, snap.sources[name].search, body.question, min(60, body.limit*3))
                except Exception:
                    state.registry.release(snap)
                    state.slots.release()
                    raise
                def finished(_):
                    state.registry.release(snap)
                    state.slots.release()
                f.add_done_callback(finished)
                futures[f] = name
            done, pending = wait(futures, timeout=8)
            for f in done:
                try:
                    hits.extend(f.result())
                except Exception:
                    errors.append({"source": futures[f], "status": "error"})
            for f in pending:
                f.cancel()
                errors.append({"source": futures[f], "status": "timeout"})
            hits.sort(key=lambda h: (-h.get("score", 0), h["source"], h["ref"]))
            hits = hits[:80]
            retrieval = "lexical"
            if hits and os.getenv("RAG_EMBED_URL") and all(
                    snap.sources[h["source"]].spec.get("allow_model_egress", False) for h in hits):
                try:
                    hits = rerank(body.question, hits, snap.sources)
                    retrieval = "embedding_rerank"
                except Exception:
                    errors.append({"source": "embedding", "status": "fallback"})
            else:
                hits = [h for h in hits if h.get("score", 0) > 0]
            if retrieval == "lexical":
                hits = [h for h in hits if h.get("score", 0) > 0]
            hits = hits[:body.limit]
            for i, hit in enumerate(hits, 1):
                hit["id"] = f"E{i}"
            answer, mode, warning = synthesize(body.question, hits, snap.sources)
            if warning:
                errors.append({"source": "model", "status": warning})
            return {"request_id": request.state.request_id, "answer": answer, "mode": mode,
                    "evidence": hits, "retrieval": retrieval, "partial": bool(errors), "policy_revision": revision(),
                    "errors": errors, "coverage": "bounded retrieval; not exhaustive"}
        finally:
            state.requests.release()

    @app.post("/analytics")
    def analytics(body: Analytics, request: Request, auth=Depends(principal)):
        source = authorized(auth, body.source)
        if not isinstance(source, SQLConnector):
            raise HTTPException(400, "SQL source required")
        slots = request.app.state.slots
        if not slots.acquire(blocking=False):
            raise HTTPException(429, "Service busy")
        try:
            return {"source": body.source, **source.aggregate(
                body.table, body.operation, body.column, body.group_by)}
        except ValueError:
            raise HTTPException(400, "Invalid analytical operation") from None
        except Exception:
            raise HTTPException(502, "Source operation failed") from None
        finally:
            slots.release()

    @app.get("/images/{source}")
    def image(source: str, ref: str, auth=Depends(principal)):
        src = authorized(auth, source)
        if not isinstance(src, FileConnector):
            raise HTTPException(404, "Image not found")
        try:
            return FileResponse(src.image(ref))
        except (ValueError, OSError):
            raise HTTPException(404, "Image not found") from None

    root = Path(__file__).with_name("workspace")
    app.mount("/workspace-assets", StaticFiles(directory=root), name="workspace-assets")

    @app.get("/", response_class=HTMLResponse)
    def ui():
        return HTMLResponse((root / "index.html").read_text(encoding="utf-8"), headers={
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        })

    @app.get("/classic", response_class=HTMLResponse)
    def classic_ui():
        return Path(__file__).with_name("index.html").read_text(encoding="utf-8")

    register(app, principal, authorized)
    register_enterprise(app, principal, authorized, Snapshot, config is None)
    register_ops(app, principal, authorized)
    register_ingestion(app, principal, authorized)
    register_control(app, principal)
    register_usage(app, principal)
    return app


app = create_app()
