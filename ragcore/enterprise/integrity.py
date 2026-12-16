"""Evidence digests and exact structured-result verification."""
from datetime import datetime,timezone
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

def verify(source,plan,claimed,kind):
    actual=direct(source,plan) if kind=="direct" else trend(source,plan)
    rows=actual["rows"]
    truncated=actual.get("truncated",False)
    matches=digest(rows)==digest(claimed)
    return {"matches":matches,"actual_rows":len(rows),"claimed_rows":len(claimed),
            "actual_sha256":digest(rows),"claimed_sha256":digest(claimed),
            "truncated":truncated,"verified":matches and not truncated,
            "scope":"comparison against a fresh read; source may change between reads"}
