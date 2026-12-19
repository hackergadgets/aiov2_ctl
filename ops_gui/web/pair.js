/* Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence. */
const $ = id => document.getElementById(id);
let until = 0, timer = null;
function msg(t, ok) { $('msg').textContent = t || ''; $('msg').className = ok ? 'ok' : ''; }
function step(n) { $('step1').classList.toggle('hidden', n !== 1); $('step2').classList.toggle('hidden', n !== 2); }
function count() {
  const s = Math.max(0, Math.round((until - Date.now()) / 1000));
  $('secs').textContent = s ? Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0') : 'no longer';
  if (!s) { clearInterval(timer); step(1); msg('The code timed out. Tap "Show a code" again.'); }
}
$('show').onclick = async () => {
  $('show').disabled = true; msg('');
  try {
    const j = await (await fetch('/pair/start', {method: 'POST', cache: 'no-store'})).json();
    if (!j.ok) { msg(j.msg || 'One moment, then tap again.'); return; }
    until = Date.now() + j.secs * 1000; clearInterval(timer); timer = setInterval(count, 1000); count();
    step(2); $('code').value = ''; $('code').focus();
  } catch (e) { msg('The kit does not answer: is this device still connected to it?'); }
  finally { $('show').disabled = false; }
};
async function pair() {
  const code = $('code').value.replace(/\D/g, '');
  if (code.length !== 6) { msg('The code has 6 digits.'); return; }
  $('pair').disabled = true; msg('');
  try {
    const j = await (await fetch('/pair/finish', {method: 'POST', cache: 'no-store', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({code})})).json();
    if (j.ok) { clearInterval(timer); msg('Paired. Now log in.', true); setTimeout(() => location.replace('/'), 600); return; }
    msg(j.msg || 'Not paired.');
    if (/again/.test(j.msg || '')) { clearInterval(timer); step(1); }
  } catch (e) { msg('The kit does not answer: is this device still connected to it?'); }
  finally { $('pair').disabled = false; }
}
$('pair').onclick = pair;
$('code').addEventListener('input', () => { if ($('code').value.replace(/\D/g, '').length === 6) pair(); });
