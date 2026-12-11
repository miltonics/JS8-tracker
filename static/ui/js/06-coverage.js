// 06-coverage.js: Propagation cloud on the map, replies, coverage.
// Classic script: shares globals with the other files, loaded in number order.

// ── PROPAGATION CLOUD on the map (switched from the Prop tab) ──
const CLOUD_KEY = 'js8t_prop_cloud';
let _cloud = Object.assign({ on: false, mode: 'in', hours: 6, band: '', norm: true },
  (() => { try { return JSON.parse(localStorage.getItem(CLOUD_KEY) || '{}'); } catch (e) { return {}; } })());
let _cloudLegend = null;
// SNR scale: JS8 decodes down to about -24 dB
const CLOUD_SNR = [
  { min: -6,   color: '#22c55e', label: 'strong (−6 and up)' },
  { min: -14,  color: '#d4e157', label: 'good (−7 to −14)' },
  { min: -20,  color: '#f59e0b', label: 'weak (−15 to −20)' },
  { min: -999, color: '#ef4444', label: 'marginal (below −20)' },
];
const CLOUD_TWO = { 'two-way': '#22c55e', 'they hear you': '#f59e0b', 'you hear them': '#38bdf8' };

function _cloudSnrColor(v) { return CLOUD_SNR.find(b => v >= b.min).color; }

function setCloud(patch) {
  Object.assign(_cloud, patch);
  try { localStorage.setItem(CLOUD_KEY, JSON.stringify(_cloud)); } catch (e) {}
  syncCloudControls();
  drawCloud();
}

function syncCloudControls() {
  const on = document.getElementById('cloud-on');
  if (!on) return;
  on.checked = _cloud.on;
  document.querySelectorAll('[data-cloudmode]').forEach(p => p.classList.toggle('active', p.dataset.cloudmode === _cloud.mode));
  document.getElementById('cloud-win').value = String(_cloud.hours);
  const norm = document.getElementById('cloud-norm');
  norm.value = _cloud.norm ? '1' : '0';
  norm.style.display = _cloud.mode === 'in' ? '' : 'none';
}

async function drawCloud() {
  if (!_cloud.on) {
    cloudLayer.clearLayers();
    if (_cloudLegend) { map.removeControl(_cloudLegend); _cloudLegend = null; }
    return;
  }
  const q = new URLSearchParams({ days: _cloud.hours / 24 });
  if (_cloud.band) q.set('band', _cloud.band);
  const norm = _cloud.mode === 'in' && _cloud.norm;
  if (norm) q.set('vs_usual', 'true');
  let d;
  try { const r = await fetch(`${API}/api/coverage?${q}`); if (!r.ok) return; d = await r.json(); } catch (e) { return; }
  if (!_cloud.on) return;
  const bandSel = document.getElementById('cloud-band');
  if (bandSel) {
    const bands = [...new Set([...d.bands, _cloud.band].filter(Boolean))].sort();
    bandSel.innerHTML = '<option value="">all bands</option>' + bands.map(b => `<option ${b === _cloud.band ? 'selected' : ''}>${escHtml(b)}</option>`).join('');
  }
  cloudLayer.clearLayers();
  // Points: one per station with a grid and a value for this mode
  const pts = [], noBase = [];
  for (const st of d.stations) {
    const ll = st.grid && gridToLatLon(st.grid);
    if (!ll) continue;
    const v = norm ? st.heard_here.vs_usual
      : _cloud.mode === 'in' ? st.heard_here.median : _cloud.mode === 'out' ? st.heard_you.median : st.status;
    if (v == null) { if (norm && st.heard_here.n) noBase.push({ lat: ll[0], lon: ll[1], st }); continue; }
    pts.push({ lat: ll[0], lon: ll[1], v, st });
  }
  if (pts.length) drawCloudField(pts, norm);
  for (const p of pts) {          // the real readings, crisp on top of the blurred field
    const c = norm ? _rgbCss(_normRgb(p.v)) : _cloud.mode === 'two' ? CLOUD_TWO[p.v] : _cloudSnrColor(p.v);
    let tip;
    if (norm) {
      const u = p.st.heard_here.usual.map(x => `${_snrTxt(x.median)} on ${x.band} (${x.n} over ${x.days} days)`).join(', ');
      tip = `${p.st.call} ${p.st.grid} · now ${_snrTxt(p.st.heard_here.median)}, usual ${u} · ` +
            `${Math.abs(p.v) < 1 ? 'about usual' : `${Math.abs(p.v)} dB ${p.v > 0 ? 'better' : 'worse'} than usual`}`;
    } else if (_cloud.mode === 'two') tip = `${p.st.call} · ${p.v}`;
    else tip = `${p.st.call} ${p.st.grid} · ${_cloud.mode === 'in' ? 'you hear' : 'hears you'} ${_snrTxt(p.v)} (median of ${_cloud.mode === 'in' ? p.st.heard_here.n : p.st.heard_you.n})`;
    L.circleMarker([p.lat, p.lon], { radius: 3, color: '#0b0f14', weight: 1, fillColor: c, fillOpacity: 1 })
      .bindTooltip(tip, { direction: 'top' }).addTo(cloudLayer);
  }
  for (const p of noBase) {       // heard, but no history to compare with yet: hollow, not in the field
    L.circleMarker([p.lat, p.lon], { radius: 3, color: '#9ca3af', weight: 1, fill: false })
      .bindTooltip(`${p.st.call} ${p.st.grid} · now ${_snrTxt(p.st.heard_here.median)} · no usual yet (needs 10 readings on 3 days)`, { direction: 'top' })
      .addTo(cloudLayer);
  }
  const shown = pts.length;
  _cloudNoBase = noBase.length;
  drawCloudLegend(shown, d);
}

// Continuous SNR colour for the field, matching the legend's four bands
const CLOUD_STOPS = [[-22, [239, 68, 68]], [-17.5, [245, 158, 11]], [-10.5, [212, 225, 87]], [-5, [34, 197, 94]]];
function _cloudRgb(v) { return _lerpStops(CLOUD_STOPS, v); }
// "vs usual": blue = worse than that station's usual here, grey = usual, green = better
const NORM_STOPS = [[-8, [59, 130, 246]], [-3, [147, 197, 253]], [0, [163, 163, 163]], [3, [134, 239, 172]], [8, [34, 197, 94]]];
const NORM_LEGEND = [[8, 'much better (+6 dB or more)'], [3, 'better'], [0, 'usual'], [-3, 'worse'], [-8, 'much worse (−6 dB or more)']];
let _cloudNoBase = 0;
function _lerpStops(stops, v) {
  if (v <= stops[0][0]) return stops[0][1];
  for (let i = 1; i < stops.length; i++) {
    const [b, cb] = stops[i], [a, ca] = stops[i - 1];
    if (v <= b) { const t = (v - a) / (b - a); return ca.map((x, k) => Math.round(x + (cb[k] - x) * t)); }
  }
  return stops[stops.length - 1][1];
}
function _normRgb(v) { return _lerpStops(NORM_STOPS, v); }
function _rgbCss(c) { return `rgb(${c[0]},${c[1]},${c[2]})`; }
const CLOUD_TWO_RGB = { 'two-way': [34, 197, 94], 'they hear you': [245, 158, 11], 'you hear them': [56, 189, 248] };
const CLOUD_REACH_KM = 600;     // the field fades out this far from the nearest real station

// Fill the area between stations: inverse-distance weighting of nearby stations,
// computed per few pixels in the map's own projection, drawn as one image.
function drawCloudField(pts, norm) {
  const Z = 5, STEP = 4;                         // fixed zoom for the raster; pixels per cell
  const padDeg = CLOUD_REACH_KM / 111;
  const lats = pts.map(p => p.lat), lons = pts.map(p => p.lon);
  const n = Math.min(84, Math.max(...lats) + padDeg), so = Math.max(-84, Math.min(...lats) - padDeg);
  let w = Math.min(...lons), e = Math.max(...lons);
  const lonPad = padDeg / Math.max(0.2, Math.cos((n + so) / 2 * Math.PI / 180));
  w = Math.max(-180, w - lonPad); e = Math.min(180, e + lonPad);
  const tl = map.project([n, w], Z), br = map.project([so, e], Z);
  const cols = Math.max(1, Math.ceil((br.x - tl.x) / STEP)), rows = Math.max(1, Math.ceil((br.y - tl.y) / STEP));
  const cv = document.createElement('canvas');
  cv.width = cols; cv.height = rows;
  const ctx = cv.getContext('2d'), img = ctx.createImageData(cols, rows);
  const R = CLOUD_REACH_KM, R2 = R * R;
  const kmPerDegLat = 111.2;
  for (let y = 0; y < rows; y++) {
    const lat = map.unproject([tl.x, tl.y + (y + 0.5) * STEP], Z).lat;
    const kmPerDegLon = kmPerDegLat * Math.cos(lat * Math.PI / 180);
    for (let x = 0; x < cols; x++) {
      const lon = map.unproject([tl.x + (x + 0.5) * STEP, tl.y], Z).lng;
      let wsum = 0, vsum = 0, dmin2 = Infinity;
      const cat = { 'two-way': 0, 'they hear you': 0, 'you hear them': 0 };
      for (const p of pts) {
        const dy = (p.lat - lat) * kmPerDegLat, dx = (p.lon - lon) * kmPerDegLon;
        const d2 = dx * dx + dy * dy;
        if (d2 > R2) continue;
        if (d2 < dmin2) dmin2 = d2;
        const wt = 1 / (d2 + 2500);                // +50 km² softening: no spike at a station
        if (_cloud.mode === 'two') cat[p.v] += wt; else { wsum += wt; vsum += wt * p.v; }
      }
      if (dmin2 === Infinity) continue;
      let rgb;
      if (_cloud.mode === 'two') rgb = CLOUD_TWO_RGB[Object.entries(cat).sort((a, b) => b[1] - a[1])[0][0]];
      else rgb = norm ? _normRgb(vsum / wsum) : _cloudRgb(vsum / wsum);
      const fade = Math.pow(1 - Math.sqrt(dmin2) / R, 0.8);
      const i = (y * cols + x) * 4;
      img.data[i] = rgb[0]; img.data[i + 1] = rgb[1]; img.data[i + 2] = rgb[2];
      img.data[i + 3] = Math.round(150 * fade);
    }
  }
  ctx.putImageData(img, 0, 0);
  const bounds = L.latLngBounds(map.unproject(tl, Z), map.unproject([tl.x + cols * STEP, tl.y + rows * STEP], Z));
  L.imageOverlay(cv.toDataURL(), bounds, { pane: 'propCloud', interactive: false, opacity: 1 }).addTo(cloudLayer);
}

function drawCloudLegend(shown, d) {
  if (_cloudLegend) map.removeControl(_cloudLegend);
  _cloudLegend = L.control({ position: 'bottomleft' });
  _cloudLegend.onAdd = () => {
    const div = L.DomUtil.create('div', 'cloud-legend');
    const norm = _cloud.mode === 'in' && _cloud.norm;
    const what = norm ? 'You hear, vs usual' : { in: 'You hear (your decodes)', out: 'Hear you (their reports)', two: 'Two-way' }[_cloud.mode];
    const win = { 1: '1h', 6: '6h', 24: '24h', 168: '7d' }[_cloud.hours] || _cloud.hours + 'h';
    const rows = norm
      ? NORM_LEGEND.map(([v, k]) => `<div><span class="sw" style="background:${_rgbCss(_normRgb(v))}"></span>${k}</div>`).join('') +
        `<div style="color:var(--text-mute)">each station vs its own usual here (90 days, same band)${_cloudNoBase ? `; ${_cloudNoBase} new, hollow` : ''}</div>`
      : _cloud.mode === 'two'
      ? Object.entries(CLOUD_TWO).map(([k, c]) => `<div><span class="sw" style="background:${c}"></span>${k}</div>`).join('')
      : CLOUD_SNR.map(b => `<div><span class="sw" style="background:${b.color}"></span>${b.label}</div>`).join('');
    const hint = !shown && _cloud.mode === 'out' ? '<div style="color:var(--text-mute)">No reports yet: send @GHOSTNET SNR?</div>'
               : !shown ? '<div style="color:var(--text-mute)">Nothing in this window</div>' : '';
    div.innerHTML = `<span class="x" title="Turn the cloud off">×</span><b>${what}</b> · ${win}${_cloud.band ? ' · ' + escHtml(_cloud.band) : ''}
      <div style="color:var(--text-mute)">${shown} stations · filled between, fades ${CLOUD_REACH_KM} km out</div>${rows}${hint}`;
    div.querySelector('.x').onclick = () => setCloud({ on: false });
    L.DomEvent.disableClickPropagation(div);
    return div;
  };
  _cloudLegend.addTo(map);
}

setInterval(() => { if (_cloud.on) drawCloud(); }, 60000);

// ── REPLIES to what you sent (Send tab) ───────────────────
function _snrTxt(n) { return n == null ? '–' : (n > 0 ? '+' : '') + n; }

async function fetchReplies() {
  const all = document.getElementById('rp-all')?.checked ? 'true' : 'false';
  let d;
  try { const r = await fetch(`${API}/api/replies?limit=25&all=${all}`); if (!r.ok) return; d = await r.json(); } catch (e) { return; }
  const el = document.getElementById('rp-list');
  if (!d.items.length) {
    const sy = d.sync && d.sync.last;
    el.innerHTML = `<div class="tac-meta" style="padding:4px 0;">${d.sync && d.sync.running && !sy ? 'Reading ALL.TXT for the first time (about 30 s)…' : sy && !sy.ok ? escHtml(sy.error) : 'No transmissions found yet'}</div>`;
    return;
  }
  el.innerHTML = d.items.map(it => {
    const st = it.status === 'answered' ? `<span class="rp-st answered">answered by ${it.answered_by}</span>`
      : it.status === 'waiting' ? `<span class="rp-st waiting">waiting…</span>`
      : it.status === 'no answer' ? `<span class="rp-st none">no answer</span>` : '';
    const reps = it.replies.map(x => {
      const tip = (x.text ? x.text + ' · ' : '') + `you hear them ${_snrTxt(x.you_hear_them)} · ${fmtAge(x.ts)}`;
      const val = x.they_hear_you != null ? `hears you ${_snrTxt(x.they_hear_you)}` : (x.text ? escHtml(x.text.split(' ').slice(1).join(' ').slice(0, 30)) : '');
      return `<span class="rp-chip" title="${escHtml(tip)}" onclick="selectStation('${escHtml(x.call)}')">${escHtml(x.call)} <span style="color:var(--text-mute)">${val}</span></span>`;
    }).join('');
    return `<div class="rp-card"><div class="rp-top"><span class="tac-meta">${escHtml(it.kind_label)}</span>
        <span class="rp-text">${escHtml(it.text)}</span>${st}<span class="tac-meta" style="margin-left:auto;">${fmtAge(it.ts)}${it.band ? ' · ' + escHtml(it.band) : ''}</span></div>
        ${reps ? `<div class="rp-replies">${reps}</div>` : ''}</div>`;
  }).join('');
}

// ── COVERAGE tab: both directions per station, grid and hour ──
let _covDays = 7;

function setCovDays(n, el) {
  _covDays = n;
  document.querySelectorAll('[data-covdays]').forEach(p => p.classList.toggle('active', p === el));
  fetchCoverage();
}

function _covCell(n, max, color) {
  const a = max ? Math.min(1, n / max) : 0;
  return `<div style="background:rgba(${color},${n ? 0.15 + 0.75 * a : 0});" title="${n} stations">${n || ''}</div>`;
}

async function fetchCoverage() {
  const bandSel = document.getElementById('cov-band');
  const q = new URLSearchParams({ days: _covDays });
  if (bandSel.value) q.set('band', bandSel.value);
  let d;
  try { const r = await fetch(`${API}/api/coverage?${q}`); if (!r.ok) return; d = await r.json(); } catch (e) { return; }
  const cur = bandSel.value;
  bandSel.innerHTML = '<option value="">all bands</option>' + d.bands.map(b => `<option ${b === cur ? 'selected' : ''}>${escHtml(b)}</option>`).join('');
  const body = document.getElementById('cov-body');
  if (!d.stations.length) {
    const sy = d.sync && d.sync.last;
    body.innerHTML = `<div class="empty-state">${d.sync && d.sync.running && !sy ? 'Reading ALL.TXT for the first time (about 30 s)…' : 'Nothing in this window.'}</div>`;
    return;
  }
  const t = d.totals;
  const maxIn = Math.max(...d.hours.map(h => h.heard_here)), maxOut = Math.max(...d.hours.map(h => h.heard_you));
  const hours = `<div class="cov-hours"><div class="lbl">UTC</div>${d.hours.map(h => `<div class="tac-meta">${String(h.hour).padStart(2, '0')}</div>`).join('')}
      <div class="lbl" title="Distinct stations you decoded in that hour of the day">you hear</div>${d.hours.map(h => _covCell(h.heard_here, maxIn, '42,170,220')).join('')}
      <div class="lbl" title="Distinct stations that reported an SNR for you (SNR replies, heartbeat acks)">hear you</div>${d.hours.map(h => _covCell(h.heard_you, maxOut, '220,150,40')).join('')}</div>`;
  const cls = s => s === 'two-way' ? 'cov-two' : s === 'they hear you' ? 'cov-out' : 'cov-in';
  const grids = d.grids.slice(0, 40).map(g => `<tr><td>${escHtml(g.grid)}</td><td class="num">${g.km ?? ''}</td>
      <td class="num">${g.stations}</td><td class="num cov-two">${g.two_way || ''}</td><td class="num">${g.you_hear}</td><td class="num">${g.hears_you}</td>
      <td class="num">${_snrTxt(g.in_median)}</td><td class="num">${_snrTxt(g.out_median)}</td></tr>`).join('');
  const stations = d.stations.slice(0, 150).map(s => `<tr onclick="selectStation('${escHtml(s.call)}')" style="cursor:pointer;">
      <td>${escHtml(s.call)}</td><td>${escHtml(s.grid || '')}</td><td class="num">${s.km ?? ''}</td><td class="${cls(s.status)}">${s.status}</td>
      <td class="num" title="${s.heard_here.n} decodes, best ${_snrTxt(s.heard_here.best)}">${_snrTxt(s.heard_here.median)}</td>
      <td class="num" title="${s.heard_you.n} reports, best ${_snrTxt(s.heard_you.best)}">${_snrTxt(s.heard_you.median)}</td>
      <td class="num">${s.heard_you.n || ''}</td><td class="tac-meta">${fmtAge([s.heard_here.last, s.heard_you.last].filter(Boolean).sort().pop())}</td></tr>`).join('');
  body.innerHTML = `
    <div class="tac-meta" style="margin:2px 0 4px;"><span class="cov-two">${t['two-way']} two-way</span> ·
      <span class="cov-out">${t['they hear you']} hear you only</span> · <span class="cov-in">${t['you hear them']} you hear only</span>.
      "Hear you" needs a report back: send <b>@GHOSTNET SNR?</b> or heartbeats to fill it in.</div>
    <div class="tac-section-hdr"><span>By hour of day</span><span class="tac-meta">stations</span></div>${hours}
    <div class="tac-section-hdr"><span>By grid</span><span>${d.grids.length}</span></div>
    <table class="cov-tbl"><tr><th>Grid</th><th>km</th><th>Stns</th><th>2-way</th><th>You hear</th><th>Hear you</th><th title="Median of your decodes">SNR in</th><th title="Median of their reports of you">SNR out</th></tr>${grids}</table>
    <div class="tac-section-hdr"><span>By station</span><span>${d.stations.length}</span></div>
    <table class="cov-tbl"><tr><th>Call</th><th>Grid</th><th>km</th><th>Status</th><th title="Median SNR of your decodes of them">You hear</th><th title="Median SNR they reported for you">Hears you</th><th>Reports</th><th>Last</th></tr>${stations}</table>
    ${d.stations.length > 150 ? `<div class="tac-meta">${d.stations.length - 150} more not shown</div>` : ''}`;
}
