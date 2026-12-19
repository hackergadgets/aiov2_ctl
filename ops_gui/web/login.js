/* Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence. */
const $ = id => document.getElementById(id);
let setup = false;
function msg(t, ok) { $('msg').textContent = t || ''; $('msg').className = ok ? 'ok' : ''; }
async function boot() {
  try {
    const j = await (await fetch('/login/state', {cache: 'no-store'})).json();
    if (j.full) { location.replace('/'); return; }
    $('intro').classList.add('hidden'); $('form').classList.remove('hidden');
    if (j.locked) { msg('Too many wrong tries. Wait ' + Math.ceil(j.locked / 60) + ' min, then reload.'); $('go').disabled = true; return; }
    setup = !!j.setup;
    if (setup) {
      $('lead').textContent = 'No password is set on the kit yet. Create one now: it protects access from this and any other device.';
      $('pwlab').textContent = 'New kit password (8+ characters)';
      $('confirmwrap').classList.remove('hidden');
      $('go').textContent = 'Set password';
    } else {
      $('lead').textContent = 'Enter the kit password to unlock this device.';
    }
    $('pw').focus();
  } catch (e) { $('intro').textContent = 'The kit does not answer: is this device still connected to it?'; }
}
async function go() {
  const pw = $('pw').value;
  if (setup) {
    if (pw.length < 8) { msg('Use at least 8 characters.'); return; }
    if (pw !== $('pw2').value) { msg('The two do not match.'); return; }
  } else if (!pw) { msg('Enter the password.'); return; }
  $('go').disabled = true; msg('');
  try {
    const j = await (await fetch('/login', {method: 'POST', cache: 'no-store', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({pw: pw, create: setup})})).json();
    if (j.ok) { msg(setup ? 'Set. Opening the kit.' : 'Unlocked. Opening the kit.', true); setTimeout(() => location.replace('/'), 600); return; }
    msg(j.msg || 'Not accepted.');
  } catch (e) { msg('The kit does not answer: is this device still connected to it?'); }
  finally { if (!/wait \d+ min/.test($('msg').textContent)) $('go').disabled = false; }
}
$('go').onclick = go;
$('pw2').addEventListener('keydown', e => { if (e.key === 'Enter') go(); });
$('pw').addEventListener('keydown', e => { if (e.key === 'Enter' && !setup) go(); });
boot();
