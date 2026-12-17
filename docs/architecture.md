# Platform architecture

```mermaid
flowchart LR
    Client[Chat and Studio] --> API[FastAPI request and tenant grants]
    API --> Plans[Typed query plans]
    Plans --> Retrieval[Direct, lexical, semantic, visual and analytics retrieval]
    Retrieval --> Connectors[SQLAlchemy, files, HTTPS and installed adapters]
    Retrieval --> Local[Local BGE, CLIP and optional cross-encoder]
    Retrieval --> Vectors[SQLite or Qdrant]
    Retrieval --> Answers[Evidence, citations and optional generation]
    Answers --> Client
    API --> State[SQLite or PostgreSQL application state]
    API --> Telemetry[Structured logs and OTLP]
    State --> Workers[Lease-based ingestion workers]
    Workers --> Connectors
    Workers --> Vectors
    Workers --> State
    Local --> Cache[Optional Redis vector cache]
```

Use explicit source grants at every request entry point. Connector definitions, templates, allowed relations and credentials remain operator-controlled. Source SQL sessions are read-only. Direct, trend and join operations use bounded typed plans with allowlisted tables and fields. Installable `multimodelrag.connectors` entry points provide additional source adapters. Third-party connectors run with application privileges and require operator review.

The standalone profile uses SQLite dense search and can answer from source data without an LLM. Compose uses PostgreSQL for durable shared state, Qdrant for text and CLIP vectors, and Redis for optional bounded embedding caching. A worker claims a job with a renewable lease. Qdrant stages immutable collections, and a PostgreSQL compare-and-set transaction publishes the selected revision and records job completion. A failed refresh leaves the previous revision queryable. SQLite remains an option for a single-host state database.

Source synchronizations enumerate bounded snapshots and reuse embeddings when content IDs match. SQL scans use an allowed primary key when available and a content-derived identifier otherwise. This contract covers bounded snapshots and content changes. Large datasets requiring CDC, backpressure across replicas or a pagination contract need an adapter and workload-specific validation.

The Studio activates approved connectors, shows source health and sampled schema, displays relationship and observed-key knowledge graphs, supports typed cross-database workflows and BI, and inspects ranked evidence traces. Tenant-scoped records and idempotent jobs use shared state. Source configuration activation and reload use a trusted JSON file and a single API configuration writer. Run one API writer in this deployment topology.

Optional Groq or Ollama planning uses an OpenAI-compatible endpoint. Approved schema and evidence are subject to the source's model egress rules. Network errors can select deterministic retrieval and extractive answers. Locally hosted text embeddings, image embeddings, graph analysis, evaluation, and typed BI continue independently of a generative model.

See the [release qualification](production-qualification.md) for measured gates and [operations](operations.md) for deployment and recovery. Security assumptions are in [SECURITY.md](../SECURITY.md).
