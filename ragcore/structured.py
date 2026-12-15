"""Structured retrieval and time-series computation over reflected schema."""
from datetime import date, timedelta
from decimal import Decimal
from sqlalchemy import String, Date, DateTime, cast, func, select
from .connectors import evidence, serialized

def column(source, table, name):
    if table not in source.tables or name not in source.tables[table]:
        raise ValueError("column or table not authorized")
    return source.reflected[table].c[name]

def predicate(source, table, f):
    c = column(source, table, f.column)
    v = f.value
    if f.op == "is_null":
        return c.is_(None)
    if f.op == "contains":
        return cast(c, String).icontains(v, autoescape=True)
    if f.op == "in":
        return c.in_(v)
    return {"eq": lambda: c == v, "ne": lambda: c != v,
            "lt": lambda: c < v, "lte": lambda: c <= v,
            "gt": lambda: c > v, "gte": lambda: c >= v}[f.op]()

def direct(source, plan):
    if plan.table not in source.tables:
        raise ValueError("table not authorized")
    t = source.reflected[plan.table]
    cols = [column(source, plan.table, n) for n in (plan.columns or source.tables[plan.table])]
    q = select(*cols).where(*(predicate(source, plan.table, f) for f in plan.filters))
    if plan.sort:
        c = column(source, plan.table, plan.sort)
        q = q.order_by(c.desc() if plan.descending else c.asc(), *[pk.asc() for pk in t.primary_key.columns if pk.name != c.name])
    elif t.primary_key.columns:
        q = q.order_by(*t.primary_key.columns)
    with source.engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(q.limit(plan.limit + 1)).mappings()]
    return {"rows": rows[:plan.limit], "truncated": len(rows) > plan.limit,
            "columns": [c.name for c in cols]}

def bucket_expression(c, dialect, grain):
    if dialect == "sqlite":
        if grain == "week":
            return func.date(c, "-6 days", "weekday 1")
        return func.strftime("%Y-%m-%d" if grain == "day" else "%Y-%m-01", c)
    if dialect == "postgresql":
        return cast(func.date_trunc(grain, c), Date)
    if dialect == "mysql":
        if grain == "week":
            raise ValueError("week uses YEARWEEK")
        return func.date_format(c, "%Y-%m-%d" if grain == "day" else "%Y-%m-01")
    raise ValueError("unsupported trend dialect")

def trend(source, plan):
    t = source.reflected.get(plan.table)
    if t is None:
        raise ValueError("table not authorized")
    ts = column(source, plan.table, plan.time_column)
    dialect = source.engine.dialect.name
    # Require actual temporal types for native SQL databases. SQLite permits ISO-8601 text.
    if dialect != "sqlite" and not isinstance(ts.type, (Date, DateTime)):
        raise ValueError("time column must be DATE or TIMESTAMP")
    if dialect == "mysql" and plan.grain == "week":
        # YEARWEEK mode 3 uses ISO Monday-start weeks; convert to their start date below.
        bucket = func.yearweek(ts, 3)
    else:
        bucket = bucket_expression(ts, dialect, plan.grain)
    value = func.count() if not plan.metric else getattr(func, plan.operation)(
        column(source, plan.table, plan.metric))
    start, end = date.fromisoformat(plan.start), date.fromisoformat(plan.end)
    lo, hi = (plan.start, plan.end) if dialect == "sqlite" else (start, end)
    stmt = select(bucket.label("period"), value.label("value")).select_from(t).where(
        ts >= lo, ts < hi, *(predicate(source, plan.table, f) for f in plan.filters)
    ).group_by(bucket).order_by(bucket).limit(3661)
    with source.engine.connect() as c:
        rows = []
        for r in c.execute(stmt).mappings():
            if r["period"] is None:
                raise ValueError("invalid temporal bucket")
            period = (date.fromisocalendar(int(r["period"]) // 100, int(r["period"]) % 100, 1).isoformat()
                      if dialect == "mysql" and plan.grain == "week" else str(r["period"]))
            v = r["value"]
            if isinstance(v, Decimal):
                v = float(v)
            rows.append({"period": period, "value": v})
    first = rows[0]["value"] if rows else None
    last = rows[-1]["value"] if rows else None
    change = (last-first) if isinstance(first, (int,float)) and isinstance(last,(int,float)) and len(rows)>1 else None
    return {"rows": rows, "grain": plan.grain, "start": plan.start, "end_exclusive": plan.end,
            "observed_period_change": change,
            "chart": {"type": "line", "x": "period", "y": "value"},
            "missing_periods": "not filled; absent periods are not assumed zero",
            "comparison": "first and last observed buckets; boundary buckets may be partial"}

def direct_hits(source, plan):
    result = direct(source, plan)
    return [evidence(source.name, f"{plan.table}:result:{i}", serialized(row), "record")
            for i, row in enumerate(result["rows"])], result
