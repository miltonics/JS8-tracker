// 11-voacap.js: HF predictions (voacapl): the "Predicted" map layer, the path chart
// in the station card, and the prediction settings.
// Classic script: shares globals with the other files, loaded in number order.

// ── PREDICTION COLOURS (shared by the map layer and the path chart) ──
// Reliability = chance a JS8 signal is decodable (VOACAP REL). Violet so it never
// reads as the SNR colours of the propagation cloud.
const VOA_BINS = [
  { min: 90, rgba: 'rgba(168,85,247,0.42)', label: 'over 90%' },
  { min: 50, rgba: 'rgba(168,85,247,0.24)', label: '50–90%' },
  { min: 10, rgba: 'rgba(168,85,247,0.09)', label: '10–50%' },
];
function voaColor(rel) {
  if (rel == null) return null;
  const b = VOA_BINS.find(x => rel >= x.min);
  return b ? b.rgba : null;
}
const VOA_MODE_NAME = { slow: 'JS8 Slow', normal: 'JS8 Normal', fast: 'JS8 Fast', turbo: 'JS8 Turbo' };
function _voaParamsTxt(p) {
  return `${p.power_w} W · ${VOA_MODE_NAME[p.mode] || p.mode} · ${p.noise_name} noise · SSN ${Math.round(p.ssn)}`;
}

// ── MAP LAYER ──────────────────────────────────────────────
const VOA_KEY = 'js8t_voacap';
let _voa = Object.assign({ on: false, band: '40m', off: 0 },
  (() => { try { return JSON.parse(localStorage.getItem(VOA_KEY) || '{}'); } catch (e) { return {}; } })());
let _voaInfo = null;          // /api/voacap
let _voaData = null;          // last ready area result
let _voaState = '';           // '', 'computing', 'error: …'
let _voaBtn = null, _voaBar = null, _voaLegend = null, _voaRetry = null, _voaCursor = '';

map.createPane('voacap');
map.getPane('voacap').style.zIndex = 360;            // under the cloud (380) and markers
map.getPane('voacap').style.pointerEvents = 'none';
map.getPane('voacap').classList.add('voa-pane');
const voaLayer = L.layerGroup().addTo(map);

function _voaSave() { try { localStorage.setItem(VOA_KEY, JSON.stringify(_voa)); } catch (e) {} }
function _voaHour() { const h = _voaInfo ? _voaInfo.utc_hour : new Date().getUTCHours(); return (h + _voa.off) % 24; }

const VoaControl = L.Control.extend({
  options: { position: 'topleft' },
  onAdd() {
    const btn = L.DomUtil.create('a', 'leaflet-bar leaflet-control map-reports-btn voa-btn');
    btn.textContent = 'VOA';
    btn.href = '#';
    _voaBtn = btn;
    L.DomEvent.on(btn, 'click', L.DomEvent.stop);
    L.DomEvent.on(btn, 'click', () => setVoa({ on: !_voa.on }));
    return btn;
  },
});
new VoaControl().addTo(map);

function setVoa(patch) {
  Object.assign(_voa, patch);
  _voaSave();
  drawVoa();
}

async function fetchVoaInfo() {
  try { const r = await fetch(`${API}/api/voacap`); if (r.ok) _voaInfo = await r.json(); } catch (e) {}
  return _voaInfo;
}

function _voaUi() {
  if (_voaBtn) {
    _voaBtn.classList.toggle('active', _voa.on);
    _voaBtn.title = _voa.on ? 'Predicted coverage (VOACAP): ON. Click to hide.'
      : 'Predicted coverage (VOACAP): where your signal should be decodable, by band and hour';
  }
  if (!_voa.on) {
    if (_voaBar) { map.removeControl(_voaBar); _voaBar = null; }
    if (_voaLegend) { map.removeControl(_voaLegend); _voaLegend = null; }
    return;
  }
  if (!_voaBar) {
    _voaBar = L.control({ position: 'topright' });
    _voaBar.onAdd = () => {
      const div = L.DomUtil.create('div', 'voa-bar');
      L.DomEvent.disableClickPropagation(div);
      L.DomEvent.disableScrollPropagation(div);
      return div;
    };
    _voaBar.addTo(map);
  }
  const div = _voaBar.getContainer();
  const bands = (_voaInfo && _voaInfo.bands) || ['80m', '40m', '30m', '20m', '17m', '15m', '10m'];
  const h = _voaHour();
  div.innerHTML = `<div class="voa-bands">${bands.map(b =>
      `<span class="voa-chip ${b === _voa.band ? 'active' : ''}" data-band="${b}">${b.replace('m', '')}</span>`).join('')}</div>
    <div class="voa-hour"><input type="range" min="0" max="23" value="${_voa.off}" id="voa-off">
      <span id="voa-hlabel">${String(h).padStart(2, '0')}Z ${_voa.off ? `(+${_voa.off}h)` : 'now'}</span></div>`;
  div.querySelectorAll('.voa-chip').forEach(c => c.onclick = () => setVoa({ band: c.dataset.band }));
  const sl = div.querySelector('#voa-off');
  sl.oninput = () => {                     // label follows the drag; the map follows on release
    const hh = ((_voaInfo ? _voaInfo.utc_hour : new Date().getUTCHours()) + +sl.value) % 24;
    div.querySelector('#voa-hlabel').textContent = `${String(hh).padStart(2, '0')}Z ${+sl.value ? `(+${sl.value}h)` : 'now'}`;
  };
  sl.onchange = () => setVoa({ off: +sl.value });
  _voaDrawLegend();
}

function _voaDrawLegend() {
  if (!_voa.on) return;
  if (!_voaLegend) {
    _voaLegend = L.control({ position: 'bottomleft' });
    _voaLegend.onAdd = () => {
      const div = L.DomUtil.create('div', 'cloud-legend voa-legend');
      L.DomEvent.disableClickPropagation(div);
      return div;
    };
    _voaLegend.addTo(map);
  }
  const div = _voaLegend.getContainer();
  const p = (_voaData && _voaData.params) || (_voaInfo && _voaInfo.params);
  const h = String(_voaHour()).padStart(2, '0');
  const q = _voaInfo && _voaInfo.queue;
  const status = _voaState === 'computing'
      ? `<div class="voa-busy">computing ${_voa.band} ${h}Z… (about 9 s per hour)</div>`
      : _voaState.startsWith('error') ? `<div class="voa-err">${escHtml(_voaState.slice(7))}</div>`
      : q && q.waiting ? `<div style="color:var(--text-mute)">filling in the rest of the day: ${q.waiting} hours to go</div>` : '';
  div.innerHTML = `<span class="x" title="Turn the prediction off">×</span><b>Predicted</b> · ${_voa.band} · ${h}Z
    ${VOA_BINS.map(b => `<div><span class="sw sq" style="background:${b.rgba.replace(/[\d.]+\)$/, '0.9)')}"></span>${b.label}</div>`).join('')}
    ${p ? `<div style="color:var(--text-mute)">from ${escHtml((_voaData && _voaData.my_grid) || (_voaInfo && _voaInfo.my_grid) || '?')} · ${escHtml(_voaParamsTxt(p))}</div>` : ''}
    <div style="color:var(--text-mute)">VOACAP monthly prediction, not measured${_voaCursor ? ` · ${_voaCursor}` : ''}</div>${status}`;
  div.querySelector('.x').onclick = () => setVoa({ on: false });
}

async function drawVoa() {
  clearTimeout(_voaRetry);
  if (!_voa.on) { voaLayer.clearLayers(); _voaData = null; _voaState = ''; _voaCursor = ''; _voaUi(); return; }
  if (!_voaInfo) await fetchVoaInfo();
  _voaUi();
  if (_voaInfo && !_voaInfo.available) { _voaState = 'error: ' + _voaInfo.reason; voaLayer.clearLayers(); _voaDrawLegend(); return; }
  const band = _voa.band, hour = _voaHour();
  let d;
  try {
    const r = await fetch(`${API}/api/voacap/area?band=${encodeURIComponent(band)}&hour=${hour}`);
    d = await r.json().catch(() => ({}));
    if (!r.ok) { _voaState = 'error: ' + (typeof d.detail === 'string' ? d.detail : `HTTP ${r.status}`); _voaDrawLegend(); return; }
  } catch (e) { _voaState = 'error: could not reach the tracker'; _voaDrawLegend(); return; }
  if (!_voa.on || band !== _voa.band || hour !== _voaHour()) return;     // changed while waiting
  if (!d.ready) {
    _voaState = d.last_error ? 'error: ' + d.last_error : 'computing';
    fetchVoaInfo().then(_voaDrawLegend);
    _voaRetry = setTimeout(drawVoa, d.last_error ? 15000 : 2500);
    return;
  }
  _voaState = '';
  _voaData = d;
  _voaRaster(d);
  fetchVoaInfo().then(_voaDrawLegend);
  _voaDrawLegend();
}

// One canvas in the map's own projection (like the cloud), one block per grid
// square, kept crisp when zoomed (CSS image-rendering on the pane).
function _voaRaster(d) {
  const g = d.grid, n = g.n, rel = d.rel;
  const Z = 3, LATMAX = 84;
  const tl = map.project([LATMAX, -180], Z), br = map.project([-LATMAX, 180], Z);
  const W = Math.ceil(br.x - tl.x), H = Math.ceil(br.y - tl.y);
  const cv = document.createElement('canvas');
  cv.width = W; cv.height = H;
  const ctx = cv.getContext('2d');
  for (let j = 0; j < n; j++) {
    const lat = g.lat0 + j * g.dlat;
    if (lat < -LATMAX || lat > LATMAX) continue;
    // rounded shared edges: neighbouring cells meet exactly, no overlap to double the shade
    const y0 = Math.round(map.project([Math.min(LATMAX, lat + g.dlat / 2), 0], Z).y - tl.y);
    const y1 = Math.round(map.project([Math.max(-LATMAX, lat - g.dlat / 2), 0], Z).y - tl.y);
    for (let i = 0; i < n; i++) {
      const c = voaColor(rel[j * n + i]);
      if (!c) continue;
      const lon = g.lon0 + i * g.dlon;
      const x0 = Math.round(map.project([0, lon - g.dlon / 2], Z).x - tl.x);
      const x1 = Math.round(map.project([0, lon + g.dlon / 2], Z).x - tl.x);
      ctx.fillStyle = c;
      ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
    }
  }
  voaLayer.clearLayers();
  L.imageOverlay(cv.toDataURL(), L.latLngBounds(map.unproject(tl, Z), map.unproject(br, Z)),
    { pane: 'voacap', interactive: false, opacity: 1 }).addTo(voaLayer);
}

// Under the cursor: grid square and predicted reliability, in the legend
map.on('mousemove', e => {
  if (!_voa.on || !_voaData) return;
  const g = _voaData.grid;
  const j = Math.round((e.latlng.lat - g.lat0) / g.dlat), i = Math.round((((e.latlng.lng + 540) % 360) - 180 - g.lon0) / g.dlon);
  if (j < 0 || j >= g.n || i < 0 || i >= g.n) return;
  const v = _voaData.rel[j * g.n + i];
  const sq = (typeof mhEncode === 'function') ? mhEncode(e.latlng.lat, e.latlng.lng).slice(0, 4) : '';
  const txt = `${sq} ${v}%`;
  if (txt !== _voaCursor) { _voaCursor = txt; _voaDrawLegend(); }
});

// The hour "now" moves on: redraw when the UTC hour turns over
setInterval(async () => {
  const before = _voaInfo && _voaInfo.utc_hour;
  await fetchVoaInfo();
  if (_voa.on && _voaInfo && _voaInfo.utc_hour !== before) drawVoa();
  else if (_voa.on) _voaDrawLegend();
}, 60000);

if (_voa.on) drawVoa(); else _voaUi();

// ── PATH CHART in the station card ─────────────────────────
async function loadVoacapPath(call) {
  const body = document.getElementById('sd-body');
  if (!body || _detailCall !== call) return;
  let box = document.getElementById('sd-voacap');
  if (!box) {
    box = document.createElement('div');
    box.id = 'sd-voacap';
    box.className = 'sd-section';
    const first = body.querySelector('.sd-section');          // right under Overview
    body.insertBefore(box, first ? first.nextSibling : null);
  }
  const title = '<div class="sd-section-title" title="VOACAP prediction for this month: chance a JS8 signal from you is decodable at their grid, by band and UTC hour">Predicted path (VOACAP)</div>';
  box.innerHTML = title + '<div class="tac-meta">Calculating…</div>';
  let d;
  try {
    const r = await fetch(`${API}/api/voacap/path/${encodeURIComponent(call)}`);
    d = await r.json().catch(() => ({}));
    if (_detailCall !== call) return;
    if (!r.ok) { box.innerHTML = title + `<div class="tac-meta">${escHtml(typeof d.detail === 'string' ? d.detail : 'No prediction')}</div>`; return; }
  } catch (e) { box.innerHTML = title + '<div class="tac-meta">Could not reach the tracker.</div>'; return; }
  const now = d.utc_hour;
  let best = null;
  for (const b of d.bands) { const v = d.rel[b][now]; if (v != null && (!best || v > best.v)) best = { b, v }; }
  const head = `<div class="voa-row"><span class="voa-lab"></span>${[...Array(24).keys()].map(h =>
      `<span class="voa-h ${h === now ? 'now' : ''}">${h % 3 === 0 ? String(h).padStart(2, '0') : ''}</span>`).join('')}</div>`;
  const rows = d.bands.map(b => `<div class="voa-row"><span class="voa-lab">${b}</span>${d.rel[b].map((v, h) => {
      const c = voaColor(v);
      return `<span class="voa-c ${h === now ? 'now' : ''}" style="${c ? `background:${c.replace(/[\d.]+\)$/, '0.85)')}` : ''}"
        title="${b} ${String(h).padStart(2, '0')}Z: ${v == null ? '–' : v + '%'}${d.muf[h] ? ` · MUF ${d.muf[h]} MHz` : ''}"></span>`;
    }).join('')}</div>`).join('');
  box.innerHTML = title + `
    <div class="tac-meta" style="margin-bottom:4px;">${best && best.v >= 10 ? `Now (${String(now).padStart(2, '0')}Z): best <b>${best.b}</b> ${best.v}%` : `Now (${String(now).padStart(2, '0')}Z): no band over 10%`}
      · ${escHtml(d.my_grid)} → ${escHtml(d.grid)}</div>
    <div class="voa-chart">${head}${rows}</div>
    <div class="tac-meta" style="margin-top:3px;">UTC hours · ${escHtml(_voaParamsTxt(d.params))}</div>`;
}

// ── PROP TAB TABLE: best band now and the next good window per station ──
let _voaTbl = null, _voaTblAt = 0, _voaTblKey = '', _voaTblBusy = false, _voaTblErr = '';
const _hz = h => String(h).padStart(2, '0') + 'Z';

function setVoaTableSource(src) {
  _voa.tbl = src; _voaSave(); _voaTblAt = 0;
  maybeFetchVoaTable(true);
}

// Called after renderProp; refetches every 5 min, on the UTC hour, or on demand
async function maybeFetchVoaTable(force) {
  const src = _voa.tbl || 'auto';
  const key = src + ':' + new Date().getUTCHours();
  if (_voaTblBusy || (!force && _voaTbl && key === _voaTblKey && Date.now() - _voaTblAt < 300000)) return;
  _voaTblBusy = true;
  if (force || !_voaTbl) renderVoaTable();
  try {
    const r = await fetch(`${API}/api/voacap/paths?source=${src}`);
    const j = await r.json().catch(() => ({}));
    if (r.ok) { _voaTbl = j; _voaTblErr = ''; }
    else _voaTblErr = typeof j.detail === 'string' ? j.detail : 'No predictions';
  } catch (e) { _voaTblErr = 'Could not reach the tracker.'; }
  _voaTblBusy = false; _voaTblAt = Date.now(); _voaTblKey = key;
  renderVoaTable();
}

function _voaCell(band, rel) {
  const c = voaColor(rel);
  return `<span class="voa-pill" style="${c ? `background:${c.replace(/[\d.]+\)$/, '0.55)')}` : ''}">${band} ${rel}%</span>`;
}

function voaTableHtml() {
  const d = _voaTbl, src = _voa.tbl || 'auto';
  const used = d ? d.source : (src === 'auto' ? '' : src);
  const pill = (v, label) => `<span class="pill ${used === v ? 'active' : ''}" onclick="setVoaTableSource('${v}')">${label}</span>`;
  let html = `<div class="tac-section-hdr"><span>Predicted paths (VOACAP)</span>
    <span>${pill('team', `Team${d ? ' (' + d.team_size + ')' : ''}`)} ${pill('heard', 'Heard 6 h')}</span></div>`;
  if (_voaTblErr) return html + `<div class="prop-note warn">${escHtml(_voaTblErr)}</div>`;
  if (!d) return html + `<div class="prop-note">Calculating…</div>`;
  if (!d.rows.length) {
    return html + `<div class="prop-note">${d.source === 'team'
      ? 'No team members yet: add some on the Team tab, or switch to Heard 6 h.'
      : 'No stations with a known grid heard in the last 6 hours.'}</div>`;
  }
  const good = d.good_rel;
  html += `<table class="prop-table voa-tbl"><tr><th>Station</th><th>Now (${_hz(d.utc_hour)})</th><th>Next ≥${good}%</th></tr>` +
    d.rows.map(r => {
      const who = `<span class="event-call src" style="cursor:pointer;" onclick="selectStation('${escHtml(r.call)}')"
        title="${r.km != null ? r.km.toLocaleString() + ' km' : ''}">${escHtml(r.call)}</span>
        <span class="tac-meta">${escHtml(r.grid || '')}</span>`;
      if (r.error) return `<tr><td>${who}</td><td colspan="2" class="tac-meta">${escHtml(r.error)}</td></tr>`;
      const n = r.now;
      const nowTxt = n && n.good
        ? `${_voaCell(n.band, n.rel)}${n.until != null ? ` <span class="tac-meta">to ${_hz(n.until)}</span>` : ' <span class="tac-meta">all day</span>'}`
        : `<span class="tac-meta">none${n && n.rel >= 10 ? ` (best ${n.band} ${n.rel}%)` : ''}</span>`;
      const x = r.next;
      const nextTxt = x
        ? `${_voaCell(x.band, x.rel)} <span class="tac-meta">${String(x.start).padStart(2, '0')}–${_hz(x.end)}</span>`
        : (n && n.good ? '<span class="tac-meta">—</span>'
          : `<span class="tac-meta">none in 24 h${r.peak && r.peak.rel >= 10 ? `; best ${r.peak.band} ${r.peak.rel}% at ${_hz(r.peak.hour)}` : ''}</span>`);
      return `<tr><td>${who}</td><td>${nowTxt}</td><td>${nextTxt}</td></tr>`;
    }).join('') + `</table>`;
  html += `<div class="prop-note">Monthly prediction from ${escHtml(d.my_grid)}: ${escHtml(_voaParamsTxt(d.params))}. % is the chance your signal is decodable there. Hover a call for the distance, click it for the 24 h chart.</div>`;
  return html;
}

function renderVoaTable() {
  const el = document.getElementById('prop-voa');
  if (el) el.innerHTML = voaTableHtml();
}

// The Prop tab may have drawn before this file loaded
if (typeof !tacShowing('undefined') && tacShowing('prop')) maybeFetchVoaTable();

// ── SETTINGS ROW ───────────────────────────────────────────
async function fetchVoaSettings() {
  const info = await fetchVoaInfo();
  const st = document.getElementById('voa-stat');
  if (!info || !st) return;
  const c = info.config;
  document.getElementById('voa-power').value = c.power_w;
  document.getElementById('voa-noise').innerHTML = info.noise_options.map(n => `<option ${n === c.noise ? 'selected' : ''}>${n}</option>`).join('');
  document.getElementById('voa-mode').innerHTML = info.mode_options.map(m =>
    `<option value="${m}" ${m === c.mode ? 'selected' : ''}>${m === 'auto' ? 'JS8Call speed' : VOA_MODE_NAME[m]}</option>`).join('');
  st.textContent = info.available
    ? `SSN ${info.params.ssn == null ? '?' : Math.round(info.params.ssn)} (${info.params.ssn_source})`
    : info.reason;
}

async function saveVoaSettings() {
  const body = {
    power_w: parseFloat(document.getElementById('voa-power').value),
    noise: document.getElementById('voa-noise').value,
    mode: document.getElementById('voa-mode').value,
  };
  try {
    const r = await fetch(`${API}/api/voacap/config`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { alert(typeof j.detail === 'string' ? j.detail : 'Could not save'); return; }
  } catch (e) { alert('Could not reach the tracker.'); return; }
  await fetchVoaSettings();
  if (_voa.on) drawVoa();
  if (_detailCall) loadVoacapPath(_detailCall);
}
fetchVoaSettings();
