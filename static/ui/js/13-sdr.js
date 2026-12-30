// 13-sdr.js: JS8 heard by online SDRs (receive only): map layer and the SDR panel.
// Classic script: shares globals with the other files, loaded in number order.
// A ring on the map means an online SDR heard the station. A dot inside the ring
// means your own radio heard it too. A dashed line runs from your station to each
// SDR that heard you. Nothing here outlasts what your own radio hears: rings follow
// the Window like station dots, dashed lines the Line fade like connection lines.

const SDR_COLOR = '#b9a2ff';
const SDR_SHOW_KEY = 'js8t_map_sdr';
const POLL_SDR_MS = 8000;
const SDR_ROWS = 6;
let _sdr = null;                     // last /api/sdr answer
let _showSdr = localStorage.getItem(SDR_SHOW_KEY) !== '0';
let _sdrBtn = null;
let _sdrEdited = false;              // the setup form has changes that are not saved yet
let _sdrFilled = '';                 // the settings the form was last filled with
let _sdrDrawn = '';                  // what the layer shows now, to leave open popups alone

const sdrLayer = L.layerGroup().addTo(map);

const SdrControl = L.Control.extend({
  options: { position: 'topleft' },
  onAdd: function() {
    const btn = L.DomUtil.create('a', 'leaflet-bar leaflet-control map-reports-btn map-sdr-btn');
    btn.innerHTML = '&#9678;';
    btn.href = '#';
    btn.style.display = 'none';
    _sdrBtn = btn;
    L.DomEvent.on(btn, 'click', L.DomEvent.stop);
    L.DomEvent.on(btn, 'click', toggleSdrLayer);
    return btn;
  }
});
new SdrControl().addTo(map);

function toggleSdrLayer() {
  _showSdr = !_showSdr;
  try { localStorage.setItem(SDR_SHOW_KEY, _showSdr ? '1' : '0'); } catch (e) {}
  drawSdr();
}

function sdrMHz(hz) { return (hz / 1e6).toFixed(3); }
function sdrSnr(snr) { return snr == null ? '' : `${snr > 0 ? '+' : ''}${snr} dB`; }

function sdrPlaced() {
  if (!_sdr) return [];
  return _sdr.stations.map(s => ({ s, ll: s.grid ? gridToLatLon(s.grid) : null })).filter(x => x.ll);
}

function _sdrHeardRows(s) {
  const rows = s.heard.map(h => [h.sdr, sdrMHz(h.dial_hz), sdrSnr(h.snr), fmtAge(h.at)]);
  if (s.radio_at) rows.push(['Your radio', '', sdrSnr(s.radio_snr), fmtAge(s.radio_at)]);
  return rows.map(r => `<tr>${r.map(c => `<td>${escHtml(c)}</td>`).join('')}</tr>`).join('');
}

function _sdrPopup(s) {
  const last = _sdr.messages.find(m => m.from_call === s.callsign);
  return `<div class="popup-call" style="color:${SDR_COLOR}">${escHtml(s.callsign)} <span class="tac-meta">${escHtml(s.grid || '')}</span></div>
    <table class="sdr-tbl">${_sdrHeardRows(s)}</table>
    ${s.radio_at ? '' : '<div class="tac-meta">Not heard by your radio in this time window</div>'}
    ${last ? `<div class="mesh-popup-text">“${escHtml(last.text)}”</div>` : ''}`;
}

// SDRs that heard your own station, newest report of each, where the SDR's grid is known
function _sdrHeardMe() {
  const seen = new Set();
  return _sdr.me.filter(h => !seen.has(h.sdr) && seen.add(h.sdr)).map(h => {
    const r = _sdr.status.sdrs.find(x => x.name === h.sdr);
    return { ...h, ll: r && r.grid ? gridToLatLon(r.grid) : null, fade: lineFade(h.at) };
  }).filter(h => h.ll && h.fade);
}

function drawSdr() {
  const placed = sdrPlaced();
  const on = !!(_sdr && _sdr.status.enabled);
  if (_sdrBtn) {
    _sdrBtn.style.display = on || placed.length ? 'block' : 'none';
    _sdrBtn.classList.toggle('active', _showSdr);
    _sdrBtn.title = _showSdr ? `Heard by online SDRs: ON (${placed.length} with a position). Click to hide.`
                             : 'Heard by online SDRs: OFF. Click to show.';
  }
  const show = _showSdr && !_replayNow;
  const labels = map.getZoom() >= 5;
  const spots = new Map();
  if (show) placed.forEach(({ s, ll }) => {
    const k = ll.map(v => v.toFixed(4)).join();
    if (!spots.has(k)) spots.set(k, { ll, list: [] });
    spots.get(k).list.push(s);
  });
  const receivers = show && on ? _sdr.status.sdrs.filter(r => r.on && r.grid && gridToLatLon(r.grid)) : [];
  const home = _myGrid ? gridToLatLon(_myGrid) : null;
  const heardMe = show && home ? _sdrHeardMe() : [];
  const sig = JSON.stringify([labels, home, heardMe, [...spots.values()], receivers, [...spots.values()].map(p => ageClass(p.list[0].last_heard_at))]);
  if (sig === _sdrDrawn) return;
  let open = '';                               // the popup being read is opened again after the redraw
  sdrLayer.eachLayer(l => { if (l.isPopupOpen && l.isPopupOpen()) open = l.sdrKey; });
  const reopen = (marker, key) => {
    marker.sdrKey = key;
    if (key !== open) return;
    const p = marker.getPopup();
    p.options.autoPan = false;
    marker.openPopup();
    p.options.autoPan = true;
  };
  _sdrDrawn = sig;
  sdrLayer.clearLayers();
  heardMe.forEach(h => {
    const tip = `${h.sdr} heard you: ${sdrMHz(h.dial_hz)} ${sdrSnr(h.snr)}, ${fmtAge(h.at)}`;
    L.polyline([home, h.ll], { color: SDR_COLOR, weight: 3, dashArray: '8 6',
      opacity: 0.95 * h.fade })
      .bindTooltip(escHtml(tip), { sticky: true }).addTo(sdrLayer);
  });
  receivers.forEach(r => {
    const marker = L.marker(gridToLatLon(r.grid), { zIndexOffset: 300, title: `Online SDR: ${r.name}`,
      icon: L.divIcon({ className: 'sdr-mark', iconSize: [20, 20], iconAnchor: [10, 10],
        html: `<svg width="20" height="20" viewBox="0 0 20 20"><path d="M10 9 L5 18 H15 Z M4 2 a8 8 0 0 0 0 9 M16 2 a8 8 0 0 1 0 9" fill="none" stroke="${SDR_COLOR}" stroke-width="1.8"/><circle cx="10" cy="7" r="2.2" fill="${SDR_COLOR}"/></svg>` }) })
      .bindPopup(`<div class="popup-call" style="color:${SDR_COLOR}">${escHtml(r.name)}</div><div class="tac-meta">Online SDR, ${escHtml(r.address)}</div>`)
      .addTo(sdrLayer);
    reopen(marker, `sdr ${r.address}`);
  });
  spots.forEach(({ ll, list }, key) => {
    const s = list[0];                         // newest heard first, as the server sorts
    const opacity = { current: 1, recent: 0.75, stale: 0.4 }[ageClass(s.last_heard_at)];
    const marker = L.marker(ll, { zIndexOffset: 200, title: list.map(x => `${x.callsign}: heard by ${x.radio_at ? 'online SDRs and your radio' : 'online SDRs only'}`).join('\n'),
      icon: L.divIcon({ className: 'sdr-mark', iconSize: [26, 26], iconAnchor: [13, 13],
        html: `<svg width="26" height="26" viewBox="0 0 26 26" style="opacity:${opacity}"><circle cx="13" cy="13" r="10.5" fill="rgba(185,162,255,0.10)" stroke="${SDR_COLOR}" stroke-width="2"/></svg>` }) })
      .bindPopup(list.map(_sdrPopup).join('<hr class="mesh-hr">'), { maxHeight: 280 }).addTo(sdrLayer);
    reopen(marker, key);
    if (labels) {
      const names = s.callsign + (list.length > 1 ? ` +${list.length - 1}` : '');
      if (list.every(x => x.radio_at)) return;   // the station layer already names it
      L.marker(ll, { interactive: false, icon: L.divIcon({ className: '', iconSize: [160, 14], iconAnchor: [0, 7],
        html: `<div class="rpt-label" style="color:${SDR_COLOR};opacity:${opacity};margin-left:16px;">${escHtml(names)}</div>` }) }).addTo(sdrLayer);
    }
  });
}
map.on('zoomend', drawSdr);

// ── SDR panel: Heard ──────────────────────────────────────
function _sdrFeedText(f) {
  const where = `${f.sdr}, ${f.dials.map(sdrMHz).join(' + ')}`;
  if (f.state === 'listening') {
    if (f.detail) return `${where}: ${f.detail}`;
    return `${where}: listening, ${f.frames ? `${f.frames} frame${f.frames === 1 ? '' : 's'}, last ${fmtAge(f.last_frame_at)}` : 'nothing decoded yet'}`;
  }
  return `${where}: ${f.state !== 'connecting' ? f.detail : 'connecting…'}`;
}

// Is it working right now? Live means the decoder went through sound from an SDR in the
// last minute and a half, whether or not anyone was transmitting (a Slow slot is 30 s).
const SDR_LIVE_S = 90;
function sdrLive() {
  if (_trackerDown) return { state: 'err', text: 'Stopped', why: 'The tracker is not running, so nothing is being heard.' };
  const st = _sdr.status;
  if (!st.enabled) return { state: '', text: 'Off', why: st.detail || st.tools_missing || 'Not listening. Switch it on under Stations and frequencies.' };
  const live = st.feeds.filter(f => f.checked_ago_s != null && f.checked_ago_s < SDR_LIVE_S);
  if (live.length) {
    const ago = Math.min(...live.map(f => f.checked_ago_s));
    return { state: 'ok', text: 'Live', why: `${live.length} of ${st.feeds.length} streams being decoded, last check ${ago} s ago` };
  }
  if (!st.detail && (!st.feeds.length || st.feeds.some(f => f.state === 'connecting' || (f.state === 'listening' && !f.detail && f.checked_ago_s == null))))
    return { state: 'warn', text: 'Starting', why: 'Connecting. This takes up to a minute.' };
  return { state: 'err', text: 'Not hearing', why: st.detail || 'No SDR is sending sound now. The lines below say why.' };
}

function _sdrShowLive() {
  const st = _sdr.status, live = sdrLive();
  const dot = `<span class="hc-dot ${live.state}"></span>${live.text}`;
  document.getElementById('s-sdr-block').classList.toggle('hidden', !!st.tools_missing && !st.enabled);
  document.getElementById('s-sdr-block').title = `Online SDRs: ${live.why}. Click for details.`.replace('..', '.');
  document.getElementById('s-sdr').innerHTML = dot;
  document.getElementById('sdr-live').innerHTML = dot;
}

function _sdrSummary(st) {
  if (_trackerDown) return 'The tracker is not running. What is below is old.';
  if (st.detail) return st.detail;
  if (!st.enabled) return st.tools_missing || 'Off. Switch it on under Stations and frequencies.';
  const up = st.feeds.filter(f => f.state === 'listening').length;
  const stops = st.stops_at ? `, stops at ${new Date(st.stops_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}` : '';
  const slow = st.skipped ? ` · this computer can't keep up (${st.skipped} skipped): use fewer SDRs or speeds` : '';
  const live = sdrLive();
  const check = live.state === 'ok' ? live.why : `${up} of ${st.feeds.length} streams listening`;
  return `${check}${stops}${slow}`;
}

// The same transmission heard by several SDRs is one message, heard by several
function _sdrMerged() {
  const out = [];
  _sdr.messages.forEach(m => {
    const by = `${m.sdr} ${sdrSnr(m.snr)}`.trim();
    const same = out.find(o => o.text === m.text && o.dial_hz === m.dial_hz && !o.sdrs.includes(m.sdr)
      && Math.abs(new Date(o.timestamp) - new Date(m.timestamp)) < 20000);
    if (same) { same.by.push(by); same.sdrs.push(m.sdr); }
    else out.push({ ...m, by: [by], sdrs: [m.sdr] });
  });
  return out;
}

function renderSdrTab() {
  if (!_sdr) return;
  const st = _sdr.status;
  document.getElementById('sdr-state').textContent = _sdrSummary(st);
  _sdrShowLive();
  document.getElementById('sdr-feeds').innerHTML = st.feeds.map(f =>
    `<div class="sdr-feed" style="${f.state === 'waiting' || f.state === 'stopped' || f.detail ? 'color:var(--amber)' : ''}">${escHtml(_sdrFeedText(f))}</div>`).join('');
  document.getElementById('sdr-me').innerHTML = _sdr.me.length
    ? `<div class="mesh-head">Heard you</div><table class="sdr-tbl">${_sdrHeardRows({ heard: _sdr.me })}</table>` : '';
  const sdrs = [...new Set(_sdr.stations.flatMap(s => s.heard.map(h => h.sdr)))].sort();
  const cell = (s, name) => {
    const hs = s.heard.filter(h => h.sdr === name);
    return `<td title="${escHtml(hs.map(h => `${sdrMHz(h.dial_hz)} ${fmtAge(h.at)}`).join(', '))}">${hs.length ? escHtml(hs[0].snr ?? 'yes') : '·'}</td>`;
  };
  const rows = _sdr.stations.map(s => {
    const ll = s.grid ? gridToLatLon(s.grid) : null;
    return `<tr class="${ll ? 'placed' : ''}" ${ll ? `onclick="map.setView([${ll.map(Number).join()}], Math.max(map.getZoom(), 7))" title="Show on the map"` : ''}>
      <td class="sdr-call">${escHtml(s.callsign)}</td><td>${escHtml(s.grid || '')}</td>
      <td>${s.radio_at ? escHtml(s.radio_snr ?? 'yes') : '·'}</td>${sdrs.map(n => cell(s, n)).join('')}
      <td class="tac-meta">${escHtml(fmtAge(s.last_heard_at))}</td></tr>`;
  }).join('');
  document.getElementById('sdr-stations').innerHTML = rows
    ? `<table class="sdr-tbl sdr-wide"><tr><th>Station</th><th>Grid</th><th title="SNR in dB, from your own JS8Call">Your radio</th>${sdrs.map(n => `<th>${escHtml(n)}</th>`).join('')}<th></th></tr>${rows}</table>`
    : '<div class="empty-state">No stations in this time window</div>';
  document.getElementById('sdr-messages').innerHTML = _sdrMerged().map(m => `<div class="held-card">
      <div class="held-top"><span class="sdr-call">${escHtml(sdrMHz(m.dial_hz))}</span>
        <span class="tac-meta">${escHtml(m.by.join(', '))}</span>
        <span class="tac-meta" style="margin-left:auto;" title="${escHtml(m.timestamp)}">${escHtml(fmtAge(m.timestamp))}</span></div>
      <div class="held-body">${escHtml(m.text)}${m.missing ? ` <span class="tac-meta">(${escHtml(m.missing.replace(',', ' and '))} missing)</span>` : ''}</div></div>`).join('')
    || '<div class="empty-state">No messages in this time window</div>';
}

async function fetchSdr() {
  try {
    const r = await fetch(`${API}/api/sdr?minutes=${activeWindowMin || 360}`);
    if (!r.ok) return;
    _sdr = await r.json();
  } catch (e) {
    if (_sdr) renderSdrTab();                  // says that it stopped
    return;
  }
  drawSdr();
  renderSdrTab();
  _sdrFillForm();
  _sdrSettingsMsg();
}

// ── SDR panel: Stations and frequencies ────────────────────────────────
function _sdrSettingsMsg(err) {
  const msg = document.getElementById('sdr-msg');
  if (err) { msg.style.color = 'var(--red)'; msg.textContent = err; return; }
  const st = _sdr.status;
  document.getElementById('sdr-enabled').checked = st.enabled;
  if (_sdrEdited) { msg.style.color = 'var(--amber)'; msg.textContent = 'Not saved yet. Press Save SDRs to use these.'; return; }
  const listening = st.feeds.some(f => f.state === 'listening');
  msg.style.color = st.enabled && listening ? 'var(--green)' : st.enabled || st.tools_missing || st.detail ? 'var(--amber)' : 'var(--text-mute)';
  msg.textContent = `${_sdrSummary(st)}${st.enabled && !listening && st.feeds[0] ? '. ' + _sdrFeedText(st.feeds[0]) : ''}`;
}

// Shows the saved settings, unless the form is being edited or shows them already
function _sdrFillForm() {
  const st = _sdr.status;
  const now = JSON.stringify([st.dials, st.stop_after_h, st.ident, st.speeds, st.sdrs]);
  if (_sdrEdited || now === _sdrFilled) return;
  _sdrFilled = now;
  document.getElementById('sdr-dials').value = st.dials.map(sdrMHz).join(', ');
  document.getElementById('sdr-hours').value = String(st.stop_after_h);
  document.getElementById('sdr-ident').value = st.ident;
  document.querySelectorAll('[data-sdrspeed]').forEach(b => { b.checked = st.speeds.includes(b.dataset.sdrspeed); });
  document.getElementById('sdr-known').innerHTML = [...st.suggested, ...st.known].map(k =>
    `<option value="${escHtml(k.address)}">${escHtml(k.name)}</option>`).join('');
  _sdrFillRows(st.sdrs);
}

function _sdrFillRows(sdrs) {
  document.getElementById('sdr-rows').innerHTML = Array.from({ length: SDR_ROWS }, (_, i) => {
    const r = sdrs[i] || { name: '', address: '', grid: '', dials: [], on: false };
    return `<div class="sdr-row"><input type="checkbox" class="sdr-on" ${r.on ? 'checked' : ''} title="Listen to this SDR">
      <input class="settings-input sdr-name" value="${escHtml(r.name)}" placeholder="Name" maxlength="24">
      <input class="settings-input sdr-grid" value="${escHtml(r.grid)}" placeholder="Grid" maxlength="6" title="Where the SDR is, for the map (optional)">
      <input class="settings-input sdr-addr" value="${escHtml(r.address)}" list="sdr-known" onchange="_sdrPicked(this)" placeholder="http://…:8073" title="A KiwiSDR's address, as copied from the browser, or pick one from the list">
      <input class="settings-input sdr-own" value="${escHtml(r.dials.map(sdrMHz).join(', '))}" placeholder="all" title="Only these frequencies on this SDR. Empty: all of the above."></div>`;
  }).join('');
}

// An address picked from the list brings its name and grid along
function _sdrPicked(el) {
  const k = [..._sdr.status.suggested, ..._sdr.status.known].find(x => x.address === el.value);
  if (!k) return;
  const row = el.closest('.sdr-row');
  row.querySelector('.sdr-name').value = k.name;
  row.querySelector('.sdr-grid').value = k.grid;
  row.querySelector('.sdr-own').value = (k.dials || []).map(sdrMHz).join(', ');
  row.querySelector('.sdr-on').checked = true;
}

function useSuggestedSdrs() {
  if (!_sdr) return;
  _sdrFillRows(_sdr.status.suggested);
  _sdrEdited = true;
  _sdrSettingsMsg();
}

function _sdrDials(text) {                        // 7078 (kHz) or 7.078 (MHz)
  return text.split(/[,;\s]+/).filter(Boolean).map(t => parseFloat(t)).map(v => Math.round(v >= 100 ? v * 1000 : v * 1e6));
}

async function saveSdr() {
  const dials = _sdrDials(document.getElementById('sdr-dials').value);
  const rows = [...document.querySelectorAll('#sdr-rows .sdr-row')].map(r => ({
      on: r.querySelector('.sdr-on').checked, name: r.querySelector('.sdr-name').value,
      address: r.querySelector('.sdr-addr').value, grid: r.querySelector('.sdr-grid').value,
      dials: _sdrDials(r.querySelector('.sdr-own').value) }));
  if ([dials, ...rows.map(r => r.dials)].flat().some(d => !Number.isFinite(d))) { _sdrSettingsMsg('Frequencies: like 7.078, 7.107, 7.115'); return; }
  const body = {
    enabled: document.getElementById('sdr-enabled').checked,
    dials,
    speeds: [...document.querySelectorAll('[data-sdrspeed]')].filter(b => b.checked).map(b => b.dataset.sdrspeed),
    ident: document.getElementById('sdr-ident').value,
    stop_after_h: Number(document.getElementById('sdr-hours').value),
    sdrs: rows,
  };
  try {
    const r = await fetch(`${API}/api/sdr`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) {
      document.getElementById('sdr-enabled').checked = _sdr ? _sdr.status.enabled : false;
      _sdrSettingsMsg(typeof j.detail === 'string' ? j.detail : 'Could not save');
      return;
    }
  } catch (e) { _sdrSettingsMsg('Could not reach the tracker'); return; }
  _sdrEdited = false;
  _sdrFilled = '';
  setTimeout(fetchSdr, 600);
}

fetchSdr();
setInterval(() => { if (_replayNow) drawSdr(); else fetchSdr(); }, POLL_SDR_MS);
