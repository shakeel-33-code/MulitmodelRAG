"""Bounded HTTP ingress and request metadata logging."""

import asyncio
import json
import logging
import os
from time import perf_counter
from uuid import uuid4

from starlette.concurrency import run_in_threadpool
from .model_usage import request_context
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = logging.getLogger("uvicorn.error.ragcore.access")


class RequestEnvelope:
    def __init__(self, app: ASGIApp):
        self.app = app
        self.max_body = int(os.getenv("RAG_HTTP_MAX_BODY_BYTES", "2097152"))
        if not 1024 <= self.max_body <= 16 * 1024 * 1024:
            raise ValueError("RAG_HTTP_MAX_BODY_BYTES must be between 1024 and 16777216")

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        app_state = scope["app"].state
        provider = getattr(app_state, "telemetry", None)
        if provider is None:
            await self.handle(scope, receive, send)
            return

        from opentelemetry.trace import SpanKind
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

        carrier = {key.decode("ascii"): value.decode("latin1") for key, value in scope["headers"]
                   if key in {b"traceparent", b"tracestate"}}
        context = TraceContextTextMapPropagator().extract(carrier)
        with provider.get_tracer("ragcore.http").start_as_current_span(
            "HTTP request", kind=SpanKind.SERVER, context=context,
            record_exception=False, set_status_on_exception=False,
        ) as span:
            await self.handle(scope, receive, send, span)

    async def handle(self, scope: Scope, receive: Receive, send: Send, span=None):
        started = perf_counter()
        state = scope.setdefault("state", {})
        request_id = state["request_id"] = uuid4().hex
        status = 500

        async def send_response(message: Message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message["headers"] = [*message.get("headers", []),
                    (b"x-request-id", request_id.encode("ascii")),
                    (b"x-content-type-options", b"nosniff"),
                    (b"cache-control", b"no-store"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"x-frame-options", b"DENY"),
                ]
            await send(message)

        try:
            lengths = [value for name, value in scope["headers"] if name == b"content-length"]
            if lengths:
                if len(lengths) != 1 or not lengths[0].isdigit() or len(lengths[0]) > 20:
                    await JSONResponse({"detail": "Invalid content length"}, 400)(scope, receive, send_response)
                    return
                if int(lengths[0]) > self.max_body:
                    await JSONResponse({"detail": "Request body too large"}, 413)(scope, receive, send_response)
                    return

            body = bytearray()
            try:
                async with asyncio.timeout(15):
                    while True:
                        message = await receive()
                        if message["type"] == "http.disconnect":
                            status = 499
                            return
                        chunk = message.get("body", b"")
                        if len(body) + len(chunk) > self.max_body:
                            await JSONResponse({"detail": "Request body too large"}, 413)(scope, receive, send_response)
                            return
                        body.extend(chunk)
                        if not message.get("more_body", False):
                            break
            except TimeoutError:
                await JSONResponse({"detail": "Request body timed out"}, 408)(scope, receive, send_response)
                return

            delivered = False

            async def receive_body():
                nonlocal delivered
                if delivered:
                    return await receive()
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}

            with request_context(scope["app"].state, state):
                await self.app(scope, receive_body, send_response)
        finally:
            route = getattr(scope.get("route"), "path", "unmatched")
            event = {
                "request_id": request_id, "method": scope["method"], "route": route,
                "status": status, "elapsed_ms": round((perf_counter() - started) * 1000, 2),
                "tenant": state.get("tenant"), "actor": state.get("actor"),
            }
            if span is not None:
                from opentelemetry.trace import StatusCode

                span.update_name(f"{event['method']} {route}")
                span.set_attributes({"http.request.method": event["method"], "http.route": route,
                                     "http.response.status_code": status})
                if status >= 500:
                    span.set_status(StatusCode.ERROR)
            log.info(json.dumps({"event": "http_request", **event}, separators=(",", ":")))
            store = getattr(scope["app"].state, "store", None)
            if store is not None and (event["actor"] or status in {401, 403, 413}):
                try:
                    await run_in_threadpool(store.record_audit, event)
                except Exception:
                    log.warning("audit storage unavailable for request %s", request_id)
