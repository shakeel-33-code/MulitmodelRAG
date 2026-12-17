"""Versioned retrieval routes. Reuses the existing authorization and snapshot lifecycle."""
import logging
import os
import time
from concurrent.futures import wait
import httpx
from fastapi import Depends, HTTPException, Request
from .contracts import Ask
from .runtime import scoped, settings, revision, submit_with_policy
from .ingestion import scan
from .orchestrator import run_source, respond
from .planner import select_mode
from .agents.planning import enabled, plan_question
from .agents.correction import reformulate
from .enterprise.integrity import annotate

log = logging.getLogger("uvicorn.error.ragcore.retrieval")

def register(app, principal, authorized):
    @app.get("/v1/capabilities")
    def capabilities(request:Request,auth=Depends(principal)):
        snap,(_,grants,_)=auth
        return {name:{**snap.sources[name].describe(),
                      "semantic_index":request.app.state.index.status(snap.sources[name])}
                for name in sorted(grants)}

    @app.post("/v1/index/{source}")
    def refresh(source:str,request:Request,auth=Depends(principal)):
        src=authorized(auth,source)
        if not auth[1][2]:
            raise HTTPException(403,"Administrator required")
        if not src.spec.get("allow_model_egress",False):
            raise HTTPException(409,"Source embedding egress disabled")
        state=request.app.state
        if not state.index_lock.acquire(blocking=False):
            raise HTTPException(409,"Index operation in progress")
        if not state.slots.acquire(blocking=False):
            state.index_lock.release()
            raise HTTPException(429,"Service busy")
        try:
            return state.index.publish(src,scan(src))
        except Exception:
            raise HTTPException(502,"Index refresh failed; previous generation retained") from None
        finally:
            state.slots.release()
            state.index_lock.release()

    @app.delete("/v1/index/{source}")
    def clear(source:str,request:Request,auth=Depends(principal)):
        src=authorized(auth,source)
        if not auth[1][2]:
            raise HTTPException(403,"Administrator required")
        if not request.app.state.index_lock.acquire(blocking=False):
            raise HTTPException(409,"Index operation in progress")
        try:
            request.app.state.index.purge(src)
            return {"status":"cleared"}
        except Exception:
            raise HTTPException(502, "Index purge failed") from None
        finally:
            request.app.state.index_lock.release()

    @app.post("/v1/chat")
    @scoped
    def chat(body:Ask,request:Request,auth=Depends(principal)):
        state=request.app.state
        snap,(_,grants,_)=auth
        defaults = {}
        if "mode" not in body.model_fields_set and not (body.direct or body.trend): defaults["mode"] = settings().default_mode
        if "limit" not in body.model_fields_set: defaults["limit"] = settings().default_evidence_limit
        if defaults: body = body.model_copy(update=defaults)
        names=list(dict.fromkeys(body.sources if body.sources is not None else sorted(grants)))
        if len(names)>16:
            raise HTTPException(400,"Select at most 16 sources")
        for name in set(names)|set(body.direct)|set(body.trend):
            authorized(auth,name)
        if not (set(body.direct)|set(body.trend))<=set(names):
            raise HTTPException(400,"Plan source must be selected")
        if not state.requests.acquire(blocking=False):
            raise HTTPException(429,"Service busy")
        started = time.perf_counter()
        timings = {}
        try:
            planner = "explicit" if body.direct or body.trend else "rules"
            if planner == "rules" and enabled() and not os.getenv("RAG_LLM_URL"):
                planner = "rules_fallback"
            if planner == "rules" and enabled():
                plan = None
                try:
                    plan = plan_question(body, {n: snap.sources[n] for n in names}, state.index)
                except PermissionError:
                    raise HTTPException(403, "Model egress not approved for selected sources") from None
                except (httpx.RequestError, httpx.HTTPStatusError):
                    planner = "rules_fallback"
                except Exception:
                    raise HTTPException(502, "LLM planner failed or returned an invalid plan") from None
                if plan is not None and plan.clarification:
                    return {"request_id":request.state.request_id,"mode":plan.mode,"planner":"llm",
                            "generation":"clarification","answer":plan.clarification,"evidence":[],
                            "records":[],"analytics":[],"diagnostics":[],"partial":False,"policy_revision":revision()}
                if plan is not None:
                    names = plan.sources
                    body = body.model_copy(update={"mode":plan.mode,"sources":names,"direct":plan.direct,"trend":plan.trend})
                    planner = "llm"
            mode=select_mode(body)
            timings["planning_ms"] = round((time.perf_counter() - started) * 1000, 2)
            phase_started = time.perf_counter()
            results={}
            futures={}
            def failure(status):
                return {"groups":[],"analytics":[],"records":[],
                        "diagnostics":[{"engine":"source","status":status}]}
            for name in names:
                if not state.slots.acquire(blocking=False):
                    results[name]=failure("busy")
                    continue
                state.registry.acquire(snap)
                try:
                    f=submit_with_policy(state.pool,run_source,body,mode,snap.sources[name],state.index,state.clip,planner != "rules_fallback")
                except Exception:
                    state.registry.release(snap)
                    state.slots.release()
                    raise
                def finished(_):
                    state.registry.release(snap)
                    state.slots.release()
                f.add_done_callback(finished)
                futures[f]=name
            done,pending=wait(futures,timeout=settings().retrieval_timeout)
            for f in done:
                try:
                    results[futures[f]]=f.result()
                except Exception:
                    results[futures[f]]=failure("failed")
            for f in pending:
                f.cancel()
                results[futures[f]]=failure("timeout")
            timings["retrieval_ms"] = round((time.perf_counter() - phase_started) * 1000, 2)
            phase_started = time.perf_counter()
            correction = "not_needed"
            if (planner != "rules_fallback" and settings().correction_enabled
                    and mode in {"semantic","hybrid"} and not body.direct and not body.trend
                    and not pending and not any(r["diagnostics"] for r in results.values())
                    and not any(g for r in results.values() for g in r["groups"])):
                correction = "no_rewrite"
                try:
                    rewritten = reformulate(body.question,{n:snap.sources[n] for n in names})
                    if rewritten:
                        correction = "retried"
                        retry_body=body.model_copy(update={"question":rewritten})
                        # Sequential bounded retry, with source admission.
                        for name in names:
                            if not state.slots.acquire(blocking=False):
                                results[name]=failure("busy")
                                continue
                            try:
                                results[name]=run_source(retry_body,mode,snap.sources[name],state.index)
                            except Exception:
                                results[name]=failure("failed")
                            finally:
                                state.slots.release()
                except Exception:
                    correction = "failed"
            timings["correction_ms"] = round((time.perf_counter() - phase_started) * 1000, 2)
            phase_started = time.perf_counter()
            output=respond(body,mode,results,snap.sources,state.reranker if settings().reranking_enabled else None,generate=planner != "rules_fallback")
            if planner == "rules_fallback":
                output["diagnostics"].append({"engine": "planner", "status": "provider_unavailable"})
                output["partial"] = True
            timings["response_ms"] = round((time.perf_counter() - phase_started) * 1000, 2)
            output["timings"] = timings
            output["correction"]=correction
            output["request_id"]=request.state.request_id
            output["planner"]=planner
            output["policy_revision"]=revision()
            annotate(output,state.index,snap.sources)
            try:
                state.traces.put(request.state.request_id, auth[1][0], names, output,
                                 time.perf_counter()-started, request.state.tenant)
            except Exception:
                log.warning("trace storage unavailable for request %s", request.state.request_id)
            return output
        finally:
            state.requests.release()
