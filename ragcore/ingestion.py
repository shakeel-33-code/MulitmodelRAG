"""Bounded snapshot ingestion from the connector capability contract."""
from .connectors import evidence, serialized
from .vector_index import MAX_ITEMS
from sqlalchemy import select

def scan(source):
    # Plugins may provide a native scan method; SQL fallback never reads restricted columns.
    if callable(getattr(source,"scan",None)):
        return list(__import__("itertools").islice(source.scan(),MAX_ITEMS))
    if source.describe().get("kind")=="sql":
        hits=[]
        with source.engine.connect() as c:
            for name,table in source.reflected.items():
                columns=[table.c[n] for n in source.tables[name]]
                q=select(*columns)
                if table.primary_key.columns:
                    q=q.order_by(*table.primary_key.columns)
                for i,row in enumerate(c.execute(q.limit(MAX_ITEMS-len(hits))).mappings()):
                    hits.append(evidence(source.name,f"{name}:snapshot:{i}",serialized(dict(row)),"record"))
                if len(hits)>=MAX_ITEMS:
                    break
        return hits
    # Built-in file and HTTP connectors support empty-term enumeration of bounded candidates.
    return source.search("",MAX_ITEMS)
