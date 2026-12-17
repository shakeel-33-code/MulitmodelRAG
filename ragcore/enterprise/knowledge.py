"""Build a bounded entity graph from observed keys on approved schema edges."""

from .execution import key
from .source_intelligence import digest
from ragcore.contracts import DirectPlan
from ragcore.structured import direct
from ragcore.vector_index import fingerprint

MAX_EDGES = 1500
MAX_RELATIONSHIPS = 48


def scope(sources, relationships):
    return digest({"sources": sorted(fingerprint(source, embeddings=False) for source in sources.values()),
                   "relationships": [relationships[ident].model_dump() for ident in sorted(relationships)]})


def capture(sources, relationships):
    endpoint_nodes = {}
    nodes = {}
    edges = []
    bounded = len(relationships) > MAX_RELATIONSHIPS

    def observed(endpoint):
        nonlocal bounded
        label = endpoint.source, endpoint.table, endpoint.column
        if label in endpoint_nodes:
            return endpoint_nodes[label]
        plan = DirectPlan(table=endpoint.table, columns=[endpoint.column], limit=200)
        result = direct(sources[endpoint.source], plan)
        found = {}
        bounded = bounded or result["truncated"]
        for row in result["rows"]:
            normalized = key(row[endpoint.column])
            if normalized is not None:
                found[normalized] = digest([label, normalized])
        endpoint_nodes[label] = found
        return found

    for ident in sorted(relationships)[:MAX_RELATIONSHIPS]:
        relation = relationships[ident]
        left, right = observed(relation.left), observed(relation.right)
        for match in sorted(left.keys() & right.keys(), key=repr):
            if len(edges) == MAX_EDGES:
                bounded = True
                break
            a, b = left[match], right[match]
            nodes[a] = {"id": a, **relation.left.model_dump()}
            nodes[b] = {"id": b, **relation.right.model_dump()}
            edges.append({"relationship": ident, "left": a, "right": b})
        if len(edges) == MAX_EDGES:
            break
    return {"nodes": list(nodes.values()), "edges": edges, "bounded": bounded, "sources": sorted(sources)}
