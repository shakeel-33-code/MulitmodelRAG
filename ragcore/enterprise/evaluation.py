"""Deterministic retrieval metrics over explicit relevance judgments."""
def evaluate(expected,actual,k):
    wanted=set(expected)
    ranked=list(dict.fromkeys(actual))[:k]
    hits=[i for i,x in enumerate(ranked,1) if x in wanted]
    return {"precision_at_k":len(hits)/k,"recall_at_k":len(hits)/len(wanted) if wanted else None,
            "reciprocal_rank":1/hits[0] if hits else 0,
            "exact_set_match":set(ranked)==wanted,"retrieved":len(ranked),"relevant":len(wanted)}
