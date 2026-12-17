"""Evidence digests and exact structured-result verification."""
from datetime import datetime,timezone
import re
from ragcore.enterprise.source_intelligence import digest
from ragcore.structured import direct,trend

def annotate(output,index,sources):
    now=datetime.now(timezone.utc).isoformat()
    for hit in output.get("evidence",[]):
        name=hit["source"]
        hit["provenance"]={"source":name,"reference":hit["ref"],"retrieved_at":now,
                           "content_sha256":digest({"text":hit["text"],"ref":hit["ref"]}),
                           "scope":"returned evidence, not a source authenticity signature"}
        if "index_built_at" in hit:
            hit["provenance"]["index_built_at"]=hit["index_built_at"]
    return output


def verify_evidence(answer, submitted, recorded):
    cited = set(re.findall(r"\[(E[0-9]+)\]", answer))
    validated = set()
    mismatched = set()
    for item in submitted:
        expected = recorded.get(item.id)
        actual = digest({"text": item.text, "ref": item.ref})
        if expected and expected["source"] == item.source and expected["digest"] == actual and item.id not in validated:
            validated.add(item.id)
        else:
            mismatched.add(item.id)
    missing = cited - validated
    return {"verified": bool(cited) and not (missing or mismatched), "matched_evidence": sorted(validated),
            "unmatched_citations": sorted(missing), "mismatched_evidence": sorted(mismatched)}

def verify(source,plan,claimed,kind):
    actual=direct(source,plan) if kind=="direct" else trend(source,plan)
    rows=actual["rows"]
    truncated=actual.get("truncated",False)
    matches=digest(rows)==digest(claimed)
    return {"matches":matches,"actual_rows":len(rows),"claimed_rows":len(claimed),
            "actual_sha256":digest(rows),"claimed_sha256":digest(claimed),
            "truncated":truncated,"verified":matches and not truncated,
            "scope":"comparison against a fresh read; source may change between reads"}
