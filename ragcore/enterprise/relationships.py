"""Approved schema graph, never inferred cross-system identity."""
from collections import deque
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
