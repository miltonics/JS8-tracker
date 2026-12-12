// 03-replay-graph.js: Replay engine and the network graph.
// Classic script: shares globals with the other files, loaded in number order.

// ── REPLAY ENGINE ────────────────────────────────────────
let _replayData     = null;   // loaded bucket data
let _replayBucket   = 0;      // current bucket index
let _replayTimer    = null;   // setInterval handle
let _replayPlaying  = false;
let _replaySpeed    = 60;     // multiplier

function openReplaySetup() {
  // Pre-fill datetime inputs with a sensible default (last 8h)
  const now = new Date();
  const from = new Date(now - 8 * 3600 * 1000);
  document.getElementById('replay-from').value = toLocalDTInput(from);
  document.getElementById('replay-to').value   = toLocalDTInput(now);
  document.getElementById('replay-setup').classList.add('visible');
}

function closeReplaySetup() {
  document.getElementById('replay-setup').classList.remove('visible');
}

function toLocalDTInput(d) {
  const pad = n => String(n).padStart(2,'0');
  return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function replayPreset(hours) {
  const now = new Date();
  const from = new Date(now - hours * 3600 * 1000);
  document.getElementById('replay-from').value = toLocalDTInput(from);
  document.getElementById('replay-to').value   = toLocalDTInput(now);
  document.querySelectorAll('.replay-preset').forEach(p => p.classList.remove('active'));
  event.target.classList.add('active');
}

function replayPresetYesterday() {
  const now = new Date();
  const start = new Date(now);
  start.setDate(start.getDate() - 1);
  start.setHours(0,0,0,0);
  const end = new Date(start);
  end.setHours(23,59,59,0);
  document.getElementById('replay-from').value = toLocalDTInput(start);
  document.getElementById('replay-to').value   = toLocalDTInput(end);
  document.querySelectorAll('.replay-preset').forEach(p => p.classList.remove('active'));
  document.getElementById('replay-preset-yesterday').classList.add('active');
}

async function startReplay() {
  const fromVal = document.getElementById('replay-from').value;
  const toVal   = document.getElementById('replay-to').value;
  if (!fromVal || !toVal) return;

  const fromISO = new Date(fromVal).toISOString();
  const toISO   = new Date(toVal).toISOString();

  closeReplaySetup();
  document.getElementById('replay-time').textContent = 'Loading…';
  document.getElementById('replay-bar').classList.add('visible');

  try {
    // 30-second buckets give smooth animation at all speeds
    const bucketSecs = 30;
    const url = `${API}/api/replay/buckets?start=${encodeURIComponent(fromISO)}&end=${encodeURIComponent(toISO)}&bucket_seconds=${bucketSecs}`;
    const r = await fetch(url);
    if (!r.ok) throw new Error('fetch failed');
    _replayData = await r.json();
  } catch(e) {
    document.getElementById('replay-time').textContent = 'Load failed';
    document.getElementById('replay-bar').classList.remove('visible');
    return;
  }

  _replayBucket = 0;
  _replaySpeed  = parseInt(document.getElementById('replay-speed').value);

  // Build station state index from all events — keyed by callsign
  // Stations start empty; appear as events are played back
  _replayStationState = {};

  // Enter replay mode — suspend live polling
  document.body.classList.add('replay-mode');
  _replayNow = new Date(_replayData.start);
  clearInterval(_replayTimer);
  _replayTimer   = null;
  _replayPlaying = false;

  // Clear the map and event stream
  _allStations = [];
  connections  = [];
  document.getElementById('event-list').innerHTML = '';
  renderMap();
  renderStations();
  fetchMapReports();

  _replayUpdateUI();
  replayPlayPause();  // auto-play
}

// Station state built incrementally during replay
let _replayStationState = {};  // callsign -> station-like object

function _replayApplyBucketToState(bucket) {
  // Update station state from events in this bucket
  bucket.forEach(evt => {
    [evt.source_station, evt.target_station].filter(Boolean).forEach(call => {
      if (!_replayStationState[call]) {
        // First time we hear this station — look up from pre-loaded station list
        const known = _replayData.stations.find(s => s.callsign === call);
        _replayStationState[call] = known ? {
          callsign: call,
          best_grid: known.best_grid,
          best_grid_source: known.best_grid_source || 'lookup',
          last_heard_at: evt.timestamp,
          last_snr: null,
          snr_min: null, snr_max: null,
          hearing_layer: evt.hearing_layer || 'reported',
          confidence: evt.confidence || 'medium',
          event_count: 1,
          active_groups: (known.active_groups || '').split(',').filter(Boolean),
          is_local: false,
          grid_status: known.best_grid ? 'found' : 'pending',
          last_band: known.last_band || evt.band || null,
          last_dial_freq_hz: known.last_dial_freq_hz || evt.dial_freq_hz || null,
        } : {
          callsign: call,
          best_grid: null, best_grid_source: 'unknown',
          last_heard_at: evt.timestamp,
          last_snr: null, snr_min: null, snr_max: null,
          hearing_layer: evt.hearing_layer || 'reported',
          confidence: evt.confidence || 'medium',
          event_count: 1, active_groups: [], is_local: false,
          grid_status: 'pending', last_band: evt.band || null,
          last_dial_freq_hz: evt.dial_freq_hz || null,
        };
      } else {
        // Update last heard and SNR
        _replayStationState[call].last_heard_at = evt.timestamp;
        _replayStationState[call].event_count++;
        if (evt.snr !== null && evt.snr !== undefined &&
            call === evt.target_station) {
          _replayStationState[call].last_snr = evt.snr;
          if (_replayStationState[call].snr_min === null) _replayStationState[call].snr_min = evt.snr;
          if (_replayStationState[call].snr_max === null) _replayStationState[call].snr_max = evt.snr;
          _replayStationState[call].snr_min = Math.min(_replayStationState[call].snr_min, evt.snr);
          _replayStationState[call].snr_max = Math.max(_replayStationState[call].snr_max, evt.snr);
        }
        if (evt.hearing_layer === 'direct') {
          _replayStationState[call].hearing_layer = 'direct';
        }
      }
    });
    // Track group membership
    if (evt.group_name && evt.source_station && _replayStationState[evt.source_station]) {
      const grps = _replayStationState[evt.source_station].active_groups;
      if (!grps.includes(evt.group_name)) grps.push(evt.group_name);
    }
  });

  // Update _allStations from current state
  _allStations = Object.values(_replayStationState);
}

function _replayBuildConnections() {
  // Build a simple connection list from events up to current bucket
  // Only show connections from recent buckets (within 30 min of cursor)
  const cutoff = new Date(_replayNow.getTime() - 30 * 60 * 1000).toISOString();
  const connMap = {};
  for (let i = Math.max(0, _replayBucket - 60); i <= _replayBucket; i++) {
    (_replayData.buckets[i] || []).forEach(evt => {
      if (!evt.source_station) return;
      const target = evt.target_station || evt.group_name;
      if (!target) return;
      const key = `${evt.source_station}|${target}`;
      if (!connMap[key] || connMap[key].last_seen_at < evt.timestamp) {
        connMap[key] = {
          source: evt.source_station,
          target: target,
          target_type: evt.group_name ? 'group' : 'station',
          connection_type: 'reported_heard',
          first_seen_at: connMap[key] ? connMap[key].first_seen_at : evt.timestamp,
          last_seen_at: evt.timestamp,
          count: (connMap[key] ? connMap[key].count : 0) + 1,
          last_snr: evt.snr,
          weight: Math.min(1.0, ((connMap[key] ? connMap[key].count : 0) + 1) * 0.1 + 0.5),
          hearing_layer: evt.hearing_layer || 'reported',
          confidence: evt.confidence || 'medium',
        };
      } else {
        connMap[key].count++;
        connMap[key].last_seen_at = evt.timestamp;
        connMap[key].weight = Math.min(1.0, connMap[key].count * 0.1 + 0.5);
        if (evt.snr !== null) connMap[key].last_snr = evt.snr;
      }
    });
  }
  connections = Object.values(connMap);
}

function replayStop() {
  if (_replayTimer) clearInterval(_replayTimer);
  _replayTimer   = null;
  _replayPlaying = false;
  _replayData    = null;
  _replayNow     = null;
  _replayStationState = {};
  document.body.classList.remove('replay-mode');
  document.getElementById('replay-bar').classList.remove('visible');
  document.getElementById('rb-play').textContent = '⏵';
  // Restore live data
  _allStations = [];
  connections  = [];
  pollAll();
}

function replayPlayPause() {
  if (!_replayData) return;
  if (_replayPlaying) {
    clearInterval(_replayTimer);
    _replayTimer   = null;
    _replayPlaying = false;
    document.getElementById('rb-play').textContent = '⏵';
  } else {
    _replayPlaying = true;
    document.getElementById('rb-play').textContent = '⏸';
    const intervalMs = Math.max(50, (_replayData.bucket_seconds / _replaySpeed) * 1000);
    _replayTimer = setInterval(_replayStep, intervalMs);
  }
}

function replayGoStart() {
  _replayJumpTo(0);
}

function replaySetSpeed(val) {
  _replaySpeed = parseInt(val);
  if (_replayPlaying) {
    clearInterval(_replayTimer);
    const intervalMs = Math.max(50, (_replayData.bucket_seconds / _replaySpeed) * 1000);
    _replayTimer = setInterval(_replayStep, intervalMs);
  }
}

function replaySeek(e) {
  if (!_replayData) return;
  const tl   = document.getElementById('replay-timeline');
  const rect = tl.getBoundingClientRect();
  const pct  = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
  const targetBucket = Math.floor(pct * _replayData.n_buckets);
  _replayJumpTo(targetBucket);
}

function _replayJumpTo(targetBucket) {
  if (!_replayData) return;
  targetBucket = Math.max(0, Math.min(_replayData.n_buckets - 1, targetBucket));

  // Always rebuild from scratch — fast enough for typical datasets
  _replayStationState = {};
  _allStations = [];
  connections  = [];
  document.getElementById('event-list').innerHTML = '';
  _replayBucket = 0;
  _replayNow = new Date(_replayData.start);

  // Fast-forward silently to target (no UI updates, no event stream)
  for (let i = 1; i <= targetBucket; i++) {
    _replayApplyBucketToState(_replayData.buckets[i] || []);
  }
  _replayBucket = targetBucket;
  _replayNow = new Date(new Date(_replayData.start).getTime() +
    targetBucket * _replayData.bucket_seconds * 1000);

  _replayBuildConnections();
  _replayUpdateUI([]);  // update map/timeline but don't inject events
}

function _replayStep() {
  if (!_replayData) return;
  if (_replayBucket >= _replayData.n_buckets - 1) {
    clearInterval(_replayTimer);
    _replayTimer   = null;
    _replayPlaying = false;
    document.getElementById('rb-play').textContent = '⏵';
    return;
  }
  _replayBucket++;
  _replayNow = new Date(new Date(_replayData.start).getTime() +
    _replayBucket * _replayData.bucket_seconds * 1000);
  const bucket = _replayData.buckets[_replayBucket] || [];
  _replayApplyBucketToState(bucket);
  _replayBuildConnections();
  _replayUpdateUI(bucket);
}

function _replayUpdateUI(bucket) {
  if (!_replayData) return;
  bucket = bucket || [];
  const pct = _replayData.n_buckets > 1
    ? (_replayBucket / (_replayData.n_buckets - 1)) * 100 : 0;

  // Timeline
  document.getElementById('replay-progress').style.width = pct + '%';
  document.getElementById('replay-thumb').style.left = pct + '%';

  // Time label (using replay cursor)
  document.getElementById('replay-time').textContent =
    _replayNow.toLocaleDateString([], {month:'short',day:'numeric'}) + ' ' +
    _replayNow.toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'});

  // Re-render map and station list with replay-aware age colors
  renderStations();
  renderMap();
  drawMapReports();

  // Inject new events into event stream
  if (bucket.length > 0) {
    const list = document.getElementById('event-list');
    const newRows = bucket.map(e => {
      const srcHtml = e.source_station
        ? `<span class="event-call src">${escHtml(e.source_station)}</span> → ` : '';
      const dstHtml = e.target_station
        ? `<span class="event-call dst">${escHtml(e.target_station)}</span>` : '';
      const grpHtml = e.group_name
        ? ` <span class="event-call grp">${escHtml(e.group_name)}</span>` : '';
      const snrHtml = e.snr !== null && e.snr !== undefined
        ? `<span class="event-snr">${e.snr > 0?'+':''}${e.snr}dB</span>` : '';
      return `<div class="event-row" style="border-left:2px solid var(--amber);animation:fadeIn 0.3s ease;">
        <span class="event-time">${fmtTime(e.timestamp)}</span>
        <span class="event-type-badge type-${escHtml(e.event_type)}">${fmtEventType(e.event_type)}</span>${partialBadge(e)}
        ${srcHtml}${dstHtml}${grpHtml}${snrHtml}
        <span class="event-raw">${escHtml(e.raw_text)}</span>
      </div>`;
    }).join('');
    if (list) {
      list.innerHTML = newRows + list.innerHTML;
      const rows = list.querySelectorAll('.event-row');
      if (rows.length > MAX_EVENTS) {
        for (let i = MAX_EVENTS; i < rows.length; i++) rows[i].remove();
      }
    }
  }
}

// Band colors for graph nodes
const BAND_COLORS = {
  '160m': '#9b59b6',
  '80m':  '#e74c3c',
  '40m':  '#e67e22',
  '30m':  '#f1c40f',
  '20m':  '#2ecc71',
  '17m':  '#1abc9c',
  '15m':  '#3498db',
  '12m':  '#0066cc',
  '10m':  '#00b8d4',
  '6m':   '#ffffff',
};
function bandColor(band) {
  return BAND_COLORS[band] || 'var(--text-mute)';
}

// ── NETWORK GRAPH ────────────────────────────────────────
// Rings around you: 1 = a direct path (you hear them or they hear you), 2 = linked to
// someone on ring 1, 3 = further out. Only stations with a link in the window show
// (unless "all heard"). Arrows point from the station that heard to the one it heard;
// colour is SNR, thickness how often, faded = older. Groups are diamond hubs.
let _graphSim     = null;
let _graphRunning = false;
let _graphSig     = '';
let _graphPos     = {};          // id -> {x, y}: kept across redraws so nothing jumps
let _graphZoom    = null;        // the zoom transform, kept across redraws
let _graphFocus   = null;        // id under the pointer

function _graphOpts() {
  _settings.graph = Object.assign({ groups: true, all: false }, _settings.graph || {});
  return _settings.graph;
}

function setGraphOpt(key, val) {
  _graphOpts()[key] = val;
  saveSettings();
  _graphSig = '';
  renderGraph();
}

function stopGraph() {
  if (_graphSim) { _graphSim.stop(); _graphSim = null; }
  _graphRunning = false;
}

function initGraph() {
  if (!_settings.panelsVisible.graph) return;
  _graphRunning = true;
  const o = _graphOpts();
  const g = document.getElementById('graph-opt-groups'), a = document.getElementById('graph-opt-all');
  if (g) g.checked = o.groups;
  if (a) a.checked = o.all;
  _graphSig = '';
  renderGraph();
}

function graphRelayout() {
  _graphPos = {};
  _graphZoom = null;
  _graphSig = '';
  renderGraph();
}

const GRAPH_SNR_OK = -10, GRAPH_SNR_WEAK = -18;      // JS8 Normal decodes to about -24
function _graphSnrClass(snr) {
  if (snr == null) return 'nosnr';
  return snr >= GRAPH_SNR_OK ? 'good' : snr >= GRAPH_SNR_WEAK ? 'fair' : 'weak';
}
function _fmtSnr(v) { return v == null ? '?' : (v > 0 ? '+' : '') + v; }

function _graphModel() {
  const me = MY_CALL || _myCall;
  const o = _graphOpts();
  const winMin = activeWindowMin > 0 ? activeWindowMin : null;
  const inWin = ts => !winMin || ageMinutes(ts) <= winMin;
  const st = {};
  _allStations.forEach(s => { st[s.callsign] = s; });

  // Links: heard (source heard target), directed (source sent to target), group (source sent to @GROUP)
  const links = [];
  connections.forEach(c => {
    if (!activeLayers.has(c.hearing_layer || 'reported')) return;
    if (c.target_type === 'group') {
      if (o.groups) links.push({ kind: 'group', source: c.source, target: c.target, count: c.count || 1, ts: c.last_seen_at });
      return;
    }
    const kind = c.connection_type === 'reported_heard' ? 'heard' : 'msg';
    links.push({ kind, source: c.source, target: c.target, snr: kind === 'heard' ? c.last_snr : null,
                 count: c.count || 1, ts: c.last_seen_at });
  });
  // Your own decodes are not stored as links: you heard every 'direct' station heard in the window
  if (me && activeLayers.has('direct')) {
    _allStations.forEach(s => {
      if (s.callsign === me || s.hearing_layer !== 'direct' || !inWin(s.last_heard_at)) return;
      links.push({ kind: 'heard', source: me, target: s.callsign, snr: s.last_snr, count: s.event_count || 1,
                   ts: s.last_heard_at, mine: true });
    });
  }

  // Rings
  const ring = {};
  if (me) ring[me] = 0;
  links.forEach(l => {
    if (l.kind === 'group') return;
    if (l.source === me && l.target !== me) ring[l.target] = 1;
    if (l.target === me && l.source !== me && l.kind === 'heard') ring[l.source] = 1;
  });
  links.forEach(l => {
    if (l.kind === 'group') return;
    if (ring[l.source] === 1 && ring[l.target] === undefined) ring[l.target] = 2;
    if (ring[l.target] === 1 && ring[l.source] === undefined) ring[l.source] = 2;
  });
  links.forEach(l => {
    [l.source, l.target].forEach(id => {
      if (!id.startsWith('@') && ring[id] === undefined) ring[id] = 3;
    });
  });
  if (o.all) _allStations.forEach(s => { if (ring[s.callsign] === undefined) ring[s.callsign] = 4; });

  const nodes = [];
  Object.entries(ring).forEach(([id, r]) => {
    const s = st[id] || {};
    nodes.push({ id, ring: r, isOwn: id === me, group: false, ts: s.last_heard_at, grid: s.best_grid,
                 groups: s.active_groups || [], deg: 0 });
  });
  if (o.groups) {
    const gs = {};
    links.forEach(l => { if (l.kind === 'group') (gs[l.target] = gs[l.target] || new Set()).add(l.source); });
    Object.entries(gs).forEach(([id, m]) => nodes.push({ id, ring: null, group: true, members: m.size, deg: m.size }));
  }
  const ids = new Set(nodes.map(n => n.id));
  const kept = links.filter(l => ids.has(l.source) && ids.has(l.target) && l.source !== l.target);
  const byId = {};
  nodes.forEach(n => byId[n.id] = n);
  kept.forEach(l => { if (l.kind !== 'group') { byId[l.source].deg++; byId[l.target].deg++; } });
  return { me, nodes, links: kept, winMin };
}

function _graphTip(id, model) {
  const me = model.me;
  const n = model.nodes.find(x => x.id === id);
  if (!n) return '';
  const L = model.links;
  if (n.group) {
    const who = L.filter(l => l.kind === 'group' && l.target === id).sort((a, b) => b.count - a.count);
    return `<b>${escHtml(id)}</b> · ${who.length} station${who.length === 1 ? '' : 's'} sent to it<br>` +
      who.slice(0, 12).map(l => `${escHtml(l.source)} ×${l.count}`).join(', ') + (who.length > 12 ? '…' : '');
  }
  const heardBy = L.filter(l => l.kind === 'heard' && l.target === id);
  const hears = L.filter(l => l.kind === 'heard' && l.source === id);
  const msgs = L.filter(l => l.kind === 'msg' && (l.source === id || l.target === id));
  const lines = [];
  const ringName = ['you', 'direct path to you', 'via a station on ring 1', 'further out', 'no links in the window'][n.ring];
  lines.push(`<b>${escHtml(id)}</b>${n.grid ? ' · ' + escHtml(n.grid) : ''} · ${ringName}${n.ts ? ' · heard ' + fmtAge(n.ts) : ''}`);
  if (!n.isOwn) {
    const youHear = heardBy.find(l => l.source === me);
    const hearsYou = hears.find(l => l.target === me);
    if (youHear) lines.push(`You hear ${escHtml(id)} ${_fmtSnr(youHear.snr)} dB`);
    if (hearsYou) lines.push(`${escHtml(id)} hears you ${_fmtSnr(hearsYou.snr)} dB`);
  }
  const list = (arr, key) => arr.slice().sort((a, b) => (b.snr ?? -99) - (a.snr ?? -99)).slice(0, 8)
    .map(l => `${escHtml(l[key])} ${_fmtSnr(l.snr)}`).join(', ') + (arr.length > 8 ? ` +${arr.length - 8}` : '');
  const hearsO = hears.filter(l => l.target !== me), heardByO = heardBy.filter(l => l.source !== me);
  if (hearsO.length) lines.push(`Hears: ${list(hearsO, 'target')}`);
  if (heardByO.length) lines.push(`Heard by: ${list(heardByO, 'source')}`);
  if (msgs.length) lines.push(`Messages: ${msgs.slice(0, 6).map(l => l.source === id ? '→ ' + escHtml(l.target) : '← ' + escHtml(l.source)).join(', ')}`);
  if (n.groups && n.groups.length) lines.push(`Groups: ${n.groups.map(escHtml).join(' ')}`);
  return lines.join('<br>');
}

function fmtAge(ts) {
  const m = ageMinutes(ts);
  if (m < 1) return 'now';
  if (m < 60) return Math.round(m) + 'm ago';
  if (m < 1440) return Math.round(m / 60) + 'h ago';
  return Math.round(m / 1440) + 'd ago';
}

function renderGraph() {
  if (!_graphRunning) return;
  const panel = document.getElementById('panel-graph');
  const svgEl = document.getElementById('graph-svg');
  if (!panel || !svgEl) return;
  const box = svgEl.parentElement.getBoundingClientRect();
  const W = box.width || 300, H = box.height || 400;
  const model = _graphModel();
  const { nodes, links, me } = model;

  // Only redraw when something changed (data arrives every few seconds)
  const sig = W + 'x' + H + '|' + nodes.map(n => n.id + n.ring + (n.ts || '') + n.deg).join(',') + '|' +
              links.map(l => l.source + l.target + l.kind + l.snr + l.count).join(',');
  if (sig === _graphSig) return;
  _graphSig = sig;

  const people = nodes.filter(n => !n.group && !n.isOwn).length;
  document.getElementById('graph-node-count').textContent =
    `${people} station${people === 1 ? '' : 's'} · ${links.filter(l => l.kind !== 'group').length} links`;
  const emptyEl = document.getElementById('graph-empty');
  if (emptyEl) {
    emptyEl.style.display = people ? 'none' : 'block';
    emptyEl.textContent = model.winMin ? `Nothing heard in the last ${model.winMin >= 60 ? model.winMin / 60 + ' h' : model.winMin + ' min'}. Try a longer window.` : 'No links yet';
  }

  const cx = W / 2, cy = H / 2;
  // Each ring is big enough for the stations on it (about 26 px each), and at least a share of the panel
  const R = Math.max(120, Math.min(W, H) / 2 - 30);
  const onRing = k => nodes.filter(n => n.ring === k).length;
  const fit = k => onRing(k) * 26 / (2 * Math.PI);
  const radius = { 0: 0 };
  radius[1] = Math.max(R * 0.45, fit(1));
  radius[2] = Math.max(radius[1] + R * 0.25, fit(2));
  radius[3] = Math.max(radius[2] + R * 0.2, fit(3));
  radius[4] = Math.max(radius[3] + R * 0.2, fit(4));
  const outer = radius[[4, 3, 2, 1].find(k => onRing(k)) || 1] + R * 0.18;     // groups orbit outside the rings

  // What is drawn: a pair heard both ways is one line, coloured by its weaker direction,
  // with an arrowhead at each end that is heard. Messages and group lines stay as they are.
  const drawn = [], pairs = {};
  links.forEach(l => {
    if (l.kind !== 'heard') { drawn.push(Object.assign({}, l)); return; }
    const [a, b] = l.source < l.target ? [l.source, l.target] : [l.target, l.source];
    let p = pairs[a + '|' + b];
    if (!p) { p = pairs[a + '|' + b] = { kind: 'heard', source: a, target: b, ab: null, ba: null, count: 0, ts: null }; drawn.push(p); }
    if (l.source === a) p.ab = l.snr ?? p.ab ?? 'x'; else p.ba = l.snr ?? p.ba ?? 'x';
    p.count += l.count || 1;
    if (!p.ts || (l.ts && l.ts > p.ts)) p.ts = l.ts;
    if (l.source === me || l.target === me) p.mine = true;
  });
  drawn.forEach(p => {
    if (p.kind !== 'heard') return;
    const v = [p.ab, p.ba].filter(x => typeof x === 'number');
    p.snr = v.length ? Math.min(...v) : null;
  });

  // Keep earlier positions; a new station starts on its ring at a random angle
  nodes.forEach(n => {
    const p = _graphPos[n.id];
    if (p) { n.x = p.x; n.y = p.y; return; }
    const r = n.group ? R * 0.45 : radius[n.ring];
    const a = Math.random() * Math.PI * 2;
    n.x = cx + r * Math.cos(a); n.y = cy + r * Math.sin(a);
    n.fresh = Object.keys(_graphPos).length > 0;
  });
  drawn.forEach(l => { l.fresh = (_graphPos[l.source] && _graphPos[l.target]) ? false : Object.keys(_graphPos).length > 0; });
  const own = nodes.find(n => n.isOwn);
  if (own) { own.fx = cx; own.fy = cy; }

  if (_graphSim) _graphSim.stop();
  const svg = d3.select('#graph-svg').attr('width', W).attr('height', H);
  svg.selectAll('*').remove();

  const defs = svg.append('defs');
  ['good', 'fair', 'weak', 'nosnr', 'msg'].forEach(k => {
    defs.append('marker').attr('id', 'gm-' + k).attr('viewBox', '0 -4 8 8').attr('refX', 8).attr('refY', 0)
      .attr('markerUnits', 'userSpaceOnUse').attr('markerWidth', 7).attr('markerHeight', 7).attr('orient', 'auto')
      .append('path').attr('d', 'M0,-4L8,0L0,4').attr('class', 'gm gm-' + k);
  });

  const g = svg.append('g');
  const zoom = d3.zoom().scaleExtent([0.3, 4]).on('zoom', e => { _graphZoom = e.transform; g.attr('transform', e.transform); });
  svg.call(zoom);
  if (_graphZoom) svg.call(zoom.transform, _graphZoom);

  // Ring guides
  const guides = g.append('g').attr('class', 'graph-rings');
  [[1, 'direct path'], [2, 'via ring 1'], [3, 'further']].forEach(([r, label]) => {
    if (!nodes.some(n => n.ring === r)) return;
    guides.append('circle').attr('cx', cx).attr('cy', cy).attr('r', radius[r]);
    guides.append('text').attr('x', cx + radius[r] * 0.72).attr('y', cy - radius[r] * 0.72 - 4).text(label);   // up and right, off the busy top
  });

  const winMs = (model.winMin || 1440) * 60000;
  const fade = ts => { const age = ts ? _nowMs() - new Date(ts).getTime() : winMs; return Math.max(0.25, 1 - 0.75 * Math.min(1, age / winMs)); };
  const width = l => l.kind === 'group' ? 1 : Math.min(4, 1 + Math.log2(l.count || 1) / 2);

  const mk = l => `url(#gm-${l.kind === 'heard' ? _graphSnrClass(l.snr) : 'msg'})`;
  const link = g.append('g').selectAll('path').data(drawn).join('path')
    .attr('class', l => 'glink ' + (l.kind === 'heard' ? 'g-' + _graphSnrClass(l.snr) : 'g-' + l.kind) + (l.mine ? ' mine' : '') + (l.fresh ? ' fresh' : ''))
    .attr('stroke-width', width)
    .attr('stroke-opacity', l => fade(l.ts) * (l.kind === 'group' ? 0.45 : l.mine || l.kind === 'msg' ? 0.85 : 0.45))
    // heard: source < target alphabetically; 'ab' = source hears target (arrow at the target end)
    .attr('marker-end', l => l.kind === 'group' ? null : l.kind === 'msg' || l.ab != null ? mk(l) : null)
    .attr('marker-start', l => l.kind === 'heard' && l.ba != null ? mk(l) : null);

  const nodeR = n => n.isOwn ? 11 : n.group ? Math.min(12, 5 + Math.sqrt(n.members) * 1.5) : Math.min(9, 3.5 + Math.sqrt(n.deg) * 1.2);
  const node = g.append('g').selectAll('g').data(nodes, n => n.id).join('g')
    .attr('class', n => 'gnode' + (n.isOwn ? ' own' : '') + (n.group ? ' grp' : ' r' + n.ring) + (n.fresh ? ' fresh' : ''))
    .call(d3.drag()
      .on('start', (e, d) => { if (!e.active) _graphSim.alphaTarget(0.2).restart(); d.fx = d.x; d.fy = d.y; })
      .on('drag', (e, d) => { d.fx = e.x; d.fy = e.y; })
      .on('end', (e, d) => { if (!e.active) _graphSim.alphaTarget(0); if (!d.isOwn) { d.fx = null; d.fy = null; } }))
    .on('click', (e, d) => { if (!d.group) selectStation(d.id); })
    .on('mouseenter', (e, d) => graphFocus(d.id, model, e))
    .on('mousemove', e => _graphTipMove(e))
    .on('mouseleave', () => graphFocus(null, model));

  node.filter(n => n.group).append('rect')
    .attr('x', n => -nodeR(n)).attr('y', n => -nodeR(n)).attr('width', n => 2 * nodeR(n)).attr('height', n => 2 * nodeR(n))
    .attr('transform', 'rotate(45)');
  node.filter(n => !n.group).append('circle').attr('r', nodeR)
    .attr('class', n => n.isOwn ? '' : 'age-' + ageClass(n.ts));
  node.filter(n => n.isOwn).append('circle').attr('r', 4).attr('class', 'own-dot');
  node.append('text').attr('dy', n => nodeR(n) + 10).text(n => n.id);

  const linkPath = l => {                               // stop at the edge of each dot, so the arrows show
    const sx = l.source.x, sy = l.source.y, tx = l.target.x, ty = l.target.y;
    const dx = tx - sx, dy = ty - sy, d = Math.hypot(dx, dy) || 1;
    const rs = nodeR(l.source) + 2, rt = nodeR(l.target) + 2;
    return `M${sx + dx / d * rs},${sy + dy / d * rs}L${tx - dx / d * rt},${ty - dy / d * rt}`;
  };

  const ringR = n => n.group ? null : radius[n.ring];
  const first = !Object.keys(_graphPos).length;
  _graphSim = d3.forceSimulation(nodes)
    // links to you do not pull (ring 1 is the link); others pull a little, groups pull toward their senders
    .force('link', d3.forceLink(drawn).id(n => n.id).distance(l => l.kind === 'group' ? 80 : 60)
      .strength(l => l.mine ? 0 : l.kind === 'group' ? 0.02 : 0.008))
    .force('charge', d3.forceManyBody().strength(n => n.group ? -80 : -110))
    .force('radial', d3.forceRadial(n => ringR(n) ?? outer, cx, cy).strength(n => n.group ? 0.6 : 0.9))
    .force('collide', d3.forceCollide().radius(n => nodeR(n) + 9))
    .alpha(first ? 1 : 0.25);
  const draw = () => {
    link.attr('d', linkPath);
    node.attr('transform', n => `translate(${n.x},${n.y})`);
    nodes.forEach(n => { _graphPos[n.id] = { x: n.x, y: n.y }; });
  };
  if (first) { _graphSim.stop(); _graphSim.tick(300); _graphSim.alpha(0.05).restart(); }   // settled before it is shown
  draw();
  _graphSim.on('tick', draw);
  if (_graphFocus) graphFocus(_graphFocus, model);
}

function graphFocus(id, model, e) {
  _graphFocus = id;
  const tip = document.getElementById('graph-tip');
  const svg = d3.select('#graph-svg');
  if (!id) {
    svg.classed('focusing', false);
    svg.selectAll('.gnode, .glink').classed('near', false);
    if (tip) tip.style.display = 'none';
    return;
  }
  const near = new Set([id]);
  svg.selectAll('.glink').classed('near', l => {
    const s = l.source.id ?? l.source, t = l.target.id ?? l.target;
    const hit = s === id || t === id;
    if (hit) { near.add(s); near.add(t); }
    return hit;
  });
  svg.selectAll('.gnode').classed('near', n => near.has(n.id));
  svg.classed('focusing', true);
  if (tip && e) { tip.innerHTML = _graphTip(id, model); tip.style.display = 'block'; _graphTipMove(e); }
}

function _graphTipMove(e) {
  const tip = document.getElementById('graph-tip');
  if (!tip || tip.style.display === 'none') return;
  const box = tip.parentElement.getBoundingClientRect();
  let x = e.clientX - box.left + 14, y = e.clientY - box.top + 14;
  if (x + tip.offsetWidth > box.width - 4) x = e.clientX - box.left - tip.offsetWidth - 14;
  if (y + tip.offsetHeight > box.height - 4) y = e.clientY - box.top - tip.offsetHeight - 14;
  tip.style.left = Math.max(4, x) + 'px';
  tip.style.top = Math.max(4, y) + 'px';
}

// Redraw when data updates (if visible); unchanged data is skipped inside renderGraph
function maybeRefreshGraph() {
  if (_settings.panelsVisible.graph && _graphRunning) {
    renderGraph();
  }
}
