"""
Oscillator (ppm) correction for RTL-SDR dongles, worked out two ways and remembered per dongle.

1. The 19 kHz FM stereo pilot. A broadcast FM station locks its stereo pilot to exactly 19 kHz. The
   dongle's crystal drives both the tuner and the sample clock, so after FM demodulation the pilot
   appears at 19 kHz scaled by the sample clock error. Measuring it precisely (windowed FFT plus
   parabolic peak interpolation) gives the crystal error in ppm without any other hardware.
2. kalibrate-rtl (`kal`), which measures against GSM base station carriers. Its text output is parsed
   here; running it is optional and done through a subprocess argv list.

Results are kept per dongle serial in ~/.config/ops-agent/ppm.json, written atomically, so each
dongle gets its own value at start. Receive only: nothing here transmits.

Everything except run_kalibrate is pure, so it is tested without a dongle.
"""
import json
import os
import re
import subprocess
import time

import numpy as np

from .preferences import PREFERENCES_DIR

STORE_PATH = os.path.join(PREFERENCES_DIR, "ppm.json")
PILOT_HZ = 19000.0
MAX_PPM = 200
SEARCH_HZ = 200.0          # look for the pilot within this far of 19 kHz (about 10000 ppm)
MIN_PILOT_SNR_DB = 15.0


def fm_demodulate(iq):
    """Quadrature FM discriminator: complex baseband in, instantaneous frequency (radians per sample) out."""
    iq = np.asarray(iq, dtype=np.complex128)
    return np.angle(iq[1:] * np.conj(iq[:-1]))


def pilot_error_ppm(baseband, sample_rate_hz):
    """Crystal error in ppm from demodulated WFM baseband (real, at sample_rate_hz, at least 40 kHz).

    Returns (ppm, measured_pilot_hz, snr_db) or None when no clear pilot is found. A positive ppm means
    the crystal runs fast, which is the sign rtl_sdr -p and librtlsdr expect as the correction.
    """
    x = np.asarray(baseband, dtype=np.float64)
    fs = float(sample_rate_hz)
    if x.ndim != 1 or x.size < 4096 or fs < 2.2 * PILOT_HZ:
        return None
    if not np.all(np.isfinite(x)):
        return None
    x = x - x.mean()
    n = x.size
    spec = np.abs(np.fft.rfft(x * np.hanning(n)))
    freqs = np.fft.rfftfreq(n, 1.0 / fs)
    band = np.nonzero(np.abs(freqs - PILOT_HZ) <= SEARCH_HZ)[0]
    if band.size < 3:
        return None
    k = int(band[np.argmax(spec[band])])
    if k <= 0 or k >= spec.size - 1:
        return None
    # floor: median of the neighbourhood outside the search band
    near = np.nonzero((np.abs(freqs - PILOT_HZ) > SEARCH_HZ) & (np.abs(freqs - PILOT_HZ) < 2000))[0]
    floor = float(np.median(spec[near])) if near.size else 0.0
    peak = float(spec[k])
    # Silence or a dead input has no power: refuse it rather than read a zero floor as a huge SNR.
    if not (np.isfinite(peak) and np.isfinite(floor)) or peak <= 0.0 or floor <= 0.0:
        return None
    snr_db = 20 * np.log10(peak / floor)
    if snr_db < MIN_PILOT_SNR_DB:
        return None
    a, b, c = np.log(spec[k - 1] + 1e-300), np.log(peak + 1e-300), np.log(spec[k + 1] + 1e-300)
    denom = a - 2 * b + c
    delta = 0.5 * (a - c) / denom if denom != 0 else 0.0
    measured = (k + delta) * fs / n
    # true fs = nominal * (1 + e); the pilot reads as 19000 / (1 + e)
    ppm = (PILOT_HZ / measured - 1.0) * 1e6
    return float(ppm), float(measured), float(snr_db)


def pilot_error_from_iq(iq, sample_rate_hz):
    """Convenience: complex WFM IQ (station centred) in, same result as pilot_error_ppm."""
    return pilot_error_ppm(fm_demodulate(iq), sample_rate_hz)


_KAL_AVG = re.compile(r"average absolute error:\s*([-+]?\d+(?:\.\d+)?)\s*ppm", re.I)
_KAL_CHAN = re.compile(r"chan:\s*(\d+)\s*\(([\d.]+)MHz.*?power:\s*([\d.]+)", re.I)


def parse_kalibrate(text):
    """Parse kal output. Returns {'ppm': float or None, 'channels': [(chan, mhz, power)]}.
    The ppm is the 'average absolute error' line from a `kal -c N` run, as printed."""
    text = text or ""
    channels = [(int(c), float(m), float(p)) for c, m, p in _KAL_CHAN.findall(text)]
    found = _KAL_AVG.findall(text)
    return {"ppm": float(found[-1]) if found else None, "channels": channels}


def strongest_channel(parsed):
    chans = parsed.get("channels") or []
    return max(chans, key=lambda c: c[2])[0] if chans else None


def run_kalibrate(args, timeout=180, runner=subprocess.run):
    """Run kal with an argv tail (e.g. ['-s', 'GSM900'] or ['-c', '37']). Returns parsed output, or None
    when kal is missing or fails. The caller must hold the SDR lock first."""
    try:
        proc = runner(["kal"] + [str(a) for a in args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_kalibrate((proc.stdout or "") + "\n" + (proc.stderr or ""))


def clamp_ppm(value):
    return max(-MAX_PPM, min(MAX_PPM, int(round(float(value)))))


class PpmStore:
    """Per dongle serial ppm values: {serial: {'ppm': int, 'source': str, 'time': float}}."""

    def __init__(self, path=None):
        self.path = STORE_PATH if path is None else path   # looked up at call time so tests can redirect it
        self.entries = {}
        self.load()

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            for serial, entry in data.items():
                try:
                    self.entries[str(serial)] = {"ppm": clamp_ppm(entry["ppm"]),
                                                 "source": str(entry.get("source", ""))[:20],
                                                 "time": float(entry.get("time", 0))}
                except (TypeError, KeyError, ValueError):
                    continue

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
            tmp = self.path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self.entries, handle, indent=1, sort_keys=True)
            os.replace(tmp, self.path)
            return True
        except OSError:
            return False

    def set(self, serial, ppm, source="manual", now=None):
        self.entries[str(serial)] = {"ppm": clamp_ppm(ppm), "source": source,
                                     "time": time.time() if now is None else now}
        return self.save()

    def get(self, serial):
        entry = self.entries.get(str(serial))
        return entry["ppm"] if entry else None


def device_key(engine=None, env=None):
    """The key a dongle's ppm is stored under: RTLSDR_DEVICE from the environment, else the engine's
    rtlsdr_device, else the receiver in use (ops_agent.dongles), else 'default'. The CLI and the SDR engine both use this so they agree."""
    env = os.environ if env is None else env
    key = env.get("RTLSDR_DEVICE") or getattr(engine, "rtlsdr_device", None)
    if not (key and str(key).strip()):
        from . import dongles
        key = getattr(engine, "receiver_key", None) or dongles.active_key()
    key = str(key).strip() if key is not None else ""
    return key or "default"


def ppm_at_start(serial, store=None, fallback=0, env=None):
    """The value to apply when capture starts: RTLSDR_PPM in the environment wins, then this dongle's
    stored value, then the fallback (the existing global sdr_ppm preference)."""
    env = os.environ if env is None else env
    raw = env.get("RTLSDR_PPM")
    if raw:
        try:
            return clamp_ppm(raw)
        except ValueError:
            pass
    if serial:
        value = (store or PpmStore()).get(serial)
        if value is not None:
            return value
    try:
        return clamp_ppm(fallback)
    except (TypeError, ValueError):
        return 0
