"""Optional model gateway: no external disclosure without source opt-in."""
import base64
import json
import math
import os
import re
from time import monotonic

import httpx

from .connectors import FileConnector
from .agents.prompts import RESPONSE_AGENT_V1
from .runtime import model_name, prompt, settings
from .model_usage import invocation
from .agents import verification
from .enterprise.governance import embedding_text, evidence_payload, outbound_question

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_SCHEMA_MODELS = {"openai/gpt-oss-20b", "openai/gpt-oss-120b"}


def call_model(url_env, model_env, key_env, payload):
    url = os.environ[url_env]
    model = model_name(model_env)
    if url_env == "RAG_LLM_URL" and not settings().generation_enabled:
        raise ValueError("model generation disabled")
    if not model:
        raise ValueError("model not configured")
    kind = "embedding" if url_env == "RAG_EMBED_URL" else "chat"
    provider = "local" if url == "local://fastembed" else ("groq" if url == GROQ_CHAT_URL else "compatible")
    role = {"RAG_EMBED_MODEL": "embedding", "RAG_LLM_MODEL": "response",
            "RAG_PLANNER_MODEL": "planner", "RAG_VERIFIER_MODEL": "verifier"}.get(model_env, "other")
    with invocation(model, role, provider, kind) as measure:
        if provider == "local":
            from .local_embeddings import embedding_response
            measure.result = embedding_response(model, payload)
        else:
            key = os.getenv(key_env, "")
            if not key and key_env == "RAG_LLM_KEY" and url == GROQ_CHAT_URL:
                key = os.getenv("GROQ_API_KEY", "")
            timeout = settings().model_timeout
            headers = {"Authorization": "Bearer " + key} if key else {}
            with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
                deadline = monotonic() + timeout
                with client.stream("POST", url, json={**payload, "model": model}, headers=headers) as response:
                    response.raise_for_status()
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        if monotonic() > deadline:
                            raise httpx.ReadTimeout("Model response deadline exceeded")
                        if len(content) + len(chunk) > 16 * 1024 * 1024:
                            raise ValueError("Model response too large")
                        content.extend(chunk)
                measure.result = json.loads(content)
                if not isinstance(measure.result, dict):
                    raise ValueError("Invalid model response")
        return measure.result


def rerank(question, hits, sources=None):
    """Provider embeddings over bounded candidates; not a persistent vector index."""
    if sources is None:
        texts = [question] + [h["text"][:1500] for h in hits]
    else:
        selected = [sources[hit["source"]] for hit in hits]
        texts = [embedding_text(question, selected)] + [
            embedding_text(hit["text"], [source])[:1500] for hit, source in zip(hits, selected)
        ]
    result = call_model("RAG_EMBED_URL", "RAG_EMBED_MODEL", "RAG_EMBED_KEY", {"input": texts})
    entries = sorted(result["data"], key=lambda x: x["index"])
    if [x["index"] for x in entries] != list(range(len(texts))):
        raise ValueError("invalid embedding response")
    vectors = [x["embedding"] for x in entries]
    q = vectors[0]
    if not 0 < len(q) <= 8192:
        raise ValueError("invalid embedding dimension")
    def unit(v):
        if len(v) != len(q) or any(not math.isfinite(x) for x in v):
            raise ValueError("invalid vector")
        norm = math.sqrt(sum(x*x for x in v))
        if norm == 0:
            raise ValueError("zero vector")
        return [x/norm for x in v]
    q = unit(q)
    scores = [sum(a*b for a,b in zip(q, unit(v))) for v in vectors[1:]]
    return [h for _, h in sorted(zip(scores, hits), key=lambda pair: -pair[0])]


def grounded_payload(content, evidence):
    instructions = prompt("response", RESPONSE_AGENT_V1)
    payload = {"temperature": settings().temperature, "max_tokens": settings().response_tokens}
    output = settings().response_output
    if output == "auto" and os.getenv("RAG_LLM_URL") == GROQ_CHAT_URL and model_name("RAG_LLM_MODEL") in GROQ_SCHEMA_MODELS:
        output = "json_schema"
    if output == "json_schema":
        instructions += ('\nReturn one JSON object with "answer" as text and "citations" as an array of the '
                         "citation strings copied from the evidence used in the answer.")
        payload["response_format"] = {"type": "json_schema", "json_schema": {"name": "grounded_answer", "schema": {
            "type": "object", "additionalProperties": False,
            "properties": {"answer": {"type": "string"}, "citations": {
                "type": "array", "minItems": 1, "maxItems": len(evidence),
                "items": {"type": "string", "enum": [row["citation"] for row in evidence]},
            }}, "required": ["answer", "citations"],
        }}}
    payload["messages"] = [{"role": "system", "content": instructions}, {"role": "user", "content": content}]
    return payload


def read_grounded_answer(result, evidence, structured):
    content = result["choices"][0]["message"]["content"]
    if not structured:
        return content
    data = json.loads(content)
    answer, cited = data["answer"], data["citations"]
    allowed = {row["citation"] for row in evidence}
    if not isinstance(answer, str) or not answer.strip() or not isinstance(cited, list) or not cited or not set(cited) <= allowed:
        raise ValueError("invalid structured answer citations")
    missing = [citation for citation in dict.fromkeys(cited) if citation not in answer]
    return answer + ("\n\n" + " ".join(missing) if missing else "")


def synthesize(question, hits, sources, *, generate=True):
    extractive = "\n\n".join(f"[{h['id']}] {h['text'][:600]}" for h in hits)
    if not hits:
        return "No matching evidence found.", "extractive", None
    if not generate or not settings().generation_enabled or not os.getenv("RAG_LLM_URL"):
        return extractive, "extractive", None
    if not all(sources[h["source"]].spec.get("allow_model_egress", False) for h in hits):
        return extractive, "extractive", "model_egress_disabled"
    try:
        outbound_question(question, [sources[h["source"]] for h in hits])
        payload = evidence_payload(hits, sources)
        content = [{"type": "text", "text": json.dumps({"question": question, "evidence": payload})}]
        for h in [x for x in hits if x.get("image_ref")][:2]:
            source = sources[h["source"]]
            if isinstance(source, FileConnector) and not source.spec.get("mask_model_pii",False) and source.spec.get("allow_vision_egress", False) and os.getenv("RAG_LLM_VISION_ENABLED", "").lower() == "true":
                data = base64.b64encode(source.image_bytes(h["image_ref"])).decode()
                content.extend([{"type": "text", "text": f"Image for {h['id']}"},
                                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + data}}])
        request = grounded_payload(content if len(content) > 1 else content[0]["text"], payload)
        result = call_model("RAG_LLM_URL", "RAG_LLM_MODEL", "RAG_LLM_KEY", request)
        answer = read_grounded_answer(result, payload, structured="response_format" in request)
        answer = re.sub(r"【(E[0-9]+)】", r"[\1]", answer)
        answer = re.sub(r"\[Evidence: (E[0-9]+)\]", r"[\1]", answer)
        ids = re.findall(r"\[(E\d+)\]", answer)
        if not ids or not set(ids) <= {h["id"] for h in hits}:
            raise ValueError("invalid citation IDs")
        if verification.enabled() and not verification.verify(question,answer,payload,call_model):
            return extractive, "extractive", "answer_verification_rejected"
        return answer, "generated", None
    except Exception:
        return extractive, "extractive", "model_fallback"
