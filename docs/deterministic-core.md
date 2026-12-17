# Deterministic core (v0.6)

This page records the v0.6 implementation. The [v0.7 release report](production-qualification.md) covers durable schema drift, tenant audit, knowledge graphs and evidence verification.

Source intelligence: /v2/intelligence/{source} probes SQL and files, returns live authorized schema, foreign keys and schema digest. Drift baseline is process-local; other connectors report not_probed. /v2/profile/{source}/{table} reports sample-only null and distinct counts. Foreign-key graph automatically adds authorized single-column constraints within one database; cross-system relationships remain approved mappings. Tenant configuration adds tenant fields to users/sources/templates (default for legacy); grant validation fails closed and multi-tenant reload requires platform_admin. This is config-level isolation, not a distributed identity service or row-level security.

 /v2/verify compares supplied structured rows to a fresh typed source read (not independent SQL semantics or prose entailment). /v2/statistics calculates descriptive statistics and z-score flags over trend buckets; /v2/evaluate computes deterministic relevance metrics from supplied judgments. /v1/chat adds returned-content provenance digests, retrieval timestamps and dense-index generation time when available. Digests are not signatures, and fresh reads are not historical snapshot verification.

All new functionality works without a generative LLM. Existing security deployment requirements still apply.
