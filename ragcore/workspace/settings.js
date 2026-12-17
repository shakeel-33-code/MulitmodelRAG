import {
  el,
  button,
  card,
  grid,
  head,
  notice,
  field,
  input,
  area,
  select,
  check,
  form,
  action,
  pill,
  details,
  pre,
  blank,
} from "./ui.js";

const STAGES = {
  intent: "Intent planner",
  response: "Grounded response",
  correction: "Search correction",
  verification: "Answer verifier",
  workflow: "Agentic workflow",
  structured: "Structured SQL planner",
};
export async function renderSettings(host, { context, api, toast }) {
  const fresh = await api("/v3/control");
  context.control = fresh;
  const wrapper = el("div", { class: "stack" });
  host.append(
    head(
      "Settings & prompts",
      "Manage versioned, tenant-scoped runtime settings. Each request uses a consistent saved revision.",
    ),
    wrapper,
  );
  function paint(data) {
    wrapper.replaceChildren();
    const editable = data.admin && data.durable;
    const policy = structuredClone(data.policy),
      settings = policy.settings;
    const status = el("div", { role: "status" }),
      note = input("", { maxlength: 200, placeholder: "Describe this change" });
    const flags = [
      "generation_enabled",
      "planner_enabled",
      "correction_enabled",
      "verification_enabled",
      "reranking_enabled",
    ].map((key, index) => {
      const label = [
        "Allow model generation",
        "Intent planning agent",
        "Self-correcting retrieval",
        "Independent answer verification",
        "Local reranking (when configured)",
      ][index];
      const c = check(label, settings[key]);
      c.control.disabled = !editable;
      c.control.addEventListener(
        "change",
        () => (settings[key] = c.control.checked),
      );
      return c.node;
    });
    const edit = (key, label, control, help) => {
      control.disabled = !editable;
      control.addEventListener(
        "change",
        () =>
          (settings[key] =
            control.type === "number" ? Number(control.value) : control.value),
      );
      return field(label, control, help);
    };
    const modelOptions = [
      ["", "Use operator default / response model"],
      ...data.approved_models.map((x) => [x, x]),
    ];
    const models = card(
      "Model & reasoning",
      form(
        ...flags,
        ...[
          ["response_model", "Response model"],
          ["planner_model", "Planner model"],
          ["verifier_model", "Verifier model"],
        ].map(([key, label]) =>
          edit(
            key,
            label,
            select(modelOptions, settings[key]),
            "Models must be approved by the operator.",
          ),
        ),
        edit(
          "temperature",
          "Response temperature",
          input(settings.temperature, {
            type: "number",
            min: 0,
            max: 1,
            step: 0.1,
          }),
        ),
        edit(
          "response_tokens",
          "Maximum response tokens",
          input(settings.response_tokens, {
            type: "number",
            min: 100,
            max: 4000,
          }),
        ),
        edit(
          "model_timeout",
          "Model timeout (seconds)",
          input(settings.model_timeout, { type: "number", min: 1, max: 180 }),
        ),
        edit(
          "planner_output",
          "Planner output format",
          select(["json_object", "json_schema"], settings.planner_output),
        ),
        edit(
          "response_output",
          "Response format",
          select(["auto", "text", "json_schema"], settings.response_output),
        ),
      ),
    );
    const stages = select(Object.entries(STAGES), "response");
    const custom = area(policy.prompts.response || "", {
      class: "code",
      rows: 8,
      maxlength: 2000,
    });
    const baseline = pre(data.baselines.response),
      counter = el(
        "small",
        { class: "muted" },
        custom.value.length + "/2000 characters",
      );
    function refresh() {
      custom.value = policy.prompts[stages.value] || "";
      baseline.textContent = data.baselines[stages.value];
      counter.textContent = custom.value.length + "/2000 characters";
    }
    stages.addEventListener("change", refresh);
    custom.disabled = !editable;
    custom.addEventListener("input", () => {
      policy.prompts[stages.value] = custom.value;
      counter.textContent = custom.value.length + "/2000 characters";
    });
    const retrieval = card(
      "Retrieval defaults",
      form(
        edit(
          "default_mode",
          "Default retrieval path",
          select(
            ["auto", "direct", "semantic", "image", "trend", "hybrid"],
            settings.default_mode,
          ),
          "Used when the request does not specify a path.",
        ),
        edit(
          "default_evidence_limit",
          "Default evidence limit",
          input(settings.default_evidence_limit, {
            type: "number",
            min: 1,
            max: 30,
          }),
        ),
        edit(
          "retrieval_timeout",
          "Parallel retrieval timeout (seconds)",
          input(settings.retrieval_timeout, {
            type: "number",
            min: 1,
            max: 20,
          }),
          "Bounded by the existing worker admission limits.",
        ),
      ),
    );
    const prompts = card(
      "Prompt studio",
      form(
        field("Agent stage", stages),
        el(
          "details",
          { open: true },
          el("summary", {}, "Base system prompt · protected"),
          baseline,
        ),
        field(
          "Editable prompt instructions",
          custom,
          "Appended to the protected grounding and authorization instructions. Do not add secrets or customer data.",
        ),
        counter,
      ),
    );
    const save = button(
      "Save and activate version",
      () =>
        action(save, status, async () => {
          const next = await api("/v3/control", {
            method: "PUT",
            body: {
              expected_revision: data.revision,
              policy,
              note: note.value,
            },
          });
          context.control = next;
          context.mode = next.policy.settings.default_mode;
          context.limit = next.policy.settings.default_evidence_limit;
          paint(next);
          toast("Activated version " + next.revision);
        }),
      "primary",
    );
    save.disabled = !editable;
    note.disabled = !editable;
    const history = card(
      "Version history",
      el(
        "div",
        { class: "row" },
        pill("Active v" + data.revision, "good"),
        pill("Last " + data.history_limit + " retained"),
      ),
      data.versions.length
        ? null
        : blank(
            "No saved versions",
            "Save the first change to create a durable version history.",
          ),
    );
    for (const v of [...data.versions].reverse()) {
      const restore = button("Restore as new version", () =>
        action(restore, status, async () => {
          if (
            !window.confirm(
              "Restore version " + v.version + " as a new active version?",
            )
          )
            return notice("Restore cancelled");
          const next = await api("/v3/control/restore", {
            body: { expected_revision: data.revision, version: v.version },
          });
          context.control = next;
          context.mode = next.policy.settings.default_mode;
          context.limit = next.policy.settings.default_evidence_limit;
          paint(next);
          toast("Activated restored version " + next.revision);
        }),
      );
      restore.disabled = !editable || v.version === data.revision;
      const diff = {};
      for (const [k, value] of Object.entries(v.policy.settings))
        if (value !== data.policy.settings[k])
          diff[k] = { historical: value, active: data.policy.settings[k] };
      for (const stage of Object.keys(STAGES))
        if (
          (v.policy.prompts[stage] || "") !== (data.policy.prompts[stage] || "")
        )
          diff["prompt." + stage] = {
            historical: v.policy.prompts[stage] || "",
            active: data.policy.prompts[stage] || "",
          };
      history.append(
        el(
          "article",
          { class: "version " + (v.version === data.revision ? "active" : "") },
          el(
            "div",
            { class: "row" },
            el("strong", {}, "Version " + v.version),
            v.version === data.revision ? pill("Active", "good") : null,
            el("span", { class: "spacer" }),
            el("small", { class: "muted" }, v.actor),
          ),
          el(
            "small",
            { class: "muted" },
            v.at ? new Date(v.at).toLocaleString() : "Environment baseline",
          ),
          el("p", {}, v.note || "No change note"),
          details("Compare with active version", diff),
          restore,
        ),
      );
    }
    const restart = card(
      "Deployment configuration",
      notice(
        "Credentials, provider URLs, vector dimensions, database DSNs, ingress limits, connector permissions and infrastructure settings are managed by the operator. They are deliberately not writable from the browser.",
      ),
      el(
        "div",
        { class: "stack" },
        ...Object.entries(data.services).map(([key, value]) =>
          el(
            "div",
            { class: "row" },
            el("span", { class: "muted" }, key.replaceAll("_", " ")),
            el("span", { class: "spacer" }),
            pill(
              typeof value === "boolean"
                ? value
                  ? "Configured"
                  : "Not configured"
                : value || "Not set",
              value === true ? "good" : "",
            ),
          ),
        ),
      ),
    );
    if (!editable)
      wrapper.append(
        notice(
          data.admin
            ? "Persistent RAG_STATE_URL is required to save settings."
            : "This account has read-only access to runtime settings.",
          "warn",
        ),
      );
    wrapper.append(
      grid([el("div", { class: "stack" }, models, retrieval), prompts]),
      card(
        "Publish changes",
        field("Version note", note),
        el(
          "div",
          { class: "row" },
          save,
          button("Reload active version", async () => {
            try {
              const latest = await api("/v3/control");
              context.control = latest;
              paint(latest);
            } catch (e) {
              status.replaceChildren(notice(e.message, "bad"));
            }
          }),
        ),
        status,
      ),
      grid([history, restart]),
    );
  }
  paint(fresh);
}
