"""HTTP model transport, persisted accounting, bounded admission and tenant scope."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from uuid import uuid4
import json
import os

import pytest
from fastapi.testclient import TestClient

from ragcore.app import create_app
from ragcore.model_usage import configuration, counts


@contextmanager
def model_server():
    entered, release = Event(), Event()
    calls = []
    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(body)
            if self.server.block:
                entered.set()
                release.wait(5)
            response = {"choices": [{"message": {"content": "Returns within 30 days [E1]."}}],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}}
            if self.server.code != 200:
                response = {"error": "synthetic sensitive provider error"}
            if self.server.no_usage:
                response.pop("usage", None)
            raw = json.dumps(response).encode()
            self.send_response(self.server.code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        server.code, server.block, server.no_usage = 200, False, False
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server, calls, entered, release
        finally:
            release.set()
            server.shutdown()
            thread.join(3)


def setup(tmp_path, monkeypatch, provider, backend="sqlite"):
    state = f"sqlite:///{tmp_path/'state.db'}" if backend == "sqlite" else os.getenv("TEST_POSTGRES_URL")
    if not state:
        pytest.skip("PostgreSQL integration DSN not configured")
    tenant, other = uuid4().hex, uuid4().hex
    for name, value in {
        "RAG_STATE_URL": state, "RAG_LLM_URL": f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
        "RAG_LLM_MODEL": "meter-test", "RAG_LLM_KEY": "sensitive-test-provider-key",
        "RAG_MODEL_PRICES_JSON": '{"meter-test":{"input":1,"output":2}}',
        "RAG_PROVIDER_CONCURRENCY": "1", "RAG_AGENT_ENABLED": "false",
        "RAG_RESPONSE_OUTPUT": "text", "RAG_CORRECT_ENABLED":"false", "RAG_VERIFY_ENABLED":"false",
        "USAGE_A": "a"*32, "USAGE_B":"b"*32, "USAGE_C":"c"*32,
    }.items():
        monkeypatch.setenv(name, value)
    for name in ("RAG_EMBED_URL", "RAG_QDRANT_URL", "RAG_REDIS_URL"):
        monkeypatch.delenv(name, raising=False)
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs/"manual.txt").write_text("Confidential synthetic returns within 30 days.", encoding="utf-8")
    source = {"kind":"files", "root":str(docs), "allow_model_egress":True}
    return {"users":{
        "admin":{"token_env":"USAGE_A","sources":["docs"],"admin":True,"tenant":tenant},
        "member":{"token_env":"USAGE_B","sources":["docs"],"tenant":tenant},
        "other":{"token_env":"USAGE_C","sources":["other"],"admin":True,"tenant":other}},
        "sources":{"docs":{**source,"tenant":tenant},"other":{**source,"tenant":other}}}


def auth(letter):
    return {"Authorization": "Bearer " + letter*32}


def chat(client, letter="b"):
    return client.post("/v1/chat", headers=auth(letter), json={"question":"returns", "mode":"hybrid"})


@pytest.mark.parametrize("backend", ["sqlite","postgresql"])
def test_http_usage_cost_isolation_and_restart(tmp_path, monkeypatch, backend):
    with model_server() as (server, calls, _, _):
        cfg = setup(tmp_path, monkeypatch, server, backend)
        with TestClient(create_app(cfg)) as c:
            r = chat(c)
            assert r.status_code == 200, r.text
            data = r.json()
            assert data["generation"] == "generated" and "[E1]" in data["answer"]
            ident = data["request_id"]
            assert calls[0]["model"] == "meter-test"
            report = c.get("/v3/model-usage",headers=auth("b")).json()
            assert report["scope"] == "owner"
            assert report["summary"]["estimated_cost_usd"] == 0.00014
            assert report["summary"]["total_tokens"] == 120
            assert report["summary"]["calls"] == 1
            assert c.get("/v3/model-usage",headers=auth("c")).json()["summary"]["calls"] == 0
            assert c.get("/v3/model-usage").status_code == 401
            trace = c.get("/v2/traces/"+ident,headers=auth("b")).json()
            assert trace["model_calls"][0]["total_tokens"] == 120
            assert c.get("/v2/traces/"+ident,headers=auth("a")).status_code == 404
            server.no_usage = True
            assert chat(c,"a").json()["generation"] == "generated"
            server.code = 429
            fallback = chat(c).json()
            assert fallback["generation"] == "extractive" and fallback["partial"] and "30 days" in fallback["answer"]
            sample = c.get("/v3/model-usage?limit=1",headers=auth("a")).json()
            assert sample["truncated"] and sample["summary"]["estimated_cost_usd"] is None
        with TestClient(create_app(cfg)) as c:
            report = c.get("/v3/model-usage",headers=auth("a")).json()
            assert report["summary"]["calls"] == 3
            assert report["summary"]["successful_calls"] == 2
            assert report["summary"]["usage_reported_calls"] == 1
            assert report["summary"]["priced_calls"] == 1
            assert {r["status"] for r in report["calls"]} == {"ok","rate_limited"}
            assert all(s not in str(report) for s in ("Confidential synthetic", "sensitive-test-provider-key","sensitive provider error"))
            assert c.get("/v3/model-usage?request_id="+ident,headers=auth("b")).json()["summary"]["calls"] == 1


def test_provider_admission_falls_back_without_second_request(tmp_path, monkeypatch):
    with model_server() as (server, calls, entered, release):
        cfg = setup(tmp_path,monkeypatch,server)
        server.block = True
        with TestClient(create_app(cfg)) as c, ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(chat,c)
            try:
                assert entered.wait(3)
                second = executor.submit(chat,c).result(timeout=4)
                assert second.status_code == 200 and second.json()["generation"] == "extractive"
                assert len(calls) == 1
            finally:
                release.set()
            assert first.result(timeout=5).json()["generation"] == "generated"
            report = c.get("/v3/model-usage",headers=auth("a")).json()
            assert {r["status"] for r in report["calls"]} == {"ok","busy"}


def test_usage_validation(monkeypatch):
    assert counts({"usage":{"prompt_tokens":10,"completion_tokens":2}}, "chat") == (10,2,12)
    assert counts({"usage":{"prompt_tokens":10,"completion_tokens":2,"total_tokens":99}}, "chat") == (None,None,None)
    assert counts({"usage":{"total_tokens":10}}, "embedding") == (10,0,10)
    assert counts({"usage":{"prompt_tokens":True}}, "chat") == (None,None,None)
    monkeypatch.setenv("RAG_MODEL_PRICES_JSON", '{"test":{"input":-1,"output":0}}')
    with pytest.raises(ValueError):
        configuration()


def test_provider_probe_is_admin_only_and_reports_actual_status(tmp_path, monkeypatch):
    with model_server() as (server,calls,_,_):
        cfg = setup(tmp_path,monkeypatch,server)
        with TestClient(create_app(cfg)) as c:
            assert c.post("/v3/model-probe",headers=auth("b")).status_code == 403
            assert not calls
            response = c.post("/v3/model-probe",headers=auth("a"))
            assert response.status_code == 200 and response.json()["status"] == "responded"
            assert calls[0]["messages"] == [{"role":"user","content":"Reply with the word OK."}]
            assert "sensitive" not in response.text
            server.code = 401
            response = c.post("/v3/model-probe",headers=auth("a"))
            assert response.status_code == 502 and "authentication" in response.text
            assert "sensitive" not in response.text


def test_v4_upgrade_preserves_existing_records(tmp_path):
    from sqlalchemy import create_engine, select
    from ragcore.state import StateStore, versions, model_calls

    url = f"sqlite:///{tmp_path/'migration.db'}"
    old = StateStore(url)
    ident = uuid4().hex
    old.record_audit({"request_id":ident,"tenant":"test","actor":"reader",
                      "method":"POST","route":"/v1/chat","status":200,"elapsed_ms":1})
    old.close()
    engine = create_engine(url)
    with engine.begin() as c:
        model_calls.drop(c)
        c.execute(versions.delete().where(versions.c.version == 5))
    engine.dispose()
    updated = StateStore(url)
    try:
        assert updated.recent_audit("test",5)[0]["request_id"] == ident
        with updated.engine.connect() as c:
            assert set(c.scalars(select(versions.c.version))) == {1,2,3,4,5}
        assert updated.recent_model_calls("test",None,0,10) == []
    finally:
        updated.close()
