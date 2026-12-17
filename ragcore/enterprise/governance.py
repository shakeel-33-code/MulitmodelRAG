"""Opt-in outbound masking; not comprehensive DLP."""
import re
_PATTERNS=(
    (re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b"),"[EMAIL]"),
    (re.compile(r"\b(?:\+?\d{1,3}[- .])?\(?\d{3}\)?[- .]\d{3}[- .]\d{4}\b"),"[PHONE]"),
    (re.compile(r"\b(?:gsk_|sk-|ghp_)[A-Za-z0-9_-]{16,}\b"),"[SECRET]"),
)
def mask(text):
    for pattern,replacement in _PATTERNS:
        text=pattern.sub(replacement,text)
    return text
def protected(sources):
    return any(s.spec.get("mask_model_pii",False) for s in sources)
def embedding_text(text, sources):
    return mask(text) if protected(sources) else text
def outbound_question(question,sources):
    if protected(sources) and mask(question)!=question:
        raise PermissionError("sensitive question; use explicit local execution")
    return question
def evidence_payload(hits,sources):
    result=[]
    for h in hits:
        row={k:h[k] for k in ("id","source","ref","text","modality")}
        row["citation"]=f"[{h['id']}]"
        if sources[h["source"]].spec.get("mask_model_pii",False):
            row["text"]=mask(row["text"])
            row["ref"]=mask(row["ref"])
        result.append(row)
    return result
