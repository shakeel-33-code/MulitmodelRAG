# Enterprise extensions (v0.4)

This page records the initial v0.4 interface. See the [v0.7 architecture](architecture.md) and [operations runbook](operations.md) for the current Studio and deployment.

The studio at /studio activates operator-approved connector templates. Put a
connector specification under connector_templates in the trusted operator JSON;
the UI never accepts arbitrary credentials, filesystem paths or network endpoints.
Activation builds a replacement registry before atomic persistence and publication.
Only the acting admin receives the source grant. For a config supplied directly to
create_app (tests), activation is memory-only. Single process; external config
writers must coordinate and multi-replica configuration requires a control plane.

Declare approved relationships as objects with id, left and right, each endpoint
having source, table, column. /v2/graph returns only authorized nodes/edges and
/v2/graph/path finds a bounded schema path. This is an operator-approved schema
graph, not an inferred entity-level knowledge graph. /v2/workflow executes an
ordered typed DAG of read, trend, join steps; join inputs must be earlier steps,
project approved join columns and fit bounded row budgets. No cross-system
transaction consistency is promised; no implicit string-to-number coercion.
The workflow endpoint is explicit-plan execution, not an autonomous graph agent.

POST /v2/chart takes source and TrendPlan and returns finite numeric chart points.
The studio renders a local canvas chart and exact JSON. GET /v2/traces/{request_id}
returns the authenticated request owner's metadata-only trace, subject to current
source grants, bounded to 500 entries/one hour in process memory. No query text,
credentials, row values or prompts are stored in traces.

The existing retrieval and public-data benchmark remains unchanged.
Qualification still needs real customer schemas, multi-replica persistence,
central identity, resource quotas, browser automation and load/security tests.
