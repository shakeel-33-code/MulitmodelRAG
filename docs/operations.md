# Operating the platform locally

Use `RAG_CONFIG` for the trusted source and user grants file. Source URLs and tokens are obtained through the referenced environment variables. Start Uvicorn with `--env-file .env` for local development and bind to loopback. Keep the `.env` file outside the container image and inject deployment secrets at runtime.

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
