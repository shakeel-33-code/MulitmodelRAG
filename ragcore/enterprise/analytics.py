"""Deterministic chart specifications from typed trend outputs."""
import math

def chart(result):
    rows=result["rows"]
    if any(not isinstance(r["value"],(int,float)) or isinstance(r["value"],bool)
           or not math.isfinite(r["value"]) for r in rows):
        raise ValueError("chart requires finite numeric values")
    return {"kind":"line","x":"period","y":"value","points":rows,
            "grain":result["grain"],"missing_periods":result["missing_periods"]}
