# v0.7 release qualification

## Capability status

| Capability | Implemented and qualified scope |
| --- | --- |
| Connector Studio and adapters | Approved template activation and dynamic Python entry points. Actual PostgreSQL, MySQL, SQLite, file and USGS HTTPS reads. Chromium qualified template activation and persistence. |
| Automatic schema intelligence | Authorized SQL reflection, foreign keys, live profiles, sampled file and API fields, and persisted schema drift observations. |
| Persistent Qdrant vector search | Immutable text and CLIP snapshots, atomic publish, tenant/source scope, reuse of matching content vectors, deletion and restart checks. Standalone SQLite remains available. |
| Incremental synchronization and workers | Scheduled bounded snapshot refreshes and idempotent requests. Two separate worker processes completed distinct jobs and recovered an expired lease. |
| Redis | Vector cache with expiry and bounded fallback. Actual Redis keys and recovery across restart were checked. |
| Multitenancy, privacy and governance | Tenant source grants, owner-scoped traces and BI, administrator gates, validated public HTTPS targets, read-only SQL sessions, bounded body ingestion, and opt-in pattern masking. |
| Observability and audit | Metadata-only structured request logs, persistent tenant audit, health and readiness, and an actual OTLP HTTP protobuf export. |
| Retrieval and ranking | Direct SQL, keyword, real BGE semantic search, hybrid, image metadata, native CLIP search, analytical trends and automatic routing. Actual MiniLM cross-encoder re-ranked hybrid candidates. |
| Cross-database and graph intelligence | Typed joins across PostgreSQL and SQLite, allowlisted schema relationships, and persisted graph revisions built from observed matching keys. |
| Correction and agents | Configurable deterministic aliases and a bounded model rewrite. Live Groq and Ollama planning and generation passed. Groq also passed a typed multi-source agent workflow. |
| Verification and provenance | Deterministic fresh structured reads, exact evidence digest verification, source references, and optional LLM evidence review. Digests verify returned payload integrity. |
| BI and advanced statistics | Durable conversations, typed refresh and follow-up actions, charts, quartiles, median absolute deviation, linear slope and observed-period comparisons. |
| Management and evaluation | Source dashboard, ranked trace debugger, visual search, persistent evaluation runs and independently computed retrieval metrics. |
| Deployment | Pinned runtime dependencies, model constraints and input image digests. Docker Compose with persistent services, migrations, generated local credentials and CI definitions for service, browser and security checks. |

## Measured release gates

These results came from the local Windows workspace, its Linux Docker engine and a loopback Chromium instance. The GitHub workflows are configured for repeat execution. Remote workflow results require running the branch on GitHub.

| Gate | Measured result |
| --- | --- |
| Initial baseline | 53 passed and two external SQL tests skipped. |
| Full regression | 69 passed with real PostgreSQL and MySQL enabled. |
| Real infrastructure | Three live checks passed against PostgreSQL, Qdrant and Redis, including real BGE and persistent CLIP. They verified scheduled resync, preservation of the last good index after a malformed source update, and retrieval during Qdrant and Redis outages. PostgreSQL and MySQL connector cases executed with real services. |
| Restart recovery | A PostgreSQL, Qdrant and Redis service restart preserved two completed jobs, two active collections and nine cache entries. |
| Public-data regression | Seven acceptance checks and all 50 questions passed with actual USGS data and BGE embeddings. The downloaded ShakeMap was checked by digest. |
| Local ranking | One real MiniLM hybrid ranking check passed. |
| Groq | Three live tests passed across synthetic SQL, document retrieval, a typed cross-database join, query correction and independent model review. |
| Ollama | One live Qwen2.5 3B test passed with schema-constrained planning and grounded citation selection. |
| Chromium | One actual browser workflow passed through authentication, retrieval, connector activation, schema inspection, BI, evaluation and trace inspection. |
| Concurrent workload | 24 requests at concurrency four completed. One 40-request burst at concurrency 20 returned eight HTTP 200 and 32 HTTP 429 responses, with 172.56 ms p95 across the burst. Health remained available. |
| Compose | The Linux Python 3.12 image built and the full stack started. The API answered an authenticated lexical query, the worker published Qdrant evidence, and the subsequent semantic query cited the indexed handbook. |
| Database restore | Restored a PostgreSQL custom dump into a separate database and independently read four migration revisions, one completed job and one active Qdrant manifest. |
| Qdrant restore | Restored a snapshot with a SHA-256 archive check into a new disposable collection. All 20 point IDs, vectors and payloads matched independently retrieved originals. |
| Python dependency security | Upgraded Pillow to 13.0.0 after the scan flagged 42 advisory records in 12.3.0. The repeat dependency audit found no known vulnerabilities. [Pillow security fixes](https://github.com/python-pillow/Pillow/blob/main/docs/releasenotes/13.0.0.rst) |

## Independent 200-question retrieval benchmark

Run `python -m pytest -q -s tests/retrieval_benchmark.py` with `requirements-open-data.txt`. For the qualified setup, configure `TEST_POSTGRES_URL`, `TEST_QDRANT_URL`, and `TEST_QDRANT_API_KEY` for disposable services. Set `RAG_BENCHMARK_REPORT` to retain the JSON summary and per-question observations. The run used PostgreSQL and SQLite data, synthetic manuals, real BGE semantic inference, metadata image search and real CLIP image-to-image search in Qdrant. The mode oracles compare Python-derived rows and periods, expected source documents, original image bytes and evidence digests. Some automatic, direct and trend requests include typed plans.

| Mode | Passed | Recall@5 | Precision@5 | MRR | nDCG@5 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Direct database | 32/32 | 1.000 | 0.200 | 1.000 | 1.000 | 20.45 | 28.03 |
| Keyword | 28/28 | 1.000 | 0.200 | 1.000 | 1.000 | 26.15 | 45.15 |
| Semantic | 30/30 | 1.000 | 0.200 | 1.000 | 1.000 | 48.40 | 82.32 |
| Native visual | 20/20 | 1.000 | 0.200 | 1.000 | 1.000 | 26.86 | 62.15 |
| Metadata image | 10/10 | 1.000 | 0.200 | 1.000 | 1.000 | 35.26 | 65.82 |
| Analytical trend | 30/30 | 1.000 | 0.200 | 1.000 | 1.000 | 15.81 | 19.13 |
| Hybrid | 25/25 | 1.000 | 0.400 | 1.000 | 1.000 | 39.82 | 65.17 |
| Automatic routing | 25/25 | 1.000 | 0.200 | 1.000 | 1.000 | 34.69 | 43.79 |
| Overall | 200/200 | 1.000 | 0.225 | 1.000 | 1.000 | 28.09 | 67.15 |

Answer correctness and evidence validity both measured 200/200 for the fixture predicates. Precision@5 uses a fixed denominator of five. Most cases define one relevant result and hybrid cases define two. The benchmark exercises predefined synthetic conditions and excludes generative LLMs, indexing latency, cold model downloads, and production concurrency. Provider qualification and the load run are separate gates.

## Bugs found and fixed

- Groq sometimes emitted valid evidence IDs in alternate brackets. The response path now normalizes those formats before validating evidence IDs. The planner also routes unindexed document questions to keyword retrieval.
- The prior hostname check left a gap between name validation and connection. The HTTPS adapter now uses a checked public IP while preserving TLS certificate validation.
- PII masking covered generated responses and missed remote embedding inputs. Embedding publication, queries and legacy reranking now use the same source policy.
- A PostgreSQL first-schema-observation test exposed a row-count assumption. The migration-backed state operation uses `RETURNING` to detect the first observation.
- Backend recovery initially used cached Docker loopback ports. The probe refreshed the assigned ports and verified the same durable records.
- The first benchmark run failed before any question because its HTTP client used an unsupported header update call. The harness now sets the header through the mapping interface and reports empty setup runs safely.
- Ollama's initial plan used a table name as a source ID, and the initial generated answer omitted evidence citations. Schema-constrained output now limits source identifiers and citation choices before the usual application checks. The date pattern uses a numeric character range supported by the local schema grammar. Groq GPT-OSS also uses citation-constrained output after a live workflow returned an uncited answer.
- The dependency audit flagged Pillow 12.3.0. Upgrading to 13.0.0 cleared the scan, and the visual benchmark and Chromium workflow passed after the upgrade.

## Release boundaries

Deployment qualification remains specific to the synthetic and public-data cases above. The reference topology has one configuration writer and static operator-managed bearer credentials. A customer rollout needs a trusted identity gateway, approved row-level source policies, retention policy review, workload sizing, and independent security review. Synchronization uses bounded snapshots, and the knowledge graph uses observed approved keys. Evidence digest checks establish payload integrity, and verification of unrestricted prose remains a model-dependent check. Review provider limits and model licensing for a deployment's context.
