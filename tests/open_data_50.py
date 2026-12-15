"""50 distinct USGS questions with independent raw-source oracles.

Explicit plans isolate retrieval correctness from natural-language planning.
All results are recorded, including failures, in a JSONL audit artifact.
"""
import hashlib
import json
import os
import operator
import statistics
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from open_data_acceptance import public_platform
from examples.open_data import EVENT, START, END

COLS=["event_id","occurred_at","place","magnitude","depth_km","latitude","longitude","source_url"]

def f(column,op,value):
    return {"column":column,"op":op,"value":value}

def d(filters=(),sort="event_id",descending=False,limit=200,columns=None):
    return {"table":"earthquakes","columns":columns or COLS,"filters":list(filters),
            "sort":sort,"descending":descending,"limit":limit}

def t(operation="count",metric=None,grain="day",start=START,end=END,filters=()):
    return {"table":"earthquakes","time_column":"occurred_at","operation":operation,
            "metric":metric,"grain":grain,"start":start,"end":end,"filters":list(filters)}

def D(question,plan):
    return {"question":question,"mode":"direct","sources":["catalog"],"direct":{"catalog":plan}}

def T(question,plan):
    return {"question":question,"mode":"trend","sources":["catalog"],"trend":{"catalog":plan}}

def S(question):
    return {"question":question,"mode":"semantic","sources":["documents"],"limit":5}

def I(question):
    return {"question":question,"mode":"image","sources":["images"],"limit":5}

def H(question,direct=None,trend=None,sources=None):
    return {"question":question,"mode":"hybrid","sources":sources or ["catalog","documents","images"],
            "direct":{"catalog":direct} if direct else {},
            "trend":{"catalog":trend} if trend else {},"limit":30}

CASES=[
# 15 direct
("D01",D("List all earthquakes of magnitude at least 5.",d([f("magnitude","gte",5)]))),
("D02",D("Which event was the strongest in the catalog?",d(sort="magnitude",descending=True,limit=1))),
("D03",D("List the five most recent earthquakes in the sample.",d(sort="occurred_at",descending=True,limit=5))),
("D04",D("Show the five earliest recorded earthquakes.",d(sort="occurred_at",limit=5))),
("D05",D("Retrieve all catalog fields for USGS event ci38457511.",d([f("event_id","eq",EVENT)]))),
("D06",D("List events below magnitude 4.5.",d([f("magnitude","lt",4.5)]))),
("D07",D("Which earthquakes had magnitude from 4.5 inclusive to 5 exclusive?",d([f("magnitude","gte",4.5),f("magnitude","lt",5)]))),
("D08",D("Find earthquakes shallower than 5 km.",d([f("depth_km","lt",5)]))),
("D09",D("Find earthquakes at least 10 km deep.",d([f("depth_km","gte",10)]))),
("D10",D("Return the three deepest events.",d(sort="depth_km",descending=True,limit=3))),
("D11",D("Return the three shallowest events.",d(sort="depth_km",limit=3))),
("D12",D("Show only the event IDs and coordinates north of 35.8 degrees.",d([f("latitude","gt",35.8)],columns=["event_id","latitude","longitude"]))),
("D13",D("Find events with a location containing Ridgecrest.",d([f("place","contains","Ridgecrest")]))),
("D14",D("Find earthquakes on July 6 UTC with magnitude at least 4.5.",d([f("occurred_at","gte","2019-07-06"),f("occurred_at","lt","2019-07-07"),f("magnitude","gte",4.5)]))),
("D15",D("Are any earthquakes in this sample magnitude 9 or above?",d([f("magnitude","gte",9)]))),
# 12 trend
("T01",T("Show the number of earthquakes per UTC day.",t())),
("T02",T("Show counts per day for earthquakes of magnitude 5 and above.",t(filters=[f("magnitude","gte",5)]))),
("T03",T("Show daily average earthquake magnitude.",t("avg","magnitude"))),
("T04",T("Show the strongest magnitude observed each day.",t("max","magnitude"))),
("T05",T("Show the lowest magnitude observed each day.",t("min","magnitude"))),
("T06",T("Show the average depth in kilometers per day.",t("avg","depth_km"))),
("T07",T("Show the deepest earthquake per day in kilometers.",t("max","depth_km"))),
("T08",T("Group the sample earthquake counts by ISO Monday-start week.",t(grain="week"))),
("T09",T("Show the monthly earthquake count within the sample window.",t(grain="month"))),
("T10",T("Compare daily counts between July 4 and July 6 inclusive.",t(end="2019-07-07"))),
("T11",T("Show daily counts of events shallower than 5 km.",t(filters=[f("depth_km","lt",5)]))),
("T12",T("Show daily counts of magnitude 9 or above events.",t(filters=[f("magnitude","gte",9)]))),
# 8 semantic, four dynamically chosen independent catalog events
("S01",S("Powerful seismic shock near Ridgecrest in southern California")),
("S02",S("Find the July 2019 major earthquake near Ridgecrest")),
("S03",S("Locate the official USGS record of the large seismic event in the Ridgecrest area")),
("S04",S("Find the documented strong California tremor near Ridgecrest")),
("S05",S("DYNAMIC_0")),("S06",S("DYNAMIC_1")),("S07",S("DYNAMIC_2")),("S08",S("DYNAMIC_3")),
# 5 image, including a negative question
("I01",I("Show the Ridgecrest shaking intensity map image.")),
("I02",I("Find the official USGS ShakeMap for ci38457511.")),
("I03",I("Retrieve the image illustrating ground shaking near Ridgecrest.")),
("I04",I("Show the earthquake intensity map associated with the Ridgecrest event.")),
("I05",I("Find a photograph of a zebra in Antarctica.")),
# 5 hybrid
("H01",H("Show Ridgecrest earthquake event details and the shaking intensity map.",d([f("event_id","eq",EVENT)]))),
("H02",H("Combine the strongest earthquake record with the Ridgecrest image and documents.",d(sort="magnitude",descending=True,limit=1))),
("H03",H("Show the Ridgecrest earthquake daily trend alongside the official ShakeMap and event descriptions.",trend=t())),
("H04",H("Show Ridgecrest earthquake magnitude 5 and above, daily counts, descriptions and the intensity map.",d([f("magnitude","gte",5)]),t(filters=[f("magnitude","gte",5)]))),
("H05",H("Find Ridgecrest earthquake records from the live USGS feed and local catalog.",sources=["feed","catalog"])),
# 5 automatic
("A01",{"question":"Show Ridgecrest earthquake image","mode":"auto","sources":["images"]}),
("A02",{"question":"Show the daily earthquake trend","mode":"auto","sources":["catalog"],"trend":{"catalog":t()}}),
("A03",{"question":"Show the coordinates and depth of USGS event ci38457511","mode":"auto","sources":["catalog"],"direct":{"catalog":d([f("event_id","eq",EVENT)],columns=["event_id","latitude","longitude","depth_km"])}}),
("A04",{"question":"Find a similar seismic event near Ridgecrest","mode":"auto","sources":["documents"],"limit":5}),
("A05",{"question":"Ridgecrest earthquake ground shaking","mode":"auto","sources":["documents","images"],"limit":10}),
]
assert len(CASES)==50 and len({i for i,_ in CASES})==50

def raw_rows(features):
    rows=[]
    for item in features:
        p=item["properties"]
        lon,lat,dep=item["geometry"]["coordinates"][:3]
        rows.append(dict(zip(COLS,[item["id"],datetime.fromtimestamp(p["time"]/1000,timezone.utc).isoformat(timespec="milliseconds"),p["place"],float(p["mag"]),float(dep),float(lat),float(lon),p["url"]])))
    return rows

def matches(row,filters):
    ops={"eq":operator.eq,"lt":operator.lt,"gt":operator.gt,"gte":operator.ge,"lte":operator.le,"ne":operator.ne}
    for rule in filters:
        x,v,op=row[rule["column"]],rule.get("value"),rule["op"]
        if op=="contains":
            ok=v.casefold() in x.casefold()
        elif op=="in":
            ok=x in v
        elif op=="is_null":
            ok=x is None
        else:
            ok=ops[op](x,v)
        if not ok:
            return False
    return True

def direct_oracle(rows,plan):
    selected=[r for r in rows if matches(r,plan["filters"])]
    selected.sort(key=lambda r:r["event_id"])
    selected.sort(key=lambda r:r[plan["sort"]],reverse=plan["descending"])
    return {"rows":[{k:r[k] for k in plan["columns"]} for r in selected[:plan["limit"]]],
            "truncated":len(selected)>plan["limit"]}

def trend_oracle(rows,plan):
    groups=defaultdict(list)
    for r in rows:
        day=datetime.fromisoformat(r["occurred_at"]).date()
        if not plan["start"]<=day.isoformat()<plan["end"] or not matches(r,plan["filters"]):
            continue
        if plan["grain"]=="week":
            day-=timedelta(days=day.weekday())
        elif plan["grain"]=="month":
            day=day.replace(day=1)
        groups[day.isoformat()].append(r[plan["metric"]] if plan["metric"] else 1)
    funcs={"count":len,"sum":sum,"avg":statistics.mean,"min":min,"max":max}
    return [{"period":k,"value":funcs[plan["operation"]](vs)} for k,vs in sorted(groups.items())]

@pytest.fixture(scope="module")
def indexed(public_platform):
    c,auth,*_=public_platform
    r=c.post("/v1/index/documents",headers=auth)
    assert r.status_code==200,r.text
    return public_platform

def audit(entry):
    path=os.getenv("PUBLIC_50_REPORT")
    if path:
        with open(path,"a",encoding="utf-8") as handle:
            handle.write(json.dumps(entry,ensure_ascii=False,default=str)+"\n")
    print("QUESTION_RESULT "+json.dumps({k:entry[k] for k in ("id","question","mode","status","ms","summary")},ensure_ascii=False,default=str))

@pytest.mark.parametrize("case_id,body",CASES,ids=[i for i,_ in CASES])
def test_question(indexed,case_id,body):
    c,auth,features,manifest,root=indexed
    rows=raw_rows(features)
    world={x["id"]:x for x in json.loads((root/"world.geojson").read_text())["features"]}
    world[EVENT]=json.loads((root/"event.geojson").read_text())
    body=dict(body)
    expected_mode={"A01":"image","A02":"trend","A03":"direct","A04":"semantic","A05":"hybrid"}.get(case_id,body["mode"])
    target=EVENT
    if body["question"].startswith("DYNAMIC_"):
        n=int(body["question"][-1])
        # Distinct public events, selected deterministically from the raw global snapshot.
        options=sorted((x for x in world.values() if x["id"]!=EVENT),key=lambda x:x["id"])
        event=options[n]
        target=event["id"]
        p=event["properties"]
        body["question"]=f"Find the seismic event of magnitude {p['mag']} reported near {p['place']} on {datetime.fromtimestamp(p['time']/1000,timezone.utc).date().isoformat()}."
    start=time.perf_counter()
    actual=None
    expected={"mode":expected_mode}
    summary={}
    status="FAIL"
    try:
        r=c.post("/v1/chat",headers=auth,json=body)
        assert r.status_code==200,r.text
        actual=r.json()
        assert actual["mode"]==expected_mode and not actual["partial"],actual["diagnostics"]
        assert actual["generation"]=="extractive"
        hits=actual["evidence"]
        assert len({h["id"] for h in hits})==len(hits)
        assert all(h["source"] in body["sources"] and "["+h["id"]+"]" in actual["answer"] for h in hits)
        for src,plan in body.get("direct",{}).items():
            want=direct_oracle(rows,plan)
            expected["direct"]=want
            result=next(x for x in actual["records"] if x["source"]==src)
            assert result["rows"]==want["rows"] and result["truncated"]==want["truncated"],(result,want)
            summary["records"]=len(want["rows"])
            if not want["rows"] and expected_mode=="direct":
                assert not hits and "No matching evidence" in actual["answer"]
        for src,plan in body.get("trend",{}).items():
            want=trend_oracle(rows,plan)
            expected["trend"]=want
            result=next(x for x in actual["analytics"] if x["source"]==src)
            assert [x["period"] for x in result["rows"]]==[x["period"] for x in want]
            assert [x["value"] for x in result["rows"]]==pytest.approx([x["value"] for x in want])
            assert result["chart"]["x"]=="period" and result["chart"]["y"]=="value"
            summary["buckets"]=len(want)
        if expected_mode=="semantic":
            expected["target"]=target
            refs=[h["ref"] for h in hits]
            rank=next((i for i,h in enumerate(hits,1) if h["ref"].split("#")[0]==target+".txt"),None)
            assert rank is not None and rank<=5,refs
            found=hits[rank-1]
            raw=world[target]["properties"]
            assert raw["place"] in found["text"] and str(raw["mag"]) in found["text"]
            summary["target_rank"]=rank
            summary["target_event"]=target
        if expected_mode=="image":
            if case_id=="I05":
                expected["images"]=[]
                assert not hits,hits
                summary["images"]=0
            else:
                expected["image_sha256"]=manifest["image_sha256"]
                assert hits and all(h.get("image_ref")==manifest["image_ref"] for h in hits)
                image=c.get("/images/images",headers=auth,params={"ref":manifest["image_ref"]})
                assert image.status_code==200 and hashlib.sha256(image.content).hexdigest()==manifest["image_sha256"]
                summary["image_bytes"]=len(image.content)
        if expected_mode=="hybrid":
            expected["sources"]=body["sources"]
            assert set(body["sources"])=={h["source"] for h in hits},hits
            if "images" in body["sources"]:
                assert any(h.get("image_ref")==manifest["image_ref"] for h in hits)
            if "documents" in body["sources"]:
                assert any(h["source"]=="documents" and h["ref"].split("#")[0]==EVENT+".txt" for h in hits)
            if "feed" in body["sources"]:
                # Validate live feed records against the independently downloaded catalog.
                by_id={x["id"]:x for x in features}
                for h in hits:
                    if h["source"]=="feed":
                        item=json.loads(h["text"])
                        raw=by_id[item["id"]]
                        assert item["properties"]["mag"]==raw["properties"]["mag"]
                        assert item["geometry"]["coordinates"]==raw["geometry"]["coordinates"]
            summary["sources"]=sorted({h["source"] for h in hits})
        status="PASS"
    except Exception as exc:
        summary["error"]=str(exc)[:1200]
        raise
    finally:
        audit({"id":case_id,"question":body["question"],"mode":expected_mode,"status":status,
               "ms":round((time.perf_counter()-start)*1000,1),"summary":summary,
               "request":body,"expected":expected,"actual":actual})
