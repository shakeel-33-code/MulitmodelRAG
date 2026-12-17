"""Run after starting the Compose demo to qualify the API and worker together."""

import argparse
import json
from pathlib import Path
from time import monotonic, sleep
from urllib.request import Request, urlopen
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--env-file", default=".rag-platform/.env")
    args = parser.parse_args()
    token = next(line.split("=", 1)[1] for line in Path(args.env_file).read_text(encoding="utf-8").splitlines()
                 if line.startswith("RAG_API_TOKEN="))

    def request(path, data=None, headers=None):
        fields = {"Authorization": f"Bearer {token}", **(headers or {})}
        body = None
        if data is not None:
            fields["Content-Type"] = "application/json"
            body = json.dumps(data).encode()
        with urlopen(Request(f"{args.url.rstrip('/')}{path}", data=body, headers=fields), timeout=30) as response:
            return json.load(response)

    deadline = monotonic() + 30
    readiness = request("/ready")
    while readiness.get("status") == "degraded" and monotonic() < deadline:
        sleep(1)
        readiness = request("/ready")
    assert readiness == {"status": "ready"}, readiness
    answer = request("/v1/chat", {"question": "What is the returns policy?", "sources": ["docs"]})
    assert "30 days" in answer["answer"] and not answer["partial"], answer
    evidence = [{key: hit[key] for key in ("id", "source", "ref", "text")} for hit in answer["evidence"]]
    verified = request("/v2/verify/evidence", {"request_id": answer["request_id"],
                                               "answer": answer["answer"], "evidence": evidence})
    assert verified["verified"], verified
    direct = request("/v1/chat", {"question":"Find Lamp", "mode":"direct", "sources":["inventory"],
                "direct":{"inventory":{"table":"products","columns":["name","price"],
                                        "filters":[{"column":"name","op":"eq","value":"Lamp"}]}}})
    assert direct["records"][0]["rows"] == [{"name":"Lamp","price":40}] and not direct["partial"], direct
    assert request("/v3/model-usage")["scope"] == "tenant"
    job = request("/v2/ingestion/docs", {}, {"Idempotency-Key": f"release-{uuid4().hex}"})
    deadline = monotonic() + 180
    while monotonic() < deadline:
        job = request(f"/v2/ingestion/jobs/{job['id']}")
        if job["state"] in {"succeeded", "failed"}:
            break
        sleep(1)
    assert job["state"] == "succeeded", job
    answer = request("/v1/chat", {"question": "When can I return a purchase?", "mode": "semantic", "sources": ["docs"]})
    assert "30 days" in answer["answer"] and answer["evidence"][0]["provenance"]["index_built_at"] and not answer["partial"], answer
    print("Compose retrieval and worker publication qualified.")


if __name__ == "__main__":
    main()
