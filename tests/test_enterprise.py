import sqlite3
import pytest
from fastapi.testclient import TestClient
from ragcore.app import create_app
from ragcore.enterprise.traces import TraceStore

A={"Authorization":"Bearer "+"a"*32}
B={"Authorization":"Bearer "+"b"*32}
def relation():
    return {"id":"customer_order","left":{"source":"customers","table":"customers","column":"id"},
            "right":{"source":"orders","table":"orders","column":"customer_id"}}
def workflow():
    return {"steps":[
        {"kind":"read","id":"c","source":"customers","plan":{"table":"customers","columns":["id","name"]}},
        {"kind":"read","id":"o","source":"orders","plan":{"table":"orders","columns":["customer_id","amount"]}},
        {"kind":"join","id":"j","left":"c","right":"o","relationship":"customer_order"}],"output":"j"}

@pytest.fixture
def client(tmp_path,monkeypatch):
    a=tmp_path/"a.db"; b=tmp_path/"b.db"
    with sqlite3.connect(a) as c:
        c.execute("CREATE TABLE customers(id INTEGER PRIMARY KEY,name TEXT,private TEXT)")
        c.executemany("INSERT INTO customers VALUES(?,?,?)",[(1,"Ada","secret"),(2,"Lin","secret")])
    with sqlite3.connect(b) as c:
        c.execute("CREATE TABLE orders(id INTEGER PRIMARY KEY,customer_id INTEGER,amount REAL,day TEXT)")
        c.executemany("INSERT INTO orders VALUES(?,?,?,?)",[(1,1,20,"2026-01-01"),(2,1,30,"2026-01-02"),(3,2,40,"2026-02-01"),(4,None,99,"2026-02-01")])
    for k,v in {"ENT_A":"a"*32,"ENT_B":"b"*32,"ENT_DB_A":"sqlite:///"+str(a),"ENT_DB_B":"sqlite:///"+str(b)}.items(): monkeypatch.setenv(k,v)
    for k in ("RAG_AGENT_ENABLED","RAG_LLM_URL","RAG_EMBED_URL"): monkeypatch.delenv(k,raising=False)
    ca={"kind":"sql","url_env":"ENT_DB_A","tables":{"customers":["id","name"]}}
    cb={"kind":"sql","url_env":"ENT_DB_B","tables":{"orders":["id","customer_id","amount","day"]}}
    cfg={"users":{"a":{"token_env":"ENT_A","sources":["customers","orders"],"admin":True},
                  "b":{"token_env":"ENT_B","sources":["customers"]}},
         "sources":{"customers":ca,"orders":cb},"relationships":[relation()],
         "connector_templates":{"approved":cb}}
    with TestClient(create_app(cfg)) as c: yield c

def test_cross_database_exact_join(client):
    r=client.post("/v2/workflow",headers=A,json=workflow())
    assert r.status_code==200,r.text
    assert r.json()["rows"]==[{"c.id":1,"c.name":"Ada","o.customer_id":1,"o.amount":20},
                            {"c.id":1,"c.name":"Ada","o.customer_id":1,"o.amount":30},
                            {"c.id":2,"c.name":"Lin","o.customer_id":2,"o.amount":40}]
    assert "secret" not in r.text

def test_workflow_authorization_and_plan_rejection(client):
    assert client.post("/v2/workflow",headers=B,json=workflow()).status_code==400
    w=workflow(); w["steps"][0]["plan"]["columns"]=["id","private"]
    assert client.post("/v2/workflow",headers=A,json=w).status_code==400
    w=workflow(); w["steps"][0]["plan"]["limit"]=1
    assert client.post("/v2/workflow",headers=A,json=w).status_code==400
    w=workflow(); w["steps"][2]["left"]="j"
    assert client.post("/v2/workflow",headers=A,json=w).status_code==422

def test_graph_and_path(client):
    assert len(client.get("/v2/graph",headers=A).json()["edges"])==1
    assert client.get("/v2/graph",headers=B).json()["edges"]==[]
    q={"left_source":"customers","left_table":"customers","right_source":"orders","right_table":"orders"}
    assert client.get("/v2/graph/path",headers=A,params=q).json()["relationship_ids"]==["customer_order"]
    assert client.get("/v2/graph/path",headers=B,params=q).status_code==404

def test_connector_activation(client):
    assert client.get("/v2/studio/templates",headers=B).status_code==403
    body={"template":"approved","source":"orders2"}
    assert client.post("/v2/studio/activate",headers=B,json=body).status_code==403
    assert client.post("/v2/studio/activate",headers=A,json=body).status_code==200
    assert "orders2" in client.get("/sources",headers=A).json()
    assert "orders2" not in client.get("/sources",headers=B).json()
    assert client.post("/v2/studio/activate",headers=A,json=body).status_code==400
    assert client.post("/v2/studio/activate",headers=A,json={"template":"unapproved","source":"bad"}).status_code==400

def test_chart(client):
    r=client.post("/v2/chart",headers=A,json={"source":"orders","plan":{"table":"orders","time_column":"day",
       "operation":"sum","metric":"amount","grain":"month","start":"2026-01-01","end":"2026-03-01"}})
    assert r.status_code==200,r.text
    assert r.json()["points"]==[{"period":"2026-01-01","value":50},{"period":"2026-02-01","value":139}]

def test_trace_owner_and_no_payload(client):
    r=client.post("/v1/chat",headers=A,json={"question":"Ada","mode":"direct","sources":["customers"]})
    assert r.status_code==200,r.text
    ident=r.json()["request_id"]
    t=client.get("/v2/traces/"+ident,headers=A)
    assert t.status_code==200 and t.json()["evidence_count"]>0
    assert "Ada" not in t.text and "secret" not in t.text
    assert client.get("/v2/traces/"+ident,headers=B).status_code==404

def test_trace_bounds():
    store=TraceStore(limit=1)
    store.put("1","a",["x"],{},0)
    store.put("2","a",["x"],{},0)
    assert store.get("1","a",{"x"}) is None
    assert store.get("2","a",set()) is None
    assert store.get("2","a",{"x"}) is not None

def test_studio_ui(client):
    assert "Intelligence Studio" in client.get("/studio").text
