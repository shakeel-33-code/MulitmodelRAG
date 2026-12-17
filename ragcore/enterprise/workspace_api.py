"""Durable knowledge graphs, conversational analytics and evaluation runs."""

from typing import Literal
from uuid import uuid4

from fastapi import Depends, HTTPException, Query, Request
from pydantic import Field

from ragcore.contracts import Contract, TrendPlan
from ragcore.runtime import scoped
from ragcore.connectors import SQLConnector
from ragcore.planner import plan_source
from ragcore.structured import trend
from ragcore.vector_index import fingerprint
from . import knowledge
from .analytics import chart
from .evaluation import EvalRequest, evaluate
from .relationships import graph
from .statistics import summarize


class KnowledgeSources(Contract):
    sources: list[str] = Field(min_length=1, max_length=16)


class StartConversation(Contract):
    source: str = Field(min_length=1, max_length=64)
    question: str = Field(min_length=2, max_length=2000)
    plan: TrendPlan | None = None


class ConversationTurn(Contract):
    question: str = Field(min_length=2, max_length=2000)
    action: Literal["explain", "refresh", "query"] = "explain"
    plan: TrendPlan | None = None


class EvaluationRun(EvalRequest):
    label: str = Field(min_length=1, max_length=128)
    expected_answer: str | None = Field(default=None, max_length=4000)
    actual_answer: str | None = Field(default=None, max_length=4000)
    elapsed_ms: float | None = Field(default=None, ge=0, le=600000)


def _description(statistics):
    if not statistics["count"]:
        return "No numeric values matched the selected periods and filters."
    text = (f"{statistics['count']} observed periods. "
            f"Values ranged from {statistics['min']:g} to {statistics['max']:g} with a mean of {statistics['mean']:g}.")
    if statistics["observed_change"] is not None:
        text += f" Change from the first to last observed period was {statistics['observed_change']:g}."
    return text


def register_workspace(app, principal, authorized, limited):
    def store(request):
        state = request.app.state.store
        if state is None:
            raise HTTPException(503, "Durable workspace state is disabled")
        return state

    def selected_graph(auth, names):
        sources = {name: authorized(auth, name) for name in names}
        try:
            relationships = graph(auth[0], set(sources))
        except ValueError:
            raise HTTPException(409, "Invalid relationship configuration") from None
        return sources, relationships, knowledge.scope(sources, relationships)

    @app.post("/v2/knowledge-graph/refresh")
    def refresh_graph(body: KnowledgeSources, request: Request, auth=Depends(principal)):
        if not auth[1][2]:
            raise HTTPException(403, "Administrator required")
        database = store(request)
        sources, relationships, ident = selected_graph(auth, body.sources)

        def refresh():
            current = database.records("knowledge", request.state.tenant, "", ident=ident)
            snapshot = knowledge.capture(sources, relationships)
            return database.save_record("knowledge", ident, request.state.tenant, "", snapshot,
                                        expected=current[0]["revision"] if current else None)

        result = limited(request, refresh)
        if result is None:
            raise HTTPException(409, "Knowledge graph changed during refresh")
        return result

    @app.get("/v2/knowledge-graph")
    def read_graph(request: Request, sources: list[str] = Query(min_length=1, max_length=16), auth=Depends(principal)):
        database = store(request)
        _, _, ident = selected_graph(auth, sources)
        records = limited(request, lambda: database.records("knowledge", request.state.tenant, "", ident=ident))
        if not records:
            raise HTTPException(404, "Knowledge graph has not been built for these sources")
        return {"id": ident, "revision": records[0]["revision"], "updated_at": records[0]["updated_at"], **records[0]["payload"]}

    def run_query(source, question, plan):
        try:
            selected = plan or plan_source(question, source, "trend")
        except PermissionError:
            raise HTTPException(403, "Model egress denied") from None
        if selected is None:
            raise HTTPException(400, "A typed trend plan is required")
        rows = trend(source, selected)
        return {"plan": selected.model_dump(), "statistics": summarize(rows["rows"]), "chart": chart(rows)}

    def conversation_record(request, auth, ident):
        database = store(request)
        rows = limited(request, lambda: database.records("conversation", request.state.tenant, request.state.actor, ident=ident))
        if not rows:
            raise HTTPException(404, "Conversation unavailable")
        record = rows[0]
        source = authorized(auth, record["payload"]["source"])
        if fingerprint(source, embeddings=False) != record["payload"]["source_fingerprint"]:
            raise HTTPException(409, "Conversation source changed")
        return record, source

    @app.post("/v2/bi/conversations", status_code=201)
    @scoped
    def start_conversation(body: StartConversation, request: Request, auth=Depends(principal)):
        source = authorized(auth, body.source)
        if not isinstance(source, SQLConnector):
            raise HTTPException(400, "SQL source required")
        database = store(request)

        def start():
            result = run_query(source, body.question, body.plan)
            turn = {"question": body.question, "answer": _description(result["statistics"]), "action": "query"}
            payload = {"source": source.name, "source_fingerprint": fingerprint(source, embeddings=False),
                       "result": result, "turns": [turn]}
            return database.save_record("conversation", uuid4().hex, request.state.tenant, request.state.actor, payload)

        return limited(request, start)

    @app.get("/v2/bi/conversations/{ident}")
    def conversation(ident: str, request: Request, auth=Depends(principal)):
        record, _ = conversation_record(request, auth, ident)
        return {"id": ident, "revision": record["revision"], "updated_at": record["updated_at"], **record["payload"]}

    @app.get("/v2/bi/conversations")
    def list_conversations(request: Request, limit: int = Query(25, ge=1, le=100), auth=Depends(principal)):
        database = store(request)
        records = limited(request, lambda: database.records("conversation", request.state.tenant, request.state.actor, limit=limit))
        conversations = []
        for record in records:
            payload = record["payload"]
            source = payload["source"]
            if source in auth[1][1] and fingerprint(auth[0].sources[source], embeddings=False) == payload["source_fingerprint"]:
                conversations.append({"id": record["id"], "source": source, "updated_at": record["updated_at"],
                                      "question": payload["turns"][0]["question"]})
        return {"conversations": conversations}

    @app.post("/v2/bi/conversations/{ident}/turns")
    @scoped
    def add_turn(ident: str, body: ConversationTurn, request: Request, auth=Depends(principal)):
        record, source = conversation_record(request, auth, ident)
        database = store(request)

        def follow_up():
            payload = record["payload"]
            result = payload["result"]
            if body.plan is not None or body.action == "query":
                result = run_query(source, body.question, body.plan)
            elif body.action == "refresh":
                result = run_query(source, body.question, TrendPlan.model_validate(result["plan"]))
            turn = {"question": body.question, "answer": _description(result["statistics"]), "action": body.action}
            updated = {**payload, "result": result, "turns": [*payload["turns"][-19:], turn]}
            return database.save_record("conversation", ident, request.state.tenant, request.state.actor, updated,
                                        expected=record["revision"])

        saved = limited(request, follow_up)
        if saved is None:
            raise HTTPException(409, "Conversation changed. Refresh and retry.")
        return saved

    @app.get("/v2/evaluation/runs")
    def evaluation_runs(request: Request, limit: int = Query(25, ge=1, le=100), auth=Depends(principal)):
        database = store(request)
        runs = limited(request, lambda: database.records("evaluation", request.state.tenant, request.state.actor, limit=limit))
        return {"runs": [{"id": item["id"], "updated_at": item["updated_at"], **item["payload"]} for item in runs]}

    @app.post("/v2/evaluation/runs", status_code=201)
    def save_evaluation(body: EvaluationRun, request: Request, auth=Depends(principal)):
        database = store(request)
        metrics = evaluate(body.expected, body.actual, body.k)
        correct = None
        if body.expected_answer is not None and body.actual_answer is not None:
            correct = body.expected_answer.strip() == body.actual_answer.strip()
        payload = {"label": body.label, "metrics": metrics, "k": body.k, "elapsed_ms": body.elapsed_ms,
                   "answer_exact_match": correct}
        return limited(request, lambda: database.save_record("evaluation", uuid4().hex, request.state.tenant,
                                                              request.state.actor, payload))
