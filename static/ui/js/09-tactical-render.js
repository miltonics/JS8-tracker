// 09-tactical-render.js: Digest export and the digest / inbox / reports / nets renderers.
// Classic script: shares globals with the other files, loaded in number order.

// ── DIGEST EXPORT (file + clipboard) ─────────────────────
let _exportScope = 'reports';

function setExportScope(scope, el) {
  _exportScope = scope;
  document.querySelectorAll('#tac-export-bar [data-xscope]').forEach(p => p.classList.toggle('active', p === el));
}

function _flashButton(btn, label, cls) {
  const orig = btn.dataset.label || btn.textContent;
  btn.dataset.label = orig;
  btn.textContent = label;
  btn.classList.add(cls);
  clearTimeout(btn._t);
  btn._t = setTimeout(() => { btn.textContent = orig; btn.classList.remove('done', 'fail'); }, 1800);
}

async function _copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.position = 'fixed';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.select();
  const ok = document.execCommand('copy');
  ta.remove();
  if (!ok) throw new Error('copy refused');
}

async function exportDigest(action) {
  const btn = document.getElementById(action === 'copy' ? 'tac-export-copy' : 'tac-export-save');
  const anon = document.getElementById('tac-export-anon').checked;
  try {
    const q = _tacQueryParams({ scope: _exportScope, anonymize: anon ? 'true' : 'false' });
    const r = await fetch(`${API}/api/tactical/digest/export?${q}`);
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const text = await r.text();
    if (action === 'copy') {
      await _copyText(text);
      _flashButton(btn, 'Copied', 'done');
    } else {
      const stamp = new Date().toISOString().slice(0, 16).replace(/[-:]/g, '').replace('T', '-');
      const name = `js8-digest-${_exportScope}${anon ? '-anon' : ''}-${stamp}Z.txt`;
      const url = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }));
      const a = document.createElement('a');
      a.href = url;
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      _flashButton(btn, 'Saved', 'done');
    }
  } catch (err) {
    console.error('digest export failed', err);
    _flashButton(btn, 'Failed', 'fail');
  }
}

function renderTacDigest() {
  const el = document.getElementById('tac-digest-body');
  if (!el || !_tacDigestData) return;
  const d = _tacDigestData;
  const s = d.summary || {};

  const statHtml = `<div class="tac-stat-grid">
    <div class="tac-stat-card ${s.emergency_count > 0 ? 'alert' : ''}">
      <div class="tac-stat-lbl">Emerg / Urg</div>
      <div class="tac-stat-val">${s.emergency_count || 0}</div>
    </div>
    <div class="tac-stat-card">
      <div class="tac-stat-lbl">Reports</div>
      <div class="tac-stat-val" style="color:var(--cyan);">${s.report_count || 0}</div>
    </div>
    <div class="tac-stat-card">
      <div class="tac-stat-lbl">Mail / S&amp;F</div>
      <div class="tac-stat-val" style="color:#b0a8ff;">${s.msg_count || 0}</div>
    </div>
    <div class="tac-stat-card">
      <div class="tac-stat-lbl">Bulletins</div>
      <div class="tac-stat-val" style="color:var(--amber);">${s.bulletin_count || 0}</div>
    </div>
    <div class="tac-stat-card">
      <div class="tac-stat-lbl">Active Nets</div>
      <div class="tac-stat-val" style="color:var(--green);">${s.active_nets || 0}</div>
    </div>
    <div class="tac-stat-card">
      <div class="tac-stat-lbl">Relays / Hear</div>
      <div class="tac-stat-val">${s.relay_hearing_count || 0}</div>
    </div>
  </div>`;

  let html = statHtml;

  // Emergencies & Urgent alerts
  if (d.emergencies && d.emergencies.length) {
    html += `<div class="tac-section-hdr"><span>Priority / Emergencies</span><span>${d.emergencies.length}</span></div>`;
    html += d.emergencies.map(ev => `<div class="tac-card ${escHtml(ev.priority)}">
      <div class="tac-card-top">
        <span class="tac-kind tk-EMERG">${escHtml((ev.priority || 'ALERT').toUpperCase())}</span>
        ${ev.source_station ? `<span class="event-call src" style="cursor:pointer;" onclick="selectStation('${escHtml(ev.source_station)}')">${escHtml(ev.source_station)}</span>` : ''}
        ${ev.group_name ? `<span class="event-call grp">${escHtml(ev.group_name)}</span>` : ''}
        <span class="tac-meta" style="margin-left:auto;">${fmtAge(ev.timestamp)}</span>
      </div>
      <div class="tac-body">${escHtml(ev.raw_text)}</div>
    </div>`).join('');
  }

  // Pending Store-and-Forward Mailbox summary
  if (d.mailbox_summary && d.mailbox_summary.length) {
    html += `<div class="tac-section-hdr"><span>Pending Mail (MSG TO)</span><span>${d.mailbox_summary.length} calls</span></div>`;
    html += `<div class="tac-mailbox-bar">` + d.mailbox_summary.map(m =>
      `<span class="tac-mbox-pill" onclick="switchTacTab('inbox');document.getElementById('tac-inbox-call').value='${escHtml(m.to_call)}';renderInboxFilterCall('${escHtml(m.to_call)}')">${escHtml(m.to_call)}<span class="cnt">${m.pending_count}/${m.total_count}</span></span>`
    ).join('') + `</div>`;
  }

  // Active Nets Roll-up
  html += `<div class="tac-section-hdr"><span>Active Nets</span><span>${(d.nets || []).length}</span></div>`;
  if (d.nets && d.nets.length) {
    html += d.nets.slice(0, 6).map(n => `<div class="tac-card" style="cursor:pointer;" onclick="openNetInTactical('${escHtml(n.name)}')">
      <div class="tac-card-top">
        <span class="event-call grp">${n.pinned ? '★ ' : ''}${escHtml(n.name)}</span>
        ${n.net_control ? `<span class="tac-chip"><b>NCS</b>${escHtml(n.net_control)}</span>` : ''}
        <span class="tac-meta" style="margin-left:auto;">${n.last_activity_at ? fmtAge(n.last_activity_at) : 'idle'}</span>
      </div>
      <div class="tac-meta">${n.active_station_count} stations · ${n.checkin_count} check-ins · ${n.report_count} reports · ${n.event_count} events</div>
    </div>`).join('');
  } else {
    html += `<div class="tac-card"><span class="tac-meta">No net traffic in selected window</span></div>`;
  }

  // Recent Tactical Reports
  html += `<div class="tac-section-hdr"><span>Recent Reports</span><span>${(d.reports || []).length}</span></div>`;
  if (d.reports && d.reports.length) {
    html += d.reports.slice(0, 6).map(_renderReportCard).join('');
  } else {
    html += `<div class="tac-card"><span class="tac-meta">No structured reports yet (CHECK-IN, SITREP, SALUTE, POSREP, SPOT, WX)</span></div>`;
  }

  // Bulletins
  if (d.bulletins && d.bulletins.length) {
    html += `<div class="tac-section-hdr"><span>Bulletins</span><span>${d.bulletins.length}</span></div>`;
    html += d.bulletins.slice(0, 5).map(_renderMessageCard).join('');
  }

  // Monitoring & Relay Stations
  if (d.monitoring && d.monitoring.length) {
    html += `<div class="tac-section-hdr"><span>Monitoring / Relay Stations</span><span>${d.monitoring.length}</span></div>`;
    html += d.monitoring.slice(0, 8).map(m => `<div class="tac-card" style="cursor:pointer;" onclick="selectStation('${escHtml(m.callsign)}')">
      <div class="tac-card-top">
        <span class="event-call src">${escHtml(m.callsign)}</span>
        ${m.best_grid ? `<span class="tac-chip">${escHtml(m.best_grid)}</span>` : ''}
        ${m.last_snr !== null && m.last_snr !== undefined ? `<span class="event-snr">${m.last_snr > 0 ? '+' : ''}${m.last_snr}dB</span>` : ''}
        <span class="tac-meta" style="margin-left:auto;">${m.relay_hearing_count} hear/relay · ${m.activity_count} rx · ${fmtAge(m.last_seen_at)}</span>
      </div>
    </div>`).join('');
  }

  el.innerHTML = html;
}

function _renderMessageCard(m) {
  const relayTxt = m.relay_call ? ` <span class="tac-meta">via ${escHtml(m.relay_call)}</span>` : '';
  const statusTag = m.kind === 'msg_to'
    ? `<span class="tac-chip">${escHtml(m.status)}</span>` : '';
  return `<div class="tac-card ${m.priority === 'emergency' ? 'emerg' : (m.priority === 'urgent' ? 'urgent' : '')}">
    <div class="tac-card-top">
      <span class="tac-kind tk-${escHtml(m.kind)}">${escHtml(m.kind.toUpperCase())}</span>
      ${m.from_call ? `<span class="event-call src" style="cursor:pointer;" onclick="selectStation('${escHtml(m.from_call)}')">${escHtml(m.from_call)}</span>` : ''}
      ${m.to_call ? `→ <span class="event-call dst" style="cursor:pointer;" onclick="selectStation('${escHtml(m.to_call)}')">${escHtml(m.to_call)}</span>` : ''}
      ${relayTxt}
      ${m.group_name ? `<span class="event-call grp">${escHtml(m.group_name)}</span>` : ''}
      ${m.msg_ref ? `<span class="tac-chip">#${escHtml(m.msg_ref)}</span>` : ''}
      ${statusTag}
      <span class="tac-meta" style="margin-left:auto;">${fmtTime(m.timestamp)}</span>
    </div>
    <div class="tac-body">${escHtml(m.body || '')}</div>
  </div>`;
}

function renderTacInbox() {
  const mboxEl = document.getElementById('tac-inbox-mailbox');
  const listEl = document.getElementById('tac-inbox-list');
  if (!mboxEl || !listEl || !_tacInboxData) return;

  const summary = _tacInboxData.mailbox_summary || [];
  if (summary.length) {
    mboxEl.innerHTML = `<div class="tac-mailbox-bar">` + summary.map(m =>
      `<span class="tac-mbox-pill" onclick="document.getElementById('tac-inbox-call').value='${escHtml(m.to_call)}';renderInboxFilterCall('${escHtml(m.to_call)}')" title="From: ${escHtml(m.from_calls.join(', '))}">${escHtml(m.to_call)}<span class="cnt">${m.pending_count}/${m.total_count}</span></span>`
    ).join('') + `</div>`;
  } else {
    mboxEl.innerHTML = '';
  }

  const items = _tacInboxData.items || [];
  if (!items.length) {
    listEl.innerHTML = '<div class="empty-state">No store-and-forward messages or bulletins in window</div>';
    return;
  }
  listEl.innerHTML = items.map(_renderMessageCard).join('');
}

function _renderReportCard(rep) {
  const fields = rep.fields || {};
  const chips = Object.entries(fields).map(([k, v]) =>
    `<span class="tac-chip"><b>${escHtml(k)}</b>${escHtml(v)}</span>`
  ).join('');
  return `<div class="tac-card ${rep.priority === 'emergency' ? 'emerg' : (rep.priority === 'urgent' ? 'urgent' : '')}">
    <div class="tac-card-top">
      <span class="tac-kind tk-${escHtml(rep.report_type)}">${escHtml(rep.report_type)}</span>
      ${rep.priority !== 'normal' ? `<span class="tac-kind tk-EMERG">${escHtml(rep.priority.toUpperCase())}</span>` : ''}
      ${rep.from_call ? `<span class="event-call src" style="cursor:pointer;" onclick="selectStation('${escHtml(rep.from_call)}')">${escHtml(rep.from_call)}</span>` : ''}
      ${rep.group_name ? `<span class="event-call grp">${escHtml(rep.group_name)}</span>` : ''}
      ${rep.grid ? `<span class="tac-chip">${escHtml(rep.grid)}</span>` : ''}
      <span class="tac-meta" style="margin-left:auto;">${fmtTime(rep.timestamp)}</span>
    </div>
    ${chips ? `<div class="tac-chips">${chips}</div>` : `<div class="tac-body">${escHtml(rep.summary || rep.raw_text)}</div>`}
    <div class="tac-meta">${escHtml(rep.raw_text)}</div>
  </div>`;
}

function renderTacReports() {
  const listEl = document.getElementById('tac-reports-list');
  if (!listEl || !_tacReportsData) return;

  const counts = _tacReportsData.counts_by_type || {};
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  document.querySelectorAll('#tac-report-filters [data-rtype]').forEach(pill => {
    const rt = pill.dataset.rtype;
    const base = rt === 'ALL' ? 'All' : (rt === 'CHECK-IN' ? 'Check-In' : rt);
    const cnt = rt === 'ALL' ? total : (counts[rt] || 0);
    pill.textContent = cnt > 0 ? `${base} (${cnt})` : base;
  });

  const items = _tacReportsData.items || [];
  if (!items.length) {
    listEl.innerHTML = '<div class="empty-state">No tactical reports in window</div>';
    return;
  }
  listEl.innerHTML = items.map(_renderReportCard).join('');
}

function renderTacNets() {
  const stripEl = document.getElementById('tac-net-strip');
  const detailEl = document.getElementById('tac-net-detail');
  if (!stripEl || !detailEl) return;

  if (!_tacNetsData.length) {
    stripEl.innerHTML = '<span class="tac-meta">No active or pinned nets</span>';
    detailEl.innerHTML = '<div class="empty-state">Pin a net (e.g. @GHOSTNET) or wait for @GROUP traffic</div>';
    return;
  }

  stripEl.innerHTML = _tacNetsData.map(n => `<div class="tac-net-pill ${_tacSelectedNet === n.name ? 'active' : ''}" onclick="_tacSelectedNet='${escHtml(n.name)}';renderTacNets();">
    ${n.pinned ? '★ ' : ''}${escHtml(n.name)} (${n.active_station_count})
  </div>`).join('');

  const net = _tacNetsData.find(n => n.name === _tacSelectedNet) || _tacNetsData[0];
  if (!net) return;

  let html = `<div class="tac-card" style="background:var(--bg3);">
    <div class="tac-card-top">
      <span class="event-call grp" style="font-size:var(--fs-base);font-weight:700;">${escHtml(net.name)}</span>
      <button class="tac-btn ${net.pinned ? 'pinned' : ''}" onclick="saveNetConfig('${escHtml(net.name)}', {pinned: ${!net.pinned}})">${net.pinned ? '★ Pinned' : '☆ Pin'}</button>
      <button class="tac-btn" onclick="selectGroup('${escHtml(net.name)}')">Map Fit</button>
    </div>
    <div style="display:flex;gap:4px;margin-top:6px;align-items:center;">
      <input class="tac-input" id="tac-ncs-input" placeholder="NCS callsign" value="${escHtml(net.net_control || '')}" style="width:105px;">
      <button class="tac-btn" onclick="saveNetConfig('${escHtml(net.name)}', {net_control: document.getElementById('tac-ncs-input').value})">Set NCS</button>
      <span class="tac-meta" style="margin-left:auto;">${net.checkin_count} check-ins · ${net.report_count} reports</span>
    </div>
  </div>`;

  html += `<div class="tac-section-hdr"><span>Net Roster</span><span>${net.roster.length} stations</span></div>`;
  if (net.roster.length) {
    html += net.roster.map(m => {
      const snrStr = m.last_snr !== null && m.last_snr !== undefined
        ? `${m.last_snr > 0 ? '+' : ''}${m.last_snr}dB` : '—';
      const hearsTxt = m.hears && m.hears.length
        ? `<div class="tac-link-tag">hears: ${m.hears.map(h => escHtml(h.call)).join(', ')}</div>` : '';
      const heardByTxt = m.heard_by && m.heard_by.length
        ? `<div class="tac-link-tag">heard by: ${m.heard_by.map(h => escHtml(h.call)).join(', ')}</div>` : '';
      return `<div class="tac-roster-row">
        <div class="tac-roster-top">
          <span class="event-call src" style="cursor:pointer;font-weight:700;" onclick="selectStation('${escHtml(m.callsign)}')">${escHtml(m.callsign)}</span>
          ${m.is_ncs ? '<span class="tac-kind tk-SALUTE">NCS</span>' : ''}
          ${m.checked_in ? '<span class="tac-kind tk-CHECK-IN">CKIN</span>' : ''}
          ${m.last_report_type ? `<span class="tac-kind tk-${escHtml(m.last_report_type)}">${escHtml(m.last_report_type)}</span>` : ''}
          <span class="tac-chip">${escHtml(m.best_grid || '—')}</span>
          <span class="event-snr">${snrStr}</span>
          <span class="tac-meta" style="margin-left:auto;">${m.last_heard_at ? fmtAge(m.last_heard_at) : '—'}</span>
        </div>
        ${m.last_report_summary ? `<div class="tac-meta">${escHtml(m.last_report_summary)}</div>` : ''}
        ${hearsTxt}${heardByTxt}
      </div>`;
    }).join('');
  } else {
    html += `<div class="tac-card"><span class="tac-meta">No stations heard in this net within window</span></div>`;
  }

  html += `<div class="tac-section-hdr"><span>Recent Net Traffic</span><span>${net.recent_traffic.length}</span></div>`;
  if (net.recent_traffic.length) {
    html += net.recent_traffic.map(ev => `<div class="tac-card">
      <div class="tac-card-top">
        <span class="event-time">${fmtTime(ev.timestamp)}</span>
        ${ev.source_station ? `<span class="event-call src" style="cursor:pointer;" onclick="selectStation('${escHtml(ev.source_station)}')">${escHtml(ev.source_station)}</span>` : ''}
        ${ev.tactical_type ? `<span class="ev-tac-badge">${escHtml(ev.tactical_type)}</span>` : ''}
      </div>
      <div class="tac-body">${escHtml(ev.raw_text)}</div>
    </div>`).join('');
  }

  detailEl.innerHTML = html;
}

async function saveNetConfig(name, patch) {
  try {
    const clean = encodeURIComponent(name);
    const r = await fetch(`${API}/api/tactical/nets/${clean}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    });
    if (r.ok) await fetchTacNets();
  } catch (e) {}
}

async function pinNewNet() {
  const inp = document.getElementById('tac-pin-net-input');
  if (!inp) return;
  const raw = inp.value.trim().toUpperCase();
  if (!raw) return;
  const name = raw.startsWith('@') ? raw : '@' + raw;
  inp.value = '';
  _tacSelectedNet = name;
  await saveNetConfig(name, { pinned: true });
}
