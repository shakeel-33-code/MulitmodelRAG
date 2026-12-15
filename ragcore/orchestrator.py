"""Mode execution and rank fusion across independent retrieval engines."""
from .connectors import evidence, serialized
from .models import synthesize
from .planner import select_mode, plan_source
from .structured import direct_hits, trend

def fuse(groups,limit):
    found={}
    for group in groups:
        for i,h in enumerate(group):
            key=(h["source"],h["ref"],h["modality"])
            if key not in found:
                found[key]=[0,dict(h)]
            found[key][0]+=1/(60+i+1)
    return [dict(h, fusion_score=score) for score,h in
            sorted(found.values(),key=lambda v:(-v[0],v[1]["source"],v[1]["ref"]))[:limit]]

def run_source(body, mode, source, index):
    groups, diagnostics, analytics, records = [], [], [], []
    caps=set(source.describe().get("capabilities",[]))
    direct_plan=body.direct.get(source.name)
    trend_plan=body.trend.get(source.name)
    if mode in {"direct","hybrid"}:
        try:
            if direct_plan is None and mode=="direct" and "search" in caps:
                direct_plan=plan_source(body.question,source,"direct")
            if direct_plan is not None:
                h,r=direct_hits(source,direct_plan)
                groups.append(h)
                records.append({"source":source.name,**r})
            elif mode=="direct" and "search" in caps:
                # Distinguish free-text database search from an exhaustive typed query.
                h=[h for h in source.search(body.question,body.limit*3) if h.get("score",0)>0]
                groups.append(h)
                diagnostics.append({"engine":"direct","status":"bounded_keyword_search"})
            elif mode=="direct":
                diagnostics.append({"engine":"direct","status":"unsupported"})
        except Exception:
            diagnostics.append({"engine":"direct","status":"failed"})
    if mode in {"trend","hybrid"} and (trend_plan is not None or mode=="trend"):
        try:
            if trend_plan is None and "aggregate" in caps:
                trend_plan=plan_source(body.question,source,"trend")
            if trend_plan is None:
                diagnostics.append({"engine":"trend","status":"plan_required_or_unsupported"})
            else:
                result=trend(source,trend_plan)
                analytics.append({"source":source.name,**result})
                groups.append([evidence(source.name,"trend:"+trend_plan.table,serialized(result),"analytics")])
        except Exception:
            diagnostics.append({"engine":"trend","status":"failed"})
    if mode in {"semantic","hybrid","image"}:
        try:
            if index.status(source)["indexed"]:
                modality="image_metadata" if mode=="image" else None
                groups.append(index.search(source,body.question,body.limit*3,modality))
            elif mode=="semantic":
                diagnostics.append({"engine":"semantic","status":"index_required"})
        except Exception:
            diagnostics.append({"engine":"semantic","status":"index_unavailable"})
    if mode in {"hybrid","image"}:
        try:
            if mode=="image" and "image_metadata" not in caps:
                diagnostics.append({"engine":"image","status":"unsupported"})
            else:
                hits=[h for h in source.search(body.question,body.limit*4) if h.get("score",0)>0]
                if mode=="image":
                    hits=[h for h in hits if h.get("image_ref")]
                groups.append(hits)
        except Exception:
            diagnostics.append({"engine":"lexical","status":"failed"})
    return {"groups":groups,"diagnostics":diagnostics,"analytics":analytics,"records":records}

def respond(body, mode, results, sources):
    groups, diagnostics, analytics, records = [], [], [], []
    for name,result in results.items():
        groups.extend(result["groups"])
        analytics.extend(result["analytics"])
        records.extend(result["records"])
        diagnostics.extend({"source":name,**d} for d in result["diagnostics"])
    hits=fuse(groups,body.limit)
    for i,h in enumerate(hits,1):
        h["id"]=f"E{i}"
    answer, generation, warning=synthesize(body.question,hits,sources)
    if warning:
        diagnostics.append({"engine":"generation","status":warning})
    return {"mode":mode,"answer":answer,"generation":generation,"evidence":hits,
            "analytics":analytics,"records":records,"diagnostics":diagnostics,
            "partial":any(d["status"] not in {"bounded_keyword_search","unsupported"} for d in diagnostics),
            "coverage":"bounded retrieval; analytics exact within declared filters and source semantics"}
