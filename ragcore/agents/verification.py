"""Independent optional model review; reject unsupported or malformed verdicts."""
import json
from ragcore.runtime import prompt, settings
from ragcore.agents.prompts import BASELINES
from pydantic import Field
from ragcore.contracts import Contract
class Verdict(Contract):
    supported: bool
    citations: list[str] = Field(max_length=30)
    reason: str = Field(max_length=500)
def enabled():
    return settings().verification_enabled
def verify(question,answer,evidence,call_model):
    allowed={h["id"] for h in evidence}
    result=call_model("RAG_LLM_URL","RAG_VERIFIER_MODEL","RAG_LLM_KEY",{
        "temperature":0,"max_tokens":500,"response_format":{"type":"json_object"},
        "messages":[{"role":"system","content":prompt("verification", BASELINES["verification"])},
        {"role":"user","content":json.dumps({"question":question,"answer":answer,"evidence":evidence},ensure_ascii=False)}]})
    verdict=Verdict.model_validate_json(result["choices"][0]["message"]["content"])
    return verdict.supported and bool(verdict.citations) and set(verdict.citations)<=allowed
