"""LLM-independent intelligence API using existing authorization and admission."""
from typing import Literal
from fastapi import Depends,HTTPException,Query,Request
from pydantic import Field
from ragcore.contracts import Contract,DirectPlan,TrendPlan
from ragcore.structured import trend
from .source_intelligence import inspect_health,profile
from .integrity import verify
from .statistics import summarize
from .evaluation import evaluate

class VerifyRequest(Contract):
    source:str
    kind:Literal["direct","trend"]
    plan:dict
    claimed:list[dict]=Field(max_length=3661)

class StatsRequest(Contract):
    source:str
    plan:TrendPlan

class EvalRequest(Contract):
    expected:list[str]=Field(max_length=1000)
    actual:list[str]=Field(max_length=1000)
    k:int=Field(default=10,ge=1,le=1000)

def register_ops(app,principal,authorized):
    def limited(request,action):
        slots=request.app.state.slots
        if not slots.acquire(blocking=False): raise HTTPException(429,"Service busy")
        try: return action()
        except (ValueError,TypeError): raise HTTPException(400,"Invalid operation") from None
        except Exception: raise HTTPException(502,"Source operation failed") from None
        finally: slots.release()

    @app.get("/v2/intelligence/{source}")
    def intelligence(source:str,request:Request,auth=Depends(principal)):
        src=authorized(auth,source)
        out=limited(request,lambda:inspect_health(src,request.app.state.index))
        if "schema_digest" in out:
            from ragcore.vector_index import fingerprint
            key=fingerprint(src)
            store=request.app.state.store
            if store is not None:
                out["schema_changed"]=limited(request,lambda:store.observe_schema(key,out["schema_digest"]))
                return out
            with request.app.state.schema_lock:
                seen=request.app.state.schema_digests
                prior=seen.get(key)
                seen[key]=out["schema_digest"]
                if len(seen)>256: seen.pop(next(iter(seen)))
            out["schema_changed"]=None if prior is None else prior!=out["schema_digest"]
        return out

    @app.get("/v2/profile/{source}/{table}")
    def data_profile(source:str,table:str,request:Request,auth=Depends(principal)):
        src=authorized(auth,source)
        return limited(request,lambda:profile(src,table))

    @app.post("/v2/verify")
    def verify_result(body:VerifyRequest,request:Request,auth=Depends(principal)):
        src=authorized(auth,body.source)
        return limited(request,lambda:verify(src,(DirectPlan if body.kind=="direct" else TrendPlan).model_validate(body.plan),body.claimed,body.kind))

    @app.post("/v2/statistics")
    def statistics(body:StatsRequest,request:Request,auth=Depends(principal)):
        src=authorized(auth,body.source)
        return limited(request,lambda:summarize(trend(src,body.plan)["rows"]))

    @app.post("/v2/evaluate")
    def metrics(body:EvalRequest,auth=Depends(principal)):
        return evaluate(body.expected,body.actual,body.k)

    @app.get("/v2/audit")
    def recent_audit(request: Request, limit: int = Query(50, ge=1, le=200), auth=Depends(principal)):
        if not auth[1][2]:
            raise HTTPException(403, "Administrator required")
        store = request.app.state.store
        if store is None:
            raise HTTPException(503, "Audit storage is disabled")
        return {"events": limited(request, lambda: store.recent_audit(request.state.tenant, limit))}
