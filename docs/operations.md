# Operating the platform locally

Use `RAG_CONFIG` for the trusted source and user grants file. Source URLs and tokens are obtained through the referenced environment variables. Start Uvicorn with `--env-file .env` for local development and bind to loopback. Keep the `.env` file outside the container image and inject deployment secrets at runtime.

## Docker Compose

Run `python examples/compose_demo.py`, then `docker compose --env-file .rag-platform/.env up -d --build --wait`. The script creates synthetic read-only source data, a writable configuration directory for the Studio, and random local credentials. Set `RAG_HTTP_PORT` to change the loopback port. Use the generated `RAG_API_TOKEN` at `/` or `/studio`.

Run `python tests/compose_smoke.py` to exercise application startup, authentication, lexical retrieval, the distributed worker and real semantic search in the demo. Pass `--url` when the stack uses a different port.

The API and worker share the trusted source configuration. The API is the single configuration writer. Keep source inputs mounted read-only and limit configuration directory writes to the application publisher and authorized operator. PostgreSQL, Qdrant and Redis have named volumes and no published host ports in this profile. The optional local model packages and initial model downloads can be disabled with `RAG_INSTALL_LOCAL_MODELS=false` when using external embedding inference or typed retrieval only.

To configure Groq, set the provider URL, model IDs, `GROQ_API_KEY`, and `RAG_AGENT_ENABLED` in the runtime env file. To use Ollama, set its reachable OpenAI-compatible completion URL and available model IDs. From a container, address a service on the Compose network by service name or use the host bridge that your Docker installation exposes. Keep `allow_model_egress` limited to approved sources even when testing. [Groq API setup](llm-agents.md)

## Durable application state

Set `RAG_STATE_URL=sqlite:///./rag-state.db` for a single-instance deployment or supply a PostgreSQL DSN for shared state. Use an application-state role and database separate from the read-only source connectors. The app applies numbered schema migrations on startup under a database lock. Stop the app before backing up local SQLite with the SQLite backup API. Take PostgreSQL backups with `pg_dump` and verify imports with `pg_restore` against a separate database before replacing stored data.

With durable state enabled, `/v2/audit` lists the acting administrator's tenant audit events. Audit events include actor, tenant, route template, status and duration. Successful retrieval traces remain available across restarts to their owners with current grants. Prompts, request bodies and source values are absent from these logs and traces. Audit retention is 30 days and retrieval trace retention is one hour. Expired records are pruned on audit writes. Without a state DSN, retrieval traces and schema observations remain process-local.

## Health and tracing

Use `/health` for process liveness and `/ready` for startup and the configured state database. When state storage becomes unavailable, readiness returns HTTP 503. Retrieval can still return data from sources and writes a safe diagnostic when it cannot record a trace or audit event. `RAG_HTTP_MAX_BODY_BYTES` defaults to 2 MiB, with a 15-second body deadline. Source SQL `statement_timeout_ms` defaults to 10 seconds.

Set `OTEL_EXPORTER_OTLP_ENDPOINT` to the base URL of an OTLP HTTP receiver or `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` to the full traces URL. Use `OTEL_EXPORTER_OTLP_HEADERS` for collector authentication when required. External tracing is enabled only with a configured endpoint. HTTP spans carry route names and status codes. Run Uvicorn with `--no-access-log` when using the structured request logger to avoid duplicate access events.

## Vector indexing and the cache

Set `RAG_QDRANT_URL`, `RAG_QDRANT_API_KEY` and `RAG_STATE_URL` to enable Qdrant. Keep Qdrant on a private, authenticated network and use HTTPS when it crosses hosts. Set `RAG_STORAGE_NAMESPACE` to a consistent deployment ID across all instances sharing state. Isolated deployments sharing the same Qdrant or Redis instances need distinct namespaces. With no Qdrant URL, the existing SQLite dense index is selected by `RAG_INDEX_PATH`.

An authenticated source administrator refreshes a source through `POST /v1/index/{source}`. Refreshes scan a bounded snapshot, derive stable content IDs and reuse matching vectors. Qdrant stages each refresh in a new collection. The revision in the state database changes only after Qdrant confirms the upload. Searches resolve exactly one revision. Clearing an index makes the previous collection unavailable to new searches. Retired collections are eligible for deletion after 15 minutes so active requests can finish. Take backups of the state database and Qdrant storage from a quiescent deployment.

`RAG_REDIS_URL` enables a short-lived embedding cache. The default TTL is 3,600 seconds. Keys hash the deployment, source, provider and input. Values contain normalized vectors. An unreachable Redis instance bypasses the cache and retrieval continues if the embedding provider and vector backend are available. `/ready` reports a degraded vector backend while the separately available retrieval modes continue to serve requests.

## Distributed ingestion

Use one or more `python -m ragcore.worker --env-file .env` processes with the same trusted `RAG_CONFIG`, state DSN, embedding configuration, Qdrant URL and storage namespace as the API. Use PostgreSQL for workers on multiple hosts. Mount source files at consistent read-only paths. `--once` claims at most one pending job for local troubleshooting.

Queue a refresh at `POST /v2/ingestion/{source}` as an administrator for that source. Use `Idempotency-Key` to replay the same job for up to the seven-day job retention period. A different key during an active refresh returns HTTP 409. Inspect authorized jobs at `GET /v2/ingestion/jobs` or `GET /v2/ingestion/jobs/{id}`. Workers renew a 60-second lease, retry eligible failures up to three attempts and reclaim expired jobs. The publication transaction checks lease ownership and records job completion together with the live index revision.

Set `sync_interval_seconds` on a source to schedule bounded refreshes. The supported range is 60 to 86,400 seconds, and zero disables scheduling. Workers retain existing embeddings for unchanged content and remove deleted items from the visible revision. The source is still enumerated during refresh. Use the returned `bounded` flag to detect a snapshot at the configured item cap. Workers also prune retired collections after their grace period and completed job records after seven days. After an abrupt stop during upload, compare collections against the state's manifests and retirement records before deleting an orphan collection.

## Backup and recovery

Quiesce the API and workers with `docker compose --env-file .rag-platform/.env stop api worker`. Keep a copy of the operator configuration and source snapshots with the application-state and vector backups. The Redis cache can be repopulated. Keep credentials in a separate secret store and treat backups as sensitive.

```sh
docker compose --env-file .rag-platform/.env exec -T postgres pg_dump -U rag_state -d rag_state -Fc -f /tmp/rag-state.dump
docker compose --env-file .rag-platform/.env cp postgres:/tmp/rag-state.dump .rag-platform/rag-state.dump
docker compose --env-file .rag-platform/.env exec -T postgres createdb -U rag_state rag_restore_check
docker compose --env-file .rag-platform/.env exec -T postgres pg_restore --exit-on-error -U rag_state -d rag_restore_check /tmp/rag-state.dump
docker compose --env-file .rag-platform/.env exec -T postgres psql -U rag_state -d rag_restore_check -c 'SELECT version FROM rag_schema_versions ORDER BY version'
```

Take a storage snapshot of the stopped Qdrant volume or save its collection snapshots at the same application-state checkpoint. Restore to an isolated project first, compare manifest collection names with Qdrant, run an authenticated evidence query and verify audit, job and workspace state before using the restore. If vector storage is unavailable, restore PostgreSQL, start with fresh Qdrant storage and enqueue refreshes for the required sources. [Qdrant snapshots](https://qdrant.tech/documentation/concepts/snapshots/)

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Readiness returns 503 | Verify the state DSN and PostgreSQL health. The application must be able to apply migrations. |
| Readiness is degraded | Check the named dependency. Verify Qdrant's URL and key or Redis cache connectivity. Direct and lexical retrieval remain available. |
| An ingestion job stays queued | Check that a worker uses the API's state DSN, deployment namespace, source paths and embedding configuration. Inspect the job status and worker logs. |
| An ingestion job retries | Read its diagnostic metadata. Verify upstream availability, model downloads and scope configuration. Source or grant changes require a new authorization decision. |
| A source returns HTTP 404 | Check the user's current tenant and source grants. |
| Model processing falls back | Check the configured provider, model ID and credentials. Inspect `planner`, `generation` and `diagnostics` in the response. |
| Requests get 429 under load | Check the configured server and source capacity. Reduce per-client concurrency or size the deployment for the workload. |

## Production hardening controls

- `RAG_PROVIDER_CONCURRENCY` (default eight, range one to 32) bounds simultaneous
  remote provider calls in each API process. Excess calls are rejected inside
  the gateway; the existing RAG synthesis path returns extractive evidence
  rather than retrying a saturated or unavailable provider. This is not a
  distributed quota across processes; use provider quotas and ingress rate limits.
- `RAG_MODEL_PRICES_JSON` optionally maps the exact configured model ID to
  `{"input": number, "output": number}` in USD per million tokens. Supply actual
  rates from the provider and update them deliberately. Historical estimates
  keep the rate applied at call time. Unknown prices and missing usage are
  visible, not treated as free requests.
- The state store adds migration 5 for usage records. Back up PostgreSQL or SQLite
  before deployment; rolling the application backward past a schema migration
  requires restoring a compatible state checkpoint. The existing migration lock
  serializes startup across API and worker processes.
- The model gateway uses bounded response reads, no redirects or environment
  proxies, provider status classification and metadata-only child OTLP spans.
  Configure an external collector for cross-service tracing.
- Run the main release gates in Actions, then the separate Groq live qualification
  using the repository Actions secret `GROQ_API_KEY`. It tests actual synthesized
  SQL, document retrieval, cross-source workflow, corrected retrieval, independent
  review and reported provider token usage. Do not commit or paste the key.
- For a fresh staging deployment run the Compose smoke script, then use the
  Observability provider probe and verify the returned citation on an approved
  synthetic data source. A provider probe alone is not evidence of correct RAG.
- Dependabot proposes weekly grouped Python and GitHub Actions updates. Review
  the diffs and wait for all verification, infrastructure, security and browser
  gates before merging; updates are not blindly auto-merged.

Use an isolated staging deployment with the same image and settings before
promoting. No cloud deployment or independent penetration test is implied by CI.
