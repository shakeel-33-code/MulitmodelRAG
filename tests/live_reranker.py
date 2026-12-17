"""Qualification of the actual local cross-encoder via hybrid retrieval."""

from fastapi.testclient import TestClient

from ragcore.app import create_app


def test_local_cross_encoder(tmp_path, monkeypatch):
    token = "local-reranker-qualification-token"
    monkeypatch.setenv("RERANK_TEST_TOKEN", token)
    monkeypatch.setenv("RAG_LOCAL_RERANK_MODEL", "Xenova/ms-marco-MiniLM-L-6-v2")
    monkeypatch.delenv("RAG_LLM_URL", raising=False)
    (tmp_path / "a_shipping.txt").write_text("Shipping policy describes standard delivery and carrier tracking.", encoding="utf-8")
    (tmp_path / "z_returns.txt").write_text("The returns policy allows customers to send an item back within thirty days.", encoding="utf-8")
    config = {"users": {"demo": {"token_env": "RERANK_TEST_TOKEN", "sources": ["docs"]}},
              "sources": {"docs": {"kind": "files", "root": str(tmp_path)}}}
    with TestClient(create_app(config)) as client:
        response = client.post("/v1/chat", headers={"Authorization": f"Bearer {token}"}, json={
            "question": "What is the policy for returning a purchase?", "mode": "hybrid", "limit": 1,
        })
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result["partial"] and result["evidence"][0]["ref"].startswith("z_returns.txt"), result
    assert isinstance(result["evidence"][0]["rerank_score"], float)
