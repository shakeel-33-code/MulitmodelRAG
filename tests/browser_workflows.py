"""Headless Chromium browser workflows against an actual Uvicorn server."""

import json
import os
import socket
import sqlite3
from threading import Thread
from time import monotonic, sleep
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
import uvicorn


def test_browser_chat_studio_and_evaluation(tmp_path, monkeypatch):
    token = uuid4().hex
    docs = tmp_path / "documents"
    docs.mkdir()
    (docs / "handbook.txt").write_text("Returns are accepted within 30 days with a receipt.", encoding="utf-8")
    db = tmp_path / "orders.db"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE orders(day TEXT, amount INTEGER)")
        connection.executemany("INSERT INTO orders VALUES (?, ?)", [("2026-01-01", 20), ("2026-01-02", 35)])
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "users": {"demo": {"token_env": "BROWSER_TOKEN", "sources": ["docs", "sales"], "admin": True}},
        "sources": {"docs": {"kind": "files", "root": str(docs)},
                    "sales": {"kind": "sql", "url_env": "BROWSER_DB", "tables": {"orders": ["day", "amount"]}}},
        "connector_templates": {"handbook": {"kind": "files", "root": str(docs)}},
    }), encoding="utf-8")
    for key, value in {"BROWSER_TOKEN": token, "BROWSER_DB": f"sqlite:///{db}", "RAG_CONFIG": str(path),
                       "RAG_STATE_URL": f"sqlite:///{tmp_path / 'state.db'}"}.items():
        monkeypatch.setenv(key, value)
    for key in ("RAG_LLM_URL", "RAG_AGENT_ENABLED", "RAG_EMBED_URL", "RAG_QDRANT_URL", "RAG_REDIS_URL"):
        monkeypatch.delenv(key, raising=False)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config("ragcore.app:app", host="127.0.0.1", port=port, log_level="warning"))
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = monotonic() + 10
            while not server.started and worker.is_alive() and monotonic() < deadline:
                sleep(0.05)
            assert server.started
            with sync_playwright() as playwright:
                executable = os.getenv("RAG_TEST_BROWSER_EXECUTABLE")
                options = {"executable_path": executable} if executable else {}
                browser = playwright.chromium.launch(headless=True, **options)
                try:
                    page = browser.new_page()
                    page.goto(f"http://127.0.0.1:{port}/classic")
                    page.get_by_label("Access token").fill("invalid-token")
                    page.get_by_role("button", name="Discover authorized sources").click()
                    expect(page.locator("#status")).to_contain_text("401")
                    page.get_by_label("Access token").fill(token)
                    page.get_by_role("button", name="Discover authorized sources").click()
                    expect(page.locator("#status")).to_have_text("Sources loaded")
                    page.get_by_label("Question", exact=True).fill("What is the returns policy?")
                    with page.expect_response(lambda response: response.url.endswith("/v1/chat")) as captured:
                        page.get_by_role("button", name="Retrieve evidence").click()
                    trace_id = captured.value.json()["request_id"]
                    expect(page.locator("#answer")).to_contain_text("30 days")
                    expect(page.locator("#evidence")).to_contain_text("handbook.txt")
                    page.get_by_role("button", name="Verify answer evidence").click()
                    expect(page.locator("#verification")).to_have_text("Citations and evidence verified")

                    page.get_by_role("link", name="Open Intelligence Studio").click()
                    page.get_by_label("Access token").fill(token)
                    page.get_by_role("button", name="Discover sources and graph").click()
                    expect(page.locator("#source-picker option")).to_have_count(2)
                    page.locator("#source-picker").select_option("sales")
                    page.get_by_role("button", name="Inspect schema and health").click()
                    expect(page.locator("#source-report")).to_contain_text("schema_digest")
                    page.get_by_role("button", name="Profile table").click()
                    expect(page.locator("#source-report")).to_contain_text("distinct_non_null")

                    page.locator("#template").select_option("handbook")
                    page.get_by_label("New source ID").fill("extra-docs")
                    page.get_by_role("button", name="Activate", exact=True).click()
                    expect(page.locator("#catalog")).to_contain_text("extra-docs")
                    assert "extra-docs" in json.loads(path.read_text())["sources"]

                    page.get_by_label("Source and trend plan JSON").fill(json.dumps({"source": "sales", "plan": {
                        "table": "orders", "time_column": "day", "metric": "amount", "operation": "sum",
                        "start": "2026-01-01", "end": "2026-01-03",
                    }}))
                    page.get_by_label("Analytics question").fill("Show the daily sales totals")
                    page.get_by_role("button", name="Start conversation").click()
                    expect(page.locator("#bi-turns")).to_contain_text("Change from the first to last observed period was 15")
                    page.get_by_label("Analytics question").fill("Explain this result")
                    page.get_by_role("button", name="Send follow-up").click()
                    expect(page.locator("#bi-turns li")).to_have_count(2)
                    page.get_by_role("button", name="Load conversations").click()
                    expect(page.locator("#bi-saved option")).to_have_count(2)

                    page.get_by_label("Run label").fill("Browser oracle")
                    page.get_by_label("Relevant references, one per line").fill("handbook.txt")
                    page.get_by_label("Retrieved references in rank order").fill("handbook.txt\nother.txt")
                    page.get_by_role("button", name="Evaluate and save").click()
                    expect(page.locator("#evaluation-report")).to_contain_text('"ndcg_at_k": 1')
                    page.get_by_role("button", name="Load run history").click()
                    expect(page.locator("#evaluation-report")).to_contain_text("Browser oracle")

                    page.get_by_label("Chat request ID").fill(trace_id)
                    page.get_by_role("button", name="Inspect trace").click()
                    expect(page.locator("#traceout")).to_contain_text("evidence_digests")
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            worker.join(timeout=5)


def test_new_workspace_browser(tmp_path, monkeypatch):
    """Real Uvicorn/Chromium user journey, including durable version rollback."""
    docs = tmp_path / "documents"
    docs.mkdir()
    (docs / "handbook.txt").write_text("Returns are accepted within 30 days with a receipt.", encoding="utf-8")
    db = tmp_path / "sales.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE sales(day TEXT, amount INTEGER)")
        c.executemany("INSERT INTO sales VALUES (?, ?)", [("2026-01-01",20),("2026-01-02",35)])
    token = uuid4().hex
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "users": {"demo": {"token_env":"WORKSPACE_TOKEN","sources":["docs","sales"],"admin":True}},
        "sources":{"docs":{"kind":"files","root":str(docs)},"sales":{"kind":"sql","url_env":"WORKSPACE_DB","tables":{"sales":["day","amount"]}}},
        "connector_templates":{"handbook":{"kind":"files","root":str(docs)}}
    }))
    for key,value in {"WORKSPACE_TOKEN":token,"WORKSPACE_DB":f"sqlite:///{db}","RAG_CONFIG":str(path),"RAG_STATE_URL":f"sqlite:///{tmp_path/'state.db'}"}.items():
        monkeypatch.setenv(key,value)
    for key in ("RAG_LLM_URL","RAG_EMBED_URL","RAG_QDRANT_URL","RAG_REDIS_URL","RAG_AGENT_ENABLED","RAG_CORRECT_ENABLED","RAG_VERIFY_ENABLED"):
        monkeypatch.delenv(key,raising=False)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        port=listener.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config("ragcore.app:app",host="127.0.0.1",port=port,log_level="warning"))
        worker=Thread(target=server.run,kwargs={"sockets":[listener]},daemon=True)
        worker.start()
        try:
            deadline=monotonic()+10
            while not server.started and worker.is_alive() and monotonic()<deadline:
                sleep(.05)
            assert server.started
            with sync_playwright() as p:
                executable=os.getenv("RAG_TEST_BROWSER_EXECUTABLE")
                browser=p.chromium.launch(headless=True,**({"executable_path":executable} if executable else {}))
                try:
                    page=browser.new_page(viewport={"width":1440,"height":1000})
                    errors=[]
                    page.on("pageerror",lambda error:errors.append(str(error)))
                    page.goto(f"http://127.0.0.1:{port}/")
                    page.get_by_role("button",name="Connect workspace").click()
                    page.get_by_label("Access token").fill("invalid")
                    page.get_by_role("dialog").get_by_role("button",name="Connect workspace").click()
                    expect(page.locator("#auth-status")).to_contain_text("401")
                    page.get_by_label("Access token").fill(token)
                    page.get_by_role("dialog").get_by_role("button",name="Connect workspace").click()
                    expect(page.get_by_role("button",name="Disconnect")).to_be_visible()
                    page.get_by_label("Question",exact=True).fill("What is the returns policy?")
                    page.get_by_label("Retrieval path").select_option("hybrid")
                    page.get_by_role("button",name="Send query").click()
                    expect(page.locator("#answer")).to_contain_text("30 days")
                    expect(page.get_by_label("Evidence inspector")).to_contain_text("handbook.txt")
                    page.get_by_role("button",name="Verify answer evidence").click()
                    expect(page.get_by_label("Evidence inspector")).to_contain_text("Citations and evidence verified")
                    if os.getenv("RAG_UI_SCREENSHOT"):
                        page.screenshot(path=os.environ["RAG_UI_SCREENSHOT"],full_page=True)
                    page.get_by_role("button",name="Inspect trace",exact=True).click()
                    expect(page.get_by_role("heading",name="Observability")).to_be_visible()
                    expect(page.get_by_text("Full owner-scoped trace")).to_be_visible()
                    expect(page.get_by_role("heading",name="Model usage & cost")).to_be_visible()
                    expect(page.get_by_text("Reported tokens",exact=True)).to_be_visible()
                    page.get_by_role("button",name="Test model connection").click()
                    expect(page.get_by_text("409 · Generation is disabled or the provider is not configured")).to_be_visible()
                    page.get_by_role("link",name="Settings & prompts").click()
                    expect(page.get_by_role("heading",name="Prompt studio")).to_be_visible()
                    page.get_by_label("Editable prompt instructions").fill("Use a concise answer.")
                    page.get_by_label("Response temperature").fill("0.3")
                    page.get_by_label("Version note").fill("Browser version")
                    page.get_by_role("button",name="Save and activate version").click()
                    expect(page.get_by_text("Active v1",exact=True)).to_be_visible()
                    expect(page.get_by_label("Editable prompt instructions")).to_have_value("Use a concise answer.")
                    page.on("dialog",lambda dialog:dialog.accept())
                    page.get_by_role("article").filter(has_text="Version 0").get_by_role("button",name="Restore as new version").click()
                    expect(page.get_by_text("Active v2",exact=True)).to_be_visible()
                    expect(page.get_by_label("Editable prompt instructions")).to_have_value("")
                    page.get_by_role("link",name="Data sources").click()
                    expect(page.get_by_role("heading",name="Data sources")).to_be_visible()
                    page.get_by_role("button",name="Inspect schema").first.click()
                    expect(page.get_by_text("Schema and health",exact=True)).to_be_visible()
                    page.get_by_label("Approved template").select_option("handbook")
                    page.get_by_label("New source ID").fill("extra")
                    page.get_by_role("button",name="Activate connector").click()
                    expect(page.get_by_text("extra activated")).to_be_visible()
                    page.get_by_role("link",name="Analytics & BI").click()
                    page.get_by_label("SQL source",exact=True).select_option("sales")
                    page.get_by_label("Time column").select_option("day")
                    page.get_by_label("Aggregation").select_option("sum")
                    page.get_by_label("Metric column").first.select_option("amount")
                    page.get_by_label("Start date").fill("2026-01-01")
                    page.get_by_label("End date (exclusive)").fill("2026-01-03")
                    page.get_by_role("button",name="Run trend chart").click()
                    expect(page.get_by_text("Chart specification",exact=True)).to_be_visible()
                    page.get_by_label("Analytics question").fill("Sales trend")
                    page.get_by_role("button",name="Start BI conversation").click()
                    expect(page.get_by_text("Conversation record",exact=True)).to_be_visible()
                    page.get_by_role("link",name="Evaluation",exact=True).click()
                    page.get_by_label("Run label").fill("Browser evaluation")
                    page.get_by_label("Relevant references",exact=True).fill("handbook.txt")
                    page.get_by_label("Retrieved references (ranked)").fill("handbook.txt")
                    page.get_by_role("button",name="Evaluate and save").click()
                    expect(page.get_by_text("Saved evaluation",exact=True)).to_be_visible()
                    for link,title in [("Overview","Platform overview"),("Visual search","Visual search"),("Relationships","Relationships & knowledge graph"),("Agent workflows","Agent workflows"),("Governance","Governance & integrity")]:
                        page.get_by_role("link",name=link,exact=True).click()
                        expect(page.get_by_role("heading",name=title,exact=True)).to_be_visible()
                    page.set_viewport_size({"width":390,"height":844})
                    expect(page.get_by_role("button",name="Toggle navigation")).to_be_visible()
                    page.get_by_role("button",name="Toggle navigation").click()
                    page.get_by_role("link",name="Chat",exact=True).click()
                    expect(page.get_by_label("Question",exact=True)).to_be_visible()
                    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                    assert not errors, errors
                    page.get_by_role("button",name="Disconnect").click()
                    expect(page.get_by_role("button",name="Connect workspace")).to_be_visible()
                    expect(page.locator("#answer")).to_have_count(0)
                finally:
                    browser.close()
        finally:
            server.should_exit=True
            worker.join(timeout=5)
