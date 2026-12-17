import {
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

const names = (ctx) => Object.keys(ctx.catalog);
const sqlNames = (ctx) =>
  names(ctx).filter((name) => ctx.catalog[name].kind === "sql");
const files = (ctx) =>
  names(ctx).filter((name) => ctx.catalog[name].kind === "files");
const sourcePicker = (ctx, subset = names(ctx)) => select(subset);
const resultSlot = () => el("div", { class: "stack", "aria-live": "polite" });
const makeAction = (title, output, fn, style = "primary") => {
  const b = button(title, () => action(b, output, fn), style);
  return b;
};
function serviceLabel(key) {
  return key.replaceAll("_", " ");
}
function timestamp(value) {
  return value ? new Date(value * 1000).toLocaleString() : "—";
}
function showResult(data) {
  if (data.rows)
    return el(
      "div",
      { class: "stack" },
      table(data.rows),
      details("Result metadata", data),
    );
  if (data.points)
    return el(
      "div",
      { class: "stack" },
      bars(data.points),
      table(data.points),
      details("Chart specification", data),
    );
  return pre(data);
}
function typedTrend(ctx) {
  const source = sourcePicker(ctx, sqlNames(ctx)),
    tab = select([]),
    time = select([]),
    op = select(["count", "sum", "avg", "min", "max"]),
    column = select([]),
    grain = select(["day", "week", "month"]);
  const start = input("", { type: "date" }),
    end = input("", { type: "date" }),
    filters = area("[]", { class: "code", rows: 2 });
  function fillColumns() {
    const fields = ctx.catalog[source.value]?.tables?.[tab.value] || [];
    time.replaceChildren(...fields.map((n) => el("option", { value: n }, n)));
    column.replaceChildren(...fields.map((n) => el("option", { value: n }, n)));
  }
  function fillTables() {
    tab.replaceChildren(
      ...Object.keys(ctx.catalog[source.value]?.tables || {}).map((n) =>
        el("option", { value: n }, n),
      ),
    );
    fillColumns();
  }
  source.addEventListener("change", fillTables);
  tab.addEventListener("change", fillColumns);
  fillTables();
  return {
    source,
    node: form(
      field("SQL source", source),
      grid([field("Table", tab), field("Time column", time)]),
      grid(
        [
          field("Aggregation", op),
          field("Metric column", column),
          field("Time grain", grain),
        ],
        "three",
      ),
      grid([field("Start date", start), field("End date (exclusive)", end)]),
      field("Typed filters JSON", filters),
    ),
    value: () => {
      if (
        !source.value ||
        !tab.value ||
        !time.value ||
        !start.value ||
        !end.value
      )
        throw new Error("Choose a source, table, time column and both dates.");
      return {
        source: source.value,
        plan: {
          table: tab.value,
          time_column: time.value,
          operation: op.value,
          metric: op.value === "count" ? null : column.value,
          grain: grain.value,
          start: start.value,
          end: end.value,
          filters: json(filters.value),
        },
      };
    },
  };
}
async function overview(host, { context, api, go, loadCatalog }) {
  host.append(
    head(
      "Platform overview",
      "Inspect real source availability, configured services and recent activity.",
      button("Refresh", () => {
        host.replaceChildren();
        overview(host, { context, api, go, loadCatalog }).catch((e) =>
          host.append(notice(e.message, "bad")),
        );
      }),
    ),
  );
  const info = await api("/v3/control");
  context.control = info;
  const catalog = await loadCatalog(),
    sourceList = Object.entries(catalog);
  const counts = grid(
    [
      metric(
        "Authorized sources",
        sourceList.length,
        "Visible to this account",
      ),
      metric(
        "Indexed sources",
        sourceList.filter(([, s]) => s.semantic_index?.indexed).length,
        "Current published generations",
      ),
      metric(
        "Indexed items",
        sourceList.reduce((n, [, s]) => n + (s.semantic_index?.items || 0), 0),
        "Across authorized text indexes",
      ),
      metric(
        "Runtime version",
        "v" + info.revision,
        "Active tenant configuration",
      ),
    ],
    "four",
  );
  const auditSlot = resultSlot(),
    jobSlot = resultSlot();
  host.append(
    counts,
    grid([
      card(
        "Service configuration",
        ...Object.entries(info.services).map(([k, v]) =>
          el(
            "div",
            { class: "row" },
            el("span", { class: "muted" }, serviceLabel(k)),
            el("span", { class: "spacer" }),
            pill(
              typeof v === "boolean"
                ? v
                  ? "Configured"
                  : "Not configured"
                : v || "Not set",
              v === true ? "good" : "",
            ),
          ),
        ),
      ),
      card(
        "Source inventory",
        sourceList.length
          ? table(
              sourceList.map(([name, s]) => ({
                source: name,
                kind: s.kind,
                indexed: s.semantic_index?.indexed ?? false,
                items: s.semantic_index?.items ?? 0,
              })),
            )
          : blank("No sources", "Activate an approved connector template."),
        button("Manage sources", () => go("sources")),
      ),
    ]),
    grid([
      card(
        "Recent requests",
        auditSlot,
        button("Open observability", () => go("observability")),
      ),
      card(
        "Recent ingestion jobs",
        jobSlot,
        button("Manage ingestion", () => go("sources")),
      ),
    ]),
  );
  try {
    const { events } = await api("/v2/audit?limit=20");
    auditSlot.replaceChildren(
      table(
        events.map((e) => ({
          route: e.route,
          status: e.status,
          ms: e.elapsed_ms,
          at: timestamp(e.at),
        })),
      ),
    );
  } catch (e) {
    auditSlot.replaceChildren(notice(e.message, "warn"));
  }
  try {
    const { jobs } = await api("/v2/ingestion/jobs?limit=10");
    jobSlot.replaceChildren(
      table(
        jobs.map((j) => ({
          source: j.source,
          state: j.state,
          attempts: j.attempts,
        })),
      ),
    );
  } catch (e) {
    jobSlot.replaceChildren(notice(e.message, "warn"));
  }
}
async function sources(host, deps) {
  const { context, api, enc, loadCatalog, toast } = deps;
  host.append(
    head(
      "Data sources",
      "Discover schemas, manage approved connectors, and publish or refresh indexes.",
    ),
  );
  const catalogue = el("div", { class: "grid three" }),
    jobs = resultSlot(),
    catalogStatus = resultSlot();
  const refresh = button("Refresh catalog", () =>
    action(refresh, catalogStatus, async () => {
      await loadCatalog();
      paint();
      return notice("Catalog refreshed", "good");
    }),
  );
  function paint() {
    catalogue.replaceChildren();
    for (const [name, source] of Object.entries(context.catalog)) {
      const report = resultSlot(),
        isAdmin = context.control.admin;
      const info = el(
        "div",
        { class: "source-identity" },
        el(
          "span",
          { class: "source-icon", "aria-hidden": "true" },
          source.kind === "sql" ? "▦" : source.kind === "files" ? "▧" : "⇄",
        ),
        el(
          "div",
          {},
          el("h3", {}, name),
          el("small", { class: "muted" }, source.kind),
        ),
      );
      const semantic = source.semantic_index || {};
      const inspect = makeAction(
        "Inspect schema",
        report,
        async () => {
          const data = await api("/v2/intelligence/" + enc(name));
          return el(
            "div",
            { class: "stack" },
            pill(data.status, data.status === "ok" ? "good" : "warn"),
            data.schema_changed === true
              ? notice("Schema drift detected", "warn")
              : null,
            details("Schema and health", data),
          );
        },
        "secondary",
      );
      const index = makeAction("Refresh index", report, async () => {
        const data = await api("/v1/index/" + enc(name), { body: {} });
        await loadCatalog();
        semanticLabel.textContent = context.catalog[name].semantic_index.indexed
          ? "Indexed"
          : "Not indexed";
        return pre(data);
      });
      const queue = makeAction(
        "Queue refresh",
        report,
        async () =>
          pre(
            await api("/v2/ingestion/" + enc(name), {
              body: {},
              headers: { "Idempotency-Key": crypto.randomUUID() },
            }),
          ),
        "secondary",
      );
      const clear = makeAction(
        "Clear index",
        report,
        async () => {
          if (!window.confirm("Clear the active index for " + name + "?"))
            return notice("Cancelled");
          const data = await api("/v1/index/" + enc(name), {
            method: "DELETE",
          });
          await loadCatalog();
          semanticLabel.textContent = "Not indexed";
          return pre(data);
        },
        "danger",
      );
      const semanticLabel = pill(
        semantic.indexed ? "Indexed" : "Not indexed",
        semantic.indexed ? "good" : "",
      );
      index.disabled = !isAdmin;
      queue.disabled = !isAdmin || !context.control.services.worker_queue;
      clear.disabled = !isAdmin || !semantic.indexed;
      const item = el(
        "section",
        { class: "card source-card" },
        info,
        el(
          "div",
          { class: "row" },
          semanticLabel,
          pill((semantic.items || 0) + " items"),
        ),
        el(
          "small",
          { class: "muted" },
          (source.capabilities || []).join(" · "),
        ),
        el("div", { class: "row" }, inspect, index, queue, clear),
        report,
      );
      if (source.kind === "sql") {
        const t = select(Object.keys(source.tables || {})),
          profile = makeAction(
            "Profile table",
            report,
            async () =>
              pre(await api("/v2/profile/" + enc(name) + "/" + enc(t.value))),
            "secondary",
          );
        item.append(field("Profile table", t), profile);
      }
      catalogue.append(item);
    }
    if (!Object.keys(context.catalog).length)
      catalogue.append(
        blank("No sources", "Use an approved connector template."),
      );
  }
  paint();
  const template = select([]),
    sourceId = input("", {
      placeholder: "inventory-archive",
      maxlength: 64,
      pattern: "[a-zA-Z0-9_-]+",
    }),
    activateResult = resultSlot();
  const activate = makeAction(
    "Activate connector",
    activateResult,
    async () => {
      if (!template.value || !sourceId.value)
        throw new Error("Choose a template and enter a unique source ID.");
      const data = await api("/v2/studio/activate", {
        body: { template: template.value, source: sourceId.value },
      });
      await loadCatalog();
      paint();
      return notice(data.source + " activated", "good");
    },
  );
  activate.disabled = !context.control.admin;
  const reload = makeAction(
    "Reload operator configuration",
    activateResult,
    async () => {
      const data = await api("/admin/reload", { body: {} });
      await loadCatalog();
      paint();
      return pre(data);
    },
    "secondary",
  );
  reload.disabled = !context.control.admin;
  const activation = card(
    "Connector Studio",
    notice(
      "Templates are pre-approved by the operator. Endpoints, credentials, file roots and source grants are not entered here.",
    ),
    form(
      field("Approved template", template),
      field("New source ID", sourceId),
      el("div", { class: "row" }, activate, reload),
      activateResult,
    ),
  );
  const list = makeAction(
    "Refresh jobs",
    jobs,
    async () => {
      const data = await api("/v2/ingestion/jobs?limit=100");
      return table(
        data.jobs.map((j) => ({
          ...j,
          created_at: timestamp(j.created_at),
          updated_at: timestamp(j.updated_at),
        })),
      );
    },
    "secondary",
  );
  const jobId = input("", { placeholder: "Job ID" }),
    lookup = makeAction(
      "Inspect job",
      jobs,
      async () => pre(await api("/v2/ingestion/jobs/" + enc(jobId.value))),
      "secondary",
    );
  host.append(
    el("div", { class: "row" }, refresh, catalogStatus),
    catalogue,
    grid([
      activation,
      card(
        "Ingestion operations",
        el("div", { class: "row" }, list),
        field("Job ID", jobId),
        lookup,
        jobs,
      ),
    ]),
  );
  if (context.control.admin)
    try {
      const templates = await api("/v2/studio/templates");
      template.replaceChildren(
        ...Object.keys(templates).map((k) =>
          el("option", { value: k }, k + " · " + templates[k].kind),
        ),
      );
      if (!template.options.length)
        activateResult.append(notice("No approved templates configured."));
    } catch (e) {
      activateResult.replaceChildren(notice(e.message, "bad"));
    }
  else
    activateResult.append(
      notice("Only administrators may activate connectors."),
    );
}
async function visual(host, { context, api, enc }) {
  host.append(
    head(
      "Visual search",
      "Search actual image embeddings by text or an existing source image reference.",
    ),
  );
  const source = sourcePicker(context, files(context)),
    query = input("", { placeholder: "e.g. red machinery" }),
    ref = input("", { placeholder: "e.g. assets/product.jpg" }),
    limit = input(10, { type: "number", min: 1, max: 30 }),
    out = resultSlot();
  const search = makeAction("Search visual evidence", out, async () => {
    if (
      !source.value ||
      Boolean(query.value.trim()) === Boolean(ref.value.trim())
    )
      throw new Error(
        "Choose a file source and provide exactly one text query or image reference.",
      );
    const data = await api("/v2/visual", {
      body: {
        source: source.value,
        query: query.value.trim() || null,
        reference: ref.value.trim() || null,
        limit: Number(limit.value),
      },
    });
    const items = el("div", { class: "grid three" });
    for (const hit of data.evidence || []) {
      const slot = resultSlot(),
        imgRef = hit.image_ref || hit.ref,
        hitSource = hit.source;
      const load = makeAction(
        "View image",
        slot,
        async () => {
          const blob = await api(
            "/images/" + enc(hitSource) + "?ref=" + enc(imgRef),
            { blob: true },
          );
          if (!blob.type.startsWith("image/")) throw new Error("Not an image.");
          const url = URL.createObjectURL(blob);
          const image = el("img", { src: url, alt: imgRef });
          for (const event of ["load", "error"])
            image.addEventListener(event, () => URL.revokeObjectURL(url), {
              once: true,
            });
          return image;
        },
        "secondary",
      );
      items.append(
        el(
          "article",
          { class: "evidence-item" },
          pill("Score " + Number(hit.score || 0).toFixed(3)),
          el("h3", {}, imgRef),
          el("p", {}, hit.text || ""),
          load,
          slot,
        ),
      );
    }
    return el(
      "div",
      { class: "stack" },
      (data.evidence || []).length
        ? items
        : blank(
            "No visual matches",
            "Choose another query or check source permissions.",
          ),
      details("Visual retrieval result", data),
    );
  });
  const publish = makeAction(
    "Publish visual index",
    out,
    async () =>
      pre(await api("/v2/visual/index/" + enc(source.value), { body: {} })),
    "secondary",
  );
  publish.disabled =
    !context.control.admin || !context.control.services.persistent_vectors;
  host.append(
    card(
      "Visual retrieval",
      form(
        field("File source", source),
        field("Text query", query),
        field("Or image reference", ref),
        field("Result limit", limit),
        el("div", { class: "row" }, search, publish),
      ),
    ),
    card("Visual evidence", out),
  );
}
async function graph(host, { context, api }) {
  host.append(
    head(
      "Relationships & knowledge graph",
      "Explore authorized schema relationships and observed matching keys.",
    ),
  );
  const out = resultSlot(),
    snapshot = resultSlot(),
    pathOut = resultSlot(),
    pick = select(names(context), null, { multiple: true, size: 4 });
  for (const option of pick.options) option.selected = true;
  const chosen = () => [...pick.selectedOptions].map((o) => o.value);
  const endpointPairs = sqlNames(context).flatMap((s) =>
    Object.keys(context.catalog[s].tables || {}).map((t) => [
      JSON.stringify([s, t]),
      s + " / " + t,
    ]),
  );
  const a = select(endpointPairs),
    b = select(endpointPairs, endpointPairs.at(-1)?.[0]);
  const load = makeAction("Load schema graph", out, async () => {
    const data = await api("/v2/graph");
    return el(
      "div",
      { class: "stack" },
      el(
        "div",
        { class: "row" },
        pill(data.nodes.length + " tables"),
        pill(data.edges.length + " relationships"),
      ),
      ...data.edges.map((e) =>
        el(
          "div",
          { class: "edge" },
          el(
            "div",
            { class: "node" },
            e.left.source + " / " + e.left.table + "." + e.left.column,
          ),
          el("span", { class: "accent" }, "⇄"),
          el(
            "div",
            { class: "node" },
            e.right.source + " / " + e.right.table + "." + e.right.column,
          ),
        ),
      ),
      !data.edges.length
        ? blank(
            "No approved relationships",
            "Configure database foreign keys or approved cross-source mappings.",
          )
        : null,
      details("Nodes and relationship IDs", data),
    );
  });
  const path = makeAction("Find relationship path", pathOut, async () => {
    if (!a.value || !b.value) throw new Error("Select both table endpoints.");
    const [ls, lt] = json(a.value),
      [rs, rt] = json(b.value);
    return pre(
      await api(
        "/v2/graph/path?" +
          new URLSearchParams({
            left_source: ls,
            left_table: lt,
            right_source: rs,
            right_table: rt,
          }),
      ),
    );
  });
  const snapshotView = (data) =>
    el(
      "div",
      { class: "stack" },
      grid([
        metric("Observed nodes", data.nodes?.length ?? 0, "Bounded graph"),
        metric(
          "Observed edges",
          data.edges?.length ?? 0,
          data.bounded ? "Snapshot bounded" : "Within bounds",
        ),
      ]),
      table((data.edges || []).slice(0, 200)),
      details("Graph details", data),
    );
  const refresh = makeAction("Refresh observed graph", snapshot, async () =>
    snapshotView(
      await api("/v2/knowledge-graph/refresh", { body: { sources: chosen() } }),
    ),
  );
  refresh.disabled = !context.control.admin;
  const read = makeAction(
    "Load saved graph",
    snapshot,
    async () =>
      snapshotView(
        await api(
          "/v2/knowledge-graph?" +
            new URLSearchParams(chosen().map((s) => ["sources", s])),
        ),
      ),
    "secondary",
  );
  host.append(
    card("Schema graph", load, out),
    grid([
      card(
        "Path finder",
        form(field("From table", a), field("To table", b), path, pathOut),
      ),
      card(
        "Observed-key graph",
        form(
          field(
            "Selected sources",
            pick,
            "Select up to 16 authorized sources.",
          ),
          el("div", { class: "row" }, refresh, read),
          snapshot,
        ),
      ),
    ]),
  );
  load.click();
}
async function workflow(host, { context, api }) {
  host.append(
    head(
      "Agent workflows",
      "Run approved multi-source workflows with typed, read-only plans or model-generated planning.",
    ),
  );
  const question = area("", {
      rows: 3,
      placeholder: "Compare related records across approved sources",
    }),
    source = select(names(context), null, { multiple: true, size: 4 }),
    agentResult = resultSlot();
  const agent = makeAction("Run agentic workflow", agentResult, async () => {
    const selected = [...source.selectedOptions].map((x) => x.value);
    if (!selected.length) throw new Error("Select one or more sources.");
    const data = await api("/v2/agent", {
      body: { question: question.value, sources: selected },
    });
    return el(
      "div",
      { class: "stack" },
      notice(data.answer || "Workflow returned records"),
      table(data.rows),
      details("Execution and plan", data),
    );
  });
  const first = sqlNames(context)[0],
    tableName = Object.keys(context.catalog[first]?.tables || {})[0];
  const planned = area(
      JSON.stringify(
        {
          steps:
            first && tableName
              ? [
                  {
                    id: "read1",
                    kind: "read",
                    source: first,
                    plan: { table: tableName, limit: 20 },
                  },
                ]
              : [],
          output: "read1",
        },
        null,
        2,
      ),
      { class: "code", rows: 12 },
    ),
    planResult = resultSlot();
  const run = makeAction("Execute typed workflow", planResult, async () =>
    showResult(await api("/v2/workflow", { body: json(planned.value) })),
  );
  const inspect = makeAction(
    "Load approved relationship IDs",
    planResult,
    async () => pre(await api("/v2/graph")),
    "secondary",
  );
  host.append(
    grid([
      card(
        "Agent planning",
        form(
          field("Question", question),
          field("Authorized sources", source),
          agent,
          agentResult,
        ),
      ),
      card(
        "Workflow builder",
        form(
          field(
            "Typed workflow JSON",
            planned,
            "Read, trend and join steps only; maximum eight steps.",
          ),
          el("div", { class: "row" }, run, inspect),
          planResult,
        ),
      ),
    ]),
  );
}
async function analytics(host, { context, api }) {
  host.append(
    head(
      "Analytics & BI",
      "Explore structured aggregates, exact trends, descriptive statistics and durable BI follow-ups.",
    ),
  );
  const trend = typedTrend(context),
    chartOut = resultSlot(),
    chart = makeAction("Run trend chart", chartOut, async () =>
      showResult(await api("/v2/chart", { body: trend.value() })),
    );
  const stats = makeAction(
    "Calculate statistics",
    chartOut,
    async () => pre(await api("/v2/statistics", { body: trend.value() })),
    "secondary",
  );
  const aggregateSource = sourcePicker(context, sqlNames(context)),
    aggTable = select([]),
    aggCol = select([]),
    aggGroup = select([]),
    op = select(["count", "sum", "avg", "min", "max"]),
    aggOut = resultSlot();
  function columns() {
    const fields =
      context.catalog[aggregateSource.value]?.tables?.[aggTable.value] || [];
    aggCol.replaceChildren(...fields.map((x) => el("option", { value: x }, x)));
    aggGroup.replaceChildren(
      el("option", { value: "" }, "None"),
      ...fields.map((x) => el("option", { value: x }, x)),
    );
  }
  function tables() {
    aggTable.replaceChildren(
      ...Object.keys(context.catalog[aggregateSource.value]?.tables || {}).map(
        (x) => el("option", { value: x }, x),
      ),
    );
    columns();
  }
  aggregateSource.addEventListener("change", tables);
  aggTable.addEventListener("change", columns);
  tables();
  const aggregate = makeAction("Run aggregation", aggOut, async () =>
    showResult(
      await api("/analytics", {
        body: {
          source: aggregateSource.value,
          table: aggTable.value,
          operation: op.value,
          column: op.value === "count" ? null : aggCol.value,
          group_by: aggGroup.value || null,
        },
      }),
    ),
  );
  const biOut = resultSlot(),
    saved = select([]),
    question = area("", {
      rows: 2,
      placeholder: "What happened during this period?",
    }),
    turn = select(["explain", "refresh", "query"]),
    current = el("span", { class: "muted" }, "No active conversation");
  let id = null;
  function conversationView(data) {
    id = data.id || id;
    current.textContent = id || "No active conversation";
    const payload = data.payload || data;
    return el(
      "div",
      { class: "stack" },
      ...(payload.turns || []).map((t) =>
        el(
          "div",
          { class: "message" },
          el("h3", {}, t.question),
          el("p", {}, t.answer),
        ),
      ),
      payload.result?.chart ? bars(payload.result.chart.points) : null,
      details("Conversation record", data),
    );
  }
  const start = makeAction("Start BI conversation", biOut, async () =>
    conversationView(
      await api("/v2/bi/conversations", {
        body: { ...trend.value(), question: question.value },
      }),
    ),
  );
  const follow = makeAction(
    "Send follow-up",
    biOut,
    async () => {
      if (!id) throw new Error("Start or load a conversation.");
      return conversationView(
        await api("/v2/bi/conversations/" + encodeURIComponent(id) + "/turns", {
          body: {
            question: question.value,
            action: turn.value,
            ...(turn.value === "query" ? { plan: trend.value().plan } : {}),
          },
        }),
      );
    },
    "secondary",
  );
  const load = makeAction(
    "List conversations",
    biOut,
    async () => {
      const data = await api("/v2/bi/conversations");
      saved.replaceChildren(
        ...data.conversations.map((c) =>
          el("option", { value: c.id }, c.question),
        ),
      );
      return notice(data.conversations.length + " saved conversations");
    },
    "secondary",
  );
  const open = makeAction(
    "Open conversation",
    biOut,
    async () =>
      conversationView(
        await api("/v2/bi/conversations/" + encodeURIComponent(saved.value)),
      ),
    "secondary",
  );
  host.append(
    grid([
      card(
        "Trend & statistics",
        trend.node,
        el("div", { class: "row" }, chart, stats),
        chartOut,
      ),
      card(
        "Structured aggregation",
        form(
          field("Source", aggregateSource),
          field("Table", aggTable),
          field("Operation", op),
          field("Metric column", aggCol),
          field("Group by", aggGroup),
          aggregate,
          aggOut,
        ),
      ),
    ]),
    card(
      "Conversational BI",
      notice(
        "Uses the typed trend plan above. A query follow-up can reuse a newly edited plan.",
      ),
      form(
        field("Analytics question", question),
        field("Follow-up action", turn),
        el("div", { class: "row" }, start, follow),
        current,
        el("div", { class: "row" }, load, open),
        field("Saved conversations", saved),
        biOut,
      ),
    ),
  );
}
async function evaluation(host, { api, context }) {
  host.append(
    head(
      "Retrieval evaluation",
      "Measure precision, recall, reciprocal rank and nDCG from explicit relevance judgments.",
    ),
  );
  const label = input("", {
      maxlength: 128,
      placeholder: "Evaluation run name",
    }),
    expected = area("", {
      rows: 5,
      placeholder: "One relevant source reference per line",
    }),
    actual = area("", {
      rows: 5,
      placeholder: "Retrieved references in ranked order",
    }),
    k = input(10, { type: "number", min: 1, max: 1000 }),
    answerExpected = area("", { rows: 3 }),
    answerActual = area("", { rows: 3 }),
    out = resultSlot();
  const metricsDisplay = (m) =>
    grid(
      Object.entries(m).map(([key, value]) =>
        metric(
          serviceLabel(key),
          typeof value === "number" ? Number(value.toFixed(3)) : display(value),
          "Measured against supplied judgments",
        ),
      ),
      "three",
    );
  const payload = () => ({
    expected: lines(expected.value),
    actual: lines(actual.value),
    k: Number(k.value),
  });
  const calculate = makeAction("Calculate metrics", out, async () =>
    metricsDisplay(await api("/v2/evaluate", { body: payload() })),
  );
  const save = makeAction(
    "Evaluate and save",
    out,
    async () => {
      const data = await api("/v2/evaluation/runs", {
        body: {
          ...payload(),
          label: label.value,
          expected_answer: answerExpected.value || null,
          actual_answer: answerActual.value || null,
        },
      });
      return el(
        "div",
        { class: "stack" },
        metricsDisplay(data.metrics),
        details("Saved evaluation", data),
      );
    },
    "secondary",
  );
  save.disabled = !context.control.durable;
  const history = resultSlot(),
    load = makeAction(
      "Load saved evaluations",
      history,
      async () => {
        const data = await api("/v2/evaluation/runs");
        return el(
          "div",
          { class: "stack" },
          ...data.runs.map((r) =>
            el(
              "div",
              { class: "version" },
              el("strong", {}, r.label),
              el("small", { class: "muted" }, timestamp(r.updated_at)),
              metricsDisplay(r.metrics),
              details("Run record", r),
            ),
          ),
          !data.runs.length
            ? blank("No runs", "Save an evaluation first.")
            : null,
        );
      },
      "secondary",
    );
  host.append(
    card(
      "Evaluation dataset",
      form(
        field("Run label", label),
        grid([
          field("Relevant references", expected),
          field("Retrieved references (ranked)", actual),
        ]),
        field("Top K", k),
        grid([
          field("Expected answer (optional)", answerExpected),
          field("Actual answer (optional)", answerActual),
        ]),
        el("div", { class: "row" }, calculate, save),
        out,
      ),
    ),
    card("Evaluation history", load, history),
  );
}
async function observability(host, { context, api, enc }) {
  host.append(
    head(
      "Observability",
      "Inspect request latency, status, trace diagnostics and infrastructure readiness.",
    ),
  );
  const audit = resultSlot(),
    trace = resultSlot(),
    id = input(context.traceId || "", {
      placeholder: "32-character request ID",
    }),
    limit = input(50, { type: "number", min: 1, max: 200 }),
    statusFilter = select([
      ["all", "All statuses"],
      ["2", "2xx Success"],
      ["4", "4xx Client errors"],
      ["5", "5xx Server errors"],
    ]),
    eventSummary = el("div", { class: "stack" });
  let events = [];
  function filter() {
    const selected = events.filter(
      (e) =>
        statusFilter.value === "all" ||
        String(e.status).startsWith(statusFilter.value),
    );
    audit.replaceChildren(
      table(
        selected.map((e) => ({
          request_id: e.request_id,
          route: e.route,
          status: e.status,
          latency_ms: e.elapsed_ms,
          actor: e.actor,
          at: timestamp(e.at),
        })),
      ),
    );
    if (selected.length) {
      const picker = select(
        selected.map((e) => [
          e.request_id,
          e.route + " · " + e.request_id.slice(0, 8),
        ]),
      );
      audit.append(
        el(
          "div",
          { class: "row" },
          field("Select request to inspect", picker),
          button("Open selected trace", () => {
            id.value = picker.value;
            inspect.click();
          }),
        ),
      );
    }
  }
  statusFilter.addEventListener("change", filter);
  const load = makeAction("Load audit activity", eventSummary, async () => {
    const data = await api("/v2/audit?limit=" + enc(limit.value));
    events = data.events;
    filter();
    const ms = events
      .map((e) => e.elapsed_ms)
      .filter(Number.isFinite)
      .sort((a, b) => a - b);
    const p95 = ms.length
      ? ms[Math.ceil(ms.length * 0.95) - 1].toFixed(1) + " ms"
      : "—";
    return grid(
      [
        metric("Requests sampled", events.length, "Recent audit records"),
        metric("P95 latency", p95, "Within this sample"),
        metric(
          "Error responses",
          events.filter((e) => e.status >= 400).length,
          "HTTP 4xx and 5xx",
        ),
      ],
      "three",
    );
  });
  const inspect = makeAction("Inspect trace", trace, async () => {
    const data = await api("/v2/traces/" + enc(id.value));
    context.traceId = id.value;
    return el(
      "div",
      { class: "stack" },
      grid(
        [
          metric("Elapsed", data.elapsed_ms + " ms", "Complete retrieval"),
          metric("Evidence", data.evidence_count, "Returned hits"),
          metric("Mode", data.mode || "—", data.generation || ""),
        ],
        "three",
      ),
      el(
        "div",
        { class: "row" },
        pill("Planner " + data.planner),
        pill(
          data.partial ? "Partial" : "Complete",
          data.partial ? "warn" : "good",
        ),
        pill("Policy v" + (data.policy_revision ?? "—")),
      ),
      data.timings && Object.keys(data.timings).length
        ? el(
            "section",
            {},
            el("h3", {}, "Measured stage latency (ms)"),
            bars(
              Object.entries(data.timings).map(([period, value]) => ({
                period: period.replace("_ms", ""),
                value,
              })),
            ),
          )
        : null,
      table(data.ranking || []),
      data.model_calls?.length ? details("Model calls for this request", data.model_calls) : null,
      details("Full owner-scoped trace", data),
    );
  });
  const ready = resultSlot(),
    probe = makeAction(
      "Check readiness",
      ready,
      async () => {
        const response = await fetch("/ready", {
          cache: "no-store",
          signal: AbortSignal.timeout(7000),
        });
        return pre({
          http_status: response.status,
          ...(await response.json()),
        });
      },
      "secondary",
    );
  const usage = resultSlot();
  const windowHours = select([["1", "Last hour"], ["24", "Last 24 hours"], ["168", "Last 7 days"], ["720", "Last 30 days"]], "24");
  const loadUsage = makeAction("Load model usage", usage, async () => {
    const data = await api("/v3/model-usage?hours=" + enc(windowHours.value) + "&limit=500");
    const m = data.summary;
    const cost = m.estimated_cost_usd === null ? "Unknown" : "$" + m.estimated_cost_usd.toFixed(6);
    return el("div", { class: "stack" },
      grid([
        metric("Model calls", m.calls, m.successful_calls + " provider successes"),
        metric("Reported tokens", m.total_tokens.toLocaleString(), m.usage_reported_calls + " calls reported usage"),
        metric("Estimated USD", cost, m.priced_calls + " priced calls; excludes unknowns"),
      ], "three"),
      notice((data.truncated ? "Showing the latest 500 calls in the selected interval. " : "") +
        "Scope: " + data.scope + ". Costs are operator-configured estimates, not invoices. Provider success is not answer correctness."),
      el("h3", {}, "Model breakdown"),
      table(data.models),
      details("Recent model calls", data.calls.map(({id, tenant, actor, ...row}) => ({...row, at: timestamp(row.at)}))),
    );
  });
  const providerResult = resultSlot();
  const providerProbe = makeAction("Test model connection", providerResult, async () => {
    const data = await api("/v3/model-probe", {body: {}});
    return el("div", {class: "stack"},
      pill("Provider responded", "good"),
      pre(data));
  }, "secondary");
  providerProbe.disabled = !context.control.admin;
  host.append(
    card(
      "Request telemetry",
      el(
        "div",
        { class: "row" },
        field("Sample size", limit),
        field("Status filter", statusFilter),
        load,
      ),
      eventSummary,
      audit,
    ),
    card("Model usage & cost", el("div", { class: "row" }, field("Time window", windowHours), loadUsage), usage),
    grid([
      card("Retrieval debugger", field("Request ID", id), inspect, trace),
      card(
        "Infrastructure health",
        probe,
        ready,
        el("h3", {}, "Live model connection"),
        notice("Sends a synthetic prompt to the configured provider; may consume tokens. Administrator only."),
        providerProbe,
        providerResult,
        notice(
          "Audit and trace data come from the application. External span analysis requires a configured OTLP collector.",
        ),
      ),
    ]),
  );
  probe.click();
  if (context.control.durable) loadUsage.click();
  else usage.append(notice("Configure durable application state to collect model usage."));
  if (context.control.admin) load.click();
  else
    eventSummary.append(
      notice(
        "Tenant audit requires an administrator. You can still inspect your own traces.",
      ),
    );
  if (id.value) inspect.click();
}
async function governance(host, { context, api }) {
  host.append(
    head(
      "Governance & integrity",
      "Review access boundaries and independently compare structured results with fresh source data.",
    ),
  );
  const tenant = context.control.tenant;
  const src = sourcePicker(context, sqlNames(context)),
    kind = select(["direct", "trend"]),
    plan = area("{}", { class: "code", rows: 5 }),
    claimed = area("[]", { class: "code", rows: 5 }),
    out = resultSlot();
  const verify = makeAction("Verify structured result", out, async () => {
    const data = await api("/v2/verify", {
      body: {
        source: src.value,
        kind: kind.value,
        plan: json(plan.value),
        claimed: json(claimed.value),
      },
    });
    return el(
      "div",
      { class: "stack" },
      notice(
        data.verified
          ? "Fresh source read matches"
          : "Verification did not confirm the supplied result",
        data.verified ? "good" : "warn",
      ),
      pre(data),
    );
  });
  host.append(
    grid([
      card(
        "Access policy",
        metric("Tenant", tenant, "Current authenticated scope"),
        metric(
          "Role",
          context.control.admin ? "Administrator" : "Member",
          "Source grants remain enforced",
        ),
        table(
          names(context).map((name) => ({
            source: name,
            kind: context.catalog[name].kind,
            capabilities: context.catalog[name].capabilities,
          })),
        ),
        notice(
          "Model egress and PII protection are configured per source by the operator. Source-level grants do not replace database row-level security.",
        ),
      ),
      card(
        "Deterministic verification",
        form(
          field("SQL source", src),
          field("Query type", kind),
          field("Typed plan JSON", plan),
          field("Claimed rows JSON", claimed),
          verify,
          out,
        ),
      ),
    ]),
  );
}
const renderers = {
  overview,
  sources,
  visual,
  graph,
  workflow,
  analytics,
  evaluation,
  observability,
  governance,
};
export function renderOperations(id, host, deps) {
  return renderers[id](host, deps);
}
