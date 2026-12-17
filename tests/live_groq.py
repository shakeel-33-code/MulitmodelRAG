"""Opt-in real Groq smoke test: public/synthetic data only; no mocked inference."""
import os
import sqlite3
import time
from pathlib import Path

from dotenv import dotenv_values
from fastapi.testclient import TestClient
import pytest

from ragcore.app import create_app


@pytest.fixture
def groq_environment(monkeypatch, tmp_path):
    local_env = dotenv_values(Path(__file__).resolve().parents[1] / ".env")
    key = os.getenv("GROQ_API_KEY") or local_env.get("GROQ_API_KEY")
    assert key, "GROQ_API_KEY required for live qualification"
    override = os.getenv("GROQ_TEST_MODEL")
    model = override or os.getenv("RAG_LLM_MODEL") or local_env.get("RAG_LLM_MODEL") or "openai/gpt-oss-120b"
    planner_model = override or os.getenv("RAG_PLANNER_MODEL") or local_env.get("RAG_PLANNER_MODEL") or model
    for name, value in {"GROQ_API_KEY": key, "RAG_INDEX_PATH": ":memory:", "RAG_AGENT_ENABLED": "true",
                        "RAG_STATE_URL": f"sqlite:///{tmp_path / 'live-state.db'}",
                        "RAG_LLM_URL": "https://api.groq.com/openai/v1/chat/completions",
                        "RAG_LLM_MODEL": model, "RAG_PLANNER_MODEL": planner_model}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("RAG_LLM_KEY", raising=False)
    monkeypatch.delenv("RAG_RESPONSE_OUTPUT", raising=False)


def test_live_groq_natural_language(tmp_path, monkeypatch, groq_environment):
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
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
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
        report = client.get("/v3/model-usage", headers=auth).json()
        assert report["summary"]["calls"] >= 4
        assert report["summary"]["successful_calls"] == report["summary"]["calls"]
        assert report["summary"]["total_tokens"] > 0
        assert all(call["provider"] == "groq" for call in report["calls"])
        print("GROQ_LIVE_PASS", round(time.perf_counter() - start, 3), "seconds")


def test_live_groq_typed_cross_database_agent(tmp_path, monkeypatch, groq_environment):
    people = tmp_path / "people.db"
    orders = tmp_path / "orders.db"
    with sqlite3.connect(people) as connection:
        connection.execute("CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT)")
        connection.executemany("INSERT INTO people VALUES (?, ?)", [(1, "Ada"), (2, "Noah")])
    with sqlite3.connect(orders) as connection:
        connection.execute("CREATE TABLE orders (customer_id INTEGER, order_total INTEGER)")
        connection.executemany("INSERT INTO orders VALUES (?, ?)", [(1, 63), (2, 91)])
    token = "live-agent-synthetic-access-token"
    for name, value in {"LIVE_PEOPLE": f"sqlite:///{people}", "LIVE_ORDERS": f"sqlite:///{orders}", "LIVE_AGENT_TOKEN": token}.items():
        monkeypatch.setenv(name, value)
    config = {"users": {"reader": {"token_env": "LIVE_AGENT_TOKEN", "sources": ["people", "orders"]}},
              "sources": {"people": {"kind": "sql", "url_env": "LIVE_PEOPLE", "tables": {"people": ["id", "name"]},
                                     "allow_model_egress": True},
                          "orders": {"kind": "sql", "url_env": "LIVE_ORDERS", "tables": {"orders": ["customer_id", "order_total"]},
                                     "allow_model_egress": True}},
              "relationships": [{"id": "customer-orders", "left": {"source": "people", "table": "people", "column": "id"},
                                 "right": {"source": "orders", "table": "orders", "column": "customer_id"}}]}
    with TestClient(create_app(config)) as client:
        response = client.post("/v2/agent", headers={"Authorization": f"Bearer {token}"}, json={
            "sources": ["people", "orders"],
            "question": "Find Ada's order total. Read Ada from people, and join to orders using customer-orders. Give her name and order total.",
        })
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["generation"] == "generated" and not result["partial"], result
    assert [step["kind"] for step in result["steps"]] == ["read", "read", "join"], result
    assert len(result["rows"]) == 1 and {"Ada", 63} <= set(result["rows"][0].values()), result
    assert "Ada" in result["answer"] and "63" in result["answer"] and "[E1]" in result["answer"], result


def test_live_groq_corrects_and_verifies_document_answer(tmp_path, monkeypatch, groq_environment):
    token = "live-review-synthetic-access-token"
    for name, value in {"LIVE_REVIEW_TOKEN": token, "RAG_AGENT_ENABLED": "false",
                        "RAG_CORRECT_ENABLED": "true", "RAG_VERIFY_ENABLED": "true"}.items():
        monkeypatch.setenv(name, value)
    (tmp_path / "handbook.txt").write_text("Paid time off is 18 days per year.", encoding="utf-8")
    config = {"users": {"reader": {"token_env": "LIVE_REVIEW_TOKEN", "sources": ["docs"]}},
              "sources": {"docs": {"kind": "files", "root": str(tmp_path), "allow_model_egress": True}}}
    with TestClient(create_app(config)) as client:
        response = client.post("/v1/chat", headers={"Authorization": f"Bearer {token}"}, json={
            "question": "PTO allowance?", "mode": "hybrid", "sources": ["docs"],
        })
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["correction"] == "retried" and result["generation"] == "generated" and not result["partial"], result
    assert result["evidence"][0]["ref"].startswith("handbook.txt"), result
    assert "18" in result["answer"] and "[E1]" in result["answer"], result
