import sqlite3
import pytest
from fastapi.testclient import TestClient
from ragcore.app import create_app
from ragcore.enterprise.tenant import validate
from ragcore.enterprise.statistics import summarize
A={"Authorization":"Bearer "+"a"*32}
B={"Authorization":"Bearer "+"b"*32}
@pytest.fixture
def fixture(tmp_path,monkeypatch):
    db=tmp_path/"db.sqlite"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE parent(id INTEGER PRIMARY KEY, name TEXT, private TEXT)")
        c.execute("CREATE TABLE child(id INTEGER PRIMARY KEY,parent_id INTEGER REFERENCES parent(id), day TEXT, value INTEGER)")
        c.execute("INSERT INTO parent VALUES(1,'Alice','hidden')")
        c.executemany("INSERT INTO child VALUES(?,?,?,?)",[(1,1,"2026-01-01",5),(2,1,"2026-02-01",15)])
    for k,v in {"SRC_DB":"sqlite:///"+str(db),"SRC_A":"a"*32,"SRC_B":"b"*32}.items():monkeypatch.setenv(k,v)
    for k in ("RAG_AGENT_ENABLED","RAG_LLM_URL","RAG_EMBED_URL"):monkeypatch.delenv(k,raising=False)
    spec={"kind":"sql","url_env":"SRC_DB","tables":{"parent":["id","name"],"child":["id","parent_id","day","value"]},"tenant":"alpha"}
    cfg={"users":{"a":{"token_env":"SRC_A","sources":["db"],"tenant":"alpha","admin":True},"b":{"token_env":"SRC_B","sources":[],"tenant":"beta","admin":True}},"sources":{"db":spec},"connector_templates":{"t":spec}}
    with TestClient(create_app(cfg)) as c:yield c,cfg
def test_intelligence_and_graph(fixture):
    c,_=fixture
    r=c.get("/v2/intelligence/db",headers=A)
    assert r.status_code==200 and r.json()["status"]=="ok",r.text
    assert "private" not in r.text
    assert r.json()["schema"]["foreign_keys"][0]["target_table"]=="parent"
    assert c.get("/v2/intelligence/db",headers=A).json()["schema_changed"] is False
    assert len(c.get("/v2/graph",headers=A).json()["edges"])==1
    assert c.get("/v2/graph",headers=B).json()["edges"]==[]
    assert c.get("/v2/profile/db/parent",headers=A).json()["sample_size"]==1
def test_tenant_boundaries(fixture):
    c,cfg=fixture
    assert c.get("/v2/intelligence/db",headers=B).status_code==404
    assert c.get("/v2/studio/templates",headers=B).json()=={}
    assert c.post("/admin/reload",headers=B).status_code==403
    cfg["users"]["b"]["sources"]=["db"]
    with pytest.raises(ValueError):validate(cfg)
def test_independent_verification(fixture):
    c,_=fixture
    body={"source":"db","kind":"direct","plan":{"table":"parent","columns":["name"]},"claimed":[{"name":"Alice"}]}
    assert c.post("/v2/verify",headers=A,json=body).json()["verified"]
    body["claimed"]=[{"name":"Bob"}]
    assert not c.post("/v2/verify",headers=A,json=body).json()["verified"]
def test_stats_and_evaluation(fixture):
    c,_=fixture
    r=c.post("/v2/statistics",headers=A,json={"source":"db","plan":{"table":"child","time_column":"day","operation":"sum","metric":"value","grain":"month","start":"2026-01-01","end":"2026-03-01"}})
    assert r.status_code==200,r.text
    assert r.json()["mean"]==10 and r.json()["observed_change_percent"]==200
    assert c.post("/v2/evaluate",headers=A,json={"expected":["a","b"],"actual":["a","x","a"],"k":2}).json()["recall_at_k"]==0.5
def test_provenance(fixture):
    c,_=fixture
    r=c.post("/v1/chat",headers=A,json={"question":"Alice","mode":"direct","sources":["db"]})
    assert r.status_code==200,r.text
    assert len(r.json()["evidence"][0]["provenance"]["content_sha256"])==64
