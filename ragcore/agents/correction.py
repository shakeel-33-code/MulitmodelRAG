"""One bounded search rewrite, never changes authorized scope."""
import json
from ragcore.runtime import prompt, settings
from ragcore.agents.prompts import BASELINES
import os
import re
from pydantic import Field
from ragcore.contracts import Contract
from ragcore import models
from ragcore.enterprise.governance import outbound_question
class Rewrite(Contract):
    query: str = Field(min_length=2,max_length=4000)


def local_rewrite(question, sources):
    matches = []
    for source in sources.values():
        for word, expansion in source.spec.get("search_aliases", {}).items():
            if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", question, re.IGNORECASE):
                matches.append(expansion)
    result = " ".join([question, *dict.fromkeys(matches)])[:4000]
    return result if result != question else None


def reformulate(question,sources):
    rewritten = local_rewrite(question, sources)
    if rewritten:
        return rewritten
    if not settings().generation_enabled or not os.getenv("RAG_LLM_URL") or not sources or not all(s.spec.get("allow_model_egress",False) for s in sources.values()):
        return None
    outbound_question(question,sources.values())
    result=models.call_model("RAG_LLM_URL","RAG_PLANNER_MODEL","RAG_LLM_KEY",{
        "temperature":0,"max_tokens":300,"response_format":{"type":"json_object"},
        "messages":[{"role":"system","content":prompt("correction", BASELINES["correction"])},
        {"role":"user","content":json.dumps({"question":question})}]})
    value=Rewrite.model_validate_json(result["choices"][0]["message"]["content"]).query.strip()
    outbound_question(value,sources.values())
    return value if value and value.casefold()!=question.strip().casefold() else None
