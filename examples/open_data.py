"""Import public USGS earthquake records and an official ShakeMap. No API key."""
from __future__ import annotations
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import time
from urllib.parse import urlsplit

import httpx
from PIL import Image

API = "https://earthquake.usgs.gov/fdsnws/event/1/query"
CATALOG = API + "?format=geojson&starttime=2019-07-04&endtime=2019-07-11&minmagnitude=4&minlatitude=34&maxlatitude=37&minlongitude=-119&maxlongitude=-116&orderby=time-asc&limit=1000"
DETAIL = API + "?format=geojson&eventid=ci38457511"
WORLD = API + "?format=geojson&starttime=2019-07-01&endtime=2019-08-01&minmagnitude=6&orderby=time-asc&limit=1000"
EVENT = "ci38457511"
START, END = "2019-07-04", "2019-07-11"

def download(url, cap=8_000_000):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != "earthquake.usgs.gov" or parts.username or parts.password:
        raise ValueError("unexpected source host")
    for attempt in range(3):
        try:
            with httpx.Client(timeout=25, follow_redirects=False, headers={"User-Agent":"MultiModelRAG-open-data-qualification/1.0"}) as client:
                with client.stream("GET",url) as r:
                    r.raise_for_status()
                    data = bytearray()
                    for chunk in r.iter_bytes():
                        data.extend(chunk)
                        if len(data)>cap:
                            raise ValueError("public fixture exceeds size limit")
            return bytes(data)
        except (httpx.HTTPError, OSError):
            if attempt==2:
                raise
            time.sleep(2**attempt)

def document(feature):
    p=feature["properties"]
    return (f"USGS earthquake catalog event {feature['id']}. {p['title']}. "
            f"Location: {p['place']}. Magnitude: {p['mag']}. "
            f"UTC time: {datetime.fromtimestamp(p['time']/1000,timezone.utc).isoformat()}. "
            f"Source: {p['url']}.")

def prepare(root):
    root=Path(root)
    root.mkdir(parents=True,exist_ok=True)
    docs=root/"documents"; images=root/"images"
    docs.mkdir(exist_ok=True); images.mkdir(exist_ok=True)
    raw=download(CATALOG); world_raw=download(WORLD); detail_raw=download(DETAIL)
    catalog=json.loads(raw); world=json.loads(world_raw); detail=json.loads(detail_raw)
    features=catalog["features"]
    assert 3<len(features)<1000 and any(f["id"]==EVENT for f in features)
    rows=[]
    for f in features:
        p=f["properties"]; lon,lat,depth=f["geometry"]["coordinates"][:3]
        stamp=datetime.fromtimestamp(p["time"]/1000,timezone.utc).isoformat(timespec="milliseconds")
        rows.append((f["id"],stamp,p["place"],float(p["mag"]),float(depth),float(lat),float(lon),p["url"]))
    db=root/"catalog.db"
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE IF EXISTS earthquakes")
        conn.execute("CREATE TABLE earthquakes (event_id TEXT PRIMARY KEY, occurred_at TEXT NOT NULL, place TEXT, magnitude REAL, depth_km REAL, latitude REAL, longitude REAL, source_url TEXT)")
        conn.executemany("INSERT INTO earthquakes VALUES (?,?,?,?,?,?,?,?)",rows)
    # Real event descriptions from the wider catalog act as semantic distractors.
    all_docs={f["id"]:f for f in world["features"]}
    all_docs[EVENT]=detail
    for old in docs.glob("*.txt"):
        old.unlink()
    for ident,f in all_docs.items():
        if not ident.isalnum():
            raise ValueError("invalid public event id")
        (docs/(ident+".txt")).write_text(document(f),encoding="utf-8")
    products=detail["properties"]["products"]["shakemap"]
    candidates=[]
    for product in products:
        for name,item in product["contents"].items():
            if name.rsplit("/",1)[-1].lower() in {"intensity.jpg","intensity.png","intensity.jpeg"} and item.get("url"):
                candidates.append((name,item["url"]))
    if not candidates:
        raise ValueError("USGS event does not expose an intensity image")
    name,url=candidates[0]
    image_data=download(url)
    image=images/("ridgecrest_shakemap"+Path(name).suffix.lower())
    image.write_bytes(image_data)
    with Image.open(image) as im:
        assert im.width>100 and im.height>100
        im.verify()
    image.with_suffix(image.suffix+".caption.txt").write_text(
        document(detail)+" Official USGS ShakeMap ground shaking intensity map. Image source: "+url,encoding="utf-8")
    for filename,data in (("catalog.geojson",raw),("world.geojson",world_raw),("event.geojson",detail_raw)):
        (root/filename).write_bytes(data)
    manifest={"catalog_url":CATALOG,"world_url":WORLD,"detail_url":DETAIL,"image_url":url,
        "catalog_sha256":hashlib.sha256(raw).hexdigest(),"world_sha256":hashlib.sha256(world_raw).hexdigest(),
        "detail_sha256":hashlib.sha256(detail_raw).hexdigest(),"image_sha256":hashlib.sha256(image_data).hexdigest(),
        "rows":len(rows),"documents":len(all_docs),"image_ref":image.name,
        "retrieved_at":datetime.now(timezone.utc).isoformat()}
    (root/"manifest.json").write_text(json.dumps(manifest,indent=2))
    return manifest

if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,required=True)
    print(json.dumps(prepare(parser.parse_args().output),indent=2))
