"""Metadata-only model accounting and bounded provider admission.

The request context is copied into retrieval workers. Each completed invocation
is recorded independently, including invocations which finish after an HTTP
timeout. No prompts, provider bodies, authorization headers or URLs are retained.
"""
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from math import isfinite
from threading import BoundedSemaphore
from time import perf_counter, time
from uuid import uuid4
import json
import logging
import os

import httpx

log = logging.getLogger("ragcore.model_usage")
_context = ContextVar("model_usage_context", default=None)
MAX_COUNT = 2**31 - 1


def configuration():
    """Operator-managed USD rates per million tokens; never infer prices."""
    raw = json.loads(os.getenv("RAG_MODEL_PRICES_JSON", "{}"))
    if not isinstance(raw, dict) or len(raw) > 100:
        raise ValueError("RAG_MODEL_PRICES_JSON must be a map of at most 100 models")
    prices = {}
    for model, rates in raw.items():
        if not isinstance(model, str) or not 1 <= len(model) <= 128 or not isinstance(rates, dict) or set(rates) != {"input", "output"}:
            raise ValueError("Invalid model price configuration")
        if any(type(v) not in (int, float) or not isfinite(v) or not 0 <= v <= 10000 for v in rates.values()):
            raise ValueError("Model prices must be finite nonnegative USD / million tokens")
        prices[model] = rates
    concurrency = int(os.getenv("RAG_PROVIDER_CONCURRENCY", "8"))
    if not 1 <= concurrency <= 32:
        raise ValueError("RAG_PROVIDER_CONCURRENCY must be between 1 and 32")
    return prices, BoundedSemaphore(concurrency)


@contextmanager
def request_context(app_state, request_state):
    token = _context.set((app_state, request_state))
    try:
        yield
    finally:
        _context.reset(token)


def counts(result, kind):
    usage = result.get("usage", {}) if isinstance(result, dict) else {}
    if not isinstance(usage, dict):
        usage = {}

    def valid(value):
        return value if type(value) is int and 0 <= value <= MAX_COUNT else None

    input_tokens = valid(usage.get("prompt_tokens"))
    output_tokens = valid(usage.get("completion_tokens"))
    total_tokens = valid(usage.get("total_tokens"))
    if kind == "embedding":
        if input_tokens is None:
            input_tokens = total_tokens
        output_tokens = 0 if input_tokens is not None else None
    if input_tokens is not None and output_tokens is not None:
        computed = input_tokens + output_tokens
        if total_tokens is None and computed <= MAX_COUNT:
            total_tokens = computed
        elif total_tokens != computed:
            # Inconsistent usage is not safely billable.
            return None, None, None
    return input_tokens, output_tokens, total_tokens


def outcome(exc):
    if isinstance(exc, ProviderBusy):
        return "busy"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return {401: "authentication", 403: "denied", 429: "rate_limited"}.get(
            code, "provider_error" if code >= 500 else "provider_rejected")
    if isinstance(exc, httpx.RequestError):
        return "transport_error"
    return "invalid_response"


class ProviderBusy(httpx.RequestError):
    pass


class Invocation:
    def __init__(self, model, role, provider, kind):
        self.model = model[:128]
        self.role = role
        self.provider = provider
        self.kind = kind
        self.result = None
        self.status = "ok"

    def record(self, ctx, elapsed, span):
        app, state = ctx
        input_tokens, output_tokens, total_tokens = counts(self.result, self.kind)
        rates = app.model_prices.get(self.model)
        cost = None
        if self.status == "ok" and rates and input_tokens is not None and output_tokens is not None:
            cost = (input_tokens * rates["input"] + output_tokens * rates["output"]) / 1_000_000
        row = {
            "id": uuid4().hex, "request_id": state["request_id"], "tenant": state.get("tenant"),
            "actor": state.get("actor"), "at": time(), "model": self.model, "role": self.role,
            "provider": self.provider, "kind": self.kind, "status": self.status,
            "elapsed_ms": round(elapsed * 1000, 2), "input_tokens": input_tokens,
            "output_tokens": output_tokens, "total_tokens": total_tokens, "cost_usd": cost,
        }
        if span is not None:
            from opentelemetry.trace import StatusCode
            span.set_attributes({"gen_ai.request.model": self.model, "gen_ai.operation.name": self.kind,
                                 "gen_ai.provider.name": self.provider, "rag.model.role": self.role,
                                 "rag.model.outcome": self.status})
            for key, value in (("gen_ai.usage.input_tokens", input_tokens), ("gen_ai.usage.output_tokens", output_tokens)):
                if value is not None:
                    span.set_attribute(key, value)
            if self.status != "ok":
                span.set_status(StatusCode.ERROR)
        if app.store is not None and row["tenant"] and row["actor"]:
            try:
                app.store.record_model_call(row)
            except Exception:
                log.warning("model usage storage unavailable for request %s", state["request_id"])


@contextmanager
def invocation(model, role, provider, kind):
    ctx = _context.get()
    item = Invocation(model, role, provider, kind)
    if ctx is None:
        yield item
        return
    app, _ = ctx
    tracer = app.telemetry
    span_context = tracer.get_tracer("ragcore.models").start_as_current_span(
        f"model {kind}", record_exception=False, set_status_on_exception=False,
    ) if tracer is not None else nullcontext()
    started = perf_counter()
    # Local embedding already bounds its inference internally; the remote
    # admission gate protects provider quotas from concurrent fan-out.
    remote = provider != "local"
    acquired = False
    with span_context as span:
        try:
            if remote:
                acquired = app.provider_slots.acquire(blocking=False)
                if not acquired:
                    raise ProviderBusy("Model provider busy")
            yield item
        except Exception as exc:
            item.status = outcome(exc)
            raise
        finally:
            if acquired:
                app.provider_slots.release()
            item.record(ctx, perf_counter() - started, span)


def summarize(rows):
    """Report only measured quantities; unknown tokens and prices stay unknown."""
    latencies = sorted(row["elapsed_ms"] for row in rows)
    measured = [row for row in rows if row["total_tokens"] is not None]
    priced = [row for row in rows if row["cost_usd"] is not None]
    return {
        "calls": len(rows),
        "successful_calls": sum(row["status"] == "ok" for row in rows),
        "usage_reported_calls": len(measured),
        "priced_calls": len(priced),
        "input_tokens": sum(row["input_tokens"] or 0 for row in rows),
        "output_tokens": sum(row["output_tokens"] or 0 for row in rows),
        "total_tokens": sum(row["total_tokens"] for row in measured),
        "estimated_cost_usd": round(sum(row["cost_usd"] for row in priced), 9) if priced else None,
        "p95_ms": latencies[(95 * len(latencies) - 1) // 100] if latencies else None,
    }


def register_usage(app, principal):
    from fastapi import Depends, HTTPException, Query, Request
    from . import models
    from .runtime import scoped, settings, model_name, revision

    @app.post("/v3/model-probe")
    @scoped
    def probe(request: Request, auth=Depends(principal)):
        """Authenticated, synthetic provider handshake. No connector or prompt data."""
        if not auth[1][2]:
            raise HTTPException(403, "Administrator required")
        if not settings().generation_enabled or not os.getenv("RAG_LLM_URL") or not model_name("RAG_LLM_MODEL"):
            raise HTTPException(409, "Generation is disabled or the provider is not configured")
        if not request.app.state.requests.acquire(blocking=False):
            raise HTTPException(429, "Service busy")
        started = perf_counter()
        try:
            response = models.call_model("RAG_LLM_URL", "RAG_LLM_MODEL", "RAG_LLM_KEY", {
                "temperature": 0, "max_tokens": 512,
                "messages": [{"role": "user", "content": "Reply with the word OK."}],
            })
            content = response["choices"][0]["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError("Empty provider response")
            return {"status": "responded", "model": model_name("RAG_LLM_MODEL"),
                    "elapsed_ms": round((perf_counter() - started) * 1000, 2),
                    "request_id": request.state.request_id, "policy_revision": revision(),
                    "scope": "synthetic provider handshake; not retrieval or answer verification"}
        except Exception as exc:
            raise HTTPException(502, "Provider probe failed: " + outcome(exc)) from None
        finally:
            request.app.state.requests.release()

    @app.get("/v3/model-usage")
    def usage(request: Request, hours: int = Query(24, ge=1, le=720),
              limit: int = Query(200, ge=1, le=1000),
              request_id: str | None = Query(None, pattern=r"^[a-f0-9]{32}$"),
              auth=Depends(principal)):
        store = request.app.state.store
        if store is None:
            raise HTTPException(503, "Configure RAG_STATE_URL for model usage")
        owner = None if auth[1][2] else request.state.actor
        try:
            rows = store.recent_model_calls(request.state.tenant, owner, time() - hours * 3600,
                                            limit + 1, request_id)
        except Exception:
            raise HTTPException(503, "Model usage storage unavailable") from None
        truncated = len(rows) > limit
        rows = rows[:limit]
        groups = {}
        for row in rows:
            key = (row["provider"], row["model"], row["kind"])
            groups.setdefault(key, []).append(row)
        return {
            "scope": "tenant" if owner is None else "owner",
            "hours": hours, "sample_limit": limit, "truncated": truncated,
            "pricing_configured": bool(request.app.state.model_prices),
            "summary": summarize(rows),
            "models": [{"provider": key[0], "model": key[1], "kind": key[2], **summarize(group)}
                       for key, group in sorted(groups.items())],
            "calls": rows,
        }
