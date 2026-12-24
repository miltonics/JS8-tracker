// 04-tactical.js: Tactical console tabs and panel buttons, held traffic, transmit composer, SNR row.
// Classic script: shares globals with the other files, loaded in number order.

// ── TACTICAL PANELS (TRAFFIC, SDR, NETS, MY STATION, PROPAGATION) ───────
// Five panels, each opened from its own button in the Panels row; any of them can be
// open at once. Each remembers its tab across reloads; ?tab=coverage opens that one.
const TAC_GROUPS = ['traffic', 'sdr', 'nets', 'mine', 'prop'];
let _tacGroupLast = {};
try { _tacGroupLast = JSON.parse(localStorage.getItem('js8t_tac_group_last') || '{}') || {}; } catch (e) {}
// Before v0.9.28 there was one console with one remembered tab: keep that tab in its panel
try {
  const oldTab = localStorage.getItem('js8t_tac_tab');
  if (oldTab) {
    const el = document.querySelector(`.tac-tab[data-tactab="${oldTab}"]`);
    if (el && !_tacGroupLast[el.dataset.group]) _tacGroupLast[el.dataset.group] = oldTab;
    localStorage.setItem('js8t_tac_group_last', JSON.stringify(_tacGroupLast));
  }
} catch (e) {}
let _tacTab = new URLSearchParams(location.search).get('tab') || '';     // only for the start-up ?tab=

function _tacGroupOf(tab) {
  const el = document.querySelector(`.tac-tab[data-tactab="${tab}"]`);
  return el ? el.dataset.group : null;
}

// Is this tab on screen: the tab chosen in its panel, and that panel open?
function tacShowing(tab) {
  const g = _tacGroupOf(tab);
  return !!(g && _settings.panelsVisible[g] && _tacGroupLast[g] === tab);
}

function _tacShowTab(group, tab) {
  _tacGroupLast[group] = tab;
  const panel = document.getElementById('panel-' + group);
  if (!panel) return;
  panel.querySelectorAll('.tac-tab').forEach(el => el.classList.toggle('active', el.dataset.tactab === tab));
  panel.querySelectorAll('.tac-view').forEach(el => el.classList.toggle('active', el.id === 'tac-view-' + tab));
}

function switchTacTab(tab) {
  let group = _tacGroupOf(tab);
  if (!group) { tab = 'digest'; group = 'traffic'; }
  _tacShowTab(group, tab);
  try { localStorage.setItem('js8t_tac_group_last', JSON.stringify(_tacGroupLast)); } catch (e) {}
  if (!_settings.panelsVisible[group]) {                  // asked for from elsewhere: open its panel
    _settings.panelsVisible[group] = true;
    _applyPanelVisible(group, true);
  }
  fetchTactical(true);
}

// Each panel shows its remembered tab (or its first) without opening it
function initTacPanels() {
  TAC_GROUPS.forEach(g => {
    const want = _tacGroupLast[g] && document.querySelector(`#panel-${g} .tac-tab[data-tactab="${_tacGroupLast[g]}"]`);
    const first = document.querySelector(`#panel-${g} .tac-tab`);
    if (want || first) _tacShowTab(g, (want || first).dataset.tactab);
  });
  if (_tacTab && _tacGroupOf(_tacTab)) switchTacTab(_tacTab);
}

// A panel button shows the sum of its tabs' badges (red if any of them is red).
// Traffic's button keeps the digest count instead.
function updateTacGroupBadges() {
  document.querySelectorAll('[data-groupbadge]').forEach(b => {
    const g = b.dataset.groupbadge;
    let n = 0, emerg = false;
    document.querySelectorAll(`.tac-tab[data-group="${g}"] .tac-badge:not(.hidden)`).forEach(x => {
      const v = parseInt(x.textContent, 10);
      n += isNaN(v) ? 1 : v;
      if (x.classList.contains('emerg')) emerg = true;
    });
    b.textContent = n;
    b.classList.toggle('hidden', !n);
    b.classList.toggle('emerg', emerg);
  });
}
document.querySelectorAll('.tac-panel .tac-tabs').forEach(el => new MutationObserver(updateTacGroupBadges).observe(el,
  { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['class'] }));

function openNetInTactical(name) {
  _tacSelectedNet = name;
  switchTacTab('nets');
}

let _tacInboxKind = 'all';
let _tacInboxCall = '';
let _tacReportType = 'ALL';
let _tacSelectedNet = null;
let _tacDigestData = null;
let _tacInboxData = null;
let _tacReportsData = null;
let _tacNetsData = [];

function _tacQueryParams(extra = {}) {
  const params = new URLSearchParams();
  params.set('minutes', String(activeWindowMin || 360));
  const bandParam = getActiveBandParam();
  if (bandParam) params.set('band', bandParam);
  Object.entries(extra).forEach(([k, v]) => {
    if (v !== null && v !== undefined && v !== '') params.set(k, String(v));
  });
  return params.toString();
}

function setInboxKind(kind, el) {
  _tacInboxKind = kind;
  document.querySelectorAll('[data-sfkind]').forEach(p => p.classList.remove('active'));
  if (el) el.classList.add('active');
  fetchTacInbox();
}

function renderInboxFilterCall(val) {
  _tacInboxCall = (val || '').trim().toUpperCase();
  fetchTacInbox();
}

function setReportFilter(rtype, el) {
  _tacReportType = rtype;
  document.querySelectorAll('[data-rtype]').forEach(p => p.classList.remove('active'));
  if (el) el.classList.add('active');
  fetchTacReports();
}

async function fetchTactical(forceAll = false) {
  try {
    await fetchTacDigest();
    if (forceAll || tacShowing('inbox'))   await fetchTacInbox();
    if (forceAll || tacShowing('reports')) await fetchTacReports();
    if (forceAll || tacShowing('nets'))    await fetchTacNets();
    await fetchTacTeam();
    if (forceAll || tacShowing('held'))    await fetchTacHeld();
    if (forceAll)                          await fetchMesh();
    if (forceAll)                          await fetchSdr();
    if (forceAll || tacShowing('prop'))    await fetchProp();
    if (forceAll || tacShowing('send'))    await loadTxTab();
    if (forceAll || tacShowing('qsy'))     await fetchNets();
    await fetchMail();
    if (forceAll || tacShowing('send')) { await fetchSnrRecent(); await fetchReplies(); }
    if (forceAll || tacShowing('coverage')) await fetchCoverage();
    if (forceAll || tacShowing('forms')) await fetchForms();
    if (forceAll || tacShowing('statrep')) await fetchStatReps();
    if (tacShowing('health')) await fetchHealth(true);
    await fetchNetLog();
    await fetchWatch();
  } catch (e) {}
}

async function fetchTacDigest() {
  const r = await fetch(`${API}/api/tactical/digest?${_tacQueryParams()}`);
  if (!r.ok) return;
  _tacDigestData = await r.json();
  _updateTacBadge(_tacDigestData.summary);
  renderTacDigest();
}

async function fetchTacInbox() {
  const q = _tacQueryParams({
    kind: _tacInboxKind,
    call: _tacInboxCall,
  });
  const r = await fetch(`${API}/api/tactical/inbox?${q}`);
  if (!r.ok) return;
  _tacInboxData = await r.json();
  renderTacInbox();
}

async function fetchTacReports() {
  const q = _tacQueryParams({ report_type: _tacReportType });
  const r = await fetch(`${API}/api/tactical/reports?${q}`);
  if (!r.ok) return;
  _tacReportsData = await r.json();
  renderTacReports();
}

async function fetchTacNets() {
  const r = await fetch(`${API}/api/tactical/nets?${_tacQueryParams()}`);
  if (!r.ok) return;
  _tacNetsData = await r.json();
  if (!_tacSelectedNet && _tacNetsData.length) {
    _tacSelectedNet = _tacNetsData[0].name;
  } else if (_tacSelectedNet && !_tacNetsData.some(n => n.name === _tacSelectedNet)) {
    _tacSelectedNet = _tacNetsData.length ? _tacNetsData[0].name : null;
  }
  renderTacNets();
}

function _updateTacBadge(summary) {
  const badge = document.getElementById('tac-badge');
  if (!badge || !summary) return;
  const total = (summary.emergency_count || 0) + (summary.report_count || 0) + (summary.msg_count || 0) + (summary.bulletin_count || 0);
  if (total === 0) {
    badge.classList.add('hidden');
    badge.classList.remove('emerg');
    return;
  }
  badge.textContent = summary.emergency_count > 0 ? `!${summary.emergency_count}` : String(total);
  badge.classList.remove('hidden');
  badge.classList.toggle('emerg', (summary.emergency_count || 0) > 0);
}

// ── HELD TRAFFIC (overheard store and forward) ───────────
// ── TRANSMIT: report composer + confirmation ──────────────
// Every transmission goes through the confirm dialog: /api/tx/prepare returns
// the exact text and a single-use token; only confirmTx() redeems it.
let _txForms = null;
let _txMy = {};
let _txPending = null;           // {token, expires_at, scheduleId}
let _txCountdown = null;
let _txPreviewTimer = null;
const _txSnoozed = {};           // schedule id -> ms until which we don't ask again
const TX_STATE_KEY = 'js8t_tx_state';

function _txLinkText(link) {
  if (!link || link.state === 'never') return ['JS8Call link: not heard yet. Is JS8Call running with UDP reporting to 2239?', 'var(--red)'];
  if (link.state === 'stale') return [`JS8Call link: nothing for ${link.age_seconds}s. Is JS8Call still running?`, 'var(--amber)'];
  return [`JS8Call link: OK (heard ${link.age_seconds}s ago)`, 'var(--green)'];
}

function _showTxLink(link) {
  const el = document.getElementById('tx-link');
  if (!el) return;
  const [t, c] = _txLinkText(link);
  el.textContent = t; el.style.color = c;
}

async function testTxLink() {
  const el = document.getElementById('tx-link');
  el.textContent = 'Asking JS8Call…'; el.style.color = 'var(--text-mute)';
  try {
    const j = await (await fetch(`${API}/api/tx/link-test`, { method: 'POST' })).json();
    el.textContent = j.ok ? `JS8Call answered: ${j.callsign} (${j.ms} ms). Commands get through.` : j.detail;
    el.style.color = j.ok ? 'var(--green)' : 'var(--red)';
  } catch (e) { el.textContent = 'Could not reach the tracker'; el.style.color = 'var(--red)'; }
}

async function loadTxTab() {
  if (!_txForms) {
    const r = await fetch(`${API}/api/tx/forms`);
    if (!r.ok) return;
    const d = await r.json();
    _txForms = d.forms;
    _txMy = d;
    const sel = document.getElementById('tx-type');
    sel.innerHTML = _txForms.map(f => `<option value="${f.tag}">${escHtml(f.label)}</option>`).join('');
    let st = {};
    try { st = JSON.parse(localStorage.getItem(TX_STATE_KEY) || '{}'); } catch (e) {}
    document.getElementById('tx-to').value = st.to || '';
    if (st.type) sel.value = st.type;
    renderTxFields(st.values && st.values[sel.value]);
    txChanged();
  } else {
    try { const r = await fetch(`${API}/api/tx/forms`); if (r.ok) _txMy = await r.json(); } catch (e) {}
  }
  _showTxLink(_txMy.link);
  const groups = [...new Set((_groups || []).map(g => g.name).filter(Boolean))];
  document.getElementById('tx-dest-list').innerHTML = groups.map(g => `<option value="${escHtml(g)}">`).join('');
  await Promise.all([fetchTxSchedule(), fetchTxLog()]);
}

function _txForm() { return (_txForms || []).find(f => f.tag === document.getElementById('tx-type').value); }

function renderTxFields(saved) {
  const form = _txForm();
  if (!form) return;
  saved = saved || {};
  document.getElementById('tx-fields').innerHTML = form.fields.map(f => {
    const id = `tx-f-${f.key}`;
    const v = saved[f.key] != null ? saved[f.key] : (f.kind === 'time' ? 'NOW' : '');
    let input;
    if (f.kind === 'choice') {
      input = `<select class="tac-input" id="${id}" onchange="txChanged()"><option value=""></option>` +
        f.options.map(o => `<option ${o === v ? 'selected' : ''}>${o}</option>`).join('') + `</select>`;
    } else {
      input = `<input class="tac-input" id="${id}" value="${escHtml(v)}" placeholder="${escHtml(f.hint || (f.kind === 'location' ? 'Grid, MGRS or lat,lon' : f.kind === 'time' ? 'NOW, or DDHHMMZ' : ''))}"
        style="flex:1;min-width:120px;text-transform:uppercase;" oninput="txChanged()">`;
      if (f.kind === 'location') input += `<button class="tac-btn" onclick="txFill('${id}', 'grid')" title="Use my grid">My grid</button>`;
      if (f.kind === 'time') input += `<button class="tac-btn" onclick="txFill('${id}', 'now')" title="Stamp the time it is sent">NOW</button>`;
    }
    return `<div class="tx-row"><label class="tx-lbl">${escHtml(f.label)}</label>${input}</div>`;
  }).join('');
}

function txFill(id, what) {
  const el = document.getElementById(id);
  if (what === 'grid') el.value = _txMy.my_grid || '';
  if (what === 'now') el.value = 'NOW';
  txChanged();
}

function collectTx() {
  const form = _txForm();
  const values = {};
  if (form) form.fields.forEach(f => {
    const el = document.getElementById(`tx-f-${f.key}`);
    if (el && el.value.trim()) values[f.key] = el.value.trim();
  });
  return { to: document.getElementById('tx-to').value.trim().toUpperCase(),
           report_type: form ? form.tag : '', values };
}

function txChanged() {
  const body = collectTx();
  let st = {};
  try { st = JSON.parse(localStorage.getItem(TX_STATE_KEY) || '{}'); } catch (e) {}
  st.to = body.to; st.type = body.report_type;
  st.values = st.values || {}; st.values[body.report_type] = body.values;
  try { localStorage.setItem(TX_STATE_KEY, JSON.stringify(st)); } catch (e) {}
  clearTimeout(_txPreviewTimer);
  _txPreviewTimer = setTimeout(previewTx, 300);
}

async function previewTx() {
  const el = document.getElementById('tx-preview');
  const est = document.getElementById('tx-est');
  const body = collectTx();
  if (!body.to) { el.textContent = 'Enter who it is for: @GROUP or a callsign'; el.className = 'tx-preview err'; est.textContent = ''; return; }
  try {
    const r = await fetch(`${API}/api/tx/encode`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const j = await r.json();
    if (!r.ok) { el.textContent = typeof j.detail === 'string' ? j.detail : 'Not valid yet'; el.className = 'tx-preview err'; est.textContent = ''; return; }
    el.textContent = j.on_air; el.className = 'tx-preview';
    est.textContent = _txEstText(j);
  } catch (e) {}
}

function _txEstText(j) {
  const e = j.estimate;
  return `About ${e.frames} frame${e.frames > 1 ? 's' : ''}, ~${e.seconds}s at ${e.speed}${e.speed_known ? '' : ' (speed not reported)'}` +
    (j.band ? ` · on ${j.band}` : '');
}

async function reviewTx() {
  try {
    const r = await fetch(`${API}/api/tx/prepare`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(collectTx()) });
    const j = await r.json();
    if (!r.ok) { const el = document.getElementById('tx-preview'); el.textContent = typeof j.detail === 'string' ? j.detail : 'Not valid'; el.className = 'tx-preview err'; return; }
    openTxModal(j, null);
  } catch (e) {}
}

function _txModalButtons(kind) {
  document.getElementById('txm-send').textContent =
    kind === 'net' || kind === 'quiet' ? 'Change now' : kind === 'post' ? 'Store in JS8Call' : 'Transmit now';
  document.getElementById('txm-box').style.display = kind === 'tx' ? '' : 'none';
  document.getElementById('txm-box').textContent = 'Put in JS8Call box';
  document.getElementById('txm-halted').style.display = 'none';
  document.getElementById('txm-halt').style.display = 'none';
  document.getElementById('txm-js8').innerHTML = '';
  document.getElementById('txm-noask-row').style.display = kind === 'tx' ? '' : 'none';
  document.getElementById('txm-noask').checked = false;
}

// Frequency / speed change confirmation (net switcher)
function openNetModal(j, due) {
  _txPending = { token: j.token, expires_at: j.expires_at, kind: 'net', due };
  _txModalButtons('net');
  document.getElementById('txm-title').textContent = j.title;
  document.querySelector('#tx-modal .tx-modal-box > .tac-meta').textContent = j.quiet ? 'JS8Call will change (frequency and settings; nothing is transmitted):' : 'JS8Call will change:';
  document.getElementById('txm-onair').textContent = j.changes.length
    ? j.changes.map(c => `${c.what.padEnd(7)} ${c.from}  →  ${c.to}`).join('\n') : '(nothing to change)';
  document.getElementById('txm-meta').textContent = [j.group_name, j.notes].filter(Boolean).join(' · ');
  document.getElementById('txm-warn').innerHTML = (j.warnings || []).map(escHtml).join('<br>');
  document.getElementById('txm-err').textContent = '';
  document.getElementById('txm-skip').style.display = due ? '' : 'none';
  document.getElementById('txm-send').disabled = false;
  document.getElementById('tx-modal').classList.add('visible');
  _startTxCountdown();
}

function _startTxCountdown() {
  clearInterval(_txCountdown);
  _txCountdown = setInterval(() => {
    if (!_txPending) { clearInterval(_txCountdown); return; }
    const left = Math.round((new Date(_txPending.expires_at) - Date.now()) / 1000);
    if (left <= 0) {
      clearInterval(_txCountdown);
      document.getElementById('txm-err').textContent = 'This confirmation expired. Cancel and try again.';
      ['txm-send', 'txm-box'].forEach(id => document.getElementById(id).disabled = true);
    }
  }, 1000);
}

function openTxModal(j, scheduleId, label, due) {
  _txPending = { token: j.token, expires_at: j.expires_at, scheduleId, due };
  _txModalButtons('tx');
  document.querySelector('#tx-modal .tx-modal-box > .tac-meta').textContent = 'JS8Call will send this on air:';
  const isAgn = (j.source || '').startsWith('agn:');
  document.getElementById('txm-title').textContent = scheduleId
    ? `Scheduled report due${label ? ': ' + label : ''}. Transmit?`
    : isAgn ? `Ask ${j.call}${j.likely ? ' (likely sender)' : ''} to repeat?`
    : (j.source || '').startsWith('snr-ask:') ? `Ask ${j.on_air.split(' ')[1]} how they hear you?`
    : (j.source || '').startsWith('snr-tell:') ? `Send ${j.on_air.split(' ')[1]} their SNR?`
    : (j.source || '').startsWith('query:') ? 'Check for messages?'
    : (j.source || '').startsWith('netack:') ? `Acknowledge ${j.calls.length} check-in${j.calls.length === 1 ? '' : 's'}?` : 'Transmit this report?';
  document.getElementById('txm-onair').textContent = j.on_air;
  document.getElementById('txm-meta').textContent = _txEstText(j);
  const warns = [...(j.warnings || [])];
  if (j.link.state !== 'ok') warns.push(_txLinkText(j.link)[0]);
  if (!j.band) warns.push('Band unknown: check JS8Call is on the frequency you want.');
  document.getElementById('txm-warn').innerHTML = warns.map(escHtml).join('<br>');
  document.getElementById('txm-err').textContent = '';
  document.getElementById('txm-skip').style.display = (scheduleId || due) ? '' : 'none';
  ['txm-send', 'txm-box'].forEach(id => document.getElementById(id).disabled = false);
  document.getElementById('tx-modal').classList.add('visible');
  _startTxCountdown();
  checkJs8ForTx();
}

// Before transmitting: what's in JS8Call's box, is Auto reply on, and is an
// earlier send of ours still waiting in JS8Call's queue (then sending is refused).
async function checkJs8ForTx() {
  const p = _txPending;
  const el = document.getElementById('txm-js8');
  const send = document.getElementById('txm-send'), box = document.getElementById('txm-box');
  document.getElementById('txm-halted').style.display = 'none';
  document.getElementById('txm-halt').style.display = 'none';
  send.textContent = 'Transmit now'; box.textContent = 'Put in JS8Call box';
  el.innerHTML = 'Checking JS8Call…';
  send.disabled = box.disabled = true;
  let c;
  try {
    const r = await fetch(`${API}/api/tx/check`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: p.token, mode: 'send' }) });
    c = await r.json().catch(() => ({}));
    if (_txPending !== p) return;
    if (!r.ok) { el.textContent = typeof c.detail === 'string' ? c.detail : 'Could not check JS8Call.'; return; }
  } catch (e) { if (_txPending === p) el.textContent = 'Could not reach the tracker.'; return; }
  p.check = c;
  const lines = [];
  if (c.blocked) lines.push(`<span style="color:var(--red)">${escHtml(c.blocked)}</span>`);
  lines.push(...c.warnings.map(w => `<span style="color:var(--amber)">${escHtml(w)}</span>`));
  if (!lines.length) lines.push(`<span style="color:var(--green)">JS8Call's box is empty${c.queue === 0 ? ', its queue is empty,' : ''} and nothing of ours is waiting.</span>`);
  el.innerHTML = lines.join('<br>');
  if (c.blocked) {
    document.getElementById(c.can_halt ? 'txm-halt' : 'txm-halted').style.display = '';
    return;                                 // both stay disabled: no stacking
  }
  send.disabled = box.disabled = false;
  if (c.box_busy) {
    send.textContent = 'Send anyway (waits in JS8Call)';
    box.textContent = 'Replace box text';
  } else if (_settings.skipTxConfirm && !p.kind) {
    el.innerHTML += '<br><span class="tac-meta">Sending without asking (Settings > Confirm before transmitting).</span>';
    confirmTx('send');                      // asking is off and JS8Call is clear
  }
}

// Halt in JS8Call through its API (3.0.3+), after asking. Same as its Halt button:
// stops a transmission and clears its box. JS8Call keeps its queue and loads the
// next message from it, so the dialog shows what's left afterwards.
async function js8Halt() {
  let q = null;
  try { const r = await fetch(`${API}/api/tx/waiting`); if (r.ok) q = await r.json(); } catch (e) {}
  const left = q && q.queue ? `\n\nJS8Call has ${q.queue} more message${q.queue > 1 ? 's' : ''} queued: it loads the next one after the Halt (press Halt again to drop that too).` : '';
  if (!confirm('Halt JS8Call now?\n\nSame as pressing Halt in JS8Call: stops the radio if it is transmitting and clears JS8Call\'s message box.' + left)) return;
  let msg;
  try {
    const r = await fetch(`${API}/api/js8call/halt`, { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    msg = r.ok ? `Halted. ${j.held_text || ''} ${j.waiting.length ? j.waiting.length + ' of ours still waiting.' : 'Nothing of ours is waiting.'}`
               : (typeof j.detail === 'string' ? j.detail : 'Halt failed');
  } catch (e) { msg = 'Could not reach the tracker.'; }
  const held = document.getElementById('tx-log-held');
  if (held) held.textContent = msg;
  fetchTxLog();
  if (_txPending && !_txPending.kind) { await checkJs8ForTx(); document.getElementById('txm-err').textContent = msg; }
}

async function txHalted() {
  if (!confirm('Only after pressing Halt in JS8Call: stop counting the waiting message(s) as queued there?')) return;
  await fetch(`${API}/api/tx/waiting/clear`, { method: 'POST' }).catch(() => {});
  fetchTxLog();
  if (_txPending && !_txPending.kind) checkJs8ForTx();
}

function closeTxModal(cancelled) {
  if (cancelled && _txPending && _txPending.scheduleId) _txSnoozed[_txPending.scheduleId] = Date.now() + 5 * 60000;
  if (cancelled && _txPending && _txPending.due) _netSnoozed[_dueKey(_txPending.due)] = Date.now() + 5 * 60000;
  if (cancelled && _txPending && _txPending.hb) _hbSnoozeUntil = Date.now() + 5 * 60000;
  _txPending = null;
  clearInterval(_txCountdown);
  document.getElementById('tx-modal').classList.remove('visible');
}

async function confirmTx(mode) {
  if (!_txPending) return;
  if (_txPending.kind === 'net') return confirmNet();
  if (_txPending.kind === 'post') return confirmPost();
  if (_txPending.kind === 'quiet') return confirmQuiet();
  ['txm-send', 'txm-box'].forEach(id => document.getElementById(id).disabled = true);
  if (document.getElementById('txm-noask').checked) setTxConfirm(false);
  try {
    const r = await fetch(`${API}/api/tx/send`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: _txPending.token, mode, box_ok: !!(_txPending.check && _txPending.check.box_busy) }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) {
      if (r.status === 409 && _txPending && !/already used|expired/.test(j.detail || '')) {
        checkJs8ForTx();                    // JS8Call changed since the check: show it again
        document.getElementById('txm-err').textContent = typeof j.detail === 'string' ? j.detail : 'Not sent';
        return;
      }
      document.getElementById('txm-err').textContent = (typeof j.detail === 'string' ? j.detail : 'Send failed') + ' Cancel and review again.';
      return;
    }
    closeTxModal(false);
    fetchTxLog(); fetchTxSchedule(); setTimeout(fetchHb, 1000);
  } catch (e) {
    document.getElementById('txm-err').textContent = 'Could not reach the tracker.';
  }
}

async function skipTxSchedule() {
  if (_txPending && _txPending.hb) {
    await fetch(`${API}/api/hb/skip`, { method: 'POST' });
    closeTxModal(false);
    fetchHb();
    return;
  }
  if (_txPending && _txPending.due) {
    const d = _txPending.due;
    await fetch(`${API}/api/nets/skip`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ plan_id: d.plan_id, action: d.action, occurrence: d.occurrence || null }) });
    closeTxModal(false);
    fetchNets();
    return;
  }
  if (!_txPending || !_txPending.scheduleId) return;
  await fetch(`${API}/api/tx/schedule/${_txPending.scheduleId}/skip`, { method: 'POST' });
  closeTxModal(false);
  fetchTxSchedule();
}

async function addTxSchedule() {
  const body = collectTx();
  const first = document.getElementById('tx-first').value;
  if (!first) { alert('Pick when it should first be due'); return; }
  body.first_at = new Date(first).toISOString();
  body.repeat_minutes = parseInt(document.getElementById('tx-repeat').value) || 0;
  body.label = document.getElementById('tx-label').value.trim() || null;
  const r = await fetch(`${API}/api/tx/schedule`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) { alert(typeof j.detail === 'string' ? j.detail : 'Could not schedule'); return; }
  document.getElementById('tx-label').value = '';
  fetchTxSchedule();
}

async function deleteTxSchedule(id) {
  if (!confirm('Delete this schedule?')) return;
  await fetch(`${API}/api/tx/schedule/${id}`, { method: 'DELETE' });
  fetchTxSchedule();
}

async function fetchTxSchedule() {
  let d;
  try { const r = await fetch(`${API}/api/tx/schedule`); if (!r.ok) return; d = await r.json(); } catch (e) { return; }
  _showTxLink(d.link);
  const list = document.getElementById('tx-sched-list');
  if (list) {
    document.getElementById('tx-sched-count').textContent = d.items.length || '';
    list.innerHTML = d.items.length ? d.items.map(s => {
      const due = new Date(s.next_due);
      return `<div class="tx-item"><div class="tx-row" style="margin:0;">
          <span>${escHtml(s.label || (s.report_type + ' → ' + s.to_dest))}</span>
          <span class="tac-meta">${s.due ? '<span style="color:var(--amber)">due now</span>' : 'next ' + due.toLocaleString([], {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit'})}
            · ${s.repeat_minutes ? 'every ' + s.repeat_minutes + ' min' : 'once'}</span>
          <button class="tac-btn" style="margin-left:auto;" onclick="deleteTxSchedule(${s.id})">Delete</button></div></div>`;
    }).join('') : '<div class="tac-meta" style="padding:4px 0;">None</div>';
  }
  // Ask about the first due schedule (one dialog at a time)
  if (_txPending || document.getElementById('tx-modal').classList.contains('visible')) return;
  const next = d.due.find(s => !(_txSnoozed[s.id] > Date.now()));
  if (!next) return;
  try {
    const r = await fetch(`${API}/api/tx/prepare`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ schedule_id: next.id }) });
    if (!r.ok) return;
    openTxModal(await r.json(), next.id, next.label || `${next.report_type} → ${next.to_dest}`);
  } catch (e) {}
}

async function fetchTxLog() {
  const el = document.getElementById('tx-log-list');
  if (!el) return;
  let rows;
  try { const r = await fetch(`${API}/api/tx/log?limit=15`); if (!r.ok) return; rows = await r.json(); } catch (e) { return; }
  let anyWaiting = false;
  el.innerHTML = rows.length ? rows.map(t => {
    const ok = t.result === 'sent';
    const waiting = ok && t.mode === 'send' && !t.keyed_at && !t.cleared_at && Date.now() - new Date(t.sent_at) < 24 * 3600e3;
    if (waiting) anyWaiting = true;
    const state = !ok ? `<span style="color:var(--red)">${escHtml(t.result)}</span>`
      : t.mode === 'box' ? 'put in JS8Call box' : t.mode === 'qsy' ? 'frequency change' : t.mode === 'post' ? 'stored for pickup'
      : t.keyed_at ? '<span style="color:var(--green)">went out</span>'
      : waiting ? '<span style="color:var(--amber)" title="JS8Call has it queued and hasn\'t sent it: its box may have text in it. Halt in JS8Call drops it.">waiting in JS8Call</span>'
      : t.cleared_at ? '<span title="Not seen going out: halted, or JS8Call sent it without the tracker seeing">not seen going out</span>' : 'sent to JS8Call';
    return `<div class="tx-item"><div class="mono">${escHtml(t.text)}</div>
      <div class="tac-meta">${fmtAge(t.sent_at)} · ${state}${t.source !== 'composer' ? ' · ' + escHtml(t.source) : ''}</div></div>`;
  }).join('') : '<div class="tac-meta" style="padding:4px 0;">Nothing yet</div>';
  const hb = document.getElementById('tx-log-halted'), hj = document.getElementById('tx-log-halt');
  if (!anyWaiting) {
    if (hb) hb.style.display = 'none';
    if (hj) hj.style.display = 'none';
    return;
  }
  // Something waits: ask JS8Call what it holds (settles the list), at most every 20 s
  if (Date.now() - _txWaitCheckAt < 20000) return;
  _txWaitCheckAt = Date.now();
  let w;
  try { const r = await fetch(`${API}/api/tx/waiting`); if (!r.ok) return; w = await r.json(); } catch (e) { return; }
  if (!w.waiting.length) { _txWaitCheckAt = 0; return fetchTxLog(); }
  if (hb) hb.style.display = w.can_halt ? 'none' : '';
  if (hj) hj.style.display = w.can_halt ? '' : 'none';
  const held = document.getElementById('tx-log-held');
  if (held && w.held_text) held.textContent = w.held_text;
}
let _txWaitCheckAt = 0;

// ── SNR quick row (Send tab): @GROUP SNR? by default, or a callsign ──
const SNR_DEST_KEY = 'js8t_snr_dest';
const SNR_CALL = '__call__';
let _snrRecent = [];

function _snrTarget() {
  const d = document.getElementById('snr-dest').value;
  return d === SNR_CALL ? (document.getElementById('snr-to').value || '').trim().toUpperCase() : d;
}

function fillSnrDest() {
  const sel = document.getElementById('snr-dest');
  const saved = localStorage.getItem(SNR_DEST_KEY) || '';
  const cur = sel.value || saved;
  const groups = [...new Set((_groups || []).map(g => g.name).filter(Boolean))];
  if (cur && cur !== SNR_CALL && !groups.includes(cur)) groups.unshift(cur);
  sel.innerHTML = groups.map(g => `<option value="${escHtml(g)}">${escHtml(g)}</option>`).join('') +
    `<option value="${SNR_CALL}">Callsign…</option>`;
  sel.value = cur && [...sel.options].some(o => o.value === cur) ? cur : (groups.includes('@GHOSTNET') ? '@GHOSTNET' : sel.options[0].value);
  snrDestChanged(true);
}

function snrDestChanged(quiet) {
  const d = document.getElementById('snr-dest').value;
  const isCall = d === SNR_CALL;
  try { localStorage.setItem(SNR_DEST_KEY, d); } catch (e) {}
  ['snr-to', 'snr-tell-btn', 'snr-recent'].forEach(id =>
    document.getElementById(id).style.display = isCall ? (id === 'snr-recent' ? 'flex' : '') : 'none');
  if (isCall && !quiet) document.getElementById('snr-to').focus();
  snrToChanged(true);
}

async function fetchSnrRecent() {
  fillSnrDest();
  try {
    const r = await fetch(`${API}/api/tx/snr-recent?minutes=60`);
    if (!r.ok) return;
    _snrRecent = (await r.json()).items;
  } catch (e) { return; }
  renderSnrRecent();
}

function renderSnrRecent() {
  const sel = (document.getElementById('snr-to').value || '').trim().toUpperCase();
  document.getElementById('snr-dest-list').innerHTML = _snrRecent.map(s => `<option value="${escHtml(s.call)}">`).join('');
  document.getElementById('snr-recent').innerHTML = _snrRecent.length
    ? _snrRecent.slice(0, 16).map(s => `<span class="snr-chip ${s.call === sel ? 'sel' : ''}" title="Last decoded ${fmtAge(s.at)}"
        onclick="pickSnr('${escHtml(s.call)}')">${escHtml(s.call)}<span class="snr-v">${s.snr > 0 ? '+' : ''}${s.snr}</span></span>`).join('')
    : '<span class="tac-meta">No stations decoded in the last hour</span>';
  snrToChanged(true);
}

function pickSnr(call) { document.getElementById('snr-to').value = call; renderSnrRecent(); }

function snrToChanged(noRedraw) {
  const note = document.getElementById('snr-heard-note');
  if (document.getElementById('snr-dest').value !== SNR_CALL) {
    note.textContent = 'ask the group how it hears you';
    return;
  }
  const call = _snrTarget();
  const s = _snrRecent.find(x => x.call === call);
  note.textContent = !call ? 'type a callsign, or click one heard in the last hour'
    : s ? `you hear ${call} at ${s.snr > 0 ? '+' : ''}${s.snr} dB, ${fmtAge(s.at)}` : `not decoded in the last hour`;
  if (!noRedraw) document.querySelectorAll('#snr-recent .snr-chip').forEach(c => c.classList.toggle('sel', c.firstChild.textContent === call));
}

async function prepareSnr(kind) {
  const to = _snrTarget();
  if (!to) { alert('Type a callsign first'); return; }
  try {
    const r = await fetch(`${API}/api/tx/prepare`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ to, snr: kind }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { alert(typeof j.detail === 'string' ? j.detail : 'Cannot prepare'); return; }
    openTxModal(j, null);
  } catch (e) { alert('Could not reach the tracker'); }
}
