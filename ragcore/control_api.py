"""Authenticated runtime configuration and version history."""
from datetime import datetime, timezone
import os

from fastapi import Depends, HTTPException, Request
from pydantic import Field
from .contracts import Contract
from .runtime import RuntimePolicy, approved_models, current_record, defaults, effective, PROMPT_NAMES
from .agents.prompts import BASELINES

HISTORY_LIMIT = 25

class SavePolicy(Contract):
    expected_revision: int = Field(ge=0)
    policy: RuntimePolicy
    note: str = Field(default="", max_length=200)

class RestorePolicy(Contract):
    expected_revision: int = Field(ge=0)
    version: int = Field(ge=0)

def register_control(app, principal):
    def read(request):
        try:
            return current_record(request.app.state.store, request.state.tenant)
        except Exception:
            raise HTTPException(503, "Runtime policy storage unavailable") from None

    def ensure_admin(request, auth):
        if not auth[1][2]:
            raise HTTPException(403, "Administrator required")
        if request.app.state.store is None:
            raise HTTPException(503, "Configure RAG_STATE_URL to save versions")

    def response(request, auth, record):
        return {
            "actor": request.state.actor, "tenant": request.state.tenant, "admin": auth[1][2],
            "durable": request.app.state.store is not None,
            "revision": record["revision"] if record else 0,
            "policy": effective(record).model_dump(),
            "versions": record["payload"]["versions"] if record else [],
            "history_limit": HISTORY_LIMIT, "baselines": {name: BASELINES[name] for name in PROMPT_NAMES},
            "approved_models": approved_models(),
            "services": {
                "generation_provider": bool(os.getenv("RAG_LLM_URL")),
                "embedding_provider": bool(os.getenv("RAG_EMBED_URL")),
                "embedding_model": os.getenv("RAG_EMBED_MODEL", ""),
                "persistent_vectors": bool(os.getenv("RAG_QDRANT_URL")),
                "worker_queue": request.app.state.jobs is not None,
                "redis_cache": bool(os.getenv("RAG_REDIS_URL")),
                "local_reranker": bool(os.getenv("RAG_LOCAL_RERANK_MODEL")),
                "otlp_export": request.app.state.telemetry is not None,
                "state_store": request.app.state.store is not None,
            },
        }

    def persist(request, auth, record, expected, policy, note):
        if expected != (record["revision"] if record else 0):
            raise HTTPException(409, "Version changed; reload settings before saving")
        try:
            policy.checked()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        versions = list(record["payload"]["versions"]) if record else []
        if not record:
            versions.append({"version": 0, "actor": "operator", "at": None,
                             "note": "Environment defaults at first save", "policy": defaults().model_dump()})
        payload = policy.model_dump()
        versions.append({"version": expected + 1, "actor": request.state.actor,
                         "at": datetime.now(timezone.utc).isoformat(), "note": note, "policy": payload})
        try:
            saved = request.app.state.store.save_record(
                "runtime", "policy", request.state.tenant, "", {"active": payload, "versions": versions[-HISTORY_LIMIT:]},
                expected=expected or None)
        except Exception:
            raise HTTPException(503, "Runtime policy save failed") from None
        if not saved:
            raise HTTPException(409, "Version changed; reload settings before saving")
        return response(request, auth, read(request))

    @app.get("/v3/control")
    def control(request: Request, auth=Depends(principal)):
        return response(request, auth, read(request))

    @app.put("/v3/control")
    def save(body: SavePolicy, request: Request, auth=Depends(principal)):
        ensure_admin(request, auth)
        return persist(request, auth, read(request), body.expected_revision, body.policy, body.note)

    @app.post("/v3/control/restore")
    def restore(body: RestorePolicy, request: Request, auth=Depends(principal)):
        ensure_admin(request, auth)
        record = read(request)
        entry = next((v for v in record["payload"]["versions"] if v["version"] == body.version), None) if record else None
        if not entry:
            raise HTTPException(404, "Version unavailable")
        return persist(request, auth, record, body.expected_revision, RuntimePolicy.model_validate(entry["policy"]),
                       f"Restored version {body.version}")
