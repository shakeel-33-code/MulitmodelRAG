"""Real Qdrant, Redis, PostgreSQL and pretrained embedding qualification."""

import hashlib
import json
import os
import subprocess
import sys
from time import sleep, time
from uuid import uuid4

import httpx
import pytest
import redis
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import update

from ragcore.app import create_app
from ragcore.ingestion_jobs import IngestionQueue
from ragcore.state import vector_manifests
from ragcore.worker import Worker


@pytest.fixture
def live_services(monkeypatch):
    postgres_url = os.getenv("TEST_POSTGRES_URL")
    qdrant_url = os.getenv("TEST_QDRANT_URL")
    redis_url = os.getenv("TEST_REDIS_URL")
    assert postgres_url and qdrant_url and redis_url, "live PostgreSQL, Qdrant and Redis configuration is required"
    namespace = uuid4().hex
    key = os.getenv("TEST_QDRANT_API_KEY")
    for name, value in {
        "RAG_STATE_URL": postgres_url, "RAG_QDRANT_URL": qdrant_url, "RAG_REDIS_URL": redis_url,
        "RAG_STORAGE_NAMESPACE": namespace, "RAG_EMBED_URL": "local://fastembed",
        "RAG_EMBED_MODEL": "BAAI/bge-small-en-v1.5",
    }.items():
        monkeypatch.setenv(name, value)
    if key:
        monkeypatch.setenv("RAG_QDRANT_API_KEY", key)
    else:
        monkeypatch.delenv("RAG_QDRANT_API_KEY", raising=False)
    monkeypatch.delenv("RAG_LLM_URL", raising=False)
    monkeypatch.delenv("RAG_AGENT_ENABLED", raising=False)
    return namespace, qdrant_url, key, redis_url


def test_live_vector_publication_and_cache(tmp_path, monkeypatch, live_services):
    namespace, qdrant_url, key, redis_url = live_services
    token = uuid4().hex
    tenant_token = uuid4().hex
    monkeypatch.setenv("READER_TOKEN", token)
    monkeypatch.setenv("OTHER_TOKEN", tenant_token)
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
        capabilities = client.get("/v1/capabilities", headers=auth).json()["docs"]["semantic_index"]
        assert capabilities["dimension"] == 384
        assert client.post("/v1/chat", headers=auth, json=question).json()["evidence"][0]["ref"].startswith("returns.txt")
        damaged = root / "invalid.json"
        damaged.write_text("{unclosed", encoding="utf-8")
        refresh = client.post("/v1/index/docs", headers=auth)
        assert refresh.status_code == 502
        assert client.get("/v1/capabilities", headers=auth).json()["docs"]["semantic_index"] == capabilities
        answer = client.post("/v1/chat", headers=auth, json=question).json()
        assert answer["evidence"][0]["ref"].startswith("returns.txt") and not answer["partial"], answer
        damaged.unlink()

    with monkeypatch.context() as outage:
        outage.setenv("RAG_QDRANT_URL", "http://127.0.0.1:1")
        with TestClient(create_app(config)) as client:
            assert client.get("/ready").json() == {"status": "degraded", "vector_index": "unavailable"}
            answer = client.post("/v1/chat", headers=auth, json={**question, "mode": "hybrid"}).json()
            assert "thirty days" in answer["answer"] and answer["partial"], answer
            assert {"source": "docs", "engine": "semantic", "status": "index_unavailable"} in answer["diagnostics"]

    with TestClient(create_app(config)) as client:
        returns.unlink()
        response = client.post("/v1/index/docs", headers=auth)
        assert response.status_code == 200, response.text
        assert response.json() == {"items": 1, "embedded": 0, "reused": 1, "bounded": False}

    # Use a separate app with Redis unreachable to prove actual provider fallback.
    monkeypatch.setenv("RAG_REDIS_URL", "redis://127.0.0.1:1/0")
    with TestClient(create_app(config)) as client:
        assert client.get("/ready").json() == {"status": "degraded", "embedding_cache": "unavailable"}
        question["question"] = "When is server maintenance scheduled?"
        result = client.post("/v1/chat", headers=auth, json=question).json()
        assert result["evidence"][0]["ref"].startswith("network.txt") and not result["partial"], result
        assert client.delete("/v1/index/docs", headers=auth).json() == {"status": "cleared"}
        assert client.get("/v1/capabilities", headers=auth).json()["docs"]["semantic_index"]["indexed"] is False

    # Confirm the service accepted the configured authentication independent of the app.
    response = httpx.get(f"{qdrant_url}/collections", headers={"api-key": key} if key else {}, timeout=5, trust_env=False)
    response.raise_for_status()
    assert any(item["name"].startswith(f"rag_{redis_prefix}_") for item in response.json()["result"]["collections"])


def test_two_live_workers_recover_expired_lease_and_publish(tmp_path, monkeypatch, live_services):
    admin_token, other_token = uuid4().hex, uuid4().hex
    monkeypatch.setenv("WORKER_ADMIN_TOKEN", admin_token)
    monkeypatch.setenv("WORKER_OTHER_TOKEN", other_token)
    config = {"users": {
        "admin": {"tenant": "a", "token_env": "WORKER_ADMIN_TOKEN", "sources": ["returns", "ops"], "admin": True},
        "other": {"tenant": "b", "token_env": "WORKER_OTHER_TOKEN", "sources": []},
    }, "sources": {}}
    for name, content in [("returns", "Returns require a receipt and must occur within 30 days."),
                          ("ops", "Server maintenance starts at eight on Friday evening.")]:
        root = tmp_path / name
        root.mkdir()
        (root / "policy.txt").write_text(content, encoding="utf-8")
        config["sources"][name] = {"tenant": "a", "kind": "files", "root": str(root), "allow_model_egress": True}
    config["sources"]["ops"]["sync_interval_seconds"] = 60
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setenv("RAG_CONFIG", str(path))
    auth = {"Authorization": f"Bearer {admin_token}"}
    outsider = {"Authorization": f"Bearer {other_token}"}
    first_auth = {**auth, "Idempotency-Key": "returns-refresh"}
    with TestClient(create_app()) as client:
        first = client.post("/v2/ingestion/returns", headers=first_auth)
        second = client.post("/v2/ingestion/ops", headers=auth)
        assert first.status_code == second.status_code == 202
        first_id, second_id = first.json()["id"], second.json()["id"]
        assert client.post("/v2/ingestion/returns", headers=first_auth).json()["id"] == first_id
        assert client.post("/v2/ingestion/returns", headers={**auth, "Idempotency-Key": "another"}).status_code == 409
        assert client.get(f"/v2/ingestion/jobs/{first_id}", headers=outsider).status_code == 404
        abandoned = IngestionQueue(client.app.state.store, client.app.state.index.namespace, lease_seconds=0.25)
        assert abandoned.claim()["id"] == first_id
        sleep(0.35)

        workers = []
        try:
            for _ in range(2):
                workers.append(subprocess.Popen([sys.executable, "-m", "ragcore.worker", "--once"], text=True,
                                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT))
            for worker in workers:
                output, _ = worker.communicate(timeout=45)
                assert worker.returncode == 0, output
        finally:
            for worker in workers:
                if worker.poll() is None:
                    worker.terminate()
                    worker.wait(timeout=5)

        results = [client.get(f"/v2/ingestion/jobs/{ident}", headers=auth).json() for ident in (first_id, second_id)]
        assert [(job["state"], job["attempts"], job["result"]["items"]) for job in results] == [
            ("succeeded", 2, 1), ("succeeded", 1, 1),
        ], results
        assert client.post("/v2/ingestion/returns", headers=first_auth).json()["id"] == first_id
        answer = client.post("/v1/chat", headers=auth, json={
            "question": "How long do I have to return an item?", "mode": "semantic", "sources": ["returns"],
        }).json()
        assert answer["evidence"][0]["source"] == "returns" and "30 days" in answer["answer"] and not answer["partial"]

        state = client.app.state
        source = state.registry.current.sources["ops"]
        with state.store.engine.begin() as connection:
            connection.execute(update(vector_manifests).where(
                vector_manifests.c.scope == state.index.scope_for(source),
            ).values(built_at=time() - 65))
        (tmp_path / "ops" / "policy.txt").write_text("Server maintenance moves to Saturday evening.", encoding="utf-8")
        scheduler = Worker(state.jobs, state.index, path)
        scheduler.maintenance()
        scheduler.maintenance()
        queued = [job for job in client.get("/v2/ingestion/jobs", headers=auth).json()["jobs"] if job["state"] == "queued"]
        assert len(queued) == 1 and queued[0]["source"] == "ops"
        assert scheduler.run_once()
        result = client.get(f"/v2/ingestion/jobs/{queued[0]['id']}", headers=auth).json()
        assert result["state"] == "succeeded" and result["result"]["embedded"] == 1, result
        updated = client.post("/v1/chat", headers=auth, json={"mode": "semantic", "sources": ["ops"],
                                                            "question": "When is server maintenance?"}).json()
        assert "Saturday" in updated["answer"] and "Friday" not in updated["answer"], updated


def test_live_persistent_clip_image_retrieval(tmp_path, monkeypatch, live_services):
    token = uuid4().hex
    monkeypatch.setenv("VISUAL_QA_TOKEN", token)
    for name, color, shape in [("sample_a", "red", "rectangle"), ("sample_b", "blue", "ellipse")]:
        image = Image.new("RGB", (192, 192), "white")
        getattr(ImageDraw.Draw(image), shape)((36, 36, 156, 156), fill=color)
        image.save(tmp_path / f"{name}.png")
    config = {"users": {"reader": {"token_env": "VISUAL_QA_TOKEN", "sources": ["images"], "admin": True}},
              "sources": {"images": {"kind": "files", "root": str(tmp_path), "allow_visual_index": True}}}
    auth = {"Authorization": f"Bearer {token}"}
    with TestClient(create_app(config)) as client:
        result = client.post("/v2/visual/index/images", headers=auth)
        assert result.status_code == 200 and result.json()["embedded"] == 2, result.text
        assert client.post("/v2/visual/index/images", headers=auth).json()["reused"] == 2
    with TestClient(create_app(config)) as client:
        result = client.post("/v2/visual", headers=auth, json={"source": "images", "reference": "sample_a.png", "limit": 1})
        assert result.json()["method"] == "qdrant_clip", result.text
        assert result.json()["evidence"][0]["image_ref"] == "sample_a.png"
        response = client.post("/v1/chat", headers=auth, json={"mode": "image", "limit": 1,
                                                               "question": "a red square on a white background"})
        abstract = response.json()
        assert abstract["evidence"][0]["image_ref"] == "sample_a.png" and not abstract["partial"], abstract
        assert abstract["evidence"][0]["provenance"]["index_built_at"] > 0
        assert client.get("/images/images", headers=auth, params={"ref": "sample_a.png"}).content == (tmp_path / "sample_a.png").read_bytes()
