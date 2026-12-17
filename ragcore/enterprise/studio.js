const studioValue = id => el(id).value.trim();
const studioPath = id => encodeURIComponent(studioValue(id));

function studioAction(button, report, action) {
  el(button).addEventListener('click', async () => {
    el(button).disabled = true;
    try {
      const result = await action();
      if (result !== undefined) show(report, result);
    } catch (error) {
      show(report, error.message);
    } finally {
      el(button).disabled = false;
    }
  });
}

const discover = load;
let studioSources = {};
el('source-picker').addEventListener('change', listTables);

function listTables() {
  const tables = studioSources[studioValue('source-picker')]?.tables ?? {};
  el('profile-table').replaceChildren(...Object.keys(tables).map(table => new Option(table, table)));
}

load = async () => {
  await discover();
  try {
    studioSources = await api('/v1/capabilities');
    const entries = Object.entries(studioSources);
    const choices = (id, kind) => {
      el(id).replaceChildren(...entries.filter(([, source]) => !kind || source.kind === kind)
        .map(([key]) => new Option(key, key)));
    };
    choices('source-picker');
    choices('visual-source', 'files');
    choices('knowledge-sources', 'sql');
    listTables();
  } catch (error) {
    show('source-report', error.message);
  }
};
el('load').onclick = load;

studioAction('inspect-source', 'source-report', () => api(`/v2/intelligence/${studioPath('source-picker')}`));
studioAction('inspect-profile', 'source-report', () => api(`/v2/profile/${studioPath('source-picker')}/${studioPath('profile-table')}`));
studioAction('queue-source', 'source-report', () => api(`/v2/ingestion/${studioPath('source-picker')}`, {}));
studioAction('list-jobs', 'source-report', () => api('/v2/ingestion/jobs'));
studioAction('load-audit', 'audit-report', () => api('/v2/audit'));
studioAction('visual-index', 'visual-report', () => api(`/v2/visual/index/${studioPath('visual-source')}`, {}));
studioAction('visual-search', 'visual-report', async () => {
  const data = await api('/v2/visual', { source: studioValue('visual-source'), query: studioValue('visual-query'), limit: 6 });
  el('visual-gallery').replaceChildren();
  for (const hit of data.evidence) {
    const response = await fetch(`/images/${encodeURIComponent(hit.source)}?ref=${encodeURIComponent(hit.image_ref)}`, {
      headers: { Authorization: `Bearer ${studioValue('token')}` },
    });
    if (!response.ok) continue;
    const figure = document.createElement('figure');
    const image = document.createElement('img');
    const caption = document.createElement('figcaption');
    const url = URL.createObjectURL(await response.blob());
    image.alt = hit.image_ref;
    image.style.maxWidth = '200px';
    image.onload = image.onerror = () => URL.revokeObjectURL(url);
    image.src = url;
    caption.textContent = `${hit.image_ref} · ${hit.score.toFixed(3)}`;
    figure.append(image, caption);
    el('visual-gallery').append(figure);
  }
  return `${data.method} · ${data.evidence.length} matches${data.warning ? ` · ${data.warning}` : ''}`;
});

const graphSources = () => [...el('knowledge-sources').selectedOptions].map(option => option.value);
studioAction('rebuild-knowledge', 'knowledge-report', () => api('/v2/knowledge-graph/refresh', { sources: graphSources() }));
studioAction('read-knowledge', 'knowledge-report', () => {
  const params = new URLSearchParams(graphSources().map(source => ['sources', source]));
  return api(`/v2/knowledge-graph?${params}`);
});
studioAction('run-agent', 'agent-report', () => api('/v2/agent', {
  sources: graphSources(), question: studioValue('agent-question'),
}));

function showConversation(conversation) {
  el('bi-id').value = conversation.id;
  el('bi-turns').replaceChildren(...conversation.turns.map(turn => {
    const item = document.createElement('li');
    item.textContent = `${turn.question} — ${turn.answer}`;
    return item;
  }));
  return conversation.result;
}

const biRoute = () => `/v2/bi/conversations/${studioPath('bi-id')}`;
studioAction('bi-start', 'bi-report', async () => showConversation(await api('/v2/bi/conversations', {
  ...JSON.parse(studioValue('chartplan')), question: studioValue('bi-question'),
})));
studioAction('bi-open', 'bi-report', async () => showConversation(await api(biRoute())));
el('bi-saved').addEventListener('change', () => { el('bi-id').value = studioValue('bi-saved'); });
studioAction('bi-history', 'bi-report', async () => {
  const data = await api('/v2/bi/conversations');
  const items = data.conversations.map(item => new Option(`${item.source} · ${item.question}`, item.id));
  el('bi-saved').replaceChildren(new Option('Choose a conversation', ''), ...items);
  return `${items.length} saved conversations`;
});
studioAction('bi-follow', 'bi-report', async () => {
  const body = { question: studioValue('bi-question'), action: studioValue('bi-action') };
  if (body.action === 'query' && studioValue('chartplan')) body.plan = JSON.parse(studioValue('chartplan')).plan;
  return showConversation(await api(`${biRoute()}/turns`, body));
});

const lines = id => studioValue(id).split(/\r?\n/).map(line => line.trim()).filter(Boolean);
const evaluationInput = () => ({ expected: lines('eval-expected'), actual: lines('eval-actual'), k: Number(studioValue('eval-k')) });
studioAction('evaluate', 'evaluation-report', () => api('/v2/evaluate', evaluationInput()));
studioAction('save-evaluation', 'evaluation-report', () => api('/v2/evaluation/runs', {
  ...evaluationInput(), label: studioValue('eval-label'),
  expected_answer: studioValue('eval-expected-answer') || null,
  actual_answer: studioValue('eval-actual-answer') || null,
  elapsed_ms: studioValue('eval-latency') ? Number(studioValue('eval-latency')) : null,
}));
studioAction('load-evaluations', 'evaluation-report', () => api('/v2/evaluation/runs'));

const inspectTrace = el('trace');
const traceList = document.createElement('ol');
traceList.setAttribute('aria-label', 'Ranked sources in the trace');
el('traceout').before(traceList);
inspectTrace.onclick = null;
studioAction('trace', 'traceout', async () => {
  traceList.replaceChildren();
  const trace = await api(`/v2/traces/${studioPath('traceid')}`);
  for (const hit of trace.ranking) {
    const entry = document.createElement('li');
    const label = document.createTextNode(`${hit.source} · ${hit.modality}`);
    const score = hit.rerank_score ?? hit.fusion_score;
    entry.append(label);
    if (score != null) entry.append(document.createTextNode(` · ${score.toFixed(4)}`));
    traceList.append(entry);
  }
  return trace;
});
