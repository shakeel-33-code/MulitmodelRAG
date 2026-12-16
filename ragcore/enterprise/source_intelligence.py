"""Read-only authorized schema discovery and bounded source diagnostics."""
import hashlib
import json
import time
from sqlalchemy import inspect,select,func
from ragcore.connectors import SQLConnector,FileConnector

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=str,separators=(",",":")).encode()).hexdigest()

def discover(source):
    if not isinstance(source,SQLConnector):
        return {"kind":source.describe()["kind"],"tables":{},"foreign_keys":[]}
    inspector=inspect(source.engine)
    tables={}
    edges=[]
    for name,allowed in sorted(source.tables.items()):
        fields={c["name"]:{"type":str(c["type"]),"nullable":bool(c["nullable"])}
                for c in inspector.get_columns(name,schema=source.schema) if c["name"] in allowed}
        missing=sorted(set(allowed)-set(fields))
        pk=inspector.get_pk_constraint(name,schema=source.schema).get("constrained_columns") or []
        tables[name]={"columns":fields,"missing":missing,
                      "primary_key":pk if set(pk)<=set(fields) else []}
        for fk in inspector.get_foreign_keys(name,schema=source.schema):
            left=fk.get("constrained_columns") or []
            right=fk.get("referred_columns") or []
            target=fk.get("referred_table")
            if (len(left)==len(right)==1 and left[0] in fields
                    and right[0] in source.tables.get(target,[])
                    and fk.get("referred_schema") in (None,source.schema)):
                edges.append({"table":name,"column":left[0],"target_table":target,"target_column":right[0]})
    return {"kind":"sql","tables":tables,"foreign_keys":sorted(edges,key=lambda e:tuple(e.values()))}

def inspect_health(source,index):
    start=time.perf_counter()
    try:
        if isinstance(source,SQLConnector):
            with source.engine.connect() as c: c.execute(select(1)).scalar_one()
        elif isinstance(source,FileConnector):
            if not source.root.is_dir(): raise ValueError("unavailable")
        else:
            # No implicit remote fetch: connector-specific probes must be implemented.
            return {"status":"not_probed","index":index.status(source)}
        schema=discover(source)
        return {"status":"ok","latency_ms":round((time.perf_counter()-start)*1000,2),
                "schema_digest":digest(schema),"schema":schema,"index":index.status(source)}
    except Exception:
        return {"status":"unavailable","latency_ms":round((time.perf_counter()-start)*1000,2)}

def profile(source,table,limit=1000):
    if not isinstance(source,SQLConnector) or table not in source.tables:
        raise ValueError("table unavailable")
    t=source.reflected[table]
    cols=[t.c[n] for n in source.tables[table]]
    stmt=select(*cols)
    if t.primary_key.columns: stmt=stmt.order_by(*t.primary_key.columns)
    with source.engine.connect() as c:
        rows=list(c.execute(stmt.limit(limit+1)).mappings())
    sample=rows[:limit]
    return {"sample_size":len(sample),"truncated":len(rows)>limit,"columns":{
        n:{"null_count":sum(r[n] is None for r in sample),
           "distinct_non_null":len({digest(r[n]) for r in sample if r[n] is not None})}
        for n in source.tables[table]}}
