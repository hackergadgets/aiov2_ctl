/* Status page with optional display settings for phone web access. Builds DOM with textContent only. */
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
  const supply = s.supply || {};
  const flag = value => value === true ? 'yes' : value === false ? 'no' : '-';
  fill('battery', [kv('Charge', b.percent == null ? '-' : b.percent + '%'), kv('Voltage', b.volts == null ? '-' : b.volts.toFixed(2) + ' V'),
    kv('Charging', flag(b.charging)),
    kv('Low voltage now', flag(supply.undervoltage_now)),
    kv('Low voltage since boot', flag(supply.undervoltage_since_boot))], 'No battery reading.');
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
}
let expires = 0;
let displayGrant = '';
function displayAccess(grant) {
  if (grant !== displayGrant) $('requested').textContent = '';
  displayGrant = grant;
  $('display').hidden = !grant;
  $('access-mode').textContent = grant ? 'Kit display enabled' : 'Read only';
}
async function changeDisplay(path, value) {
  const grant = displayGrant;
  if (!grant || Date.now() >= expires) return;
  $('requested').textContent = 'Sending request…';
  try {
    const r = await fetch(path, {method: 'POST', cache: 'no-store', redirect: 'error',
      headers: {'Content-Type': 'application/json', 'X-Ops-Display': grant}, body: JSON.stringify(value)});
    if (grant !== displayGrant) return;
    if (r.status !== 202) throw new Error();
    $('requested').textContent = 'Requested. Check the kit to confirm.';
  } catch (e) {
    if (grant !== displayGrant) return;
    displayAccess('');
    $('msg').textContent = 'Request not confirmed. Check permission on the kit.';
  }
}
for (const [id, name] of [['motion', 'reduce-motion'], ['glow', 'edge-glow']]) {
  $(id + '-on').onclick = () => changeDisplay('/api/display/' + name, true);
  $(id + '-off').onclick = () => changeDisplay('/api/display/' + name, false);
}
function clearStatus(message) {
  expires = 0;
  displayAccess('');
  for (const id of ['battery', 'rails', 'gps', 'events']) fill(id, [], 'Unavailable');
  $('left').textContent = message;
}
function countdown() {
  if (!expires) return;
  const left = Math.ceil((expires - Date.now()) / 1000);
  if (left <= 0) return clearStatus('Access expired');
  $('left').textContent = 'Closes in ' + Math.floor(left / 60) + ':' + String(left % 60).padStart(2, '0');
}
async function tick() {
  const started = Date.now();
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 5000);
  try {
    const r = await fetch('/api/status', {cache: 'no-store', signal: controller.signal});
    if (r.status === 401) {
      clearStatus('Sign in again');
      const j = await r.json();
      location.replace(j.pair ? '/pair' : '/login');
      return;
    }
    if (r.status === 503) { clearStatus('Access closed'); location.replace('/off'); return; }
    if (!r.ok) throw new Error('Status unavailable');
    const s = await r.json();
    if (!s.ok || !Number.isFinite(s.window_left)) throw new Error('Status unavailable');
    expires = started + 1000 * s.window_left;
    render(s);
    displayAccess(s.display_grant || '');
    countdown();
    $('msg').textContent = '';
  } catch (e) {
    clearStatus('Disconnected');
    $('msg').textContent = 'Check the connection and the Web access timer on the kit.';
  } finally {
    clearTimeout(timeout);
    setTimeout(tick, 5000);
  }
}
tick();
setInterval(countdown, 1000);
