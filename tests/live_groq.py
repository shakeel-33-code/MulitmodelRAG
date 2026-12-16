"""Opt-in real Groq smoke test: public/synthetic data only; no mocked inference."""
import os
import sqlite3
import time
import pytest
from fastapi.testclient import TestClient
from ragcore.app import create_app

def test_live_groq_natural_language(tmp_path,monkeypatch):
    assert os.getenv("GROQ_API_KEY"),"GROQ_API_KEY required for live qualification"
    db=tmp_path/"inventory.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE products (name TEXT PRIMARY KEY, price INTEGER)")
        c.executemany("INSERT INTO products VALUES (?,?)",[("Notebook",5),("Lamp",20),("Chair",40)])
    for k,v in {"LIVE_DB":"sqlite:///"+str(db),"LIVE_TOKEN":"live-test-token-not-a-secret-123",
                "RAG_AGENT_ENABLED":"true","RAG_LLM_URL":"https://api.groq.com/openai/v1/chat/completions",
                "RAG_LLM_MODEL":os.getenv("GROQ_TEST_MODEL","llama-3.3-70b-versatile"),
                "RAG_PLANNER_MODEL":os.getenv("GROQ_TEST_MODEL","llama-3.3-70b-versatile")}.items():
        monkeypatch.setenv(k,v)
    monkeypatch.delenv("RAG_LLM_KEY",raising=False)
    cfg={"users":{"operator":{"token_env":"LIVE_TOKEN","sources":["inventory"]}},
         "sources":{"inventory":{"kind":"sql","url_env":"LIVE_DB","tables":{"products":["name","price"]},
                                 "allow_model_egress":True}}}
    with TestClient(create_app(cfg)) as c:
        start=time.perf_counter()
        r=c.post("/v1/chat",headers={"Authorization":"Bearer "+os.environ["LIVE_TOKEN"]},
            json={"question":"Which product costs exactly 20? Give its name and price."})
        assert r.status_code==200,r.text
        out=r.json()
        assert out["planner"]=="llm" and out["generation"]=="generated" and not out["partial"],out
        assert out["records"][0]["rows"]==[{"name":"Lamp","price":20}],out
        assert "lamp" in out["answer"].lower() and "20" in out["answer"] and "[E1]" in out["answer"],out
        print("GROQ_LIVE_PASS",round(time.perf_counter()-start,3),"seconds")
