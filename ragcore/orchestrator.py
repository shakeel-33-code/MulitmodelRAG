"""Mode execution and rank fusion across independent retrieval engines."""
import httpx
from .connectors import evidence, serialized
from .models import synthesize
from .planner import select_mode, plan_source
from .structured import direct_hits, trend

def fuse(groups, limit, *, diversify=False):
    """RRF followed by bounded source and modality coverage for hybrid retrieval.

    Only retrieved candidates are eligible. Within a source, reserve its highest
    ranked candidate; then cover missing modalities before filling by global
    rank. If the budget is too small, higher-ranked representatives win.
    Preserve the global ordering of the selected evidence.
    """
    found = {}
    for group in groups:
        seen = set()
        for i, h in enumerate(group):
            key = (h["source"], h["ref"], h["modality"])
            if key in seen:
                continue
            seen.add(key)
            if key not in found:
                found[key] = [0.0, dict(h)]
            found[key][0] += 1 / (60 + i + 1)
    ranked = sorted(found, key=lambda k: (-found[k][0], k))
    if not diversify:
        selected = ranked[:limit]
    else:
        selected = []
        selected_set = set()
        sources_seen = set()
        modalities_seen = set()

        def add(key):
            selected.append(key)
            selected_set.add(key)
            sources_seen.add(key[0])
            modalities_seen.add(key[2])

        # A source with results must not be crowded out solely because
        # another source has more retrieval channels or matching chunks.
        for key in ranked:
            if len(selected) >= limit:
                break
            if key[0] not in sources_seen:
                add(key)
        # Preserve actual image/analytics evidence alongside text when available.
        for key in ranked:
            if len(selected) >= limit:
                break
            if key[2] not in modalities_seen:
                add(key)
        for key in ranked:
            if len(selected) >= limit:
                break
            if key not in selected_set:
                add(key)
        selected = [key for key in ranked if key in selected_set]
    return [dict(found[key][1], fusion_score=found[key][0]) for key in selected]

def run_source(body, mode, source, index, clip=None, allow_planning=True):
    groups, diagnostics, analytics, records = [], [], [], []
    caps=set(source.describe().get("capabilities",[]))
    if mode == "image" and clip is not None and source.spec.get("allow_visual_index") and hasattr(index, "visual_status"):
        try:
            if index.visual_status(source)["indexed"]:
                hits = index.search_visual(source, clip, body.question, body.limit * 3)
                return {"groups": [hits], "diagnostics": [], "analytics": [], "records": []}
        except Exception:
            diagnostics.append({"engine": "visual", "status": "index_unavailable"})
    direct_plan=body.direct.get(source.name)
    trend_plan=body.trend.get(source.name)
    if mode in {"direct","hybrid"}:
        try:
            if allow_planning and direct_plan is None and mode=="direct" and "search" in caps:
                try:
                    direct_plan=plan_source(body.question,source,"direct")
                except (httpx.RequestError, httpx.HTTPStatusError):
                    diagnostics.append({"engine":"direct","status":"provider_unavailable"})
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
            if allow_planning and trend_plan is None and "aggregate" in caps:
                try:
                    trend_plan=plan_source(body.question,source,"trend")
                except (httpx.RequestError, httpx.HTTPStatusError):
                    diagnostics.append({"engine":"trend","status":"provider_unavailable"})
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

def respond(body, mode, results, sources, reranker=None, generate=True):
    groups, diagnostics, analytics, records = [], [], [], []
    for name,result in results.items():
        groups.extend(result["groups"])
        analytics.extend(result["analytics"])
        records.extend(result["records"])
        diagnostics.extend({"source":name,**d} for d in result["diagnostics"])
    hits=fuse(groups, body.limit, diversify=(mode == "hybrid"))
    if reranker is not None and hits and mode in {"semantic", "hybrid"}:
        candidates = fuse(groups, min(body.limit * 3, 60), diversify=mode == "hybrid")
        try:
            hits = fuse([reranker.rank(body.question, candidates)], body.limit, diversify=mode == "hybrid")
        except Exception:
            diagnostics.append({"engine": "reranker", "status": "local_model_unavailable"})
    for i,h in enumerate(hits,1):
        h["id"]=f"E{i}"
    generate = generate and not any(d["status"] == "provider_unavailable" for d in diagnostics)
    answer, generation, warning=synthesize(body.question,hits,sources,generate=generate)
    if warning:
        diagnostics.append({"engine":"generation","status":warning})
    return {"mode":mode,"answer":answer,"generation":generation,"evidence":hits,
            "analytics":analytics,"records":records,"diagnostics":diagnostics,
            "partial":any(d["status"] not in {"bounded_keyword_search","unsupported"} for d in diagnostics),
            "coverage":"bounded retrieval; analytics exact within declared filters and source semantics"}
