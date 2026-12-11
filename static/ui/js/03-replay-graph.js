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
let _graphSim     = null;
let _graphRunning = false;

function stopGraph() {
  if (_graphSim) { _graphSim.stop(); _graphSim = null; }
  _graphRunning = false;
}

function initGraph() {
  if (!_settings.panelsVisible.graph) return;
  _graphRunning = true;
  renderGraph();
}

function renderGraph() {
  if (!_graphRunning) return;

  const panel = document.getElementById('panel-graph');
  const svgEl = document.getElementById('graph-svg');
  if (!panel || !svgEl) return;

  const W = panel.clientWidth  || 300;
  const H = (panel.clientHeight || 400) - 32; // minus header

  // Build nodes from stations — respects band filter
  const myCall = MY_CALL || _myCall;
  const activeBandFilter = getActiveBandParam();
  const nodes = _allStations
    .filter(s => {
      if (s.callsign === myCall) return true;
      if (activeBandFilter && s.last_band && s.last_band !== activeBandFilter) return false;
      return true;
    })
    .map(s => ({
      id: s.callsign,
      age: ageClass(s.last_heard_at),
      layer: s.hearing_layer,
      conns: 0,
      isOwn: s.callsign === myCall,
      band: s.last_band || null,
    }));

  // Add own station if not already there
  if (!nodes.find(n => n.isOwn)) {
    nodes.push({ id: myCall, age: 'current', layer: 'direct', conns: 0, isOwn: true });
  }

  const nodeMap = {};
  nodes.forEach(n => nodeMap[n.id] = n);

  // Build edges from connections
  const links = [];
  connections.forEach(c => {
    if (c.target_type === 'group') return;
    if (!nodeMap[c.source] || !nodeMap[c.target]) return;
    nodeMap[c.source].conns++;
    nodeMap[c.target].conns++;
    links.push({
      source: c.source,
      target: c.target,
      layer: c.hearing_layer,
      weight: c.weight,
    });
  });

  // Update empty state
  const emptyEl = document.getElementById('graph-empty');
  if (emptyEl) emptyEl.style.display = nodes.length < 2 ? 'block' : 'none';
  document.getElementById('graph-node-count').textContent = nodes.length;

  // Stop old sim
  if (_graphSim) _graphSim.stop();

  // Set up SVG
  const svg = d3.select('#graph-svg')
    .attr('width', W)
    .attr('height', H);
  svg.selectAll('*').remove();

  // Add zoom/pan
  const g = svg.append('g');
  svg.call(d3.zoom()
    .scaleExtent([0.3, 3])
    .on('zoom', e => g.attr('transform', e.transform))
  );

  // Draw links
  const link = g.append('g')
    .selectAll('line')
    .data(links)
    .join('line')
    .attr('class', d => 'graph-link ' + (d.layer || 'reported'))
    .attr('stroke-width', d => Math.max(1, (d.weight || 0.5) * 2));

  // Draw nodes
  const node = g.append('g')
    .selectAll('g')
    .data(nodes)
    .join('g')
    .attr('class', d => 'graph-node' + (d.isOwn ? ' own-station' : ''))
    .call(d3.drag()
      .on('start', (e, d) => {
        if (!e.active) _graphSim.alphaTarget(0.3).restart();
        d.fx = d.x; d.fy = d.y;
      })
      .on('drag', (e, d) => { d.fx = e.x; d.fy = e.y; })
      .on('end', (e, d) => {
        if (!e.active) _graphSim.alphaTarget(0);
        d.fx = null; d.fy = null;
      })
    )
    .on('click', (e, d) => selectStation(d.id));

  // Node circles — size by connection count
  node.append('circle')
    .attr('r', d => d.isOwn ? 12 : Math.max(5, Math.min(10, 5 + d.conns)))
    .attr('fill', d => {
      if (d.isOwn) return 'var(--bg2)';
      if (d.age === 'current') return 'var(--green)';
      if (d.age === 'recent')  return 'var(--amber)';
      return 'var(--text-mute)';
    })
    .attr('stroke', d => {
      if (d.isOwn) return 'var(--cyan)';
      return d.band ? bandColor(d.band) : (d.age === 'current' ? 'var(--green)' : d.age === 'recent' ? 'var(--amber)' : 'var(--text-mute)');
    })
    .attr('stroke-width', d => d.isOwn ? 2.5 : (d.band ? 2 : 1.5));

  // Band label under callsign for nodes with known band
  node.filter(d => d.band && !d.isOwn)
    .append('text')
    .attr('dy', d => (Math.max(5, Math.min(10, 5 + d.conns))) + 20)
    .attr('style', 'font-size:8px;')
    .attr('fill', d => bandColor(d.band))
    .text(d => d.band);

  // Own station center dot
  node.filter(d => d.isOwn)
    .append('circle')
    .attr('r', 4)
    .attr('fill', 'var(--cyan)');

  // Callsign labels
  node.append('text')
    .attr('dy', d => (d.isOwn ? 12 : Math.max(5, Math.min(10, 5 + d.conns))) + 10)
    .text(d => d.id);

  // Force simulation
  _graphSim = d3.forceSimulation(nodes)
    .force('link', d3.forceLink(links).id(d => d.id).distance(80))
    .force('charge', d3.forceManyBody().strength(-120))
    .force('center', d3.forceCenter(W / 2, H / 2))
    .force('collision', d3.forceCollide().radius(d => d.isOwn ? 20 : 16))
    .on('tick', () => {
      link
        .attr('x1', d => d.source.x)
        .attr('y1', d => d.source.y)
        .attr('x2', d => d.target.x)
        .attr('y2', d => d.target.y);
      node.attr('transform', d => `translate(${d.x},${d.y})`);
    });

  // Pin own station near center initially
  const own = nodes.find(n => n.isOwn);
  if (own) { own.fx = W / 2; own.fy = H / 2; }
  setTimeout(() => { if (own) { own.fx = null; own.fy = null; } }, 2000);
}

// Refresh graph when data updates (if visible)
function maybeRefreshGraph() {
  if (_settings.panelsVisible.graph && _graphRunning) {
    renderGraph();
  }
}
