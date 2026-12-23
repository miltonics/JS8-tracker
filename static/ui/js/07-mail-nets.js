// 07-mail-nets.js: Mail (JS8Call inbox) and the net switcher.
// Classic script: shares globals with the other files, loaded in number order.

// ── MAIL: JS8Call inbox (For me / Holding / Posted) ───────
let _mailView = 'for_me';
let _mailScope = 'me';
let _mailData = null;

function setMailView(v, el) {
  _mailView = v;
  document.querySelectorAll('[data-mailview]').forEach(p => p.classList.toggle('active', p === el));
  document.getElementById('mail-scope').style.display = v === 'for_me' ? 'flex' : 'none';
  fetchMail();
}

function setMailScope(sc, el) {
  _mailScope = sc;
  document.querySelectorAll('[data-mailscope]').forEach(p => p.classList.toggle('active', p === el));
  document.getElementById('mail-group').style.display = sc === 'group' ? '' : 'none';
  fetchMail();
}

async function fetchMail() {
  const q = new URLSearchParams({ view: _mailView, scope: _mailScope });
  const g = document.getElementById('mail-group');
  if (_mailScope === 'group' && g && g.value) q.set('group', g.value);
  let d;
  try { const r = await fetch(`${API}/api/mail?${q}`); if (!r.ok) return; d = await r.json(); } catch (e) { return; }
  _mailData = d;
  const badge = document.getElementById('mail-badge');
  const attention = d.counts.for_me_unread + d.counts.offers;
  if (badge) { badge.textContent = attention; badge.classList.toggle('hidden', !attention); }
  if (tacShowing('mail')) renderMail();
}

function _mailCall(c) {
  if (!c) return '<span class="tac-meta">?</span>';
  if (c.startsWith('@')) return `<span class="event-call grp">${escHtml(c)}</span>`;
  return `<span class="event-call src" style="cursor:pointer;" onclick="selectStation('${escHtml(c)}')">${escHtml(c)}</span>`;
}

function renderMail() {
  const d = _mailData;
  if (!d) return;
  document.getElementById('mail-c-for_me').textContent = d.counts.for_me ? `(${d.counts.for_me})` : '';
  document.getElementById('mail-c-holding').textContent = d.counts.holding ? `(${d.counts.holding_waiting}/${d.counts.holding})` : '';
  document.getElementById('mail-c-posted').textContent = d.counts.posted ? `(${d.counts.posted})` : '';
  const gsel = document.getElementById('mail-group');
  const cur = gsel.value;
  gsel.innerHTML = '<option value="">all groups</option>' + d.groups.map(g => `<option ${g === cur ? 'selected' : ''}>${escHtml(g)}</option>`).join('');
  document.getElementById('mail-path').textContent = d.error ? d.error : `Read-only view of ${d.inbox_path}`;

  // Offers: other stations heard holding messages for me
  document.getElementById('mail-offers').innerHTML = (_mailView === 'for_me' && d.offers.length)
    ? `<div class="tac-section-hdr"><span>Waiting for you at other stations</span><span>${d.offers.length}</span></div>` +
      d.offers.map(o => `<div class="held-card for-me"><div class="held-top">
          ${_mailCall(o.holder)} <span class="held-route">holds</span> ${o.msg_id ? '#' + escHtml(o.msg_id) : 'a message'}
          ${o.originator ? `<span class="held-route">from</span> ${_mailCall(o.originator)}` : ''}
          <span class="tac-meta">${escHtml(o.status)} · ${fmtAge(o.last_at)}</span>
          <button class="tac-btn tx-go" style="margin-left:auto;" onclick="mailQuery('${escHtml(o.holder)}', '${escHtml(o.msg_id || '')}')">Ask for it…</button>
        </div>${o.body ? `<div class="held-body">${escHtml(o.body)}</div>` : ''}</div>`).join('')
    : '';

  const empty = { for_me: _mailScope === 'me' ? 'No messages addressed to you in JS8Call.' : 'No group messages.',
                  holding: 'JS8Call is not holding anything for other stations.',
                  posted: 'Nothing posted. Use "Post for pickup" below or on the Send tab.' }[_mailView];
  document.getElementById('mail-list').innerHTML = d.items.length ? d.items.map(m => {
    const status = _mailView === 'for_me'
      ? (m.type === 'UNREAD' ? '<span class="team-reach recent">unread</span>' : '<span class="tac-meta">read</span>')
      : (m.delivered
          ? `<span class="team-reach">${m.picked_up_by.length ? 'picked up by ' + m.picked_up_by.map(escHtml).join(', ') : 'delivered'}</span>`
          : '<span class="held-status announced">waiting</span>');
    const route = _mailView === 'for_me'
      ? `${_mailCall(m.from)} <span class="held-route">to</span> ${_mailCall(m.to)}`
      : _mailView === 'holding'
        ? `<span class="held-route">for</span> ${_mailCall(m.to)} <span class="held-route">from</span> ${_mailCall(m.from)}`
        : `<span class="held-route">for</span> ${_mailCall(m.to)}`;
    return `<div class="held-card ${m.type === 'UNREAD' ? 'for-me' : ''}"><div class="held-top">${route} ${status}
        <span class="tac-meta" style="margin-left:auto;">${m.utc ? fmtAge(m.utc) : ''}</span></div>
        <div class="held-body">${escHtml(m.text)}</div>
        ${m.path && m.path !== m.from ? `<div class="held-steps">via ${escHtml(m.path)}</div>` : ''}</div>`;
  }).join('') + (d.total > d.items.length ? `<div class="tac-meta">${d.total - d.items.length} older not shown</div>` : '')
    : `<div class="empty-state">${empty}</div>`;
}

async function mailQuery(holder, msgId) {
  holder = (holder || '').trim().toUpperCase();
  if (!holder) { alert('Enter a callsign or @GROUP'); return; }
  try {
    const r = await fetch(`${API}/api/mail/prepare-query`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ holder, msg_id: msgId || null }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { alert(typeof j.detail === 'string' ? j.detail : 'Cannot prepare'); return; }
    openTxModal(j, null);
  } catch (e) { alert('Could not reach the tracker'); }
}

async function mailPost(to, text) {
  try {
    const r = await fetch(`${API}/api/mail/prepare-post`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ to: (to || '').trim(), text: text || '' }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { alert(typeof j.detail === 'string' ? j.detail : 'Cannot post'); return; }
    _txPending = { token: j.token, expires_at: j.expires_at, kind: 'post' };
    _txModalButtons('post');
    document.getElementById('txm-title').textContent = j.title;
    document.querySelector('#tx-modal .tx-modal-box > .tac-meta').textContent = 'JS8Call will store this, for pickup:';
    document.getElementById('txm-onair').textContent = j.text;
    document.getElementById('txm-meta').textContent = '';
    const warns = [...(j.warnings || [])];
    if (j.link.state !== 'ok') warns.push(_txLinkText(j.link)[0]);
    document.getElementById('txm-warn').innerHTML = warns.map(escHtml).join('<br>');
    document.getElementById('txm-err').textContent = '';
    document.getElementById('txm-skip').style.display = 'none';
    document.getElementById('txm-send').disabled = false;
    document.getElementById('tx-modal').classList.add('visible');
    _startTxCountdown();
  } catch (e) { alert('Could not reach the tracker'); }
}

async function confirmPost() {
  document.getElementById('txm-send').disabled = true;
  try {
    const r = await fetch(`${API}/api/mail/apply-post`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: _txPending.token }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { document.getElementById('txm-err').textContent = (typeof j.detail === 'string' ? j.detail : 'Post failed') + ' Cancel and try again.'; return; }
    closeTxModal(false);
    document.getElementById('mail-p-text').value = '';
    setTimeout(fetchMail, 1500);     // JS8Call writes its inbox, then we read it
    fetchTxLog();
  } catch (e) { document.getElementById('txm-err').textContent = 'Could not reach the tracker.'; }
}

async function postReport() {
  const body = collectTx();
  try {
    const r = await fetch(`${API}/api/tx/encode`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const j = await r.json();
    if (!r.ok) { alert(typeof j.detail === 'string' ? j.detail : 'Not valid yet'); return; }
    // Stored text is the report without the destination; JS8Call keeps "to" separately
    mailPost(body.to, j.text.split(' ').slice(1).join(' '));
  } catch (e) {}
}

// ── NET SWITCHER (QSY tab) ────────────────────────────────
let _netsData = null;
const _netSnoozed = {};
const QSY_DAYS = ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN'];
function _dueKey(d) { return `${d.action}:${d.plan_id}:${d.occurrence || ''}`; }

function _rigText(rig) {
  if (!rig || !rig.dial_hz) return 'Rig: dial unknown (press Read rig)';
  return `Rig: ${(rig.dial_hz / 1e6).toFixed(6).replace(/0+$/, '').replace(/\.$/, '')} MHz (${rig.band || '?'})` +
    ` · offset ${rig.offset_hz ?? '?'} · ${rig.speed_name || 'speed ?'}`;
}

async function readRig() {
  document.getElementById('qsy-rig').textContent = 'Asking JS8Call…';
  try {
    const j = await (await fetch(`${API}/api/nets/read-rig`, { method: 'POST' })).json();
    document.getElementById('qsy-rig').textContent = _rigText(j.rig);
    if (_netsData) _netsData.rig = j.rig;
  } catch (e) { document.getElementById('qsy-rig').textContent = 'Could not reach the tracker'; }
}

// The tracker reads the dial back after a frequency change; say so when the radio isn't there
let _dialDismissed = null;
function showDialCheck(c) {
  const bad = !!c && c.state !== 'ok' && c.id !== _dialDismissed;
  if (bad) document.getElementById('dial-warn-text').textContent = c.text;
  const el = document.getElementById('dial-warn');
  el.dataset.id = c ? c.id : '';
  if (bad && !el.classList.contains('visible')) fetchStatus();     // the station card shows the real dial too
  el.classList.toggle('visible', bad);
}
function dismissDialWarn() {
  const el = document.getElementById('dial-warn');
  _dialDismissed = Number(el.dataset.id);
  el.classList.remove('visible');
}

async function fetchNets() {
  let d;
  try { const r = await fetch(`${API}/api/nets/plans`); if (!r.ok) return; d = await r.json(); } catch (e) { return; }
  _netsData = d;
  showDialCheck(d.dial_check);
  if (tacShowing('qsy')) renderNets();
  // Ask about the first due item (one dialog at a time)
  if (_txPending || document.getElementById('tx-modal').classList.contains('visible')) return;
  const next = d.due.find(x => !(_netSnoozed[_dueKey(x)] > Date.now()));
  if (next) prepareNet(next.plan_id, next.action, next);
}

async function prepareNet(planId, action, due) {
  try {
    const r = await fetch(`${API}/api/nets/prepare`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ plan_id: planId, action, occurrence: due ? (due.occurrence || null) : null }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { if (!due) alert(typeof j.detail === 'string' ? j.detail : 'Could not prepare'); return; }
    if (j.kind === 'tx') openTxModal(j, null, null, due);
    else openNetModal(j, due);
  } catch (e) {}
}

async function confirmNet() {
  document.getElementById('txm-send').disabled = true;
  document.getElementById('txm-err').textContent = '';
  document.getElementById('txm-meta').textContent = 'Changing, then reading the dial back…';
  try {
    const r = await fetch(`${API}/api/nets/apply`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: _txPending.token }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { document.getElementById('txm-err').textContent = (typeof j.detail === 'string' ? j.detail : 'Change failed') + ' Cancel and try again.'; return; }
    if (j.quiet_missed && j.quiet_missed.length) alert('Frequency changed, but quiet mode did not fully take: ' + j.quiet_missed.join('; ') + '. Check JS8Call, or use the Net log tab.');
    closeTxModal(false);
    showDialCheck(j.dial_check);
    [5000, 12000, 23000].forEach(ms => setTimeout(() => { fetchNets(); fetchTxLog(); }, ms));   // JS8Call's later polls show the real dial
    fetchQuiet(); fetchHb();
    document.getElementById('qsy-rig').textContent = _rigText(j.rig);
    if (j.rig && j.rig.dial_hz) _curDialHz = j.rig.dial_hz;
    document.getElementById('qsy-freq').value = '';
    toggleQsyBox(false);
    fetchNets(); fetchTxLog(); fetchStatus();
  } catch (e) { document.getElementById('txm-err').textContent = 'Could not reach the tracker.'; }
}

function renderNets() {
  const d = _netsData;
  if (!d) return;
  document.getElementById('qsy-rig').textContent = _rigText(d.rig);
  const s = d.session;
  document.getElementById('qsy-session').innerHTML = s ? `<div class="held-card for-team">
      <div class="held-top"><span>On <b>${escHtml(s.plan_name || '?')}</b> since ${escHtml(_utcHM(s.switched_at))}</span>
        ${s.ends_at ? `<span class="tac-meta">ends ${escHtml(_utcHM(s.ends_at))}</span>` : ''}
        ${s.prev_mhz ? `<button class="tac-btn" style="margin-left:auto;" onclick="prepareNet(${s.plan_id}, 'return')">Return to ${escHtml(s.prev_mhz)}</button>` : ''}
      </div></div>` : '';
  document.getElementById('qsy-count').textContent = d.plans.length || '';
  document.getElementById('qsy-list').innerHTML = d.plans.length ? d.plans.map(p => {
    const when = p.on_date ? `once ${_qsyDate(p.on_date)}`
      : (p.days.split(',').length === 7 ? 'daily' : p.days.toLowerCase().replace(/,/g, ' '));
    const sched = p.start_utc
      ? `${when} ${p.start_utc}Z${p.duration_min ? ' for ' + p.duration_min + ' min' : ''}${p.over ? ' · over' : ''}`
      : 'by hand';
    const isOn = s && s.plan_id === p.id;
    return `<div class="tx-item${p.over ? ' qsy-over' : ''}"><div class="tx-row" style="margin:0;">
        <b>${escHtml(p.name)}</b>${p.group_name ? ` <span class="event-call grp">${escHtml(p.group_name)}</span>` : ''}
        <span class="tac-meta">${escHtml(p.dial_mhz)} ${escHtml(p.band || '')}${p.offset_hz != null ? ' · ' + p.offset_hz + ' Hz' : ''}${p.speed_name ? ' · ' + escHtml(p.speed_name) : ''}</span>
        ${isOn ? '<span class="team-reach recent">on now</span>' : ''}
        <span style="margin-left:auto;display:flex;gap:4px;">
          <button class="tac-btn tx-go" onclick="prepareNet(${p.id}, 'switch')">Switch</button>
          <button class="tac-btn" onclick="editNetPlan(${p.id})">Edit</button>
          <button class="tac-btn" onclick="deleteNetPlan(${p.id})">Delete</button></span></div>
      <div class="tac-meta">${escHtml(sched)}${p.next_start && !p.on_date ? ' · next ' + escHtml(new Date(p.next_start).toUTCString().slice(0, 22)) + 'Z' : ''}${p.heartbeat_min ? ' · heartbeat every ' + p.heartbeat_min + ' min' : ''}${p.quiet ? (p.auto_quiet ? ' · 🔇 quiet during the net (automatic)' : ' · 🔇 quiet during the net') : ''}${p.notes ? ' · ' + escHtml(p.notes) : ''}</div></div>`;
  }).join('') : '<div class="tac-meta" style="padding:4px 0;">No nets yet. Add one below.</div>';
  const daysEl = document.getElementById('qsy-days');
  if (!daysEl.children.length) {
    daysEl.innerHTML = QSY_DAYS.map(dd => `<label class="tac-meta" style="margin-right:4px;"><input type="checkbox" class="qsy-day" value="${dd}" checked>${dd.slice(0, 2)}</label>`).join('');
  }
}

function _qsyDate(iso) {          // '2026-12-19' -> 'Sat 19 Dec 2026'
  const d = new Date(iso + 'T00:00:00Z');
  return d.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }).replace(/,/g, '');
}

// A date makes it a one-off: the weekday boxes no longer apply
function qsyDateChanged() {
  const once = !!document.getElementById('qsy-date').value;
  document.querySelectorAll('.qsy-day').forEach(c => { c.disabled = once; });
  document.getElementById('qsy-days').style.opacity = once ? 0.4 : '';
}

function qsyUseRig() {
  const rig = _netsData && _netsData.rig;
  if (!rig || !rig.dial_hz) { alert('Dial unknown: press Read rig first'); return; }
  document.getElementById('qsy-dial').value = (rig.dial_hz / 1e6).toFixed(6).replace(/0+$/, '');
  if (rig.offset_hz != null) document.getElementById('qsy-offset').value = rig.offset_hz;
}

// Net list CSV: read here, parsed by the tracker, nothing stored. Picking a row fills the form.
let _qsyListText = null, _qsyListRows = [];
async function qsyLoadList(input) {
  if (input && input.files && input.files[0]) {
    _qsyListText = await input.files[0].text();
    input.value = '';
  }
  if (_qsyListText == null) return;
  const el = document.getElementById('qsy-list-rows');
  try {
    const r = await fetch(`${API}/api/nets/parse-list`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: _qsyListText, js8_only: document.getElementById('qsy-list-js8').checked }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { el.innerHTML = `<div class="tac-meta" style="color:var(--red)">${escHtml(typeof j.detail === 'string' ? j.detail : 'Could not read the list')}</div>`; return; }
    _qsyListRows = j.rows;
  } catch (e) { return; }
  el.innerHTML = _qsyListRows.length ? `<div class="qsy-listpick">${_qsyListRows.map((n, i) => `
    <div class="qsy-listrow" onclick="qsyFillFromList(${i})" title="${escHtml(n.notes)}">
      <b>${escHtml(n.name)}</b> <span class="tac-meta">${(n.dial_hz / 1e6).toFixed(4).replace(/0+$/, '')} MHz${n.group_name ? ' · ' + escHtml(n.group_name) : ''}
      · ${n.start_utc ? escHtml(n.start_utc) + 'Z' + (n.days && n.days.length < 7 ? ' ' + n.days.join(',') : n.days ? ' daily' : '') : escHtml(n.schedule || 'no time')}</span></div>`).join('')}</div>
    <div class="tac-meta">${_qsyListRows.length} net${_qsyListRows.length === 1 ? '' : 's'} · click one to fill the form, then check it and Save net. Times are filled only when the list gives them in UTC.</div>`
    : '<div class="tac-meta">No nets in that file' + (document.getElementById('qsy-list-js8').checked ? ' that mention JS8' : '') + '.</div>';
}

function qsyFillFromList(i) {
  const n = _qsyListRows[i];
  if (!n) return;
  resetNetForm();
  document.getElementById('qsy-name').value = n.name;
  document.getElementById('qsy-group').value = n.group_name || '';
  document.getElementById('qsy-dial').value = (n.dial_hz / 1e6).toFixed(6).replace(/0+$/, '');
  document.getElementById('qsy-offset').value = n.offset_hz ?? '';
  if (n.days) document.querySelectorAll('.qsy-day').forEach(c => c.checked = n.days.includes(c.value));
  document.getElementById('qsy-start').value = n.start_utc || '';
  document.getElementById('qsy-duration').value = n.duration_min ?? '';
  document.getElementById('qsy-notes').value = n.notes || '';
  document.getElementById('qsy-form-title').textContent = `Add ${n.name} (from the list: check it, then Save net)`;
  document.querySelectorAll('.qsy-listrow').forEach((el, k) => el.classList.toggle('picked', k === i));
}

function resetNetForm() {
  ['qsy-id', 'qsy-name', 'qsy-group', 'qsy-dial', 'qsy-offset', 'qsy-date', 'qsy-start', 'qsy-duration', 'qsy-hb', 'qsy-notes']
    .forEach(id => document.getElementById(id).value = '');
  document.getElementById('qsy-speed').value = '';
  document.getElementById('qsy-quiet').checked = false;
  document.getElementById('qsy-autoquiet').checked = false;
  document.querySelectorAll('.qsy-day').forEach(c => c.checked = true);
  qsyDateChanged();
  document.getElementById('qsy-form-title').textContent = 'Add a net';
}

function editNetPlan(id) {
  const p = _netsData.plans.find(x => x.id === id);
  if (!p) return;
  document.getElementById('qsy-id').value = p.id;
  document.getElementById('qsy-name').value = p.name;
  document.getElementById('qsy-group').value = p.group_name || '';
  document.getElementById('qsy-dial').value = (p.dial_hz / 1e6).toFixed(6).replace(/0+$/, '');
  document.getElementById('qsy-offset').value = p.offset_hz ?? '';
  document.getElementById('qsy-speed').value = p.speed_name ? p.speed_name.toUpperCase() : '';
  document.querySelectorAll('.qsy-day').forEach(c => c.checked = p.days.split(',').includes(c.value));
  document.getElementById('qsy-date').value = p.on_date || '';
  qsyDateChanged();
  document.getElementById('qsy-start').value = p.start_utc || '';
  document.getElementById('qsy-duration').value = p.duration_min ?? '';
  document.getElementById('qsy-hb').value = p.heartbeat_min ?? '';
  document.getElementById('qsy-notes').value = p.notes || '';
  document.getElementById('qsy-quiet').checked = !!p.quiet;
  document.getElementById('qsy-autoquiet').checked = !!p.auto_quiet;
  document.getElementById('qsy-form-title').textContent = `Edit ${p.name}`;
  document.getElementById('qsy-form-wrap').open = true;
}

async function saveNetPlan() {
  const mhz = parseFloat(document.getElementById('qsy-dial').value);
  const body = {
    id: parseInt(document.getElementById('qsy-id').value) || null,
    name: document.getElementById('qsy-name').value,
    group_name: document.getElementById('qsy-group').value,
    dial_hz: isNaN(mhz) ? null : Math.round(mhz * 1e6),
    offset_hz: document.getElementById('qsy-offset').value,
    speed: document.getElementById('qsy-speed').value,
    days: [...document.querySelectorAll('.qsy-day')].filter(c => c.checked).map(c => c.value),
    on_date: document.getElementById('qsy-date').value || null,
    start_utc: document.getElementById('qsy-start').value,
    duration_min: document.getElementById('qsy-duration').value,
    heartbeat_min: document.getElementById('qsy-hb').value,
    notes: document.getElementById('qsy-notes').value,
    quiet: document.getElementById('qsy-quiet').checked || document.getElementById('qsy-autoquiet').checked,
    auto_quiet: document.getElementById('qsy-autoquiet').checked,
  };
  const r = await fetch(`${API}/api/nets/plans`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) { alert(typeof j.detail === 'string' ? j.detail : 'Could not save'); return; }
  resetNetForm();
  document.getElementById('qsy-form-wrap').open = false;
  fetchNets();
}

async function deleteNetPlan(id) {
  if (!confirm('Delete this net?')) return;
  await fetch(`${API}/api/nets/plans/${id}`, { method: 'DELETE' });
  fetchNets();
}
