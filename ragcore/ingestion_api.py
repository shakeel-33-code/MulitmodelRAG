"""Tenant and source authorization for distributed index jobs."""

import os

from fastapi import Depends, Header, HTTPException, Path, Query, Request

from .ingestion_jobs import QueueBusy


def register_ingestion(app, principal, authorized):
    def queue(request):
        jobs = request.app.state.jobs
        if jobs is None:
            raise HTTPException(503, "Distributed ingestion requires Qdrant and durable state")
        return jobs

    @app.post("/v2/ingestion/{source}", status_code=202)
    def enqueue(source: str, request: Request, auth=Depends(principal),
                idempotency_key: str | None = Header(default=None, min_length=1, max_length=128,
                                                     pattern=r"^[a-zA-Z0-9_-]+$")):
        connector = authorized(auth, source)
        if not auth[1][2]:
            raise HTTPException(403, "Administrator required")
        if not connector.spec.get("allow_model_egress", False):
            raise HTTPException(409, "Source embedding egress disabled")
        jobs = queue(request)
        if not os.getenv("RAG_EMBED_URL"):
            raise HTTPException(409, "Embedding provider unavailable")
        try:
            return jobs.enqueue(scope=request.app.state.index.scope_for(connector), source=source,
                                tenant=request.state.tenant, actor=request.state.actor, request_key=idempotency_key)
        except QueueBusy:
            raise HTTPException(409, "Source already has an active refresh") from None
        except Exception:
            raise HTTPException(503, "Ingestion queue unavailable") from None

    @app.get("/v2/ingestion/jobs")
    def recent(request: Request, limit: int = Query(25, ge=1, le=100), auth=Depends(principal)):
        jobs = queue(request)
        try:
            return {"jobs": jobs.recent(request.state.tenant, auth[1][1], limit)}
        except Exception:
            raise HTTPException(503, "Ingestion queue unavailable") from None

    @app.get("/v2/ingestion/jobs/{job_id}")
    def status(request: Request, job_id: str = Path(pattern=r"^[a-f0-9]{32}$"), auth=Depends(principal)):
        jobs = queue(request)
        try:
            matches = jobs.recent(request.state.tenant, auth[1][1], 1, ident=job_id)
        except Exception:
            raise HTTPException(503, "Ingestion queue unavailable") from None
        if not matches:
            raise HTTPException(404, "Ingestion job unavailable")
        return matches[0]
