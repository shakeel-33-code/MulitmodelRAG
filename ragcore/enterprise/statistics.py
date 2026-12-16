"""Deterministic statistical summaries and period comparisons."""
import math
import statistics
def summarize(rows):
    points=[r for r in rows if isinstance(r["value"],(float,int)) and not isinstance(r["value"],bool) and math.isfinite(r["value"])]
    values=[r["value"] for r in points]
    if not values:
        return {"count":0,"anomalies":[]}
    mean=statistics.mean(values)
    sd=statistics.pstdev(values)
    anomalies=[{"period":r["period"],"value":r["value"],"z_score":(r["value"]-mean)/sd}
               for r in points if sd and abs((r["value"]-mean)/sd)>=3]
    first,last=values[0],values[-1]
    return {"count":len(values),"missing_or_non_numeric":len(rows)-len(values),"mean":mean,
            "median":statistics.median(values),"stddev_population":sd,"min":min(values),"max":max(values),
            "observed_change":last-first if len(values)>1 else None,
            "observed_change_percent":(last-first)/abs(first)*100 if len(values)>1 and first else None,
            "anomalies":anomalies,"method":"population z-score; descriptive, not causal"}
