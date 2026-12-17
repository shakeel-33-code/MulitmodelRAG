"""Two hundred synthetic requests with independent record and relevance oracles."""

from collections import defaultdict
from datetime import date, timedelta
from hashlib import sha256
import json
from math import log2
import os
from pathlib import Path
from statistics import mean, median
from time import perf_counter
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import pytest
from sqlalchemy import Column, Date, Integer, MetaData, String, Table, create_engine

from ragcore.app import create_app


GROUPS = {"direct": 32, "keyword": 28, "semantic": 30, "visual": 20, "image": 10, "trend": 30, "hybrid": 25, "auto": 25}
CASES = [(mode, number) for mode, size in GROUPS.items() for number in range(1, size + 1)]
TOPICS = (
    "aquarium chiller", "cricket wicket", "carbon telescope", "pipe organ", "air compressor",
    "solar inverter", "piano tuning", "espresso grinder", "pottery kiln", "sailing compass",
    "robotic lawnmower", "bicycle derailleur", "sewing shuttle", "medical autoclave", "kayak buoyancy",
    "bee smoker", "thermocouple probe", "harmonica reed", "orchard pruning", "forest wildfire",
    "arc welding", "silk embroidery", "sourdough starter", "glacier crevasse", "medieval manuscript",
    "cello bow", "circuit breaker", "saltwater desalination", "parachute harness", "fungal culture",
)
K = 5


def identity(hit):
    if hit["source"] == "sales":
        return f"sale:{json.loads(hit['text'])['id']}"
    if hit["modality"] == "analytics":
        return "trend:metrics"
    if hit.get("image_ref"):
        return hit["image_ref"]
    return hit["ref"].split("#part=", 1)[0]


def relevance(expected, ranked):
    addresses = list(dict.fromkeys(ranked))[:K]
    positions = [rank for rank, label in enumerate(addresses, 1) if label in expected]
    dcg = sum(1 / log2(rank + 1) for rank in positions)
    ideal = sum(1 / log2(rank + 1) for rank in range(1, min(K, len(expected)) + 1))
    return {"recall_at_5": len(positions) / len(expected), "precision_at_5": len(positions) / K,
            "precision_ceiling_at_5": min(K, len(expected)) / K,
            "precision_returned": len(positions) / len(addresses) if addresses else 0,
            "reciprocal_rank": 1 / positions[0] if positions else 0, "ndcg_at_5": dcg / ideal}


def report(cases):
    groups = defaultdict(list)
    for result in cases:
        groups[result["mode"]].append(result)
    groups["overall"] = cases
    summary = {}
    for mode, results in groups.items():
        times = sorted(row["elapsed_ms"] for row in results)
        if not times:
            summary[mode] = {"questions": 0, "passed": 0}
            continue
        measures = ["recall_at_5", "precision_at_5", "precision_ceiling_at_5", "precision_returned", "reciprocal_rank", "ndcg_at_5", "answer_correct", "evidence_valid"]
        summary[mode] = {"questions": len(results), "passed": sum(row["passed"] for row in results),
                         "p50_ms": round(median(times), 2), "p95_ms": round(times[(95 * len(times) - 1) // 100], 2),
                         **{key: round(mean(row.get(key, 0) for row in results), 4) for key in measures}}
    print("BENCHMARK_SUMMARY", json.dumps(summary, sort_keys=True))
    path = os.getenv("RAG_BENCHMARK_REPORT")
    if path:
        Path(path).write_text(json.dumps({"summary": summary, "cases": cases}, indent=2), encoding="utf-8")


@pytest.fixture(scope="module")
def benchmark(tmp_path_factory):
    root = tmp_path_factory.mktemp("benchmark")
    synthetic = [{"id": i, "sku": f"product{i:03d}", "price": 18 + 7 * i,
                  "day": date(2026, 1, 1) + timedelta(days=(i - 1) % 15), "group_id": i % 3} for i in range(1, 49)]
    name = f"benchmark_{uuid4().hex[:8]}"
    table = Table(name, MetaData(), Column("id", Integer, primary_key=True), Column("sku", String(50)),
                  Column("price", Integer), Column("day", Date), Column("group_id", Integer))
    sql = os.getenv("TEST_POSTGRES_URL") or f"sqlite:///{root / 'sales.db'}"
    metrics = f"sqlite:///{root / 'metrics.db'}"
    engines = [create_engine(sql), create_engine(metrics)]
    for engine in engines:
        with engine.begin() as connection:
            table.create(connection)
            connection.execute(table.insert(), synthetic)
    token = uuid4().hex
    monkeypatch = pytest.MonkeyPatch()
    settings = {"BENCH_TOKEN": token, "BENCH_SALES_URL": sql, "BENCH_METRICS_URL": metrics,
                "RAG_EMBED_URL": "local://fastembed", "RAG_EMBED_MODEL": "BAAI/bge-small-en-v1.5",
                "RAG_INDEX_PATH": str(root / "vectors.db"), "RAG_STORAGE_NAMESPACE": uuid4().hex}
    if os.getenv("TEST_QDRANT_URL"):
        settings.update(RAG_QDRANT_URL=os.environ["TEST_QDRANT_URL"], RAG_STATE_URL=sql)
        if os.getenv("TEST_QDRANT_API_KEY"):
            settings["RAG_QDRANT_API_KEY"] = os.environ["TEST_QDRANT_API_KEY"]
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    for key in ("RAG_LLM_URL", "RAG_AGENT_ENABLED", "RAG_CORRECT_ENABLED", "RAG_VERIFY_ENABLED", "RAG_LOCAL_RERANK_MODEL"):
        monkeypatch.delenv(key, raising=False)

    dirs = {name: root / name for name in ("manuals", "concepts", "images", "labels")}
    for path in dirs.values():
        path.mkdir()
    content = {}
    for i in range(1, 33):
        filename = f"manual-{i:02d}.txt"
        content[filename] = f"Procedure guidecode{i:03d} requires {i + 2} forms for the release checklist."
        (dirs["manuals"] / filename).write_text(content[filename], encoding="utf-8")
    for i, topic in enumerate(TOPICS, 1):
        filename = f"concept-{i:02d}.txt"
        content[filename] = f"The {topic} is documented in specialist maintenance bulletin {i + 100}. It must be inspected before use."
        (dirs["concepts"] / filename).write_text(content[filename], encoding="utf-8")
    images = {}
    for i in range(1, 21):
        file = f"frame-{i:02d}.png"
        image = Image.new("RGB", (160, 160), "white")
        color = (i * 31 % 256, i * 67 % 256, i * 101 % 256)
        draw = ImageDraw.Draw(image)
        drawing = [draw.rectangle, draw.ellipse, draw.rounded_rectangle][i % 3]
        drawing((10 + i, 15 + i * 2, 132, 134), fill=color)
        image.save(dirs["images"] / file)
        images[file] = sha256((dirs["images"] / file).read_bytes()).hexdigest()
        if i <= 10:
            image.save(dirs["labels"] / file)
            (dirs["labels"] / f"{file}.caption.txt").write_text(f"Image token exhibitmarker{i:03d}", encoding="utf-8")
    sources = {
        "sales": {"kind": "sql", "url_env": "BENCH_SALES_URL", "tables": {name: ["id", "sku", "price", "day", "group_id"]}},
        "metrics": {"kind": "sql", "url_env": "BENCH_METRICS_URL", "tables": {name: ["id", "sku", "price", "day", "group_id"]}},
        **{label: {"kind": "files", "root": str(path)} for label, path in dirs.items()},
    }
    sources["concepts"].update(allow_model_egress=True)
    sources["images"].update(allow_visual_index=True)
    config = {"users": {"bench": {"token_env": "BENCH_TOKEN", "admin": True, "sources": list(sources)}}, "sources": sources}
    completed = []
    try:
        with TestClient(create_app(config)) as client:
            client.headers["Authorization"] = f"Bearer {token}"
            indexed = client.post("/v1/index/concepts")
            assert indexed.status_code == 200 and indexed.json()["items"] == len(TOPICS), indexed.text
            if "RAG_QDRANT_URL" in settings:
                indexed = client.post("/v2/visual/index/images")
                assert indexed.status_code == 200 and indexed.json()["items"] == 20, indexed.text
            yield client, synthetic, name, content, images, completed
    finally:
        report(completed)
        monkeypatch.undo()
        for engine in engines:
            table.drop(engine)
            engine.dispose()


@pytest.mark.parametrize("mode,n", CASES, ids=[f"{mode}-{n:02d}" for mode, n in CASES])
def test_independent_retrieval_oracle(benchmark, mode, n):
    client, dataset, table, documents, images, completed = benchmark
    execute = mode if mode != "auto" else ("direct", "trend", "semantic", "image", "keyword")[(n - 1) % 5]
    row = dataset[n - 1]
    reference = f"frame-{(n - 1) % 10 + 1:02d}.png"
    manual = f"manual-{n:02d}.txt"
    question = f"Which records match {row['sku']}?"
    path = "/v1/chat"
    body = {"mode": execute, "limit": K}
    expected_rows = None
    expected_periods = None
    if execute in {"direct", "hybrid"}:
        expected_rows = [{field: row[field] for field in ("id", "sku", "price")}]
        body.update(sources=["sales"], direct={"sales": {"table": table, "columns": ["id", "sku", "price"],
                                                        "filters": [{"column": "id", "op": "eq", "value": n}]}})
        expected = {f"sale:{n}"}
        if execute == "hybrid":
            question += f" Include the release procedure guidecode{n:03d}."
            body["sources"].append("manuals")
            expected.add(manual)
    elif execute == "trend":
        start = date(2026, 1, 1) + timedelta(days=n % 8)
        end = start + timedelta(days=3 + (n % 4))
        totals = defaultdict(int)
        for item in dataset:
            if start <= item["day"] < end and item["group_id"] == n % 3:
                totals[item["day"].isoformat()] += item["price"]
        expected_periods = [{"period": day, "value": total} for day, total in sorted(totals.items())]
        assert expected_periods
        question = f"What was the sales trend for group {n % 3} from {start} up to {end}?"
        body.update(sources=["metrics"], trend={"metrics": {"table": table, "time_column": "day", "operation": "sum",
                    "metric": "price", "start": start.isoformat(), "end": end.isoformat(),
                    "filters": [{"column": "group_id", "op": "eq", "value": n % 3}]}})
        expected = {"trend:metrics"}
    elif execute == "semantic":
        question = f"Which document covers inspections for a {TOPICS[n - 1]}? Find similar maintenance guidance."
        body.update(sources=["concepts"])
        expected = {f"concept-{n:02d}.txt"}
    elif execute == "visual":
        path = "/v2/visual"
        reference = f"frame-{n:02d}.png"
        question = f"Which image is visually closest to {reference}?"
        body = {"source": "images", "reference": reference, "limit": K}
        expected = {reference}
    elif execute == "image":
        question = f"Show the image tagged exhibitmarker{(n - 1) % 10 + 1:03d}."
        body.update(sources=["labels"])
        expected = {reference}
    else:
        question = f"How many forms are required by guidecode{n:03d}?"
        body.update(sources=["manuals"])
        expected = {manual}
        if mode == "keyword":
            path = "/chat"
            body.pop("mode")
    if mode == "auto":
        body["mode"] = "auto"
    if execute != "visual":
        body["question"] = question

    start = perf_counter()
    response = client.post(path, json=body)
    measured = {"id": f"{mode}-{n:02d}", "mode": mode, "question": question,
                "elapsed_ms": (perf_counter() - start) * 1000, "passed": False}
    completed.append(measured)
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result.get("partial", False), result
    if mode == "auto":
        assert result["mode"] == ("hybrid" if execute == "keyword" else execute), result
    retrieved = [identity(hit) for hit in result["evidence"]]
    measured.update(relevance(expected, retrieved), expected=sorted(expected), retrieved=retrieved)
    verified = True
    for hit in result["evidence"]:
        if path == "/v1/chat":
            payload = json.dumps({"ref": hit["ref"], "text": hit["text"]}, sort_keys=True, separators=(",", ":"))
            verified &= hit["provenance"]["content_sha256"] == sha256(payload.encode()).hexdigest()
        label = identity(hit)
        if label in documents:
            verified &= hit["text"] == documents[label]
        if label in images:
            content = client.get(f"/images/{hit['source']}", params={"ref": label}).content
            verified &= sha256(content).hexdigest() == images[label]
    measured["evidence_valid"] = verified
    assert verified, result
    assert expected <= set(retrieved), result
    if expected_rows is not None:
        assert result["records"][0]["rows"] == expected_rows, result
        assert row["sku"] in result["answer"]
    if expected_periods is not None:
        assert result["analytics"][0]["rows"] == expected_periods, result
        assert expected_periods[0]["period"] in result["answer"]
    if execute == "visual":
        assert retrieved[0] == reference, result
    else:
        assert "[E1]" in result["answer"]
        assert all(documents[label] in result["answer"] for label in expected if label in documents)
    measured.update(answer_correct=True, passed=True)
