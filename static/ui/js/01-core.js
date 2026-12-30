// 01-core.js: Config, settings, ATAK settings, state, map setup, offline basemap, grid overlay, helpers, band filter, toggles, status.
// Classic script: shares globals with the other files, loaded in number order.

// ── CONFIG ────────────────────────────────────────────────
// Same origin as the page: the server sends no CORS headers (localguard.py), so
// opening the page as localhost or 127.0.0.1 both work, and other sites can't call us.
const API = '';


// ── SETTINGS PERSISTENCE ────────────────────────────────
const SETTINGS_KEY = 'js8tracker_settings';
let _settings = {
  fontSize: 13,  // S=13 M=15 L=17 XL=19
  compact: false,
  headerCollapsed: false,
  panelsVisible: { stations: true, map: true, events: true, traffic: true, sdr: false, nets: false, mine: false, prop: false, graph: false },
  connectionFadeMinutes: 1,
  connectionDirectOnly: false,
  mapGrid: 'auto',   // auto = show Maidenhead grid when map tiles are unavailable
  skipTxConfirm: false,  // true = transmit without the confirm dialog (Settings > Confirm before transmitting)
};

function loadSettings() {
  try {
    const saved = localStorage.getItem(SETTINGS_KEY);
    if (saved) Object.assign(_settings, JSON.parse(saved));
  } catch(e) {}
  // Ensure new settings keys exist even when upgrading from old localStorage
  if (!_settings.panelsVisible) _settings.panelsVisible = { stations: true, map: true, events: true, traffic: true, graph: false };
  const pv = _settings.panelsVisible;
  if (pv.graph === undefined) pv.graph = false;
  if ('tactical' in pv) {
    // v0.9.28 split the Tactical console into four panels: open the one whose tab was last in use
    let last = 'traffic';
    try {
      const tab = localStorage.getItem('js8t_tac_tab');
      last = { netlog: 'nets', nets: 'nets', qsy: 'nets', team: 'nets', send: 'mine', mail: 'mine', watch: 'mine',
               health: 'mine', prop: 'prop', coverage: 'prop' }[tab] || 'traffic';
    } catch (e) {}
    ['traffic', 'nets', 'mine', 'prop'].forEach(g => { pv[g] = !!pv.tactical && g === last; });
    delete pv.tactical;
    try { localStorage.removeItem('js8t_tac_tab'); } catch (e) {}
  }
  ['traffic', 'sdr', 'nets', 'mine', 'prop'].forEach(g => { if (pv[g] === undefined) pv[g] = g === 'traffic'; });
  applySettings();
}

function saveSettings() {
  try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(_settings)); } catch(e) {}
}

function applySettings() {
  setFontSize(_settings.fontSize, true);
  const fsEl = document.getElementById('s-fontsize');
  if (fsEl) fsEl.value = _settings.fontSize || 13;
  const fadeEl = document.getElementById('s-fade');
  const fadeLbl = document.getElementById('s-fade-label');
  if (fadeEl) fadeEl.value = _settings.connectionFadeMinutes || 1;
  if (fadeLbl) fadeLbl.textContent = (_settings.connectionFadeMinutes || 1) + 'm';
  const dirEl = document.getElementById('s-direct-only');
  if (dirEl) dirEl.checked = !!_settings.connectionDirectOnly;
  _showTxConfirm();
  const gridEl = document.getElementById('s-grid');
  if (gridEl) gridEl.value = _settings.mapGrid || 'auto';
  if (typeof applyGridMode === 'function') applyGridMode(_settings.mapGrid);
  if (_settings.compact) document.body.classList.add('compact');
  if (_settings.headerCollapsed) {
    document.getElementById('header').classList.add('collapsed');
    document.getElementById('header-toggle').textContent = '▼';
  }
  Object.keys(_settings.panelsVisible).forEach(p => {
    _applyPanelVisible(p, _settings.panelsVisible[p], true);
  });
  // Init graph if it was saved as visible
  if (_settings.panelsVisible.graph) {
    setTimeout(initGraph, 500);
  }
}

function setFontSize(size, noSave) {
  _settings.fontSize = size;
  const r = document.documentElement;
  r.style.setProperty('--fs-base', size + 'px');
  r.style.setProperty('--fs-sm',   Math.round(size * 0.85) + 'px');
  r.style.setProperty('--fs-xs',   Math.round(size * 0.72) + 'px');
  r.style.setProperty('--fs-lg',   Math.round(size * 1.15) + 'px');
  r.style.setProperty('--fs-xl',   Math.round(size * 1.38) + 'px');
  r.style.setProperty('--fs-mono', Math.round(size * 0.92) + 'px');
  const el = document.getElementById('s-fontsize');
  if (el) el.value = size;
  if (!noSave) saveSettings();
}

function setFadeSlider(val) {
  val = parseInt(val);
  _settings.connectionFadeMinutes = val;
  const lbl = document.getElementById('s-fade-label');
  if (lbl) lbl.textContent = val === 0 ? 'off' : val + 'm';
  saveSettings();
  renderMap();
  drawSdr();
}

function setGridMode(mode) {
  _settings.mapGrid = mode;
  saveSettings();
  applyGridMode(mode);
}

function setTxConfirm(ask) {
  _settings.skipTxConfirm = !ask;
  _showTxConfirm();
  saveSettings();
}

// The tag in the panel bar (click to switch) and the box in Settings always say the same.
function _showTxConfirm() {
  const ask = !_settings.skipTxConfirm;
  const box = document.getElementById('s-txconfirm');
  if (box) box.checked = ask;
  const tag = document.getElementById('tx-confirm-tag');
  if (!tag) return;
  tag.textContent = ask ? 'TX: CONFIRM' : 'TX: NO CONFIRM';
  tag.classList.toggle('noask', !ask);
  tag.title = ask
    ? 'Every transmission shows the exact text and asks first. Click to transmit without asking.'
    : 'Transmissions go out without asking, once JS8Call is checked. Click to be asked first again. Frequency changes, quiet mode and posts always ask.';
}

function setDirectOnly(checked) {
  _settings.connectionDirectOnly = checked;
  saveSettings();
  renderMap();
}

function setFade(mins) {
  _settings.connectionFadeMinutes = mins;
  document.querySelectorAll('.settings-btn[onclick*="setFade"]').forEach(b => {
    b.classList.toggle('active', b.textContent === mins + 'm');
  });
  saveSettings();
  renderMap();
}

async function loadStationFields() {
  try {
    const c = await (await fetch('/api/config')).json();
    document.getElementById('s-mycall').value = c.mycall || '';
    document.getElementById('s-mygrid').value = c.grid_override || '';
  } catch (e) {}
}

async function saveStation() {
  const msg = document.getElementById('s-station-msg');
  const body = {
    callsign: document.getElementById('s-mycall').value,
    grid: document.getElementById('s-mygrid').value,
  };
  try {
    const r = await fetch('/api/config/station', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    if (!r.ok) {
      const err = await r.json().catch(() => ({}));
      msg.style.color = 'var(--red)';
      msg.textContent = err.detail || 'Could not save';
      return;
    }
    msg.style.color = 'var(--green)';
    msg.textContent = 'Saved';
    setTimeout(() => { fetchStatus && fetchStatus(); }, 400);
  } catch (e) {
    msg.style.color = 'var(--red)';
    msg.textContent = 'Could not reach the tracker';
  }
}

// ── ATAK / CoT output settings ────────────────────────────
function cotTargetChanged() {
  document.getElementById('cot-custom-row').style.display =
    document.getElementById('cot-target').value === 'custom' ? '' : 'none';
}

function _cotShow(st, err) {
  const msg = document.getElementById('cot-msg');
  if (err) { msg.style.color = 'var(--red)'; msg.textContent = err; return; }
  if (st.last_error) { msg.style.color = 'var(--red)'; msg.textContent = st.last_error; return; }
  msg.style.color = st.enabled ? 'var(--green)' : 'var(--text-mute)';
  msg.textContent = st.enabled
    ? `On → ${st.address} · ${st.points_live} on map · ${st.sent_total} sent`
    : 'Off';
}

async function loadCot() {
  try {
    const r = await fetch(`${API}/api/cot`);
    if (!r.ok) return;
    const st = await r.json();
    document.getElementById('cot-enabled').checked = st.enabled;
    document.getElementById('cot-target').value = st.target;
    document.getElementById('cot-host').value = st.host || '';
    document.getElementById('cot-port').value = st.port;
    document.getElementById('cot-stations').checked = st.stations;
    document.getElementById('cot-stale').value = st.stale_hours;
    cotTargetChanged();
    _cotShow(st);
  } catch (e) {}
}

async function saveCot() {
  const target = document.getElementById('cot-target').value;
  const body = {
    enabled: document.getElementById('cot-enabled').checked,
    target,
    stations: document.getElementById('cot-stations').checked,
    stale_hours: parseFloat(document.getElementById('cot-stale').value) || 6,
  };
  if (target === 'custom') {
    body.host = document.getElementById('cot-host').value.trim();
    body.port = parseInt(document.getElementById('cot-port').value) || 4242;
    if (!body.host) { _cotShow(null, 'Enter a host'); return; }
  }
  try {
    const r = await fetch(`${API}/api/cot`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { _cotShow(null, typeof j.detail === 'string' ? j.detail : 'Could not save'); return; }
    _cotShow(j);
  } catch (e) { _cotShow(null, 'Could not reach the tracker'); }
}

async function sendCotTest() {
  try {
    const r = await fetch(`${API}/api/cot/test`, { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { _cotShow(null, typeof j.detail === 'string' ? j.detail : 'Test failed'); return; }
    if (!j.ok) { _cotShow(j); return; }
    const msg = document.getElementById('cot-msg');
    msg.style.color = 'var(--green)';
    msg.textContent = `Test point sent to ${j.address}`;
  } catch (e) { _cotShow(null, 'Could not reach the tracker'); }
}

function toggleSettings() {
  const p = document.getElementById('settings-panel');
  p.classList.toggle('visible');
  if (p.classList.contains('visible')) { loadStationFields(); loadCot(); loadMeshSettings(); }
  // sit just under the header, however tall it is
  const top = document.getElementById('header').getBoundingClientRect().bottom + 6;
  p.style.top = top + 'px';
  p.style.maxHeight = `calc(100vh - ${top + 8}px)`;     // longer than the screen: it scrolls
}

function toggleHeader() {
  const h = document.getElementById('header');
  const collapsed = h.classList.toggle('collapsed');
  _settings.headerCollapsed = collapsed;
  document.getElementById('header-toggle').textContent = collapsed ? '▼' : '▲';
  // Recalc main height
  const hh = collapsed ? 'var(--header-h1)' : 'var(--header-h)';
  document.getElementById('main').style.height = `calc(100vh - ${hh} - var(--panel-gap) * 2)`;
  setTimeout(() => { try { map.invalidateSize(); } catch(e) {} }, 210);
  saveSettings();
}

function _applyPanelVisible(panel, visible, noSave) {
  const el = document.getElementById('panel-' + panel);
  const btn = document.getElementById('pt-' + panel);
  if (!el) return;
  el.classList.toggle('hidden', !visible);
  if (btn) btn.classList.toggle('active', visible);

  // Layout. Stations, events and the five Tactical panels (traffic, SDR, nets, my station,
  // propagation) are side panels of their own width; the map and graph take what is left.
  // With no map or graph open, the side panels share the width instead.
  const pv = _settings.panelsVisible;
  const s = pv.stations, m = pv.map, e = pv.events, g = pv.graph;
  const tacs = ['traffic', 'sdr', 'nets', 'mine', 'prop'];
  const t = tacs.some(k => pv[k]);
  const dl = document.getElementById('drag-left');
  const dr = document.getElementById('drag-right');
  if (dl) dl.classList.toggle('hidden', !s || (!m && !e && !t && !g));
  if (dr) dr.classList.toggle('hidden', !e || (!m && !s && !t && !g));
  if (panel === 'graph') {
    if (visible) { setTimeout(initGraph, 100); }
    else { stopGraph(); }
  }

  const stEl = document.getElementById('panel-stations');
  const evEl = document.getElementById('panel-events');
  const grEl = document.getElementById('panel-graph');
  const visCount = [s, m, e, g].filter(Boolean).length + tacs.filter(k => pv[k]).length;
  const fill = !m && !g;                       // nothing elastic open: side panels share the width

  if (stEl) { stEl.style.flex = (fill && !t) || visCount === 1 ? '1' : ''; if (stEl.style.flex) stEl.style.width = 'auto'; else stEl.style.width = stEl._savedWidth || ''; }
  if (evEl) {
    if ((fill && !t) || visCount === 1) { evEl.style.flex = '1'; evEl.style.width = 'auto'; }
    else { evEl.style.flex = ''; evEl.style.width = evEl._savedWidth || '300px'; }
  }
  tacs.forEach(k => {
    const el = document.getElementById('panel-' + k);
    if (!el) return;
    if (fill || visCount === 1) { el.style.flex = '1 1 0'; el.style.width = 'auto'; }
    else { el.style.flex = ''; el.style.width = el._savedWidth || '350px'; }
    const dh = document.getElementById('drag-' + k);
    if (dh) dh.classList.toggle('hidden', !pv[k] || visCount <= 1 || fill);
  });
  if (grEl) {
    if (!m || visCount === 1) { grEl.style.flex = '1'; grEl.style.width = 'auto'; }
    else { grEl.style.flex = ''; grEl.style.width = grEl._savedWidth || '300px'; }
  }
  const dg = document.getElementById('drag-graph');
  if (dg) dg.classList.toggle('hidden', !g || visCount <= 1);

  setTimeout(() => { try { map.invalidateSize(); } catch(e2) {} }, 50);
  if (!noSave) saveSettings();
}

function togglePanel(panel) {
  _settings.panelsVisible[panel] = !_settings.panelsVisible[panel];
  _applyPanelVisible(panel, _settings.panelsVisible[panel]);
  saveSettings();
  if (_settings.panelsVisible[panel] && ['traffic', 'sdr', 'nets', 'mine', 'prop'].includes(panel)
      && typeof fetchTactical === 'function') fetchTactical(true);     // load what it shows now
}

let _compactMode = false;

function toggleCompact() {
  _compactMode = !_compactMode;
  _settings.compact = _compactMode;
  document.body.classList.toggle('compact', _compactMode);
  const btn = document.getElementById('compact-btn');
  if (btn) btn.classList.toggle('active', _compactMode);
  const sb = document.getElementById('s-compact');
  if (sb) sb.textContent = _compactMode ? 'On' : 'Off';
  saveSettings();
}

// collapsePanel replaced by togglePanel
const POLL_STATUS_MS   = 5000;
const POLL_STATIONS_MS = 8000;
const POLL_EVENTS_MS   = 4000;
const POLL_CONNS_MS    = 10000;
const MAX_EVENTS       = 200;
let MY_CALL            = '';  // loaded from /api/status

// ── STATE ─────────────────────────────────────────────────
let activeLayers    = new Set(['direct', 'reported']);
let activeWindowMin = 360;  // default 6h
let eventTypeFilter = 'all';
let lastEventId     = null;
let seenEventIds    = new Set();
let stations        = [];
const pendingStart  = {};   // callsign -> Date.now() when first seen as pending
let connections     = [];
let selectedCall    = null;
let selectedEvent   = null;  // {src, dst} of clicked event row
let selectedGroup   = null;  // group name string
let activeBand      = 'auto'; // 'auto', null (all), or band string like '40m'
let _knownBands     = new Set();
let _groups         = [];    // current groups from API
let blinkingCalls   = new Set();  // calls currently mid-blink
let rxFlash         = false;

// ── MAP INIT ──────────────────────────────────────────────
const map = L.map('map', {
  center: [39, -95],
  zoom: 4,
  zoomControl: true,
  attributionControl: false,
});

// Offline basemap sits under the tiles; Maidenhead grid sits above them
map.createPane('offlineBase');
map.getPane('offlineBase').style.zIndex = 150;
map.createPane('gridPane');
map.getPane('gridPane').style.zIndex = 250;
map.getPane('gridPane').style.pointerEvents = 'none';

// Tiles come through the tracker, which keeps every tile viewed (works offline afterwards)
const tileLayer = L.tileLayer('/tiles/{z}/{x}/{y}.png', {
  maxZoom: 18,
  attribution: '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>',
}).addTo(map);

// Custom attribution (tiny)
L.control.attribution({ prefix: '' }).addTo(map);

const markerLayer = L.layerGroup().addTo(map);


const lineLayer   = L.layerGroup().addTo(map);
// Located reports (SPOT, SALUTE, POSREP, …): own layer so renderMap() leaves it alone
const reportLayer = L.layerGroup().addTo(map);
// Propagation cloud: blurred, colour-coded blobs per station grid, under the markers
map.createPane('propCloud');
map.getPane('propCloud').style.zIndex = 380;
map.getPane('propCloud').style.pointerEvents = 'none';
map.getPane('propCloud').style.filter = 'blur(6px)';
const cloudLayer = L.layerGroup().addTo(map);

// ── OFFLINE BASEMAP ───────────────────────────────────────
// Land, country borders, US state borders and a 10-degree graticule, drawn
// from a bundled file. Hidden under the OSM tiles while they load, visible
// when they cannot (no internet).
(function loadOfflineBase() {
  const renderer = L.canvas({ pane: 'offlineBase' });
  fetch('/static/data/basemap.json')
    .then(r => r.json())
    .then(d => {
      const pick = n => d.features.find(f => f.properties.name === n);
      const common = { pane: 'offlineBase', renderer: renderer, interactive: false };
      L.geoJSON(pick('land'), { ...common, style: { color: '#34506a', weight: 1, fillColor: '#111c27', fillOpacity: 1 } }).addTo(map);
      L.geoJSON(pick('states'), { ...common, style: { color: '#27394a', weight: 0.7, fill: false } }).addTo(map);
      L.geoJSON(pick('borders'), { ...common, style: { color: '#46657f', weight: 1, fill: false } }).addTo(map);
      for (let lon = -180; lon <= 180; lon += 10) {
        L.polyline([[-85, lon], [85, lon]], { ...common, color: '#17232e', weight: 1 }).addTo(map);
      }
      for (let lat = -80; lat <= 80; lat += 10) {
        L.polyline([[lat, -180], [lat, 180]], { ...common, color: '#17232e', weight: 1 }).addTo(map);
      }
    })
    .catch(() => {});
})();

// ── MAIDENHEAD GRID OVERLAY ───────────────────────────────
const MH_LEVELS = [
  { lon: 20,      lat: 10,      chars: 2 },
  { lon: 2,       lat: 1,       chars: 4 },
  { lon: 1 / 12,  lat: 1 / 24,  chars: 6 },
  { lon: 1 / 120, lat: 1 / 240, chars: 8 },
];
const MH_MIN_CELL_PX = 70;   // finest level whose cells are at least this wide
const MH_MAX_CELLS   = 400;  // never draw more labels than this

function mhEncode(lat, lon, chars) {
  lon += 180; lat += 90;
  let s = String.fromCharCode(65 + Math.floor(lon / 20)) + String.fromCharCode(65 + Math.floor(lat / 10));
  if (chars >= 4) {
    lon = lon % 20; lat = lat % 10;
    s += Math.floor(lon / 2) + '' + Math.floor(lat);
  }
  if (chars >= 6) {
    lon = lon % 2; lat = lat % 1;
    s += String.fromCharCode(97 + Math.floor(lon * 12)) + String.fromCharCode(97 + Math.floor(lat * 24));
  }
  if (chars >= 8) {
    lon = lon % (1 / 12); lat = lat % (1 / 24);
    s += Math.floor(lon * 120) + '' + Math.floor(lat * 240);
  }
  return s;
}

function mhPickLevel(zoom, bounds) {
  const pxPerDeg = 256 * Math.pow(2, zoom) / 360;
  let best = 0;
  MH_LEVELS.forEach((lv, i) => { if (lv.lon * pxPerDeg >= MH_MIN_CELL_PX) best = i; });
  // Coarsen while too many cells would be drawn
  while (best > 0) {
    const lv = MH_LEVELS[best];
    const cols = (bounds.getEast() - bounds.getWest()) / lv.lon + 2;
    const rows = (bounds.getNorth() - bounds.getSouth()) / lv.lat + 2;
    if (cols * rows <= MH_MAX_CELLS) break;
    best--;
  }
  return MH_LEVELS[best];
}

const gridGroup = L.layerGroup();
const _gridRenderer = L.canvas({ pane: 'gridPane' });
let _gridMode = 'auto';      // auto | on | off
let _offlineMap = false;     // true when OSM tiles are failing

function gridWanted() {
  return _gridMode === 'on' || (_gridMode === 'auto' && _offlineMap);
}

function redrawGrid() {
  gridGroup.clearLayers();
  if (!gridWanted()) { if (map.hasLayer(gridGroup)) map.removeLayer(gridGroup); return; }
  if (!map.hasLayer(gridGroup)) gridGroup.addTo(map);

  const b = map.getBounds();
  const lv = mhPickLevel(map.getZoom(), b);
  const west  = Math.max(-180, b.getWest());
  const east  = Math.min(180,  b.getEast());
  const south = Math.max(-85,  b.getSouth());
  const north = Math.min(85,   b.getNorth());

  const lon0 = Math.floor((west + 180) / lv.lon) * lv.lon - 180;
  const lat0 = Math.floor((south + 90) / lv.lat) * lv.lat - 90;
  const lineStyle = { renderer: _gridRenderer, interactive: false, color: '#4fb3cf', weight: 1, opacity: 0.35 };

  for (let lon = lon0; lon <= east + 1e-9; lon += lv.lon) {
    L.polyline([[south, lon], [north, lon]], lineStyle).addTo(gridGroup);
  }
  for (let lat = lat0; lat <= north + 1e-9; lat += lv.lat) {
    L.polyline([[lat, west], [lat, east]], lineStyle).addTo(gridGroup);
  }

  let n = 0;
  for (let lon = lon0; lon < east; lon += lv.lon) {
    for (let lat = lat0; lat < north; lat += lv.lat) {
      if (++n > MH_MAX_CELLS) return;
      const cLat = lat + lv.lat / 2, cLon = lon + lv.lon / 2;
      if (cLat > 85 || cLat < -85 || cLon < -180 || cLon > 180) continue;
      const html = mhEncode(cLat, cLon, lv.chars);
      L.marker([cLat, cLon], {
        pane: 'gridPane',
        interactive: false,
        keyboard: false,
        icon: L.divIcon({ className: 'mh-label', html: html, iconSize: [80, 16], iconAnchor: [40, 8] }),
      }).addTo(gridGroup);
    }
  }
}

function applyGridMode(mode) {
  _gridMode = (mode === 'on' || mode === 'off') ? mode : 'auto';
  redrawGrid();
}

map.on('moveend', redrawGrid);

// Detect missing tiles (no internet) and say so
const offlineNote = L.control({ position: 'bottomleft' });
offlineNote.onAdd = function () {
  const el = L.DomUtil.create('div', 'map-offline-note');
  el.textContent = 'OFFLINE MAP';
  el.style.display = 'none';
  this._el = el;
  return el;
};
offlineNote.addTo(map);

function setOfflineMap(flag) {
  if (flag === _offlineMap) return;
  _offlineMap = flag;
  offlineNote._el.style.display = flag ? 'block' : 'none';
  redrawGrid();
}

let _tileErrors = 0;
tileLayer.on('tileload', () => { _tileErrors = 0; setOfflineMap(false); });
tileLayer.on('tileerror', () => { if (++_tileErrors >= 4) setOfflineMap(true); });

// Backups for the settings panel
async function fetchBackups() {
  try {
    const r = await fetch(`${API}/api/backups`); if (!r.ok) return;
    const d = await r.json();
    const b = d.items[0];
    document.getElementById('backup-stat').textContent = b
      ? `last ${fmtAge(b.created_at)} (${(b.bytes / 1048576).toFixed(0)} MB) · ${d.items.length} kept`
      : 'none yet';
    document.getElementById('backup-stat').title = d.items.map(x => x.name).join('\n') + (d.items.length ? '\n' : '') +
      `in ${d.dir}\nRestore (tracker stopped): ./js8t-backup restore FILE`;
  } catch (e) {}
}

async function makeBackup() {
  const btn = document.getElementById('backup-btn');
  btn.disabled = true; btn.textContent = 'Backing up…';
  try {
    const r = await fetch(`${API}/api/backup`, { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) alert(typeof j.detail === 'string' ? j.detail : 'Backup failed');
  } catch (e) { alert('Could not reach the tracker.'); }
  btn.disabled = false; btn.textContent = 'Back up now';
  fetchBackups();
}
fetchBackups();
setInterval(fetchBackups, 300000);

// Tile cache size for the settings panel
async function fetchTiles() {
  try {
    const r = await fetch(`${API}/api/tiles`); if (!r.ok) return;
    const d = await r.json();
    const mb = b => (b / 1048576).toFixed(b < 10485760 ? 1 : 0);
    const zs = Object.keys(d.by_zoom);
    document.getElementById('tiles-stat').textContent = `${d.tiles.toLocaleString()} tiles, ${mb(d.bytes)} of ${mb(d.max_bytes)} MB` +
      (zs.length ? ` · zoom ${zs[0]}–${zs[zs.length - 1]}` : '') + (d.online ? '' : ' · offline now');
  } catch (e) {}
}

async function clearTiles() {
  if (!confirm('Delete every saved map tile? The map then needs internet again until you view the areas again.')) return;
  try { await fetch(`${API}/api/tiles`, { method: 'DELETE' }); } catch (e) {}
  fetchTiles();
}
fetchTiles();
setInterval(fetchTiles, 60000);

// ── MAIDENHEAD → LAT/LON ─────────────────────────────────
function gridToLatLon(grid) {
  if (!grid || grid.length < 4) return null;
  const g = grid.toUpperCase();
  const lon0 = (g.charCodeAt(0) - 65) * 20 - 180 + (parseInt(g[2]) * 2);
  const lat0 = (g.charCodeAt(1) - 65) * 10 - 90  + (parseInt(g[3]) * 1);
  if (isNaN(lon0) || isNaN(lat0)) return null;
  if (g.length >= 6 && /^[A-X]{2}$/.test(g.slice(4, 6))) {
    // Subsquares are counted from the square's south-west corner
    return [lat0 + (g.charCodeAt(5) - 65) / 24 + 1 / 48,
            lon0 + (g.charCodeAt(4) - 65) / 12 + 1 / 24];
  }
  return [lat0 + 0.5, lon0 + 1];
}

// ── HELPERS ───────────────────────────────────────────────
// _replayNow is null in live mode, set to replay cursor time during replay
const UI_VERSION = "0.9.42";
let _replayNow = null;

function _nowMs() {
  return _replayNow ? _replayNow.getTime() : Date.now();
}

function ageMinutes(ts) {
  if (!ts) return 9999;
  return (_nowMs() - new Date(ts).getTime()) / 60000;
}

function ageClass(ts) {
  const m = ageMinutes(ts);
  if (m < 30) return 'current';
  if (m < 60) return 'recent';
  return 'stale';
}

function ageColor(ts) {
  const cls = ageClass(ts);
  if (cls === 'current') return '#00e57a';
  if (cls === 'recent')  return '#f0a020';
  return '#2e404f';
}

function fmtAge(ts) {
  const m = ageMinutes(ts);
  if (m < 1)  return 'now';
  if (m < 60) return `${Math.floor(m)}m ago`;
  if (m < 2880) return `${Math.floor(m/60)}h ${Math.floor(m%60)}m ago`;
  return `${Math.floor(m/1440)}d ago`;
}

function fmtTime(ts) {
  if (!ts) return '';
  const d = new Date(ts);
  return d.toUTCString().slice(17, 25) + 'Z';
}

function snrClass(snr) {
  if (snr === null || snr === undefined) return '';
  if (snr >= -10) return 'snr-good';
  if (snr >= -17) return 'snr-mid';
  return 'snr-weak';
}

function layerColor(layer) {
  if (layer === 'direct')   return '#00e57a';
  if (layer === 'reported') return '#f0a020';
  return '#8060c0';
}

function eventTypeGroup(etype) {
  if (etype.startsWith('heartbeat')) return 'heartbeat';
  if (etype.startsWith('snr'))       return 'snr';
  if (etype.startsWith('directed'))  return 'directed';
  if (etype.startsWith('broadcast')) return 'group';
  return 'other';
}

function fmtEventType(etype) {
  const map = {
    heartbeat_direct:  'HB·D',
    heartbeat_report:  'HB·R',
    snr_report:        'SNR',
    directed_message:  'MSG',
    directed_ack:      'ACK',
    directed_query:    'QRY',
    directed_info:     'INFO',
    directed_grid:     'GRID',
    directed_status:   'STAT',
    broadcast_group:   'GRP',
    broadcast_cq:      'CQ',
    directed_call:     'CALL',
    directed_relay:    'RELAY',
    directed_hearing:       'HEAR',
    directed_hearing_query: 'HEAR?',
    activity_direct:   'ACT·D',
    activity_inferred: 'ACT·I',
    unknown:           '?',
  };
  return map[etype] || etype;
}

// ── BAND FILTER ──────────────────────────────────────────
function setBand(band) {
  activeBand = band;
  document.getElementById('band-auto').classList.toggle('band-active', band === 'auto');
  const allPill = document.getElementById('band-all');
  if (allPill) allPill.classList.toggle('band-active', band === null);
  document.querySelectorAll('.band-pill').forEach(p => {
    p.classList.toggle('band-active', p.dataset.band === band);
  });
  fetchStations();
  fetchEvents();
  fetchConnections();
  fetchGroups();
  fetchTactical();
  maybeRefreshGraph();
}

function updateBandPills(bands) {
  const strip = document.getElementById('band-pills');
  bands.forEach(b => {
    if (!b) return;
    if (!_knownBands.has(b)) {
      _knownBands.add(b);
      const pill = document.createElement('div');
      pill.className = 'pill band-pill';
      pill.dataset.band = b;
      pill.textContent = b;
      pill.title = `Show only ${b} stations`;
      pill.onclick = () => setBand(b);
      strip.appendChild(pill);
    }
  });
  document.querySelectorAll('.band-pill').forEach(p => {
    p.classList.toggle('band-active', p.dataset.band === activeBand);
  });
}

async function fetchAllBands() {
  // Fetch bands without filter to populate all available band pills
  try {
    const r = await fetch(`${API}/api/stations?minutes=${activeWindowMin || 360}`);
    if (!r.ok) return;
    const data = await r.json();
    const bands = [...new Set(data.filter(s => s.last_band).map(s => s.last_band))].sort();
    if (bands.length) updateBandPills(bands);
  } catch(e) {}
}

function getActiveBandParam() {
  if (activeBand === 'auto') return _currentBand || null;
  if (activeBand === null) return null;
  return activeBand;
}

let _currentBand = null;
let _currentDialFreq = null;

// ── TOGGLE CONTROLS ───────────────────────────────────────
function toggleLayer(el) {
  const layer = el.dataset.layer;
  if (activeLayers.has(layer)) {
    activeLayers.delete(layer);
    el.classList.remove('active');
  } else {
    activeLayers.add(layer);
    el.classList.add('active');
  }
  renderStations();
  renderMap();
}

function applyWindow(mins) {
  activeWindowMin = mins;
  fetchStations();
  fetchEvents();
  fetchConnections();
  fetchGroups();
  fetchTactical();
  fetchSdr();
}

function onWindowSelect(el) {
  applyWindow(parseInt(el.value));
}



function setEventFilter(el) {
  document.querySelectorAll('[data-etype]').forEach(e => e.classList.remove('active'));
  el.classList.add('active');
  eventTypeFilter = el.dataset.etype;
  renderEvents();
  renderMap();
}

// ── STATUS ────────────────────────────────────────────────
// The page keeps what it last got when the tracker stops, so it has to say that it is old
let _trackerDown = false;
let _statusMisses = 0;
let _lastStatusAt = Date.now();

function trackerAnswered(yes) {
  _statusMisses = yes ? 0 : _statusMisses + 1;
  if (yes) _lastStatusAt = Date.now();
  const down = _statusMisses >= 2;             // one miss can be a busy moment
  if (down === _trackerDown) return;
  _trackerDown = down;
  document.body.classList.toggle('tracker-down', down);
  const bar = document.getElementById('down-bar');
  bar.classList.toggle('hidden', !down);
  bar.textContent = `The tracker is not running. Everything below is old, from ${new Date(_lastStatusAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}. `
    + 'Start it again (Start Radio, or the way you usually start it). This page then catches up by itself.';
  map.invalidateSize();
  fetchHealth(true);
  fetchSdr();
  if (!down) pollAll();
}

async function fetchStatus() {
  let d;
  try {
    const r = await fetch(`${API}/api/status`, { signal: AbortSignal.timeout(8000) });
    d = r.ok ? await r.json() : null;
  } catch (e) { trackerAnswered(false); return; }
  trackerAnswered(true);
  if (!d) return;
  try {
    document.getElementById('s-decodes').textContent  = d.decode_packets;
    document.getElementById('s-high').textContent     = d.high_confidence;
    const lookupStr = d.hamqth_configured
      ? `${d.lookup_hits}↑ ${d.lookup_misses}↓ Q:${d.lookup_queue_depth}`
      : 'off';
    document.getElementById('s-lookup').textContent   = lookupStr;
    if (d.last_event_at) {
      document.getElementById('s-lastevt').textContent = fmtAge(d.last_event_at);
    }
    const beEl = document.getElementById('version-be');
    const uiEl = document.getElementById('version-ui');
    if (beEl) beEl.textContent = 'be ' + (d.build_tag || '—');
    if (uiEl) uiEl.textContent = 'ui ' + UI_VERSION;
    // Amber if versions don't match
    if (beEl && uiEl && d.build_tag) {
      const match = d.build_tag.endsWith(UI_VERSION);
      beEl.style.color = match ? 'var(--text-mute)' : 'var(--amber)';
      uiEl.style.color = match ? 'var(--text-mute)' : 'var(--amber)';
    }
    if (d.my_call && d.my_call !== MY_CALL) {
      MY_CALL = d.my_call;
      document.getElementById('my-call').textContent = d.my_call;
    }
    if (d.my_grid) {
      _myCall = d.my_call || MY_CALL;
      _myGrid = d.my_grid;
      document.getElementById('my-meta').textContent = `${d.my_grid} · local station`;
    }
    const freqEl = document.getElementById('my-freq');
    if (freqEl) {
      _curDialHz = d.current_dial_freq_hz || null;
      if (d.current_dial_freq_hz) {
        const mhz = (d.current_dial_freq_hz / 1_000_000).toFixed(3);
        const band = d.current_band ? ` · ${d.current_band}` : '';
        freqEl.textContent = `${mhz} MHz${band}`;
      } else {
        freqEl.textContent = '';
      }
    }
  } catch(e) {}
}
