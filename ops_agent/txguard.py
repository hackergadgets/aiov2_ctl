# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""txguard: the one gated path every transmitter in this project goes through.

The rails, the audit log and the radio sink are ported from Stephen Paul's txlib.py in Spectral, with his
transmit-check conventions from txcheck.py. Every sender (OOK replay, the ham modes, the bench tone) hands its
built samples to send() here, and send() checks every rail BEFORE a radio is opened, so nothing half formed ever
reaches an antenna. The actual SoapySDR send() path is present but is never exercised in the tests: there is no
transmit capable radio in this kit, so a dry run validates and logs the intent without any IO.

What is carried over from Spectral unchanged in spirit:
  - a frequency allow list as a TYPO GUARD, not an authorisation gate, so a mistyped frequency cannot land in an
    aviation, marine or public safety band;
  - a hard time cap on any one run and a bounded burst count, so a send is a handful of frames and never a
    continuous carrier;
  - a low default power that has to be raised deliberately;
  - one transmission at a time, taken and given back under a lock;
  - every emission written to an on kit audit log, so a report can cite what left the antenna;
  - a Refused exception on anything malformed, raised before the radio is opened;
  - a sample count AND a byte cap on any synthesis.

What is DIFFERENT from Spectral here, and must stay this way:
  - the amateur band table is the UK Ofcom allocation, not the US FCC plan, and the APRS default is 144.800 MHz,
    the UK APRS channel, not the North American 144.390 MHz;
  - the ham modes keep a CALLSIGN GATE: a ham transmission is refused outright when no callsign is configured.
    Spectral ran its ham bands open with no callsign gate; this project does not;
  - every send names a single target, and a broadcast or wildcard target is refused.

Spectral's note on what is tested and what is not carries over: the synthesis and every refusal are unit tested,
but the radio sink has never run against real hardware. Treat the polarity and timing conventions as read from
source and unconfirmed over the air until a transmit radio arrives and a loopback passes.
"""
import json
import math
import os
import re
import threading
import time

# ---------------------------------------------------------------------------
# the rails
# ---------------------------------------------------------------------------

# The ISM centres these tools are for. A typo guard, not an authorisation gate (see the module docstring).
BANDS = (315.0, 390.0, 433.92, 868.3, 915.0)
BAND_SLACK_MHZ = 0.5              # how far off a centre a request may tune, so a real device can be matched

# The UK amateur allocations, in MHz, from the Ofcom amateur licence schedule. Listed individually rather than as
# broad ranges so that the bands this guard exists to protect are not swept in with them. These are the UK figures,
# NOT Spectral's US plan: 4 m (70 MHz) exists here, 2 m ends at 146.0 (not 148.0) and 70 cm is 430 to 440 MHz.
HAM_BANDS = (
    (0.1357, 0.1378, '2200 m'), (0.472, 0.479, '630 m'), (1.81, 2.0, '160 m'), (3.5, 3.8, '80 m'),
    (5.2585, 5.406, '60 m'), (7.0, 7.2, '40 m'), (10.1, 10.15, '30 m'), (14.0, 14.35, '20 m'),
    (18.068, 18.168, '17 m'), (21.0, 21.45, '15 m'), (24.89, 24.99, '12 m'), (28.0, 29.7, '10 m'),
    (50.0, 52.0, '6 m'), (70.0, 70.5, '4 m'), (144.0, 146.0, '2 m'), (430.0, 440.0, '70 cm'),
    (1240.0, 1325.0, '23 cm'), (2300.0, 2450.0, '13 cm'), (3400.0, 3475.0, '9 cm'),
)

# The UK APRS channel. Spectral defaulted to 144.390 MHz (North America); the UK uses 144.800 MHz.
APRS_MHZ = 144.800

HARD_MAX_SECS = 30                # no single run transmits for longer than this
MAX_REPEATS = 20                  # a send is a bounded burst of frames, never a continuous carrier
DEFAULT_GAIN_DB = 0               # start at the bottom; raising it is a deliberate act
MAX_GAIN_DB = 40
DEFAULT_RATE = 1000000            # 1 MS/s: ample for pulse widths measured in hundreds of microseconds
MAX_SAMPLES = 60 * 10 ** 6        # a synthesis that would need more than this is refused rather than eating memory
# AND a guard in BYTES, because the sample count alone was not enough (Spectral measured this: a minute of SSTV
# slipped under MAX_SAMPLES but took 472 MB and the kernel killed the page server). A sample is 8 bytes as
# complex64, so this cap is what the kit can actually hold.
MAX_BYTES = 256 * 10 ** 6
BYTES_PER_SAMPLE = 8

# A ham callsign: one to six letters or digits (the AX.25 form Spectral's txmodes.address() accepts). The SSID,
# if any, is checked separately.
CALL_RE = re.compile(r'^[A-Z0-9]{1,6}$')

# Targets that address everyone rather than one named recipient. A broadcast or wildcard is refused: a send must
# name a single target. Compared case folded, with any SSID stripped.
BROADCAST_TARGETS = frozenset({
    '', '*', 'ALL', 'ALL0', 'QST', 'CQ', 'BEACON', 'BROADCAST', 'ANY', 'FFFFFFFFFFFF',
})

AUDIT = os.environ.get('OPS_TX_AUDIT') or os.path.expanduser('~/.local/state/aiov2/tx-audit.log')

log_ok = [True]          # whether the last audit line reached the file
TAIL_BYTES = 65536       # the screen shows the last few lines: read the end, not the whole file


class Refused(Exception):
    """A request that will not be transmitted. Raised before any radio is opened, so nothing partial is emitted."""


def check_size(n, what='that'):
    """How many samples a synthesis may be. Refused in whichever unit it broke, with the number in it."""
    n = int(n)
    if n <= 0:
        raise Refused('there is nothing to send')
    if n > MAX_SAMPLES:
        raise Refused('%s would need %d million samples; the limit is %d million. A long mode has to be '
                      'built at a lower sample rate.' % (what, n // 10 ** 6, MAX_SAMPLES // 10 ** 6))
    if n * BYTES_PER_SAMPLE > MAX_BYTES:
        raise Refused('%s would need %d MB of samples; this kit allows %d MB. Build it at a lower sample rate.'
                      % (what, n * BYTES_PER_SAMPLE // 10 ** 6, MAX_BYTES // 10 ** 6))
    return n


def band_of(mhz):
    """The name of the band this frequency sits in, or None. ISM centres first, then the UK amateur allocations."""
    for b in BANDS:
        if abs(mhz - b) <= BAND_SLACK_MHZ:
            return 'ISM %g MHz' % b
    for lo, hi, name in HAM_BANDS:
        if lo <= mhz <= hi:
            return 'amateur %s' % name
    return None


def is_ham(mhz):
    """Whether a frequency sits in a UK amateur allocation (as opposed to an ISM centre).

    ISM centres win over the amateur allocations, the same order band_of uses: 433.92 MHz is the 70cm ISM centre
    even though it also falls inside the 430 to 440 MHz amateur band, so it is treated as ISM here and the callsign
    gate does not apply to it. A frequency is ham only when it is in an amateur band and is not an ISM centre.
    """
    try:
        mhz = float(mhz)
    except (TypeError, ValueError):
        return False
    if any(abs(mhz - b) <= BAND_SLACK_MHZ for b in BANDS):
        return False
    return any(lo <= mhz <= hi for lo, hi, _ in HAM_BANDS)


def check_band(mhz):
    """The requested frequency, or Refused. Returns the float so callers use the checked value.

    Allows the ISM centres and the UK amateur allocations, and nothing else. The allocations are listed one by one
    rather than as a wide range precisely so that the frequencies this is here to protect stay refused: aviation
    (121.5), marine (156.8), public safety (155) and ADS-B (1090) fall in none of them, and a mistyped 43.392 does
    not become 433.92.

    Transmitting on the amateur bands requires a licence for the band used; that is the operator's responsibility.
    The callsign gate (check_callsign) is applied by send() for ham transmissions on top of this.
    """
    try:
        mhz = float(mhz)
    except (TypeError, ValueError):
        raise Refused('that is not a frequency')
    if band_of(mhz) is None:
        raise Refused('%.4f MHz is not a band this tool transmits on. It allows the ISM centres (%s) and the UK '
                      'amateur allocations. This guard is here so a mistyped frequency cannot land in an '
                      'aviation, marine or public safety band.'
                      % (mhz, ', '.join('%g' % b for b in BANDS)))
    return mhz


def check_edges(mhz, below_hz=0.0, above_hz=0.0, band_ok=None):
    """The centre AND the edges of what will be sent, or Refused. Returns the checked centre.

    check_band looks at the frequency the radio is tuned to. That is not all of the signal: a bench tone can be
    offset by up to half the sample rate, and a painted picture is hundreds of kHz wide, so either can leave a band
    whose centre is allowed. below_hz and above_hz are how far the signal reaches each side of the centre. An edge
    passes when it is in ANY allowed band.
    """
    gate = band_ok or check_band
    mhz = gate(mhz)
    centre_band = band_of(mhz)
    for reach in (-abs(float(below_hz)), abs(float(above_hz))):
        if not reach:
            continue
        edge = mhz + reach / 1e6
        # The edge must stay inside the SAME band as the centre, not merely land in some other allowed band. A
        # signal centred on the ISM 433.92 MHz centre must not bleed up into the 430 to 440 MHz amateur allocation,
        # which needs a licence and a callsign the ISM path never checks.
        try:
            gate(edge)
            edge_ok = band_of(edge) == centre_band
        except Refused:
            edge_ok = False
        if not edge_ok:
            raise Refused('%.4f MHz is allowed, but this signal would reach %.4f MHz, which is outside the band. '
                          'Tune further in from the edge, or make it narrower.' % (mhz, edge))
    return mhz


def check_secs(secs):
    try:
        secs = float(secs)
    except (TypeError, ValueError):
        raise Refused('that is not a length of time')
    if not secs > 0:                     # also catches NaN, which is neither above nor below zero
        raise Refused('a run needs a positive length')
    return min(HARD_MAX_SECS, secs)


def check_rate(rate):
    """The sample rate, or Refused. A finite positive number of samples a second; nothing else reaches a radio.

    A non-finite or non-positive rate turns every time and edge sum into nonsense (a zero rate divides by zero, a
    NaN rate makes NaN samples), so it is refused here at the central point before any radio is opened.
    """
    try:
        rate = float(rate)
    except (TypeError, ValueError):
        raise Refused('that is not a sample rate')
    if not math.isfinite(rate) or rate <= 0:
        raise Refused('the sample rate must be a finite positive number of samples a second')
    return rate


def check_repeats(n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        raise Refused('that is not a number of repeats')
    if n < 1:
        raise Refused('a send needs at least one frame')
    return min(MAX_REPEATS, n)


def check_gain(db):
    if db in (None, '', 'default'):
        return DEFAULT_GAIN_DB
    try:
        db = float(db)
    except (TypeError, ValueError):
        raise Refused('that is not a gain in dB')
    if not 0 <= db <= MAX_GAIN_DB:
        raise Refused('gain must be between 0 and %g dB' % MAX_GAIN_DB)
    return db


def check_callsign(call):
    """The configured callsign, upper cased, or Refused. The ham modes transmit through this gate.

    A ham transmission is refused outright when no callsign is configured: this project does not run its amateur
    bands open the way Spectral did. The callsign is the station identifier, one to six letters or digits; a
    trailing SSID (N0CALL-7) is allowed and stripped for the check.
    """
    c = str(call or '').upper().strip()
    if not c:
        raise Refused('a ham transmission needs a configured callsign; none is set, so nothing was transmitted')
    base = c.split('-', 1)[0]
    if not CALL_RE.match(base):
        raise Refused('%r is not a callsign (one to six letters or digits)' % str(call)[:12])
    if '-' in c:
        _, _, ssid = c.partition('-')
        try:
            s = int(ssid)
        except (TypeError, ValueError):
            raise Refused('the SSID must be a number from 0 to 15')
        if not 0 <= s <= 15:
            raise Refused('the SSID must be 0 to 15, not %d' % s)
    return c


def check_target(target, allow_broadcast=False):
    """The single target this send is aimed at, or Refused. Returns the target upper cased.

    A send names one recipient. A broadcast or wildcard target (ALL, QST, CQ, *, the all ones MAC, an empty
    target) is refused, so a transmission cannot be aimed at everyone by accident. allow_broadcast is present for a
    caller that has a deliberate, separately gated reason, but the default and every ordinary sender refuse it.
    """
    t = str(target or '').upper().strip()
    base = t.split('-', 1)[0]                               # drop any SSID before comparing
    cleaned = base.replace(':', '').replace('.', '')        # fold MAC / dotted forms to bare characters
    if not t:
        raise Refused('a send needs a single target; none was given')
    if '*' in t or '?' in t:
        raise Refused('%r is a wildcard, not a single target; a send names one recipient' % str(target)[:20])
    if not allow_broadcast and (base in BROADCAST_TARGETS or cleaned in BROADCAST_TARGETS
                                or set(cleaned) == {'F'} and len(cleaned) == 12):
        raise Refused('%r is a broadcast target; a send names one recipient, not everyone. Nothing was transmitted.'
                      % str(target)[:20])
    return t


# ---------------------------------------------------------------------------
# the lock: one transmission at a time
# ---------------------------------------------------------------------------

_busy = [False]          # read freely; take it with claim(), give it back with release()
_claim = threading.Lock()
_stop = [False]          # asked to end now (stop())
_seen = [[]]             # what tx_devices() last found: reused while a transmission is going on
_seen_at = [0.0]


def claim():
    """Take the transmitter, or say it is taken. Testing the flag and setting it are one step: a burst and a key
    press arriving together cannot both pass."""
    with _claim:
        if _busy[0]:
            return False
        _busy[0] = True
        return True


def release():
    _busy[0] = False


def stop():
    """End the transmission in progress at its next block of samples. Returns whether there was one to end."""
    _stop[0] = True
    return _busy[0]


# ---------------------------------------------------------------------------
# radio silence (#470): whether it is on, and a last word before it starts (#487)
# ---------------------------------------------------------------------------

RADIO_SILENCE_PATH = "/usr/local/share/aiov2_ctl/radio-silence.json"   # written by aiov2_ctl --radio-silence
_pre_silence = []


def radio_silenced(path=None):
    """True while radio silence is on: aiov2_ctl keeps its saved state file until everything is put back.
    Anything that would transmit on its own (kit alerts) checks this first."""
    try:
        os.lstat(path or RADIO_SILENCE_PATH)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True  # unreadable, damaged or transitional markers also inhibit autonomous alerts


def add_pre_silence_hook(fn):
    """Call fn(timeout_s) just before radio silence is switched on from this process, so a last message (the
    "radio silence on" kit alert) can go out while the radios still work."""
    if fn not in _pre_silence:
        _pre_silence.append(fn)


def remove_pre_silence_hook(fn):
    if fn in _pre_silence:
        _pre_silence.remove(fn)


def before_silence(timeout=5.0):
    """Run every pre-silence hook, each given what is left of `timeout`. A failing hook never stops silence.
    Returns how many hooks ran without raising."""
    deadline, ok = time.monotonic() + max(0.0, float(timeout)), 0
    for fn in list(_pre_silence):
        try:
            fn(max(0.0, deadline - time.monotonic()))
            ok += 1
        except Exception:
            pass
    return ok


# ---------------------------------------------------------------------------
# the radio sink (present, never exercised in tests: no transmit radio here)
# ---------------------------------------------------------------------------

def tx_devices():
    """Every SoapySDR device with a transmit channel. [] when SoapySDR is missing or no such radio is plugged in,
    which is the normal state of this kit. While a transmission is going on, answer from what was found last rather
    than opening the radio that is busy sending."""
    if _busy[0]:
        return list(_seen[0])
    try:
        import SoapySDR
    except ImportError:
        return []
    try:
        found = SoapySDR.Device.enumerate()
    except Exception:
        return []
    out = []
    for kw in found:
        d = dict(kw)
        try:
            dev = SoapySDR.Device(kw)
            n = dev.getNumChannels(SoapySDR.SOAPY_SDR_TX)
        except Exception:
            continue
        if n and int(n) > 0:
            out.append({'driver': d.get('driver', ''), 'label': d.get('label', d.get('driver', 'radio')),
                        'channels': int(n), 'args': d})
    _seen[0] = list(out)
    return out


def tx_devices_cached(ttl=10.0):
    """tx_devices() for the screen: the answer from the last ttl seconds. send() still asks tx_devices() itself, so
    what is about to transmit is never decided from an old answer."""
    if _busy[0] or time.time() - _seen_at[0] < ttl:
        return list(_seen[0])
    out = tx_devices()
    _seen_at[0] = time.time()
    return out


# ---------------------------------------------------------------------------
# the audit log: one line per emission
# ---------------------------------------------------------------------------

def log(kind, mhz=None, detail='', secs=None, repeats=None, target=None, callsign=None, path=None):
    """One line per emission, so a report can say exactly what left the antenna."""
    p = path or AUDIT
    rec = {'t': time.time(), 'kind': kind, 'mhz': mhz, 'detail': str(detail)[:200],
           'secs': round(secs, 3) if secs is not None else None, 'repeats': repeats,
           'target': target, 'callsign': callsign}
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'a') as fh:
            fh.write(json.dumps(rec, sort_keys=True) + '\n')
        log_ok[0] = True
    except OSError:
        log_ok[0] = False                # not a refusal (the operator still decides); send() passes it on
    return rec


def audit_tail(n=20, path=None):
    """The last n emissions from the audit log, newest last. Reads only the end of the file."""
    p = path or AUDIT
    try:
        with open(p, 'rb') as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - TAIL_BYTES))
            chunk = fh.read().decode('utf-8', 'replace')
        lines = chunk.splitlines()
        if size > TAIL_BYTES:
            lines = lines[1:]            # the first line of the chunk may be cut in half
        lines = lines[-max(1, int(n)):]
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            j = json.loads(ln)
        except ValueError:
            continue
        if isinstance(j, dict):
            out.append(j)
    return out


# ---------------------------------------------------------------------------
# send: the one gated path every sender uses
# ---------------------------------------------------------------------------

def send(samples, mhz, rate=DEFAULT_RATE, gain=None, kind='send', detail='', repeats=None, target=None,
         callsign=None, ham=None, dry_run=False, band_ok=None, allow_broadcast=False):
    """Put built samples on the air. Every rail is checked BEFORE a radio is opened.

    dry_run=True validates and logs the intent without transmitting, which is how the tests and the preview
    exercise this path: there is no transmit capable radio in this kit yet, so the send() hardware path is never
    exercised in tests.

    ham: whether this is an amateur transmission. When None it is inferred from the frequency (is_ham). A ham
    transmission requires callsign; check_callsign refuses it when none is configured.

    target: the single recipient. A broadcast or wildcard target is refused (check_target).

    band_ok: the frequency gate; the default (None) is check_band, the ISM centres and the UK amateur allocations.
    A caller that transmits in a band of its own passes its own checker, but the permitted-band policy, the edge
    reach and the callsign requirement are decided HERE, from the real frequency, not by the caller.

    allow_broadcast: the explicitly-gated broadcast exception (RDS on the FM band). A broadcast is refused on the
    public path by default, and is never permitted on an amateur frequency even when asked for: the single-target
    rule is the ordinary rule, and this is the one audited way past it.
    """
    rate = check_rate(rate)
    # The band AND the edges, from the real frequency, before anything else. check_edges runs the band gate and
    # then the reach each side: a baseband signal at this rate can span at most +/- rate/2 of the carrier, so an
    # edge that far out must still sit in the same allowed band. The caller does not get to skip this.
    mhz = check_edges(mhz, below_hz=rate / 2.0, above_hz=rate / 2.0, band_ok=band_ok)
    # The callsign requirement is ALWAYS derived from the real frequency. A caller may force ham ON (a tightening),
    # but ham=False can never suppress the callsign gate on an amateur frequency.
    ham = is_ham(mhz) or (ham is True)
    callsign = check_callsign(callsign) if ham else (str(callsign).upper().strip() if callsign else None)
    if allow_broadcast and ham:
        raise Refused('a broadcast is never permitted on an amateur frequency; nothing was transmitted')
    target = check_target(target, allow_broadcast=allow_broadcast)
    gain = check_gain(gain)
    # The sample array itself: a 1-D block of finite numbers within the sample and byte caps. A non-finite sample
    # (a NaN from a bad modulator input) is refused here rather than keyed to a radio.
    np = _np()
    arr = np.asarray(samples)
    if arr.ndim != 1:
        raise Refused('the samples must be a one-dimensional block')
    n = check_size(arr.size, 'that transmission')
    if not bool(np.isfinite(arr).all()):
        raise Refused('the samples are not all finite; nothing was transmitted')
    samples = arr
    secs = n / rate
    if secs > HARD_MAX_SECS:
        raise Refused('that would transmit for %.1f s; the limit for one run is %g s' % (secs, HARD_MAX_SECS))
    if dry_run:
        # No device discovery on a dry run: a dry run validates and logs the intent and opens nothing, so it must
        # not instantiate a real radio just to list it. Report the radios last seen, without going looking.
        log(kind + ':dry-run', mhz, detail, secs, repeats, target, callsign)
        return {'sent': False, 'dry_run': True, 'mhz': mhz, 'secs': secs, 'gain': gain,
                'target': target, 'callsign': callsign, 'radios': [d['label'] for d in _seen[0]]}
    devs = tx_devices()
    if not devs:
        raise Refused('no radio with a transmit channel is on this kit, so nothing can be transmitted yet.')
    if not claim():
        raise Refused('a transmission is already running')
    _stop[0], stopped, i = False, False, 0
    try:
        import SoapySDR
        dev = SoapySDR.Device(devs[0]['args'])
        dev.setSampleRate(SoapySDR.SOAPY_SDR_TX, 0, float(rate))
        dev.setFrequency(SoapySDR.SOAPY_SDR_TX, 0, float(mhz) * 1e6)
        dev.setGain(SoapySDR.SOAPY_SDR_TX, 0, float(gain))
        st = dev.setupStream(SoapySDR.SOAPY_SDR_TX, SoapySDR.SOAPY_SDR_CF32, [0])
        dev.activateStream(st)
        try:
            chunk = 16384
            while i < len(samples):
                if _stop[0]:                 # stop(): end here, with the stream closed properly below
                    stopped = True
                    break
                part = samples[i:i + chunk]
                r = dev.writeStream(st, [part], len(part), timeoutUs=int(2e6))
                got = getattr(r, 'ret', r)
                if not isinstance(got, int) or got <= 0:
                    raise Refused('the radio stopped accepting samples part way through')
                i += got
        finally:
            dev.deactivateStream(st)
            dev.closeStream(st)
    finally:
        release()
        if i:                                # whatever did go out is written down, however the run ended
            log(kind + (':stopped' if stopped else '' if i >= len(samples) else ':cut-short'), mhz, detail,
                i / float(rate), repeats, target, callsign)
    return {'sent': True, 'dry_run': False, 'stopped': stopped, 'mhz': mhz, 'secs': i / float(rate), 'gain': gain,
            'target': target, 'callsign': callsign, 'radio': devs[0]['label'], 'logged': log_ok[0]}


# ---------------------------------------------------------------------------------------------------------
# Shared modulators. The mode builders (txmodes) and the live key (txstream) all turn audio or bits into
# complex baseband through these, so there is one modulator behind every transmission and one place the
# sample cap is applied. Kept here, in the guard, on purpose: nothing reaches a radio without passing it.
# ---------------------------------------------------------------------------------------------------------
def _np():
    """numpy, or Refused. Samples cannot be built without it, and refusing is clearer than an ImportError."""
    try:
        import numpy as np
    except ImportError:
        raise Refused('numpy is not on this kit, so samples cannot be built')
    return np


def _check_amp(amp):
    """The baseband amplitude, or Refused. Finite and inside the unit scale: a NaN or a runaway amplitude would
    reach the radio as a clipped or nonsensical sample. Gain in dB is a separate, later rail."""
    try:
        amp = float(amp)
    except (TypeError, ValueError):
        raise Refused('that is not an amplitude')
    if not math.isfinite(amp) or not 0.0 <= amp <= 1.0:
        raise Refused('the amplitude must be a finite number from 0 to 1')
    return amp


def _check_dev(dev_hz, rate):
    """The FM/FSK deviation in Hz, or Refused. Finite and no wider than the sample rate can carry (Nyquist)."""
    try:
        dev_hz = float(dev_hz)
    except (TypeError, ValueError):
        raise Refused('that is not a deviation')
    if not math.isfinite(dev_hz) or abs(dev_hz) > float(rate) / 2.0:
        raise Refused('the deviation must be finite and within half the sample rate')
    return dev_hz


def fm_iq(audio, audio_rate, rate=DEFAULT_RATE, dev_hz=5000.0, amp=0.9):
    """Audio frequency modulated to complex baseband at the SDR rate, capped before it is allocated."""
    np = _np()
    rate = check_rate(rate)
    audio_rate = check_rate(audio_rate)
    amp = _check_amp(amp)
    dev_hz = _check_dev(dev_hz, rate)
    a = np.asarray(audio, dtype=np.float64)
    if not len(a):
        raise Refused('there is nothing to modulate')
    if not bool(np.isfinite(a).all()):
        raise Refused('the audio to modulate is not all finite')
    n = check_size(int(round(len(a) * rate / audio_rate)), 'that transmission')
    up = (np.interp(np.linspace(0.0, len(a) - 1, n), np.arange(len(a)), a) if len(a) > 1
          else np.full(n, a[0]))
    phase = np.cumsum(2.0 * np.pi * float(dev_hz) * up / float(rate))
    return (float(amp) * np.exp(1j * phase)).astype(np.complex64)


def fsk_iq(bits_str, baud, dev_hz, rate=DEFAULT_RATE, amp=0.9):
    """Two-level FSK to complex baseband: a '1' on the upper frequency, continuous phase across bits."""
    np = _np()
    rate = check_rate(rate)
    amp = _check_amp(amp)
    dev_hz = _check_dev(dev_hz, rate)
    try:
        baud = float(baud)
    except (TypeError, ValueError):
        raise Refused('that is not a baud rate')
    if not math.isfinite(baud) or baud <= 0:
        raise Refused('the baud rate must be a finite positive number')
    bits_str = str(bits_str)
    if not bits_str:
        raise Refused('there is nothing to modulate')
    if set(bits_str) - {'0', '1'}:
        raise Refused('a FSK frame must be a string of 0s and 1s')
    spb = rate / baud
    n = check_size(int(round(len(bits_str) * spb)), 'that transmission')
    inst = np.empty(n, dtype=np.float64)
    pos = 0.0
    for b in bits_str:
        a = int(round(pos))
        pos += spb
        z = min(int(round(pos)), n)
        if z > a:
            inst[a:z] = float(dev_hz) if b == '1' else -float(dev_hz)
    phase = np.cumsum(2.0 * np.pi * inst / float(rate))
    return (float(amp) * np.exp(1j * phase)).astype(np.complex64)


def afsk_audio(bits, baud=1200.0, mark=1200.0, space=2200.0, rate=48000):
    """Bell 202 audio for APRS and the KISS TNC: a 1 is the mark tone, a 0 the space tone, phase continuous.

    This is AUDIO, not RF. Feed it to fm_iq(); that is how a real packet station works, and why APRS transmit
    needs both stages. Portions copyright (c) 2026 Stephen Paul, from Spectral
    (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
    """
    np = _np()
    rate = check_rate(rate)
    for name, val in (('baud', baud), ('mark tone', mark), ('space tone', space)):
        try:
            v = float(val)
        except (TypeError, ValueError):
            raise Refused('the %s is not a number' % name)
        if not math.isfinite(v) or v <= 0:
            raise Refused('the %s must be a finite positive number' % name)
    baud, mark, space = float(baud), float(mark), float(space)
    bits = str(bits or '')
    if not bits or set(bits) - {'0', '1'}:
        raise Refused('a frame must be a string of 0s and 1s')
    spb = int(round(rate / baud))
    if spb < 2:
        raise Refused('%g baud is too fast for a %g Hz audio rate' % (baud, rate))
    check_size(len(bits) * spb, 'that transmission')
    f = np.repeat(np.array([mark if b == '1' else space for b in bits], dtype=np.float64), spb)
    phase = np.cumsum(2 * np.pi * f / float(rate))
    return np.sin(phase).astype(np.float32)
