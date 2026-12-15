"""Versioned retrieval routes. Reuses the existing authorization and snapshot lifecycle."""
import threading
from concurrent.futures import wait
from fastapi import Depends, HTTPException, Request
from .contracts import Ask
from .ingestion import scan
from .orchestrator import run_source, respond
from .planner import select_mode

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
        finally:
            request.app.state.index_lock.release()

    @app.post("/v1/chat")
    def chat(body:Ask,request:Request,auth=Depends(principal)):
        state=request.app.state
        snap,(_,grants,_)=auth
        names=list(dict.fromkeys(body.sources if body.sources is not None else sorted(grants)))
        if len(names)>16:
            raise HTTPException(400,"Select at most 16 sources")
        for name in set(names)|set(body.direct)|set(body.trend):
            authorized(auth,name)
        if not (set(body.direct)|set(body.trend))<=set(names):
            raise HTTPException(400,"Plan source must be selected")
        if not state.requests.acquire(blocking=False):
            raise HTTPException(429,"Service busy")
        try:
            mode=select_mode(body)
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
                    f=state.pool.submit(run_source,body,mode,snap.sources[name],state.index)
                except Exception:
                    state.registry.release(snap)
                    state.slots.release()
                    raise
                def finished(_):
                    state.registry.release(snap)
                    state.slots.release()
                f.add_done_callback(finished)
                futures[f]=name
            done,pending=wait(futures,timeout=20)
            for f in done:
                try:
                    results[futures[f]]=f.result()
                except Exception:
                    results[futures[f]]=failure("failed")
            for f in pending:
                f.cancel()
                results[futures[f]]=failure("timeout")
            output=respond(body,mode,results,snap.sources)
            output["request_id"]=request.state.request_id
            return output
        finally:
            state.requests.release()
