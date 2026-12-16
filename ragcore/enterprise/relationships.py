"""Approved schema graph, never inferred cross-system identity."""
from collections import deque
from hashlib import sha256
from pydantic import Field
from ragcore.contracts import Contract
from ragcore.connectors import SQLConnector

class Endpoint(Contract):
    source: str = Field(min_length=1,max_length=64)
    table: str = Field(min_length=1,max_length=128)
    column: str = Field(min_length=1,max_length=128)

class Relationship(Contract):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    left: Endpoint
    right: Endpoint

def graph(snapshot, grants):
    edges={}
    for raw in snapshot.config.get("relationships",[]):
        edge=Relationship.model_validate(raw)
        if not {edge.left.source,edge.right.source}<=grants:
            continue
        for endpoint in (edge.left,edge.right):
            src=snapshot.sources[endpoint.source]
            if not isinstance(src,SQLConnector) or endpoint.column not in src.tables.get(endpoint.table,[]):
                raise ValueError("relationship references unavailable field")
        if edge.id in edges:
            raise ValueError("duplicate relationship")
        edges[edge.id]=edge
    # Discover actual single-column foreign keys only. Never guess cross-source identity.
    for name in sorted(grants):
        src=snapshot.sources[name]
        if not isinstance(src,SQLConnector): continue
        for table,reflected in src.reflected.items():
            for constraint in reflected.foreign_key_constraints:
                if len(constraint.elements)!=1: continue
                fk=constraint.elements[0]
                target=fk.column
                if (fk.parent.name not in src.tables[table] or target.name not in src.tables.get(target.table.name,[])
                        or target.table.schema!=reflected.schema): continue
                raw=f"{name}:{table}:{fk.parent.name}:{target.table.name}:{target.name}"
                key="fk_"+sha256(raw.encode()).hexdigest()[:32]
                edges.setdefault(key,Relationship(id=key,
                    left=Endpoint(source=name,table=table,column=fk.parent.name),
                    right=Endpoint(source=name,table=target.table.name,column=target.name)))
    return edges

def path(edges,start,end):
    """Breadth-first path between (source,table) nodes, bounded to four hops."""
    queue=deque([(start,[])])
    seen={start}
    while queue:
        node,route=queue.popleft()
        if node==end:
            return route
        if len(route)>=4:
            continue
        for key,edge in sorted(edges.items()):
            a=(edge.left.source,edge.left.table)
            b=(edge.right.source,edge.right.table)
            nxt=b if node==a else a if node==b else None
            if nxt is not None and nxt not in seen:
                seen.add(nxt)
                queue.append((nxt,route+[key]))
    return None
