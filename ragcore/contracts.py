"""Versioned, typed query contracts. No raw SQL, paths or URLs in plans."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

Mode = Literal["auto", "direct", "semantic", "image", "trend", "hybrid"]
Scalar = str | int | float | bool

class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

class Filter(Contract):
    column: str = Field(min_length=1, max_length=128)
    op: Literal["eq", "ne", "lt", "lte", "gt", "gte", "contains", "in", "is_null"]
    value: Scalar | list[Scalar] | None = None

    @model_validator(mode="after")
    def check(self):
        if self.op == "in":
            if not isinstance(self.value, list) or not 1 <= len(self.value) <= 100:
                raise ValueError("in requires 1–100 scalar values")
        elif self.op == "is_null":
            if self.value is not None:
                raise ValueError("is_null takes no value")
        elif self.value is None or isinstance(self.value, list):
            raise ValueError("scalar required")
        if self.op == "contains" and not isinstance(self.value, str):
            raise ValueError("contains requires text")
        if len(str(self.value)) > 8000:
            raise ValueError("filter too large")
        return self

class DirectPlan(Contract):
    table: str = Field(min_length=1, max_length=128)
    columns: list[str] | None = Field(default=None, min_length=1, max_length=32)
    filters: list[Filter] = Field(default_factory=list, max_length=20)
    sort: str | None = None
    descending: bool = False
    limit: int = Field(default=50, ge=1, le=200)

class TrendPlan(Contract):
    table: str = Field(min_length=1, max_length=128)
    time_column: str = Field(min_length=1, max_length=128)
    operation: Literal["count", "sum", "avg", "min", "max"] = "count"
    metric: str | None = None
    grain: Literal["day", "week", "month"] = "day"
    start: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    end: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    filters: list[Filter] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def check(self):
        from datetime import date
        start, end = date.fromisoformat(self.start), date.fromisoformat(self.end)
        if not 0 < (end - start).days <= 3660:
            raise ValueError("use a positive date window of at most 3660 days")
        if self.operation != "count" and not self.metric:
            raise ValueError("metric required")
        return self

class Ask(Contract):
    question: str = Field(min_length=2, max_length=4000)
    mode: Mode = "auto"
    sources: list[str] | None = Field(default=None, max_length=16)
    limit: int = Field(default=10, ge=1, le=30)
    direct: dict[str, DirectPlan] = Field(default_factory=dict, max_length=16)
    trend: dict[str, TrendPlan] = Field(default_factory=dict, max_length=16)
