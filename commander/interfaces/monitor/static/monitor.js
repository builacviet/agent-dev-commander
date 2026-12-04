
const select = document.querySelector('#run');
const output = document.querySelector('#summary');
const log = document.querySelector('#log');
const view = document.querySelector('#view');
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
  try {
    const rows = await get('/api/history');
    const previous = select.value;
    select.replaceChildren();
    for (const row of rows) {
      const option = document.createElement('option');
      option.value = row.task + '/' + row.run;
      option.textContent = row.task + ' · ' + row.run;
      select.append(option);
    }
    if (rows.some(row => row.task + '/' + row.run === previous))
      select.value = previous;
    if (!select.value) {
      output.textContent = 'No invocation evidence';
      log.textContent = '';
      displayedKey = '';
      return;
    }
    const selected = select.value;
    const mode = view.value;
    const [task, run] = selected.split('/');
    const query = new URLSearchParams({task, run});
    if (mode === 'activity') query.set('view', 'activity');
    const data = await get('/api/run?' + query);
    if (select.value !== selected || view.value !== mode) return;
    const n = value => value == null ? 'unknown' : value.toLocaleString();
    output.textContent = [
      data.state, data.model + ' / ' + data.effort,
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
    renderLog(data, selected + '/' + mode, mode);
  } catch {
    output.textContent = 'Monitor data unavailable';
    log.textContent = '';
    displayedKey = '';
  }
}
async function poll() {
  await refresh();
  setTimeout(poll, 2000);
}
poll();
