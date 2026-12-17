"""State persistence, tenant isolation and real OTLP export contracts."""

import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from ragcore.app import create_app


@pytest.mark.parametrize("backend", ["sqlite", "postgresql"])
def test_durable_scoped_trace_schema_and_audit(backend, tmp_path, monkeypatch):
    state_url = f"sqlite:///{tmp_path / 'state.db'}" if backend == "sqlite" else os.getenv("TEST_POSTGRES_URL")
    if not state_url:
        pytest.skip("PostgreSQL integration DSN not configured")
    monkeypatch.setenv("RAG_STATE_URL", state_url)
    monkeypatch.delenv("RAG_LLM_URL", raising=False)
    monkeypatch.delenv("RAG_EMBED_URL", raising=False)
    labels = [uuid4().hex, uuid4().hex]
    users = {}
    sources = {}
    headers = []
    for label in labels:
        token = uuid4().hex
        headers.append({"Authorization": f"Bearer {token}"})
        token_env = f"DURABLE_TEST_TOKEN_{label}"
        monkeypatch.setenv(token_env, token)
        root = tmp_path / label
        root.mkdir()
        (root / "policy.txt").write_text("The confidential synthetic policy permits returns.", encoding="utf-8")
        sources[label] = {"kind": "files", "root": str(root), "tenant": label}
        users[label] = {"token_env": token_env, "sources": [label], "tenant": label, "admin": True}

    config = {"users": users, "sources": sources}
    with TestClient(create_app(config)) as client:
        result = client.post("/v1/chat", headers=headers[0], json={"question": "confidential returns"})
        assert result.status_code == 200 and result.json()["evidence"]
        request_id = result.json()["request_id"]
        assert client.get(f"/v2/intelligence/{labels[0]}", headers=headers[0]).json()["schema_changed"] is None

    with TestClient(create_app(config)) as client:
        assert client.get("/ready").status_code == 200
        trace = client.get(f"/v2/traces/{request_id}", headers=headers[0])
        assert trace.status_code == 200 and trace.json()["evidence_count"] == 1
        assert client.get(f"/v2/traces/{request_id}", headers=headers[1]).status_code == 404
        assert client.get(f"/v2/intelligence/{labels[0]}", headers=headers[0]).json()["schema_changed"] is False
        audit = client.get("/v2/audit", headers=headers[0]).json()["events"]
        assert any(event["request_id"] == request_id and event["route"] == "/v1/chat" for event in audit)
        assert all(event["tenant"] == labels[0] for event in audit)
        other = client.get("/v2/audit", headers=headers[1]).json()["events"]
        assert all(event["tenant"] == labels[1] and event["request_id"] != request_id for event in other)
        assert "confidential" not in trace.text and "confidential" not in str(audit)
        assert all(header["Authorization"] not in str(audit) for header in headers)


def test_opentelemetry_exports_real_http_span(monkeypatch):
    exports = []

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self):
            exports.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Collector) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            monkeypatch.setenv("OTEL_TRACES_SAMPLER", "always_on")
            monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", f"http://127.0.0.1:{server.server_port}/v1/traces")
            monkeypatch.setenv("RAG_TEST_TOKEN", "telemetry-synthetic-access-token")
            cfg = {"users": {"reader": {"token_env": "RAG_TEST_TOKEN", "sources": []}}}
            with TestClient(create_app(cfg)) as client:
                response = client.get("/health", headers={"Authorization": "Bearer synthetic-collector-check"})
                assert response.status_code == 200
                assert client.app.state.telemetry.force_flush(timeout_millis=3000)
        finally:
            server.shutdown()
            thread.join(timeout=3)
    assert len(exports) == 1
    path, payload = exports[0]
    export = ExportTraceServiceRequest.FromString(payload)
    span = export.resource_spans[0].scope_spans[0].spans[0]
    assert path == "/v1/traces" and span.name == "GET /health"
    assert any(attr.key == "http.response.status_code" and attr.value.int_value == 200 for attr in span.attributes)
    assert b"synthetic-collector-check" not in payload
