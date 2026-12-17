# Production implementation and qualification

## Baseline

The audit started from `61f8373` and the working tree contained six previously verified Groq changes. The 12-commit history starts with the independent application. Text searches of tracked files and history found no Mirador business logic, application imports, or dependencies. The local `.env` and demo data are ignored. The baseline suite on Windows and Python 3.11 returned 53 passes and two skips for external SQL services. The prior live Groq qualification passed SQLite and document retrieval against GPT-OSS 120B. Docker Engine 29.5.3 is available through the local daemon. Existing CI definitions cover Python 3.12 and 3.13, a container smoke test, PostgreSQL and MySQL, a public USGS suite, and separate opt-in model workflows. Those historical workflow definitions are not evidence that they passed during this audit.

The current runtime is a modular FastAPI service. An authenticated request leases a configuration snapshot, resolves source grants, and runs bounded retrieval tasks through connector contracts. SQLAlchemy reads use typed plans and allowlisted fields. The file and HTTP adapters provide lexical candidates, and the SQLite dense index provides source-scoped cosine search. The orchestrator fuses evidence before optional model synthesis. Keep this path available for standalone deployments.

## Findings and acceptance by capability

| Capability | Audit finding | Acceptance for this program |
| --- | --- | --- |
| Connector Studio and adapters | Built-in SQL, file and HTTPS adapters and approved entry points work. Studio activates pre-approved templates through single-process JSON mutation. | Validate configurations, probe authorized sources, persist activation safely and exercise the real UI and adapter contracts. |
| Automatic schema intelligence | SQL reflection and sample profiling work. Drift baselines are process-local and file/API schema coverage is limited. | Persist drift observations, expose fields and availability in the dashboard and validate changes after restart. |
| Vector indexing and sync | SQLite uses bounded snapshot replacement and reuses some unchanged vectors. It scans candidates for every dense search and has no distributed publication. | Add a selectable real Qdrant backend with tenant isolation, atomic generation publication, unchanged-vector reuse, deletion handling and restart verification. |
| Distributed workers | HTTP routes perform ingestion inline. Request timeout does not stop an active worker thread. | Add durable jobs with bounded retries, leases and ownership checks. Verify parallel claims, recovery after interruption and failed publication. |
| Redis cache | No Redis integration. | Cache versioned embedding computations with TTL, namespace isolation and bounded failure fallback. Exercise unavailable and recovered Redis. |
| Multitenancy | Tenant source grants are checked against trusted JSON. API tokens are static and revocation depends on reload. | Maintain fail-closed grants across storage, jobs, traces and sessions. Document identity and database policy boundaries. |
| Observability and audit | Request IDs and in-memory traces exist. OpenTelemetry, structured operational logs and durable access audit are absent. | Expose readiness and record safe request metadata, operational traces and authorized audit events. Verify errors and state across restart. |
| Direct, keyword, semantic, hybrid, image and analytics | Typed SQL and multiple retrieval paths work. Native image search lives on a separate endpoint and recomputes from bounded file enumeration. | Preserve results and route contracts. Integrate index-aware image retrieval, rank appropriately and verify returned values independently. |
| Advanced reranking | Legacy reranking uses embedding cosine. The versioned path uses reciprocal-rank fusion. | Add an optional local relevance model behind the existing fusion path with coverage and fallback tests. |
| Cross-database intelligence and graphs | Explicit typed joins, approved cross-source edges and discovered single-column foreign keys work. No entity graph lifecycle. | Qualify across real database dialects and expose provenance-backed, scoped graph updates and navigation. |
| Self-correcting and multi-step retrieval | Optional model rewrites once for no evidence. A separate model plans a bounded typed join workflow. | Qualify recovery and partial failures and provide a deterministic path through authorized plans. |
| Verification and provenance | Structured verification compares rows with fresh typed reads. Citations are ID-checked. Provenance digests use returned text and references. | Verify evidence against declared source and payload, retain scope through all paths and test rejected outputs. |
| Conversational BI and statistics | Explicit workflows and descriptive time-series summaries exist. No conversation persistence or follow-up state. | Persist owner-scoped BI conversations and independently check typed operations, follow-ups and advanced statistics. |
| Dashboards, debugger and evaluation | Studio renders several controls and process-local trace JSON. Metrics omit nDCG and independent answer checks. | Exercise actual browser workflows and persist source, trace and evaluation state. Report relevance, correctness, evidence validity and latency. |
| Production operations | Single image and several CI workflows exist. Dependencies use ranges. No Compose, migration lifecycle or backup rehearsal. | Qualify reproducible Compose, storage and migrations, readiness, dependency checks, security checks and recovery instructions. |

HTTPS connector hostname allowlists currently leave DNS resolution and connection unbound. Embedding ingestion, dense query and legacy reranking can send unsanitized text even when a source enables model PII masking. PostgreSQL and MySQL rely on operator-owned read-only credentials and database statement limits. The app does not currently impose an HTTP request-body limit. Config and metadata persistence have process-local concurrency assumptions. Source database limits, connector trust, TLS termination, identity, image/document size bounds and raw content retention need explicit deployment controls.

The evaluation baseline covers 50 public-data questions, one image and a limited source domain. Most fast tests replace model, connector or transport behavior. Existing UI tests check HTTP response content without driving a browser. Cross-system join, source public-data acceptance and optional model evaluations must be tracked separately from standard tests.

## Execution checklist

- [x] Audit history, architecture, configuration, capabilities, tests and CI. Record the working-tree baseline and keep changes on `enterprise/platform-readiness`.
- [x] Harden ingress, connector egress and privacy. Establish durable state, readiness and structured telemetry. Validate authorization and failure paths before using shared infrastructure.
- [x] Implement persistent vector storage, incremental sync, distributed ingestion and Redis caching. Run against isolated PostgreSQL, Qdrant and Redis. Prove restart, retry and cache degradation behavior.
- [x] Extend retrieval, local ranking, visual indexing, relationship intelligence, agent workflows and verification. Qualify deterministic and optional model paths separately.
- [x] Deliver persistent management workflows, conversational BI, evaluation and browser QA. Run an independently judged benchmark of at least 200 questions.
- [x] Qualify Compose deployment, migrations, backup and restore, local release gate commands and concurrent/failure workloads. Update the release report with commands, results and limitations.

For each change record the plan, implementation, review findings, validation and remediation, regression run and documentation. A checked phase requires its actual dependencies and acceptance checks. Report missing prerequisites and incomplete capabilities explicitly.

## Phase 1 verification

Ingress rejects declared and streamed over-limit bodies. The HTTPS adapter binds its validated public target to the socket while preserving TLS hostname verification. PostgreSQL and MySQL source sessions reject writes with their respective read-only errors. Model-bound embeddings honor source masking and invalidate protected index scopes created under the previous policy. The app tracks metadata-only traces, schema drift and tenant-scoped audit events in SQLite or PostgreSQL. `/ready` checks the configured state database, `/health` reports liveness, and the OTLP test sends real protobuf spans over HTTP.

The first PostgreSQL persistence regression run exposed an incorrect interpretation of the driver's insert row count. The schema observation write now uses `RETURNING` to distinguish first observations. The subsequent full regression passed all 64 cases with both SQL services enabled, including SQLite and PostgreSQL restart/audit coverage and OTLP export. A separate public-data run passed 7 acceptance checks and the existing 50 questions with real FastEmbed and the live USGS HTTPS connector. This is the pre-Qdrant baseline.

## Phase 2 vector and cache qualification

The Qdrant backend publishes fully written collections with a compare-and-set manifest in the state database. A real PostgreSQL, Qdrant and Redis test passed with the local pretrained BGE model. It checked a 384-dimensional index after restarting the app, evidence source authorization, deletion of a source document, reuse of the unchanged document vector, Redis key expiry, uncached retrieval with Redis unavailable, and logical index purge.

Two subprocess workers claimed separate jobs in PostgreSQL. One job was recovered after an expired lease and completed on its second attempt. Job completion and index visibility use one database transaction. The two live infrastructure tests and all 64 regression tests passed with real PostgreSQL and MySQL. Restarting the isolated PostgreSQL, Qdrant and Redis containers preserved two completed jobs, two active collections and nine cache entries. The first recovery probe used old loopback ports. Updating the Docker-assigned port map resolved the probe failure. A separate native CLIP smoke test passed using the real local vision and text models.

## Phases 3 and 4 qualification

Native image retrieval now uses persistent CLIP vectors when a Qdrant visual index is available and has an on-demand local fallback. Hybrid retrieval can use a dedicated local cross-encoder. Real-model qualification verified both paths. The durable workspaces passed PostgreSQL-to-SQLite joins, graph refresh, BI follow-up, evidence tamper rejection and saved evaluation checks. The Chromium workflow passed through the Studio and chat interfaces. The 200-question benchmark ran against PostgreSQL, SQLite and Qdrant with real BGE and CLIP. Details and timings are in [release qualification](production-qualification.md).

## Phase 5 qualification

The final pinned Compose image built and passed the checked-in authentication, retrieval and worker smoke. PostgreSQL restored four schema revisions and the expected job and vector manifest. Qdrant restored 20 exact points from a checksum-verified archive. The dependency scan prompted the Pillow upgrade and then passed. Groq and Ollama were tested separately with synthetic evidence. The remaining rollout gates are deployment-specific security, load, identity and remote workflow verification. [Operational runbook](operations.md)
