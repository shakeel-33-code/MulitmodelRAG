"""Schema-constrained intent and execution planning, separate from query execution."""
from __future__ import annotations
import json
import os
from typing import Literal
from pydantic import Field, model_validator
from ragcore.contracts import Contract, DirectPlan, TrendPlan
from ragcore import models
from .prompts import INTENT_PLANNER_V1
from ragcore.runtime import prompt, settings
from ragcore.enterprise.governance import outbound_question

class ExecutionPlan(Contract):
    mode: Literal["direct","semantic","image","trend","hybrid"]
    sources: list[str] = Field(default_factory=list, max_length=16)
    direct: dict[str,DirectPlan] = Field(default_factory=dict,max_length=16)
    trend: dict[str,TrendPlan] = Field(default_factory=dict,max_length=16)
    clarification: str | None = Field(default=None,max_length=500)

    @model_validator(mode="after")
    def check(self):
        if self.clarification:
            if self.sources or self.direct or self.trend:
                raise ValueError("clarification must not include execution")
        else:
            if not self.sources or len(set(self.sources))!=len(self.sources):
                raise ValueError("unique sources required")
            if not (set(self.direct)|set(self.trend))<=set(self.sources):
                raise ValueError("unselected plan source")
            if self.mode not in {"direct","hybrid"} and self.direct:
                raise ValueError("direct plan incompatible with mode")
            if self.mode not in {"trend","hybrid"} and self.trend:
                raise ValueError("trend plan incompatible with mode")
        return self

def catalog_for(sources,index):
    result={}
    for name,source in sources.items():
        if not source.spec.get("allow_model_egress",False):
            continue
        desc=source.describe()
        item={"kind":desc.get("kind"),"capabilities":desc.get("capabilities",[]),
              "semantic_index":index.status(source)["indexed"]}
        if desc.get("kind")=="sql":
            item["tables"]={t:{c:str(source.reflected[t].c[c].type)[:100] for c in cols}
                            for t,cols in source.tables.items()}
        # Optional trusted operator metadata, no secret config fields.
        if source.spec.get("description"):
            item["description"]=str(source.spec["description"])[:500]
        if source.spec.get("time_coverage"):
            item["time_coverage"]=source.spec["time_coverage"]
        result[name]=item
    return result

def validate_plan(plan,catalog,requested_mode):
    if requested_mode!="auto" and plan.mode!=requested_mode:
        raise ValueError("requested mode changed")
    if plan.clarification:
        return
    if not set(plan.sources)<=set(catalog):
        raise ValueError("unapproved source")
    for name in plan.sources:
        cap=catalog[name]
        if plan.mode in {"direct","trend"}:
            if cap["kind"]!="sql":
                raise ValueError("structured mode requires SQL capability")
            if name not in (plan.direct if plan.mode=="direct" else plan.trend):
                raise ValueError("structured plan missing")
        if plan.mode=="semantic" and not cap["semantic_index"]:
            raise ValueError("semantic source index missing")
        if plan.mode=="image" and "image_metadata" not in cap["capabilities"]:
            raise ValueError("image capability missing")
    for name,p in plan.direct.items():
        tables=catalog[name].get("tables",{})
        columns=tables.get(p.table,{})
        fields=set(p.columns or columns)|{f.column for f in p.filters}
        if p.sort: fields.add(p.sort)
        if not columns or not fields<=set(columns):
            raise ValueError("unauthorized direct fields")
    for name,p in plan.trend.items():
        columns=catalog[name].get("tables",{}).get(p.table,{})
        fields={p.time_column}|{f.column for f in p.filters}
        if p.metric: fields.add(p.metric)
        if not columns or not fields<=set(columns):
            raise ValueError("unauthorized trend fields")

def provider_schema(catalog, mode):
    schema = ExecutionPlan.model_json_schema()
    properties = schema["properties"]
    properties["sources"]["items"] = {"type": "string", "enum": sorted(catalog)}
    if mode != "auto":
        properties["mode"]["enum"] = [mode]
    sql_sources = sorted(name for name, source in catalog.items() if source["kind"] == "sql")
    for key, definition in (("direct", "DirectPlan"), ("trend", "TrendPlan")):
        properties[key]["properties"] = {name: {"$ref": f"#/$defs/{definition}"} for name in sql_sources}
        properties[key]["additionalProperties"] = False
    return schema


def plan_question(body,sources,index):
    catalog=catalog_for(sources,index)
    if not catalog or set(catalog)!=set(sources):
        # Do not silently omit private sources or send their schema to the model.
        raise PermissionError("agent planning requires source egress opt-in")
    outbound_question(body.question,sources.values())
    structured = settings().planner_output == "json_schema"
    schema = provider_schema(catalog, body.mode) if structured else ExecutionPlan.model_json_schema()
    response_format = {"type": "json_schema", "json_schema": {"name": "execution_plan", "schema": schema}} if structured else {"type": "json_object"}
    request={"question":body.question,"requested_mode":body.mode,
             "catalog":catalog,"schema":schema}
    result=models.call_model("RAG_LLM_URL","RAG_PLANNER_MODEL","RAG_LLM_KEY",{
        "temperature":0,"max_tokens":1600,"response_format":response_format,
        "messages":[{"role":"system","content":prompt("intent", INTENT_PLANNER_V1)},
                    {"role":"user","content":json.dumps(request,ensure_ascii=False)}]})
    plan=ExecutionPlan.model_validate_json(result["choices"][0]["message"]["content"])
    validate_plan(plan,catalog,body.mode)
    return plan

def enabled():
    return settings().planner_enabled and settings().generation_enabled
