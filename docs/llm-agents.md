# Groq agent configuration

Copy .env.example to .env, set a fresh GROQ_API_KEY and RAG_CONFIG, and run
uvicorn ragcore.app:app --env-file .env --host 127.0.0.1 --port 8000.
The key is never committed. Model IDs are operator-configurable; default is
llama-3.3-70b-versatile, a text model. Vision is not enabled by this configuration.
The local FastEmbed provider requires requirements-open-data.txt.

Enable allow_model_egress only for sources explicitly authorized to share schema,
questions and retrieved evidence with Groq. With RAG_AGENT_ENABLED=true, /v1/chat
and no explicit plans invokes one JSON intent/execution planner, validates the plan
against the authorized catalog, executes the bounded read-only retrieval pipeline,
then invokes a grounded response agent. Explicit typed plans bypass the planner.
Planner failure is explicit (HTTP 502); denied egress is HTTP 403. Clarification
returns without executing a query. The existing response fallback remains explicit
via generation=extractive and model_fallback diagnostics. Citation validation is
syntactic, not a proof of factual entailment. A user-selected mode constrains the plan.

Prompts are versioned in ragcore/agents/prompts.py. Tests/test_agents.py exercises
the API using a provider double: autonomous planning, response synthesis, validation,
clarification, and egress. The live test tests/live_groq.py sends a natural-language
question with no pre-supplied execution plan and independently verifies the returned
SQL record and generated answer. It intentionally fails without a credential.
Set a repository Actions secret named GROQ_API_KEY, then manually run the Groq live
qualification workflow. Do not run with company or private data. A successful smoke
test is not a 50-question autonomous benchmark.
