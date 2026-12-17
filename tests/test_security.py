"""Regressions for ingress limits and outbound text protection."""

import asyncio
import json

import httpx
from fastapi.testclient import TestClient

from ragcore import models
from ragcore.app import create_app


def test_masking_covers_index_queries_and_legacy_reranking(tmp_path, monkeypatch):
    fixture = tmp_path / "policy.txt"
    fixture.write_text("Returns require a receipt. Contact help@example.org.", encoding="utf-8")
    token = "first-synthetic-protected-token"
    monkeypatch.setenv("RAG_TEST_TOKEN", token)
    monkeypatch.setenv("RAG_EMBED_URL", "https://embedding.example.test/v1/embeddings")
    monkeypatch.delenv("RAG_LLM_URL", raising=False)
    config = {
        "users": {"operator": {"token_env": "RAG_TEST_TOKEN", "sources": ["docs"], "admin": True}},
        "sources": {"docs": {"kind": "files", "root": str(tmp_path), "allow_model_egress": True,
                            "mask_model_pii": True}},
    }
    sent = []

    def fake(url_env, model_env, key_env, payload):
        sent.append(payload["input"])
        return {"data": [{"index": index, "embedding": [1, 0]} for index in range(len(payload["input"]))]}

    monkeypatch.setattr(models, "call_model", fake)
    auth = {"Authorization": f"Bearer {token}"}
    question = {"question": "Returns and help@example.org"}
    with TestClient(create_app(config)) as client:
        assert client.post("/v1/index/docs", headers=auth).status_code == 200
        semantic = client.post("/v1/chat", headers=auth, json={**question, "mode": "semantic"})
        assert semantic.status_code == 200 and semantic.json()["evidence"]
        legacy = client.post("/chat", headers=auth, json=question)
        assert legacy.status_code == 200 and legacy.json()["retrieval"] == "embedding_rerank"
        assert "help@example.org" in legacy.json()["evidence"][0]["text"]
    assert len(sent) == 3
    assert all("help@example.org" not in json.dumps(call) and "[EMAIL]" in json.dumps(call) for call in sent)


def test_ingress_limits_declared_and_streamed_body(monkeypatch):
    monkeypatch.setenv("RAG_HTTP_MAX_BODY_BYTES", "1024")
    monkeypatch.setenv("RAG_TEST_TOKEN", "ingress-only-synthetic-token")
    app = create_app({"users": {"reader": {"token_env": "RAG_TEST_TOKEN", "sources": []}}})

    async def content():
        yield b"a" * 800
        yield b"b" * 800

    async def check():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            declared = await client.post("/v1/chat", content=b"a" * 1025)
            streamed = await client.post("/v1/chat", content=content())
            for response in (declared, streamed):
                assert response.status_code == 413
                assert response.headers["x-request-id"]
                assert response.json() == {"detail": "Request body too large"}

    with TestClient(app) as client:
        assert client.get("/ready").json() == {"status": "ready"}
        asyncio.run(check())
