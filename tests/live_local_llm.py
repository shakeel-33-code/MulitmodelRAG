"""Credential-free real model smoke test; no prepared plan or mocked inference."""
import sqlite3
import os
from fastapi.testclient import TestClient
from ragcore.app import create_app
def test_local_model(tmp_path,monkeypatch):
    db=tmp_path/"inventory.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE products(name TEXT PRIMARY KEY, price INTEGER)")
        c.executemany("INSERT INTO products VALUES(?,?)",[("Lamp",20),("Chair",40)])
    model = os.getenv("OLLAMA_TEST_MODEL", "qwen2.5:3b")
    url = os.getenv("OLLAMA_TEST_URL", "http://127.0.0.1:11434/v1/chat/completions")
    for k,v in {"LOCAL_DB":"sqlite:///"+str(db),"LOCAL_TOKEN":"a"*32,
                "RAG_AGENT_ENABLED":"true","RAG_LLM_URL":url,
                "RAG_LLM_MODEL":model,"RAG_PLANNER_MODEL":model,
                "RAG_PLANNER_OUTPUT":"json_schema",
                "RAG_RESPONSE_OUTPUT":"json_schema",
                "RAG_MODEL_TIMEOUT":"150"}.items():monkeypatch.setenv(k,v)
    monkeypatch.delenv("RAG_LLM_KEY", raising=False)
    cfg={"users":{"a":{"token_env":"LOCAL_TOKEN","sources":["db"]}},
         "sources":{"db":{"kind":"sql","url_env":"LOCAL_DB","tables":{"products":["name","price"]},"allow_model_egress":True}}}
    with TestClient(create_app(cfg)) as c:
        r=c.post("/v1/chat",headers={"Authorization":"Bearer "+"a"*32},json={"question":"Which product costs exactly 20? Return its name and price."})
    assert r.status_code==200,r.text
    out=r.json()
    assert out["planner"]=="llm" and out["generation"]=="generated" and not out["partial"],out
    assert out["records"][0]["rows"]==[{"name":"Lamp","price":20}],out
    assert "lamp" in out["answer"].lower() and "20" in out["answer"],out
