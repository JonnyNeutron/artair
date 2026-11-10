/* Artair client. Vanilla, so it keeps working on whatever laptop is in the bag. */

const $ = (s) => document.querySelector(s);
const QUALITY = ['strong', 'fair', 'marginal', 'stale', 'lost'];

let state = null;
let sel = null;          // {type:'node'|'link', ...}
let layer = 'street';
let theme = 'slate';
let markers = new Map();
let edges = [];
let tileLayer = null;
let followMap = true;

const map = L.map('map', { zoomControl: true, attributionControl: true })
  .setView([30.50, -98.80], 11);
map.on('dragstart zoomstart', () => { followMap = false; });

function setLayer(name) {
  layer = name;
  if (tileLayer) map.removeLayer(tileLayer);
  tileLayer = L.tileLayer('/tiles/' + name + '/{z}/{x}/{y}.png', {
    maxZoom: name === 'topo' ? 16 : 19,
    attribution: mapCredit(name)
  }).addTo(map);
  $('#layer span').textContent = name === 'topo' ? 'Street' : 'Topo';
  const el = document.getElementById('map');
  el.classList.toggle('layer-street', name === 'street');
  el.classList.toggle('layer-topo', name === 'topo');
}
/* The credit line belongs to whoever is drawing the map: an .mbtiles file
   when one is loaded, otherwise the provider behind this layer. */
function mapCredit(name) {
  const t = state && state.tiles;
  if (!t) return '';
  if (t.mbtiles) return t.mbtiles.attribution || t.mbtiles.label || '';
  const spec = t.layers && t.layers[name];
  return (spec && (spec.attribution || spec.label)) || '';
}
function syncCredit() {
  if (!tileLayer) return;
  const want = mapCredit(layer);
  const have = tileLayer.options.attribution || '';
  if (want === have) return;
  if (have) map.attributionControl.removeAttribution(have);
  tileLayer.options.attribution = want;
  if (want) map.attributionControl.addAttribution(want);
}
setLayer('street');

/* --- helpers --------------------------------------------------------- */

const cssVar = (n) => getComputedStyle(document.body).getPropertyValue(n).trim();
const colorFor = (h) => cssVar('--' + (h === 'stale' || h === 'lost' ? 'dead' : h));
/* Reach: one colour scale for "can I get a message there right now". */
const REACH_WORD = { likely: 'Likely', probable: 'Probable', doubtful: 'Doubtful',
  unlikely: 'Unlikely', unknown: 'No current data' };
function reachOf(num) {
  const r = state && state.reach && state.reach[String(num)];
  return r || { p: null, bucket: 'unknown', basis: '', why: '' };
}
const reachColor = (b) => cssVar('--r-' + (b || 'unknown'));
function linkReach(l) {
  const lr = (state && state.link_reach) || {};
  return lr[l.a + ',' + l.b] || lr[l.b + ',' + l.a] || 'unknown';
}
function pct(r) { return r.p == null ? '' : Math.round(r.p * 100) + '%'; }

function nodeName(n) {
  if (!n) return 'unknown';
  return n.long_name || n.short_name || n.node_id || ('!' + (n.num >>> 0).toString(16));
}
function shortName(n) {
  return (n.short_name || nodeName(n).slice(0, 4)).toUpperCase().slice(0, 4);
}
const NET_LABEL = { meshtastic: 'Meshtastic', meshcore: 'MeshCore', reticulum: 'Reticulum', tak: 'TAK' };
function netOf(n) { return (n && n.network) || 'meshtastic'; }
function netTag(n) { return '<span class="net-tag">' + esc(NET_LABEL[netOf(n)] || netOf(n)) + '</span>'; }
/* Four bars from SNR. HF decodes far lower than LoRa, so it has its own
   scale. Colour follows the reach scale. */
function sigBars(snr, hf) {
  if (snr == null) return '';
  const t = hf ? [-6, -12, -18] : [8, 4, 0];
  const lvl = snr >= t[0] ? 4 : snr >= t[1] ? 3 : snr >= t[2] ? 2 : 1;
  const q = lvl >= 3 ? 'likely' : lvl === 2 ? 'probable' : 'doubtful';
  return '<span class="sig l' + lvl + ' q-' + q + '" title="' + snr + ' dB SNR"><i></i><i></i><i></i><i></i></span>';
}
function isMine(num) { return !!state && (state.roots || [state.root]).includes(num); }

function ago(sec) {
  if (sec === null || sec === undefined) return 'never';
  if (sec < 60) return sec + 's ago';
  if (sec < 3600) return Math.round(sec / 60) + 'm ago';
  if (sec < 86400) return Math.round(sec / 3600) + 'h ago';
  return Math.round(sec / 86400) + 'd ago';
}
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"]/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

/* --- headline: the one sentence worth reading ------------------------ */

function headline(s) {
  const a = s.analysis;
  const mesh = s.nodes.filter((n) => netOf(n) !== 'js8' && !isMine(n.num));
  if (!mesh.length) {
    return 'Waiting for the first node. Plug in a radio, or press <b>?</b> below for how.';
  }
  const risk = a.single_points_of_failure[0];
  if (risk) {
    return '<span class="risk">' + esc(risk.name) + ' carries the only path to ' +
      risk.isolates.map((i) => esc(i.name)).join(', ') + '.</span>';
  }
  const last = mesh.reduce((x, n) => (n.last_heard || 0) > (x.last_heard || 0) ? n : x, mesh[0]);
  const age = s.now - (last.last_heard || 0);
  if (age > 3600) {
    return 'Nothing heard in ' + ago(age).replace(' ago', '') +
      '. The last node was <b>' + esc(nodeName(last)) + '</b>.';
  }
  const deg = a.counts.degraded_links;
  return 'Last heard <b>' + esc(nodeName(last)) + '</b> ' + ago(age) + '.' +
    (deg ? ' ' + deg + ' link' + (deg === 1 ? ' is' : 's are') + ' degrading.' : ' No single point of failure.');
}

function renderHud(s) {
  const c = s.analysis.counts;
  const risks = s.analysis.single_points_of_failure.length;
  const tile = (v, k, cls) => '<div class="tile ' + (v ? cls || '' : 'zero') + '">' +
    '<span class="v">' + v + '</span><span class="k">' + k + '</span></div>';
  const html = tile(c.reachable, 'Heard', 'up') + tile(c.unreachable, 'Quiet') +
    tile(c.live_links, 'Links') + tile(risks, 'At risk', 'risk');
  if ($('#hud').dataset.html !== html) { $('#hud').innerHTML = html; $('#hud').dataset.html = html; }
}

/* --- panes ----------------------------------------------------------- */

function renderSources(s) {
  // Name, then what it is only when that adds something; a port that is
  // down always says why, with the whole reason on hover.
  $('#sources').innerHTML = s.sources.map((src) => {
    const extra = src.status === 'up' ? (src.spec !== src.name ? src.spec : '')
      : (src.error || src.status);
    const net = src.network || (src.family === 'rf' ? 'rf' : src.family);
    return '<span class="chip net-' + esc(net) + '"><i class="dot ' + esc(src.status) + '"></i>' +
      esc(src.name) + (extra ? '<span class="why" style="color:var(--muted)" title="' +
      esc(extra) + '">' + esc(extra) + '</span>' : '') + '</span>';
  }).join('');
}

/* Only label networks when more than one is attached; with a single
   Meshtastic node the tag would just be noise. JS8 stations live in their
   own group, so they do not count. */
function multiNet(s) {
  return new Set(s.nodes.filter((n) => netOf(n) !== 'js8').map(netOf)).size > 1;
}

const NET_LABEL_ALL = Object.assign(NET_LABEL, { js8: 'JS8' });
const folded = { hf: false, others: false };
const USE_F = (navigator.language || 'en-US') === 'en-US';

function nodeRow(s, n) {
  const h = s.analysis.hops[String(n.num)];
  // Meshtastic reports 101 for a node running on external power
  const powered = n.battery != null && n.battery > 100;
  const batt = n.battery == null ? '' : powered ? 'powered' : n.battery + '%';
  const sel_ = sel && sel.type === 'node' && sel.num === n.num ? ' sel' : '';
  const hf = netOf(n) === 'js8';
  const where = hf ? (n.hw || 'JS8').replace(/^JS8 ?/, '') || 'HF'
    : netOf(n) === 'tak' ? 'on TAK'
      : h === undefined ? 'no path known' : h === 0 ? 'local' : h + ' hop' + (h === 1 ? '' : 's');
  const r = isMine(n.num) ? { bucket: 'likely', p: null } : reachOf(n.num);
  return '<div class="row r-' + r.bucket + sel_ + '" data-node="' + n.num + '">' +
    '<div class="title">' + esc(nodeName(n)) + (isMine(n.num) ? '<span class="mine">this laptop</span>' : '') +
      '</div>' +
    '<div class="stat">' + sigBars(n.snr, hf) +
      (isMine(n.num) ? '' : '<span class="pct" title="' + esc(REACH_WORD[r.bucket]) +
        ' to get a message there">' + (pct(r) || '&ndash;') + '</span>') + '</div>' +
    '<div class="meta">' + esc(where) + ' &middot; ' + ago(s.now - (n.last_heard || 0)) + '</div>' +
    '<div class="stat">' + esc(batt) + '</div>' +
    (n.battery == null || powered ? '' :
      '<div class="bar"><i style="width:' + n.battery +
      '%;background:var(' + (n.battery < 25 ? '--alarm' :
        n.battery < 50 ? '--r-doubtful' : '--muted') + ')"></i></div>') +
    '</div>';
}

function group(id, title, note, open, cls) {
  return '<button class="group' + (cls ? ' ' + cls : '') + '" data-group="' + id + '">' +
    esc(title) + '<span>' + esc(note) + '</span><i>' + (open ? '▾' : '▸') + '</i></button>';
}

/* --- sensors ----------------------------------------------------------- */

function tempOf(d) {
  if (d.temperature_F != null) return USE_F ? d.temperature_F : (d.temperature_F - 32) * 5 / 9;
  if (d.temperature_C != null) return USE_F ? d.temperature_C * 9 / 5 + 32 : d.temperature_C;
  return null;
}
function sensorName(x) { return x.label || x.model + (x.sid ? ' ' + x.sid : ''); }
function sensorReading(d) {
  const bits = [];
  const t = tempOf(d);
  if (t != null) bits.push(t.toFixed(1) + (USE_F ? '°F' : '°C'));
  if (d.humidity != null) bits.push(Math.round(d.humidity) + '%');
  if (d.moisture != null) bits.push('soil ' + Math.round(d.moisture) + '%');
  const w = d.wind_avg_km_h != null ? d.wind_avg_km_h : d.wind_avg_m_s != null ? d.wind_avg_m_s * 3.6 : null;
  if (w != null) bits.push(USE_F ? Math.round(w / 1.609) + ' mph' : Math.round(w) + ' km/h');
  if (d.pressure_kPa != null && !bits.length) bits.push(Math.round(d.pressure_kPa) + ' kPa');
  return bits.slice(0, 2).join(' · ');
}

function sensorRow(s, x, pinned) {
  const sel_ = sel && sel.type === 'sensor' && sel.key === x.key ? ' sel' : '';
  const low = x.data && x.data.battery_ok === 0;
  return '<div class="row' + sel_ + '" data-sensor="' + esc(x.key) + '">' +
    '<div class="title">' + esc(sensorName(x)) + '</div>' +
    '<div class="stat">' + esc(sensorReading(x.data || {})) + '</div>' +
    '<div class="meta">' + ago(s.now - (x.last_heard || 0)) +
      (low ? ' &middot; <span class="lowbatt">battery low</span>' : '') + '</div>' +
    '<div class="stat">' + (pinned ? '' : '<button class="pin" data-pin="' + esc(x.key) + '">Pin</button>') + '</div>' +
    '</div>';
}

function renderNodes(s) {
  const mesh = s.nodes.filter((n) => netOf(n) !== 'js8');
  // Stable order for the folded groups, so rows do not jump about under
  // the pointer every refresh. Recency is in each row's own text.
  const hf = s.nodes.filter((n) => netOf(n) === 'js8' && !isMine(n.num))
    .sort((a, b) => nodeName(a).localeCompare(nodeName(b)));
  const sensors = (s.sensors || []).slice()
    .sort((a, b) => sensorName(a).localeCompare(sensorName(b)));
  const mine = sensors.filter((x) => x.pinned);
  const others = sensors.filter((x) => !x.pinned);
  const out = [];

  out.push(s.analysis.single_points_of_failure.map((r) =>
    '<div class="risk-box"><b>' + esc(r.name) + '</b> is the only path to ' +
    r.isolates.map((i) => esc(i.name)).join(', ') +
    '. Losing it isolates ' + r.isolates.length + ' node' +
    (r.isolates.length === 1 ? '' : 's') + '.</div>').join(''));
  out.push(mesh.map((n) => nodeRow(s, n)).join(''));

  if (hf.length) {
    const recent = hf.filter((n) => s.now - (n.last_heard || 0) < 3600).length;
    out.push(group('hf', 'HF stations', hf.length + ' heard, ' + recent + ' in the last hour', folded.hf));
    if (folded.hf) out.push(hf.map((n) => nodeRow(s, n)).join(''));
  }
  if (sensors.length) {
    out.push(group('sensors', 'Sensors', mine.length ? mine.length + ' yours' : 'none pinned yet', true));
    out.push(mine.map((x) => sensorRow(s, x, true)).join(''));
    if (others.length) {
      out.push(group('others', others.length + ' others nearby', 'neighbours and passers-by', folded.others, 'sub'));
      if (folded.others) out.push(others.map((x) => sensorRow(s, x, false)).join(''));
    }
  }
  const body = out.join('');
  $('#nodes').innerHTML = (mesh.length || hf.length || sensors.length) ? body :
    '<p class="empty">Nothing heard yet. Nodes appear here the first time they ' +
    'transmit anything, including telemetry. Press <b>?</b> at the bottom for ' +
    'how to connect your gear.</p>';
}

function renderLinks(s) {
  const by = {};
  s.nodes.forEach((n) => { by[n.num] = n; });
  const ls = s.analysis.links.slice().sort((a, b) => a.age - b.age);
  $('#links').innerHTML = ls.map((l) => {
    const sel_ = sel && sel.type === 'link' && sel.a === l.a && sel.b === l.b ? ' sel' : '';
    const b = linkReach(l);
    return '<div class="row r-' + b + sel_ + '" data-link="' + l.a + ',' + l.b + '">' +
      '<div class="title">' + esc(nodeName(by[l.a])) + ' to ' + esc(nodeName(by[l.b])) + '</div>' +
      '<div class="stat" style="color:var(--c)">' + esc(REACH_WORD[b].toLowerCase()) + '</div>' +
      '<div class="meta">' + l.packets + ' packets &middot; ' + ago(l.age) + '</div>' +
      '<div class="stat">' + (l.ewma_snr == null ? '' : l.ewma_snr + ' dB') + '</div>' +
      '</div>';
  }).join('') || '<p class="empty">No links measured yet. Artair records a link when ' +
    'it sees an unrelayed packet, a neighbour report, or a traceroute.</p>';
}

/* Broadcast is a destination like any other, so the same compose box
   handles the channel and every direct conversation. */
const BROADCAST = 4294967295;
/* chatPeer is 'bc:<port name>' for a channel or a node number as a string.
   Each network keeps its own channel: there is no "everyone everywhere",
   because that would be a bridge. */
let chatPeer = '';

function broadcastPorts() {
  return (state ? state.sources : []).filter((x) =>
    x.family === 'mesh' && x.can_broadcast);
}

function renderPeerList() {
  const sel = $('#chat-peer');
  if (document.activeElement === sel) return;   // do not yank it mid-choice
  const s = state;
  const nodes = (s ? s.nodes : []).filter((n) => !isMine(n.num) &&
    // HF stations come and go; only offer ones heard in the last six hours
    (netOf(n) !== 'js8' || s.now - (n.last_heard || 0) < 21600 || String(n.num) === chatPeer));
  const bc = broadcastPorts();
  if (!chatPeer) chatPeer = bc.length ? 'bc:' + bc[0].name : (nodes[0] ? String(nodes[0].num) : '');
  const nets = [];
  nodes.forEach((n) => { if (!nets.includes(netOf(n))) nets.push(netOf(n)); });
  const grouped = nets.length > 1 || bc.length > 1;
  const chan = bc.map((p) =>
    '<option value="bc:' + esc(p.name) + '">Everyone on ' + esc(p.channel || 'the channel') +
    (grouped ? ' · ' + esc(NET_LABEL_ALL[p.network] || p.name) : '') + '</option>').join('');
  const people = (net) => nodes.filter((n) => netOf(n) === net).map((n) =>
    '<option value="' + n.num + '">' + esc(nodeName(n)) + '</option>').join('');
  const want = grouped
    ? (chan ? '<optgroup label="Channels">' + chan + '</optgroup>' : '') +
      nets.map((net) => '<optgroup label="' + esc(NET_LABEL_ALL[net] || net) + '">' +
        people(net) + '</optgroup>').join('')
    : chan + people(nets[0]);
  if (sel.dataset.want !== want) { sel.innerHTML = want; sel.dataset.want = want; }
  sel.value = chatPeer;
}

function deliveryTag(m) {
  if (!m.outgoing || m.dst === BROADCAST) return '';
  if (m.ack === 1) {
    const h = m.hops == null ? '' : ' \u00b7 ' + m.hops + ' hop' + (m.hops === 1 ? '' : 's');
    return '<span class="state acked">delivered' + h + '</span>';
  }
  if (m.ack === 2) return '<span class="state failed">' + esc(m.ack_err || 'not delivered') + '</span>';
  if (m.ack === 3) return '<span class="state sent" title="' + esc(m.ack_err || '') + '">sent</span>';
  return '<span class="state pending">sending</span>';
}

async function renderMessages() {
  renderPeerList();
  if (!chatPeer) {
    $('#msg-list').innerHTML = '<p class="empty">No mesh port is attached.</p>';
    return;
  }
  const dm = !chatPeer.startsWith('bc:');
  const port = dm ? null : chatPeer.slice(3);
  const url = dm ? '/api/thread?peer=' + chatPeer + '&limit=200'
    : '/api/messages?limit=200&source=' + encodeURIComponent(port);
  let msgs = await (await fetch(url)).json();
  if (!dm) msgs = msgs.filter((m) => m.dst === BROADCAST);
  const by = {};
  (state ? state.nodes : []).forEach((n) => { by[n.num] = n; });

  const peerNet = dm ? netOf(by[Number(chatPeer)]) : null;
  const portNet = !dm && ((state.sources.find((x) => x.name === port) || {}).network);
  $('#chat-note').textContent = !dm
    ? (portNet === 'js8' ? 'over HF, anyone on frequency can read this'
      : portNet === 'tak' ? 'TAK All Chat Rooms, everyone on the TAK network sees this'
        : 'anyone in range can read this')
    : peerNet === 'js8' ? 'direct over HF, no delivery receipt'
      : peerNet === 'tak' ? 'direct GeoChat, no delivery receipt'
      : peerNet === 'reticulum' ? 'direct, encrypted, receipt requested'
        : peerNet === 'meshcore' ? 'direct, encrypted, acknowledged'
          : 'direct, acknowledged';
  $('#msg-text').placeholder = dm
    ? 'Message ' + nodeName(by[Number(chatPeer)]) : 'Message the channel';

  const list = $('#msg-list');
  const atBottom = list.scrollTop + list.clientHeight >= list.scrollHeight - 30;
  list.innerHTML = msgs.map((m) => {
    const t = new Date(m.ts * 1000).toTimeString().slice(0, 5);
    return '<div class="msg' + (m.outgoing ? ' mine' : '') +
      (m.dst !== BROADCAST ? ' dm' : '') + '">' +
      '<div class="who"><time>' + t + '</time> ' +
      esc(m.outgoing ? 'you' : (by[m.src] ? nodeName(by[m.src]) : (m.sender || 'unknown'))) + ' ' +
      deliveryTag(m) + '</div>' +
      '<div class="body">' + esc(m.body) + '</div></div>';
  }).join('') || '<p class="empty">' + (dm
    ? 'Nothing exchanged with this node yet. A direct message asks the mesh '
      + 'for an acknowledgement, so you will see whether it arrived.'
    : 'No channel traffic yet.') + '</p>';
  if (atBottom) list.scrollTop = list.scrollHeight;
}

/* --- APRS ------------------------------------------------------------ */

let aprsView = 'stations';

async function renderAprs() {
  const rf = (state ? state.sources : []).filter((s) => s.family === 'rf');
  const box = $('#aprs-body');
  if (!rf.length) {
    box.innerHTML = '<p class="empty">No radio port is attached. Add one with '
      + '<code>--source kiss-tcp:127.0.0.1:8001,call=YOURCALL</code> for a TNC, '
      + 'or <code>--source demo-rf</code> to see what this looks like with '
      + 'traffic in it.</p>';
    return;
  }
  const noCall = rf.filter((s) => !s.callsign);
  const warn = noCall.length
    ? '<div class="warn-box">' + esc(noCall.map((s) => s.name).join(', ')) +
      ' has no callsign, so Artair will receive but will not transmit. '
      + 'Start it with <code>--callsign YOURCALL</code>.</div>'
    : '';

  if (aprsView === 'stations') {
    const rows = (state.stations || []).map((st) => {
      const sel_ = sel && sel.type === 'station' && sel.call === st.call ? ' sel' : '';
      const moving = st.speed ? st.speed.toFixed(0) + ' mph' : '';
      return '<div class="row' + sel_ + '" data-station="' + esc(st.call) + '">' +
        '<div class="title">' + esc(st.call) + '</div>' +
        '<div class="stat">' + esc(moving) + '</div>' +
        '<div class="meta">' + esc(st.comment || st.status || '') + '</div>' +
        '<div class="stat">' + ago(state.now - (st.last_heard || 0)) + '</div>' +
        '</div>';
    }).join('');
    box.innerHTML = warn + (rows || '<p class="empty">Nothing heard on RF yet. '
      + 'Stations appear the first time they beacon.</p>');
    return;
  }

  const msgs = await (await fetch('/api/aprs/messages?limit=200')).json();
  box.innerHTML = warn + (msgs.map((m) => {
    const t = new Date(m.ts * 1000).toTimeString().slice(0, 5);
    const tag = m.outgoing
      ? (m.ack ? '<span class="state acked">acked</span>'
        : '<span class="state pending">no ack yet</span>') : '';
    return '<div class="msg' + (m.outgoing ? ' mine' : '') + '">' +
      '<div class="who"><time>' + t + '</time> ' + esc(m.src_call) +
      ' to ' + esc(m.dst_call) + ' ' + tag + '</div>' +
      '<div class="body">' + esc(m.body) + '</div></div>';
  }).join('') || '<p class="empty">No APRS messages yet.</p>');
}

/* --- radio ------------------------------------------------------------ */

function fmtHz(hz) {
  return (hz / 1e6).toFixed(4) + ' MHz';
}

async function renderRadio() {
  const box = $('#radio-body');
  if (!state || !state.has_radio) {
    box.innerHTML = '<p class="empty">No radio is connected. A uSDX or any '
      + 'rig that speaks Kenwood CAT attaches with '
      + '<code>--source usdx:/dev/ttyUSB0@38400</code>. If another program '
      + 'already owns the serial port, run hamlib\'s <code>rigctld</code> '
      + 'and use <code>--source rigctl:127.0.0.1:4532</code> so they can '
      + 'share it.</p>';
    return;
  }
  let d;
  try { d = await (await fetch('/api/radio')).json(); } catch (e) { return; }
  if (d.error) { box.innerHTML = '<p class="empty">' + esc(d.error) + '</p>'; return; }
  const r = d.radio;
  const warn = r.warning
    ? '<div class="warn-box">' + esc(r.warning) + '</div>' : '';
  const presets = d.presets.map((p) =>
    '<div class="row" data-preset="' + p.hz + '|' + esc(p.mode) + '">' +
    '<div class="title">' + esc(p.name) + '</div>' +
    '<div class="stat">' + esc(p.mode) + '</div>' +
    '<div class="meta">' + fmtHz(p.hz) + (p.note ? ' \u00b7 ' + esc(p.note) : '') +
    '</div></div>').join('');

  box.innerHTML = warn +
    '<div class="radio-head">' +
    '<div class="dial">' + fmtHz(r.freq) + '</div>' +
    '<div class="dial-sub">' + esc(r.mode || '?') +
      (r.band ? ' \u00b7 ' + esc(r.band) : '') +
      ' \u00b7 VFO ' + esc(r.vfo || 'A') +
      (r.tx ? ' \u00b7 <b class="txon">TRANSMITTING</b>' : '') + '</div>' +
    '<div class="radio-btns">' +
      ['LSB', 'USB', 'CW', 'DATA', 'AM', 'FM'].map((m) =>
        '<button class="btn sm' + (r.mode === m ? ' on' : '') +
        '" data-mode="' + m + '">' + m + '</button>').join('') +
    '</div>' +
    '<div class="radio-btns">' +
      '<input id="dial-in" placeholder="14.074" size="9">' +
      '<button class="btn sm" id="dial-go">Tune</button>' +
      '<button class="btn sm' + (r.tx ? ' txon' : '') + '" id="ptt">' +
        (r.tx ? 'Receive' : 'Transmit') + '</button>' +
    '</div></div>' + presets;
}

async function radioPost(what, body) {
  const res = await fetch('/api/radio/' + what, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body)
  });
  const out = await res.json();
  if (out.error) alert(out.error);
  renderRadio();
}

document.addEventListener('click', (e) => {
  const m = e.target.closest('[data-mode]');
  if (m) return radioPost('mode', { mode: m.dataset.mode });
  if (e.target.id === 'ptt') {
    return radioPost('ptt', { on: e.target.textContent.trim() === 'Transmit' });
  }
  if (e.target.id === 'dial-go') {
    const v = parseFloat($('#dial-in').value);
    if (v) return radioPost('tune', { hz: Math.round(v * 1e6) });
  }
  const p = e.target.closest('[data-preset]');
  if (p) {
    const [hz, mode] = p.dataset.preset.split('|');
    return radioPost('tune', { hz: +hz }).then(() =>
      radioPost('mode', { mode }));
  }
});

/* --- packet monitor --------------------------------------------------- */

async function renderPackets() {
  const kind = $('#pkt-filter').value;
  const rows = await (await fetch('/api/packets?limit=300' +
    (kind ? '&kind=' + kind : ''))).json();
  const list = $('#pkt-list');
  const atBottom = list.scrollTop + list.clientHeight >= list.scrollHeight - 30;
  $('#pkt-note').textContent = rows.length + ' frames';
  list.innerHTML = rows.map((p) => {
    const t = new Date(p.ts * 1000).toTimeString().slice(0, 8);
    return '<div class="pkt k-' + esc(p.kind) + (p.outgoing ? ' out' : '') + '">' +
      '<time>' + t + '</time><span class="txt">' +
      (p.outgoing ? '&gt; ' : '') + esc(p.summary) + '</span></div>';
  }).join('') || '<p class="empty">Nothing off the air yet. Every frame the '
    + 'radio hears lands here, decoded or not, which is usually how you find '
    + 'out why something is not decoding.</p>';
  if (atBottom) list.scrollTop = list.scrollHeight;
}

/* --- map ------------------------------------------------------------- */

function renderMap(s) {
  const seen = new Set();
  const pos = {};
  s.nodes.forEach((n) => {
    if (n.lat == null || n.lon == null) return;
    pos[n.num] = [n.lat, n.lon];
    seen.add(n.num);
    const age = s.now - (n.last_heard || 0);
    const r = reachOf(n.num);
    const cls = 'node-pin net-' + netOf(n) + ' r-' + r.bucket + (isMine(n.num) ? ' root' : '') +
      (age > 3600 && !isMine(n.num) ? ' stale' : age < 20 ? ' fresh' : '');
    const html = '<div class="' + cls + '">' + esc(shortName(n)) + '</div>';
    const tip = esc(nodeName(n)) + (isMine(n.num) ? '' : ' &middot; ' +
      (r.p == null ? 'no current data' : pct(r) + ' ' + REACH_WORD[r.bucket].toLowerCase()));
    const icon = L.divIcon({ className: '', html, iconSize: [34, 34] });
    let m = markers.get(n.num);
    if (!m) {
      m = L.marker(pos[n.num], { icon }).addTo(map);
      m.on('click', () => select({ type: 'node', num: n.num }));
      m.bindTooltip(tip, { direction: 'top', offset: [0, -16] });
      m._html = html;
      markers.set(n.num, m);
    } else {
      m.setLatLng(pos[n.num]);
      // Re-setting an unchanged icon restarts its pulse every refresh.
      if (m._html !== html) { m.setIcon(icon); m._html = html; }
      m.setTooltipContent(tip);
    }
  });
  markers.forEach((m, num) => {
    if (!seen.has(num)) { map.removeLayer(m); markers.delete(num); }
  });

  edges.forEach((e) => map.removeLayer(e));
  edges = [];
  s.analysis.links.forEach((l) => {
    if (!pos[l.a] || !pos[l.b]) return;
    const line = L.polyline([pos[l.a], pos[l.b]], {
      color: reachColor(linkReach(l)),
      weight: l.health === 'stale' || l.health === 'lost' ? 1.5
        : Math.min(6, 1.5 + Math.log10(1 + (l.packets || 1)) * 2),
      opacity: l.health === 'lost' ? 0.3 : 0.85,
      dashArray: l.kind === 'direct' ? null : '5,5'
    }).addTo(map);
    line.on('click', () => select({ type: 'link', a: l.a, b: l.b }));
    edges.push(line);
  });
  // HF paths: thin and dotted, they are a propagation picture, not a mesh
  (s.hf_links || []).forEach((l) => {
    if (!pos[l.a] || !pos[l.b] || l.health === 'lost') return;
    edges.push(L.polyline([pos[l.a], pos[l.b]], {
      color: reachColor(linkReach(l)), weight: 1.2, opacity: 0.6, dashArray: '2,6',
      interactive: false
    }).addTo(map));
  });

  // Fit to the things that are actually near you. JS8 stations can be a
  // thousand miles away and their position is only a grid square.
  // Prefer what was heard today; months of history (MQTT especially) can
  // hold nodes from three states away.
  const mesh = s.nodes.filter((n) => pos[n.num] && netOf(n) !== 'js8');
  const today = mesh.filter((n) => s.now - (n.last_heard || 0) < 86400);
  const near = (today.length ? today : mesh).map((n) => pos[n.num]);
  renderStations(s, pos);
  renderAircraft(s);
  Object.keys(pos).forEach((k) => { if (String(k).startsWith('rf:')) near.push(pos[k]); });
  const fit = mainCluster(near.length ? near : Object.values(pos));

  if (followMap && fit.length) {
    map.fitBounds(L.latLngBounds(fit).pad(0.25));
  }
}

/* The points around the middle of the pack, about 250 km either way. A
   handful of far-off nodes should not zoom the map out to a continent. */
function mainCluster(pts) {
  if (pts.length < 3) return pts;
  const mid = (xs) => xs.slice().sort((a, b) => a - b)[Math.floor(xs.length / 2)];
  const lat = mid(pts.map((p) => p[0])), lon = mid(pts.map((p) => p[1]));
  const close = pts.filter((p) => Math.abs(p[0] - lat) < 2.3 &&
    Math.abs(p[1] - lon) < 2.3 / Math.max(0.3, Math.cos(lat * Math.PI / 180)));
  return close.length ? close : pts;
}

/* Aircraft come off an SDR and last only minutes, so they are drawn but
   never fitted to, and they fade rather than accumulate. */
let planeMarkers = new Map();

function renderAircraft(s) {
  const seen = new Set();
  (s.aircraft || []).forEach((a) => {
    seen.add(a.icao);
    const icon = L.divIcon({
      className: '',
      html: '<div class="plane" style="transform:rotate(' +
        (a.track || 0) + 'deg)">\u2708</div>',
      iconSize: [22, 22]
    });
    let m = planeMarkers.get(a.icao);
    if (!m) {
      m = L.marker([a.lat, a.lon], { icon }).addTo(map);
      planeMarkers.set(a.icao, m);
    } else {
      m.setLatLng([a.lat, a.lon]);
      m.setIcon(icon);
    }
    m.bindTooltip((a.call || a.icao) +
      (a.alt ? ' \u00b7 ' + a.alt + ' ft' : '') +
      (a.speed ? ' \u00b7 ' + Math.round(a.speed) + ' kt' : ''));
  });
  planeMarkers.forEach((m, k) => {
    if (!seen.has(k)) { map.removeLayer(m); planeMarkers.delete(k); }
  });
}

/* Stations are drawn as diamonds, deliberately unlike the mesh circles.
   APRS and Meshtastic are different networks on different bands under
   different rules, and a map that blurs them invites you to bridge them. */
let stationMarkers = new Map();

function renderStations(s, pos) {
  const seen = new Set();
  (s.stations || []).forEach((st) => {
    if (st.lat == null || st.lon == null) return;
    seen.add(st.call);
    pos['rf:' + st.call] = [st.lat, st.lon];
    const stale = (s.now - (st.last_heard || 0)) > 3600;
    const icon = L.divIcon({
      className: '',
      html: '<div class="station-pin' + (stale ? ' stale' : '') + '"><span>' +
        esc(st.call.split('-')[0].slice(0, 5)) + '</span></div>',
      iconSize: [30, 30]
    });
    let m = stationMarkers.get(st.call);
    if (!m) {
      m = L.marker([st.lat, st.lon], { icon }).addTo(map);
      m.on('click', () => select({ type: 'station', call: st.call }));
      stationMarkers.set(st.call, m);
    } else {
      m.setLatLng([st.lat, st.lon]);
      m.setIcon(icon);
    }
  });
  stationMarkers.forEach((m, call) => {
    if (!seen.has(call)) { map.removeLayer(m); stationMarkers.delete(call); }
  });
}

function qualityOf(snr) {
  if (snr >= 6) return 'strong';
  if (snr >= 1) return 'fair';
  return 'marginal';
}

/* --- detail ---------------------------------------------------------- */

function select(next) {
  sel = next;
  $('#detail').classList.add('on');
  followMap = false;
  drawDetail();
  if (state) { renderNodes(state); renderLinks(state); }
}

async function drawDetail() {
  if (!sel || !state) return;
  const by = {};
  state.nodes.forEach((n) => { by[n.num] = n; });
  const facts = [];
  let series, label, name, sub, why = '';
  $('#d-actions').innerHTML = '';

  if (sel.type === 'alerts') return drawAlerts();
  if (sel.type === 'sensor') return drawSensor();

  if (sel.type === 'station') {
    const st = (state.stations || []).find((x) => x.call === sel.call);
    if (!st) return;
    name = st.call;
    sub = 'APRS station heard on ' + esc(st.source || 'RF') +
      (st.path ? ' via ' + esc(st.path) : '');
    const add = (k, v) => { if (v !== null && v !== undefined && v !== '') facts.push([k, v]); };
    add('Last heard', ago(state.now - (st.last_heard || 0)));
    add('Packets', st.packets);
    add('Position', st.lat == null ? null : st.lat.toFixed(4) + ', ' + st.lon.toFixed(4));
    add('Speed', st.speed ? st.speed.toFixed(0) + ' mph' : null);
    add('Course', st.course == null ? null : st.course + '\u00b0');
    add('Comment', st.comment);
    add('Status', st.status);
    $('#d-name').textContent = name;
    $('#d-sub').innerHTML = sub;
    $('#d-facts').innerHTML = facts.map(([k, v]) =>
      '<dt>' + esc(k) + '</dt><dd>' + esc(v) + '</dd>').join('');
    $('#spark-label').textContent = 'APRS stations do not report link quality.';
    spark([]);
    return;
  }

  if (sel.type === 'node') {
    const n = by[sel.num];
    if (!n) return;
    name = nodeName(n);
    const hop = state.analysis.hops[String(n.num)];
    sub = esc(NET_LABEL[netOf(n)]) + ' &middot; ' + esc(n.hw || 'unknown hardware') +
      ' &middot; ' + esc(n.node_id) +
      (netOf(n) === 'tak' ? '' : ' &middot; ' +
        (hop === undefined ? 'no path known' : hop + ' hop' + (hop === 1 ? '' : 's')));
    const add = (k, v) => { if (v !== null && v !== undefined) facts.push([k, v]); };
    if (!isMine(n.num)) {
      const r = reachOf(n.num);
      add('Gets through', r.p == null ? 'no current data' :
        pct(r) + ' ' + REACH_WORD[r.bucket].toLowerCase());
      const BASIS = { signal: 'From signal', path: 'From the relay path', hops: 'From hop count',
        messages: 'From your messages', network: 'From the network' };
      why = r.why ? (BASIS[r.basis] ? BASIS[r.basis] + ': ' : '') + r.why
        : (r.p == null ? 'Not heard in the last day, so there is nothing current to go on.' : '');
    }
    add('Last heard', ago(state.now - (n.last_heard || 0)));
    add('SNR', n.snr == null ? null : n.snr + ' dB');
    add('RSSI', n.rssi == null ? null : n.rssi + ' dBm');
    add('Battery', n.battery == null ? null
      : n.battery > 100 ? 'external power' : n.battery + '%');
    add('Voltage', n.voltage == null ? null : n.voltage + ' V');
    add('Channel use', n.ch_util == null ? null : n.ch_util + '%');
    add('Temperature', n.temperature == null ? null : n.temperature + ' C');
    add('Position', n.lat == null ? null : n.lat.toFixed(4) + ', ' + n.lon.toFixed(4) +
      (netOf(n) === 'js8' ? ' (grid square)' : ''));
    const key = n.battery != null ? 'battery' : (n.voltage != null ? 'voltage' : 'ch_util');
    const data = await (await fetch('/api/telemetry?num=' + n.num + '&key=' + key +
      '&hours=12')).json();
    series = data.map((d) => [d.ts, d.value]);
    label = key === 'battery' ? 'Battery over the last 12 hours'
      : key + ' over the last 12 hours';
  } else {
    const a = by[sel.a], b = by[sel.b];
    name = nodeName(a) + ' to ' + nodeName(b);
    const l = state.analysis.links.find((x) => x.a === sel.a && x.b === sel.b);
    sub = l ? l.kind + ' link &middot; ' + esc(REACH_WORD[linkReach(l)].toLowerCase()) : 'link';
    if (l) {
      facts.push(['Mean SNR', l.ewma_snr == null ? 'unknown' : l.ewma_snr + ' dB']);
      facts.push(['Last SNR', l.snr == null ? 'unknown' : l.snr + ' dB']);
      facts.push(['RSSI', l.rssi == null ? 'unknown' : l.rssi + ' dBm']);
      facts.push(['Packets', l.packets]);
      facts.push(['Last heard', ago(l.age)]);
    }
    const data = await (await fetch('/api/link?a=' + sel.a + '&b=' + sel.b +
      '&hours=12')).json();
    series = data.filter((d) => d.snr != null).map((d) => [d.ts, d.snr]);
    label = 'SNR over the last 12 hours';
  }

  $('#d-name').textContent = name;
  $('#d-sub').innerHTML = sub;
  $('#d-why').textContent = why;
  $('#d-facts').innerHTML = facts.map(([k, v]) =>
    '<dt>' + esc(k) + '</dt><dd>' + esc(v) + '</dd>').join('');
  $('#spark-label').textContent = series.length > 1 ? label : 'Not enough history yet.';
  spark(series);
}

/* --- alerts and sensors in the detail panel --------------------------- */

function fmtTime(ts) {
  return new Date(ts * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}
function shortArea(a) { return a.replace(/ (County|Parish|Borough), [A-Z]{2}$/, ''); }

function drawAlerts() {
  const act = (state.alerts || []).slice().sort((a, b) =>
    (a.severity === 'warning' ? 0 : 1) - (b.severity === 'warning' ? 0 : 1));
  $('#d-name').textContent = act.length ? 'Active alerts' : 'No active alerts';
  $('#d-sub').textContent = 'Decoded off NOAA Weather Radio, no internet involved';
  $('#d-facts').innerHTML = act.map((a) =>
    '<div class="alert-item" style="grid-column:1/-1"><b class="' + esc(a.severity) + '">' +
    esc(a.event_name) + '</b>' + (a.ours ? '' : ' <span class="when">(outside your counties)</span>') +
    '<br>' + esc(a.areas.join('; ')) +
    '<br><span class="when">Issued ' + fmtTime(a.issued) + ', until ' + fmtTime(a.expires) +
    ' &middot; ' + esc(a.sender) + '</span></div>').join('') ||
    '<div style="grid-column:1/-1;color:var(--muted)">Nothing active. Tests and expired alerts are in Packets.</div>';
  $('#spark-label').textContent = '';
  spark([]);
}

const SENSOR_FIELDS = [
  ['temperature_F', 'Temperature'], ['temperature_C', 'Temperature'],
  ['humidity', 'Humidity'], ['pressure_hPa', 'Pressure'], ['pressure_kPa', 'Pressure'],
  ['wind_avg_km_h', 'Wind'], ['wind_avg_m_s', 'Wind'], ['wind_max_km_h', 'Gust'],
  ['wind_dir_deg', 'Wind from'], ['rain_in', 'Rain total'], ['rain_mm', 'Rain total'],
  ['moisture', 'Soil moisture'], ['uv', 'UV'], ['light_lux', 'Light'], ['battery_ok', 'Battery']
];

function sensorValue(k, v, d) {
  if (k.startsWith('temperature')) { const t = tempOf(d); return t.toFixed(1) + (USE_F ? ' °F' : ' °C'); }
  if (k === 'humidity' || k === 'moisture') return Math.round(v) + '%';
  if (k === 'pressure_hPa') return v.toFixed(1) + ' hPa';
  if (k === 'pressure_kPa') return v.toFixed(0) + ' kPa';
  if (k.startsWith('wind_') && k !== 'wind_dir_deg') {
    const kmh = k.endsWith('m_s') ? v * 3.6 : v;
    return USE_F ? (kmh / 1.609).toFixed(1) + ' mph' : kmh.toFixed(1) + ' km/h';
  }
  if (k === 'wind_dir_deg') return Math.round(v) + '°';
  if (k === 'rain_in') return v.toFixed(2) + ' in';
  if (k === 'rain_mm') return v.toFixed(1) + ' mm';
  if (k === 'battery_ok') return v ? 'ok' : 'low';
  return String(v);
}

async function drawSensor() {
  const x = (state.sensors || []).find((v) => v.key === sel.key);
  if (!x) return;
  const d = x.data || {};
  $('#d-name').textContent = sensorName(x);
  $('#d-sub').innerHTML = esc(x.model) + (x.sid ? ' &middot; id ' + esc(x.sid) : '') +
    (x.channel ? ' &middot; channel ' + esc(x.channel) : '') +
    ' &middot; ' + (x.pinned ? 'yours' : 'not pinned');
  const facts = [['Last heard', ago(state.now - (x.last_heard || 0))], ['Packets', x.packets]];
  const done = new Set();
  SENSOR_FIELDS.forEach(([k, label]) => {
    if (d[k] == null || done.has(label)) return;
    done.add(label);
    facts.push([label, sensorValue(k, d[k], d)]);
  });
  $('#d-facts').innerHTML = facts.map(([k, v]) =>
    '<dt>' + esc(k) + '</dt><dd>' + esc(v) + '</dd>').join('');
  $('#d-actions').innerHTML = x.pinned
    ? '<button class="btn sm" data-act="rename">Rename</button><button class="btn sm" data-act="unpin">Unpin</button>'
    : '<button class="btn sm" data-act="pin">Pin as mine</button>';
  const field = ['temperature_F', 'temperature_C', 'humidity', 'moisture', 'wind_avg_km_h']
    .find((k) => d[k] != null);
  if (!x.pinned || !field) {
    $('#spark-label').textContent = x.pinned ? '' : 'Pin it to keep a history.';
    spark([]);
    return;
  }
  const rows = await (await fetch('/api/sensor-history?key=' + encodeURIComponent(x.key) +
    '&field=' + field + '&hours=24')).json();
  const conv = (v) => field === 'temperature_C' && USE_F ? v * 9 / 5 + 32
    : field === 'temperature_F' && !USE_F ? (v - 32) * 5 / 9 : v;
  const series = rows.map((r) => [r.ts, conv(r.value)]);
  const what = field.startsWith('temperature') ? 'Temperature' : field.replace(/_.*/, '');
  $('#spark-label').textContent = series.length > 1 ? what + ' over the last 24 hours' : 'Not enough history yet.';
  spark(series);
}

async function sensorAct(key, body) {
  await fetch('/api/sensors/pin', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(Object.assign({ key }, body))
  });
  tickNow();
}

/* --- alert strip ------------------------------------------------------- */

function renderAlertStrip(s) {
  const strip = $('#alert-strip');
  const act = (s.alerts || []).filter((a) => a.ours &&
    (a.severity === 'warning' || a.severity === 'watch'))
    .sort((a, b) => (a.severity === 'warning' ? 0 : 1) - (b.severity === 'warning' ? 0 : 1));
  if (!act.length) { strip.hidden = true; return; }
  const a = act[0];
  const areas = a.areas.map(shortArea);
  strip.hidden = false;
  strip.className = a.severity === 'watch' ? 'watch' : '';
  strip.innerHTML = esc(a.event_name.toUpperCase()) + ' <span>&middot; ' +
    esc(areas.slice(0, 3).join(', ') + (areas.length > 3 ? ' and ' + (areas.length - 3) + ' more' : '')) +
    ' &middot; until ' + fmtTime(a.expires) +
    (act.length > 1 ? ' &middot; +' + (act.length - 1) + ' more' : '') + '</span>';
}

function spark(series) {
  const c = $('#spark'), ctx = c.getContext('2d');
  const w = c.width, h = c.height;
  ctx.clearRect(0, 0, w, h);
  if (series.length < 2) return;
  const xs = series.map((p) => p[0]), ys = series.map((p) => p[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs);
  let y0 = Math.min(...ys), y1 = Math.max(...ys);
  if (y1 - y0 < 1) { y0 -= 1; y1 += 1; }
  const px = (v) => 4 + (w - 8) * (v - x0) / (x1 - x0 || 1);
  const py = (v) => h - 8 - (h - 16) * (v - y0) / (y1 - y0);
  ctx.strokeStyle = cssVar('--line-2');
  ctx.lineWidth = 1;
  ctx.beginPath(); ctx.moveTo(0, py(y0)); ctx.lineTo(w, py(y0)); ctx.stroke();
  ctx.strokeStyle = cssVar('--ink');
  ctx.lineWidth = 2;
  ctx.beginPath();
  series.forEach((p, i) => (i ? ctx.lineTo(px(p[0]), py(p[1]))
    : ctx.moveTo(px(p[0]), py(p[1]))));
  ctx.stroke();
  ctx.fillStyle = cssVar('--muted');
  ctx.font = '11px ui-monospace, monospace';
  ctx.fillText(y1.toFixed(1), 4, 11);
  ctx.fillText(y0.toFixed(1), 4, h - 2);
}

/* --- controls -------------------------------------------------------- */

/* Night is the default; day for bright sun; red light keeps night vision.
   The choice is remembered on this machine. */
function applyTheme(t) {
  theme = t;
  document.body.className = t === 'slate' ? '' : t;
  // The button names what it will switch to next.
  $('#mode span').textContent = t === 'slate' ? 'Day' : t === 'day' ? 'Night vision' : 'Dark';
  try { localStorage.setItem('artair-theme', t); } catch (e) { /* private window */ }
  if (state) { renderMap(state); drawDetail(); }
}
$('#mode').onclick = () => applyTheme(theme === 'slate' ? 'day' : theme === 'day' ? 'field' : 'slate');
try { const t = localStorage.getItem('artair-theme'); if (t) applyTheme(t); } catch (e) { /* none */ }
$('#layer').onclick = () => setLayer(layer === 'street' ? 'topo' : 'street');

$('#offline').onclick = async () => {
  const on = $('#offline').getAttribute('aria-pressed') !== 'true';
  await fetch('/api/offline', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ offline: on })
  });
  $('#offline').setAttribute('aria-pressed', String(on));
};

$('#cache').onclick = async () => {
  const b = map.getBounds();
  const z = Math.round(map.getZoom());
  const res = await (await fetch('/api/tiles/prefetch', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      layer, bbox: [b.getSouth(), b.getWest(), b.getNorth(), b.getEast()],
      zmin: Math.max(1, z - 2), zmax: Math.min(16, z + 3)
    })
  })).json();
  showJob(res);
  if (res.state === 'running') pollJob();
};

function showJob(j) {
  const box = $('#job');
  if (!j || j.state === 'idle') { box.classList.remove('on'); return; }
  box.classList.add('on');
  const pct = j.total ? Math.round(100 * j.done / j.total) : 0;
  const text = (j.state === 'refused' || j.state === 'failed') ? j.note
    : j.state === 'running' ? 'Caching ' + j.done + ' of ' + j.total + ' tiles'
      : j.state === 'cancelled' ? 'Caching stopped at ' + j.done + ' tiles'
        : 'Cached ' + j.total + ' tiles. This area works offline now.';
  $('#job-text').textContent = text;
  $('#job-bar').style.width = pct + '%';
  if (j.state !== 'running') {
    setTimeout(() => box.classList.remove('on'),
      j.state === 'refused' || j.state === 'failed' ? 14000 : 6000);
  }
}

async function pollJob() {
  const j = await (await fetch('/api/tiles/job')).json();
  showJob(j);
  if (j.state === 'running') setTimeout(pollJob, 900);
}

function rfSource() {
  const s = (state ? state.sources : []).find((x) => x.family === 'rf');
  return s && s.name;
}

$('#chat-peer').onchange = (e) => {
  chatPeer = e.target.value;
  renderMessages();
};

$('#compose').onsubmit = async (e) => {
  e.preventDefault();
  const input = $('#msg-text');
  const text = input.value.trim();
  if (!text) return;
  if (!chatPeer) return;
  const bc = chatPeer.startsWith('bc:');
  const res = await fetch('/api/send', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, dest: bc ? BROADCAST : Number(chatPeer),
                           source: bc ? chatPeer.slice(3) : null })
  });
  const body = await res.json();
  if (body.error) { alert(body.error); return; }
  input.value = '';
  renderMessages();
};

$('#aprs-compose').onsubmit = async (e) => {
  e.preventDefault();
  const to = $('#aprs-to').value.trim().toUpperCase();
  const text = $('#aprs-text').value.trim();
  if (!to || !text) return;
  const res = await fetch('/api/aprs/send', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ to, text, source: rfSource() })
  });
  const body = await res.json();
  if (body.error) { alert(body.error); return; }
  $('#aprs-text').value = '';
  aprsView = 'messages';
  document.querySelectorAll('[data-aprs]').forEach((b) =>
    b.classList.toggle('on', b.dataset.aprs === 'messages'));
  renderAprs();
};

document.querySelectorAll('[data-aprs]').forEach((b) => {
  b.onclick = () => {
    aprsView = b.dataset.aprs;
    document.querySelectorAll('[data-aprs]').forEach((x) =>
      x.classList.toggle('on', x === b));
    renderAprs();
  };
});

$('#pkt-filter').onchange = renderPackets;

$('#detail .close').onclick = () => {
  sel = null;
  $('#detail').classList.remove('on');
  if (state) { renderNodes(state); renderLinks(state); }
};

/* --- mail ------------------------------------------------------------- */

let mailBox = 'in';
let mailView = 'list';        // list | read | write
let mailVia = '';

function mailSource() {
  return (state ? state.sources : []).find((x) => x.family === 'mail');
}

async function renderMail(force) {
  const m = mailSource();
  if (!m) return;
  renderMailSession(m);
  if (mailView !== 'list' && !force) return;     // never wipe a half-written message
  if (mailView !== 'list') return;
  document.querySelectorAll('[data-box]').forEach((b) =>
    b.classList.toggle('on', b.dataset.box === mailBox));
  let rows = [];
  try { rows = await (await fetch('/api/mail?box=' + mailBox)).json(); } catch (e) { return; }
  if (mailView !== 'list') return;
  if (!Array.isArray(rows)) rows = [];
  $('#mail-body').innerHTML = rows.map((r) =>
    '<div class="row' + (r.unread ? ' unread' : '') + '" data-mid="' + esc(r.mid) + '">' +
    '<div class="title">' + esc(r.subject) + '</div>' +
    '<div class="stat">' + (r.date ? new Date(r.date * 1000).toLocaleDateString([], { month: 'short', day: 'numeric' }) : '') + '</div>' +
    '<div class="meta">' + esc(mailBox === 'in' ? r.from : 'to ' + r.to.join(', ')) +
      (r.files ? ' &middot; ' + r.files + ' attachment' + (r.files === 1 ? '' : 's') : '') + '</div>' +
    '<div class="stat"></div></div>').join('') ||
    '<p class="empty">' + (mailBox === 'in' ? 'No mail. Press Connect to check for new messages.'
      : mailBox === 'out' ? 'Nothing waiting to send.' : 'Nothing sent yet.') + '</p>';
}

function renderMailSession(m) {
  const box = $('#mail-via-box');
  if (document.activeElement && box.contains(document.activeElement)) return;
  mailVia = mailVia || m.default_connect || (m.aliases || [])[0] || '';
  const want = (m.aliases || []).length
    ? '<select id="mail-via" title="How Pat connects">' + m.aliases.map((a) =>
      '<option' + (a === mailVia ? ' selected' : '') + '>' + esc(a) + '</option>').join('') + '</select>'
    : '<input id="mail-via" placeholder="telnet" value="' + esc(mailVia) + '" title="A Pat connect alias or URL">';
  if (box.dataset.want !== want) { box.innerHTML = want; box.dataset.want = want; }
  const ses = m.session || {};
  const note = $('#mail-note');
  const busy = ses.state === 'connecting';
  $('#mail-connect').disabled = busy || m.status !== 'up';
  $('#mail-connect').textContent = busy ? 'Connecting\u2026' : 'Connect';
  note.className = ses.state === 'failed' || m.status !== 'up' ? 'bad' : '';
  note.textContent = m.status !== 'up' ? (m.error || 'Pat is not answering')
    : busy ? 'via ' + ses.target + ', ' + Math.max(0, state.now - ses.started) + 's'
      : ses.state === 'done' ? 'last session ' + ago(state.now - ses.ended) + ': ' + ses.note
        : ses.state === 'failed' ? 'last session failed: ' + ses.note
          : (m.outbox ? m.outbox + ' waiting to send' : '');
  $('#mail-count').textContent = m.unread ? String(m.unread) : '';
}

async function openMail(mid) {
  mailView = 'read';
  $('#mail-body').innerHTML = '<p class="empty">Opening\u2026</p>';
  const r = await (await fetch('/api/mail/message?box=' + mailBox + '&mid=' + encodeURIComponent(mid))).json();
  if (mailView !== 'read') return;
  if (r.error) { $('#mail-body').innerHTML = '<p class="empty">' + esc(r.error) + '</p>'; return; }
  $('#mail-body').innerHTML = '<div class="mail-read">' +
    '<button class="linkbtn" data-mailback>\u2190 Back</button>' +
    '<h4>' + esc(r.subject) + '</h4>' +
    '<div class="meta">From ' + esc(r.from) + '<br>To ' + esc(r.to.join(', ')) +
      (r.cc.length ? '<br>Cc ' + esc(r.cc.join(', ')) : '') +
      (r.date ? '<br>' + esc(new Date(r.date * 1000).toLocaleString()) : '') +
      (r.files ? '<br>' + r.files + ' attachment' + (r.files === 1 ? '' : 's') + ', open them in Pat' : '') + '</div>' +
    '<pre>' + esc(r.body || '') + '</pre>' +
    (mailBox === 'in' ? '<button class="btn sm" data-reply="' + esc(r.from) + '|' + esc(r.subject) + '">Reply</button>' : '') +
    '</div>';
}

function writeMail(to, subject) {
  mailView = 'write';
  $('#mail-body').innerHTML = '<form class="mail-form" id="mail-form" autocomplete="off">' +
    '<input id="mail-to" placeholder="To: callsign or email address" value="' + esc(to || '') + '">' +
    '<input id="mail-subject" placeholder="Subject" value="' + esc(subject || '') + '">' +
    '<textarea id="mail-text" placeholder="Message"></textarea>' +
    '<div style="display:flex;gap:6px"><button class="btn" type="submit">Put in outbox</button>' +
    '<button class="btn" type="button" data-mailback>Cancel</button></div>' +
    '<div class="hint">Nothing transmits until you press Connect.</div></form>';
  $(to ? '#mail-text' : '#mail-to').focus();
}

document.addEventListener('submit', async (e) => {
  if (e.target.id !== 'mail-form') return;
  e.preventDefault();
  const res = await (await fetch('/api/mail/send', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ to: $('#mail-to').value, subject: $('#mail-subject').value,
                           body: $('#mail-text').value })
  })).json();
  if (res.error) { alert(res.error); return; }
  mailView = 'list';
  mailBox = 'out';
  renderMail(true);
});

document.addEventListener('change', (e) => {
  if (e.target.id === 'mail-via') mailVia = e.target.value;
});
document.addEventListener('input', (e) => {
  if (e.target.id === 'mail-via') mailVia = e.target.value;
});

$('#mail-new').onclick = () => writeMail();
$('#mail-connect').onclick = async () => {
  const res = await (await fetch('/api/mail/connect', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ target: mailVia })
  })).json();
  if (res.error) alert(res.error);
  tickNow();
};
document.querySelectorAll('[data-box]').forEach((b) => {
  b.onclick = () => { mailBox = b.dataset.box; mailView = 'list'; renderMail(true); };
});

/* --- notes -------------------------------------------------------------- */

let noteId = null;            // null: the list; a number: that note is open
let noteTimer = null;

async function renderNotes() {
  if (noteId !== null) return;                  // never redraw under the cursor
  const rows = await (await fetch('/api/notes')).json();
  if (noteId !== null) return;
  $('#notes-body').innerHTML = rows.map((n) => {
    const first = (n.body || '').split('\n').find((l) => l.trim()) || '';
    return '<div class="row" data-note="' + n.id + '">' +
      '<div class="title">' + esc(n.title || first.slice(0, 50) || 'Untitled') + '</div>' +
      '<div class="stat">' + ago(Math.max(0, Math.floor(Date.now() / 1000) - n.updated)) + '</div>' +
      '<div class="meta">' + esc(n.title ? first.slice(0, 60) : '') + '</div><div></div></div>';
  }).join('') || '<p class="empty">Nothing written yet. Notes stay on this laptop, ' +
    'save as you type, and go into the after action report.</p>';
}

async function openNote(id) {
  let n = { id: null, title: '', body: '' };
  if (id) n = await (await fetch('/api/note?id=' + id)).json();
  noteId = n.id || 0;
  $('#notes-body').innerHTML = '<div class="note-edit">' +
    '<div class="note-bar"><button class="linkbtn" data-notes-back>\u2190 All notes</button>' +
    '<span class="spacer"></span><span id="note-state"></span></div>' +
    '<input id="note-title" placeholder="Title" value="' + esc(n.title || '') + '">' +
    '<textarea id="note-text" placeholder="Write anything. It saves as you type.">' +
      esc(n.body || '') + '</textarea>' +
    '<div class="note-bar"><button class="btn sm" id="note-time" type="button">Insert time</button>' +
    '<span class="spacer"></span><button class="btn sm" id="note-del" type="button">Delete</button></div>' +
    '</div>';
  const t = $('#note-text');
  t.focus();
  t.setSelectionRange(t.value.length, t.value.length);
}

async function saveNote() {
  clearTimeout(noteTimer);
  if (noteId === null || !$('#note-text')) return;
  const title = $('#note-title').value, body = $('#note-text').value;
  if (!noteId && !title.trim() && !body.trim()) return;   // nothing to keep
  const r = await (await fetch('/api/notes/save', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: noteId || null, title, body })
  })).json();
  if (noteId !== null) noteId = r.id;
  const st = $('#note-state');
  if (st) st.textContent = 'saved ' + new Date().toTimeString().slice(0, 5);
}

function insertTime() {
  const t = $('#note-text');
  const d = new Date();
  const stamp = String(d.getHours()).padStart(2, '0') + String(d.getMinutes()).padStart(2, '0') + ' ';
  const at = t.selectionStart;
  const before = t.value.slice(0, at);
  const lead = before && !before.endsWith('\n') ? '\n' : '';
  t.value = before + lead + stamp + t.value.slice(t.selectionEnd);
  const pos = at + lead.length + stamp.length;
  t.focus();
  t.setSelectionRange(pos, pos);
  saveNote();
}

document.addEventListener('input', (e) => {
  if (e.target.id !== 'note-text' && e.target.id !== 'note-title') return;
  const st = $('#note-state');
  if (st) st.textContent = 'editing';
  clearTimeout(noteTimer);
  noteTimer = setTimeout(saveNote, 700);
});
$('#note-new').onclick = async () => { await saveNote(); openNote(null); };
document.addEventListener('click', async (e) => {
  if (e.target.closest('[data-notes-back]')) {
    await saveNote(); noteId = null; renderNotes(); return;
  }
  if (e.target.id === 'note-time') { insertTime(); return; }
  if (e.target.id === 'note-del') {
    if (!noteId) { noteId = null; renderNotes(); return; }
    if (!confirm('Delete this note? This cannot be undone.')) return;
    await fetch('/api/notes/delete', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: noteId })
    });
    noteId = null; renderNotes(); return;
  }
  const row = e.target.closest('[data-note]');
  if (row) openNote(+row.dataset.note);
});
window.addEventListener('beforeunload', () => { if (noteId !== null) saveNote(); });

/* --- tabs that exist only when something feeds them ------------------- */

function syncTabs(s) {
  const has = (f) => s.sources.some(f);
  const show = {
    nodes: true,
    links: has((x) => x.family === 'mesh' && !['js8', 'tak'].includes(x.network)),
    messages: has((x) => x.family === 'mesh'),
    aprs: has((x) => x.family === 'rf'),
    packets: has((x) => x.family === 'rf' || ['meshcore', 'js8'].includes(x.network) ||
      /noaa/.test(x.spec || '')),
    radio: has((x) => x.family === 'radio'),
    mail: has((x) => x.family === 'mail')
  };
  let lost = false;
  document.querySelectorAll('#tabs button').forEach((b) => {
    const on = show[b.dataset.pane] !== false;
    b.hidden = !on;
    if (!on && b.getAttribute('aria-selected') === 'true') lost = true;
  });
  if (lost) document.querySelector('#tabs button[data-pane="nodes"]').click();
}

/* --- quick reference --------------------------------------------------- */

function openHelp(on) {
  $('#help').classList.toggle('on', on);
  if (!on || !state) return;
  const specs = state.sources.map((x) => String(x.spec || ''));
  document.querySelectorAll('.help-gear tr').forEach((tr) => {
    const k = tr.dataset.scheme;
    const have = specs.some((sp) => k === 'serial'
      ? /^(serial:|\/dev\/|COM\d)/i.test(sp) : sp === k || sp.startsWith(k + ':') ||
        sp.startsWith(k + ',') || (k !== 'tcp' && sp.startsWith('demo-' + k)));
    tr.classList.toggle('have', have);
  });
}
$('#help-btn').onclick = () => openHelp(!$('#help').classList.contains('on'));
$('#help .close').onclick = () => openHelp(false);
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') openHelp(false); });
document.querySelectorAll('.help-toc a').forEach((a) => {
  a.onclick = (e) => {
    e.preventDefault();
    const t = document.querySelector(a.getAttribute('href'));
    $('#help').scrollTop = t.offsetTop - 10;
  };
});

$('#alert-strip').onclick = () => select({ type: 'alerts' });

document.querySelectorAll('#tabs button').forEach((b) => {
  b.onclick = () => {
    document.querySelectorAll('#tabs button').forEach((x) =>
      x.setAttribute('aria-selected', String(x === b)));
    document.querySelectorAll('.pane').forEach((p) =>
      p.classList.toggle('on', p.id === b.dataset.pane));
    if (b.dataset.pane === 'messages') renderMessages();
    if (b.dataset.pane === 'aprs') renderAprs();
    if (b.dataset.pane === 'packets') renderPackets();
    if (b.dataset.pane === 'radio') renderRadio();
    if (b.dataset.pane === 'mail') { mailView = 'list'; renderMail(true); }
    if (b.dataset.pane === 'notes') renderNotes();
    else if (noteId !== null) saveNote();
  };
});

document.addEventListener('click', (e) => {
  const g = e.target.closest('[data-group]');
  if (g) {
    const k = g.dataset.group;
    if (k in folded) { folded[k] = !folded[k]; if (state) renderNodes(state); }
    return;
  }
  const pin = e.target.closest('[data-pin]');
  if (pin) { sensorAct(pin.dataset.pin, { pinned: true }); return; }
  const act = e.target.closest('[data-act]');
  if (act && sel && sel.type === 'sensor') {
    const a = act.dataset.act;
    if (a === 'pin') sensorAct(sel.key, { pinned: true });
    if (a === 'unpin') sensorAct(sel.key, { pinned: false });
    if (a === 'rename') {
      const cur = (state.sensors.find((x) => x.key === sel.key) || {}).label || '';
      const name = prompt('Name this sensor', cur);
      if (name !== null) sensorAct(sel.key, { label: name });
    }
    return;
  }
  if (e.target.closest('[data-mailback]')) { mailView = 'list'; renderMail(true); return; }
  const reply = e.target.closest('[data-reply]');
  if (reply) {
    const [to, subj] = reply.dataset.reply.split('|');
    writeMail(to, /^re:/i.test(subj) ? subj : 'Re: ' + subj);
    return;
  }
  const row = e.target.closest('.row');
  if (!row) return;
  if (row.dataset.mid) { openMail(row.dataset.mid); return; }
  if (row.dataset.sensor) select({ type: 'sensor', key: row.dataset.sensor });
  if (row.dataset.node) select({ type: 'node', num: +row.dataset.node });
  if (row.dataset.station) select({ type: 'station', call: row.dataset.station });
  if (row.dataset.link) {
    const [a, b] = row.dataset.link.split(',').map(Number);
    select({ type: 'link', a, b });
  }
});

/* --- loop ------------------------------------------------------------ */

let tickTimer = null;
let ticking = false;
function tickNow() { clearTimeout(tickTimer); if (!ticking) tick(); }

async function tick() {
  ticking = true;
  try {
    state = await (await fetch('/api/state')).json();
    syncTabs(state);
    renderAlertStrip(state);
    $('#headline').innerHTML = headline(state);
    $('#clock').textContent = new Date(state.now * 1000).toTimeString().slice(0, 8);
    renderHud(state);
    syncCredit();
    const mb = state.tiles.mbtiles;
    const layerSpec = state.tiles.layers && state.tiles.layers[layer];
    const src = $('#mapsrc');
    if (mb) {
      src.textContent = mb.label + ' (offline file)';
      src.className = '';
    } else if (state.tiles.error) {
      src.textContent = (layerSpec ? layerSpec.label : 'map') + ' is refusing '
        + 'requests. Try a different provider, or use an .mbtiles file.';
      src.className = 'bad';
    } else {
      src.textContent = (layerSpec ? layerSpec.label + ' \u00b7 ' : '') + state.tiles.tiles + ' tiles cached';
      src.className = '';
    }
    $('#cache').disabled = !!(layerSpec && !layerSpec.prefetch);
    $('#cache').title = layerSpec && !layerSpec.prefetch
      ? layerSpec.label + ' does not allow bulk downloads. Start Artair with '
        + '--tiles-url to use a source that does.'
      : 'Download this area for offline use';
    $('#offline').setAttribute('aria-pressed', String(state.offline));
    renderSources(state);
    renderNodes(state);
    renderLinks(state);
    renderMap(state);
    if (sel) drawDetail();
    if ($('#messages').classList.contains('on')) renderMessages();
    if ($('#aprs').classList.contains('on')) renderAprs();
    if ($('#packets').classList.contains('on')) renderPackets();
    if ($('#radio').classList.contains('on')) renderRadio();
    if ($('#mail').classList.contains('on')) renderMail();
    else { const m = mailSource(); if (m) $('#mail-count').textContent = m.unread ? String(m.unread) : ''; }
  } catch (err) {
    $('#headline').textContent = 'Lost the connection to Artair on this machine. ' +
      'It may have stopped. Restart it and reload.';
  }
  ticking = false;
  tickTimer = setTimeout(tick, 3000);
}
tick();
