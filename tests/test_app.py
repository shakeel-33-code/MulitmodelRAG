import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from ragcore.app import create_app

A = {"Authorization": "Bearer " + "a"*32}
B = {"Authorization": "Bearer " + "b"*32}


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = tmp_path / "demo.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE products (name TEXT, price REAL, secret TEXT)")
        c.executemany("INSERT INTO products VALUES (?,?,?)", [("Notebook", 10, "private"), ("Lamp", 20, "private")])
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "policy.txt").write_text("Returns accepted for thirty days.")
    Image.new("RGB", (8, 8)).save(docs / "lamp.png")
    monkeypatch.setenv("DB_URL", "sqlite:///" + str(db))
    monkeypatch.setenv("TOKEN_A", "a"*32)
    monkeypatch.setenv("TOKEN_B", "b"*32)
    monkeypatch.delenv("RAG_LLM_URL", raising=False)
    monkeypatch.delenv("RAG_EMBED_URL", raising=False)
    config = {"users": {"a": {"token_env": "TOKEN_A", "sources": ["db", "docs"], "admin": True},
                        "b": {"token_env": "TOKEN_B", "sources": ["docs"]}},
              "sources": {"db": {"kind": "sql", "url_env": "DB_URL",
                                 "tables": {"products": ["name", "price"]}},
                          "docs": {"kind": "files", "root": str(docs)}}}
    with TestClient(create_app(config)) as c:
        yield c


def test_auth(client):
    assert client.get("/sources").status_code == 401


def test_source_isolation(client):
    assert set(client.get("/sources", headers=B).json()) == {"docs"}
    assert client.post("/chat", headers=B, json={"question":"Lamp", "sources":["db"]}).status_code == 404


def test_federated_chat(client):
    r = client.post("/chat", headers=A, json={"question":"Lamp returns"})
    assert r.status_code == 200
    assert {e["source"] for e in r.json()["evidence"]} == {"db", "docs"}
    assert "private" not in r.text
    assert r.headers["X-Request-ID"]


def test_no_matches(client):
    assert client.post("/chat", headers=A, json={"question":"unfindablexyz"}).json()["evidence"] == []


def test_aggregation(client):
    r = client.post("/analytics", headers=A, json={"source":"db", "table":"products", "operation":"count"})
    assert r.json()["rows"] == [{"value": 2}]


def test_aggregation_sum(client):
    r = client.post("/analytics", headers=A, json={"source":"db","table":"products","operation":"sum","column":"price"})
    assert r.json()["rows"][0]["value"] == 30


def test_column_deny(client):
    assert client.post("/analytics", headers=A, json={"source":"db","table":"products","operation":"count","column":"secret"}).status_code == 400


def test_injection(client):
    assert client.post("/analytics", headers=A, json={"source":"db","table":"products; DROP TABLE products", "operation":"count"}).status_code == 400


def test_image(client):
    assert client.get("/images/docs", headers=B, params={"ref":"lamp.png"}).status_code == 200
    assert client.get("/images/docs", headers=B, params={"ref":"../demo.db"}).status_code == 404


def test_reload(client):
    assert client.post("/admin/reload", headers=B).status_code == 403
    assert client.post("/admin/reload", headers=A).json()["status"] == "reloaded"
    assert client.get("/sources", headers=A).status_code == 200


def test_failed_reload(client, monkeypatch):
    monkeypatch.setenv("TOKEN_B", "a"*32)
    assert client.post("/admin/reload", headers=A).status_code == 400
    assert client.get("/sources", headers=B).status_code == 200


def test_browser(client):
    assert "Evidence inspector" in client.get("/classic").text
    assert client.get("/health").json() == {"status":"ok"}
