"""Enterprise routes reuse the platform's snapshot authorization."""
from pathlib import Path
import os
from fastapi import Depends,HTTPException,Request
from fastapi.responses import HTMLResponse
from pydantic import Field
from ragcore.contracts import Contract,TrendPlan
from ragcore.structured import trend
from ragcore.connectors import SQLConnector
from .relationships import graph,path
from .execution import Workflow,execute
from .studio import Activate,activate,templates,persist
from .analytics import chart

class ChartRequest(Contract):
    source: str
    plan: TrendPlan

def register_enterprise(app,principal,authorized,snapshot_factory,mutable_config):
    @app.get("/studio",response_class=HTMLResponse)
    def ui():
        return Path(__file__).with_name("studio.html").read_text()

    @app.get("/v2/studio/templates")
    def list_templates(auth=Depends(principal)):
        if not auth[1][2]: raise HTTPException(403,"Administrator required")
        return templates(auth[0].config)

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
        result=request.app.state.traces.get(ident,auth[1][0],auth[1][1])
        if result is None: raise HTTPException(404,"Trace unavailable")
        return result
