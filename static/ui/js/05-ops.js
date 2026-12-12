// 05-ops.js: Net log, health check, quiet mode, MCForms, watchlist, heartbeat, frequency change.
// Classic script: shares globals with the other files, loaded in number order.

// ── NET LOG ────────────────────────────────────────────────
let _netlogView = null;          // id of a past log being viewed, null = the running one / start form
let _netlogData = null;

async function fetchNetLog(force) {
  let d;
  try { const r = await fetch(`${API}/api/netlog`); if (!r.ok) return; d = await r.json(); } catch (e) { return; }
  const badge = document.getElementById('netlog-badge');
  badge.textContent = d.active ? d.active.count : 0;
  badge.classList.toggle('hidden', !d.active);
  if (_tacTab !== 'netlog') return;
  if (force || !_quiet || !fetchNetLog._qAt || Date.now() - fetchNetLog._qAt > 30000) { fetchNetLog._qAt = Date.now(); await fetchQuiet(); }
  let view = d.active;
  if (_netlogView != null && (!d.active || d.active.log.id !== _netlogView)) {
    try { const r = await fetch(`${API}/api/netlog/${_netlogView}`); view = r.ok ? await r.json() : null; } catch (e) { view = null; }
    if (!view) _netlogView = null;
  }
  _netlogData = view;
  const ae = document.activeElement, body = document.getElementById('netlog-body');
  if (!force && ae && body.contains(ae) && ae.tagName === 'INPUT' && ae.type !== 'checkbox' && ae.value) return;   // typing: redraw next time
  renderNetLog(d, view);
}

function renderNetLog(d, view) {
  const body = document.getElementById('netlog-body');
  // keep what is being typed across the 15 s refresh
  const keep = {};
  body.querySelectorAll('input, select').forEach(el => { if (el.id) keep[el.id] = el.type === 'checkbox' ? el.checked : el.value; });
  const focused = document.activeElement && body.contains(document.activeElement) ? document.activeElement.id : null;
  let html = '';
  if (!d.active && _netlogView == null) {
    const g = keep['nl-group'] || d.plan_group || localStorage.getItem('js8t_netlog_group') || '@GHOSTNET';
    html += `<div class="nl-start">
      <input class="tac-input" id="nl-group" value="${escHtml(g)}" style="width:120px;text-transform:uppercase;" title="The net's group: everyone heard on it is a check-in">
      <select class="tac-input" id="nl-back" title="Start the log now, or earlier if the net already began">
        <option value="0">from now</option><option value="15">from 15 min ago</option><option value="30">from 30 min ago</option><option value="60">from 1 h ago</option><option value="120">from 2 h ago</option></select>
      <input class="tac-input" id="nl-title" placeholder="title (optional)" style="flex:1;min-width:120px;">
      <button class="nl-go" onclick="startNetLog()">▶ Start net log</button></div>
      <label class="tac-meta" title="Right after starting, ask to turn off JS8Call's auto reply, HB networking, HB acknowledgements and heartbeat timer"><input type="checkbox" id="nl-quiet" ${keep['nl-quiet'] === false ? '' : 'checked'}> go quiet: turn off auto reply and HB networking in JS8Call (asks first)</label>
      <div class="tac-meta">Everyone heard on the group while the log runs is a check-in, with time, grid, SNR and their report. Add stations by hand, strike ones that don't belong, then copy or save it as text. Your own transmissions don't count. Nothing is sent.</div>`;
  }
  html += _quietBar();
  if (view) html += _netlogTable(view, d.active && view.log.id === d.active.log.id);
  if (d.logs.length) {
    html += `<div class="tac-section-hdr" style="margin-top:10px;"><span>Logs</span><span></span></div>` + d.logs.map(l => `
      <div class="nl-past"><span class="open" onclick="viewNetLog(${l.id})">${escHtml(l.group)}${l.title ? ' · ' + escHtml(l.title) : ''}</span>
        <span class="tac-meta">${escHtml(_fmtDT(l.started_at))}${l.ended_at ? '–' + escHtml(_fmtDT(l.ended_at).slice(6)) : ' <span class="nl-live">running</span>'}</span>
        <span style="margin-left:auto;"></span>
        <span class="tac-meta x" style="cursor:pointer;" title="Delete this log" onclick="deleteNetLog(${l.id})">×</span></div>`).join('');
  }
  body.innerHTML = html;
  Object.entries(keep).forEach(([id, v]) => { const el = document.getElementById(id); if (el) { if (el.type === 'checkbox') el.checked = v; else el.value = v; } });
  if (focused) { const el = document.getElementById(focused); if (el) el.focus(); }
}

function _netlogTable(v, live) {
  const L = v.log;
  const rows = v.checkins.map((c, i) => `
    <tr class="${c.source === 'by hand' ? 'hand' : ''}">
      <td class="tac-meta">${i + 1}</td>
      <td class="tac-meta" style="white-space:nowrap;">${escHtml(fmtTime(c.first))}</td>
      <td><span class="event-call src" style="cursor:pointer;" onclick="selectStation('${escHtml(c.call)}')">${escHtml(c.as_heard)}</span>${c.acked_at ? ` <span class="nl-ack" title="Acknowledged (QSL) ${escHtml(fmtTime(c.acked_at))}">✓</span>` : ''}</td>
      <td class="tac-meta">${escHtml(c.grid || '')}</td>
      <td class="tac-meta">${c.snr_best != null ? (c.snr_best > 0 ? '+' : '') + c.snr_best : ''}</td>
      <td class="rep" title="${escHtml(c.messages.map(m => fmtTime(m.ts) + ' ' + m.text).join('\n'))}">${escHtml(c.report || '')}${c.source === 'by hand' ? ' <span class="tac-meta">(by hand)</span>' : ''}${c.n > 1 ? ` <span class="tac-meta">×${c.n}</span>` : ''}</td>
      <td class="x" title="${c.source === 'by hand' ? 'Remove' : 'Strike: leave out of the log'}" onclick="markNetLog(${L.id}, '${escHtml(c.call)}', '${c.source === 'by hand' ? 'clear' : 'strike'}')">×</td>
    </tr>`).join('');
  const struck = v.struck.length ? `<div class="tac-meta" style="margin-top:4px;">Struck: ${v.struck.map(c =>
    `<span style="text-decoration:line-through;">${escHtml(c.as_heard)}</span> <span class="x" style="cursor:pointer;" title="Put back" onclick="markNetLog(${L.id}, '${escHtml(c.call)}', 'clear')">↺</span>`).join(' · ')}</div>` : '';
  const nos = v.no_sender.length ? `<div class="tac-meta" style="margin-top:4px;" title="${escHtml(v.no_sender.map(m => fmtTime(m.ts) + ' ' + m.text).join('\n'))}">${v.no_sender.length} message(s) on ${escHtml(L.group)} without a readable sender (hover). Add them by hand if you know who it was.</div>` : '';
  return `<div class="nl-head">
      <span class="g">${escHtml(L.group)}</span>${L.title ? `<span>${escHtml(L.title)}</span>` : ''}
      <span class="tac-meta">${escHtml(_fmtDT(L.started_at))} – ${L.ended_at ? escHtml(_fmtDT(L.ended_at)) : '<span class="nl-live">running</span>'}</span>
      <span class="tac-meta"><b style="color:var(--text);">${v.count}</b> check-in${v.count === 1 ? '' : 's'}</span>
      <span style="margin-left:auto;"></span>
      ${live && v.to_ack ? `<button class="tac-btn" onclick="ackNetLog(${L.id})" title="Send ${escHtml(L.group)} QSL with the calls not acknowledged yet (shows the exact text first)">Ack ${v.to_ack} check-in${v.to_ack === 1 ? '' : 's'}…</button>` : ''}
      ${live ? `<button class="tac-btn" onclick="stopNetLog(${L.id})" title="Close the log (it stays saved)">■ Stop</button>` : `<button class="tac-btn" onclick="viewNetLog(null)">Close</button>`}
      <button class="tac-btn" id="nl-copy" onclick="exportNetLog(${L.id}, 'copy')">Copy text</button>
      <button class="tac-btn" id="nl-save" onclick="exportNetLog(${L.id}, 'save')">Save .txt</button>
      <label class="tac-meta" title="Swap callsigns for STN-1, STN-2… and cut grids to 4 characters"><input type="checkbox" id="nl-anon"> anonymize</label>
    </div>
    <table class="nl-tbl"><tr><th>#</th><th>first</th><th>call</th><th>grid</th><th>SNR</th><th>report</th><th></th></tr>${rows ||
      '<tr><td colspan="7" class="tac-meta">No check-ins yet.</td></tr>'}</table>
    <div class="nl-start">
      <input class="tac-input" id="nl-add-call" placeholder="callsign" style="width:90px;text-transform:uppercase;" onkeydown="if(event.key==='Enter')addNetLogHand(${L.id})">
      <input class="tac-input" id="nl-add-note" placeholder="report / note (optional)" style="flex:1;min-width:120px;" onkeydown="if(event.key==='Enter')addNetLogHand(${L.id})">
      <button class="tac-btn" onclick="addNetLogHand(${L.id})" title="Add a station heard some other way (voice, relay, a partial decode)">Add by hand</button>
    </div>${struck}${nos}`;
}

async function _netlogPost(url, body, method) {
  try {
    const r = await fetch(`${API}${url}`, { method: method || 'POST', headers: { 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : '{}' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { alert(typeof j.detail === 'string' ? j.detail : `HTTP ${r.status}`); return false; }
    return true;
  } catch (e) { return false; }
}

async function startNetLog() {
  const group = document.getElementById('nl-group').value.trim();
  if (!group) return;
  if (await _netlogPost('/api/netlog/start', { group, back_min: +document.getElementById('nl-back').value,
                                               title: document.getElementById('nl-title').value })) {
    try { localStorage.setItem('js8t_netlog_group', group.toUpperCase().startsWith('@') ? group.toUpperCase() : '@' + group.toUpperCase()); } catch (e) {}
    ['nl-title'].forEach(id => { const el = document.getElementById(id); if (el) el.value = ''; });
    _netlogView = null; fetchNetLog(true);
    const q = document.getElementById('nl-quiet');
    if (q && q.checked) { const d = await (await fetch(`${API}/api/netlog`)).json().catch(() => null); prepareQuiet('on', d && d.active ? d.active.log.id : null); }
  }
}

async function stopNetLog(id) {
  if (!confirm('Stop the net log? It stays saved under Logs.')) return;
  if (await _netlogPost(`/api/netlog/${id}/stop`)) {
    _netlogView = id; fetchNetLog(true);
    if (_quiet && _quiet.quiet) prepareQuiet('off');
  }
}

// QSL the check-ins not acknowledged yet: one message, through the transmit confirm
async function ackNetLog(id) {
  try {
    const r = await fetch(`${API}/api/netlog/${id}/ack/prepare`, { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { alert(typeof j.detail === 'string' ? j.detail : 'Cannot prepare'); return; }
    openTxModal(j, null);
  } catch (e) { alert('Could not reach the tracker'); }
}

async function markNetLog(id, call, action) {
  if (await _netlogPost(`/api/netlog/${id}/mark`, { call, action })) fetchNetLog();
}

async function addNetLogHand(id) {
  const c = document.getElementById('nl-add-call'), n = document.getElementById('nl-add-note');
  if (!c.value.trim()) return;
  if (await _netlogPost(`/api/netlog/${id}/mark`, { call: c.value, action: 'add', note: n.value })) { c.value = ''; n.value = ''; fetchNetLog(true); }
}

function viewNetLog(id) { _netlogView = id; fetchNetLog(true); }

async function deleteNetLog(id) {
  if (!confirm('Delete this net log? This cannot be undone (the decodes themselves stay).')) return;
  if (await _netlogPost(`/api/netlog/${id}`, null, 'DELETE')) { if (_netlogView === id) _netlogView = null; fetchNetLog(); }
}

async function exportNetLog(id, action) {
  const btn = document.getElementById(action === 'copy' ? 'nl-copy' : 'nl-save');
  const anon = document.getElementById('nl-anon').checked;
  try {
    const r = await fetch(`${API}/api/netlog/${id}/export?anonymize=${anon}`);
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const text = await r.text();
    if (action === 'copy') { await _copyText(text); _flashButton(btn, 'Copied', 'done'); return; }
    const L = _netlogData && _netlogData.log;
    const name = `js8-netlog-${(L ? L.group : 'net').replace('@', '')}-${(L ? L.started_at : new Date().toISOString()).slice(0, 16).replace(/[-:]/g, '').replace('T', '-')}Z${anon ? '-anon' : ''}.txt`;
    const url = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }));
    const a = document.createElement('a'); a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    _flashButton(btn, 'Saved', 'done');
  } catch (e) { _flashButton(btn, 'Failed', 'err'); }
}

// ── HEALTH CHECK ───────────────────────────────────────────
let _health = null;

function openHealthTab() {
  if (!_settings.panelsVisible.tactical) {
    _settings.panelsVisible.tactical = true;
    _applyPanelVisible('tactical', true);
  }
  switchTacTab('health');
}

async function fetchHealth(force) {
  try { const r = await fetch(`${API}/api/health`); if (!r.ok) return; _health = await r.json(); } catch (e) {
    _health = { overall: 'err', checks: [{ id: 'tracker', name: 'Tracker', state: 'err', detail: 'the page cannot reach the tracker', fix: 'Is js8_tracker_backend.py running? (start_radio.sh)' }] };
  }
  const d = _health;
  const bad = d.checks.filter(c => c.state === 'err' || c.state === 'warn');
  const label = { ok: 'OK', info: 'OK', warn: 'Check', err: 'Problem' }[d.overall];
  document.getElementById('s-health').innerHTML = `<span class="hc-dot ${d.overall}"></span>${label}`;
  document.getElementById('s-health-block').title = bad.length
    ? bad.map(c => `${c.state === 'err' ? '✖' : '⚠'} ${c.name}: ${c.detail}`).join('\n') + '\nClick for details.'
    : 'Everything checked is working. Click for details.';
  const badge = document.getElementById('health-badge');
  badge.textContent = bad.length; badge.classList.toggle('hidden', !bad.length); badge.classList.toggle('emerg', d.overall === 'err');
  if (_tacTab !== 'health' && !force) return;
  document.getElementById('health-sum').textContent = (bad.length ? `${bad.length} need attention` : 'All good')
    + (d.at ? ` · checked ${fmtTime(d.at)}` : '') + (d.build ? ` · ${d.build}` : '')
    + (d.uptime_s ? ` · up ${d.uptime_s < 5400 ? Math.round(d.uptime_s / 60) + ' min' : (d.uptime_s / 3600).toFixed(1) + ' h'}` : '');
  const order = { err: 0, warn: 1, info: 2, ok: 3 };
  document.getElementById('health-body').innerHTML = [...d.checks].sort((a, b) => order[a.state] - order[b.state]).map(c => `
    <div class="hc-row ${c.state}"><span class="hc-dot ${c.state}" title="${c.state}"></span>
      <span class="hc-name">${escHtml(c.name)}</span>
      <span class="hc-detail">${escHtml(c.detail)}${c.fix && c.state !== 'ok' ? `<div class="hc-fix">→ ${escHtml(c.fix)}</div>` : ''}</span></div>`).join('');
}
fetchHealth();
setInterval(fetchHealth, 30000);

// ── QUIET MODE (JS8Call auto reply / HB networking off during a net) ──
let _quiet = null;

async function fetchQuiet() {
  try { const r = await fetch(`${API}/api/quiet`); if (r.ok) _quiet = await r.json(); } catch (e) {}
}

function _quietBar() {
  const q = _quiet;
  if (!q) return '<div class="quiet-bar tac-meta">Reading JS8Call settings…</div>';
  const cfg = q.config;
  const states = cfg ? Object.entries(q.labels).map(([k, label]) =>
    `<span class="qs ${cfg[k] ? 'on' : 'off'}" title="${escHtml(label)} is ${cfg[k] == null ? 'unknown' : cfg[k] ? 'on' : 'off'}">${escHtml(label)} ${cfg[k] == null ? '?' : cfg[k] ? 'on' : 'off'}</span>`).join('')
    : '<span class="tac-meta">JS8Call did not answer (needs 3.x with the API on)</span>';
  const btn = q.quiet
    ? `<button class="tac-btn" onclick="prepareQuiet('off')" title="Put back what was on before quiet mode (asks first)">🔊 Restore</button>`
    : `<button class="tac-btn" onclick="prepareQuiet('on', _netlogData && !_netlogData.log.ended_at ? _netlogData.log.id : null)" title="Turn auto reply, HB networking, HB acks and the heartbeat timer off (asks first)" ${cfg ? '' : 'disabled'}>🔇 Quiet mode</button>`;
  return `<div class="quiet-bar ${q.quiet ? 'is-quiet' : ''}">
    <span class="qtitle">${q.quiet ? `QUIET since ${escHtml(_utcHM(q.quiet.since))}` : 'JS8Call'}</span>${states}
    <span style="margin-left:auto;"></span>${btn}</div>`;
}

async function prepareQuiet(action, logId) {
  try {
    const r = await fetch(`${API}/api/quiet/prepare`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, log_id: logId || null }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { alert(typeof j.detail === 'string' ? j.detail : `HTTP ${r.status}`); return; }
    openNetModal(j);
    _txPending.kind = 'quiet';
    _txModalButtons('quiet');
    document.querySelector('#tx-modal .tx-modal-box > .tac-meta').textContent = 'JS8Call settings will change (nothing is transmitted):';
    if (!j.changes.length) document.getElementById('txm-send').disabled = true;
  } catch (e) { alert('Could not reach the tracker.'); }
}

async function confirmQuiet() {
  document.getElementById('txm-send').disabled = true;
  try {
    const r = await fetch(`${API}/api/quiet/apply`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: _txPending.token }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { document.getElementById('txm-err').textContent = (typeof j.detail === 'string' ? j.detail : 'Change failed') + ' Cancel and try again.'; return; }
    if (j.missed && j.missed.length) { document.getElementById('txm-err').textContent = 'JS8Call did not take all of it: ' + j.missed.join('; ') + '. Check JS8Call\'s menus.'; return; }
    closeTxModal(false);
    await fetchQuiet(); fetchNetLog(true); fetchHb(); fetchTxLog();
  } catch (e) { document.getElementById('txm-err').textContent = 'Could not reach the tracker.'; }
}

setInterval(fetchNetLog, 15000);

// ── MCFORMS (received forms, decoded) ──────────────────────
let _formDays = 30;
function _fmtDT(ts) { return ts ? new Date(ts).toISOString().slice(5, 16).replace('T', ' ') + 'Z' : ''; }
const _formOpen = new Set();

function setFormDays(n, el) {
  _formDays = n;
  document.querySelectorAll('[data-formdays]').forEach(p => p.classList.toggle('active', p === el));
  fetchForms();
}

async function fetchForms() {
  const sel = document.getElementById('form-type');
  const want = sel.value;
  let d;
  try {
    const r = await fetch(`${API}/api/forms?days=${_formDays}${want ? '&form=' + encodeURIComponent(want) : ''}`);
    if (!r.ok) return;
    d = await r.json();
  } catch (e) { return; }
  if (!want) sel.innerHTML = '<option value="">all forms</option>' + d.by_form.map(f =>
    `<option value="${escHtml(f.id)}">F!${escHtml(f.id)}${f.title ? ' ' + escHtml(f.title) : ''} (${f.n})</option>`).join('');
  sel.value = want;
  const body = document.getElementById('forms-body');
  if (!d.folder_forms) {
    body.innerHTML = `<div class="empty-state">No form files found in ${escHtml(d.folder)} (MCF*.txt). Forms are still listed, but not decoded.</div>`;
  }
  if (!d.forms.length) {
    body.innerHTML = (d.folder_forms ? '' : body.innerHTML) + '<div class="empty-state">No forms heard in this window.</div>';
    return;
  }
  // SITREP check-ins at a glance: latest status per station
  const latest = {};
  d.forms.forEach(f => { if (f.decoded.status && !latest[f.sender]) latest[f.sender] = f.decoded.status; });
  const tally = { green: 0, yellow: 0, red: 0 };
  Object.values(latest).forEach(st => tally[st]++);
  const summary = Object.keys(latest).length ? `<div class="tac-meta" style="margin:2px 0 6px;">Latest status by station:
     <span class="mcf-dot green"></span> ${tally.green} &nbsp;<span class="mcf-dot yellow"></span> ${tally.yellow} &nbsp;<span class="mcf-dot red"></span> ${tally.red}
     · ${d.forms.length} forms</div>` : `<div class="tac-meta" style="margin:2px 0 6px;">${d.forms.length} forms</div>`;
  body.innerHTML = summary + d.forms.map(f => {
    const dc = f.decoded;
    const flds = f.fields || {};
    const where = [flds.GR, flds.ST, flds.CT].filter(Boolean).join(' · ');
    const qa = dc.qa.length ? `<div class="mcf-qa">${dc.qa.map(x =>
      `<span class="q">${escHtml(x.q)}</span><span class="a ${x.default ? 'dflt' : ''}">${escHtml(x.a)}</span>`).join('')}</div>` : '';
    const fl = dc.fields.length ? `<div class="mcf-qa" style="margin-top:3px;">${dc.fields.map(x =>
      `<span class="q">${escHtml(x.label)}</span><span class="a">${escHtml(x.value)}</span>`).join('')}</div>` : '';
    const key = f.id;
    return `<div class="mcf-row ${_formOpen.has(key) ? 'open' : ''}" data-mcf="${key}">
      <div class="mcf-head" onclick="toggleForm(${key})">
        <span class="mcf-dot ${dc.status || ''}" title="${dc.status ? dc.status : 'no status in this form'}"></span>
        <span class="tac-meta" style="white-space:nowrap;" title="last heard ${escHtml(f.last_heard)}">${fmtAge(f.last_heard)}</span>
        <span class="event-call src" onclick="event.stopPropagation();selectStation('${escHtml(f.origin || f.sender || '')}')">${escHtml(f.origin || f.sender || '?')}</span>
        ${f.to_call ? `<span class="tac-meta">→ ${escHtml(f.to_call)}</span>` : ''}
        <span class="mcf-title">${escHtml(dc.title || 'unknown form')}</span>
        <span class="mcf-id">F!${escHtml(f.form_id)}</span>
        ${where ? `<span class="tac-meta">${escHtml(where)}</span>` : ''}
        ${f.text ? `<span style="color:var(--text);">“${escHtml(f.text)}”</span>` : ''}
        ${f.heard > 1 ? `<span class="tac-meta" title="heard ${f.heard} times">×${f.heard}</span>` : ''}
        ${f.partial ? '<span class="ev-tac-badge" title="Frames missing">partial</span>' : ''}
      </div>
      <div class="mcf-detail">
        ${dc.note ? `<div class="mcf-note">${escHtml(dc.note)}</div>` : ''}
        ${qa}${fl}
        <div class="mcf-raw">${escHtml(f.raw || '')}</div>
        <div class="tac-meta">first heard ${escHtml(_fmtDT(f.first_heard))}${f.filled_at ? ' · filled in ' + escHtml(_fmtDT(f.filled_at)) + ' (' + escHtml(f.datecode) + ')' : ''}${f.band ? ' · ' + escHtml(f.band) : ''}${f.snr != null ? ' · ' + (f.snr > 0 ? '+' : '') + f.snr + ' dB' : ''}${f.origin ? ' · relayed by ' + escHtml(f.sender) : ''}</div>
      </div></div>`;
  }).join('');
}

function toggleForm(id) {
  const el = document.querySelector(`[data-mcf="${id}"]`);
  if (!el) return;
  el.classList.toggle('open');
  if (el.classList.contains('open')) _formOpen.add(id); else _formOpen.delete(id);
}

// ── COMMSTAT StatReps, alerts and acks (receive only) ──────
let _srDays = 7;
const _srOpen = new Set();

function setSrDays(n, el) {
  _srDays = n;
  document.querySelectorAll('[data-srdays]').forEach(p => p.classList.toggle('active', p === el));
  fetchStatReps();
}

function _srDot(st, title) {
  return `<span class="mcf-dot ${st || ''}" title="${escHtml(title || st || 'status lost')}"></span>`;
}

async function fetchStatReps() {
  const sel = document.getElementById('sr-group');
  const want = sel.value;
  let d;
  try {
    const r = await fetch(`${API}/api/statreps?days=${_srDays}${want ? '&group=' + encodeURIComponent(want) : ''}`);
    if (!r.ok) return;
    d = await r.json();
  } catch (e) { return; }
  if (!want) sel.innerHTML = '<option value="">all groups</option>' + d.groups.map(g =>
    `<option value="${escHtml(g.group)}">${escHtml(g.group)} (${g.n})</option>`).join('');
  sel.value = want;
  const body = document.getElementById('statrep-body');
  if (!d.reports.length && !d.alerts.length) {
    body.innerHTML = '<div class="empty-state">No CommStat StatReps or alerts heard in this window.</div>';
    return;
  }
  const t = d.latest;
  const nSt = t.green + t.yellow + t.red + t.unknown;
  const summary = `<div class="tac-meta" style="margin:2px 0 6px;">Latest status of ${nSt} station${nSt === 1 ? '' : 's'}:
     ${_srDot('green')} ${t.green} &nbsp;${_srDot('yellow')} ${t.yellow} &nbsp;${_srDot('red')} ${t.red} &nbsp;${_srDot('unknown')} ${t.unknown}
     · ${d.reports.length} StatRep${d.reports.length === 1 ? '' : 's'}${d.alerts.length ? ` · ${d.alerts.length} alert${d.alerts.length === 1 ? '' : 's'}` : ''}</div>`;
  const alerts = d.alerts.map(a => `<div class="sr-alert ${escHtml(a.colour || '')}">
      <b>ALERT</b> <span class="event-call src" onclick="selectStation('${escHtml(a.sender)}')">${escHtml(a.sender)}</span>
      <span class="tac-meta">→ ${escHtml(a.to_call || '')} · ${escHtml(fmtAge(a.last_heard))}${a.report_id ? ' · ' + escHtml(a.report_id) : ''}</span>
      <div><b>${escHtml(a.title || '')}</b> ${escHtml(a.remarks || '')}${a.partial ? ' <span class="ev-tac-badge">partial</span>' : ''}</div></div>`).join('');
  const rows = d.reports.map(s => {
    const notGreen = s.items.filter(i => i.status === 'yellow' || i.status === 'red');
    const nUnknown = s.items.filter(i => i.status === 'unknown').length;
    const grid = s.items.length ? `<div class="sr-items">${s.items.map(i =>
      `<span class="sr-item ${i.status}" title="${escHtml(i.item)}: ${i.status} (${i.code})">${escHtml(i.item)}</span>`).join('')}</div>` : '';
    const acks = s.acks.length ? `<div class="tac-meta">Acknowledged (RRSR) by ${s.acks.map(a =>
      `<span class="event-call" onclick="selectStation('${escHtml(a.call)}')">${escHtml(a.call)}</span> ${escHtml(_fmtDT(a.at))}`).join(', ')}</div>` : '';
    const via = s.via === 'internet' ? 'via the CommStat internet backbone' : s.via === 'forwarded'
      ? `forwarded${s.forwarded_by ? ' by ' + escHtml(s.forwarded_by) : ''}` : '';
    return `<div class="mcf-row ${_srOpen.has(s.id) ? 'open' : ''}" data-sr="${s.id}">
      <div class="mcf-head" onclick="toggleStatRep(${s.id})">
        ${_srDot(s.worst, s.worst ? 'worst item: ' + s.worst : 'status lost')}
        <span class="tac-meta" style="white-space:nowrap;" title="last heard ${escHtml(s.last_heard)}">${fmtAge(s.last_heard)}</span>
        <span class="event-call src" onclick="event.stopPropagation();selectStation('${escHtml(s.sender)}')">${escHtml(s.sender)}</span>
        <span class="tac-meta">→ ${escHtml(s.to_call || '')}</span>
        ${s.grid ? `<span class="tac-meta">${escHtml(s.grid)}</span>` : ''}
        ${notGreen.length ? `<span class="sr-bad">${notGreen.map(i => escHtml(i.item) + ' ' + i.status).join(', ')}</span>` : ''}
        ${nUnknown ? `<span class="tac-meta">${nUnknown} unknown</span>` : ''}
        ${s.worst && !notGreen.length && !nUnknown ? '<span class="tac-meta">all green</span>' : ''}
        ${s.remarks ? `<span style="color:var(--text);">“${escHtml(s.remarks)}”</span>` : ''}
        ${s.acks.length ? `<span class="tac-meta" title="RRSR acks">✓${s.acks.length}</span>` : ''}
        ${s.heard > 1 ? `<span class="tac-meta" title="heard ${s.heard} times">×${s.heard}</span>` : ''}
        ${s.partial ? '<span class="ev-tac-badge" title="Frames missing: fields that did not arrive are left out">partial</span>' : ''}
        ${s.via !== 'radio' ? `<span class="tac-meta">${s.via === 'internet' ? 'internet' : 'fwd'}</span>` : ''}
      </div>
      <div class="mcf-detail">
        ${grid}${acks}
        <div class="mcf-raw">${escHtml(s.raw || '')}</div>
        <div class="tac-meta">${s.report_id ? 'ID ' + escHtml(s.report_id) + ' · ' : ''}${s.scope_name ? escHtml(s.scope_name) + ' · ' : ''}first heard ${escHtml(_fmtDT(s.first_heard))}${s.band ? ' · ' + escHtml(s.band) : ''}${s.snr != null ? ' · ' + (s.snr > 0 ? '+' : '') + s.snr + ' dB' : ''}${via ? ' · ' + via : ''}</div>
      </div></div>`;
  }).join('');
  body.innerHTML = summary + alerts + rows;
}

function toggleStatRep(id) {
  const el = document.querySelector(`[data-sr="${id}"]`);
  if (!el) return;
  el.classList.toggle('open');
  if (el.classList.contains('open')) _srOpen.add(id); else _srOpen.delete(id);
}

// ── WATCHLIST and alerts ───────────────────────────────────
let _watch = { items: [], hits: [], new: 0 };
const _watchBeeped = new Set(JSON.parse(sessionStorage.getItem('js8t_watch_beeped') || '[]'));
let _watchPrimed = false;

function _wBase(c) { c = (c || '').toUpperCase(); const b = c.split('/')[0]; return c.includes('/') && b.length >= 3 ? b : c; }
function _wEsc(v) { return v.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }
// Whole-word match: not glued to letters or digits on either side (and, for groups, not after another @)
function _wRe(v, extra) { return new RegExp('(?<![A-Z0-9' + (extra || '') + '])' + _wEsc(v) + '(?![A-Z0-9])'); }

// Same rules as watch.py, so the Events list shows matches even from before an item was added
function watchMatches(e) {
  if (!_watch.items.length) return [];
  const raw = (e.raw_text || '').toUpperCase();
  return _watch.items.filter(it => {
    if (!it.enabled) return false;
    if (it.kind === 'call') return it.value === _wBase(e.source_station) || it.value === _wBase(e.target_station) ||
      new RegExp('(?<![A-Z0-9])' + _wEsc(it.value) + '(?:/[A-Z0-9]+)?(?![A-Z0-9])').test(raw);
    if (it.kind === 'group') return (e.group_name || '').toUpperCase() === it.value || _wRe(it.value, '@').test(raw);
    return _wRe(it.value).test(raw);
  });
}

function openWatchTab() {
  if (!_settings.panelsVisible.tactical) {
    _settings.panelsVisible.tactical = true;
    _applyPanelVisible('tactical', true);
  }
  switchTacTab('watch');
}

async function fetchWatch() {
  let d;
  try { const r = await fetch(`${API}/api/watch`); if (!r.ok) return; d = await r.json(); } catch (e) { return; }
  const itemsChanged = JSON.stringify(d.items.map(i => [i.id, i.enabled, i.value])) !== JSON.stringify(_watch.items.map(i => [i.id, i.enabled, i.value]));
  _watch = d;
  const chip = document.getElementById('s-watch');
  chip.textContent = d.items.length ? (d.new ? `${d.new} new` : `${d.items.length} ✓`) : '—';
  document.getElementById('s-watch-block').classList.toggle('alert', d.new > 0);
  const badge = document.getElementById('watch-badge');
  badge.textContent = d.new; badge.classList.toggle('hidden', !d.new);
  // Sound: only for items with sound on, only once per hit, never for hits already there when the page opened
  const fresh = d.new_sound.filter(id => !_watchBeeped.has(id));
  fresh.forEach(id => _watchBeeped.add(id));
  try { sessionStorage.setItem('js8t_watch_beeped', JSON.stringify([..._watchBeeped].slice(-500))); } catch (e) {}
  if (fresh.length && _watchPrimed) watchBeep();
  watchNotify(d.hits, _watchPrimed);
  _watchPrimed = true;
  if (itemsChanged) renderEvents();
  if (_tacTab === 'watch') renderWatch();
}

// Desktop notifications (browser Notification API; 127.0.0.1 counts as a secure page).
// Each new hit once, only while the page is in the background; never for hits that
// were already there when the page opened.
const WATCH_NOTIFY_KEY = 'js8t_watch_notify';
const _watchNotified = new Set(JSON.parse(sessionStorage.getItem('js8t_watch_notified') || '[]'));

function _watchNotifyOn() {
  return 'Notification' in window && Notification.permission === 'granted' && localStorage.getItem(WATCH_NOTIFY_KEY) === '1';
}

async function setWatchNotify(el) {
  if (!('Notification' in window)) { el.checked = false; alert('This browser has no desktop notifications.'); return; }
  if (el.checked && Notification.permission !== 'granted') {
    const p = await Notification.requestPermission().catch(() => 'denied');
    if (p !== 'granted') {
      el.checked = false;
      alert('The browser did not allow notifications for this page. Allow them in its site settings, then tick again.');
    }
  }
  try { localStorage.setItem(WATCH_NOTIFY_KEY, el.checked ? '1' : '0'); } catch (e) {}
}

function watchNotify(hits, primed) {
  const fresh = (hits || []).filter(h => !h.seen && !_watchNotified.has(h.id));
  fresh.forEach(h => _watchNotified.add(h.id));
  try { sessionStorage.setItem('js8t_watch_notified', JSON.stringify([..._watchNotified].slice(-500))); } catch (e) {}
  if (!primed || !fresh.length || !_watchNotifyOn() || (!document.hidden && document.hasFocus())) return;
  const show = fresh.length > 3 ? [{ id: 'many', value: `${fresh.length} new watch hits`, text: fresh.slice(0, 3).map(h => h.value).join(', ') + '…' }] : fresh;
  show.forEach(h => {
    try {
      const n = new Notification(h.id === 'many' ? h.value : `Watch: ${h.value}`, {
        body: h.id === 'many' ? h.text : `${h.call && !(h.text || '').startsWith(h.call) ? h.call + ': ' : ''}${(h.text || '').slice(0, 140)}${h.band ? ' (' + h.band + ')' : ''}`,
        tag: 'js8t-watch-' + h.id, icon: '/favicon.ico' });
      n.onclick = () => { window.focus(); openWatchTab(); n.close(); };
    } catch (e) {}
  });
}

(() => {
  const el = document.getElementById('watch-notify');
  if (!el) return;
  if (!('Notification' in window)) { el.disabled = true; document.getElementById('watch-notify-lbl').title = 'This browser has no desktop notifications.'; return; }
  el.checked = _watchNotifyOn();
})();

function watchBeep() {
  try {
    const ctx = watchBeep.ctx || (watchBeep.ctx = new (window.AudioContext || window.webkitAudioContext)());
    [0, 0.18].forEach(t => {
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.frequency.value = 880; o.type = 'sine';
      g.gain.setValueAtTime(0.0001, ctx.currentTime + t);
      g.gain.exponentialRampToValueAtTime(0.25, ctx.currentTime + t + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + t + 0.14);
      o.connect(g).connect(ctx.destination);
      o.start(ctx.currentTime + t); o.stop(ctx.currentTime + t + 0.15);
    });
  } catch (e) {}
}

function renderWatch() {
  const d = _watch;
  const kindLabel = { call: 'call', group: 'group', keyword: 'word' };
  document.getElementById('watch-items').innerHTML = d.items.length ? d.items.map(it => `
    <div class="watch-item"><span class="tac-meta" style="width:38px;">${kindLabel[it.kind]}</span>
      <span class="v ${it.enabled ? '' : 'off'}">${escHtml(it.value)}</span>
      <span class="tac-meta">${it.hits ? `${it.hits} heard${it.new ? `, <b style="color:#e0a030">${it.new} new</b>` : ''} · last ${fmtAge(it.last_hit)}` : 'not heard yet'}</span>
      <span style="margin-left:auto;"></span>
      <span class="ic" title="${it.sound ? 'Sound on: click to mute' : 'Sound off: click to beep when heard'}" onclick="patchWatch(${it.id}, {sound: ${!it.sound}})">${it.sound ? '🔔' : '🔕'}</span>
      <span class="ic" title="${it.enabled ? 'Watching: click to pause' : 'Paused: click to watch'}" onclick="patchWatch(${it.id}, {enabled: ${!it.enabled}})">${it.enabled ? '👁' : '◌'}</span>
      <span class="ic" title="Remove" onclick="deleteWatch(${it.id}, '${escHtml(it.value)}')" style="color:var(--text-mute);">×</span>
    </div>`).join('') : '<div class="empty-state">Nothing on the watchlist yet. Add a callsign, group or keyword above.</div>';
  document.getElementById('watch-hits').innerHTML = d.hits.length ? d.hits.map(h => `
    <div class="watch-hit ${h.seen ? '' : 'new'}">
      <span class="tac-meta" style="white-space:nowrap;" title="${escHtml(h.ts)}">${fmtTime(h.ts)}</span>
      <span class="ev-watch-badge">${escHtml(h.value)}</span>
      <span class="txt">${escHtml(h.text || '')}</span>
      ${h.call ? `<span class="event-call src" style="cursor:pointer;" onclick="selectStation('${escHtml(h.call)}')">${escHtml(h.call)}</span>` : ''}
      <span class="tac-meta">${escHtml(h.band || '')}</span></div>`).join('') : '<div class="tac-meta">Nothing heard yet.</div>';
}

async function addWatch() {
  const kind = document.getElementById('watch-kind').value;
  const value = document.getElementById('watch-value').value;
  if (!value.trim()) return;
  try {
    const r = await fetch(`${API}/api/watch`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind, value, sound: document.getElementById('watch-sound').checked }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { alert(typeof j.detail === 'string' ? j.detail : 'Could not add'); return; }
    document.getElementById('watch-value').value = '';
    if (document.getElementById('watch-sound').checked) watchBeep();     // a click: lets the browser play sound later
  } catch (e) { return; }
  fetchWatch();
}

async function patchWatch(id, patch) {
  try { await fetch(`${API}/api/watch/${id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch) }); } catch (e) {}
  if (patch.sound) watchBeep();
  fetchWatch();
}

async function deleteWatch(id, value) {
  if (!confirm(`Remove ${value} from the watchlist?`)) return;
  try { await fetch(`${API}/api/watch/${id}`, { method: 'DELETE' }); } catch (e) {}
  fetchWatch();
}

async function markWatchSeen() {
  try { await fetch(`${API}/api/watch/seen`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }); } catch (e) {}
  fetchWatch();
}

// Pick the kind from what is typed: @X is a group, something call-shaped is a callsign
document.addEventListener('input', e => {
  if (e.target.id !== 'watch-value') return;
  const v = e.target.value.trim().toUpperCase(), k = document.getElementById('watch-kind');
  if (v.startsWith('@')) k.value = 'group';
  else if (/^[A-Z0-9]{1,3}[0-9][A-Z]{1,4}(\/[A-Z0-9]+)?$/.test(v)) k.value = 'call';
  else if (v.length > 1 && k.value !== 'keyword' && !/[0-9]/.test(v)) k.value = 'keyword';
});

setInterval(fetchWatch, 10000);

// ── HEARTBEAT: the heart next to your callsign ─────────────
let _hb = null;
let _hbLastAckKey = null;
let _hbSnoozeUntil = 0;

function toggleHbBox(show) {
  const box = document.getElementById('hb-box');
  const open = show === undefined ? box.style.display === 'none' : show;
  box.style.display = open ? '' : 'none';
  if (open) { document.getElementById('qsy-box').style.display = 'none'; renderHb(); fetchHb(); }
}

async function fetchHb() {
  try { const r = await fetch(`${API}/api/hb`); if (!r.ok) return; _hb = await r.json(); } catch (e) { return; }
  renderHb();
  // A repeat heartbeat is due: ask (never send by itself)
  if (_hb.due && !_txPending && Date.now() > _hbSnoozeUntil && !_replayNow) prepareHb(true);
}

function renderHb() {
  const d = _hb;
  if (!d) return;
  const heart = document.getElementById('hb-heart');
  const recentMin = d.last_sent_at ? (Date.now() - new Date(d.last_sent_at)) / 60000 : Infinity;
  const live = recentMin < Math.max(30, (d.settings.repeat_min || 0) * 1.5);
  heart.firstChild.textContent = live || d.settings.repeat_min ? '♥' : '♡';
  heart.classList.toggle('on', live || !!d.settings.repeat_min);
  heart.classList.toggle('due', !!d.due);
  heart.classList.toggle('quiet', !!d.quiet_since);
  document.getElementById('hb-acks').textContent = live && d.last_acks ? d.last_acks : '';
  const key = d.recent.length ? `${d.recent[0].ts}:${d.recent[0].answered_by}` : null;
  if (_hbLastAckKey && key && key !== _hbLastAckKey && d.recent[0].answered_by) {
    heart.classList.remove('pulse'); void heart.offsetWidth; heart.classList.add('pulse');
  }
  _hbLastAckKey = key;
  heart.title = `Heartbeat: ${d.last_sent_at ? 'last ' + fmtAge(d.last_sent_at) + (d.last_acks ? `, ${d.last_acks} acknowledged` : '') : 'none sent yet'}` +
    (d.settings.repeat_min ? ` · repeat every ${d.settings.repeat_min} min` : '') + '. Click for options.';
  if (d.quiet_since) heart.title = `Quiet mode since ${_utcHM(d.quiet_since)}: heartbeat prompts paused (Tactical > Net log to restore). ` + heart.title;
  if (document.getElementById('hb-box').style.display === 'none') return;
  document.getElementById('hb-text').textContent = d.text || '';
  document.getElementById('hb-send').disabled = !d.text;
  const rs = document.getElementById('hb-repeat');
  rs.innerHTML = d.repeat_choices.map(m => `<option value="${m}">${m ? 'every ' + m + ' min' : 'off'}</option>`).join('');
  rs.value = String(d.settings.repeat_min);
  document.getElementById('hb-grid').value = String(d.settings.grid_chars);
  document.getElementById('hb-status').textContent = d.error ? d.error
    : (d.settings.repeat_min ? `Next ${d.due ? 'due now' : 'at ' + _utcHM(d.next_at)}; you confirm each one. ` : '') +
      'Heartbeats from JS8Call\'s own HB timer count here too.';
  document.getElementById('hb-recent').innerHTML = d.recent.length ? d.recent.map(it => {
    const st = it.status === 'answered' ? `<span class="rp-st answered">${it.answered_by} ack</span>`
      : it.status === 'waiting' ? '<span class="rp-st waiting">waiting…</span>' : '<span class="rp-st none">no ack</span>';
    const acks = it.replies.map(x => `<span class="rp-chip" title="you hear them ${_snrTxt(x.you_hear_them)}" onclick="selectStation('${escHtml(x.call)}')">${escHtml(x.call)} <span style="color:var(--text-mute)">${_snrTxt(x.they_hear_you)}</span></span>`).join('');
    return `<div class="rp-card"><div class="rp-top"><span class="tac-meta">${_utcHM(it.ts)}${it.band ? ' · ' + escHtml(it.band) : ''}</span>${st}
      <span class="tac-meta" style="margin-left:auto;">${fmtAge(it.ts)}</span></div>${acks ? `<div class="rp-replies">${acks}</div>` : ''}</div>`;
  }).join('') : '<div class="tac-meta">No heartbeats yet.</div>';
}

async function saveHb(patch) {
  try {
    const r = await fetch(`${API}/api/hb/settings`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch) });
    if (!r.ok) { const j = await r.json().catch(() => ({})); alert(typeof j.detail === 'string' ? j.detail : 'Could not save'); }
  } catch (e) {}
  fetchHb();
}

async function prepareHb(repeat) {
  try {
    const r = await fetch(`${API}/api/hb/prepare`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ repeat }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { if (!repeat) alert(typeof j.detail === 'string' ? j.detail : 'Cannot prepare'); else _hbSnoozeUntil = Date.now() + 5 * 60000; return; }
    openTxModal(j, null);
    _txPending.hb = repeat;
    document.getElementById('txm-title').textContent = repeat ? 'Heartbeat due. Transmit?' : 'Send a heartbeat?';
    document.getElementById('txm-skip').style.display = repeat ? '' : 'none';
  } catch (e) {}
}

// ── FREQUENCY CHANGE from the station card (confirmed like every change) ──
let _curDialHz = null;

function toggleQsyBox(show) {
  const box = document.getElementById('qsy-box');
  const open = show === undefined ? box.style.display === 'none' : show;
  box.style.display = open ? '' : 'none';
  if (open) { document.getElementById('hb-box').style.display = 'none'; fetchQsyRecent(); setTimeout(() => document.getElementById('qsy-freq').focus(), 0); }
}

async function fetchQsyRecent() {
  let d;
  try { const r = await fetch(`${API}/api/rig/recent`); if (!r.ok) return; d = await r.json(); } catch (e) { return; }
  document.getElementById('qsy-recent').innerHTML = d.items.length ? d.items.map(f =>
    `<span class="qsy-chip ${f.dial_hz === _curDialHz ? 'cur' : ''}">
       <span class="go" onclick="prepareManualQsy('${f.dial_hz}hz')" title="Change to ${escHtml(f.mhz)} (${escHtml(f.band || '')})">${escHtml(f.mhz.replace(' MHz', ''))}</span>
       <span class="x" onclick="forgetQsy(${f.dial_hz})" title="Remove from the list">×</span></span>`).join('')
    : '<span class="tac-meta">Frequencies you change to are remembered here.</span>';
}

async function forgetQsy(hz) {
  try { await fetch(`${API}/api/rig/recent/${hz}`, { method: 'DELETE' }); } catch (e) {}
  fetchQsyRecent();
}

async function prepareManualQsy(freq) {
  if (!String(freq || '').trim()) { document.getElementById('qsy-freq').focus(); return; }
  try {
    const r = await fetch(`${API}/api/rig/prepare-qsy`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ freq: String(freq) }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { alert(typeof j.detail === 'string' ? j.detail : 'Cannot change frequency'); return; }
    openNetModal(j, null);
  } catch (e) { alert('Could not reach the tracker'); }
}
