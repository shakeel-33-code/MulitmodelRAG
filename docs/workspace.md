# Intelligence workspace

The default route `/` hosts the dependency-free, responsive workspace, using the existing
authenticated API. The earlier chat and Studio remain available at `/classic` and
`/studio`. Authentication uses the existing Bearer token; the new UI keeps it only in
memory and clears workspace data on logout. Do not deploy directly to the internet:
use a trusted identity gateway, HTTPS, source-level and database-side authorization.

## Launch and qualify

Run the existing local setup or `python examples/compose_demo.py` followed by
`docker compose --env-file .rag-platform/.env up -d --build --wait`. Open the app
at http://127.0.0.1:8000 and connect using the generated access token.

- Chat: explicit automatic, direct, semantic, keyword/legacy, image, trend and hybrid
  retrieval; choose sources and evidence count; optional typed plans, citations,
  authenticated image previews, evidence integrity check, records and trends.
- Connectors: current index status, source health/schema, table profiles, approved
  template activation, synchronous index refresh and asynchronous jobs, admin reload.
- Visual, graphs, agent workflows: native CLIP search, visual index publication,
  authorized relationships, path finding, bounded observed-key graphs, and
  explicit or model-planned workflows.
- Analytics and evaluation: typed chart and statistics operations, aggregate
  queries, durable BI sessions, manually supplied retrieval judgments and saved metrics.
- Observability: actual readiness, recent bounded audit samples, request ID lookup,
  owner-scoped trace, measured planning/retrieval/correction/response durations,
  ranking and evidence hashes. OTLP must be configured separately; this is not a
  full hosted OTLP collector or cost/token analytics suite.
- Governance: tenant and authorized source inventory, fresh-read verification.
- Settings: runtime model, planning, correction, verification, generation, output
  formats, response temperature/tokens, model timeout, retrieval timeout, reranking, and default retrieval path/limit; protected baseline system
  prompts plus editable tenant instructions for six agent stages.

## Runtime versions and policy

`GET /v3/control` returns tenant-scoped effective settings, approved model IDs,
protected base prompts, configuration-presence flags and retained version history.
Never put secrets or sensitive contents into custom instructions/version notes.
The operator can set `RAG_ALLOWED_LLM_MODELS` to a comma-separated extra model list.
Provider URLs, credentials, host allowlists, source configuration, identity/grants,
image egress and embedding/index settings remain operator-controlled. Runtime policy
does not override source restrictions or typed execution validation.

Administrators may PUT a full policy and expected revision to `/v3/control`.
Saving activates a new revision by an optimistic transaction in shared state.
POST `/v3/control/restore` with an expected revision and retained version creates a
new active revision rather than rewriting history. The last 25 versions are retained,
including the initial environment baseline if still within the retention window.
Concurrent changes return HTTP 409. Without `RAG_STATE_URL`, the UI is read-only.
The policy is read per authenticated request and propagated into retrieval executor
tasks without mutating environment variables. If policy storage fails, model calls
are disabled for that request; deterministic retrieval remains available.

The frontend does not simulate service metrics. Model execution still depends on
provider connectivity, model compatibility, and source egress grants. The browser
holds the current chat transcript in memory only; durable BI conversations use the
existing backend. The UI does not imply WCAG certification or production load guarantees.

## Tests

```sh
python -m pytest -q
python -m pip install -r requirements-browser.txt
python -m playwright install --with-deps chromium
python -m pytest -q tests/browser_workflows.py
```

The critical browser suite covers authenticated retrieval, verification, traces,
prompt saves and restoration, connectors, analytics, evaluation and navigation.
The backend control tests cover denied edits, stale revisions, tenant scope, restart
persistence, protected instructions, worker-context propagation and generation disable.
