"""Qdrant generations with atomic visibility via application state."""

import hashlib
import logging
import os
import time
from uuid import UUID, uuid4

import httpx

from .enterprise.governance import embedding_text
from .vector_index import BATCH, MAX_ITEMS, cached_embeddings, fingerprint, index_items, require_embeddings, unit

log = logging.getLogger("uvicorn.error.ragcore.qdrant")


class QdrantIndex:
    def __init__(self, store, url, key=None, cache=None):
        target = httpx.URL(url)
        if target.scheme not in {"http", "https"} or not target.host or target.userinfo or target.query or target.fragment:
            raise ValueError("RAG_QDRANT_URL must be an HTTP(S) base URL")
        configured_namespace = os.getenv("RAG_STORAGE_NAMESPACE", "multimodelrag")
        self.namespace = hashlib.sha256(configured_namespace.encode()).hexdigest()[:16]
        self.store = store
        self.cache = cache
        headers = {"api-key": key} if key else {}
        self.http = httpx.Client(base_url=target, headers=headers, trust_env=False, follow_redirects=False, timeout=3)

    def close(self):
        self.http.close()

    def ping(self):
        self.http.get("readyz").raise_for_status()

    def scope_for(self, source):
        return hashlib.sha256(f"{self.namespace}:{fingerprint(source)}".encode()).hexdigest()

    def _request(self, method, path, *, missing_ok=False, **kwargs):
        response = self.http.request(method, path, **kwargs)
        if response.status_code == 404 and missing_ok:
            return None
        response.raise_for_status()
        body = response.json()
        if body["status"] != "ok":
            raise RuntimeError("Qdrant did not confirm the operation")
        return body["result"]

    def _delete(self, name):
        self._request("DELETE", f"collections/{name}", missing_ok=True)

    def prune(self):
        for name in self.store.due_collections(self.namespace):
            self._delete(name)
            self.store.forget_collection(name)

    def status(self, source):
        return self._status(self.scope_for(source))

    def _status(self, scope):
        row = self.store.vector_manifest(scope)
        if row is None or row["built_at"] is None:
            return {"indexed": False, "built_at": None, "items": 0, "dimension": None}
        return {"indexed": True, "built_at": row["built_at"], "items": row["items"], "dimension": row["dimension"]}

    def publish(self, source, hits, guard=None, complete=None):
        require_embeddings(source)
        scope = self.scope_for(source)
        items = index_items(source, hits)
        return self._publish(scope, items, lambda texts: cached_embeddings(scope, texts, self.cache),
                             len(hits) >= MAX_ITEMS, guard, complete)

    def _publish(self, scope, items, generate, bounded, guard=None, complete=None):
        prior = self.store.vector_manifest(scope)
        ids = {key: str(UUID(hex=key[:32])) for key in items}
        previous = {}
        if prior and prior["collection"]:
            values = list(ids.values())
            for offset in range(0, len(values), BATCH):
                matches = self._request("POST", f"collections/{prior['collection']}/points", missing_ok=True, json={
                    "ids": values[offset:offset + BATCH], "with_vector": True, "with_payload": False,
                })
                previous.update({point["id"]: unit(point["vector"]) for point in (matches or [])})

        new = [key for key, ident in ids.items() if ident not in previous]
        vectors = {key: previous[ident] for key, ident in ids.items() if ident in previous}
        for offset in range(0, len(new), BATCH):
            batch = new[offset:offset + BATCH]
            vectors.update(zip(batch, generate([items[key][1] for key in batch])))
        dimensions = {len(vector) for vector in vectors.values()}
        if len(dimensions) > 1:
            raise ValueError("embedding dimensions changed; clear index before rebuilding")
        dimension = next(iter(dimensions), 0)
        revision = uuid4().hex
        name = f"rag_{self.namespace}_{revision}" if items else None
        if name:
            try:
                self._request("PUT", f"collections/{name}", json={"vectors": {"size": dimension, "distance": "Cosine"}})
                keys = list(items)
                for offset in range(0, len(keys), BATCH):
                    points = [{"id": ids[key], "vector": vectors[key], "payload": items[key][0]}
                              for key in keys[offset:offset + BATCH]]
                    self._request("PUT", f"collections/{name}/points", params={"wait": "true"}, json={"points": points})
            except Exception:
                self._discard(name)
                raise

        # If the database response is lost, leave the collection intact. It may already be visible.
        result = {"items": len(items), "embedded": len(new), "reused": len(items) - len(new), "bounded": bounded}
        published = self.store.publish_vectors(scope, self.namespace, prior, {
            "revision": revision, "collection": name, "built_at": time.time(), "items": len(items),
            "dimension": dimension,
        }, guard=guard, finish=(lambda connection: complete(connection, result)) if complete is not None else None)
        if not published:
            self._discard(name)
            raise ValueError("index changed during publication; retry the operation")
        return result

    def _discard(self, name):
        if name:
            try:
                self._delete(name)
            except Exception:
                log.warning("could not remove an unpublished Qdrant collection")

    def purge(self, source):
        scope = self.scope_for(source)
        prior = self.store.vector_manifest(scope)
        if prior and prior["built_at"] is None:
            return
        if not self.store.publish_vectors(scope, self.namespace, prior, {
            "revision": uuid4().hex, "collection": None, "built_at": None, "items": 0, "dimension": None,
        }):
            raise ValueError("index changed during purge; retry the operation")

    def search(self, source, question, limit, modality=None):
        require_embeddings(source)
        scope = self.scope_for(source)
        return self._search(source, scope, lambda: cached_embeddings(scope, [embedding_text(question, [source])], self.cache)[0],
                            limit, float(source.spec.get("semantic_min_score", 0.2)), modality)

    def _search(self, source, scope, generate, limit, threshold, modality=None):
        row = self.store.vector_manifest(scope)
        if row is None or row["built_at"] is None:
            raise ValueError("index not built")
        if time.time() - row["built_at"] > int(source.spec.get("index_max_age_seconds", 86400)):
            raise ValueError("index stale; refresh required")
        if not row["collection"]:
            return []
        query = generate()
        if len(query) != row["dimension"]:
            raise ValueError("embedding dimension mismatch")
        body = {"query": query, "limit": limit, "with_payload": True, "score_threshold": threshold}
        if modality:
            body["filter"] = {"must": [{"key": "modality", "match": {"value": modality}}]}
        result = self._request("POST", f"collections/{row['collection']}/points/query", json=body)
        hits = [{**point["payload"], "score": point["score"], "index_built_at": row["built_at"]}
                for point in result["points"]]
        if any(hit["source"] != source.name for hit in hits):
            raise ValueError("index returned evidence from a different source")
        return sorted(hits, key=lambda hit: (-hit["score"], hit["ref"]))

    def _visual_scope(self, source):
        return hashlib.sha256(f"{self.scope_for(source)}:clip-vit-b-32-v1".encode()).hexdigest()

    def visual_status(self, source):
        return self._status(self._visual_scope(source))

    def publish_visual(self, source, items, encoder, bounded):
        return self._publish(self._visual_scope(source), items, lambda images: [encoder.image(data) for data in images], bounded)

    def search_visual(self, source, encoder, query, limit, reference=None):
        def vector():
            return encoder.image(source.image_bytes(reference)) if reference else encoder.query(query)
        return self._search(source, self._visual_scope(source), vector, limit,
                            float(source.spec.get("visual_min_score", 0.15)))
