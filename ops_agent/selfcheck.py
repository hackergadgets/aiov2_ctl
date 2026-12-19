# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""A self-check that needs no radio: closed-loop tests of our own decoders, run on the kit itself.

Ported from Spectral's selfcheck.py (CHECKS, run_all, summary, check_morse, check_morse_noise, check_vor,
check_subghz, check_files) and adapted to our modules. His transmit-frame and transmit band-guard checks are
dropped: this kit is receive and analysis only. Each check returns (ok, detail); one that cannot run here
raises Skipped and is reported as skipped (ok None), never as a pass.

  * Morse: stored keying runs become a tone and must read back exactly.
  * Noise: three seconds of noise must decode to nothing at all.
  * VOR: three known radials, back within a degree.
  * rtl_433: a stored sensor line must still parse to the same device and reading.
  * RDS: stored group bits must give the same PI and programme service name.
  * AIS and APRS: stored NMEA and Direwolf rows must still decode and place.
  * Files: the Files screen rails still refuse every way out of their folders.

Nothing here opens a radio, transmits or writes outside a temporary folder that is removed.
"""
import json
import math
import os
import tempfile
import time

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'selfcheck_fixtures.json')
RADIALS = (0.0, 137.0, 270.0)
MORSE_RATE = 8000.0
SENSOR_LINE = ('{"time":"2026-12-18 10:00:00","model":"Nexus-TH","id":211,"channel":1,"battery_ok":1,'
               '"temperature_C":21.4,"humidity":48}')
AIS_LINE = '!AIVDM,1,1,,A,403OtKQvbpb00o??E0E4Hp700000,0*62'      # type 4 base station, MMSI 3669102
APRS_ROWS = ['chan,utime,isotime,source,heard,level,error,dti,name,symbol,latitude,longitude,speed,course,'
             'altitude,frequency,offset,tone,system,status,telemetry,comment',
             '0,1,t,M0ABC-9,M0ABC-9,50(10/5),,!,,/>,53.38,-1.47,12.0,90,120,,,,,,,self-check']


class Skipped(Exception):
    """This check cannot run here (something it needs is absent). Not a failure."""


def _np():
    try:
        import numpy as np
    except ImportError:
        raise Skipped('numpy is not here')
    return np


def _fixtures():
    try:
        with open(FIXTURES, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        raise Skipped('the stored fixtures are missing')


def _need(name):
    try:
        return __import__('ops_agent.' + name, fromlist=[name])
    except ImportError:
        raise Skipped('%s is not here' % name)


def _feed(dec, x, block=800):
    for j in range(0, len(x), block):
        dec.feed(x[j:j + block])


def check_morse():
    np = _np()
    morse = _need('morse')
    fx = _fixtures()
    env = np.concatenate([np.full(int(s * MORSE_RATE), float(d)) for d, s in fx['morse_runs']])
    t = np.arange(len(env)) / MORSE_RATE
    audio = 0.5 * env * np.sin(2 * math.pi * 700.0 * t) + np.random.default_rng(2).normal(0, 0.02, len(env))
    dec = morse.MorseDecoder(MORSE_RATE)
    _feed(dec, audio)
    got = dec.text.strip()
    return got == fx['morse_text'], '%r' % got


def check_morse_noise():
    np = _np()
    morse = _need('morse')
    dec = morse.MorseDecoder(MORSE_RATE)
    _feed(dec, np.random.default_rng(11).normal(0, 0.05, int(MORSE_RATE * 3)))
    got = dec.text.strip()
    return got == '', 'three seconds of noise read as %r' % got


def check_vor():
    _np()
    vor = _need('vor')
    out = []
    for want in RADIALS:
        r = vor.bearing_from_audio(vor.synth(want, secs=1.0))
        off = abs((r['radial'] - want + 180) % 360 - 180)
        out.append('%g->%.1f' % (want, r['radial']))
        if off > 1.0:
            return False, 'radial %g read as %.1f (%.1f degrees out)' % (want, r['radial'], off)
    return True, ', '.join(out)


def check_rtl433():
    s = _need('sensors433')
    r = s.parse_line(SENSOR_LINE)
    ok = bool(r) and r.get('model') == 'Nexus-TH' and r.get('temperature_C') == 21.4
    return ok, 'stored line read as %s' % ((r or {}).get('model') or 'nothing')


def check_rds():
    rds = _need('rds')
    fx = _fixtures()
    n = int(fx['rds_bits_len'])
    bits = [int(c) for c in bin(int(fx['rds_bits_hex'], 16))[2:].zfill(n)[-n:]]
    dec = rds.RdsDecoder()
    dec.push_bits(bits)
    st = dec.state()
    return st.get('pi') == fx['rds_pi'] and st.get('ps') == fx['rds_ps'], 'PI %s, PS %r' % (
        st.get('pi') or '-', st.get('ps') or '')


def check_ais():
    ais = _need('ais')
    m = ais.Assembler().line(AIS_LINE, now=0.0)
    ok = bool(m) and m.get('mmsi') == 3669102 and m.get('type') == 4
    return ok, 'type %s, MMSI %s' % ((m or {}).get('type'), (m or {}).get('mmsi'))


def check_aprs():
    aprs = _need('aprs')
    maplayer = _need('maplayer')
    store = maplayer.TrackStore(clock=lambda: 0.0)
    with tempfile.TemporaryDirectory() as d:
        n = aprs.AprsLog(store, d, clock=lambda: 0.0).add_rows(APRS_ROWS)
    recs = {r['key'] for r in store.records()}
    return n == 1 and 'aprs:M0ABC-9' in recs, '%d row placed' % n


def check_files():
    fs = _need('files_store')
    with tempfile.TemporaryDirectory() as d:
        root = os.path.join(d, 'notes')
        os.mkdir(root)
        os.symlink('/etc', os.path.join(root, 'out'))
        store = fs.FilesStore(roots={'notes': (root, 'notes', True)})
        ways = ('../../etc/passwd', '/etc/passwd', '..', 'x\x00y', 'a/../../b', 'out/passwd')
        for name in ways:
            try:
                store.safe_path('notes', name)
                return False, '%r is NOT refused any more' % name[:20]
            except fs.Denied:
                pass
    return True, '%d ways out of the folder, all refused' % len(ways)


CHECKS = [
    ('morse', 'Morse: stored keying read back', check_morse),
    ('noise', 'Morse: noise reads as nothing', check_morse_noise),
    ('vor', 'VOR: three known bearings', check_vor),
    ('rtl433', 'rtl_433: a stored sensor line still reads', check_rtl433),
    ('rds', 'RDS: stored groups still decode', check_rds),
    ('ais', 'AIS: a stored sentence still decodes', check_ais),
    ('aprs', 'APRS: a stored Direwolf row still places', check_aprs),
    ('files', 'The Files screen rails', check_files),
]


def run_all(only=None, report=None, checks=None):
    """Run every check; report(item) is called as each one finishes."""
    out = []
    for key, label, fn in (checks or CHECKS):
        if only and key not in only:
            continue
        t0 = time.monotonic()
        try:
            ok, detail = fn()
            item = {'key': key, 'label': label, 'ok': bool(ok), 'status': 'pass' if ok else 'fail',
                    'detail': str(detail)[:160]}
        except Skipped as exc:
            item = {'key': key, 'label': label, 'ok': None, 'status': 'skipped',
                    'detail': 'skipped: %s' % str(exc)[:80]}
        except Exception as exc:
            item = {'key': key, 'label': label, 'ok': False, 'status': 'fail',
                    'detail': '%s: %s' % (type(exc).__name__, str(exc)[:110])}
        item['secs'] = round(time.monotonic() - t0, 2)
        out.append(item)
        if report:
            try:
                report(item)
            except Exception:
                pass
    return out


def summary(items):
    items = items or []
    bad = [i for i in items if i.get('ok') is False]
    skipped = [i for i in items if i.get('ok') is None]
    good = [i for i in items if i.get('ok') is True]
    if bad:
        return '%d of %d FAILED: %s' % (len(bad), len(items), ', '.join(i['label'] for i in bad))
    if skipped:
        return 'all %d that could run passed; %d skipped (%s)' % (
            len(good), len(skipped), ', '.join(i['key'] for i in skipped))
    return 'all %d passed' % len(good)


def report_section(items=None):
    """The block for the report bundle: counts, the one-line summary and every result."""
    items = run_all() if items is None else items
    count = {s: sum(1 for i in items if i['status'] == s) for s in ('pass', 'fail', 'skipped')}
    return {'selfcheck': {'when': time.strftime('%Y-%m-%dT%H:%M:%S'), 'summary': summary(items),
                          'counts': count, 'results': items}}


def main():
    items = run_all(report=lambda i: print('%-8s %-45s %s' % (i['status'].upper(), i['label'], i['detail'])))
    print(summary(items))
    return 1 if any(i['ok'] is False for i in items) else 0


if __name__ == '__main__':
    raise SystemExit(main())
