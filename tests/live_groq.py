"""Opt-in real Groq smoke test: public/synthetic data only; no mocked inference."""
import os
import sqlite3
import time
from pathlib import Path

from dotenv import dotenv_values
from fastapi.testclient import TestClient

from ragcore.app import create_app


def test_live_groq_natural_language(tmp_path, monkeypatch):
    local_env = dotenv_values(Path(__file__).resolve().parents[1] / ".env")
    key = os.getenv("GROQ_API_KEY") or local_env.get("GROQ_API_KEY")
    assert key, "GROQ_API_KEY required for live qualification"
    override = os.getenv("GROQ_TEST_MODEL")
    model = override or os.getenv("RAG_LLM_MODEL") or local_env.get("RAG_LLM_MODEL") or "openai/gpt-oss-120b"
    planner_model = override or os.getenv("RAG_PLANNER_MODEL") or local_env.get("RAG_PLANNER_MODEL") or model
    db = tmp_path / "inventory.db"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE products (name TEXT PRIMARY KEY, price INTEGER)")
        connection.executemany("INSERT INTO products VALUES (?, ?)", [("Notebook", 5), ("Lamp", 20), ("Chair", 40)])
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "handbook.txt").write_text("Returns are accepted within 30 days with a receipt.", encoding="utf-8")
    token = "live-test-token-not-a-secret-123"
    env = {
        "LIVE_DB": f"sqlite:///{db}",
        "LIVE_TOKEN": token,
        "GROQ_API_KEY": key,
        "RAG_INDEX_PATH": ":memory:",
        "RAG_AGENT_ENABLED": "true",
        "RAG_LLM_URL": "https://api.groq.com/openai/v1/chat/completions",
        "RAG_LLM_MODEL": model,
        "RAG_PLANNER_MODEL": planner_model,
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("RAG_LLM_KEY", raising=False)
    config = {
        "users": {"operator": {"token_env": "LIVE_TOKEN", "sources": ["inventory", "docs"]}},
        "sources": {
            "inventory": {
                "kind": "sql",
                "url_env": "LIVE_DB",
                "tables": {"products": ["name", "price"]},
                "allow_model_egress": True,
            },
            "docs": {"kind": "files", "root": str(docs), "allow_model_egress": True},
        },
    }
    auth = {"Authorization": "Bearer " + token}
    with TestClient(create_app(config)) as client:
        start = time.perf_counter()
        response = client.post("/v1/chat", headers=auth, json={
            "question": "Which product costs exactly 20? Give its name and price.",
        })
        assert response.status_code == 200, response.text
        sql = response.json()
        assert sql["planner"] == "llm" and sql["generation"] == "generated" and not sql["partial"], sql
        assert sql["records"][0]["rows"] == [{"name": "Lamp", "price": 20}], sql
        assert "lamp" in sql["answer"].lower() and "20" in sql["answer"] and "[E1]" in sql["answer"], sql

        response = client.post("/v1/chat", headers=auth, json={
            "question": "How many days do I have for returns, and what do I need?", "sources": ["docs"],
        })
        assert response.status_code == 200, response.text
        document = response.json()
        assert document["mode"] == "hybrid" and document["planner"] == "llm", document
        assert document["generation"] == "generated" and not document["partial"], document
        assert document["evidence"][0]["ref"].startswith("handbook.txt"), document
        answer = document["answer"]
        assert "30" in answer and "receipt" in answer.lower() and "[E1]" in answer, document
        print("GROQ_LIVE_PASS", round(time.perf_counter() - start, 3), "seconds")
