"""Enterprise routes reuse the platform's snapshot authorization."""
from pathlib import Path
import os
from fastapi import Depends,HTTPException,Request
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import Field
from ragcore.contracts import Contract,TrendPlan
from ragcore.runtime import scoped, settings
from ragcore.structured import trend
from ragcore.connectors import SQLConnector
from .relationships import graph,path
from .execution import Workflow,execute
from .studio import Activate,activate,templates,persist
from .analytics import chart
from . import agentic, visual
from pydantic import model_validator

class ChartRequest(Contract):
    source: str
    plan: TrendPlan

class AgentRequest(Contract):
    question: str = Field(min_length=2,max_length=4000)
    sources: list[str] = Field(min_length=1,max_length=16)

class VisualRequest(Contract):
    source: str
    query: str | None = Field(default=None,min_length=2,max_length=1000)
    reference: str | None = Field(default=None,min_length=1,max_length=500)
    limit: int = Field(default=10,ge=1,le=30)
    @model_validator(mode="after")
    def check(self):
        if bool(self.query)==bool(self.reference):
            raise ValueError("provide exactly one query or reference")
        return self

def register_enterprise(app,principal,authorized,snapshot_factory,mutable_config):
    @app.get("/studio",response_class=HTMLResponse)
    def ui():
        return Path(__file__).with_name("studio.html").read_text(encoding="utf-8")

    @app.get("/studio.js", include_in_schema=False)
    def studio_script():
        return FileResponse(Path(__file__).with_name("studio.js"), media_type="text/javascript")

    @app.get("/v2/studio/templates")
    def list_templates(auth=Depends(principal)):
        if not auth[1][2]: raise HTTPException(403,"Administrator required")
        return templates(auth[0].config,auth[1][0])

    @app.post("/v2/studio/activate")
    def activate_source(body:Activate,request:Request,auth=Depends(principal)):
        if not auth[1][2]: raise HTTPException(403,"Administrator required")
        state=request.app.state
        if not state.reload.acquire(blocking=False): raise HTTPException(409,"Configuration busy")
        replacement=None
        try:
            # Reject stale authenticated snapshots after concurrent reconfiguration.
            with state.registry.lock:
                if state.registry.current is not auth[0]: raise HTTPException(409,"Configuration changed; retry")
            config=activate(auth[0].config,auth[1][0],body)
            replacement=snapshot_factory(config)
            if mutable_config:
                persist(os.environ["RAG_CONFIG"],config)
            state.registry.swap(replacement)
            replacement=None
            return {"source":body.source,"status":"activated"}
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(400,"Activation rejected; prior configuration retained") from None
        finally:
            if replacement is not None: replacement.close()
            state.reload.release()

    @app.get("/v2/graph")
    def relationships(auth=Depends(principal)):
        snap,(_,grants,_)=auth
        try:
            edges=graph(snap,grants)
        except ValueError:
            raise HTTPException(409,"Invalid relationship configuration") from None
        return {"edges":[e.model_dump() for e in edges.values()],
                "nodes":[{"source":n,"table":t} for n in sorted(grants)
                         for t in getattr(snap.sources[n],"tables",{})]}

    @app.get("/v2/graph/path")
    def find_path(left_source:str,left_table:str,right_source:str,right_table:str,auth=Depends(principal)):
        a=authorized(auth,left_source); b=authorized(auth,right_source)
        if left_table not in getattr(a,"tables",{}) or right_table not in getattr(b,"tables",{}):
            raise HTTPException(404,"Table unavailable")
        try:
            route=path(graph(auth[0],auth[1][1]),(left_source,left_table),(right_source,right_table))
        except ValueError:
            raise HTTPException(409,"Invalid relationship configuration") from None
        return {"relationship_ids":route}

    @app.post("/v2/workflow")
    def run_workflow(body:Workflow,request:Request,auth=Depends(principal)):
        snap,(_,grants,_)=auth
        state=request.app.state
        if not state.slots.acquire(blocking=False): raise HTTPException(429,"Service busy")
        try:
            return execute(body,{n:snap.sources[n] for n in grants},graph(snap,grants))
        except ValueError:
            raise HTTPException(400,"Workflow rejected: invalid or over-budget plan") from None
        except Exception:
            raise HTTPException(502,"Workflow execution failed") from None
        finally:
            state.slots.release()

    @app.post("/v2/chart")
    def build_chart(body:ChartRequest,request:Request,auth=Depends(principal)):
        source=authorized(auth,body.source)
        if not isinstance(source,SQLConnector): raise HTTPException(400,"SQL source required")
        slots=request.app.state.slots
        if not slots.acquire(blocking=False): raise HTTPException(429,"Service busy")
        try:
            return chart(trend(source,body.plan))
        except ValueError:
            raise HTTPException(400,"Invalid chart plan") from None
        except Exception:
            raise HTTPException(502,"Chart retrieval failed") from None
        finally:
            slots.release()

    @app.get("/v2/traces/{ident}")
    def trace(ident:str,request:Request,auth=Depends(principal)):
        try:
            result=request.app.state.traces.get(ident,auth[1][0],auth[1][1],request.state.tenant)
        except Exception:
            raise HTTPException(503,"Trace storage unavailable") from None
        if result is None: raise HTTPException(404,"Trace unavailable")
        if request.app.state.store is not None:
            try:
                result["model_calls"] = request.app.state.store.recent_model_calls(
                    request.state.tenant, request.state.actor, 0, 100, ident)
            except Exception:
                result["model_calls"] = None
        return result

    @app.post("/v2/agent")
    @scoped
    def ask_agent(body:AgentRequest,request:Request,auth=Depends(principal)):
        if not settings().generation_enabled:
            raise HTTPException(409,"Model generation is disabled by runtime policy")
        src={n:authorized(auth,n) for n in body.sources}
        state=request.app.state
        if not state.requests.acquire(blocking=False): raise HTTPException(429,"Service busy")
        if not state.slots.acquire(blocking=False):
            state.requests.release()
            raise HTTPException(429,"Service busy")
        try:
            return agentic.run(body.question,src,graph(auth[0],set(src)),state.index)
        except PermissionError:
            raise HTTPException(403,"Model egress denied") from None
        except Exception:
            raise HTTPException(502,"Agent planning or execution failed") from None
        finally:
            state.slots.release()
            state.requests.release()

    @app.post("/v2/visual")
    def visual_search(body:VisualRequest,request:Request,auth=Depends(principal)):
        src=authorized(auth,body.source)
        state=request.app.state
        if not state.slots.acquire(blocking=False): raise HTTPException(429,"Service busy")
        try:
            return visual.search(src,state.clip,body.query,body.limit,body.reference,index=state.index)
        except PermissionError:
            raise HTTPException(403,"Visual indexing disabled") from None
        except Exception:
            raise HTTPException(502,"Visual search failed") from None
        finally:
            state.slots.release()

    @app.post("/v2/visual/index/{source}")
    def visual_index(source: str, request: Request, auth=Depends(principal)):
        src = authorized(auth, source)
        if not auth[1][2]:
            raise HTTPException(403, "Administrator required")
        state = request.app.state
        if not hasattr(state.index, "publish_visual"):
            raise HTTPException(503, "Persistent visual indexing requires Qdrant")
        if not state.slots.acquire(blocking=False):
            raise HTTPException(429, "Service busy")
        try:
            return visual.publish(src, state.clip, state.index)
        except PermissionError:
            raise HTTPException(403, "Visual indexing disabled") from None
        except Exception:
            raise HTTPException(502, "Visual index refresh failed") from None
        finally:
            state.slots.release()
