"""Optional TTL cache for vectors. Redis loss leaves embedding inference available."""

import hashlib
import json
import os
from time import monotonic

import redis
from redis.backoff import NoBackoff
from redis.retry import Retry


class EmbeddingCache:
    def __init__(self, url, ttl=3600):
        if not 10 <= ttl <= 86400:
            raise ValueError("RAG_EMBED_CACHE_TTL must be between 10 and 86400 seconds")
        self.ttl = ttl
        self.namespace = hashlib.sha256(os.getenv("RAG_STORAGE_NAMESPACE", "multimodelrag").encode()).hexdigest()[:16]
        self.client = redis.Redis.from_url(
            url, socket_timeout=0.25, socket_connect_timeout=0.25, max_connections=16,
            retry=Retry(NoBackoff(), 0),
        )
        self.retry_after = 0.0

    def close(self):
        self.client.close()

    def ping(self):
        self.client.ping()

    def _keys(self, scope, texts):
        identity = hashlib.sha256(os.getenv("RAG_EMBED_KEY", "").encode()).hexdigest()
        return [f"rag:{self.namespace}:vector:v1:{scope}:{identity}:{hashlib.sha256(text.encode()).hexdigest()}"
                for text in texts]

    def get(self, scope, texts):
        empty = [None] * len(texts)
        if monotonic() < self.retry_after:
            return empty
        try:
            values = self.client.mget(self._keys(scope, texts))
        except redis.RedisError:
            self.retry_after = monotonic() + 2
            return empty
        for position, value in enumerate(values):
            if value is None or len(value) > 160000:
                continue
            try:
                empty[position] = json.loads(value)
            except (ValueError, UnicodeError):
                continue
        return empty

    def put(self, scope, texts, vectors):
        if monotonic() < self.retry_after:
            return
        try:
            with self.client.pipeline(transaction=False) as batch:
                for key, vector in zip(self._keys(scope, texts), vectors):
                    batch.set(key, json.dumps(vector, separators=(",", ":")), ex=self.ttl)
                batch.execute()
        except redis.RedisError:
            self.retry_after = monotonic() + 2


def cache_from_environment():
    url = os.getenv("RAG_REDIS_URL")
    return EmbeddingCache(url, int(os.getenv("RAG_EMBED_CACHE_TTL", "3600"))) if url else None
