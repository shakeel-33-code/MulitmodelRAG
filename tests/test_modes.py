import sqlite3
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from ragcore.app import create_app
from ragcore import models

AUTH={"Authorization":"Bearer "+"a"*32}
OTHER={"Authorization":"Bearer "+"b"*32}

@pytest.fixture
def platform(tmp_path,monkeypatch):
    db=tmp_path/"data.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE sales (id INTEGER PRIMARY KEY, product TEXT, sold TEXT, amount REAL, secret TEXT)")
        c.executemany("INSERT INTO sales VALUES (?,?,?,?,?)",[(1,"Notebook","2026-01-01",10,"private"),(2,"Lamp","2026-01-02",20,"private"),(3,"Notebook","2026-02-01",30,"private")])
    docs=tmp_path/"docs"; docs.mkdir()
    (docs/"policy.txt").write_text("Notebook returns accepted within thirty days.")
    Image.new("RGB",(16,16)).save(docs/"lamp.png")
    (docs/"lamp.png.caption.txt").write_text("Desk lamp lighting")
    monkeypatch.setenv("MODE_DB","sqlite:///"+str(db))
    monkeypatch.setenv("MODE_A","a"*32)
    monkeypatch.setenv("MODE_B","b"*32)
    monkeypatch.setenv("RAG_INDEX_PATH",str(tmp_path/"index.db"))
    monkeypatch.setenv("RAG_EMBED_URL","https://mock.invalid/embeddings")
    monkeypatch.setenv("RAG_EMBED_MODEL","synthetic")
    monkeypatch.delenv("RAG_LLM_URL",raising=False)
    def fake(url,model,key,payload):
        def vector(t):
            return [1,0] if any(w in t.lower() for w in ("notebook","stationery","returns")) else [0,1]
        return {"data":[{"index":i,"embedding":vector(t)} for i,t in enumerate(payload["input"])]}
    monkeypatch.setattr(models,"call_model",fake)
    config={"users":{"a":{"token_env":"MODE_A","sources":["sales","docs"],"admin":True},
                     "b":{"token_env":"MODE_B","sources":["docs"]}},
            "sources":{"sales":{"kind":"sql","url_env":"MODE_DB","tables":{"sales":["id","product","sold","amount"]},"allow_model_egress":True},
                       "docs":{"kind":"files","root":str(docs),"allow_model_egress":True}}}
    with TestClient(create_app(config)) as c:
        yield c

def ask(c,**kwargs):
    r=c.post("/v1/chat",headers=AUTH,json={"question":"Notebook",**kwargs})
    assert r.status_code==200,r.text
    return r.json()

def test_direct(platform):
    r=ask(platform,mode="direct",sources=["sales"],direct={"sales":{"table":"sales","columns":["product","amount"],"filters":[{"column":"amount","op":"gte","value":20}],"sort":"amount","descending":True}})
    assert r["records"][0]["rows"]==[{"product":"Notebook","amount":30},{"product":"Lamp","amount":20}]
    assert "private" not in str(r)

def test_direct_column_policy(platform):
    r=ask(platform,mode="direct",sources=["sales"],direct={"sales":{"table":"sales","columns":["secret"]}})
    assert not r["records"] and r["partial"]

def test_trend(platform):
    r=ask(platform,mode="trend",sources=["sales"],trend={"sales":{"table":"sales","time_column":"sold","operation":"sum","metric":"amount","grain":"month","start":"2026-01-01","end":"2026-03-01"}})
    assert r["analytics"][0]["rows"]==[{"period":"2026-01-01","value":30.0},{"period":"2026-02-01","value":30.0}]
    assert r["analytics"][0]["chart"]["type"]=="line"

def test_image(platform):
    r=ask(platform,question="desk lamp photo",mode="image",sources=["docs"])
    assert r["evidence"] and all(h.get("image_ref") for h in r["evidence"])

def test_index_semantic_incremental(platform):
    assert platform.post("/v1/index/docs",headers=OTHER).status_code==403
    a=platform.post("/v1/index/docs",headers=AUTH).json()
    b=platform.post("/v1/index/docs",headers=AUTH).json()
    assert a["embedded"]>0 and b["embedded"]==0 and b["reused"]==a["items"]
    r=ask(platform,question="stationery",mode="semantic",sources=["docs"])
    assert "Notebook" in r["answer"]
    assert platform.delete("/v1/index/docs",headers=AUTH).status_code==200
    assert ask(platform,mode="semantic",sources=["docs"])["partial"]

def test_hybrid(platform):
    assert platform.post("/v1/index/docs",headers=AUTH).status_code==200
    r=ask(platform,mode="hybrid")
    assert {h["source"] for h in r["evidence"]}=={"sales","docs"}
    assert all("fusion_score" in h for h in r["evidence"])

def test_scope(platform):
    r=platform.post("/v1/chat",headers=OTHER,json={"question":"Notebook","mode":"direct","sources":["sales"]})
    assert r.status_code==404

def test_auto_and_validation(platform):
    assert ask(platform,question="show image of lamp",sources=["docs"])["mode"]=="image"
    assert platform.post("/v1/chat",headers=AUTH,json={"question":"a","mode":"raw_sql"}).status_code==422
