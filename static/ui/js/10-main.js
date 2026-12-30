// 10-main.js: Poll loops, fit button, reports on the map. Starts the app (11-voacap.js and 12-mesh.js add their layers after it).
// Classic script: shares globals with the other files, loaded in number order.

// ── POLL LOOPS ────────────────────────────────────────────
async function pollAll() {
  await fetchStatus();
  await fetchStations();
  await fetchEvents();
  await fetchConnections();
  await fetchGroups();
  await fetchTactical();
}

loadSettings();
initDragHandles();
fetchAllBands();
initTacPanels();             // each Tactical panel shows its last tab; ?tab= opens one
syncCloudControls();
drawCloud();
pollAll();
fetchProp();
setInterval(fetchStatus, POLL_STATUS_MS);           // in replay too: it notices when the tracker stops
setInterval(() => { if (!_replayNow) fetchStations();    }, POLL_STATIONS_MS);
setInterval(() => { if (!_replayNow) fetchEvents();      }, POLL_EVENTS_MS);
setInterval(() => { if (!_replayNow) fetchConnections(); }, POLL_CONNS_MS);
setInterval(() => { if (!_replayNow) fetchGroups();      }, POLL_CONNS_MS);
setInterval(() => { if (!_replayNow) fetchTactical();    }, POLL_STATIONS_MS);
setInterval(() => { if (!_replayNow) fetchAllBands();    }, 30000);
setInterval(() => { if (!_replayNow) fetchProp();        }, 60000);
setInterval(fetchTxSchedule, 15000);   // due schedules ask for confirmation, even in replay
setInterval(fetchNets, 15000);         // due net switches / returns / heartbeats ask too
setInterval(fetchHb, 15000);           // the heart; a due repeat heartbeat asks too
fetchHb();

// Refresh ages on station list every 30s without a full API call
setInterval(() => {
  if (!_replayNow && _allStations.length) renderStations();
}, 30000);

// Map re-renders on zoom to show/hide labels
map.on('zoomend', renderMap);

// ── FIT ALL STATIONS BUTTON ───────────────────────────────
const FitControl = L.Control.extend({
  options: { position: 'topleft' },
  onAdd: function() {
    const btn = L.DomUtil.create('a', 'leaflet-bar leaflet-control');
    btn.innerHTML = '&#8862;';
    btn.href = '#';
    btn.title = 'Fit all stations';
    btn.style.cssText = 'font-size:var(--fs-xl);line-height:26px;text-align:center;display:block;width:26px;height:26px;background:var(--bg2);color:var(--cyan);border-color:var(--border);text-decoration:none;';
    btn.onmouseover = () => btn.style.color = '#fff';
    btn.onmouseout  = () => btn.style.color = 'var(--cyan)';
    L.DomEvent.on(btn, 'click', L.DomEvent.stop);
    L.DomEvent.on(btn, 'click', fitAllStations);
    return btn;
  }
});
new FitControl().addTo(map);

// ── REPORTS ON THE MAP (⚑ button) ─────────────────────────
// SPOT / SALUTE / POSREP / SITREP / CHECK-IN / WX / JAM reports and CommStat StatReps drawn where
// they say they are. The ⚑ button under the fit button switches them on/off;
// the choice is remembered in this browser.
const MAP_REPORTS_KEY = 'js8t_map_reports';
let _showMapReports = localStorage.getItem(MAP_REPORTS_KEY) !== '0';
let _mapReports = [];
let _mapReportsBtn = null;

const ReportsControl = L.Control.extend({
  options: { position: 'topleft' },
  onAdd: function() {
    const btn = L.DomUtil.create('a', 'leaflet-bar leaflet-control map-reports-btn');
    btn.innerHTML = '&#9873;';
    btn.href = '#';
    _mapReportsBtn = btn;
    L.DomEvent.on(btn, 'click', L.DomEvent.stop);
    L.DomEvent.on(btn, 'click', toggleMapReports);
    updateMapReportsBtn();
    return btn;
  }
});
new ReportsControl().addTo(map);

function updateMapReportsBtn() {
  if (!_mapReportsBtn) return;
  _mapReportsBtn.classList.toggle('active', _showMapReports);
  const n = _showMapReports ? _visibleMapReports().length : 0;
  _mapReportsBtn.title = _showMapReports
    ? `Reports on map: ON (${n} shown). Click to hide.`
    : 'Reports on map: OFF. Click to show SPOT, SALUTE, POSREP and other reports at their location.';
}

function toggleMapReports() {
  _showMapReports = !_showMapReports;
  try { localStorage.setItem(MAP_REPORTS_KEY, _showMapReports ? '1' : '0'); } catch(e) {}
  if (_showMapReports) fetchMapReports(); else { reportLayer.clearLayers(); updateMapReportsBtn(); }
}

async function fetchMapReports() {
  if (!_showMapReports) { reportLayer.clearLayers(); updateMapReportsBtn(); return; }
  const windowMin = activeWindowMin > 0 ? activeWindowMin : 10080;
  const params = new URLSearchParams();
  if (_replayNow && _replayData) {
    // Load the whole replay span once; drawMapReports() filters to the cursor
    const startMs = new Date(_replayData.start).getTime();
    const endMs = startMs + _replayData.n_buckets * _replayData.bucket_seconds * 1000;
    params.set('until', new Date(endMs).toISOString());
    params.set('minutes', String(Math.min(43200, Math.ceil((endMs - startMs) / 60000) + windowMin)));
  } else {
    params.set('minutes', String(windowMin));
    const bandParam = getActiveBandParam();
    if (bandParam) params.set('band', bandParam);
  }
  try {
    const r = await fetch(`${API}/api/map/reports?${params}`);
    if (!r.ok) return;
    _mapReports = (await r.json()).items || [];
  } catch(e) { return; }
  drawMapReports();
}

function _visibleMapReports() {
  if (!_replayNow) return _mapReports;
  const now = _replayNow.getTime();
  const windowMs = (activeWindowMin > 0 ? activeWindowMin : 10080) * 60000;
  return _mapReports.filter(r => {
    const t = new Date(r.timestamp).getTime();
    return t <= now && t >= now - windowMs;
  });
}

function reportColor(r) {
  const st = ((r.fields || {}).STATUS || '').toUpperCase();
  if (r.priority === 'emergency' || /^(EMERG|RED)/.test(st)) return '#ff4d4d';
  if (/^(NEED|AMBER|YELLOW)/.test(st) || r.priority === 'urgent') return '#f0a030';
  if (/^(GOOD|GREEN)/.test(st)) return '#4cd07d';
  if (r.report_type === 'STATREP') return '#8a8fa0';
  return ({
    'SPOT': '#f0c040', 'SALUTE': '#ff8a3d', 'POSREP': '#40c8f0', 'SITREP': '#7aa2ff',
    'CHECK-IN': '#4cd07d', 'WX': '#9ad0ff', 'SWX': '#c08aff', 'JAM': '#ff4d4d',
  })[r.report_type] || '#d0d0d0';
}

function _reportPrecision(r) {
  if (r.loc_source === 'sender') return "sender's grid (no location in report)";
  const t = (r.loc_text || '').trim();
  if (/^[A-R]{2}\d{2}$/i.test(t)) return 'grid square, about 160 × 110 km';
  if (/^[A-R]{2}\d{2}[A-X]{2}$/i.test(t)) return 'subsquare, about 7 × 5 km';
  return '';
}

function drawMapReports() {
  reportLayer.clearLayers();
  if (!_showMapReports) { updateMapReportsBtn(); return; }
  const list = _visibleMapReports();
  const nowMs = _nowMs();
  const windowMs = (activeWindowMin > 0 ? activeWindowMin : 10080) * 60000;
  const showLabels = map.getZoom() >= 6;
  // Oldest first so the newest report sits on top at a shared spot
  list.slice().reverse().forEach(r => {
    if (r.lat == null || r.lon == null) return;
    const color = reportColor(r);
    const ageMs = Math.max(0, nowMs - new Date(r.timestamp).getTime());
    const opacity = Math.max(0.35, 1 - 0.65 * Math.min(1, ageMs / windowMs));
    const hollow = r.loc_source === 'sender';
    const shape = r.report_type === 'JAM'
      ? `<div style="width:0;height:0;border-left:8px solid transparent;border-right:8px solid transparent;border-bottom:14px solid ${color};opacity:${opacity};filter:drop-shadow(0 0 3px ${color});"></div>`
      : `<div style="width:11px;height:11px;transform:rotate(45deg);margin:2px;
           background:${hollow ? 'transparent' : color};border:2px solid ${hollow ? color : '#fff'};
           opacity:${opacity};box-shadow:0 0 6px ${color};"></div>`;
    const icon = L.divIcon({ className: 'rpt-mark', html: shape, iconSize: [16, 16], iconAnchor: [8, 8] });
    const t = new Date(r.timestamp);
    const fieldRows = Object.entries(r.fields || {})
      .filter(([k]) => !['LOC', 'LOCATION', 'GRID', 'LATLON'].includes(k))
      .map(([k, v]) => `<div class="popup-row"><span class="popup-label">${escHtml(k)}</span><span class="popup-value">${escHtml(v)}</span></div>`)
      .join('');
    const prec = _reportPrecision(r);
    const popup = `
      <div class="popup-call" style="color:${color}">${escHtml(r.report_type)} · ${escHtml(r.from_call || 'unknown sender')}</div>
      <div class="popup-row"><span class="popup-label">Time</span><span class="popup-value">${t.toISOString().slice(11, 16)}Z · ${escHtml(fmtAge(r.timestamp))}</span></div>
      <div class="popup-row"><span class="popup-label">Where</span><span class="popup-value popup-grid">${escHtml(r.loc_text || r.grid || '')}${prec ? ` <span style="color:var(--text-mute)">(${escHtml(prec)})</span>` : ''}</span></div>
      ${r.group_name || r.to_call ? `<div class="popup-row"><span class="popup-label">To</span><span class="popup-value">${escHtml(r.group_name || r.to_call)}</span></div>` : ''}
      ${r.band ? `<div class="popup-row"><span class="popup-label">Band</span><span class="popup-value">${escHtml(r.band)}</span></div>` : ''}
      ${fieldRows}
      <div style="margin-top:6px;color:var(--text-mute);max-width:280px;white-space:normal;word-break:break-word;">${escHtml(r.raw_text || '')}</div>`;
    L.marker([r.lat, r.lon], { icon, zIndexOffset: 500 }).bindPopup(popup).addTo(reportLayer);
    if (showLabels) {
      const label = L.divIcon({
        className: '',
        html: `<div class="rpt-label" style="color:${color};opacity:${opacity}">${escHtml(r.report_type)}${r.from_call ? ' · ' + escHtml(r.from_call) : ''}</div>`,
        iconSize: [160, 14], iconAnchor: [0, 7],
      });
      L.marker([r.lat, r.lon], { icon: label, interactive: false }).addTo(reportLayer);
    }
  });
  updateMapReportsBtn();
}

map.on('zoomend', drawMapReports);

function fitAllStations() {
  const points = [];
  if (_myCall && _myGrid) {
    const ll = gridToLatLon(_myGrid);
    if (ll) points.push(ll);
  }
  _allStations.forEach(s => {
    if (s.best_grid) {
      const ll = gridToLatLon(s.best_grid);
      if (ll) points.push(ll);
    }
  });
  if (_showMesh) meshPlaced().forEach(n => points.push([n.lat, n.lon]));
  if (_showSdr) sdrPlaced().forEach(x => points.push(x.ll));
  if (points.length === 0) return;
  if (points.length === 1) { map.setView(points[0], 8); return; }
  map.fitBounds(L.latLngBounds(points), { padding: [40, 40], maxZoom: 10 });
}
