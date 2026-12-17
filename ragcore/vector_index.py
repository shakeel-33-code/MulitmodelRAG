"""Persistent, source-scoped dense index; atomic publication and bounded exact cosine."""
from __future__ import annotations
import hashlib
import json
import math
import os
import sqlite3
import threading
import time
from . import models
from .enterprise.governance import embedding_text

MAX_ITEMS = 1000
BATCH = 32
EMBEDDING_POLICY_VERSION = 2

def fingerprint(source):
    # Include credential identity without storing credential text.
    settings = source.spec
    credentials = {k: hashlib.sha256(os.environ.get(v,"").encode()).hexdigest()
                   for k,v in settings.items() if k.endswith("_env") and isinstance(v,str)}
    payload = [source.name, settings, credentials, os.getenv("RAG_EMBED_URL"), os.getenv("RAG_EMBED_MODEL")]
    if settings.get("mask_model_pii"):
        payload.append(EMBEDDING_POLICY_VERSION)
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()

def unit(vector):
    if not isinstance(vector, list) or not 0 < len(vector) <= 4096:
        raise ValueError("invalid vector dimension")
    if any(not isinstance(x, (int,float)) or not math.isfinite(x) for x in vector):
        raise ValueError("invalid embedding")
    norm = math.sqrt(sum(x*x for x in vector))
    if not norm:
        raise ValueError("zero embedding")
    return [x/norm for x in vector]

def embed(texts):
    result = models.call_model("RAG_EMBED_URL","RAG_EMBED_MODEL","RAG_EMBED_KEY",{"input":texts})
    entries = sorted(result["data"], key=lambda x:x["index"])
    if [e["index"] for e in entries] != list(range(len(texts))):
        raise ValueError("invalid embedding response")
    vectors = [unit(e["embedding"]) for e in entries]
    if len({len(v) for v in vectors}) != 1:
        raise ValueError("inconsistent dimensions")
    return vectors

class DenseIndex:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=5)
        with self.db:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("CREATE TABLE IF NOT EXISTS generations (scope TEXT PRIMARY KEY, built REAL NOT NULL, items INTEGER NOT NULL, dim INTEGER NOT NULL)")
            self.db.execute("CREATE TABLE IF NOT EXISTS vectors (scope TEXT NOT NULL, item TEXT NOT NULL, payload TEXT NOT NULL, vector TEXT NOT NULL, PRIMARY KEY(scope,item))")

    def close(self):
        with self.lock:
            self.db.close()

    def status(self, source):
        scope = fingerprint(source)
        with self.lock:
            row = self.db.execute("SELECT built,items,dim FROM generations WHERE scope=?", (scope,)).fetchone()
        return {"indexed":bool(row), "built_at":row[0] if row else None,
                "items":row[1] if row else 0, "dimension":row[2] if row else None}

    def publish(self, source, hits):
        if not source.spec.get("allow_model_egress",False) or not os.getenv("RAG_EMBED_URL"):
            raise ValueError("embedding provider and source egress opt-in required")
        scope = fingerprint(source)
        unique = {}
        for hit in hits[:MAX_ITEMS]:
            safe = {k:hit[k] for k in ("source","ref","text","modality","image_ref") if k in hit}
            if safe["source"] != source.name:
                raise ValueError("source identity mismatch")
            payload = json.dumps(safe, ensure_ascii=False, sort_keys=True)
            key = hashlib.sha256(payload.encode()).hexdigest()
            unique[key] = (payload, embedding_text(safe["text"], [source])[:4000])
        with self.lock:
            cached = {key:json.loads(vector) for key,vector in self.db.execute(
                "SELECT item,vector FROM vectors WHERE scope=?", (scope,))}
        new = [(k,v) for k,v in unique.items() if k not in cached]
        for offset in range(0,len(new),BATCH):
            batch = new[offset:offset+BATCH]
            vectors = embed([v[1] for _,v in batch])
            cached.update((k,vec) for (k,_),vec in zip(batch,vectors))
        dims = {len(cached[k]) for k in unique}
        if len(dims)>1:
            raise ValueError("embedding dimensions changed; clear index before rebuilding")
        rows = [(scope,k,payload,json.dumps(cached[k])) for k,(payload,_) in unique.items()]
        with self.lock, self.db:
            self.db.execute("DELETE FROM vectors WHERE scope=?", (scope,))
            self.db.executemany("INSERT INTO vectors VALUES (?,?,?,?)",rows)
            self.db.execute("INSERT OR REPLACE INTO generations VALUES (?,?,?,?)",
                            (scope,time.time(),len(rows),next(iter(dims),0)))
        return {"items":len(rows),"embedded":len(new),"reused":len(rows)-len(new),
                "bounded":len(hits)>=MAX_ITEMS}

    def purge(self, source):
        scope = fingerprint(source)
        with self.lock, self.db:
            self.db.execute("DELETE FROM vectors WHERE scope=?", (scope,))
            self.db.execute("DELETE FROM generations WHERE scope=?", (scope,))

    def search(self, source, question, limit, modality=None):
        if not source.spec.get("allow_model_egress",False) or not os.getenv("RAG_EMBED_URL"):
            raise ValueError("embedding provider and source egress opt-in required")
        scope = fingerprint(source)
        with self.lock:
            generation = self.db.execute("SELECT built,dim FROM generations WHERE scope=?", (scope,)).fetchone()
            if not generation:
                raise ValueError("index not built")
            if time.time()-generation[0] > int(source.spec.get("index_max_age_seconds",86400)):
                raise ValueError("index stale; refresh required")
            rows = self.db.execute("SELECT payload,vector FROM vectors WHERE scope=?", (scope,)).fetchall()
        if not rows:
            return []
        q = embed([embedding_text(question, [source])])[0]
        if len(q)!=generation[1]:
            raise ValueError("embedding dimension mismatch")
        hits=[]
        for payload, vector in rows:
            h=json.loads(payload)
            if modality and h.get("modality")!=modality:
                continue
            score=sum(a*b for a,b in zip(q,json.loads(vector)))
            if score >= float(source.spec.get("semantic_min_score",0.2)):
                h["score"]=score
                h["index_built_at"]=generation[0]
                hits.append(h)
        return sorted(hits,key=lambda h:(-h["score"],h["ref"]))[:limit]
