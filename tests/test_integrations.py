import os
import socket

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from ragcore.app import create_app
from ragcore.connectors import APIConnector
from ragcore import models


@pytest.mark.parametrize("env", ["TEST_POSTGRES_URL", "TEST_MYSQL_URL"])
def test_live_sql(env, monkeypatch):
    url = os.getenv(env)
    if not url:
        pytest.skip("integration DSN not configured")
    # Use only disposable CI databases.
    engine = create_engine(url)
    try:
        with engine.begin() as c:
            c.execute(text("DROP TABLE IF EXISTS rag_ci_products"))
            c.execute(text("CREATE TABLE rag_ci_products (name VARCHAR(100), price INTEGER, private_note VARCHAR(100))"))
            c.execute(text("INSERT INTO rag_ci_products VALUES ('Notebook', 12, 'restricted'), ('Lamp', 23, 'restricted')"))
        monkeypatch.setenv("CI_RAG_TOKEN", "integration-token-not-a-real-secret")
        monkeypatch.setenv("CI_RAG_DB", url)
        monkeypatch.delenv("RAG_LLM_URL", raising=False)
        monkeypatch.delenv("RAG_EMBED_URL", raising=False)
        cfg = {"users": {"reader": {"token_env": "CI_RAG_TOKEN", "sources": ["db"]}},
               "sources": {"db": {"kind": "sql", "url_env": "CI_RAG_DB",
                                  "tables": {"rag_ci_products": ["name", "price"]}}}}
        with TestClient(create_app(cfg)) as c:
            auth = {"Authorization": "Bearer integration-token-not-a-real-secret"}
            with c.app.state.registry.current.sources["db"].engine.connect() as read_only:
                with pytest.raises(DBAPIError) as denied:
                    read_only.execute(text("INSERT INTO rag_ci_products VALUES ('Rejected', 1, '')"))
                if env == "TEST_POSTGRES_URL":
                    assert denied.value.orig.sqlstate == "25006"
                else:
                    assert denied.value.orig.args[0] == 1792
            r = c.post("/chat", headers=auth, json={"question": "Notebook"})
            assert r.status_code == 200 and r.json()["evidence"]
            assert "Notebook" in r.json()["answer"] and "restricted" not in r.text
            r = c.post("/analytics", headers=auth, json={
                "source":"db","table":"rag_ci_products","operation":"sum","column":"price"})
            assert r.status_code == 200 and r.json()["rows"][0]["value"] == 35
    finally:
        with engine.begin() as c:
            c.execute(text("DROP TABLE IF EXISTS rag_ci_products"))
        engine.dispose()


def test_http_connector(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
    ])
    def handler(request):
        assert request.url.host == "8.8.8.8"
        assert request.headers["Host"] == "api.example.test"
        assert request.extensions["sni_hostname"] == "api.example.test"
        assert request.headers["Authorization"] == "Bearer synthetic-token"
        return httpx.Response(200, json={"items": [{"name":"Notebook", "qty":3}]})
    client_class = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client_class(
        transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setenv("TEST_API_TOKEN", "synthetic-token")
    connector = APIConnector("inventory", {"url":"https://api.example.test/items",
        "allowed_hosts":["api.example.test"],"records_path":["items"],"token_env":"TEST_API_TOKEN"})
    assert connector.search("Notebook", 3)[0]["score"] > 0


def test_http_rejects_unapproved_host():
    with pytest.raises(ValueError):
        APIConnector("inventory", {"url":"https://other.example.test/items",
                                  "allowed_hosts":["api.example.test"]})


@pytest.mark.parametrize("unsafe", ["127.0.0.1", "10.20.30.40", "224.0.0.1", "::ffff:127.0.0.1"])
def test_http_rejects_nonpublic_resolution_before_transport(monkeypatch, unsafe):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (unsafe, 443)),
    ])
    def forbidden(*args, **kwargs):
        pytest.fail("HTTP transport must not be opened for an unsafe resolution")
    monkeypatch.setattr(httpx, "Client", forbidden)
    connector = APIConnector("test", {"url": "https://api.example.test", "allowed_hosts": ["api.example.test"]})
    with pytest.raises(ValueError, match="public API destination"):
        connector.search("test", 1)


def test_embedding_ranking(monkeypatch):
    monkeypatch.setattr(models, "call_model", lambda *args: {"data":[
        {"index":0,"embedding":[1,0]}, {"index":1,"embedding":[0,1]},
        {"index":2,"embedding":[1,0]}]})
    hits = [{"text":"first"}, {"text":"second"}]
    assert models.rerank("question", hits)[0]["text"] == "second"


def test_model_egress_and_citations(monkeypatch):
    monkeypatch.setenv("RAG_LLM_URL", "https://model.example.test/chat")
    class Source:
        spec = {}
    source = Source()
    hits = [{"id":"E1","source":"docs","ref":"one","text":"fact","modality":"document"}]
    def reject(*args):
        pytest.fail("provider must not receive unapproved evidence")
    monkeypatch.setattr(models, "call_model", reject)
    assert models.synthesize("question", hits, {"docs":source})[2] == "model_egress_disabled"
    source.spec = {"allow_model_egress": True}
    monkeypatch.setattr(models, "call_model", lambda *args:
        {"choices":[{"message":{"content":"fact [E1], unsupported [Evidence: E99]"}}]})
    assert models.synthesize("question", hits, {"docs":source})[2] == "model_fallback"
    monkeypatch.setattr(models, "call_model", lambda *args:
        {"choices":[{"message":{"content":"fact 【E1】, detail [Evidence: E1]"}}]})
    assert models.synthesize("question", hits, {"docs":source}) == ("fact [E1], detail [E1]", "generated", None)
