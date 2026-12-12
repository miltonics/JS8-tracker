// 08-propagation-team.js: Propagation tab and header chip, team roster.
// Classic script: shares globals with the other files, loaded in number order.

// ── PROPAGATION (Prop tab + header chip) ──────────────────
let _propData = null;

async function fetchProp() {
  try {
    const r = await fetch(`${API}/api/propagation`);
    if (!r.ok) return;
    _propData = await r.json();
  } catch (e) { return; }
  renderSolarChip();
  if (_tacTab === 'prop') renderProp();
}

function openPropTab() {
  if (!_settings.panelsVisible.tactical) {
    _settings.panelsVisible.tactical = true;
    _applyPanelVisible('tactical', true);
  }
  switchTacTab('prop');
}

function _kClass(k) { return k == null ? '' : (k >= 5 ? 'err' : (k >= 4 ? 'mid' : 'ok')); }

function _swSource(sw) {
  if (!sw || sw.source === 'none') return 'no numbers yet';
  if (sw.source === 'noaa') return 'NOAA';
  if (sw.source === 'manual') return 'set by hand';
  if (sw.source === 'outlook') return "NOAA 27-day outlook (forecast for today)";
  if (sw.source.startsWith('relay:')) return '#SWX from ' + sw.source.slice(6);
  return sw.source;
}

function _fmtAgeMin(m) {
  if (m == null) return '';
  if (m < 60) return `${m} min ago`;
  if (m < 48 * 60) return `${Math.floor(m / 60)} h ago`;
  return `${Math.floor(m / 1440)} days ago`;
}

function renderSolarChip() {
  const el = document.getElementById('s-solar');
  const sw = _propData && _propData.space_weather;
  if (!el || !sw) return;
  if (sw.sfi == null && sw.k == null) { el.textContent = '—'; el.className = 'stat-value lo'; return; }
  const k = sw.k != null ? Math.round(sw.k) : null;
  el.textContent = `${sw.sfi != null ? Math.round(sw.sfi) : '?'}·K${k != null ? k : '?'}`;
  el.className = 'stat-value ' + (sw.stale ? 'lo' : _kClass(sw.k));
  el.parentElement.title = `SFI ${sw.sfi ?? '?'}, K ${sw.k ?? '?'}: ${_swSource(sw)}, ${_fmtAgeMin(sw.age_minutes)}. Click for the propagation panel.`;
}

function _utcHM(iso) { return iso ? new Date(iso).toISOString().slice(11, 16) + 'Z' : '—'; }
function _localHM(iso) { return iso ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : ''; }

function renderProp() {
  const el = document.getElementById('prop-body');
  const d = _propData;
  if (!el || !d) return;
  const sw = d.space_weather;
  const num = (v, l, cls = '') => `<div class="prop-num"><div class="v ${cls}">${v ?? '—'}</div><div class="l">${l}</div></div>`;
  const kTxt = sw.k != null ? (Math.round(sw.k * 10) / 10) : null;
  let html = `<div class="tac-section-hdr"><span>Solar</span><span>${escHtml(_swSource(sw))}</span></div>
    <div class="prop-grid">
      ${num(sw.sfi != null ? Math.round(sw.sfi) : null, 'SFI')}
      ${num(kTxt, 'K', 'stat-value ' + _kClass(sw.k))}
      ${num(sw.a != null ? Math.round(sw.a) : null, 'A')}
      ${num(sw.ssn_est, 'SSN est.')}
    </div>`;
  const notes = [];
  if (sw.source === 'none') notes.push(['warn', 'No solar numbers yet. Connect to the internet once, set them by hand, or wait for a #SWX report on air.']);
  else notes.push([sw.stale ? 'warn' : '', `Observed ${_fmtAgeMin(sw.age_minutes)}${sw.stale ? ' (old)' : ''}.`]);
  if (d.last_fetch && d.last_fetch.ok === false) notes.push(['', 'NOAA not reachable; using saved numbers.']);
  html += notes.map(([c, t]) => `<div class="prop-note ${c}">${escHtml(t)}</div>`).join('');

  // Sun at my grid
  if (d.sun) {
    const s = d.sun;
    html += `<div class="tac-section-hdr"><span>Sun at ${escHtml(d.my_grid || '')}</span><span>${s.is_day ? 'day' : 'night'} · ${s.elevation}°</span></div>
      <div class="prop-note">Sunrise ${_utcHM(s.next_sunrise)} (${_localHM(s.next_sunrise)} local) · Sunset ${_utcHM(s.next_sunset)} (${_localHM(s.next_sunset)} local)</div>`;
  } else {
    html += `<div class="prop-note warn">Own grid unknown: set it in Settings to get sunrise, sunset and distances.</div>`;
  }

  // Heard here (measured)
  const heardBands = new Set(d.heard.map(h => h.band));
  html += `<div class="tac-section-hdr"><span>Heard here, last ${d.heard_minutes} min</span><span>your decodes</span></div>`;
  if (d.heard.length) {
    html += `<table class="prop-table"><tr><th>Band</th><th>Stations</th><th>Best SNR</th><th>Farthest</th></tr>` +
      d.heard.map(h => `<tr><td>${escHtml(h.band)}</td><td>${h.stations}</td>
        <td>${h.best_snr != null ? (h.best_snr > 0 ? '+' : '') + h.best_snr + ' ' + escHtml(h.best_snr_call || '') : '—'}</td>
        <td>${h.farthest_km != null ? h.farthest_km.toLocaleString() + ' km ' + escHtml(h.farthest_call || '') : '—'}</td></tr>`).join('') +
      `</table>`;
  } else {
    html += `<div class="prop-note">Nothing decoded in the last ${d.heard_minutes} minutes.</div>`;
  }

  // Predicted paths per station (11-voacap.js fills it)
  html += `<div id="prop-voa">${typeof voaTableHtml === 'function' ? voaTableHtml() : ''}</div>`;

  // Band guide (rule of thumb)
  if (d.band_guide.length) {
    const day = d.sun ? d.sun.is_day : null;
    html += `<div class="tac-section-hdr"><span>Band guide</span><span>rule of thumb from SFI and K</span></div>
      <table class="prop-table"><tr><th>Band</th><th>Day</th><th>Night</th><th></th></tr>` +
      d.band_guide.map(b => `<tr><td>${escHtml(b.band)}</td>
        <td class="cond-${b.day} ${day === true ? 'now' : ''}">${b.day}</td>
        <td class="cond-${b.night} ${day === false ? 'now' : ''}">${b.night}</td>
        <td class="tac-meta">${heardBands.has(b.band) ? 'heard now' : ''}</td></tr>`).join('') +
      `</table>`;
  }

  // Outlook
  if (d.outlook.length) {
    html += `<div class="tac-section-hdr"><span>NOAA outlook</span><span>saved, works offline</span></div>
      <table class="prop-table"><tr><th>Date</th><th>SFI</th><th>A</th><th>Max Kp</th></tr>` +
      d.outlook.map(o => `<tr><td>${escHtml(o.date.slice(5))}</td><td>${Math.round(o.sfi)}</td><td>${Math.round(o.a)}</td>
        <td class="stat-value ${_kClass(o.kp_max)}">${o.kp_max}</td></tr>`).join('') + `</table>`;
  }
  el.innerHTML = html;
  if (typeof maybeFetchVoaTable === 'function') maybeFetchVoaTable();
}

async function setManualSolar() {
  const sfi = document.getElementById('prop-sfi').value.trim();
  const k = document.getElementById('prop-k').value.trim();
  const body = {};
  if (sfi) body.sfi = parseFloat(sfi);
  if (k) body.k = parseFloat(k);
  const r = await fetch(`${API}/api/propagation/manual`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!r.ok) {
    let msg = 'Could not set';
    try { const j = await r.json(); if (typeof j.detail === 'string') msg = j.detail; } catch (e) {}
    alert(msg);
    return;
  }
  document.getElementById('prop-sfi').value = '';
  document.getElementById('prop-k').value = '';
  fetchProp();
}

async function refreshSolar() {
  const btn = document.getElementById('prop-refresh');
  btn.textContent = 'Fetching…';
  try {
    const r = await fetch(`${API}/api/propagation/refresh`, { method: 'POST' });
    const j = r.ok ? await r.json() : null;
    btn.textContent = j && j.ok ? 'Fetched' : 'Offline';
  } catch (e) { btn.textContent = 'Offline'; }
  setTimeout(() => { btn.textContent = 'Fetch NOAA'; }, 2500);
  fetchProp();
}

let _heldStatus = 'open';
let _heldCall = '';
let _heldData = null;

function setHeldStatus(st, el) {
  _heldStatus = st;
  document.querySelectorAll('[data-heldstatus]').forEach(p => p.classList.toggle('active', p === el));
  fetchTacHeld();
}

function setHeldCall(v) {
  _heldCall = v.trim().toUpperCase();
  clearTimeout(setHeldCall._t);
  setHeldCall._t = setTimeout(fetchTacHeld, 300);
}

async function fetchTacHeld() {
  const q = new URLSearchParams({ status: _heldStatus });
  if (_heldCall) q.set('call', _heldCall);
  const r = await fetch(`${API}/api/holding?${q}`);
  if (!r.ok) return;
  _heldData = await r.json();
  renderHeld();
}

function _heldCallLink(c) {
  if (!c) return '<span class="tac-meta">?</span>';
  if (c.startsWith('@')) return `<span class="event-call grp">${escHtml(c)}</span>`;
  return `<span class="event-call src" style="cursor:pointer;" onclick="selectStation('${escHtml(c)}')">${escHtml(c)}</span>`;
}

const HELD_HELP = {
  stored: 'Left with the holder (MSG TO:); not announced yet',
  announced: 'Holder said it has it (YES MSG ID / heartbeat MSG ID)',
  requested: 'Recipient asked for it (QUERY MSG n)',
  delivered: 'Holder sent it to the recipient',
  cleared: 'Holder said NO MSGS for the recipient',
};

function renderHeld() {
  const el = document.getElementById('held-list');
  const d = _heldData;
  if (!el || !d) return;
  const c = d.counts;
  document.getElementById('held-counts').textContent =
    `${c.stored + c.announced + c.requested} waiting · ${c.delivered} delivered · 7 days`;

  const steps = m => [
    m.stored_at && `stored ${fmtAge(m.stored_at)}`,
    m.announced_at && `announced ${fmtAge(m.announced_at)}`,
    m.requested_at && `requested ${fmtAge(m.requested_at)}`,
    m.delivered_at && `delivered ${fmtAge(m.delivered_at)}${m.acked ? ', ACKed' : ''}`,
  ].filter(Boolean).join(' · ');

  const cards = d.messages.map(m => `<div class="held-card ${m.for_me ? 'for-me' : (m.for_team ? 'for-team' : '')}">
      <div class="held-top">
        <span class="held-status ${escHtml(m.status)}" title="${escHtml(HELD_HELP[m.status] || '')}">${escHtml(m.status)}</span>
        ${_heldCallLink(m.holder)} <span class="held-route">holds for</span> ${_heldCallLink(m.recipient)}
        ${m.originator ? `<span class="held-route">from</span> ${_heldCallLink(m.originator)}` : ''}
        ${m.msg_id ? `<span class="tac-meta">#${escHtml(m.msg_id)}</span>` : ''}
        ${m.for_me ? '<span class="team-reach recent">for you</span>' : (m.for_team ? '<span class="team-reach">team</span>' : '')}
        <span class="tac-meta" style="margin-left:auto;">${fmtAge(m.last_at)}</span>
      </div>
      ${m.body ? `<div class="held-body">${escHtml(m.body)}</div>` : ''}
      <div class="held-steps">${escHtml(steps(m))}</div>
    </div>`).join('');

  const empty = _heldStatus === 'open'
    ? 'No messages waiting. Switch to All to see delivered ones.'
    : 'No store-and-forward traffic heard in the last 7 days.';
  const queries = d.queries.length
    ? `<div class="tac-section-hdr"><span>Checking for mail (QUERY MSGS)</span><span>${d.queries.length}</span></div>` +
      d.queries.map(q => `<div class="held-card"><div class="held-top">
          ${_heldCallLink(q.requester)} <span class="held-route">asked</span> ${_heldCallLink(q.holder)}
          <span class="tac-meta">${q.count}×</span>
          <span class="tac-meta" style="margin-left:auto;">${fmtAge(q.last_at)}</span></div></div>`).join('')
    : '';
  el.innerHTML = (cards || `<div class="empty-state">${empty}</div>`) + queries;
}

// ── TEAM ROSTER ──────────────────────────────────────────
let _teamData = [];
let _teamCalls = new Set();

async function fetchTacTeam() {
  const r = await fetch(`${API}/api/team?minutes=${activeWindowMin || 360}`);
  if (!r.ok) return;
  _teamData = await r.json();
  _teamCalls = new Set(_teamData.map(m => m.callsign));
  _updateTeamButton();
  renderTeam();
}

function _snrTxt(v) {
  return (v === null || v === undefined) ? '' : `${v > 0 ? '+' : ''}${v}`;
}

function _minsTxt(m) {
  if (m === null || m === undefined) return 'never';
  if (m < 60) return `${m}m ago`;
  if (m < 1440) return `${Math.floor(m / 60)}h ago`;
  return `${Math.floor(m / 1440)}d ago`;
}

// One band chip: "40m ⇄ rx -12 / tx -08 · 5m" (rx = I hear them, tx = they hear me)
function _teamBandChip(b, best) {
  const arrow = b.path === 'two-way' ? '⇄' : (b.path === 'i-hear' ? '←' : '→');
  const title = b.path === 'two-way' ? 'Heard both ways'
    : (b.path === 'i-hear' ? 'You hear them; no report that they hear you' : 'They report hearing you; you have not decoded them');
  const parts = [];
  if (b.i_hear) parts.push(`rx ${_snrTxt(b.i_hear.snr) || '✓'}`);
  if (b.hears_me) parts.push(`tx ${_snrTxt(b.hears_me.snr)}`);
  const sp = b.speed;
  const spTxt = !sp ? '' : sp.ok ? ` · ${sp.speed} ok` : sp.speed ? ' · Slow, barely' : ' · too weak';
  const spTitle = !sp ? '' : `\nSpeed: ${sp.ok ? 'fastest' : 'no'} speed with 3 dB to spare` + (sp.ok ? `: ${sp.speed}` : '')
    + ` (from the ${b.path === 'two-way' ? 'weaker direction' : 'one direction known'}, ${sp.weakest} dB). Decode floors: Turbo -20, Fast -22, Normal -24, Slow -28 dB.`;
  const age = b.minutes_ago !== null && b.minutes_ago > 60 ? ` <span class="stale">· ${_minsTxt(b.minutes_ago)}</span>` : (b.minutes_ago !== null ? ` · ${_minsTxt(b.minutes_ago)}` : '');
  return `<span class="team-band ${b.path} ${b.band === best ? 'best' : ''}" title="${escHtml(title + spTitle)}">${escHtml(b.band === '?' ? 'band ?' : b.band)} <span class="arrow">${arrow}</span> ${escHtml(parts.join(' / '))}${escHtml(spTxt)}${age}</span>`;
}

function renderTeam() {
  const el = document.getElementById('team-list');
  if (!el) return;
  if (!_teamData.length) {
    el.innerHTML = '<div class="empty-state">No team members yet. Add a callsign above, or use "+ Team" on a station.</div>';
    return;
  }
  const reachLbl = { now: 'reachable now', recent: 'heard in window', none: 'no path in window' };
  el.innerHTML = _teamData.map(m => {
    const call = escHtml(m.callsign);
    const bands = m.bands.length
      ? `<div class="team-bands">${m.bands.map(b => _teamBandChip(b, m.best_band)).join('')}</div>` : '';
    const rep = (r, label) => r
      ? `<div class="team-line"><b>${label} ${_minsTxt(Math.floor((Date.now() - new Date(r.timestamp)) / 60000))}</b>${escHtml(r.summary || r.raw_text)}</div>` : '';
    const last = m.last_text
      ? `<div class="team-line"><b>last</b>${escHtml(m.last_text)}</div>` : '';
    return `<div class="team-card reach-${escHtml(m.reach)}">
      <div class="team-top">
        <span class="event-call src" style="cursor:pointer;" onclick="selectStation('${call}')">${call}</span>
        ${m.name ? `<span class="team-name">${escHtml(m.name)}</span>` : ''}
        <span class="team-reach ${escHtml(m.reach)}">${reachLbl[m.reach] || ''}</span>
        ${m.grid ? `<span class="tac-meta">${escHtml(m.grid)}</span>` : ''}
        <span class="tac-meta">heard ${_minsTxt(m.last_heard_minutes)}</span>
        <span class="team-remove" title="Remove from team" onclick="removeTeamMember('${call}')">✕</span>
      </div>
      ${bands}
      ${m.relays && m.relays.length ? `<div class="team-line"><b>via</b>${m.relays.map(r =>
        `<span class="relay-addr" title="${r.confirmed}/4 directions confirmed, ${escHtml(r.band)}">${escHtml(r.address)}</span>`).join(' ')}</div>` : ''}
      ${rep(m.checkin, 'check-in')}${rep(m.sitrep, 'SITREP')}
      ${m.checkin || m.sitrep ? '' : last}
    </div>`;
  }).join('');
}

async function addTeamMember(call, name) {
  const callEl = document.getElementById('team-add-call');
  const nameEl = document.getElementById('team-add-name');
  const btn = document.getElementById('team-add-btn');
  call = (call || callEl.value).trim();
  name = name !== undefined ? name : nameEl.value.trim();
  if (!call) return;
  const r = await fetch(`${API}/api/team`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ callsign: call, name: name || '' }),
  });
  if (!r.ok) {
    _flashButton(btn, 'Not a call', 'fail');
    return;
  }
  callEl.value = '';
  nameEl.value = '';
  await fetchTacTeam();
}

async function removeTeamMember(call) {
  await fetch(`${API}/api/team/${encodeURIComponent(call)}`, { method: 'DELETE' });
  await fetchTacTeam();
}

function _updateTeamButton() {
  const btn = document.getElementById('sd-team-btn');
  if (!btn || !_detailCall) return;
  const on = _teamCalls.has(_detailCall);
  btn.textContent = on ? '✓ Team' : '+ Team';
  btn.classList.toggle('done', on);
  btn.title = on ? 'On your team. Click to remove.' : 'Add to your team roster';
}

async function toggleTeamFromDetail() {
  if (!_detailCall) return;
  if (_teamCalls.has(_detailCall)) await removeTeamMember(_detailCall);
  else await addTeamMember(_detailCall, '');
}
