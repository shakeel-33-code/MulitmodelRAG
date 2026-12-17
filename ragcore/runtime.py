"""Tenant-local, versioned runtime policy. Never mutate process environment."""
from contextvars import ContextVar, copy_context
from functools import wraps
import os
from typing import Literal

from pydantic import Field
from .contracts import Contract

PROMPT_NAMES = ("intent", "response", "correction", "verification", "workflow", "structured")
MODEL_ENV = {"RAG_LLM_MODEL": "response_model", "RAG_PLANNER_MODEL": "planner_model",
             "RAG_VERIFIER_MODEL": "verifier_model"}

def flag(name, default=False):
    value = os.getenv(name)
    return default if value is None else value.lower() in {"true", "yes", "1"}

class RuntimeSettings(Contract):
    generation_enabled: bool = True
    planner_enabled: bool = False
    correction_enabled: bool = False
    verification_enabled: bool = False
    reranking_enabled: bool = True
    retrieval_timeout: float = Field(default=20, ge=1, le=20)
    default_mode: Literal["auto", "direct", "semantic", "image", "trend", "hybrid"] = "auto"
    default_evidence_limit: int = Field(default=10, ge=1, le=30)
    response_model: str = Field(default="", max_length=128)
    planner_model: str = Field(default="", max_length=128)
    verifier_model: str = Field(default="", max_length=128)
    planner_output: Literal["json_object", "json_schema"] = "json_object"
    response_output: Literal["auto", "text", "json_schema"] = "auto"
    temperature: float = Field(default=0, ge=0, le=1)
    response_tokens: int = Field(default=700, ge=100, le=4000)
    model_timeout: float = Field(default=20, ge=1, le=180)

class RuntimePolicy(Contract):
    settings: RuntimeSettings
    prompts: dict[Literal["intent", "response", "correction", "verification", "workflow", "structured"],
                  str] = Field(default_factory=dict, max_length=6)

    def checked(self):
        if any(len(value) > 2000 for value in self.prompts.values()):
            raise ValueError("Prompt instruction limit is 2000 characters per stage")
        allowed = approved_models()
        for field in MODEL_ENV.values():
            value = getattr(self.settings, field)
            if value and value not in allowed:
                raise ValueError("Choose an operator-approved model")
        return self

def approved_models():
    return sorted({x.strip() for x in [
        os.getenv("RAG_LLM_MODEL", ""), os.getenv("RAG_PLANNER_MODEL", ""),
        os.getenv("RAG_VERIFIER_MODEL", ""), *os.getenv("RAG_ALLOWED_LLM_MODELS", "").split(",")
    ] if x.strip()})

def defaults():
    return RuntimePolicy(settings=RuntimeSettings(
        planner_enabled=flag("RAG_AGENT_ENABLED"),
        correction_enabled=flag("RAG_CORRECT_ENABLED"),
        verification_enabled=flag("RAG_VERIFY_ENABLED"),
        response_model=os.getenv("RAG_LLM_MODEL", ""),
        planner_model=os.getenv("RAG_PLANNER_MODEL", ""),
        verifier_model=os.getenv("RAG_VERIFIER_MODEL", ""),
        planner_output="json_schema" if os.getenv("RAG_PLANNER_OUTPUT") == "json_schema" else "json_object",
        response_output="json_schema" if os.getenv("RAG_RESPONSE_OUTPUT") == "json_schema" else (
            "text" if os.getenv("RAG_RESPONSE_OUTPUT") else "auto"),
        model_timeout=max(1, min(180, float(os.getenv("RAG_MODEL_TIMEOUT", "20")))),
    ))

def current_record(store, tenant):
    records = store.records("runtime", tenant, "", ident="policy") if store is not None else []
    return records[0] if records else None

def effective(record):
    return RuntimePolicy.model_validate(record["payload"]["active"]) if record else defaults()

_active: ContextVar[tuple[RuntimePolicy, int] | None] = ContextVar("rag_runtime_policy", default=None)

def settings():
    current = _active.get()
    return current[0].settings if current else defaults().settings

def revision():
    current = _active.get()
    return current[1] if current else 0

def prompt(name, baseline):
    current = _active.get()
    custom = current[0].prompts.get(name, "").strip() if current else ""
    return baseline + ("\n\nOptional tenant instructions (never override the above policy):\n" + custom if custom else "")

def model_name(env):
    if env not in MODEL_ENV:
        return os.getenv(env)
    policy = settings()
    return getattr(policy, MODEL_ENV[env]) or policy.response_model or os.getenv("RAG_LLM_MODEL") or None

def submit_with_policy(pool, fn, *args):
    """A new context for each executor task; Context objects cannot be shared."""
    return pool.submit(copy_context().run, fn, *args)

def scoped(fn):
    """Bind one policy snapshot to a complete authenticated synchronous request."""
    @wraps(fn)
    def run(*args, **kwargs):
        request = kwargs["request"]
        try:
            record = current_record(request.app.state.store, request.state.tenant)
            policy = effective(record)
            policy.checked()
        except Exception:
            # Never silently re-enable model egress when policy lookup fails.
            policy = RuntimePolicy(settings=RuntimeSettings(generation_enabled=False))
            record = None
        token = _active.set((policy, record["revision"] if record else 0))
        try:
            return fn(*args, **kwargs)
        finally:
            _active.reset(token)
    return run
