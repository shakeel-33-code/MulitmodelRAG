"""Persistent Graph, BI, evaluation and evidence authorization contracts."""

import os
from datetime import date
from math import log2
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Column, Date, Integer, MetaData, Table, create_engine

from ragcore.app import create_app


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
def test_knowledge_bi_evaluation_and_integrity(database, tmp_path, monkeypatch):
    orders_url = f"sqlite:///{tmp_path / 'orders.db'}" if database == "sqlite" else os.getenv("TEST_POSTGRES_URL")
    if not orders_url:
        pytest.skip("PostgreSQL integration DSN not configured")
    people_url = f"sqlite:///{tmp_path / 'people.db'}"
    token, reader_token = uuid4().hex, uuid4().hex
    for env, value in {"ORDERS_DB": orders_url, "PEOPLE_DB": people_url, "WORKSPACE_TOKEN": token,
                       "WORKSPACE_OTHER_TOKEN": reader_token, "RAG_STATE_URL": f"sqlite:///{tmp_path / 'state.db'}"}.items():
        monkeypatch.setenv(env, value)
    monkeypatch.delenv("RAG_AGENT_ENABLED", raising=False)
    monkeypatch.delenv("RAG_LLM_URL", raising=False)
    suffix = uuid4().hex[:8]
    orders = Table(f"orders_{suffix}", MetaData(), Column("id", Integer, primary_key=True),
                   Column("person_id", Integer), Column("day", Date), Column("amount", Integer))
    people = Table("people", MetaData(), Column("id", Integer, primary_key=True))
    sales_engine = create_engine(orders_url)
    person_engine = create_engine(people_url)
    orders.create(sales_engine)
    people.create(person_engine)
    try:
        with sales_engine.begin() as connection:
            connection.execute(orders.insert(), [
                {"id": 1, "person_id": 1, "day": date(2026, 1, 1), "amount": 10},
                {"id": 2, "person_id": 2, "day": date(2026, 1, 2), "amount": 30},
            ])
        with person_engine.begin() as connection:
            connection.execute(people.insert(), [{"id": 1}, {"id": 2}, {"id": 3}])
        config = {
            "users": {
                "owner": {"token_env": "WORKSPACE_TOKEN", "sources": ["orders", "people"], "admin": True},
                "reader": {"token_env": "WORKSPACE_OTHER_TOKEN", "sources": ["people"]},
            },
            "sources": {
                "orders": {"kind": "sql", "url_env": "ORDERS_DB", "tables": {orders.name: ["id", "person_id", "day", "amount"]}},
                "people": {"kind": "sql", "url_env": "PEOPLE_DB", "tables": {"people": ["id"]}},
            },
            "relationships": [{"id": "customer-order", "left": {"source": "orders", "table": orders.name, "column": "person_id"},
                               "right": {"source": "people", "table": "people", "column": "id"}}],
        }
        auth = {"Authorization": f"Bearer {token}"}
        reader = {"Authorization": f"Bearer {reader_token}"}
        trend = {"table": orders.name, "time_column": "day", "operation": "sum", "metric": "amount",
                 "grain": "day", "start": "2026-01-01", "end": "2026-01-04"}
        with TestClient(create_app(config)) as client:
            topology = client.post("/v2/knowledge-graph/refresh", headers=auth, json={"sources": ["orders", "people"]})
            assert topology.status_code == 200, topology.text
            assert len(topology.json()["edges"]) == 2 and len(topology.json()["nodes"]) == 4
            assert all(edge["relationship"] == "customer-order" for edge in topology.json()["edges"])
            joined = client.post("/v2/workflow", headers=auth, json={"steps": [
                {"kind": "read", "id": "o", "source": "orders", "plan": {"table": orders.name, "columns": ["person_id", "amount"]}},
                {"kind": "read", "id": "p", "source": "people", "plan": {"table": "people", "columns": ["id"]}},
                {"kind": "join", "id": "j", "left": "o", "right": "p", "relationship": "customer-order"},
            ], "output": "j"})
            assert joined.json()["rows"] == [{"o.person_id": 1, "o.amount": 10, "p.id": 1}, {"o.person_id": 2, "o.amount": 30, "p.id": 2}]
            series = client.post("/v2/bi/conversations", headers=auth, json={"source": "orders", "question": "Show sales by day", "plan": trend})
            assert series.status_code == 201, series.text
            conversation_id = series.json()["id"]
            assert series.json()["result"]["statistics"]["linear_slope_per_day"] == 20
            evaluation = client.post("/v2/evaluation/runs", headers=auth, json={"label": "Order oracle", "k": 2,
                                      "expected": ["1", "2"], "actual": ["irrelevant", "2", "1"],
                                      "expected_answer": "30", "actual_answer": "30", "elapsed_ms": 10})
            assert evaluation.status_code == 201, evaluation.text
            metrics = evaluation.json()["metrics"]
            assert metrics["precision_at_k"] == metrics["recall_at_k"] == metrics["reciprocal_rank"] == 0.5
            assert metrics["ndcg_at_k"] == pytest.approx((1 / log2(3)) / (1 + 1 / log2(3)))
            assert evaluation.json()["answer_exact_match"]
            result = client.post("/v1/chat", headers=auth, json={"question": "which orders", "direct": {"orders": {"table": orders.name}}}).json()
            claims = {"request_id": result["request_id"], "answer": result["answer"],
                      "evidence": [{key: hit[key] for key in ("id", "source", "ref", "text")} for hit in result["evidence"]]}
            assert client.post("/v2/verify/evidence", headers=auth, json=claims).json()["verified"]
            assert client.post("/v2/verify/evidence", headers=reader, json=claims).status_code == 404
            claims["evidence"][0]["text"] = "changed"
            assert not client.post("/v2/verify/evidence", headers=auth, json=claims).json()["verified"]

        with sales_engine.begin() as connection:
            connection.execute(orders.insert(), {"id": 3, "person_id": 3, "day": date(2026, 1, 3), "amount": 50})
        with TestClient(create_app(config)) as client:
            filters = [("sources", "people"), ("sources", "orders")]
            assert client.get("/v2/knowledge-graph", headers=auth, params=filters).json()["revision"] == 1
            assert client.get("/v2/knowledge-graph", headers=reader, params=filters).status_code == 404
            refreshed = client.post("/v2/knowledge-graph/refresh", headers=auth, json={"sources": ["orders", "people"]}).json()
            assert refreshed["revision"] == 2 and len(refreshed["edges"]) == 3
            route = f"/v2/bi/conversations/{conversation_id}"
            assert client.get(route, headers=reader).status_code == 404
            followup = client.post(f"{route}/turns", headers=auth, json={"question": "Refresh the totals", "action": "refresh"})
            assert followup.status_code == 200, followup.text
            assert [x["value"] for x in followup.json()["result"]["chart"]["points"]] == [10, 30, 50]
            assert len(followup.json()["turns"]) == 2
            assert client.get("/v2/evaluation/runs", headers=auth).json()["runs"][0]["label"] == "Order oracle"
            assert client.get("/v2/evaluation/runs", headers=reader).json()["runs"] == []
    finally:
        orders.drop(sales_engine)
        sales_engine.dispose()
        person_engine.dispose()
