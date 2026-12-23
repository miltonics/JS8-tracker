// 12-mesh.js: Meshtastic in (receive only): settings, map layer, Traffic > Mesh tab.
// Classic script: shares globals with the other files, loaded in number order.
// Mesh stations are not JS8 stations: own layer, own shape (hexagon), own list.

const MESH_COLOR = '#ff7ac8';
const MESH_SHOW_KEY = 'js8t_map_mesh';
const MESH_SEEN_KEY = 'js8t_mesh_seen';
const POLL_MESH_MS = 8000;
let _mesh = null;                    // last /api/mesh answer
let _showMesh = localStorage.getItem(MESH_SHOW_KEY) !== '0';
let _meshBtn = null;
let _meshDrawn = '';                 // what the layer shows now, to leave open popups alone

const meshLayer = L.layerGroup().addTo(map);

const MeshControl = L.Control.extend({
  options: { position: 'topleft' },
  onAdd: function() {
    const btn = L.DomUtil.create('a', 'leaflet-bar leaflet-control map-reports-btn map-mesh-btn');
    btn.innerHTML = '&#11041;';
    btn.href = '#';
    btn.style.display = 'none';
    _meshBtn = btn;
    L.DomEvent.on(btn, 'click', L.DomEvent.stop);
    L.DomEvent.on(btn, 'click', toggleMeshLayer);
    return btn;
  }
});
new MeshControl().addTo(map);

function toggleMeshLayer() {
  _showMesh = !_showMesh;
  try { localStorage.setItem(MESH_SHOW_KEY, _showMesh ? '1' : '0'); } catch (e) {}
  drawMesh();
}

function meshName(n) { return n.long_name || n.short_name || n.node_id; }

function meshPlaced() { return _mesh ? _mesh.nodes.filter(n => n.lat != null && n.lon != null) : []; }

function meshHops(x) {
  if (x.via_mqtt) return 'over the internet (MQTT)';
  if (x.hops == null) return '';
  return x.hops === 0 ? 'heard directly' : `${x.hops} hop${x.hops === 1 ? '' : 's'} away`;
}

function _meshPrecision(n) {
  if (!n.precision_m) return '';
  return n.precision_m >= 1000 ? `within about ${(n.precision_m / 1000).toFixed(1)} km` : `within about ${n.precision_m} m`;
}

function _meshNodePopup(n) {
  const row = (label, value) => value
    ? `<div class="popup-row"><span class="popup-label">${label}</span><span class="popup-value">${escHtml(value)}</span></div>` : '';
  const last = _mesh.messages.find(m => m.from_id === n.node_id && !m.is_reaction);
  return `<div class="popup-call" style="color:${MESH_COLOR}">${escHtml(meshName(n))}${n.is_self ? ' (your board)' : ''}</div>
    ${row('Network', 'Meshtastic')}
    ${row('Heard', n.last_heard_at ? fmtAge(n.last_heard_at) : 'not yet')}
    ${row('Position', [n.position_at ? fmtAge(n.position_at) : 'age unknown', _meshPrecision(n)].filter(Boolean).join(', '))}
    ${row('Path', n.is_self ? '' : meshHops(n))}
    ${row('ID', n.node_id)}
    ${last ? `<div class="mesh-popup-text">“${escHtml(last.text)}” <span class="tac-meta">${escHtml(fmtAge(last.timestamp))}</span></div>` : ''}`;
}

function drawMesh() {
  const on = !!(_mesh && _mesh.status.enabled);
  const any = on || meshPlaced().length > 0;
  if (_meshBtn) {
    _meshBtn.style.display = any ? 'block' : 'none';
    _meshBtn.classList.toggle('active', _showMesh);
    _meshBtn.title = _showMesh ? `Meshtastic stations: ON (${meshPlaced().length} with a position). Click to hide.`
                               : 'Meshtastic stations: OFF. Click to show.';
  }
  // Only the latest position is kept, so there is nothing true to draw in replay
  const nodes = _showMesh && !_replayNow ? meshPlaced() : [];
  const labels = map.getZoom() >= 6;
  // Blurred positions snap to the same point: one hexagon with a count
  const spots = new Map();
  nodes.forEach(n => {
    const k = `${n.lat.toFixed(5)},${n.lon.toFixed(5)}`;
    if (!spots.has(k)) spots.set(k, []);
    spots.get(k).push(n);
  });
  const texts = _mesh ? _mesh.messages.map(m => m.id).join() : '';
  const sig = JSON.stringify([labels, nodes, texts, nodes.map(n => ageClass(n.last_heard_at))]);
  if (sig === _meshDrawn) return;
  let open = false;
  meshLayer.eachLayer(l => { if (l.isPopupOpen && l.isPopupOpen()) open = true; });
  if (open && nodes.length) return;            // being read: redraw on a later poll
  _meshDrawn = sig;
  meshLayer.clearLayers();
  spots.forEach(list => {
    const n = list[0];                         // newest heard first, as the server sorts
    const opacity = { current: 1, recent: 0.75, stale: 0.45 }[ageClass(n.last_heard_at)];
    const count = list.length > 1 ? `<text x="11" y="15" text-anchor="middle" font-size="11" font-weight="700" fill="#0a0c0f">${list.length}</text>` : '';
    const icon = L.divIcon({ className: 'mesh-mark', iconSize: [22, 22], iconAnchor: [11, 11],
      html: `<svg width="22" height="22" viewBox="0 0 22 22" style="opacity:${opacity}"><polygon points="11,2 19,6.5 19,15.5 11,20 3,15.5 3,6.5" fill="${MESH_COLOR}" stroke="#fff" stroke-width="1.5"/>${count}</svg>` });
    L.marker([n.lat, n.lon], { icon, zIndexOffset: 400, title: list.map(meshName).join(', ') })
      .bindPopup(list.map(_meshNodePopup).join('<hr class="mesh-hr">'), { maxHeight: 280 }).addTo(meshLayer);
    if (labels) {
      const names = list.length > 1 ? `${n.short_name || meshName(n)} +${list.length - 1}` : meshName(n);
      L.marker([n.lat, n.lon], { interactive: false, icon: L.divIcon({ className: '', iconSize: [160, 14], iconAnchor: [0, 7],
        html: `<div class="rpt-label" style="color:${MESH_COLOR};opacity:${opacity};margin-left:14px;">${escHtml(names)}</div>` }) }).addTo(meshLayer);
    }
  });
}
map.on('zoomend', drawMesh);

// ── Traffic > Mesh tab ────────────────────────────────────
function _meshStateText(st) {
  if (!st.enabled) return 'Off. Switch it on in ⚙ Settings > Meshtastic in.';
  if (st.state === 'connected') return `Connected, receive only${st.last_packet_at ? ' · last packet ' + fmtAge(st.last_packet_at) : ''}`;
  if (st.state === 'waiting') return st.detail || 'Not connected';
  return 'Connecting…';
}

function renderMeshTab() {
  if (!_mesh) return;
  const st = _mesh.status;
  const stateEl = document.getElementById('mesh-state');
  stateEl.textContent = _meshStateText(st);
  stateEl.style.color = st.enabled && st.state === 'waiting' ? 'var(--amber)' : '';
  const msgs = _mesh.messages.map(m => `<div class="held-card">
      <div class="held-top"><span class="mesh-from">${escHtml(m.from_name)}</span>
        <span class="tac-meta">${m.to_name ? '→ ' + escHtml(m.to_name) : escHtml(m.channel_name || 'channel ' + m.channel)}</span>
        <span class="tac-meta" style="margin-left:auto;" title="${escHtml(m.timestamp)}">${escHtml(fmtAge(m.timestamp))}</span></div>
      <div class="held-body">${m.is_reaction ? '<span class="tac-meta">reacted</span> ' : ''}${escHtml(m.text)}</div>
      ${meshHops(m) ? `<div class="held-steps">${escHtml(meshHops(m))}</div>` : ''}</div>`).join('');
  const nodes = _mesh.nodes.map(n => {
    const place = n.lat != null;
    return `<div class="mesh-node ${place ? 'placed' : ''}" ${place ? `onclick="map.setView([${Number(n.lat)}, ${Number(n.lon)}], Math.max(map.getZoom(), 11))" title="Show on the map"` : ''}>
      <span class="mesh-from">${escHtml(meshName(n))}</span>${n.is_self ? '<span class="tac-meta">your board</span>' : ''}
      <span class="tac-meta">${escHtml([place ? '' : 'no position', n.is_self ? '' : meshHops(n)].filter(Boolean).join(' · '))}</span>
      <span class="tac-meta" style="margin-left:auto;">${n.last_heard_at ? escHtml(fmtAge(n.last_heard_at)) : ''}</span></div>`;
  }).join('');
  document.getElementById('mesh-messages').innerHTML = msgs || '<div class="empty-state">No mesh messages in this time window</div>';
  document.getElementById('mesh-nodes').innerHTML = nodes || '<div class="empty-state">No mesh stations in this time window</div>';
}

function _meshBadge() {
  const newest = _mesh.messages.length ? _mesh.messages[0].timestamp : '';
  let seen = localStorage.getItem(MESH_SEEN_KEY) || '';
  if (newest > seen && tacShowing('mesh') && !document.hidden) {
    seen = newest;
    try { localStorage.setItem(MESH_SEEN_KEY, seen); } catch (e) {}
  }
  const n = _mesh.messages.filter(m => m.timestamp > seen).length;
  const b = document.getElementById('mesh-badge');
  b.textContent = n;
  b.classList.toggle('hidden', !n);
}

async function fetchMesh() {
  try {
    const r = await fetch(`${API}/api/mesh?minutes=${activeWindowMin || 360}`);
    if (!r.ok) return;
    _mesh = await r.json();
  } catch (e) { return; }
  drawMesh();
  renderMeshTab();
  _meshBadge();
  _meshSettingsMsg();
}

// ── Settings > Meshtastic in ──────────────────────────────
function _meshSettingsMsg(err) {
  const msg = document.getElementById('mesh-msg');
  if (err) { msg.style.color = 'var(--red)'; msg.textContent = err; return; }
  const st = _mesh.status;
  msg.style.color = st.state === 'connected' ? 'var(--green)' : st.enabled && st.state === 'waiting' ? 'var(--amber)' : 'var(--text-mute)';
  msg.textContent = st.enabled ? _meshStateText(st) : 'Off';
}

async function loadMeshSettings() {
  await fetchMesh();
  if (!_mesh) return;
  let ports = [];
  try { ports = (await (await fetch(`${API}/api/mesh/ports`)).json()).ports; } catch (e) {}
  const cur = _mesh.status.port;
  if (cur !== 'auto' && !ports.some(p => p.port === cur)) ports.push({ port: cur, device: cur, name: 'not plugged in', likely: true });
  document.getElementById('mesh-port').innerHTML = '<option value="auto">Find the board by itself</option>' + ports.map(p =>
    `<option value="${escHtml(p.port)}">${escHtml(p.name)} (${escHtml(p.device)})${p.likely ? '' : ' · may be a radio, not a board'}</option>`).join('');
  document.getElementById('mesh-port').value = cur;
  document.getElementById('mesh-enabled').checked = _mesh.status.enabled;
}

async function saveMesh() {
  const body = { enabled: document.getElementById('mesh-enabled').checked, port: document.getElementById('mesh-port').value };
  try {
    const r = await fetch(`${API}/api/mesh`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { _meshSettingsMsg(typeof j.detail === 'string' ? j.detail : 'Could not save'); return; }
  } catch (e) { _meshSettingsMsg('Could not reach the tracker'); return; }
  setTimeout(fetchMesh, 500);
}

fetchMesh();
setInterval(() => { if (_replayNow) drawMesh(); else fetchMesh(); }, POLL_MESH_MS);
