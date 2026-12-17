import { api, setToken, connected, enc } from "./api.js";
import {
  $,
  el,
  button,
  pill,
  notice,
  blank,
  card,
  grid,
  metric,
  head,
  pre,
  details,
  table,
  field,
  input,
  area,
  select,
  check,
  form,
  action,
  bars,
  json,
  lines,
  display,
} from "./ui.js";
import { renderOperations } from "./operations.js";
import { renderSettings } from "./settings.js";

const GROUPS = [
  [
    "Workspace",
    [
      ["chat", "◈", "Chat"],
      ["overview", "▤", "Overview"],
      ["sources", "▦", "Data sources"],
      ["visual", "▧", "Visual search"],
    ],
  ],
  [
    "Intelligence",
    [
      ["graph", "⌘", "Relationships"],
      ["workflow", "⇄", "Agent workflows"],
      ["analytics", "▥", "Analytics & BI"],
      ["evaluation", "✓", "Evaluation"],
    ],
  ],
  [
    "Operate",
    [
      ["observability", "◉", "Observability"],
      ["governance", "◇", "Governance"],
      ["settings", "⚙", "Settings & prompts"],
    ],
  ],
];
const routes = new Map(
  GROUPS.flatMap(([, items]) => items.map(([id, , label]) => [id, label])),
);
let context = {
  catalog: {},
  control: null,
  messages: [],
  selected: null,
  traceId: "",
  mode: "auto",
  limit: 10,
  sources: [],
  question: "",
  plans: "",
  busy: false,
};
let screen = 0,
  toastTimer,
  authEpoch = 0;
const view = $("view");
const toast = (msg) => {
  $("toast").textContent = msg;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").replaceChildren(), 5500);
};
function nav() {
  $("navigation").replaceChildren(
    ...GROUPS.map(([label, items]) =>
      el(
        "div",
        { class: "nav-group" },
        el("span", { class: "nav-label" }, label),
        items.map(([id, icon, title]) =>
          el(
            "a",
            { class: "nav-link", href: "#" + id, "data-route": id },
            el("span", { class: "glyph", "aria-hidden": "true" }, icon),
            title,
          ),
        ),
      ),
    ),
  );
}
function route() {
  const id = location.hash.slice(1);
  return routes.has(id) ? id : "chat";
}
function go(id) {
  if (location.hash === "#" + id) render();
  else location.hash = id;
}
function authDialog() {
  $("auth-status").textContent = "";
  $("auth-dialog").showModal();
  $("access-token").focus();
}
function reset() {
  authEpoch++;
  setToken("");
  context = {
    catalog: {},
    control: null,
    messages: [],
    selected: null,
    traceId: "",
    mode: "auto",
    limit: 10,
    sources: [],
    question: "",
    plans: "",
    busy: false,
  };
  $("tenant-name").textContent = "Workspace";
  $("actor-name").textContent = "Not connected";
  $("connect").textContent = "Connect";
  $("access-token").value = "";
  render();
}
async function health() {
  const node = $("service-status");
  try {
    const response = await fetch("/ready", {
      cache: "no-store",
      signal: AbortSignal.timeout(7000),
    });
    const data = await response.json();
    node.className =
      "status-pill " +
      (data.status === "ready" ? "ready" : response.ok ? "" : "offline");
    node.replaceChildren(
      el("i"),
      data.status === "ready"
        ? "Platform ready"
        : data.status === "degraded"
          ? "Platform degraded"
          : "Platform unavailable",
    );
  } catch {
    node.className = "status-pill offline";
    node.replaceChildren(el("i"), "Platform unavailable");
  }
}
async function loadCatalog() {
  const catalog = await api("/v1/capabilities");
  context.catalog = catalog;
  context.sources = context.sources.filter((n) => n in catalog);
  if (!context.sources.length)
    context.sources = Object.keys(catalog).slice(0, 16);
  return catalog;
}
function showActor() {
  $("tenant-name").textContent = context.control.tenant;
  $("actor-name").textContent =
    context.control.actor +
    " · " +
    (context.control.admin ? "Admin" : "Member");
  $("connect").textContent = "Disconnect";
}
function render() {
  const id = route(),
    current = ++screen;
  $("crumb").textContent = routes.get(id);
  $("sidebar").classList.remove("open");
  $("menu").setAttribute("aria-expanded", "false");
  for (const link of $("navigation").querySelectorAll("[data-route]")) {
    if (link.dataset.route === id) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  view.replaceChildren();
  if (id === "chat") {
    renderChat();
    return;
  }
  if (!connected() || !context.control) {
    view.append(
      head(
        routes.get(id),
        "Connect to the platform to inspect its real-time data.",
      ),
      card(
        "Authentication required",
        blank(
          "Connect your workspace",
          "Authorized data and operations become available after authentication.",
        ),
        button("Connect workspace", authDialog, "primary"),
      ),
    );
    return;
  }
  const host = el("div", { class: "stack" });
  view.append(host);
  const deps = { context, go, toast, loadCatalog, render, api, enc };
  const result =
    id === "settings"
      ? renderSettings(host, deps)
      : renderOperations(id, host, deps);
  Promise.resolve(result).catch((error) => {
    if (current === screen) host.append(notice(error.message, "bad"));
  });
}
function evidencePanel(result) {
  const output = el("aside", {
    class: "inspector",
    "aria-label": "Evidence inspector",
  });
  if (!result) {
    output.append(
      card(
        "Retrieval pipeline",
        ...[
          "Query planning",
          "Source retrieval",
          "Rank fusion",
          "Grounded response",
        ].map((s) =>
          el(
            "div",
            { class: "step" },
            el("i"),
            el("span", {}, s),
            el("span", { class: "spacer" }),
            pill("Waiting"),
          ),
        ),
      ),
      card(
        "Evidence inspector",
        blank(
          "No evidence yet",
          "Submit a question to inspect citations, source records and retrieval diagnostics.",
        ),
      ),
    );
    return output;
  }
  const hits = result.evidence || [];
  output.append(
    card(
      "Retrieval pipeline",
      ...[
        ["Planner", result.planner || "Legacy"],
        ["Retrieval", result.mode || result.retrieval || "Unknown"],
        ["Correction", result.correction || "Not reported"],
        ["Generation", result.generation || result.mode || "Unknown"],
        ["Policy version", result.policy_revision ?? "Not reported"],
      ].map(([name, value]) =>
        el(
          "div",
          { class: "step" },
          el("i"),
          el("span", {}, name),
          el("span", { class: "spacer" }),
          pill(value),
        ),
      ),
      result.partial
        ? notice("Partial response · review diagnostics", "warn")
        : notice("No partial-result diagnostics", "good"),
      result.diagnostics?.length
        ? details("Diagnostics", result.diagnostics)
        : null,
    ),
  );
  const evidence = card(
    "Evidence inspector",
    el(
      "div",
      { class: "row" },
      pill(hits.length + " citations"),
      result.request_id &&
        result.generation &&
        result.generation !== "clarification" &&
        button("Inspect trace", () => {
          context.traceId = result.request_id;
          go("observability");
        }),
    ),
  );
  if (!hits.length)
    evidence.append(
      blank("No matching evidence", "Try a different query or retrieval path."),
    );
  hits.forEach((hit) => {
    const item = el(
      "article",
      { class: "evidence-item", id: "citation-" + hit.id },
      el(
        "div",
        { class: "row" },
        pill(hit.id || "Evidence"),
        pill(hit.modality || "record"),
      ),
      el("h3", {}, hit.source + " / " + hit.ref),
      el("p", {}, hit.text || ""),
      hit.provenance && details("Provenance", hit.provenance),
    );
    if (hit.image_ref) {
      const imageSlot = el("div"),
        load = button("Load image", () =>
          action(load, imageSlot, async () => {
            const blob = await api(
              "/images/" + enc(hit.source) + "?ref=" + enc(hit.image_ref),
              { blob: true },
            );
            if (!blob.type.startsWith("image/"))
              throw new Error("Source did not return an image");
            const url = URL.createObjectURL(blob),
              image = el("img", { src: url, alt: hit.ref });
            image.addEventListener("load", () => URL.revokeObjectURL(url), {
              once: true,
            });
            image.addEventListener("error", () => URL.revokeObjectURL(url), {
              once: true,
            });
            return image;
          }),
        );
      item.append(load, imageSlot);
    }
    evidence.append(item);
  });
  if (
    result.request_id &&
    result.generation &&
    result.generation !== "clarification" &&
    hits.length
  ) {
    const status = el("div"),
      verify = button(
        "Verify answer evidence",
        () =>
          action(verify, status, async () => {
            const payload = {
              request_id: result.request_id,
              answer: result.answer,
              evidence: hits.map(({ id, source, ref, text }) => ({
                id,
                source,
                ref,
                text,
              })),
            };
            const data = await api("/v2/verify/evidence", { body: payload });
            return el(
              "div",
              { class: "stack" },
              notice(
                data.verified
                  ? "Citations and evidence verified"
                  : "Evidence verification rejected",
                data.verified ? "good" : "warn",
              ),
              details("Verification result", data),
            );
          }),
        "primary",
      );
    evidence.append(verify, status);
  }
  output.append(evidence);
  return output;
}
function renderChat() {
  const heading = head(
    "Intelligence chat",
    "Ask across authorized databases, documents and images.",
    button("New chat", () => {
      if (context.busy) {
        toast("Wait for the active request to finish.");
        return;
      }
      context.messages = [];
      context.selected = null;
      context.question = "";
      render();
    }),
  );
  const main = el("section", {
    class: "chat-main",
    "aria-label": "Chat conversation",
  });
  const messages = el("div", { class: "messages", "aria-live": "polite" });
  const isConnected = connected() && context.control;
  const question = area(context.question, {
    id: "question",
    maxlength: 4000,
    placeholder: "Ask anything about your authorized data…",
    rows: 3,
    "aria-label": "Question",
  });
  question.addEventListener("input", () => (context.question = question.value));
  if (!context.messages.length) {
    messages.append(
      el(
        "div",
        { class: "chat-welcome" },
        el("div", { class: "mark", "aria-hidden": "true" }, "MR"),
        el("h2", {}, "Your data, connected."),
        el(
          "p",
          {},
          "Search, analyze, and verify evidence from multiple sources in one workspace.",
        ),
        !isConnected
          ? button("Connect workspace", authDialog, "primary")
          : el(
              "div",
              { class: "suggestions" },
              [
                [
                  "Summarize relevant documents",
                  "Summarize the available documents and cite supporting evidence.",
                  "hybrid",
                ],
                [
                  "Find similar information",
                  "Find semantically similar information about ",
                  "semantic",
                ],
                [
                  "Inspect business records",
                  "Show matching records for ",
                  "direct",
                ],
                [
                  "Discover visual evidence",
                  "Find images related to ",
                  "image",
                ],
              ].map(([title, prompt, mode]) =>
                button(title, () => {
                  context.question = prompt;
                  context.mode = mode;
                  render();
                  $("question").focus();
                }),
              ),
            ),
      ),
    );
  }
  for (const message of context.messages) {
    if (message.role === "user")
      messages.append(
        el(
          "article",
          { class: "message user" },
          el("div", { class: "message-meta" }, "You"),
          el("div", { class: "answer-text" }, message.text),
        ),
      );
    else if (message.error)
      messages.append(
        el("article", { class: "message" }, notice(message.error, "bad")),
      );
    else {
      const res = message.result;
      const copy = button("Copy", async () => {
        try {
          await navigator.clipboard.writeText(res.answer || "");
          toast("Copied answer");
        } catch {
          toast("Clipboard unavailable; select the text to copy.");
        }
      });
      const article = el(
        "article",
        { class: "message" },
        el(
          "div",
          { class: "message-meta" },
          el("span", { class: "accent" }, "◈ MultiModelRAG"),
          pill(res.generation || res.retrieval || "response"),
          el("span", { class: "spacer" }),
          copy,
        ),
        el(
          "div",
          {
            class: "answer-text",
            id: message === context.messages.at(-1) ? "answer" : undefined,
          },
          res.answer || "",
        ),
        res.records?.length
          ? el(
              "div",
              { class: "stack" },
              res.records.map((record) =>
                el(
                  "section",
                  {},
                  el("h3", {}, record.source || "Records"),
                  table(record.rows),
                ),
              ),
            )
          : null,
        res.analytics?.length
          ? el(
              "div",
              { class: "stack" },
              res.analytics.map((record) =>
                el(
                  "section",
                  {},
                  el("h3", {}, record.source || "Trend"),
                  bars(record.rows),
                  table(record.rows),
                ),
              ),
            )
          : null,
        el(
          "div",
          { class: "row" },
          button("Inspect " + (res.evidence?.length || 0) + " evidence", () => {
            context.selected = res;
            render();
            document
              .querySelector(".inspector")
              ?.scrollIntoView({ block: "nearest" });
          }),
          res.partial ? pill("Partial", "warn") : null,
        ),
      );
      messages.append(article);
    }
  }
  if (context.busy)
    messages.append(
      el(
        "div",
        { class: "message progress", role: "status" },
        el("span", { class: "spinner", "aria-hidden": "true" }),
        " Retrieving and ranking evidence…",
      ),
    );
  const mode = select(
    [
      ["auto", "Automatic routing"],
      ["direct", "Direct · SQL / text"],
      ["semantic", "Semantic vectors"],
      ["keyword", "Keyword / legacy"],
      ["image", "Image retrieval"],
      ["trend", "Analytical trend"],
      ["hybrid", "Hybrid retrieval"],
    ],
    context.mode,
    { id: "mode" },
  );
  mode.addEventListener("change", () => {
    context.mode = mode.value;
  });
  const limit = input(context.limit, {
    type: "number",
    min: 1,
    max: 30,
    id: "limit",
  });
  limit.addEventListener("change", () => (context.limit = Number(limit.value)));
  const choices = el(
    "div",
    { class: "source-choices" },
    Object.keys(context.catalog).map((name) => {
      const c = check(name, context.sources.includes(name));
      c.control.addEventListener("change", () => {
        context.sources = c.control.checked
          ? [...context.sources, name]
          : context.sources.filter((x) => x !== name);
      });
      return c.node;
    }),
  );
  const plans = area(context.plans, {
    class: "code",
    rows: 3,
    "aria-label": "Structured plans JSON",
    placeholder: '{"direct": {}, "trend": {}}',
  });
  plans.addEventListener("input", () => (context.plans = plans.value));
  const status = el("p", {
    class: "form-status",
    role: "status",
    id: "chat-status",
  });
  const send = button(
    "Send query",
    async () => {
      if (!isConnected) {
        authDialog();
        return;
      }
      if (context.busy) return;
      const q = question.value.trim(),
        cap = mode.value === "keyword" ? 20 : 30,
        n = Number(limit.value);
      if (
        q.length < 2 ||
        q.length > 4000 ||
        !Number.isInteger(n) ||
        n < 1 ||
        n > cap ||
        context.sources.length < 1 ||
        context.sources.length > 16
      ) {
        status.textContent =
          "Enter a question, select 1–16 sources, and use an evidence limit of 1–" +
          cap +
          ".";
        return;
      }
      let typed = {};
      try {
        if (plans.value.trim()) {
          typed = json(plans.value);
          if (
            !typed ||
            Array.isArray(typed) ||
            Object.keys(typed).some((k) => !["direct", "trend"].includes(k))
          )
            throw new Error("Use only direct and trend plan maps.");
          if (mode.value === "keyword")
            throw new Error("Keyword mode does not support structured plans.");
        }
      } catch (error) {
        status.textContent = error.message;
        return;
      }
      const active = context;
      context.messages.push({ role: "user", text: q });
      context.messages = context.messages.slice(-30);
      context.question = "";
      context.busy = true;
      render();
      try {
        const body = { question: q, sources: [...active.sources], limit: n };
        const res = await api(mode.value === "keyword" ? "/chat" : "/v1/chat", {
          body:
            mode.value === "keyword"
              ? body
              : { ...body, ...typed, mode: mode.value },
        });
        if (context !== active) return;
        active.messages.push({ role: "assistant", result: res });
        active.selected = res;
        active.traceId = res.request_id || "";
      } catch (error) {
        if (context === active)
          active.messages.push({ role: "assistant", error: error.message });
      } finally {
        if (context === active) {
          active.busy = false;
          if (route() === "chat") render();
        }
      }
    },
    "primary",
  );
  send.disabled = context.busy;
  question.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      send.click();
    }
  });
  const options = el(
    "details",
    {},
    el("summary", {}, "Sources and advanced query plan"),
    choices,
    field(
      "Structured plans JSON",
      plans,
      "Optional read-only direct/trend plans keyed by source; never raw SQL.",
    ),
  );
  if (!isConnected)
    options.append(notice("Connect to discover authorized sources."));
  const composer = el(
    "section",
    { class: "composer", "aria-label": "Query composer" },
    field("Question", question),
    el(
      "div",
      { class: "controls" },
      field("Retrieval path", mode),
      field("Evidence limit", limit),
      send,
    ),
    options,
    status,
    el(
      "div",
      { class: "row small muted" },
      el("span", {}, context.sources.length + " selected sources"),
      el("span", { class: "spacer" }),
      "Ctrl / ⌘ + Enter",
    ),
  );
  main.append(messages, composer);
  view.append(
    heading,
    el("div", { class: "chat-layout" }, main, evidencePanel(context.selected)),
  );
}
nav();
$("connect").addEventListener("click", () =>
  connected() ? reset() : authDialog(),
);
$("close-auth").addEventListener("click", () => {
  authEpoch++;
  if (!context.control) setToken("");
  $("auth-dialog").close();
});
$("auth-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const token = $("access-token").value.trim(),
    epoch = ++authEpoch,
    btn = event.currentTarget.querySelector("[type=submit]");
  btn.disabled = true;
  $("auth-status").textContent = "Authenticating…";
  setToken(token);
  try {
    const [control, catalog] = await Promise.all([
      api("/v3/control"),
      api("/v1/capabilities"),
    ]);
    if (epoch !== authEpoch) return;
    context.control = control;
    context.catalog = catalog;
    context.sources = Object.keys(catalog).slice(0, 16);
    context.mode = control.policy.settings.default_mode;
    context.limit = control.policy.settings.default_evidence_limit;
    showActor();
    $("auth-dialog").close();
    $("access-token").value = "";
    toast("Connected to " + control.tenant);
    render();
    health();
  } catch (error) {
    if (epoch === authEpoch) {
      setToken("");
      $("auth-status").textContent = error.message;
    }
  } finally {
    btn.disabled = false;
  }
});
$("auth-dialog").addEventListener("cancel", () => {
  authEpoch++;
  if (!context.control) setToken("");
});
$("menu").addEventListener("click", () => {
  const open = $("sidebar").classList.toggle("open");
  $("menu").setAttribute("aria-expanded", String(open));
});
$("theme").addEventListener("click", () => {
  const next =
    document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try {
    localStorage.setItem("rag-appearance", next);
  } catch {}
});
try {
  if (localStorage.getItem("rag-appearance") === "light")
    document.documentElement.dataset.theme = "light";
} catch {}
window.addEventListener("hashchange", render);
render();
health();
setInterval(health, 30000);
