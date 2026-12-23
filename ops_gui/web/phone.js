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
function showHealth(h = {}) {
  const rows = [];
  const seconds = h.uptime_seconds;
  if (Number.isSafeInteger(seconds) && seconds >= 0 && seconds < 2 ** 32) {
    const days = Math.floor(seconds / 86400);
    const hours = Math.floor(seconds / 3600) % 24;
    const minutes = Math.floor(seconds / 60) % 60;
    rows.push(kv('Uptime', seconds < 60 ? '< 1 min' :
      (days ? days + ' d ' : '') + hours + ' h ' + minutes + ' min'));
  }
  const ignored = h.gauge_ignored, taken = h.gauge_taken;
  if (Number.isInteger(ignored) && Number.isInteger(taken) && ignored >= 0 &&
      taken > 0 && taken <= 8 && ignored <= taken) {
    rows.push(kv('Gauge samples ignored', ignored + ' of ' + taken, ignored ? 'warn' : ''));
  }
  for (const [key, label] of [['volts_min', 'Measured minimum'], ['predicted_min_volts', 'Predicted minimum (+0.5 A)'],
                              ['cutout_floor', 'Cut-out threshold']]) {
    const v = h[key];
    if (Number.isFinite(v) && v > 0 && v <= 5) rows.push(kv(label, v.toFixed(2) + ' V'));
  }
  if (typeof h.under_floor === 'boolean') {
    rows.push(kv('Cut-out warning', h.under_floor ? 'yes' : 'no', h.under_floor ? 'warn' : ''));
  }
  fill('health-values', rows, '');
  $('health').hidden = $('health-link').hidden = !rows.length;
}
function render(s) {
  showHealth(s.health || {});
  const b = s.battery || {};
  const supply = s.supply || {};
  const flag = value => value === true ? 'yes' : value === false ? 'no' : '-';
  const measure = (v, unit) => Number.isFinite(v) && v >= 0 ? v.toFixed(2) + ' ' + unit : '-';
  const runtime = b.runtime_minutes;
  const duration = !Number.isSafeInteger(runtime) || runtime < 0 ? '-' :
    runtime < 60 ? runtime + ' min' : Math.floor(runtime / 60) + ' h ' + runtime % 60 + ' min';
  const charge = Number.isFinite(b.percent) && b.percent >= 0 && b.percent <= 100 ? b.percent + '%' : '-';
  fill('battery', [
    kv(b.estimated === true ? 'Estimated charge' : 'Charge', charge),
    kv('Charging', flag(b.charging)), kv('Voltage', measure(b.volts, 'V')),
    kv('Battery current', measure(b.amps, 'A')), kv('Battery power', measure(b.watts, 'W')),
    kv('Estimated time left', b.charging === false && b.gauge_warning !== true ? duration : '-')
  ]);
  const guard = s.guard || {};
  const levels = new Map([['ok', 'Normal'], ['low', 'Low'], ['critical', 'Critical'], ['cutout', 'Cutout risk']]);
  const level = guard.reading === true ? levels.get(guard.warning) : null;
  fill('guard', [
    kv('Battery guard', level || 'Unavailable', level && guard.warning !== 'ok' ? 'warn' : ''),
    kv('Gauge warning', flag(b.gauge_warning), b.gauge_warning === true ? 'warn' : ''),
    kv('Safe shutdown enabled', flag(guard.safe_shutdown)),
    kv('Load shedding enabled', flag(guard.load_shed)),
    kv('Low voltage now', flag(supply.undervoltage_now), supply.undervoltage_now === true ? 'warn' : ''),
    kv('Low voltage since boot', flag(supply.undervoltage_since_boot))
  ]);
  fill('rails', Object.entries(s.rails || {}).map(([k, v]) => kv(k, v ? 'on' : 'off', v ? 'on' : 'off')), 'No rail reading.');
  const services = Object.entries(s.services || {});
  fill('kit-values', [kv('Processor', Number.isFinite(s.temperature_c) ? s.temperature_c.toFixed(1) + ' °C' : '-'),
    ...services.map(([k, v]) => kv(k, v ? 'running' : 'not running', v ? 'on' : 'off'))], '');
  const g = s.gps || {};
  fill('gps', g.fix ? [kv('Latitude', dash(g.lat)), kv('Longitude', dash(g.lon)), kv('Altitude', g.alt == null ? '-' : g.alt + ' m'),
    kv('Satellites', dash(g.sats)), kv('Speed', g.speed == null ? '-' : g.speed + ' m/s')] :
    [kv('Fix', flag(s.gps_fix)), kv('Position', 'not shared')], '');
  fill('events', (s.events || []).map(e => {
    const d = document.createElement('div'); d.className = 'ev';
    const k = document.createElement('b'); k.textContent = e.kind + ' ';
    const t = document.createElement('span'); t.textContent = (e.t ? new Date(e.t * 1000).toLocaleTimeString() + ' ' : '') + e.text;
    d.append(k, t); return d;
  }), 'No events shared.');
}
// The wall clock can go backwards and performance.now() can pause during sleep.
// Count the longer elapsed interval, starting before the status request.
function elapsedTimer() {
  let wall = Date.now(), monotonic = performance.now(), elapsed = 0;
  return () => {
    const now = Date.now(), tick = performance.now();
    elapsed += Math.max(0, now - wall, tick - monotonic);
    wall = now;
    monotonic = tick;
    return elapsed;
  };
}
let statusTimer = null;
let displayGrant = '';
const displayOptions = [
  ['motion', 'reduce_motion', 'reduce-motion'], ['glow', 'edge_glow', 'edge-glow'],
  ['contrast', 'high_contrast', 'high-contrast'], ['depth', 'depth_controls', 'depth-controls'],
  ['theme', 'edge_glow_theme', 'glow-theme']
];
function displayAccess(grant, state = {}) {
  for (const [id, key] of displayOptions) {
    for (const option of ['on', 'off']) {
      const button = $(id + '-' + option);
      if (typeof state[key] === 'boolean') button.setAttribute('aria-pressed', String(state[key] === (option === 'on')));
      else button.removeAttribute('aria-pressed');
    }
  }
  if (grant !== displayGrant) $('requested').textContent = '';
  displayGrant = grant;
  $('display').hidden = !grant;
  showMode();
}
async function changeDisplay(path, value) {
  const grant = displayGrant;
  if (!grant || !countdown()) return;
  $('requested').textContent = 'Sending request…';
  try {
    const r = await fetch(path, {method: 'POST', cache: 'no-store', redirect: 'error',
      headers: {'Content-Type': 'application/json', 'X-Ops-Display': grant}, body: JSON.stringify(value)});
    if (grant !== displayGrant || !countdown()) return;
    if (r.status !== 202) throw new Error();
    $('requested').textContent = 'Requested. Check the kit to confirm.';
  } catch (e) {
    if (grant !== displayGrant || !countdown()) return;
    displayAccess('');
    $('msg').textContent = 'Request not confirmed. Check permission on the kit.';
  }
}
for (const [id, , name] of displayOptions) {
  $(id + '-on').onclick = () => changeDisplay('/api/display/' + name, true);
  $(id + '-off').onclick = () => changeDisplay('/api/display/' + name, false);
}
let railGrant = '', railState = {};
const railNames = ['GPS', 'SDR', 'USB'];
function showMode() {
  const allowed = [displayGrant && 'display', railGrant && 'rails'].filter(Boolean);
  $('access-mode').textContent = allowed.length ? 'Can change ' + allowed.join(' and ') : 'Read only';
}
function railAccess(grant, state = {}) {
  if (grant !== railGrant) $('rail-requested').textContent = '';
  railGrant = grant;
  railState = state;
  for (const name of railNames) {
    const now = state[name];
    for (const option of ['on', 'off']) {
      const button = $('rail-' + name.toLowerCase() + '-' + option);
      button.disabled = !now;
      if (now) button.setAttribute('aria-pressed', String(now.on === (option === 'on')));
      else button.removeAttribute('aria-pressed');
    }
  }
  $('rail-control').hidden = !grant;
  showMode();
}
async function changeRail(name, on) {
  const grant = railGrant, now = railState[name];
  if (!grant || !now || now.on === on || !countdown()) return;
  if (now.warning && !confirm(now.warning + ' Continue?')) return;
  if (grant !== railGrant || !countdown()) return;
  $('rail-requested').textContent = 'Sending request…';
  try {
    const r = await fetch('/api/rail/' + name.toLowerCase(), {method: 'POST', cache: 'no-store', redirect: 'error',
      headers: {'Content-Type': 'application/json', 'X-Ops-Rail': grant}, body: JSON.stringify({on, warning: now.warning})});
    const said = (await r.json()).msg;
    if (grant !== railGrant || !countdown()) return;
    $('rail-requested').textContent = r.status === 202 ? 'Requested. The tick moves when the rail has switched.' :
      said || 'Not switched. Check permission on the kit.';
  } catch (e) {
    if (grant === railGrant) $('rail-requested').textContent = 'Request not confirmed. Check the kit.';
  }
}
for (const name of railNames) {
  for (const on of [true, false]) {
    $('rail-' + name.toLowerCase() + (on ? '-on' : '-off')).onclick = () => changeRail(name, on);
  }
}
function clearStatus(message) {
  statusTimer = null;
  showHealth();
  displayAccess('');
  railAccess('');
  for (const id of ['battery', 'guard', 'rails', 'kit-values', 'gps', 'events']) fill(id, [], 'Unavailable');
  $('left').textContent = message;
}
function countdown() {
  if (!statusTimer) return false;
  const age = statusTimer.elapsed();
  const left = Math.ceil((statusTimer.duration - age) / 1000);
  if (left <= 0) return clearStatus('Access expired');
  if (age >= 15000) return clearStatus('Waiting for fresh status');
  $('left').textContent = 'Closes in ' + Math.floor(left / 60) + ':' + String(left % 60).padStart(2, '0');
  return true;
}
async function tick() {
  const elapsed = elapsedTimer();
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
    statusTimer = {elapsed, duration: 1000 * s.window_left};
    if (!countdown()) return;
    render(s);
    displayAccess(s.display_grant || '', s.display_state || {});
    railAccess(s.rail_grant || '', s.rail_state || {});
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
document.addEventListener('visibilitychange', countdown);
window.addEventListener('pageshow', countdown);
