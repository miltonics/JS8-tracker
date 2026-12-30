// 02-stations.js: Stations, groups, map markers, connections, events, station detail, relay finder, resizing.
// Classic script: shares globals with the other files, loaded in number order.

// ── STATIONS ──────────────────────────────────────────────
let _allStations = [];

async function fetchStations() {
  try {
    let url = `${API}/api/stations`;
    const params = [];
    if (activeWindowMin > 0) params.push(`minutes=${activeWindowMin}`);
    const bandParam = getActiveBandParam();
    if (bandParam) params.push(`band=${encodeURIComponent(bandParam)}`);
    if (params.length) url += '?' + params.join('&');
    const r = await fetch(url);
    if (!r.ok) return;
    _allStations = await r.json();
    document.getElementById('s-stations').textContent = _allStations.length;
    // Collect known bands from station data
    const bands = [...new Set(_allStations.filter(s => s.last_band).map(s => s.last_band))].sort();
    if (bands.length) updateBandPills(bands);
    renderStations();
    renderMap();
    fetchMapReports();
  } catch(e) {}
}

let _stationsThrottleTimer = null;
function renderStations() {
  if (_replayNow) {
    if (_stationsThrottleTimer) return;
    _stationsThrottleTimer = setTimeout(() => { _stationsThrottleTimer = null; }, 250);
  }
  const list = document.getElementById('station-list');

  const filtered = _allStations.filter(s =>
    s.callsign !== MY_CALL && activeLayers.has(s.hearing_layer)
  );

  document.getElementById('station-count').textContent = filtered.length;

  if (filtered.length === 0) {
    list.innerHTML = '<div class="empty-state">No stations match current filters</div>';
    return;
  }

  // Sort: current first, then by last_heard_at
  filtered.sort((a, b) => new Date(b.last_heard_at) - new Date(a.last_heard_at));

  // Record when each pending station was first seen
  filtered.forEach(s => {
    if (!s.best_grid && s.grid_status === 'pending' && !pendingStart[s.callsign]) {
      pendingStart[s.callsign] = Date.now();
    }
    if (s.best_grid || s.grid_status === 'not_found') {
      delete pendingStart[s.callsign];
    }
  });

  list.innerHTML = filtered.map(s => {
    const age = ageClass(s.last_heard_at);
    const ageTxt = fmtAge(s.last_heard_at);
    const snrTxt = s.last_snr !== null ? `${s.last_snr > 0 ? '+' : ''}${s.last_snr}` : null;
    const gridSrcLabel = { transmitted:'TX', reported:'RPT', lookup:'LKP', inferred:'INF', unknown:'?' };
    const groups = s.active_groups || [];

    return `<div class="station-row ${selectedCall === s.callsign ? 'selected' : ''}"
                 onclick="selectStation('${s.callsign}')">
      <div>
        <div>
          <span class="conf-dot conf-${s.confidence}"></span>
          <span class="station-call layer-${s.hearing_layer}">${s.callsign}</span>${s.last_band ? `<span class="band-badge">${s.last_band}</span>` : ''}
        </div>
        <div class="station-meta">
          ${s.best_grid
            ? `<span class="station-grid">${s.best_grid}</span> <span class="station-grid-src">${gridSrcLabel[s.best_grid_source]||'?'}</span>`
            : s.grid_status === 'not_found'
              ? '<span style="color:var(--red-dim)">no grid</span>'
              : `<span style="color:var(--text-mute)">grid pending… <span class="pending-timer" data-call="${s.callsign}"></span></span>`}
        </div>
        ${groups.length ? `<div class="group-tags">${groups.map(g=>`<span class="group-tag">${g}</span>`).join('')}</div>` : ''}
      </div>
      <div class="station-right">
        ${snrTxt ? `<span class="snr-badge ${snrClass(s.last_snr)}">${snrTxt}</span>` : ''}
        <span class="age-badge age-${age}">${ageTxt}</span>
        <span style="font-size:var(--fs-xs);color:var(--text-mute)">×${s.event_count}</span>
      </div>
    </div>`;
  }).join('');
}

function selectEvent(src, dst) {
  // Toggle off if same event clicked again — restore map view
  if (selectedEvent && selectedEvent.src === src && selectedEvent.dst === dst) {
    selectedEvent = null;
    blinkingCalls.clear();
    if (_savedMapView) {
      map.flyTo(_savedMapView.center, _savedMapView.zoom, { duration: 0.8 });
      _savedMapView = null;
    }
    renderStations();
    renderMap();
    return;
  }

  // Save map view before flying
  _savedMapView = { center: map.getCenter(), zoom: map.getZoom() };

  selectedEvent = { src, dst };
  selectedCall  = null;
  closeStationDetail();

  // Trigger blink
  blinkingCalls = new Set([src, dst].filter(Boolean));
  renderStations();
  renderMap();
  if (!_replayNow) setTimeout(() => { blinkingCalls.clear(); renderMap(); }, 750);

  // Fly map to fit both stations
  const points = [];
  [src, dst].filter(Boolean).forEach(call => {
    const s = _allStations.find(x => x.callsign === call);
    if (s && s.best_grid) {
      const ll = gridToLatLon(s.best_grid);
      if (ll) points.push(ll);
    }
    if (call === _myCall && _myGrid) {
      const ll = gridToLatLon(_myGrid);
      if (ll) points.push(ll);
    }
  });
  if (points.length === 1) {
    map.flyTo(points[0], Math.max(map.getZoom(), 7), { duration: 0.8 });
  } else if (points.length >= 2) {
    map.flyToBounds(L.latLngBounds(points), { padding: [60, 60], maxZoom: 10, duration: 0.8 });
  }
}

function selectStation(call) {
  if (selectedCall === call) {
    // Second click — deselect, close panel, restore map view
    selectedCall = null;
    closeStationDetail();
    if (_savedMapView) {
      map.flyTo(_savedMapView.center, _savedMapView.zoom, { duration: 0.8 });
      _savedMapView = null;
    }
    return;
  }

  // Save map view before flying
  _savedMapView = { center: map.getCenter(), zoom: map.getZoom() };

  selectedCall  = call;
  selectedGroup = null;
  selectedEvent = null;
  document.getElementById('group-detail').classList.remove('visible');
  renderStations();
  renderMap();
  // Fly to station on map if it has a grid
  const s = _allStations.find(x => x.callsign === call);
  if (s && s.best_grid) {
    const ll = gridToLatLon(s.best_grid);
    if (ll) map.flyTo(ll, Math.max(map.getZoom(), 6), { duration: 0.8 });
  }
  openStationDetail(call);
}

// ── GROUPS ────────────────────────────────────────────────
async function fetchGroups() {
  try {
    let url = `${API}/api/groups`;
    if (activeWindowMin > 0) url += `?minutes=${activeWindowMin}`;
    const r = await fetch(url);
    if (!r.ok) return;
    _groups = await r.json();
    renderGroups();
  } catch(e) {}
}

function renderGroups() {
  const strip = document.getElementById('group-strip');
  if (_groups.length === 0) { strip.innerHTML = ''; return; }
  strip.innerHTML = _groups.map(g => {
    const isSelected = selectedGroup === g.name;
    return `<div class="group-pill ${isSelected ? 'group-pill-active' : ''}"
      onclick="selectGroup('${g.name}')"
      title="${g.event_count} events · ${g.members.length} members">
      ${g.name}<span class="gcnt">${g.active_station_count}</span>
    </div>`;
  }).join('');

  // Update detail card if a group is selected
  if (selectedGroup) {
    const g = _groups.find(x => x.name === selectedGroup);
    if (g) renderGroupDetail(g);
  }
}

function renderGroupDetail(g) {
  const card = document.getElementById('group-detail');
  card.classList.add('visible');
  document.getElementById('gd-name').textContent = g.name;
  document.getElementById('gd-meta').textContent =
    `${g.members.length} active · ${g.event_count} events · last: ${fmtAge(g.last_activity_at)}`;

  // Tab 1: member chips
  document.getElementById('gd-members').innerHTML = g.members.map(call =>
    `<span class="group-member-chip" onclick="selectStation('${call}')">${call}</span>`
  ).join('');

  // Tab 2: member detail table with grid/SNR/age from station data
  const rows = g.members.map(call => {
    const s = _allStations.find(x => x.callsign === call);
    const grid = s && s.best_grid ? s.best_grid : '—';
    const snr  = s && s.last_snr !== null && s.last_snr !== undefined
      ? (s.last_snr > 0 ? '+' : '') + s.last_snr + 'dB' : '—';
    const age  = s ? fmtAge(s.last_heard_at) : '—';
    return `<div class="gd-member-row">
      <span class="gd-member-call" onclick="selectStation('${call}')">${call}</span>
      <span class="gd-member-grid">${grid}</span>
      <span class="gd-member-snr">${snr}</span>
      <span class="gd-member-age">${age}</span>
    </div>`;
  }).join('');
  document.getElementById('gd-member-table').innerHTML = rows ||
    '<div style="color:var(--text-mute);font-size:var(--fs-sm);padding:6px 0;">No member data</div>';
}

function switchGdTab(tab, el) {
  document.querySelectorAll('.gd-tab').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('.gd-tab-content').forEach(t => t.classList.remove('active'));
  el.classList.add('active');
  document.getElementById('gd-tab-' + tab).classList.add('active');
}

let _savedMapView = null;  // {center, zoom} saved before group selection

function selectGroup(name) {
  if (selectedGroup === name || name === null) {
    // Deselect — restore previous map view
    selectedGroup = null;
    document.getElementById('group-detail').classList.remove('visible');
    document.getElementById('group-strip').querySelectorAll('.group-pill').forEach(p => p.classList.remove('group-pill-active'));
    if (_savedMapView) {
      map.flyTo(_savedMapView.center, _savedMapView.zoom, { duration: 0.8 });
      _savedMapView = null;
    }
    renderStations();
    renderMap();
    return;
  }

  // Save current map view before flying away
  _savedMapView = { center: map.getCenter(), zoom: map.getZoom() };

  selectedGroup = name;
  selectedCall  = null;
  selectedEvent = null;

  const g = _groups.find(x => x.name === name);
  if (g) {
    renderGroupDetail(g);

    // Fly map to fit all member stations
    const points = [];
    if (_myCall && _myGrid) {
      const ll = gridToLatLon(_myGrid);
      if (ll) points.push(ll);
    }
    g.members.forEach(call => {
      const s = _allStations.find(x => x.callsign === call);
      if (s && s.best_grid) {
        const ll = gridToLatLon(s.best_grid);
        if (ll) points.push(ll);
      }
    });
    if (points.length === 1) map.flyTo(points[0], 7, { duration: 0.9 });
    else if (points.length > 1) map.flyToBounds(L.latLngBounds(points), { padding: [50, 50], maxZoom: 8, duration: 0.9 });
  }

  renderGroups();
  renderStations();
  renderMap();
}

// ── MAP DOTS ──────────────────────────────────────────────
// A grid square has one drawing position, so stations with the same grid land
// exactly on top of each other. They share one dot with a count instead;
// clicking it lists them.
function spotKey(ll) {
  return ll ? `${ll[0].toFixed(4)},${ll[1].toFixed(4)}` : null;
}

// [{key, ll, stations}], each spot's stations newest first
function groupBySpot(stations) {
  const spots = new Map();
  stations.forEach(s => {
    const ll = gridToLatLon(s.best_grid);
    if (!ll) return;
    const key = spotKey(ll);
    if (!spots.has(key)) spots.set(key, { key, ll, stations: [] });
    spots.get(key).stations.push(s);
  });
  spots.forEach(spot => spot.stations.sort((a, b) => new Date(b.last_heard_at) - new Date(a.last_heard_at)));
  return [...spots.values()];
}

function stationColor(s) {
  const age = ageClass(s.last_heard_at);
  return age === 'current' ? layerColor(s.hearing_layer) : (age === 'recent' ? '#f0a020' : '#2e404f');
}

// Callsigns next to a dot: highlighted ones first, the rest as "+N"
function spotLabel(spot, isHighlighted, zoom) {
  const marked = spot.stations.filter(isHighlighted);
  if (zoom < 6 && !marked.length) return '';
  const max = zoom >= 8 ? 4 : 2;
  const ordered = zoom < 6 ? marked : [...marked, ...spot.stations.filter(s => !isHighlighted(s))];
  const names = ordered.slice(0, max).map(s => s.callsign);
  const rest = spot.stations.length - names.length;
  return names.join(' ') + (rest ? ` +${rest}` : '');
}

function stationPopupHtml(s) {
  return `
    <div class="popup-call">${s.callsign}</div>
    <div class="popup-row"><span class="popup-label">Grid</span><span class="popup-value popup-grid">${s.best_grid || '—'} <span class="popup-src">${s.best_grid_source}</span></span></div>
    <div class="popup-row"><span class="popup-label">Layer</span><span class="popup-value">${s.hearing_layer}</span></div>
    <div class="popup-row"><span class="popup-label">Conf</span><span class="popup-value">${s.confidence}</span></div>
    <div class="popup-row"><span class="popup-label">SNR</span><span class="popup-value">${s.last_snr !== null ? s.last_snr+'dB' : '—'}</span></div>
    <div class="popup-row"><span class="popup-label">Heard</span><span class="popup-value">${fmtAge(s.last_heard_at)}</span></div>
    <div class="popup-row"><span class="popup-label">Events</span><span class="popup-value">${s.event_count}</span></div>
  `;
}

function drawSpot(spot, atMyStation, groupMembers) {
  const { ll, stations } = spot;
  const count = stations.length;
  const isPicked = s => selectedCall === s.callsign ||
    !!selectedEvent && (s.callsign === selectedEvent.src || s.callsign === selectedEvent.dst);
  const isMember = s => groupMembers.has(s.callsign);

  const newest  = stations[0];                       // the dot takes the newest station's colour
  const stale   = ageClass(newest.last_heard_at) === 'stale';
  const color   = stationColor(newest);
  const picked  = stations.some(isPicked);
  const member  = stations.some(isMember);
  const blink   = stations.some(s => blinkingCalls.has(s.callsign));
  const dimmed  = selectedGroup && !member;
  const opacity = (stale ? (count > 1 ? 0.7 : 0.4) : 1.0) * (dimmed ? 0.25 : 1);
  const size    = (count > 1 ? 20 : 10) + (picked || member ? 3 : 0);
  const border  = picked ? '2px solid #fff' : member ? '2px solid var(--cyan)' : '1px solid rgba(0,0,0,0.5)';
  const glow    = picked ? 8 : member ? 6 : 4;
  // In our own square, sit below the ★ pin instead of under it
  const drop = atMyStation ? size / 2 + 9 : 0;

  const icon = L.divIcon({
    className: blink ? 'blink-marker' : '',
    html: `<div class="map-dot" style="width:${size}px;height:${size}px;background:${color};border:${border};opacity:${opacity};box-shadow:0 0 ${glow}px ${color};color:${stale ? '#fff' : '#0b0f14'};">${count > 1 ? count : ''}</div>`,
    iconSize: [size, size],
    iconAnchor: [size / 2, size / 2 - drop],
  });
  const marker = L.marker(ll, { icon, title: count > 1 ? `${count} stations in this grid square` : '' }).addTo(markerLayer);
  if (count > 1) {
    marker.on('click', () => openSpotPopup(spot));
  } else {
    marker.on('click', () => selectStation(newest.callsign));
    marker.bindPopup(stationPopupHtml(newest));
  }

  const text = spotLabel(spot, isPicked, map.getZoom());
  if (!text) return;
  const labelIcon = L.divIcon({
    className: '',
    html: `<div style="font-family:'Share Tech Mono',monospace;font-size:var(--fs-sm);color:${color};white-space:nowrap;pointer-events:none;margin-left:${count > 1 ? 14 : 8}px;margin-top:-5px;">${escHtml(text)}</div>`,
    iconSize: [120, 14], iconAnchor: [0, 7 - drop],
  });
  L.marker(ll, { icon: labelIcon, interactive: false }).addTo(markerLayer);
}

// The list for a shared dot. It belongs to the map, not to the marker, because
// every refresh replaces the markers and would close it while being read.
let _spotPopup = null;   // {key, popup, el}

function openSpotPopup(spot) {
  const el = document.createElement('div');
  el.addEventListener('click', e => {
    // The redraw replaces the clicked row, after which Leaflet would take this
    // for a click on the bare map and close the list
    e.stopPropagation();
    const row = e.target.closest('.spot-row');
    if (row) selectStation(row.dataset.call);
  });
  fillSpotPopup(el, spot);
  const popup = L.popup({ offset: [0, -6], minWidth: 190 }).setLatLng(spot.ll).setContent(el);
  popup.on('remove', () => { if (_spotPopup && _spotPopup.popup === popup) _spotPopup = null; });
  popup.openOn(map);
  _spotPopup = { key: spot.key, popup, el };
}

function fillSpotPopup(el, spot) {
  const scroll = el.querySelector('.spot-list')?.scrollTop || 0;
  const grids = [...new Set(spot.stations.map(s => s.best_grid.toUpperCase()))].join(' ');
  el.innerHTML = `
    <div class="popup-call">${escHtml(grids)} · ${spot.stations.length} station${spot.stations.length === 1 ? '' : 's'}</div>
    <div class="spot-list">${spot.stations.map(s => `
      <div class="popup-row spot-row ${selectedCall === s.callsign ? 'selected' : ''}" data-call="${escHtml(s.callsign)}">
        <span class="layer-${s.hearing_layer}">${escHtml(s.callsign)}</span>
        <span class="popup-label">${s.last_snr !== null ? s.last_snr + 'dB · ' : ''}${fmtAge(s.last_heard_at)}</span>
      </div>`).join('')}</div>`;
  el.querySelector('.spot-list').scrollTop = scroll;
}

function refreshSpotPopup(spots) {
  if (!_spotPopup) return;
  const spot = spots.find(x => x.key === _spotPopup.key);
  if (spot) fillSpotPopup(_spotPopup.el, spot);
  else map.closePopup(_spotPopup.popup);
}

// ── MAP ───────────────────────────────────────────────────
// How strongly a line is drawn: full for the Line fade time, gone after twice that
function lineFade(ts) {
  const ageMins = (_nowMs() - new Date(ts).getTime()) / 60000;
  const fadeMins = _replayNow ? 30 : ((_settings && _settings.connectionFadeMinutes) || 1);
  return Math.max(0, Math.min(1, 2 - ageMins / fadeMins));
}

function renderMap() {
  markerLayer.clearLayers();
  lineLayer.clearLayers();

  // Own station pin — suppress during replay
  if (_myCall && _myGrid && !_replayNow) renderMyStation(_myCall, _myGrid);

  // Stations visible after event-type filter
  const filteredCalls = getFilteredCalls();

  const visible = _allStations.filter(s =>
    s.callsign !== MY_CALL &&
    activeLayers.has(s.hearing_layer) &&
    s.best_grid &&
    (filteredCalls === null || filteredCalls.has(s.callsign))
  );

  const stationPos = {};
  // Include own station so connection lines can reach it
  if (_myCall && _myGrid) {
    const myLL = gridToLatLon(_myGrid);
    if (myLL) stationPos[_myCall] = myLL;
  }

  // One dot per spot: stations drawn at the same place share it (see groupBySpot)
  const spots = groupBySpot(visible);
  const myKey = _myGrid && !_replayNow ? spotKey(gridToLatLon(_myGrid)) : null;
  const groupMembers = new Set(selectedGroup ? (_groups.find(g => g.name === selectedGroup)?.members || []) : []);
  spots.forEach(spot => {
    spot.stations.forEach(s => { stationPos[s.callsign] = spot.ll; });
    drawSpot(spot, spot.key === myKey, groupMembers);
  });
  refreshSpotPopup(spots);

  // Determine highlighted connection for selected event
  const hlSrc = selectedEvent ? selectedEvent.src : null;
  const hlDst = selectedEvent ? selectedEvent.dst : null;

  // Draw directional animated connection lines
  const nowMs = _nowMs();
  connections.forEach(c => {
    if (c.confidence === 'low') return;
    if (_settings.connectionDirectOnly && c.hearing_layer !== 'direct') return;
    const a = stationPos[c.source];

    // For group targets: only draw if own station is source or a member
    let targets = [];
    if (c.target_type === 'group') {
      // Only draw group fan lines when WE are transmitting to the group
      if (c.source === (MY_CALL || _myCall)) {
        const g = _groups.find(x => x.name === c.target);
        if (g && g.members) {
          g.members.forEach(m => {
            if (stationPos[m] && m !== c.source) targets.push(stationPos[m]);
          });
        }
      }
      // Skip group lines from other stations entirely
    } else {
      const b = stationPos[c.target];
      if (b) targets.push(b);
    }
    if (!a || targets.length === 0) return;

    const fadeOpacity = lineFade(c.last_seen_at);
    if (!fadeOpacity) return;

    const color   = c.hearing_layer === 'direct' ? '#00e57a' : (c.hearing_layer === 'reported' ? '#f0a020' : '#8060c0');
    const weight  = Math.max(1, Math.round(c.weight * 3));
    const opacity = Math.max(0.05, c.weight * 0.7 * fadeOpacity);

    // Highlight if this connection matches the selected event
    const isHlConn = hlSrc && hlDst && (
      (c.source === hlSrc && c.target === hlDst) ||
      (c.source === hlDst && c.target === hlSrc)
    );
    const lineOpacity = isHlConn ? Math.min(1, opacity * 2) : opacity;
    const lineWeight  = isHlConn ? weight + 2 : weight;

    targets.forEach(b => {
      // Solid base line (direction: source → target)
      L.polyline([a, b], {
        color, weight: Math.max(1, lineWeight - 1), opacity: lineOpacity * 0.4,
      }).addTo(lineLayer);

      // Animated flow dash on top — moves from a to b (source to target)
      const flow = L.polyline([a, b], {
        color, weight: lineWeight,
        opacity: lineOpacity,
        dashArray: '8 12',
        dashOffset: '0',
        className: 'flow-line',
      }).addTo(lineLayer);
      // Every redraw creates new line elements. Start each one at the shared
      // clock phase so the dashes keep moving instead of jumping back to zero.
      const flowEl = flow.getElement();
      if (flowEl) flowEl.style.animationDelay = '-' + ((performance.now() % 1000) / 1000).toFixed(3) + 's';
    });
  });

  document.getElementById('s-conns').textContent = connections.length;
}

// ── CONNECTIONS ───────────────────────────────────────────
async function fetchConnections() {
  try {
    const bandParam2 = getActiveBandParam();
    let url = `${API}/api/connections?min_weight=0.3`;
    if (activeWindowMin > 0) url += `&minutes=${activeWindowMin}`;
    if (bandParam2) url += `&band=${encodeURIComponent(bandParam2)}`;
    const r = await fetch(url);
    if (!r.ok) return;
    connections = await r.json();
    renderConnStrip();
    renderMap();
    maybeRefreshGraph();
  } catch(e) {}
}

function renderConnStrip() {
  const strip = document.getElementById('conn-strip');
  if (connections.length === 0) {
    strip.innerHTML = '<span style="color:var(--text-mute);font-size:var(--fs-sm);">No connections yet</span>';
    return;
  }

  const sorted = [...connections].sort((a, b) => b.weight - a.weight).slice(0, 30);

  strip.innerHTML = sorted.map(c => {
    const wPct = Math.round(c.weight * 100);
    const dstClass = c.target_type === 'group' ? 'grp' : 'dst';
    return `<div class="conn-chip" onclick="highlightConn('${c.source}','${c.target}')">
      <span class="src">${c.source}</span>
      <span class="arr">→</span>
      <span class="dst ${dstClass}">${c.target}</span>
      <span class="wt">${wPct}% ×${c.count}</span>
    </div>`;
  }).join('');
}

function highlightConn(src, dst) {
  // Select source station on click
  selectStation(src);
}

// ── EVENTS ────────────────────────────────────────────────
let _allEvents = [];

async function fetchEvents() {
  try {
    const bandParam = getActiveBandParam();
    const bandQ = bandParam ? `&band=${encodeURIComponent(bandParam)}` : '';
    const url = `${API}/api/events?limit=100${bandQ}`;
    const r = await fetch(url);
    if (!r.ok) return;
    const evts = await r.json();

    let hasNew = false;
    evts.forEach(e => {
      if (!seenEventIds.has(e.id)) {
        seenEventIds.add(e.id);
        _allEvents.unshift(e);
        hasNew = true;
      }
    });

    if (_allEvents.length > MAX_EVENTS) _allEvents = _allEvents.slice(0, MAX_EVENTS);

    if (hasNew) {
      flashRx();
      renderEvents();
      document.getElementById('event-count').textContent = _allEvents.length;
    }
  } catch(e) {}
}

function escHtml(str) {
  if (str === null || str === undefined) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function isPartial(e) {
  return !!e.missing_parts;   // "" = complete, null = unknown (older rows)
}

// Dashed amber badge on messages that arrived with frames missing.
function partialBadge(e) {
  if (!isPartial(e)) return '';
  const parts = e.missing_parts.split(',');
  const label = parts.length === 3 ? 'start, middle and end' : parts.join(' and ');
  return `<span class="ev-partial-badge" title="Incomplete message: ${escHtml(label)} not received">partial</span>`;
}

// One-click resend request on a partial message (live only). It opens the
// usual confirm dialog; nothing is sent from here.
function agnButton(e) {
  if (!isPartial(e) || _replayNow || !e.id) return '';
  return `<button class="ev-agn-btn" onclick="event.stopPropagation();requestAgn('${escHtml(e.id)}')"
    title="Ask the sender to repeat (sends CALL AGN?, after you confirm)">AGN?</button>`;
}

async function requestAgn(eventId) {
  try {
    const r = await fetch(`${API}/api/tx/prepare`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ agn_event_id: eventId }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { alert(typeof j.detail === 'string' ? j.detail : 'Cannot ask for a repeat'); return; }
    openTxModal(j, null);
  } catch (e) { alert('Could not reach the tracker'); }
}

function eventMatchesFilter(e) {
  if (eventTypeFilter === 'all') return true;
  if (eventTypeFilter === 'tactical') return !!(e.tactical_type || (e.priority && e.priority !== 'normal'));
  if (eventTypeFilter === 'partial') return isPartial(e);
  if (eventTypeFilter === 'watch') return watchMatches(e).length > 0;
  return eventTypeGroup(e.event_type) === eventTypeFilter;
}

function renderEvents() {
  const list = document.getElementById('event-list');

  const filtered = _allEvents.filter(eventMatchesFilter);

  if (filtered.length === 0) {
    list.innerHTML = '<div class="empty-state">No events match filter</div>';
    return;
  }

  list.innerHTML = filtered.map(e => {
    const isSelEvt = selectedEvent && selectedEvent.src === e.source_station && selectedEvent.dst === e.target_station;
    const srcHtml = e.source_station
      ? `<span class="event-call src">${escHtml(e.source_station)}</span> → ` : '';
    const dstHtml = e.target_station
      ? `<span class="event-call dst">${escHtml(e.target_station)}</span>` : '';
    const grpHtml = e.group_name
      ? ` <span class="event-call grp">${escHtml(e.group_name)}</span>` : '';
    const snrHtml = e.snr !== null && e.snr !== undefined
      ? `<span class="event-snr">${e.snr > 0 ? '+' : ''}${e.snr}dB</span>` : '';
    const tacBadge = e.tactical_type
      ? `<span class="ev-tac-badge ${e.priority === 'emergency' ? 'emerg' : (e.priority === 'urgent' ? 'urgent' : '')}">${escHtml(e.tactical_type)}</span>` : '';

    const wm = watchMatches(e);
    const watchBadge = wm.length ? `<span class="ev-watch-badge" title="On your watchlist">👁 ${wm.map(w => escHtml(w.value)).join(', ')}</span>` : '';
    return `<div class="event-row ${isSelEvt ? 'event-row-selected' : ''} ${wm.length ? 'event-row-watch' : ''}" style="cursor:pointer;" onclick="selectEvent('${escHtml(e.source_station||'')}','${escHtml(e.target_station||e.group_name||'')}')">
      <span class="event-time">${fmtTime(e.timestamp)}</span>${watchBadge}
      <span class="event-type-badge type-${escHtml(e.event_type)}">${fmtEventType(e.event_type)}</span>${tacBadge}${partialBadge(e)}${agnButton(e)}
      ${srcHtml}${dstHtml}${grpHtml}${snrHtml}
      <span class="event-raw">${escHtml(e.raw_text)}</span>
    </div>`;
  }).join('');
}

// ── RX FLASH ─────────────────────────────────────────────
function flashRx() {
  const ind = document.getElementById('rx-indicator');
  ind.classList.add('live');
  clearTimeout(flashRx._t);
  flashRx._t = setTimeout(() => ind.classList.remove('live'), 1500);
}

// ── FIT MAP TO ALL STATIONS ──────────────────────────────
function fitMapToStations() {
  const points = [];
  if (_myGrid) {
    const ll = gridToLatLon(_myGrid);
    if (ll) points.push(ll);
  }
  _allStations.forEach(s => {
    if (s.best_grid) {
      const ll = gridToLatLon(s.best_grid);
      if (ll) points.push(ll);
    }
  });
  if (points.length === 0) return;
  if (points.length === 1) { map.setView(points[0], 8); return; }
  map.fitBounds(L.latLngBounds(points), { padding: [40, 40] });
}

// ── EVENT FILTER → MAP CALLSIGN SET ─────────────────────────
function getFilteredCalls() {
  if (eventTypeFilter === 'all') return null;
  const calls = new Set();
  _allEvents.forEach(e => {
    if (!eventMatchesFilter(e)) return;
    if (e.source_station) calls.add(e.source_station);
    if (e.target_station) calls.add(e.target_station);
  });
  return calls;
}

// ── OWN STATION MAP PIN ─────────────────────────────────────
let _myMarker = null;
let _myCall = '';
let _myGrid = '';
function renderMyStation(call, grid) {
  if (!call || !grid) return;
  if (_myMarker) { markerLayer.removeLayer(_myMarker); _myMarker = null; }
  const ll = gridToLatLon(grid);
  if (!ll) return;
  const icon = L.divIcon({
    className: '',
    html: `<div style="
      width:14px;height:14px;
      background:#20c8d0;
      border:2px solid #fff;
      border-radius:50%;
      box-shadow:0 0 10px #20c8d0;
      cursor:default;
    "></div>`,
    iconSize: [14, 14],
    iconAnchor: [7, 7],
  });
  _myMarker = L.marker(ll, { icon, zIndexOffset: 1000 })
    .bindPopup(`<div class="popup-call" style="color:var(--cyan)">${call} ★</div>
      <div class="popup-row"><span class="popup-label">Grid</span><span class="popup-value popup-grid">${grid}</span></div>
      <div class="popup-row"><span class="popup-label">Role</span><span class="popup-value">local station</span></div>`)
    .addTo(markerLayer);
  const label = L.divIcon({
    className: '',
    html: `<div style="font-family:'Share Tech Mono',monospace;font-size:var(--fs-sm);color:#20c8d0;white-space:nowrap;pointer-events:none;margin-left:9px;margin-top:-5px;">${call} ★</div>`,
    iconSize: [120, 14], iconAnchor: [0, 7],
  });
  L.marker(ll, { icon: label, interactive: false }).addTo(markerLayer);
}

// ── STATION DETAIL PANEL ─────────────────────────────────
let _detailCall = null;

async function openStationDetail(call) {
  _detailCall = call;
  document.getElementById('sd-callsign').textContent = call;
  _updateTeamButton();
  document.getElementById('sd-body').innerHTML = '<div class="empty-state">Loading…</div>';
  document.getElementById('station-detail').classList.add('visible');

  try {
    const mins = activeWindowMin > 0 ? `?minutes=${activeWindowMin}` : '';
    const r = await fetch(`${API}/api/stations/${call}/detail${mins}`);
    if (!r.ok) throw new Error('not found');
    const d = await r.json();
    renderStationDetail(d);
    loadRelays(call);
    if (typeof loadVoacapPath === 'function') loadVoacapPath(call);
  } catch(e) {
    document.getElementById('sd-body').innerHTML =
      '<div class="empty-state">Could not load station data</div>';
  }
}

// ── RELAY FINDER ─────────────────────────────────────────
// Direction text: "−12" confirmed with SNR, "✓" confirmed without SNR,
// "?" assumed from the reverse direction, "—" not seen.
function _relayDir(d) {
  if (!d) return '<span class="relay-none">—</span>';
  if (d.status === 'assumed') return '<span class="relay-assumed" title="Assumed: only the reverse direction was seen">?</span>';
  return `<span class="relay-ok">${d.snr !== null && d.snr !== undefined ? _snrTxt(d.snr) : '✓'}</span>`;
}

function _relayRow(r) {
  const s = r.send, v = r.receive;
  return `<div class="relay-row">
    <div class="relay-top">
      <span class="event-call src" style="cursor:pointer;" onclick="selectStation('${escHtml(r.relay)}')">${escHtml(r.relay)}</span>
      <span class="team-band">${escHtml(r.band === '?' ? 'band ?' : r.band)}</span>
      <span class="relay-addr" title="JS8 relay address">${escHtml(r.address)}</span>
      <span class="tac-meta" style="margin-left:auto;" title="Directions confirmed by traffic, out of 4">${r.confirmed}/4 · ${fmtAge(r.last_at)}</span>
    </div>
    <div class="relay-legs">
      <span title="Send: relay hears you, then target hears relay">send: relay hears you ${_relayDir(s.relay_hears_me)} · target hears relay ${_relayDir(s.target_hears_relay)}</span>
      <span title="Receive: relay hears target, then you hear relay">receive: relay hears target ${_relayDir(v.relay_hears_target)} · you hear relay ${_relayDir(v.i_hear_relay)}</span>
    </div>
  </div>`;
}

async function loadRelays(call) {
  const body = document.getElementById('sd-body');
  if (!body || _detailCall !== call) return;
  let box = document.getElementById('sd-relays');
  if (!box) {
    box = document.createElement('div');
    box.id = 'sd-relays';
    box.className = 'sd-section';
    body.appendChild(box);
  }
  box.innerHTML = '<div class="sd-section-title">Relay paths</div><div class="tac-meta">Looking…</div>';
  try {
    const r = await fetch(`${API}/api/relays/${encodeURIComponent(call)}?minutes=${activeWindowMin || 360}`);
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const d = await r.json();
    if (_detailCall !== call) return;
    const direct = d.direct.length
      ? d.direct.map(x => `<span class="team-band ${x.i_hear && x.hears_me && x.i_hear.status === 'confirmed' && x.hears_me.status === 'confirmed' ? 'two-way' : ''}">${escHtml(x.band === '?' ? 'band ?' : x.band)} you hear ${_relayDir(x.i_hear)} / hears you ${_relayDir(x.hears_me)}</span>`).join(' ')
      : '<span class="tac-meta">No direct path in this window.</span>';
    const relays = d.relays.length
      ? d.relays.map(_relayRow).join('')
      : '<div class="tac-meta">No station has been heard with both of you on the same band in this window.</div>';
    box.innerHTML = `<div class="sd-section-title">Relay paths</div>
      <div class="relay-direct"><span class="sd-label">Direct</span> ${direct}</div>
      ${relays}`;
  } catch (e) {
    box.innerHTML = '<div class="sd-section-title">Relay paths</div><div class="tac-meta">Could not load relay paths.</div>';
  }
}

function closeStationDetail() {
  _detailCall = null;
  document.getElementById('station-detail').classList.remove('visible');
  selectedCall = null;
  if (_savedMapView) {
    map.flyTo(_savedMapView.center, _savedMapView.zoom, { duration: 0.8 });
    _savedMapView = null;
  }
  renderStations();
  renderMap();
}

function renderStationDetail(d) {
  const s  = d.station;
  const body = document.getElementById('sd-body');
  const gridSrcLabel = { transmitted:'TX', reported:'RPT', lookup:'LKP', inferred:'INF', unknown:'?' };

  // ── Overview section ──────────────────────────────────
  const layerColor = s.hearing_layer === 'direct' ? 'green' : s.hearing_layer === 'reported' ? 'amber' : '';
  let html = `<div class="sd-section">
    <div class="sd-section-title">Overview</div>
    <div class="sd-row"><span class="sd-label">Grid</span>
      <span class="sd-value grid">${s.best_grid || '—'}
        <span style="color:var(--text-mute);font-size:var(--fs-xs);">${s.best_grid ? gridSrcLabel[s.best_grid_source]||'?' : ''}</span>
      </span></div>
    <div class="sd-row"><span class="sd-label">Layer</span>
      <span class="sd-value ${layerColor}">${s.hearing_layer}</span></div>
    <div class="sd-row"><span class="sd-label">Confidence</span>
      <span class="sd-value">${s.confidence}</span></div>
    <div class="sd-row"><span class="sd-label">Last heard</span>
      <span class="sd-value">${fmtAge(s.last_heard_at)}</span></div>
    <div class="sd-row"><span class="sd-label">Events</span>
      <span class="sd-value">${s.event_count}</span></div>
    ${s.last_snr !== null && s.last_snr !== undefined ? `
    <div class="sd-row"><span class="sd-label">SNR last</span>
      <span class="sd-value">${s.last_snr > 0 ? '+' : ''}${s.last_snr} dB</span></div>
    <div class="sd-row"><span class="sd-label">SNR range</span>
      <span class="sd-value">${s.snr_min} / ${s.snr_max} dB</span></div>` : ''}
    ${s.active_groups && s.active_groups.length ? `
    <div class="sd-row"><span class="sd-label">Groups</span>
      <span class="sd-value" style="color:var(--cyan)">${s.active_groups.join(', ')}</span></div>` : ''}
  </div>`;

  // ── SNR sparkline ─────────────────────────────────────
  if (d.snr_history && d.snr_history.length > 1) {
    const vals = d.snr_history.map(x => x.snr);
    const mn = Math.min(...vals);
    const mx = Math.max(...vals);
    const range = mx - mn || 1;
    html += `<div class="sd-section">
      <div class="sd-section-title">SNR History (${vals.length} readings)</div>
      <div class="snr-spark">`;
    vals.forEach(v => {
      const pct = Math.max(8, Math.round(((v - mn) / range) * 100));
      const col = v >= -10 ? 'var(--green)' : v >= -17 ? 'var(--amber)' : 'var(--text-mute)';
      html += `<div class="snr-bar" style="height:${pct}%;background:${col};" title="${v > 0 ? '+' : ''}${v}dB"></div>`;
    });
    html += `</div></div>`;
  }

  // ── Known grids ───────────────────────────────────────
  if (d.grids && d.grids.length) {
    html += `<div class="sd-section">
      <div class="sd-section-title">Known Grids</div>`;
    d.grids.forEach(g => {
      html += `<div class="sd-grid-row">
        <span class="sd-grid-val">${g.grid}</span>
        <span class="sd-grid-src">${gridSrcLabel[g.source]||g.source}</span>
        <span class="sd-grid-time">${fmtAge(g.observed_at)}</span>
      </div>`;
    });
    html += `</div>`;
  }

  // ── Connections ───────────────────────────────────────
  if (d.connections && d.connections.length) {
    html += `<div class="sd-section">
      <div class="sd-section-title">Connections (${d.connections.length})</div>`;
    d.connections.slice(0, 15).forEach(c => {
      const isSrc = c.source === s.callsign;
      const peer  = isSrc ? c.target : c.source;
      const cls   = isSrc ? 'target' : '';
      const arrow = isSrc ? '→' : '←';
      html += `<div class="sd-conn-row">
        <span style="color:var(--text-mute);font-size:var(--fs-sm);">${arrow}</span>
        <span class="sd-conn-call ${cls}" onclick="selectStation('${peer}')">${peer}</span>
        <span class="sd-conn-type">${c.connection_type}</span>
        <span class="sd-conn-weight">${Math.round(c.weight*100)}% ×${c.count}</span>
      </div>`;
    });
    html += `</div>`;
  }

  // ── Recent events ─────────────────────────────────────
  if (d.events && d.events.length) {
    html += `<div class="sd-section">
      <div class="sd-section-title">Recent Events (${d.events.length})</div>`;
    d.events.slice(0, 30).forEach(e => {
      const peer = e.source_station === s.callsign ? e.target_station : e.source_station;
      const dir  = e.source_station === s.callsign ? '→' : '←';
      const snrTxt = e.snr !== null && e.snr !== undefined ? ` ${e.snr > 0 ? '+' : ''}${e.snr}dB` : '';
      html += `<div class="sd-event-row">
        <span class="sd-event-time">${fmtTime(e.timestamp)}</span>
        <span class="event-type-badge type-${e.event_type}" style="font-size:var(--fs-xs);padding:0 3px;">${fmtEventType(e.event_type)}</span>
        <span style="color:var(--text-mute);font-size:var(--fs-sm);">${dir}</span>
        <span style="color:var(--amber);font-family:var(--mono);font-size:var(--fs-sm);">${peer || e.group_name || '—'}</span>
        <span style="color:var(--text-mute);font-size:var(--fs-sm);">${snrTxt}</span>
      </div>`;
    });
    html += `</div>`;
  }

  body.innerHTML = html;
}

// ── PENDING TIMER TICK ───────────────────────────────────
function tickPendingTimers() {
  const now = Date.now();
  document.querySelectorAll('.pending-timer').forEach(el => {
    const call = el.dataset.call;
    const start = pendingStart[call];
    if (!start) return;
    const secs = Math.floor((now - start) / 1000);
    el.textContent = secs + 's';
  });
}
setInterval(tickPendingTimers, 1000);

// ── DRAG-TO-RESIZE ────────────────────────────────────────
function initDragHandles() {
  setupDragHandle('drag-left',     'panel-stations', 'left',  120, 600);
  setupDragHandle('drag-right',    'panel-events',   'right', 120, 600);
  ['traffic', 'sdr', 'nets', 'mine', 'prop'].forEach(g => setupDragHandle('drag-' + g, 'panel-' + g, 'right', 220, 900));
  setupDragHandle('drag-graph',    'panel-graph',    'right', 160, 1400);
}

function setupDragHandle(handleId, panelId, side, minW, maxW) {
  const handle = document.getElementById(handleId);
  const panel  = document.getElementById(panelId);
  if (!handle || !panel) return;

  let startX, startW;

  handle.addEventListener('mousedown', e => {
    startX = e.clientX;
    startW = panel.getBoundingClientRect().width;
    handle.classList.add('dragging');
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';

    function onMove(e) {
      const dx = e.clientX - startX;
      const newW = Math.max(minW, Math.min(maxW,
        side === 'left' ? startW + dx : startW - dx
      ));
      panel.style.width = newW + 'px';
      panel._savedWidth = newW + 'px';
      panel.style.flex = '';
      try { map.invalidateSize(); } catch(err) {}
    }

    function onUp() {
      handle.classList.remove('dragging');
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
      document.removeEventListener('mousemove', onMove);
      document.removeEventListener('mouseup', onUp);
    }

    document.addEventListener('mousemove', onMove);
    document.addEventListener('mouseup', onUp);
    e.preventDefault();
  });
}
