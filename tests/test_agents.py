"""Agent integration with deterministic provider doubles, not live inference."""
import json
import sqlite3
import httpx
import pytest
from fastapi.testclient import TestClient
from ragcore.app import create_app
from ragcore import models

AUTH={"Authorization":"Bearer "+"a"*32}
PLAN={"mode":"direct","sources":["inventory"],"direct":{"inventory":{
    "table":"products","columns":["name","price"],"filters":[{"column":"price","op":"gt","value":10}],
    "sort":"price","descending":True,"limit":5}},"trend":{},"clarification":None}

@pytest.fixture
def setup(tmp_path,monkeypatch):
    db=tmp_path/"demo.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE products(name TEXT, price REAL, private_note TEXT)")
        c.executemany("INSERT INTO products VALUES(?,?,?)",[("Notebook",5,"hidden"),("Lamp",20,"hidden")])
    for k,v in {"AGENT_DB":"sqlite:///"+str(db),"AGENT_TOKEN":"a"*32,
                "RAG_AGENT_ENABLED":"true","RAG_LLM_URL":"https://model.example.test/chat",
                "RAG_LLM_MODEL":"response","RAG_PLANNER_MODEL":"planner"}.items():
        monkeypatch.setenv(k,v)
    cfg={"users":{"a":{"token_env":"AGENT_TOKEN","sources":["inventory"]}},
         "sources":{"inventory":{"kind":"sql","url_env":"AGENT_DB","tables":{"products":["name","price"]},
                                  "allow_model_egress":True}}}
    return cfg

def test_agent_end_to_end(setup,monkeypatch):
    calls=[]
    def fake(url,model,key,payload):
        calls.append(model)
        data=json.loads(payload["messages"][1]["content"])
        if model=="RAG_PLANNER_MODEL":
            assert data["question"]=="What products cost more than ten?"
            assert "private_note" not in json.dumps(data)
            return {"choices":[{"message":{"content":json.dumps(PLAN)}}]}
        assert "Lamp" in json.dumps(data) and "hidden" not in json.dumps(data)
        return {"choices":[{"message":{"content":"Lamp costs 20 [E1]."}}]}
    monkeypatch.setattr(models,"call_model",fake)
    with TestClient(create_app(setup)) as c:
        r=c.post("/v1/chat",headers=AUTH,json={"question":"What products cost more than ten?"})
    assert r.status_code==200,r.text
    out=r.json()
    assert out["planner"]=="llm" and out["generation"]=="generated" and not out["partial"]
    assert out["records"][0]["rows"]==[{"name":"Lamp","price":20}]
    assert out["answer"]=="Lamp costs 20 [E1]."
    assert calls==["RAG_PLANNER_MODEL","RAG_LLM_MODEL"]

def test_invalid_plan_fails_closed(setup,monkeypatch):
    plan=json.loads(json.dumps(PLAN))
    plan["direct"]["inventory"]["columns"]=["private_note"]
    monkeypatch.setattr(models,"call_model",lambda *a:{"choices":[{"message":{"content":json.dumps(plan)}}]})
    with TestClient(create_app(setup)) as c:
        assert c.post("/v1/chat",headers=AUTH,json={"question":"Show private information"}).status_code==502

def test_egress_policy(setup,monkeypatch):
    setup["sources"]["inventory"]["allow_model_egress"]=False
    def forbidden(*a):
        pytest.fail("private source must not be sent to model")
    monkeypatch.setattr(models,"call_model",forbidden)
    with TestClient(create_app(setup)) as c:
        assert c.post("/v1/chat",headers=AUTH,json={"question":"What is available?"}).status_code==403

def test_clarification(setup,monkeypatch):
    plan={"mode":"trend","sources":[],"direct":{},"trend":{},"clarification":"Which date range?"}
    monkeypatch.setattr(models,"call_model",lambda *a:{"choices":[{"message":{"content":json.dumps(plan)}}]})
    with TestClient(create_app(setup)) as c:
        r=c.post("/v1/chat",headers=AUTH,json={"question":"Show trends"})
    assert r.status_code==200 and r.json()["generation"]=="clarification"
    assert r.json()["evidence"]==[]

def test_explicit_plan_bypasses_agent(setup,monkeypatch):
    calls=[]
    def fake(url,model,key,payload):
        calls.append(model)
        return {"choices":[{"message":{"content":"Lamp costs 20 [E1]."}}]}
    monkeypatch.setattr(models,"call_model",fake)
    with TestClient(create_app(setup)) as c:
        r=c.post("/v1/chat",headers=AUTH,json={"question":"Show expensive products","mode":"direct",
            "direct":PLAN["direct"]})
    assert r.status_code==200 and r.json()["planner"]=="explicit"
    assert calls==["RAG_LLM_MODEL"]


def test_model_transport_failure_uses_local_retrieval(setup, monkeypatch):
    calls = []

    def unreachable(url, model, key, payload):
        calls.append(model)
        raise httpx.ConnectError("synthetic provider outage")

    monkeypatch.setattr(models, "call_model", unreachable)
    with TestClient(create_app(setup)) as client:
        response = client.post("/v1/chat", headers=AUTH, json={"question": "Find the Lamp"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["planner"] == "rules_fallback" and data["generation"] == "extractive" and data["partial"]
    assert "Lamp" in data["answer"] and calls == ["RAG_PLANNER_MODEL"]


def test_direct_mode_degrades_to_bounded_search_without_reinvoking_provider(setup, monkeypatch):
    calls = []
    def unreachable(*args):
        calls.append(args[1])
        raise httpx.ConnectError("synthetic outage")
    monkeypatch.setenv("RAG_AGENT_ENABLED","false")
    monkeypatch.setattr(models,"call_model",unreachable)
    with TestClient(create_app(setup)) as c:
        result = c.post("/v1/chat",headers=AUTH,json={"question":"Find Lamp","mode":"direct"}).json()
    assert result["generation"] == "extractive" and result["partial"]
    assert "Lamp" in result["answer"] and len(calls) == 1
    assert any(d["status"] == "provider_unavailable" for d in result["diagnostics"])
