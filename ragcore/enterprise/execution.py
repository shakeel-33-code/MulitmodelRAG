"""Typed dependent query graph with bounded, approved cross-database joins."""
from collections import defaultdict
from decimal import Decimal
import math
from typing import Literal, Annotated
from pydantic import Field, model_validator
from ragcore.contracts import Contract, DirectPlan, TrendPlan
from ragcore.structured import direct,trend
from ragcore.connectors import SQLConnector

class ReadStep(Contract):
    kind: Literal["read"]
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,32}$")
    source: str
    plan: DirectPlan

class TrendStep(Contract):
    kind: Literal["trend"]
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,32}$")
    source: str
    plan: TrendPlan

class JoinStep(Contract):
    kind: Literal["join"]
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,32}$")
    left: str
    right: str
    relationship: str

Step=Annotated[ReadStep|TrendStep|JoinStep,Field(discriminator="kind")]

class Workflow(Contract):
    steps: list[Step] = Field(min_length=1,max_length=8)
    output: str
    @model_validator(mode="after")
    def check(self):
        seen=set()
        for s in self.steps:
            if s.id in seen:
                raise ValueError("duplicate step ID")
            if isinstance(s,JoinStep) and (s.left not in seen or s.right not in seen or s.left==s.right):
                raise ValueError("join inputs must be distinct earlier steps")
            seen.add(s.id)
        if self.output not in seen:
            raise ValueError("unknown output")
        return self

MAX_JOIN_ROWS=1000

def key(value):
    # No implicit string/number identity coercion; NULL never matches.
    if value is None:
        return None
    if isinstance(value,bool):
        return (bool,value)
    if isinstance(value,(int,float,Decimal)):
        if ((isinstance(value, float) and not math.isfinite(value))
                or (isinstance(value, Decimal) and not value.is_finite())):
            raise ValueError("nonfinite join key")
        return ("number",value)
    if isinstance(value,str):
        return (str,value)
    raise ValueError("unsupported join key type")

def validate_workflow(workflow,sources,edges):
    """Validate dependencies, all permissions and relationship endpoints before I/O."""
    lineage={}
    schemas={}
    for step in workflow.steps:
        if isinstance(step,(ReadStep,TrendStep)):
            src=sources.get(step.source)
            if not isinstance(src,SQLConnector):
                raise ValueError("source unavailable")
            allowed=set(src.tables.get(step.plan.table,[]))
            if not allowed:
                raise ValueError("table unavailable")
            fields={f.column for f in step.plan.filters}
            if isinstance(step,ReadStep):
                cols=set(step.plan.columns or allowed)
                fields|=cols
                if step.plan.sort: fields.add(step.plan.sort)
                lineage[step.id]={(step.source,step.plan.table):step.id}
                schemas[step.id]={f"{step.id}.{c}" for c in cols}
            else:
                fields.add(step.plan.time_column)
                if step.plan.metric: fields.add(step.plan.metric)
                lineage[step.id]={}
                schemas[step.id]={"period","value"}
            if not fields<=allowed:
                raise ValueError("field unavailable")
        else:
            edge=edges.get(step.relationship)
            if edge is None:
                raise ValueError("relationship unavailable")
            l,r=lineage[step.left],lineage[step.right]
            if set(l)&set(r):
                raise ValueError("self/ambiguous joins unsupported")
            a,b=(edge.left.source,edge.left.table),(edge.right.source,edge.right.table)
            if a in l and b in r:
                lk=f"{l[a]}.{edge.left.column}"; rk=f"{r[b]}.{edge.right.column}"
            elif b in l and a in r:
                lk=f"{l[b]}.{edge.right.column}"; rk=f"{r[a]}.{edge.left.column}"
            else:
                raise ValueError("relationship does not connect inputs")
            if lk not in schemas[step.left] or rk not in schemas[step.right]:
                raise ValueError("join columns must be projected")
            lineage[step.id]={**l,**r}
            schemas[step.id]=schemas[step.left]|schemas[step.right]
    return lineage

def execute(workflow,sources,edges):
    lineage=validate_workflow(workflow,sources,edges)
    results={}
    trace=[]
    for step in workflow.steps:
        if isinstance(step,ReadStep):
            raw=direct(sources[step.source],step.plan)
            if raw["truncated"]:
                raise ValueError("read exceeds plan limit; narrow filters before joining")
            result=[{f"{step.id}.{k}":v for k,v in row.items()} for row in raw["rows"]]
        elif isinstance(step,TrendStep):
            result=trend(sources[step.source],step.plan)["rows"]
        else:
            edge=edges[step.relationship]
            l,r=lineage[step.left],lineage[step.right]
            a,b=(edge.left.source,edge.left.table),(edge.right.source,edge.right.table)
            if a in l:
                lk,rk=f"{l[a]}.{edge.left.column}",f"{r[b]}.{edge.right.column}"
            else:
                lk,rk=f"{l[b]}.{edge.right.column}",f"{r[a]}.{edge.left.column}"
            lookup=defaultdict(list)
            for row in results[step.right]:
                k=key(row[rk])
                if k is not None: lookup[k].append(row)
            result=[]
            for row in results[step.left]:
                k=key(row[lk])
                if k is None: continue
                for match in lookup.get(k,[]):
                    if len(result)>=MAX_JOIN_ROWS:
                        raise ValueError("join exceeds output budget")
                    result.append({**row,**match})
        results[step.id]=result
        trace.append({"step":step.id,"kind":step.kind,"rows":len(result)})
    return {"rows":results[workflow.output],"output":workflow.output,"steps":trace,
            "consistency":"independent source reads; no distributed transaction"}
