"""Real Qdrant, Redis, PostgreSQL and pretrained embedding qualification."""

import hashlib
import os
from uuid import uuid4

import httpx
import redis
from fastapi.testclient import TestClient

from ragcore.app import create_app


def test_live_vector_publication_and_cache(tmp_path, monkeypatch):
    postgres_url = os.getenv("TEST_POSTGRES_URL")
    qdrant_url = os.getenv("TEST_QDRANT_URL")
    redis_url = os.getenv("TEST_REDIS_URL")
    assert postgres_url and qdrant_url and redis_url, "live PostgreSQL, Qdrant and Redis configuration is required"
    namespace = uuid4().hex
    token = uuid4().hex
    tenant_token = uuid4().hex
    key = os.getenv("TEST_QDRANT_API_KEY")
    for name, value in {
        "RAG_STATE_URL": postgres_url, "RAG_QDRANT_URL": qdrant_url, "RAG_REDIS_URL": redis_url,
        "RAG_STORAGE_NAMESPACE": namespace, "RAG_EMBED_URL": "local://fastembed",
        "RAG_EMBED_MODEL": "BAAI/bge-small-en-v1.5", "READER_TOKEN": token, "OTHER_TOKEN": tenant_token,
    }.items():
        monkeypatch.setenv(name, value)
    if key:
        monkeypatch.setenv("RAG_QDRANT_API_KEY", key)
    else:
        monkeypatch.delenv("RAG_QDRANT_API_KEY", raising=False)
    monkeypatch.delenv("RAG_LLM_URL", raising=False)
    monkeypatch.delenv("RAG_AGENT_ENABLED", raising=False)
    root = tmp_path / "docs"
    root.mkdir()
    returns = root / "returns.txt"
    returns.write_text("The return window is thirty days and a receipt is required.", encoding="utf-8")
    (root / "network.txt").write_text("Server maintenance is scheduled for Friday evening.", encoding="utf-8")
    config = {
        "users": {
            "reader": {"token_env": "READER_TOKEN", "tenant": "a", "admin": True, "sources": ["docs"]},
            "other": {"token_env": "OTHER_TOKEN", "tenant": "b", "sources": []},
        },
        "sources": {"docs": {"tenant": "a", "kind": "files", "root": str(root), "allow_model_egress": True}},
    }
    auth = {"Authorization": f"Bearer {token}"}
    question = {"question": "What is the return window and is a receipt required?", "mode": "semantic", "limit": 1}
    with TestClient(create_app(config)) as client:
        assert client.get("/ready").json() == {"status": "ready"}
        response = client.post("/v1/index/docs", headers=auth)
        assert response.status_code == 200, response.text
        assert response.json() == {"items": 2, "embedded": 2, "reused": 0, "bounded": False}
        result = client.post("/v1/chat", headers=auth, json=question).json()
        assert result["evidence"][0]["ref"].startswith("returns.txt") and not result["partial"], result
        assert result["evidence"][0]["provenance"]["index_built_at"] > 0
        assert client.post("/v1/chat", headers={"Authorization": f"Bearer {tenant_token}"},
                           json={**question, "sources": ["docs"]}).status_code == 404

    redis_prefix = hashlib.sha256(namespace.encode()).hexdigest()[:16]
    with redis.Redis.from_url(redis_url) as cache:
        keys = list(cache.scan_iter(f"rag:{redis_prefix}:vector:*"))
        assert len(keys) >= 3 and all(0 < cache.ttl(item) <= 3600 for item in keys)

    with TestClient(create_app(config)) as client:
        assert client.get("/v1/capabilities", headers=auth).json()["docs"]["semantic_index"]["dimension"] == 384
        assert client.post("/v1/chat", headers=auth, json=question).json()["evidence"][0]["ref"].startswith("returns.txt")
        returns.unlink()
        response = client.post("/v1/index/docs", headers=auth)
        assert response.status_code == 200, response.text
        assert response.json() == {"items": 1, "embedded": 0, "reused": 1, "bounded": False}

    # Use a separate app with Redis unreachable to prove actual provider fallback.
    monkeypatch.setenv("RAG_REDIS_URL", "redis://127.0.0.1:1/0")
    with TestClient(create_app(config)) as client:
        question["question"] = "When is server maintenance scheduled?"
        result = client.post("/v1/chat", headers=auth, json=question).json()
        assert result["evidence"][0]["ref"].startswith("network.txt") and not result["partial"], result
        assert client.delete("/v1/index/docs", headers=auth).json() == {"status": "cleared"}
        assert client.get("/v1/capabilities", headers=auth).json()["docs"]["semantic_index"]["indexed"] is False

    # Confirm the service accepted the configured authentication independent of the app.
    response = httpx.get(f"{qdrant_url}/collections", headers={"api-key": key} if key else {}, timeout=5, trust_env=False)
    response.raise_for_status()
    assert any(item["name"].startswith(f"rag_{redis_prefix}_") for item in response.json()["result"]["collections"])
