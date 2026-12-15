# Platform architecture and qualification

## Runtime
API -> authentication and source grants -> typed planning -> mode orchestrator ->
parallel source tasks -> structured / semantic / image / trend engines -> rank fusion ->
evidence synthesis -> response with diagnostics, records and chart specification.

Core contracts: connectors describe capabilities and implement search; plugins may expose
scan for bounded ingestion. Structured and trend engines currently require SQLAlchemy
reflection; future NoSQL and object-store connectors need native typed capability contracts.
SQL schema and field allowlists remain operator-controlled. Source names and schemas are
configuration, not hard-coded business entities.

## Release gates
- Local deterministic fixtures cover direct, semantic, image, trend, hybrid and auto.
- Existing CI runs live PostgreSQL/MySQL basic connector integration, mock REST/model and Docker smoke.
- Remaining: realistic provider and visual embedding qualification, scalable vector storage,
  incremental CDC, joins with explicit graph, temporal/timezone semantics, distributed
  source registration and authorization, lifecycle/audit/quotas, persistent conversations,
  eval datasets, load/failure tests, security audit and operational runbooks.
- Do not claim production readiness until all deployment-specific gates have passed.
