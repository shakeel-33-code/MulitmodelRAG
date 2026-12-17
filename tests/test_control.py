"""Versioned policy authorization, isolation and actual use by the runtime."""
from copy import deepcopy
from fastapi.testclient import TestClient
from ragcore.app import create_app
from ragcore import models
from ragcore.runtime import settings, revision
import json
import sqlite3

def auth(char):
    return {"Authorization": "Bearer " + char * 32}

def fixture(tmp_path, monkeypatch):
    db = tmp_path / "orders.db"
    with sqlite3.connect(db) as c:
        c.execute("create table orders (name text, amount integer)")
        c.execute("insert into orders values ('Lamp', 20)")
    for k,v in {"CONTROL_A":"a"*32, "CONTROL_B":"b"*32, "CONTROL_C":"c"*32,
                "CONTROL_DB":f"sqlite:///{db}", "RAG_STATE_URL":f"sqlite:///{tmp_path/'state.db'}",
                "RAG_LLM_URL":"https://model.example.test/chat","RAG_LLM_MODEL":"base-model",
                "RAG_ALLOWED_LLM_MODELS":"alternative","RAG_AGENT_ENABLED":"false"}.items():
        monkeypatch.setenv(k,v)
    for k in ["RAG_EMBED_URL","RAG_QDRANT_URL","RAG_REDIS_URL","RAG_VERIFY_ENABLED"]:
        monkeypatch.delenv(k,raising=False)
    source={"kind":"sql","url_env":"CONTROL_DB","tables":{"orders":["name","amount"]},"allow_model_egress":True}
    return {"users":{"admin":{"token_env":"CONTROL_A","sources":["orders"],"admin":True,"tenant":"one"},
                     "member":{"token_env":"CONTROL_B","sources":["orders"],"tenant":"one"},
                     "other":{"token_env":"CONTROL_C","sources":["other"],"admin":True,"tenant":"two"}},
            "sources":{"orders":{**source,"tenant":"one"},"other":{**source,"tenant":"two"}}}

def test_versioned_runtime_and_provider_application(tmp_path, monkeypatch):
    cfg=fixture(tmp_path,monkeypatch)
    seen=[]
    def fake(url, model, key, payload):
        seen.append((revision(),settings().response_model,payload))
        if "schema" in json.loads(payload["messages"][1]["content"]):
            return {"choices":[{"message":{"content":json.dumps({"table":"orders","columns":["name","amount"]})}}]}
        return {"choices":[{"message":{"content":"Lamp costs 20 [E1]."}}]}
    monkeypatch.setattr(models,"call_model",fake)
    with TestClient(create_app(cfg)) as c:
        initial=c.get("/v3/control",headers=auth("a")).json()
        assert initial["revision"]==0 and initial["durable"]
        assert c.get("/v3/control").status_code==401
        policy=deepcopy(initial["policy"])
        policy["settings"].update(response_model="alternative",temperature=.2,response_tokens=900)
        policy["prompts"]={"response":"Use concise accounting language.","structured":"Prefer amount in results."}
        body={"expected_revision":0,"policy":policy,"note":"Test version"}
        assert c.put("/v3/control",headers=auth("b"),json=body).status_code==403
        bad=deepcopy(body);bad["policy"]["settings"]["response_model"]="unapproved"
        assert c.put("/v3/control",headers=auth("a"),json=bad).status_code==422
        r=c.put("/v3/control",headers=auth("a"),json=body)
        assert r.status_code==200,r.text
        assert r.json()["revision"]==1
        assert c.put("/v3/control",headers=auth("a"),json=body).status_code==409
        assert c.get("/v3/control",headers=auth("b")).json()["revision"]==1
        assert c.get("/v3/control",headers=auth("c")).json()["revision"]==0
        result=c.post("/v1/chat",headers=auth("b"),json={"question":"Find Lamp","mode":"direct","sources":["orders"]})
        assert result.status_code==200,result.text
        assert result.json()["policy_revision"]==1
        assert result.json()["generation"]=="generated"
        assert seen[0][0:2]==(1,"alternative")
        assert "Prefer amount in results." in seen[0][2]["messages"][0]["content"]
        assert "Use concise accounting language." in seen[1][2]["messages"][0]["content"]
        assert seen[1][2]["temperature"]==.2 and seen[1][2]["max_tokens"]==900
        trace=c.get("/v2/traces/"+result.json()["request_id"],headers=auth("b")).json()
        assert trace["policy_revision"]==1
        assert c.post("/v3/control/restore",headers=auth("c"),json={"version":0,"expected_revision":0}).status_code==404
    with TestClient(create_app(cfg)) as c:
        assert c.get("/v3/control",headers=auth("a")).json()["revision"]==1
        restored=c.post("/v3/control/restore",headers=auth("a"),json={"version":0,"expected_revision":1})
        assert restored.status_code==200,restored.text
        assert restored.json()["revision"]==2
        assert restored.json()["policy"]["prompts"]=={}
        policy=restored.json()["policy"];policy["settings"]["generation_enabled"]=False
        assert c.put("/v3/control",headers=auth("a"),json={"expected_revision":2,"policy":policy}).status_code==200
        seen.clear()
        output=c.post("/v1/chat",headers=auth("a"),json={"question":"Lamp","mode":"hybrid"}).json()
        assert output["generation"]=="extractive" and output["policy_revision"]==3 and not seen

def test_read_only_without_store(tmp_path,monkeypatch):
    cfg=fixture(tmp_path,monkeypatch);monkeypatch.delenv("RAG_STATE_URL")
    with TestClient(create_app(cfg)) as c:
        resp=c.get("/v3/control",headers=auth("a")).json()
        assert not resp["durable"]
        assert c.put("/v3/control",headers=auth("a"),json={"expected_revision":0,"policy":resp["policy"]}).status_code==503
        page=c.get("/")
        assert "workspace-assets/app.js" in page.text
        assert "script-src 'self'" in page.headers["content-security-policy"]
        assert c.get("/workspace-assets/app.js").status_code==200
