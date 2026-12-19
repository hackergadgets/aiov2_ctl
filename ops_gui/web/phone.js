/* Read-only status page for phone web access. Builds DOM with textContent only. */
const $ = id => document.getElementById(id);
function kv(k, v, cls) {
  const d = document.createElement('div'); d.className = 'kv';
  const a = document.createElement('span'); a.textContent = k;
  const b = document.createElement('span'); b.textContent = v; if (cls) b.className = cls;
  d.append(a, b); return d;
}
function fill(id, nodes, empty) {
  const el = $(id); el.textContent = ''; el.className = nodes.length ? '' : 'muted';
  if (nodes.length) el.append(...nodes); else el.textContent = empty;
}
const dash = v => (v === null || v === undefined) ? '-' : v;
function render(s) {
  const b = s.battery || {};
  fill('battery', [kv('Charge', b.percent == null ? '-' : b.percent + '%'), kv('Voltage', b.volts == null ? '-' : b.volts.toFixed(2) + ' V'),
    kv('Charging', b.charging == null ? '-' : (b.charging ? 'yes' : 'no'))], 'No battery reading.');
  fill('rails', Object.entries(s.rails || {}).map(([k, v]) => kv(k, v ? 'on' : 'off', v ? 'on' : 'off')), 'No rail reading.');
  const g = s.gps || {};
  fill('gps', g.fix ? [kv('Latitude', dash(g.lat)), kv('Longitude', dash(g.lon)), kv('Altitude', g.alt == null ? '-' : g.alt + ' m'),
    kv('Satellites', dash(g.sats)), kv('Speed', g.speed == null ? '-' : g.speed + ' m/s')] : [], 'No fix.');
  fill('events', (s.events || []).map(e => {
    const d = document.createElement('div'); d.className = 'ev';
    const k = document.createElement('b'); k.textContent = e.kind + ' ';
    const t = document.createElement('span'); t.textContent = (e.t ? new Date(e.t * 1000).toLocaleTimeString() + ' ' : '') + e.text;
    d.append(k, t); return d;
  }), 'Nothing heard yet.');
  $('left').textContent = s.window_left ? 'Web access closes in ' + Math.ceil(s.window_left / 60) + ' min.' : '';
}
async function tick() {
  try {
    const r = await fetch('/api/status', {cache: 'no-store'});
    if (r.status === 401) { const j = await r.json(); location.replace(j.pair ? '/pair' : '/login'); return; }
    if (r.status === 503) { location.replace('/off'); return; }
    render(await r.json()); $('msg').textContent = '';
  } catch (e) { $('msg').textContent = 'The kit does not answer: is this device still connected to it?'; }
}
tick(); setInterval(tick, 5000);
