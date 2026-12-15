"""Real public-data qualification; explicitly run via pytest tests/open_data_acceptance.py."""
import hashlib
import json
import os
from collections import Counter
from pathlib import Path
import secrets
import sqlite3

import pytest
from fastapi.testclient import TestClient

from examples.open_data import CATALOG, EVENT, START, END, prepare
from ragcore.app import create_app

@pytest.fixture(scope="module")
def public_platform(tmp_path_factory):
    root=tmp_path_factory.mktemp("usgs")
    manifest=prepare(root)
    print("PUBLIC_DATA_MANIFEST "+json.dumps(manifest,sort_keys=True))
    data=json.loads((root/"catalog.geojson").read_text())["features"]
    token=secrets.token_urlsafe(32)
    old=dict(os.environ)
    os.environ.update({"PUBLIC_DB":"sqlite:///"+str(root/"catalog.db"),
        "PUBLIC_TOKEN":token,"PUBLIC_READER":secrets.token_urlsafe(32),
        "RAG_INDEX_PATH":str(root/"vectors.db"),"RAG_EMBED_URL":"local://fastembed",
        "RAG_EMBED_MODEL":"BAAI/bge-small-en-v1.5"})
    os.environ.pop("RAG_LLM_URL",None)
    cfg={"users":{"admin":{"token_env":"PUBLIC_TOKEN","admin":True,"sources":["catalog","documents","images","feed"]},
                  "reader":{"token_env":"PUBLIC_READER","sources":["documents"]}},
         "sources":{"catalog":{"kind":"sql","url_env":"PUBLIC_DB",
                      "tables":{"earthquakes":["event_id","occurred_at","place","magnitude","depth_km","latitude","longitude","source_url"]}},
                    "documents":{"kind":"files","root":str(root/"documents"),"allow_model_egress":True,"semantic_min_score":0.1},
                    "images":{"kind":"files","root":str(root/"images"),"allow_model_egress":True,"semantic_min_score":0.1},
                    "feed":{"kind":"http_json","url":CATALOG,"allowed_hosts":["earthquake.usgs.gov"],"records_path":["features"]}}}
    try:
        with TestClient(create_app(cfg)) as c:
            yield c,{"Authorization":"Bearer "+token},data,manifest,root
    finally:
        for k in set(os.environ)-set(old): os.environ.pop(k,None)
        os.environ.update(old)

def ask(platform,**body):
    c,auth,*_=platform
    r=c.post("/v1/chat",headers=auth,json=body)
    assert r.status_code==200,r.text
    result=r.json()
    assert not result["partial"],result["diagnostics"]
    return result

def direct_plan():
    return {"table":"earthquakes","columns":["event_id","magnitude","place"],
            "filters":[{"column":"magnitude","op":"gte","value":5}],"sort":"magnitude","descending":True,"limit":200}

def trend_plan():
    return {"table":"earthquakes","time_column":"occurred_at","operation":"count",
            "grain":"day","start":START,"end":END}

def test_direct_against_raw_catalog(public_platform):
    r=ask(public_platform,question="Earthquakes magnitude at least five",mode="direct",sources=["catalog"],direct={"catalog":direct_plan()})
    expected={f["id"]:float(f["properties"]["mag"]) for f in public_platform[2] if f["properties"]["mag"]>=5}
    actual=r["records"][0]["rows"]
    assert {row["event_id"]:row["magnitude"] for row in actual}==expected
    assert len(actual)==len(expected) and not r["records"][0]["truncated"]
    assert actual==sorted(actual,key=lambda row:-row["magnitude"])
    assert EVENT in expected
    print("DIRECT verified exact records:",len(actual))

def test_trend_against_independent_python(public_platform):
    from datetime import datetime,timezone
    expected=Counter(datetime.fromtimestamp(f["properties"]["time"]/1000,timezone.utc).date().isoformat() for f in public_platform[2])
    r=ask(public_platform,question="Daily earthquake trend",mode="trend",sources=["catalog"],trend={"catalog":trend_plan()})
    actual={row["period"]:row["value"] for row in r["analytics"][0]["rows"]}
    assert actual==dict(expected)
    assert sum(actual.values())==len(public_platform[2])
    assert r["analytics"][0]["chart"]["type"]=="line"
    print("TREND verified daily counts:",json.dumps(actual,sort_keys=True))

def test_semantic_real_model(public_platform):
    c,auth,*_=public_platform
    r=c.post("/v1/index/documents",headers=auth)
    assert r.status_code==200,r.text
    assert r.json()["embedded"]>0,r.text
    status=c.get("/v1/capabilities",headers=auth).json()["documents"]["semantic_index"]
    assert status["dimension"]==384,status
    again=c.post("/v1/index/documents",headers=auth).json()
    assert again["embedded"]==0 and again["reused"]==status["items"],again
    result=ask(public_platform,question="Powerful seismic shock near Ridgecrest in southern California",mode="semantic",sources=["documents"],limit=5)
    refs=[h["ref"] for h in result["evidence"]]
    assert any(EVENT in ref for ref in refs),refs
    rank=next(i for i,ref in enumerate(refs,1) if EVENT in ref)
    print("SEMANTIC actual pretrained model: dimension=384, indexed=",status["items"],"expected event rank=",rank)

def test_image_real_bytes(public_platform):
    c,auth,_,manifest,_=public_platform
    r=ask(public_platform,question="Ridgecrest shaking intensity map image",mode="image",sources=["images"])
    hits=r["evidence"]
    assert hits and all(h.get("image_ref")==manifest["image_ref"] for h in hits)
    image=c.get("/images/images",params={"ref":manifest["image_ref"]},headers=auth)
    assert image.status_code==200
    assert hashlib.sha256(image.content).hexdigest()==manifest["image_sha256"]
    print("IMAGE verified USGS ShakeMap bytes:",len(image.content))

def test_live_external_api(public_platform):
    r=ask(public_platform,question="Ridgecrest earthquake",mode="hybrid",sources=["feed"],limit=10)
    assert r["evidence"] and all(h["source"]=="feed" for h in r["evidence"])
    assert any("Ridgecrest" in h["text"] for h in r["evidence"])
    print("REST verified live catalog hits:",len(r["evidence"]))

def test_hybrid_multimodal(public_platform):
    c,auth,*_=public_platform
    # Independently refresh in case this case is run alone.
    assert c.post("/v1/index/documents",headers=auth).status_code==200
    r=ask(public_platform,question="Ridgecrest earthquake shaking intensity map and daily trend",mode="hybrid",
          sources=["catalog","documents","images"],limit=30,
          direct={"catalog":direct_plan()},trend={"catalog":trend_plan()})
    assert r["records"] and r["analytics"]
    assert {"catalog","documents","images"}<={h["source"] for h in r["evidence"]},r["evidence"]
    assert any(h.get("image_ref") for h in r["evidence"])
    assert len({h["id"] for h in r["evidence"]})==len(r["evidence"])
    print("HYBRID verified source types:",sorted({h["source"] for h in r["evidence"]}))

def test_auto_and_isolation(public_platform):
    c,auth,*_=public_platform
    r=ask(public_platform,question="Show Ridgecrest image",mode="auto",sources=["images"])
    assert r["mode"]=="image" and r["evidence"]
    r=ask(public_platform,question="Daily earthquake trend",mode="auto",sources=["catalog"],trend={"catalog":trend_plan()})
    assert r["mode"]=="trend" and r["analytics"]
    forbidden=c.post("/v1/chat",headers={"Authorization":"Bearer "+os.environ["PUBLIC_READER"]},
          json={"question":"earthquake","mode":"direct","sources":["catalog"]})
    assert forbidden.status_code==404
    print("AUTO verified image and trend routing; unauthorized source denied")
