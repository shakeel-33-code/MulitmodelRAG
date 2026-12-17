# Groq agent configuration

Copy .env.example to .env, set a fresh GROQ_API_KEY and RAG_CONFIG, and run
uvicorn ragcore.app:app --env-file .env --host 127.0.0.1 --port 8000.
The key stays in the gitignored `.env`. The example uses `openai/gpt-oss-120b`
for planning and answer generation. It accepts text input.
Groq's GPT-OSS models use structured citation output by default. Set `RAG_RESPONSE_OUTPUT=text` to request the standard text format.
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

Prompts are versioned in ragcore/agents/prompts.py. tests/test_agents.py exercises
the API using a provider double: autonomous planning, response synthesis, validation,
clarification, and egress. The live test sends natural-language questions and checks
that the generated answers cite the retrieved SQL and document evidence.
Run `python -m pytest -q -s tests/live_groq.py`
from the project root. It reads `GROQ_API_KEY` from the environment or local `.env`
and uses synthetic inventory data. Set `GROQ_TEST_MODEL` to try another Groq model.
Set a repository Actions secret named GROQ_API_KEY, then manually run the Groq live
qualification workflow. Do not run with company or private data. A successful smoke
test is not a 50-question autonomous benchmark.

## Local Ollama

Use the Ollama OpenAI-compatible chat URL and a locally available model ID. For Qwen2.5 3B, set `RAG_PLANNER_OUTPUT=json_schema` to constrain plan shape and `RAG_RESPONSE_OUTPUT=json_schema` to have the model select its supporting evidence citations. Application validation still checks all source identifiers, tables, columns, operations and citations. Run `python -m pytest -q tests/live_local_llm.py` against the configured server. Set `OLLAMA_TEST_URL` and `OLLAMA_TEST_MODEL` to override the test defaults. [Ollama structured outputs](https://docs.ollama.com/capabilities/structured-outputs)
