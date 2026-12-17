"""Exercise concurrent authorized requests and bounded admission on real files."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter
from uuid import uuid4

from fastapi.testclient import TestClient

from ragcore.app import create_app


def test_bounded_concurrent_retrieval(tmp_path, monkeypatch):
    token = uuid4().hex
    monkeypatch.setenv("LOAD_TOKEN", token)
    monkeypatch.delenv("RAG_LLM_URL", raising=False)
    monkeypatch.delenv("RAG_AGENT_ENABLED", raising=False)
    monkeypatch.delenv("RAG_EMBED_URL", raising=False)
    for i in range(40):
        (tmp_path / f"manual-{i:02d}.txt").write_text(f"Reference ragi{i:02d} uses replacement part {i + 100}.", encoding="utf-8")
    config = {"users": {"operator": {"token_env": "LOAD_TOKEN", "sources": ["docs"]}},
              "sources": {"docs": {"kind": "files", "root": str(tmp_path)}}}
    auth = {"Authorization": f"Bearer {token}"}
    with TestClient(create_app(config)) as client:
        def query(i):
            start = perf_counter()
            response = client.post("/v1/chat", headers=auth, json={"mode": "hybrid", "question": f"ragi{i:02d}", "limit": 1})
            if response.status_code == 200:
                result = response.json()
                if result["partial"]:
                    assert result["diagnostics"] and all(item["status"] == "busy" for item in result["diagnostics"])
                else:
                    assert result["evidence"][0]["ref"].startswith(f"manual-{i:02d}.txt") and str(i + 100) in result["answer"]
            return response.status_code, (perf_counter() - start) * 1000

        with ThreadPoolExecutor(max_workers=4) as pool:
            steady = list(pool.map(query, range(24)))
        assert all(status == 200 for status, _ in steady)
        with ThreadPoolExecutor(max_workers=20) as pool:
            burst = list(pool.map(query, range(40)))
        codes = Counter(status for status, _ in burst)
        assert codes[200] and set(codes) <= {200, 429}
        assert client.get("/health").status_code == 200
        latencies = sorted(elapsed for _, elapsed in burst)
        print("WORKLOAD_BURST", dict(codes), "p95_ms", round(latencies[37], 2))


def test_sustained_tenant_isolation_and_recovery(tmp_path, monkeypatch):
    """Sustained bounded workload with actual durable traces and independent canaries."""
    tenant_ids = ["alpha", "beta"]
    tokens = {tenant: uuid4().hex for tenant in tenant_ids}
    users, sources = {}, {}
    for tenant in tenant_ids:
        root = tmp_path / tenant
        root.mkdir()
        (root / "manual.txt").write_text(f"Workload reference requires {tenant} canary only.", encoding="utf-8")
        env = "RAG_LOAD_" + tenant.upper()
        monkeypatch.setenv(env, tokens[tenant])
        users[tenant] = {"token_env":env,"sources":[tenant],"tenant":tenant}
        sources[tenant] = {"kind":"files","root":str(root),"tenant":tenant}
    monkeypatch.setenv("RAG_STATE_URL", f"sqlite:///{tmp_path/'load.db'}")
    for key in ("RAG_LLM_URL","RAG_EMBED_URL","RAG_QDRANT_URL","RAG_REDIS_URL","RAG_AGENT_ENABLED"):
        monkeypatch.delenv(key, raising=False)
    with TestClient(create_app({"users":users,"sources":sources})) as client:
        def query(i):
            tenant = tenant_ids[i % 2]
            other = tenant_ids[1 - i % 2]
            headers = {"Authorization":"Bearer "+tokens[tenant]}
            start = perf_counter()
            response = client.post("/v1/chat",headers=headers,json={"question":"workload reference","mode":"hybrid"})
            assert response.status_code == 200, response.text
            data = response.json()
            assert not data["partial"] and tenant + " canary" in data["answer"]
            assert other + " canary" not in data["answer"]
            assert [h["source"] for h in data["evidence"]] == [tenant]
            return response.json()["request_id"], (perf_counter()-start)*1000

        with ThreadPoolExecutor(max_workers=4) as pool:
            samples = list(pool.map(query, range(120)))
        assert len({ident for ident,_ in samples}) == 120
        trace = client.get("/v2/traces/"+samples[0][0],headers={"Authorization":"Bearer "+tokens["alpha"]})
        assert trace.status_code == 200
        assert client.get("/v2/traces/"+samples[0][0],headers={"Authorization":"Bearer "+tokens["beta"]}).status_code == 404
        assert client.get("/ready").json()["status"] == "ready"
        latencies = sorted(ms for _,ms in samples)
        print("WORKLOAD_SUSTAINED",len(samples),"p95_ms",round(latencies[113],2))
