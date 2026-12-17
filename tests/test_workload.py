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
