"""Deterministic retrieval metrics over explicit relevance judgments."""
from math import log2

from pydantic import Field

from ragcore.contracts import Contract


class EvalRequest(Contract):
    expected: list[str] = Field(max_length=1000)
    actual: list[str] = Field(max_length=1000)
    k: int = Field(default=10, ge=1, le=1000)


def evaluate(expected,actual,k):
    wanted=set(expected)
    ranked=list(dict.fromkeys(actual))[:k]
    hits=[i for i,x in enumerate(ranked,1) if x in wanted]
    dcg = sum(1 / log2(position + 1) for position in hits)
    ideal = sum(1 / log2(position + 1) for position in range(1, min(len(wanted), k) + 1))
    return {"precision_at_k":len(hits)/k,"recall_at_k":len(hits)/len(wanted) if wanted else None,
            "reciprocal_rank":1/hits[0] if hits else 0,
            "ndcg_at_k":dcg/ideal if ideal else None,
            "exact_set_match":set(ranked)==wanted,"retrieved":len(ranked),"relevant":len(wanted)}
