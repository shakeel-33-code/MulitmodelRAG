"""Integrated enterprise feature tests with deterministic model doubles."""
import io
import json
import sqlite3
from types import SimpleNamespace
import pytest
from PIL import Image
from fastapi.testclient import TestClient
from ragcore.app import create_app
from ragcore import models
from ragcore.enterprise.governance import mask
from ragcore.enterprise.visual import search
from ragcore.connectors import FileConnector
A={"Authorization":"Bearer "+"a"*32}
def response(value):
    return {"choices":[{"message":{"content":value if isinstance(value,str) else json.dumps(value)}}]}
@pytest.fixture
def config(tmp_path,monkeypatch):
    db=tmp_path/"inventory.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE products(id INTEGER PRIMARY KEY,name TEXT,price INTEGER)")
        c.execute("INSERT INTO products VALUES(1,'Lamp',20)")
    docs=tmp_path/"docs";docs.mkdir()
    (docs/"policy.txt").write_text("A desk lamp is available. Contact test@example.org.")
    Image.new("RGB",(16,16),"red").save(docs/"one.png")
    Image.new("RGB",(16,16),"blue").save(docs/"two.png")
    for k,v in {"INT_DB":"sqlite:///"+str(db),"INT_TOKEN":"a"*32,
                "RAG_LLM_URL":"https://mock.invalid/chat","RAG_LLM_MODEL":"answer",
                "RAG_PLANNER_MODEL":"planner"}.items(): monkeypatch.setenv(k,v)
    for k in ("RAG_AGENT_ENABLED","RAG_VERIFY_ENABLED","RAG_CORRECT_ENABLED","RAG_EMBED_URL"):
        monkeypatch.delenv(k,raising=False)
    return {"users":{"a":{"token_env":"INT_TOKEN","sources":["db","docs"],"admin":True}},
            "sources":{"db":{"kind":"sql","url_env":"INT_DB","tables":{"products":["id","name","price"]},"allow_model_egress":True},
                       "docs":{"kind":"files","root":str(docs),"allow_model_egress":True,"mask_model_pii":True,"allow_visual_index":True}}}
def test_masking_and_verification(config,monkeypatch):
    monkeypatch.setenv("RAG_VERIFY_ENABLED","true")
    calls=[]
    def fake(url,model,key,payload):
        calls.append(model)
        assert "test@example.org" not in json.dumps(payload)
        if model=="RAG_VERIFIER_MODEL": return response({"supported":False,"citations":["E1"],"reason":"wrong number"})
        return response("A million lamps [E1].")
    monkeypatch.setattr(models,"call_model",fake)
    with TestClient(create_app(config)) as c:
        r=c.post("/v1/chat",headers=A,json={"question":"desk lamp","mode":"hybrid","sources":["docs"]})
    assert r.status_code==200,r.text
    out=r.json()
    assert out["generation"]=="extractive" and out["partial"]
    assert "answer_verification_rejected" in str(out["diagnostics"])
    assert calls==["RAG_LLM_MODEL","RAG_VERIFIER_MODEL"]
def test_approved_verification(config,monkeypatch):
    monkeypatch.setenv("RAG_VERIFY_ENABLED","true")
    def fake(url,model,key,payload):
        if model=="RAG_VERIFIER_MODEL": return response({"supported":True,"citations":["E1"],"reason":"supported"})
        return response("A desk lamp is available [E1].")
    monkeypatch.setattr(models,"call_model",fake)
    with TestClient(create_app(config)) as c:
        out=c.post("/v1/chat",headers=A,json={"question":"desk lamp","mode":"hybrid","sources":["docs"]}).json()
    assert out["generation"]=="generated" and not out["partial"]
def test_rewrite_and_original_question(config,monkeypatch):
    monkeypatch.setenv("RAG_CORRECT_ENABLED","true")
    def fake(url,model,key,payload):
        if model=="RAG_PLANNER_MODEL": return response({"query":"desk lamp"})
        assert json.loads(payload["messages"][1]["content"])["question"]=="luminaire"
        return response("A desk lamp is available [E1].")
    monkeypatch.setattr(models,"call_model",fake)
    with TestClient(create_app(config)) as c:
        out=c.post("/v1/chat",headers=A,json={"question":"luminaire","mode":"hybrid","sources":["docs"]}).json()
    assert out["correction"]=="retried" and out["generation"]=="generated"
    assert out["evidence"]


def test_alias_correction_with_no_model_egress(config, monkeypatch):
    monkeypatch.setenv("RAG_CORRECT_ENABLED", "true")
    monkeypatch.delenv("RAG_LLM_URL", raising=False)
    config["sources"]["docs"].update(allow_model_egress=False, search_aliases={"luminaire": "desk lamp"})
    with TestClient(create_app(config)) as client:
        response = client.post("/v1/chat", headers=A, json={"question": "luminaire", "mode": "hybrid", "sources": ["docs"]})
    assert response.status_code == 200, response.text
    assert response.json()["correction"] == "retried" and "A desk lamp" in response.json()["answer"]
def test_agent_workflow(config,monkeypatch):
    def fake(url,model,key,payload):
        if model=="RAG_PLANNER_MODEL":
            return response({"steps":[{"kind":"read","id":"p","source":"db","plan":{"table":"products","columns":["name","price"]}}],"output":"p"})
        return response("Lamp costs 20 [E1].")
    monkeypatch.setattr(models,"call_model",fake)
    with TestClient(create_app(config)) as c:
        r=c.post("/v2/agent",headers=A,json={"question":"What is the price?","sources":["db"]})
    assert r.status_code==200,r.text
    assert r.json()["rows"]==[{"p.name":"Lamp","p.price":20}]
    assert r.json()["generation"]=="generated"
def test_visual_contract(config,monkeypatch):
    class Encoder:
        def query(self,text): return [1,0]
        def image(self,data):
            with Image.open(io.BytesIO(data)) as im:
                r,_,b=im.convert("RGB").getpixel((0,0))
            return [1,0] if r>b else [0,1]
    with TestClient(create_app(config)) as c:
        c.app.state.clip=Encoder()
        r=c.post("/v2/visual",headers=A,json={"source":"docs","query":"red"})
        assert r.status_code==200,r.text
        assert [h["image_ref"] for h in r.json()["evidence"]]==["one.png"]
        assert c.post("/v2/visual",headers=A,json={"source":"docs","reference":"../inventory.db"}).status_code==502
        assert c.post("/v2/visual",headers=A,json={"source":"docs","query":"red","reference":"one.png"}).status_code==422
def test_mask():
    assert mask("test@example.org")=="[EMAIL]"
