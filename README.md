# MultiModelRAG

Independent multimodal retrieval, evidence synthesis and structured analytics. The v0.7 release candidate supports local SQLite mode or a Docker Compose stack with PostgreSQL, Qdrant and Redis.

## Run the full local stack

```sh
python examples/compose_demo.py
docker compose --env-file .rag-platform/.env up -d --build --wait
```

Open [the intelligence workspace](http://127.0.0.1:8000) and enter the `RAG_API_TOKEN` from `.rag-platform/.env`. The demo includes synthetic inventory and handbook data. In [Intelligence Studio](http://127.0.0.1:8000/studio), select `docs` and queue an index refresh to exercise the distributed worker and semantic search. Groq and Ollama can be enabled through environment variables. The default Compose configuration uses local embedding inference and extractive answers.

See [workspace UI and runtime prompt versioning](docs/workspace.md), [operations](docs/operations.md), [architecture](docs/architecture.md), [release qualification](docs/production-qualification.md), and the [implementation roadmap](docs/production-roadmap.md). OpenAPI is exposed at `/docs` and `/openapi.json`.

## Run without Compose

Python 3.12+:

```sh
python -m venv .venv
# Linux/macOS/WSL:
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
python examples/bootstrap.py
```

Set the three environment variables printed by the bootstrap script (PowerShell: `$env:NAME = 'value'`; Bash: `export NAME='value'`). Then run:

```sh
python -m pytest -q
uvicorn ragcore.app:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000 and enter the generated token. Try "Notebook", "returns", or use the analytics panel to count products.

## Architecture

Browser → authenticated API → source-scoped registry → parallel connectors → lexical ranking / optional embedding reranking → optional model synthesis → evidence inspector.

- SQL: SQLite, PostgreSQL and MySQL using SQLAlchemy. Explicit table and column allowlists; bound search parameters; structured aggregates, never raw model-generated SQL.
- Files: text, Markdown, PDF text, CSV, JSON, image metadata/caption sidecars; optional actual image inputs to a vision-capable model. No scanned-PDF OCR or semantic image index.
- HTTP JSON: operator-approved HTTPS GET endpoint, optional environment-backed bearer token, bounded response. No arbitrary URL input or pagination yet.
- Extensions: installed Python packages can register a Connector subclass in the entry-point group multimodelrag.connectors; opt in by name in configuration. Plugins are trusted code, not a sandbox.
- Dynamic configuration: edit operator-owned JSON file atomically, then POST /admin/reload as admin. Sources and grants swap as a snapshot, old pools retire after outstanding leases. Single process only; coordinate reload across replicas.
- Per-principal source grants, bounded retrieval concurrency, partial-result reporting, request IDs, no raw exception messages on retrieval failures.

## Configuration

Example JSON (environment variable names, not credentials):

```json
{
  "users": {
    "operator": {"token_env": "ADMIN_TOKEN", "sources": ["db", "docs", "api"], "admin": true},
    "reader": {"token_env": "READER_TOKEN", "sources": ["docs"]}
  },
  "sources": {
    "db": {"kind": "sql", "url_env": "DATABASE_URL", "tables": {"products": ["name", "price"]}},
    "docs": {"kind": "files", "root": "/data/documents"},
    "api": {"kind": "http_json", "url": "https://api.example.org/items", "allowed_hosts": ["api.example.org"], "records_path": ["items"], "token_env": "SOURCE_TOKEN"}
  }
}
```

Set RAG_CONFIG to the absolute JSON path. Tokens must be unique and at least 24 characters. Use a read-only PostgreSQL/MySQL role with server-side statement timeouts, restricted schema/table grants and TLS. Example DSNs: postgresql+psycopg://... and mysql+pymysql://...

For optional OpenAI-compatible embedding or chat completions endpoints, set RAG_EMBED_URL / RAG_EMBED_MODEL / RAG_EMBED_KEY and RAG_LLM_URL / RAG_LLM_MODEL / RAG_LLM_KEY. URLs must be complete endpoint paths. Set allow_model_egress: true on every selected evidence source to permit sending its content; default is false. For image pixels also set allow_vision_egress: true and use a vision-capable model. Only selected image evidence is sent. External model errors fall back to lexical/extractive results. Citation IDs are checked, not factual entailment. Embeddings rerank a bounded candidate set, not a persistent semantic index.

## API

GET /health, GET /sources, POST /chat, POST /analytics, GET /images/{source}?ref=..., POST /admin/reload. All except health and static UI require bearer authentication. OpenAPI: /docs.

## Deployment and qualification

```sh
docker build -t multimodelrag .
```

Mount configuration and data read-only and inject secrets via your deployment secret manager. Use a TLS reverse proxy with request-size limits, per-principal rate limits, and outbound network allowlists (including DNS/IP enforcement). Do not expose this directly to the internet. See SECURITY.md.

CI runs Python 3.12/3.13 tests, builds and starts the container for authenticated HTTP retrieval, and exercises SQL connectors against disposable PostgreSQL and MySQL services. HTTP API and model-provider behaviors are mocked. Use TEST_POSTGRES_URL and TEST_MYSQL_URL only with disposable test databases: tests create and drop a dedicated fixture table. Before production: pin and audit dependencies, exercise live SQL/API/model integrations, add distributed authentication and quota management, persistent vector ingestion and incremental sync, load/chaos tests, tracing and evaluation, backup/recovery and a security review. No benchmark, external integration or enterprise certification is implied.


## Retrieval platform v1 (v0.3)
POST /v1/chat accepts mode auto/direct/semantic/image/trend/hybrid, authorized sources,
and optional typed direct/trend plans keyed by source. GET /v1/capabilities exposes the
source catalog and index status. POST /v1/index/{source} refreshes a bounded source snapshot;
DELETE clears the current generation. Index writes require admin and source egress opt-in.
Set RAG_INDEX_PATH to a writable persistent volume file; default is in-memory.
The exact-cosine SQLite vector store is intended for at most 1000 items per source;
it is not a scalable ANN service. Index payloads contain source data; secure and encrypt
the volume, purge retired configurations, and configure retention. A changed source
configuration/credential identity/model invalidates access to the prior generation;
old data remains on disk until operator cleanup. Refresh explicitly after data changes;
max index age defaults to 86400 seconds. Publication is atomic; unchanged payload embeddings
are reused. Provider model and credentials must be configured. The semantic tests use
a deterministic mock, not a measured production embedding model.

Direct plans execute selected columns, typed filters, sorting and limits. Trend plans
aggregate real SQL values over a half-open date window in day/week/month buckets.
No joins, arbitrary SQL, forecast or causal claims are implemented. The optional LLM planner
for direct/trend validates JSON against strict contracts; operator opt-in is required.
Without a plan, direct mode uses bounded keyword search; trend mode reports plan_required.
Image mode retrieves caption/metadata evidence; optional vision synthesis receives actual
pixels only with explicit image egress consent. It is not pixel-level similarity search.
Hybrid combines ranked evidence with reciprocal rank fusion and can include explicit
structured and trend results. Auto routes based on keywords/explicit plans; it is not
a fully autonomous planner. Review generated claims: citation IDs are not entailment checks.

Example direct request:
```json
{
  "question": "Show orders above 100",
  "mode": "direct",
  "sources": [
    "db"
  ],
  "direct": {
    "db": {
      "table": "orders",
      "columns": [
        "id",
        "total"
      ],
      "filters": [
        {
          "column": "total",
          "op": "gt",
          "value": 100
        }
      ],
      "sort": "total",
      "descending": true
    }
  }
}
```

## Real public data qualification

See [public data acceptance](docs/open-data-validation.md) for the USGS catalog and actual pretrained embedding test. Install `requirements-open-data.txt`, then run `python -m pytest -q -s tests/open_data_acceptance.py`. Set `RAG_EMBED_URL=local://fastembed` and `RAG_EMBED_MODEL=BAAI/bge-small-en-v1.5` to use the optional local provider. The separate GitHub Actions workflow runs these tests on actual public data.

## Groq intelligent agents

See [agent setup and live qualification](docs/llm-agents.md). Copy `.env.example` to the ignored `.env`, supply a fresh Groq key, and enable the schema-aware intent and grounded response agents. The manually dispatched live workflow requires the `GROQ_API_KEY` repository secret.

## Intelligence Studio and federation

See [enterprise extensions](docs/enterprise.md). The `/studio` interface, approved connector activation, relationship graph, bounded read-only workflows, chart data and owner-scoped retrieval traces are available in v0.4.

## Optional intelligence and credential-free model tests

See [v0.5 intelligence qualification](docs/intelligence-qualification.md) for visual retrieval, bounded correction, independent review, agentic workflows and Ollama fallback.

### Model usage and release hardening

Open **Observability** to inspect actual provider call outcomes, reported tokens,
operator-priced cost estimates and an administrator-only synthetic connection
test. See [runtime usage and scope](docs/workspace.md#live-provider-and-model-usage)
and [production controls](docs/operations.md#production-hardening-controls).
Weekly dependency-update proposals are checked by the same release gates.
