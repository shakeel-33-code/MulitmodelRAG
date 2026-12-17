"""Bounded snapshot ingestion from the connector capability contract."""
from collections import Counter
from hashlib import sha256
from itertools import islice

from .connectors import evidence, serialized
from .vector_index import MAX_ITEMS
from sqlalchemy import select

def scan(source):
    # Plugins may provide a native scan method; SQL fallback never reads restricted columns.
    if callable(getattr(source,"scan",None)):
        return list(islice(source.scan(), MAX_ITEMS))
    if source.describe().get("kind")=="sql":
        hits=[]
        with source.engine.connect() as c:
            for name,table in source.reflected.items():
                columns=[table.c[n] for n in source.tables[name]]
                q=select(*columns)
                if table.primary_key.columns:
                    q=q.order_by(*table.primary_key.columns)
                key_fields = [column.name for column in table.primary_key.columns]
                if not set(key_fields) <= set(source.tables[name]):
                    key_fields = []
                occurrences = Counter()
                for row in c.execute(q.limit(MAX_ITEMS-len(hits))).mappings():
                    text = serialized(dict(row))
                    identity = serialized([row[field] for field in key_fields]) if key_fields else text
                    key = sha256(identity.encode()).hexdigest()
                    occurrences[key] += 1
                    ref = f"{name}:snapshot:{key}:{occurrences[key]}"
                    hits.append(evidence(source.name, ref, text, "record"))
                if len(hits)>=MAX_ITEMS:
                    break
        return hits
    # Built-in file and HTTP connectors support empty-term enumeration of bounded candidates.
    return source.search("",MAX_ITEMS)
