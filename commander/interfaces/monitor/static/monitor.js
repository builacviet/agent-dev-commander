
const select = document.querySelector('#run');
const output = document.querySelector('#summary');
const log = document.querySelector('#log');
const view = document.querySelector('#view');
const overview = document.querySelector('#overview');
const lifecycle = document.querySelector('#lifecycle');
const activityPanel = document.querySelector('#activity-panel');
let refreshing = false;
function renderOverview(rows) {
  overview.replaceChildren();
  const tasks = new Map();
  for (const row of rows) {
    if (!tasks.has(row.task) || row.latest) tasks.set(row.task, row);
  }
  for (const [task, row] of tasks) {
    const entry = document.createElement('p');
    entry.textContent = task + ' · ' + (row.latest ? row.run + ' · ' +
      row.invocation_state + ' · ' + row.lifecycle.status :
      'Latest invocation unavailable / Reconcile');
    overview.append(entry);
  }
  if (!rows.length) overview.textContent = 'No observed tasks';
}
function renderLifecycle(data) {
  const progress = data.lifecycle;
  lifecycle.replaceChildren();
  const text = document.createElement('p');
  text.textContent = [
    data.latest ? 'Latest invocation' : 'Historical invocation',
    'Recorded task lifecycle: ' + progress.status,
    'CI: ' + (progress.ci_outcome || 'Unknown'),
    'Phase: ' + (progress.phase || 'Unknown'),
    'Handoff: ' + (progress.handoff || 'Unknown'),
    'HEAD: ' + (progress.head || 'Unknown'),
    'Last recorded observation: ' + (progress.observed_at || 'Unknown'),
    'Reason: ' + progress.reason,
    'Local checks: ' + progress.local_checks,
    'Required job conclusions / exact CI wait / last polling: Unknown',
    'TL review: ' + progress.tl_review + ' · Owner merge: ' + progress.owner_merge,
    'Recorded local evidence; current external PR state is Unknown.'
  ].join('  |  ');
  lifecycle.append(text);
  // Accept only the same bounded, canonical link shape constructed by the API.
  if (typeof progress.pr_url === 'string' &&
      /^https:\/\/github\.com\/builacviet\/agent-dev-commander\/pull\/[1-9][0-9]*$/.test(progress.pr_url)) {
    const link = document.createElement('a');
    link.href = progress.pr_url;
    link.textContent = 'Recorded PR source';
    lifecycle.append(link);
  }
}
let displayedKey = '';
let displayedContent = '';
function renderLog(data, key, mode) {
  const rows = mode === 'activity' ? data.activity :
    data.events.map(text => ({kind: 'event', text}));
  const serialized = JSON.stringify([data.partial, rows]);
  if (key === displayedKey && serialized === displayedContent) return;
  const changed = key !== displayedKey;
  const bottom = changed || log.scrollHeight - log.scrollTop - log.clientHeight < 20;
  const previousTop = log.scrollTop;
  log.replaceChildren();
  if (data.partial) {
    const notice = document.createElement('div');
    notice.className = 'notice';
    notice.textContent = 'Partial log: earlier or incomplete events omitted.';
    log.append(notice);
  }
  for (const row of rows) {
    const entry = document.createElement('div');
    entry.className = 'entry ' + row.kind;
    const label = document.createElement('div');
    label.className = 'label';
    label.textContent = row.kind.toUpperCase() + (row.status ? ' · ' + row.status : '');
    const body = document.createElement('div');
    body.textContent = row.kind === 'command' ? '$ ' + row.text : row.text;
    entry.append(label, body);
    if (row.output) {
      const result = document.createElement('div');
      result.className = 'command-output';
      result.textContent = row.output;
      entry.append(result);
    }
    log.append(entry);
  }
  displayedKey = key;
  displayedContent = serialized;
  log.scrollTop = bottom ? log.scrollHeight : previousTop;
}
async function get(path) {
  const response = await fetch(path, {cache: 'no-store'});
  if (!response.ok) throw Error('unavailable');
  return response.json();
}
async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    const rows = await get('/api/history');
    renderOverview(rows);
    const previous = select.value;
    select.replaceChildren();
    for (const row of rows) {
      const option = document.createElement('option');
      option.value = row.task + '/' + row.run;
      option.textContent = row.task + ' · ' + row.run +
        (row.latest ? ' · latest' : ' · historical');
      select.append(option);
    }
    if (rows.some(row => row.task + '/' + row.run === previous))
      select.value = previous;
    if (!select.value) {
      output.textContent = 'No invocation evidence';
      log.textContent = '';
      lifecycle.replaceChildren();
      displayedKey = '';
      return;
    }
    const selected = select.value;
    const mode = activityPanel.open ? view.value : 'closed';
    const [task, run] = selected.split('/');
    const query = new URLSearchParams({task, run});
    if (mode === 'activity') query.set('view', 'activity');
    const data = await get('/api/run?' + query);
    if (select.value !== selected || (activityPanel.open ? view.value : 'closed') !== mode) return;
    const n = value => value == null ? 'unknown' : value.toLocaleString();
    output.textContent = [
      'Process: ' + data.state, data.model + ' / ' + data.effort,
      'Duration: ' + n(data.duration_seconds) + ' s',
      'Exit: ' + n(data.exit_code),
      'Tool starts: ' + n(data.tool_starts) + (data.partial ? ' (partial)' : ''),
      'Input: ' + n(data.usage.input_tokens),
      'Cached: ' + n(data.usage.cached_input_tokens),
      'Uncached: ' + n(data.usage.uncached_input_tokens),
      'Output: ' + n(data.usage.output_tokens),
      'Reasoning: ' + n(data.usage.reasoning_output_tokens),
      'Cache hit: ' + (data.usage.cache_hit_percent == null ?
        'unknown' : data.usage.cache_hit_percent.toFixed(2) + '%')
    ].join('  |  ');
    renderLifecycle(data);
    if (mode !== 'closed') renderLog(data, selected + '/' + mode, mode);
  } catch {
    output.textContent = 'Monitor data unavailable';
    overview.textContent = 'Observed task overview unavailable';
    lifecycle.replaceChildren();
    log.textContent = '';
    displayedKey = '';
  } finally {
    refreshing = false;
  }
}
select.addEventListener('change', refresh);
view.addEventListener('change', refresh);
activityPanel.addEventListener('toggle', refresh);
async function poll() {
  await refresh();
  setTimeout(poll, 2000);
}
poll();
