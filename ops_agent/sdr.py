import atexit
import collections
import ctypes
import json
import math
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
import weakref

from . import fm_stations, power
from .bootstrap import Text
from .power import debug, log
from .preferences import PREFERENCES_DIR

# Lightweight helpers can load this module before the GUI starts the radio.
# Resolve NumPy at first DSP use, never snapshot bootstrap.np during import.
np = None


def _require_numpy():
    global np
    if np is None:
        import numpy as np


# The only hardware this module drives is an RTL-SDR, which is receive only.
# Nothing here ever transmits.

DVB_MODULE_NAME = "dvb_usb_rtl28xxu"
SDR_MEMORY_PATH = os.path.join(PREFERENCES_DIR, "sdr_memory.json")

# R820T class tuners cover roughly this range without direct sampling.
MIN_TUNE_MHZ = 24.0
MAX_TUNE_MHZ = 1766.0

# An upconverter (such as the Nooelec Ham It Up) sits between the antenna and the dongle and shifts the
# input up by a fixed amount, so HF can be heard on a dongle that stops at 24 MHz. Everything the user
# sees and types is the real frequency; only the call to rtl_sdr adds the offset. The Ham It Up is a
# plain sum mixer, so the spectrum is not flipped.
HAM_IT_UP_MHZ = 125.0
UPCONVERTER_PRESETS = (("None", 0.0), ("Ham It Up (+125 MHz)", HAM_IT_UP_MHZ),
                       ("Ham It Up Nano (+125 MHz)", HAM_IT_UP_MHZ))
MAX_UPCONVERTER_MHZ = 1000.0
HF_START_MHZ = 7.1


def load_upconverter_mhz():
    """The active receiver's upconverter offset in MHz, 0 when there is none or the file is odd."""
    from . import dongles
    own = dongles.upconverter(dongles.active_key())
    if own is not None:
        return own
    return saved_upconverter_mhz()


def saved_upconverter_mhz():
    """The one setting from before each receiver had its own."""
    from .preferences import load_preferences
    try:
        value = float(load_preferences().get("sdr_upconverter_mhz", 0.0))
    except (TypeError, ValueError):
        return 0.0
    return value if 0.0 <= value <= MAX_UPCONVERTER_MHZ else 0.0


def save_upconverter_mhz(mhz, bias_ok=False):
    """Save the offset for the active receiver. bias_ok: it is one that takes its power up the antenna lead."""
    from . import dongles
    from .preferences import update_preferences
    key = dongles.active_key()
    if key is not None or bias_ok or dongles.ONBOARD in dongles.profiles():
        return dongles.save_profile(key or dongles.ONBOARD, upconverter_mhz=float(mhz), bias_ok=bool(bias_ok))
    return update_preferences({"sdr_upconverter_mhz": float(mhz)})


def load_rf_gain():
    """(mode, gain_db) saved RF tuner gain, falling back to auto / max."""
    from .preferences import load_preferences
    data = load_preferences()
    mode = str(data.get("sdr_rf_gain_mode", "auto")).lower()
    if mode not in ("auto", "manual", "weak"):
        mode = "auto"
    try:
        db = float(data.get("sdr_rf_gain_db", 49.6))
    except (TypeError, ValueError):
        db = 49.6
    return mode, db


def save_rf_gain(mode, gain_db):
    from .preferences import update_preferences
    return update_preferences({"sdr_rf_gain_mode": str(mode), "sdr_rf_gain_db": float(gain_db)})


MAX_PPM = 200


def load_ppm():
    """Saved oscillator correction in whole ppm (pref sdr_ppm), 0 when unset or out of range.
    RTLSDR_PPM in the environment still wins so a one-off override is possible."""
    env = os.environ.get("RTLSDR_PPM")
    if env is not None:
        try:
            return max(-MAX_PPM, min(MAX_PPM, int(env)))
        except (TypeError, ValueError):
            pass
    from . import dongles
    from .preferences import load_preferences
    key = dongles.active_key()
    if key is not None:
        from . import ppm as ppm_mod
        own = ppm_mod.PpmStore().get(key)
        if own is not None:
            return own
        if not dongles.shares_old_settings(key):
            return 0
    try:
        value = int(load_preferences().get("sdr_ppm", 0))
    except (TypeError, ValueError):
        return 0
    return value if -MAX_PPM <= value <= MAX_PPM else 0


def save_ppm(ppm):
    from .preferences import update_preferences
    return update_preferences({"sdr_ppm": int(ppm)})


def parse_upconverter_arg(text):
    """MHz from 'off', 'ham-it-up' or a number such as '125', else None."""
    word = (text or "").strip().lower().replace(" ", "").replace("_", "-")
    if word in ("off", "none", "no", "0"):
        return 0.0
    if word in ("ham-it-up", "hamitup", "ham"):
        return HAM_IT_UP_MHZ
    try:
        value = float(word.rstrip("mhz"))
    except ValueError:
        return None
    return value if 0.0 < value <= MAX_UPCONVERTER_MHZ else None


def tune_limits(offset_mhz=0.0):
    """(lowest, highest) frequency you can ask for, in the real frequencies the user sees."""
    return max(0.01, MIN_TUNE_MHZ - offset_mhz), MAX_TUNE_MHZ - offset_mhz


_FREQ_RE = re.compile(r"^([0-9]*\.?[0-9]+)(ghz|mhz|khz|hz|g|m|k)?$")


def parse_frequency_mhz(text, offset_mhz=0.0):
    """Parse typed frequency entry into MHz, or None if it is not usable.

    "98.5", "98.5m", "145.5 MHz", "145500k", "145500000hz" and "1.09g" all work.
    With no unit, values up to 2000 are MHz, up to 2,000,000 kHz, else Hz.
    Anything outside what an RTL-SDR can tune (24 to 1766 MHz, less any upconverter offset) is rejected.
    """
    match = _FREQ_RE.match((text or "").strip().lower().replace(" ", "").replace(",", ""))
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2)
    if unit in ("ghz", "g"):
        mhz = value * 1000.0
    elif unit in ("mhz", "m"):
        mhz = value
    elif unit in ("khz", "k"):
        mhz = value / 1000.0
    elif unit == "hz":
        mhz = value / 1e6
    elif value <= 2000:
        mhz = value
    elif value <= 2_000_000:
        mhz = value / 1000.0
    else:
        mhz = value / 1e6
    low, high = tune_limits(offset_mhz)
    if not (low <= mhz <= high):
        return None
    return round(mhz, 6)


_CB_RE = re.compile(r"^(?:cb|ch|c)\s*([0-9]{1,2})$")


def parse_cb_channel(text):
    """'ch19', 'cb 9' or 'c40' to a CB channel number from 1 to 40, else None."""
    match = _CB_RE.match((text or "").strip().lower())
    if not match:
        return None
    number = int(match.group(1))
    return number if 1 <= number <= 40 else None


_CB_PLAN_RE = re.compile(r"^(uk|cept)\s*(?:cb|ch|c)?\s*([0-9]{1,2})$")

CB_PLAN_PROFILE = {"uk": "UK CB FM", "cept": "CEPT CB"}


def parse_cb_entry(text):
    """Parse a CB entry into (plan_profile_name, channel).

    An explicit prefix picks the plan unambiguously: 'uk19' -> ('UK CB FM', 19),
    'cept19' -> ('CEPT CB', 19). A bare 'ch19'/'cb 9'/'c40' leaves the plan to the caller:
    ('', number). Anything else is (None, None).
    """
    low = (text or "").strip().lower().replace(" ", "")
    match = _CB_PLAN_RE.match(low)
    if match:
        number = int(match.group(2))
        if 1 <= number <= 40:
            return CB_PLAN_PROFILE[match.group(1)], number
        return None, None
    number = parse_cb_channel(text)
    return ("", number) if number is not None else (None, None)


def level_bar(snr_db, width=16, full_db=40.0):
    """Small text bar for signal above the noise floor."""
    if snr_db is None:
        return "\u2591" * width
    filled = int(round(max(0.0, min(1.0, snr_db / full_db)) * width))
    return "\u2588" * filled + "\u2591" * (width - filled)

try:
    _PRCTL = ctypes.CDLL(None, use_errno=True).prctl
except (OSError, AttributeError):
    _PRCTL = None


def _die_with_parent():
    """preexec_fn: have the kernel SIGTERM this child if ops dies without cleaning up.

    Covers SIGKILL and a dropped SSH session, which skip atexit. Linux only;
    a no-op elsewhere. Kept to a single C call so it is safe after fork.
    """
    if _PRCTL is not None:
        _PRCTL(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


def dvb_driver_loaded(modules_path="/proc/modules"):
    """True if the kernel DVB driver that grabs RTL dongles is loaded."""
    try:
        with open(modules_path, "r", encoding="utf-8") as handle:
            return any(line.split(" ", 1)[0] == DVB_MODULE_NAME for line in handle)
    except OSError:
        return False


def classify_rtl_error(text, dvb_loaded=False):
    """Turn rtl-sdr tool stderr into (kind, user message), or (None, None) if clean.

    kinds: missing, dvb, busy, permission, dropout, open_failed
    """
    text = text or ""
    low = text.lower()
    if "no supported devices found" in low or "no matching devices" in low:
        return "missing", "No RTL-SDR found on USB. Check the dongle and the SDR power rail"
    if "kernel driver is active" in low or (dvb_loaded and "usb_claim_interface" in low):
        return "dvb", f"Kernel DVB driver has the dongle. Blacklist {DVB_MODULE_NAME} and replug"
    if "usb_claim_interface" in low or "device or resource busy" in low:
        return "busy", "Dongle is busy. Another program (readsb, rtl_fm, gqrx) has it open"
    if "usb_open error -3" in low or "permission denied" in low:
        return "permission", "No permission to open the dongle. Check the rtl-sdr udev rules and plugdev group"
    if (
        "synchronous read failed" in low
        or "async read stalled" in low
        or "no such device" in low
        or "libusb_error_no_device" in low
        or "usb_bulk" in low
    ):
        return "dropout", "Dongle dropped out (USB read failed). Replug or check the SDR rail"
    if "failed to open rtlsdr device" in low:
        return "open_failed", "Could not open the RTL-SDR"
    return None, None


# ---- drop-outs. When the sound goes off there are four different things it can be, and the app says which:
# the dongle left the USB bus (a sagging rail, a re-enumeration), the capture stopped delivering samples, the
# squelch shut on a weak signal, or the sound output stopped taking audio. Each has one fixed key, counted in
# drop_counts for the field log: keys and counts only, never a frequency, a path or an address.
DROP_DEVICE_LOST = "sdr_device_lost"            # rtl_sdr lost the dongle: rail or USB dropped
DROP_CAPTURE_EXIT = "sdr_capture_exit"          # rtl_sdr stopped with nothing that says why
DROP_READ_ERROR = "sdr_read_error"              # reading the capture pipe failed
DROP_READ_STALL = "sdr_read_stall"              # the capture is running but no samples arrive
DROP_SQUELCH = "sdr_squelch_closed"             # the squelch shut while listening (not a fault)
DROP_SINK_STALL = "sdr_audio_sink_stalled"      # the sound output stopped taking audio
DROP_SINK_EXIT = "sdr_audio_sink_exited"        # the sound player exited
DROP_RECOVERED = "sdr_recovered"                # the capture came back by itself
DROP_AUDIO_RESTARTED = "sdr_audio_restarted"    # the sound output was restarted by the app
DROP_GAVE_UP = "sdr_gave_up"                    # the dongle did not return in time, or the sound kept failing
DROP_KEYS = (DROP_DEVICE_LOST, DROP_CAPTURE_EXIT, DROP_READ_ERROR, DROP_READ_STALL, DROP_SQUELCH,
             DROP_SINK_STALL, DROP_SINK_EXIT, DROP_RECOVERED, DROP_AUDIO_RESTARTED, DROP_GAVE_UP)
DROP_TEXT = {
    DROP_DEVICE_LOST: "SDR lost: rail or USB dropped, waiting for it to return",
    DROP_CAPTURE_EXIT: "SDR capture stopped unexpectedly, restarting it",
    DROP_READ_ERROR: "SDR read failed, restarting the capture",
    DROP_READ_STALL: "SDR stalled: no samples from the dongle, restarting it",
}
DROP_CAUSE = {
    DROP_DEVICE_LOST: "rail or USB had dropped",
    DROP_CAPTURE_EXIT: "the capture had stopped",
    DROP_READ_ERROR: "a read had failed",
    DROP_READ_STALL: "the samples had stalled",
}
SQUELCHED_TEXT = "Squelched: signal below threshold"
DROP_RETRY_MAX_S = 5.0          # the longest gap between attempts to reopen a dongle that was working
DROP_GIVE_UP_S = 300.0          # stop trying after this long; a retune asks again
DROP_STALL_S = 2.0              # a running capture with no spectrum for this long has stalled
DROP_FIRST_STALL_S = 4.0        # the same, for a capture that has not delivered its first spectrum yet
DROP_AWAY_S = 1.0               # a caller that was away this long cannot tell a stall from its own absence
DROP_NOTE_S = 10.0              # how long "SDR back" stays on the status line
AUDIO_STALL_S = 3.0             # one write to the sound player blocked this long: the output has stalled
AUDIO_RESTARTS_MAX = 5          # restarts of the sound player before the app stops and says so
AUDIO_SETTLED_S = 20.0          # a player that has run this long is working: forget earlier restarts


def drop_backoff(failures, most=DROP_RETRY_MAX_S):
    """Seconds to wait before attempt number `failures` + 1: half a second, doubling, up to `most`."""
    return min(float(most), 0.5 * (2 ** max(0, min(int(failures), 16) - 1)))


def terminate_process(proc, timeout=0.5):
    """Stop a child, always reap it and close its pipes. Safe to call twice."""
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=timeout)
        else:
            proc.wait(timeout=0)
    except (OSError, subprocess.TimeoutExpired, AttributeError) as exc:
        debug(f"SDR: could not reap pid {getattr(proc, 'pid', '?')}: {exc}")
    finally:
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if pipe:
                    pipe.close()
            except (OSError, ValueError, AttributeError):
                pass


def _shutdown_ref(ref):
    sdr = ref()
    if sdr is not None:
        sdr.shutdown()

SNR_SEGMENT = 512
SNR_SEGMENTS = 8

# How much the very centre bin must stand over its near neighbours to be read as a
# narrow DC spike rather than a genuine centred signal (shared with the GUI smoother).
DC_SPIKE_RATIO = 4.0            # ~6 dB


def local_noise_power(np, power, center_idx, half, guard=2, ref=None):
    """Estimated noise power beside a channel, in the same linear units as `power`.

    Takes the mean of the bins in two reference windows that sit just outside the channel
    (`center_idx` +- `half`), separated from it by a `guard` gap that skips the receive-filter
    skirt and the immediate neighbours. The channel itself and the DC / centre bin are therefore
    excluded, so a signal in the channel - or a neighbour - does not inflate the floor. Falls back
    to the whole spectrum's mean when there is no room for the local windows.
    """
    n = len(power)
    if n == 0:
        return 0.0
    if ref is None:
        ref = max(4, int(half) * 2)
    lo_edge = int(center_idx) - int(half) - int(guard)
    hi_edge = int(center_idx) + int(half) + int(guard)
    left = power[max(0, lo_edge - ref):max(0, lo_edge)]
    right = power[min(n, hi_edge + 1):min(n, hi_edge + 1 + ref)]
    means = [float(w.mean()) for w in (left, right) if len(w)]
    if not means:
        return float(power.mean())
    # The quieter of the two sides: an average (not a low percentile) so pure noise reads near 0,
    # while taking the min keeps a signal that only leaks into one side out of the floor.
    return min(means)


def channel_above_noise_db(np, power, center_idx, half, guard=2, ref=None):
    """Mean channel power above the estimated local noise floor, in dB.

    `power` is linear power per FFT bin with the tuned frequency at `center_idx`; the channel
    spans `center_idx` +- `half` bins. The noise reference comes from local_noise_power (regions
    beside the channel), so the reading is an honest "channel power above estimated noise". The
    GUI signal meter and the antenna comparison share this one function so they can never disagree.
    """
    n = len(power)
    if n == 0:
        return 0.0
    lo = max(0, int(center_idx) - int(half))
    hi = min(n, int(center_idx) + int(half) + 1)
    if hi <= lo:
        return 0.0
    chan = float(np.mean(power[lo:hi])) + 1e-12
    floor = local_noise_power(np, power, center_idx, half, guard, ref) + 1e-12
    return 10.0 * np.log10(chan / floor)


def channel_snr_db(x, sample_rate, if_bw_hz, segment=SNR_SEGMENT, segments=SNR_SEGMENTS):
    """Signal to noise of the channel at 0 Hz in a block of complex IQ.

    The block must already be shifted so the tuned frequency sits at 0 Hz.
    Averages a few short FFTs from the start of the block (bounded cost),
    takes the mean power of the bins inside +-if_bw_hz/2 and compares it with
    the noise floor of the same spectrum, the 20th percentile of the per-bin
    power, as the panel's noise_floor does. Returns dB over noise per bin,
    so noise alone reads near 0 and a signal outside the channel does not count.
    """
    _require_numpy()
    x = np.asarray(x)
    n = int(segment)
    count = min(int(segments), len(x) // n)
    if count < 1:
        n = len(x)
        count = 1
    if n < 8:
        return 0.0
    window = np.hanning(n)
    block = x[:n * count].reshape(count, n) * window
    power = np.mean(np.abs(np.fft.fft(block, axis=1)) ** 2, axis=0)
    freqs = np.abs(np.fft.fftfreq(n, d=1.0 / float(sample_rate)))
    inside = freqs <= max(float(if_bw_hz) / 2.0, float(sample_rate) / n)
    floor = float(np.percentile(power, 20)) + 1e-12
    chan = float(np.mean(power[inside])) + 1e-12
    return 10.0 * np.log10(chan / floor)


def measure_carrier_offset_hz(np, power, sample_rate, search_hz=None):
    """Offset in Hz of the strongest bin from the centre of a power spectrum.

    `power` is linear power per FFT bin with DC/centre in the middle (fftshifted). Only bins
    within +-search_hz of the centre are considered, so a strong wanted carrier near the tuned
    frequency is found rather than a distant signal. Returns (offset_hz, snr_db): offset is
    positive when the carrier sits above the centre, and snr_db is how far the peak stands over
    the local noise, so the caller can reject a weak/absent carrier.
    """
    n = len(power)
    if n < 4:
        return 0.0, 0.0
    center = n // 2
    bin_hz = float(sample_rate) / n
    if search_hz is None:
        span = n // 2
    else:
        span = max(1, int(round(float(search_hz) / bin_hz)))
    lo = max(0, center - span)
    hi = min(n, center + span + 1)
    window = power[lo:hi]
    k = int(np.argmax(window)) + lo
    offset_hz = (k - center) * bin_hz
    floor = float(np.percentile(power, 25)) + 1e-12
    snr_db = 10.0 * np.log10(float(power[k]) / floor)
    return offset_hz, snr_db


def propose_ppm(offset_hz, hw_freq_hz, current_ppm):
    """New ppm correction that would move a carrier seen `offset_hz` off centre back to it.

    rtl_sdr's -p adds a positive ppm to tune higher, so a carrier that appears above the centre
    (offset_hz > 0) means the tuner is running low and the correction must increase. Returns the
    current ppm plus offset_hz / hw_freq_hz in parts per million, rounded.
    """
    hw_freq_hz = float(hw_freq_hz)
    if hw_freq_hz <= 0.0:
        return int(round(current_ppm))
    return int(round(current_ppm + (float(offset_hz) / hw_freq_hz) * 1e6))


# ---- stations on a channel raster -----------------------------------------------------------------
# A broadcast FM station is a hump some 150 kHz wide whose strongest bin wanders with the programme, so
# the tallest bin says only roughly where the station is: rounding it to the raster lands one channel
# off whenever the modulation happens to sit near the edge of the hump. Measuring the power in each
# raster channel instead, the way a fixed channel plan such as CB is read, puts a station on its own
# channel.
RASTER_RISE_DB = 4.0            # a raster channel this far over the noise carries a station
RASTER_STANDOUT_DB = 2.0        # and stands this far over the average of the channels either side
RASTER_EDGE = 0.04              # the outer part of a capture, where the tuner's own filter rolls off
STEADY_BLEND = 0.3              # how much of each new spectrum goes into the running average


def raster_stations(spectrum, center_mhz, sample_rate, low_mhz, high_mhz, raster_mhz=0.1, levels=None):
    """The stations in one captured spectrum, each on its raster channel: [{"freq_mhz", "db"}], low to high.

    `spectrum` is dB per FFT bin with the tuned centre in the middle. A channel counts when its average
    power stands RASTER_RISE_DB over the noise, is the strongest of itself and the channel either side,
    and stands RASTER_STANDOUT_DB over the average of those two, so the skirts of a strong station are
    not reported as stations of their own. A channel at the edge of the capture, whose neighbour cannot
    be measured, is left for a capture that sees all of it. "db" is the strongest bin in the channel,
    read from `levels` (the newest spectrum) when given, in the spectrum's own dB.
    Returns None when the spectrum is too coarse to measure a channel.
    """
    n = len(spectrum) if spectrum else 0
    if n < 64 or center_mhz is None or not sample_rate or raster_mhz <= 0:
        return None
    bin_mhz = sample_rate / 1e6 / n
    if raster_mhz / bin_mhz < 4:
        return None
    levels = spectrum if levels is None or len(levels) != n else levels
    power = [10.0 ** (v / 10.0) for v in spectrum]
    mid = n // 2
    # The dongle's own spike at the very centre is not a station.
    side = (power[mid - 3] + power[mid - 2] + power[mid + 2] + power[mid + 3]) / 4.0
    for j in (mid - 1, mid, mid + 1):
        power[j] = min(power[j], side)
    sums = [0.0]
    for value in power:
        sums.append(sums[-1] + value)
    first, last = int(n * RASTER_EDGE), n - int(n * RASTER_EDGE)       # the trusted bins: [first, last)

    block = max(4, n // 64)
    blocks = sorted((sums[i + block] - sums[i]) / block for i in range(first, last - block + 1, block))
    noise = blocks[int(len(blocks) * 0.2)] if blocks else 0.0
    if noise <= 0.0:
        return None
    noise_db = 10.0 * math.log10(noise)

    def edge(k):
        return int(round(((k - 0.5) * raster_mhz - center_mhz) / bin_mhz)) + mid

    def cell(k):
        a, b = edge(k), edge(k + 1)
        if a < first or b > last or b <= a:
            return None
        return 10.0 * math.log10(max((sums[b] - sums[a]) / (b - a), 1e-30))

    k_low = int(math.ceil(low_mhz / raster_mhz - 1e-6))
    k_high = int(math.floor(high_mhz / raster_mhz + 1e-6))
    found = []
    for k in range(k_low, k_high + 1):
        here = cell(k)
        if here is None or here - noise_db < RASTER_RISE_DB:
            continue
        left = cell(k - 1) if k > k_low else None
        right = cell(k + 1) if k < k_high else None
        if (left is None and k > k_low) or (right is None and k < k_high):
            continue                            # at the edge of the capture: the next one sees all of it
        if (left is not None and here <= left) or (right is not None and here < right):
            continue
        beside = [v for v in (left, right) if v is not None]
        if beside and here - sum(beside) / len(beside) < RASTER_STANDOUT_DB:
            continue
        found.append({"freq_mhz": round(k * raster_mhz, 6), "db": float(max(levels[edge(k):edge(k + 1)]))})
    return found


# ---- Channel DSP ----------------------------------------------------------
#
# The old audio path frequency-shifted the tuned signal to 0 Hz and ran the FM/AM
# detector at the full 2.4 MS/s, then low-pass filtered with a 101-tap FIR and threw
# away 49 of every 50 samples. A 10 kHz channel therefore competed with 2.4 MHz of
# noise and any louder signal in the window captured the detector.
#
# The helpers below build a proper channel: a windowed-sinc low-pass whose length is
# set by the transition width, applied and decimated in stages so the demodulator only
# ever sees the wanted channel. Everything is a pure numpy function or a small state
# object so it can be unit tested on a machine with no dongle and no PyQt.
#
# Supported R820T tuner gains in dB (the set rtl_sdr snaps to); the highest is ~49.6.
R820T_GAINS_DB = (
    0.0, 0.9, 1.4, 2.7, 3.7, 7.7, 8.7, 12.5, 14.4, 15.7, 16.6, 19.7, 20.7, 22.9,
    25.4, 28.0, 29.7, 32.8, 33.8, 36.4, 37.2, 38.6, 40.2, 42.1, 43.4, 43.9, 44.5,
    48.0, 49.6,
)
RF_GAIN_MAX_DB = R820T_GAINS_DB[-1]
RF_GAIN_MODES = ("auto", "manual", "weak")


def snap_rf_gain_db(value):
    """Nearest supported R820T gain in dB to the requested value."""
    try:
        want = float(value)
    except (TypeError, ValueError):
        return RF_GAIN_MAX_DB
    want = max(0.0, min(RF_GAIN_MAX_DB, want))
    return min(R820T_GAINS_DB, key=lambda g: abs(g - want))


def lowpass_taps(np, cutoff_hz, rate_hz, trans_hz, max_taps=301, numtaps=None):
    """Windowed-sinc (Hamming) low-pass. Length grows with how sharp the skirt must be
    (narrow transition -> more taps), capped so a block stays cheap on the uConsole. Pass
    `numtaps` to force an exact length (used so a decimator's taps divide its factor)."""
    cutoff_hz = max(1.0, float(cutoff_hz))
    trans_hz = max(1.0, float(trans_hz))
    nyq = rate_hz / 2.0
    cutoff_hz = min(cutoff_hz, 0.98 * nyq)
    if numtaps is not None:
        n = max(3, int(numtaps))
    else:
        # Hamming window rule of thumb: ~3.3 * rate / transition, rounded up to an odd count.
        n = int(np.ceil(3.3 * rate_hz / trans_hz))
        n = max(15, min(int(max_taps), n))
        if n % 2 == 0:
            n += 1
    fc = cutoff_hz / nyq            # 0..1 (fraction of Nyquist)
    m = np.arange(n) - (n - 1) / 2.0
    taps = fc * np.sinc(fc * m)
    taps *= np.hamming(n)
    taps = taps / np.sum(taps)
    return taps.astype(np.float64)


def _aa_taps(np, cutoff_hz, rate_hz, trans_hz, factor, max_taps=301):
    """Anti-alias FIR for a decimator, with its length chosen so that (len - 1) is a
    multiple of the decimation factor. That lets the polyphase decimator line its output
    grid up with the sample stream, so scipy and the numpy fallback produce identical,
    click-free, continuous output."""
    factor = max(1, int(factor))
    base = len(lowpass_taps(np, cutoff_hz, rate_hz, trans_hz, max_taps=max_taps))
    k = max(1, round((base - 1) / factor))
    n = factor * k + 1
    return lowpass_taps(np, cutoff_hz, rate_hz, trans_hz, numtaps=n)


def decimation_stages(total, prefer=(5, 4, 3, 2)):
    """Factor an integer decimation into a few stages, biggest first, e.g. 50 -> [5, 5, 2]
    becomes [5, 5, 2]; 50 -> we want [10, 5] so 10 is allowed too."""
    total = int(total)
    if total <= 1:
        return [1]
    stages = []
    remaining = total
    for f in (10,) + tuple(prefer):
        while remaining % f == 0 and remaining > 1:
            stages.append(f)
            remaining //= f
    if remaining > 1:
        stages.append(remaining)
    return stages or [total]


_OSC_TABLE_BITS = 12                 # 4096-entry sine table; phase step rounded to a bin
_osc_table_cache = {}


def osc_table(np):
    """A cached complex exponential lookup table, so a frequency shift costs an index and a
    gather instead of a transcendental np.exp over millions of samples a second."""
    size = 1 << _OSC_TABLE_BITS
    tab = _osc_table_cache.get(size)
    if tab is None or type(tab).__module__ != type(np.empty(0)).__module__:
        k = np.arange(size)
        tab = np.exp(1j * 2 * np.pi * k / size).astype(np.complex64)
        _osc_table_cache[size] = tab
    return tab


def nco(np, phase_turns, frac_per_sample, count, dtype=None):
    """Complex oscillator by table lookup. phase_turns and frac are in turns (cycles), not
    radians. Returns (osc, next_phase_turns) with the phase carried across blocks so there
    is no click at a block edge."""
    tab = osc_table(np)
    size = tab.shape[0]
    n = np.arange(count)
    phase = phase_turns + frac_per_sample * n
    idx = (phase * size).astype(np.int64) & (size - 1)
    osc = tab[idx]
    if dtype is not None and osc.dtype != dtype:
        osc = osc.astype(dtype)
    next_phase = (phase_turns + frac_per_sample * count) % 1.0
    return osc, next_phase


def _have_upfirdn():
    try:
        from scipy.signal import upfirdn        # noqa: F401
        return True
    except Exception:
        return False


class _Decimator:
    """A proper polyphase FIR decimator: a windowed-sinc anti-alias low-pass followed by
    decimation, computing ONLY the kept output samples so it is efficient, with real
    anti-aliasing (unlike a boxcar, whose sinc skirts fold aliases into the audio and
    dulled the sound).

    scipy.signal.upfirdn does the polyphase filtering in C at the output rate; a windowed-
    sinc np.convolve path is the fallback if scipy is ever missing (still a proper FIR, not
    a boxcar - only less efficient). The anti-alias taps are built so (len - 1) is a
    multiple of the factor, so both paths share one sample grid.

    State across blocks: the last (len-1) input samples (filter history) and any input
    samples left over when the block is not a whole multiple of the factor. This keeps the
    stream continuous and click free."""

    def __init__(self, np, taps, factor):
        self.np = np
        self.taps = np.asarray(taps, dtype=np.float64)
        self.L = len(self.taps)
        self.factor = int(factor)
        # (L-1) must be a multiple of the factor so the output grid aligns to the stream
        if self.factor > 1 and (self.L - 1) % self.factor != 0:
            raise ValueError("decimator taps length must satisfy (len-1) %% factor == 0")
        self._upfirdn = None
        if _have_upfirdn():
            from scipy.signal import upfirdn
            self._upfirdn = upfirdn
        self.reset()

    def reset(self):
        self._hist = None          # last L-1 input samples (filter context)
        self._rem = None           # input samples carried to keep blocks a multiple of M

    def process(self, x):
        np = self.np
        M, L = self.factor, self.L
        if self._hist is None:
            self._hist = np.zeros(L - 1, dtype=x.dtype)
        if self._rem is not None and len(self._rem):
            x = np.concatenate([self._rem, x])
        if M > 1:
            n = (len(x) // M) * M
            self._rem = x[n:]
        else:
            n = len(x)
            self._rem = x[:0]
        if n == 0:
            return x[:0]
        core = x[:n]
        buf = np.concatenate([self._hist, core])      # L-1 context + n new samples
        self._hist = buf[-(L - 1):] if L > 1 else buf[:0]
        if self._upfirdn is not None and M > 1:
            # y[j] = full_conv(buf, taps)[j*M]; the clean region starts at conv index L-1,
            # which is a multiple of M by construction -> grid index (L-1)//M.
            y = self._upfirdn(self.taps, buf, 1, M)
            start = (L - 1) // M
            out = y[start:start + n // M]
        else:
            yv = np.convolve(buf, self.taps, mode="valid")   # length n, conv index L-1..
            out = yv[::M] if M > 1 else yv
        return out.astype(x.dtype, copy=False)


class _FirDecimator:
    """A low-pass FIR followed by decimation, with filter and decimation-phase state kept
    across blocks so a continuous stream stays glitch free."""

    def __init__(self, np, taps, factor):
        self.np = np
        self.taps = taps
        self.factor = int(factor)
        self.reset()

    def reset(self):
        self._tail = None
        self._phase = 0            # samples into the current decimation period at block start

    def process(self, x):
        np = self.np
        L = len(self.taps)
        if self._tail is None:
            self._tail = np.zeros(L - 1, dtype=x.dtype)
        buf = np.concatenate([self._tail, x])
        self._tail = buf[-(L - 1):] if L > 1 else buf[:0]
        # np.convolve dispatches to an optimised C routine; a strided polyphase matmul here
        # is actually slower because the sliding-window view has to be materialised.
        y = np.convolve(buf, self.taps, mode="valid")   # one output per input sample
        if self.factor <= 1:
            return y
        first = (-self._phase) % self.factor
        out = y[first::self.factor]
        self._phase = (self._phase + len(y)) % self.factor
        return out


class ChannelDSP:
    """Frequency shift -> staged channel filter + decimation -> complex channel at a
    low rate, for one tuning/mode/width. Rebuilt whenever any of those change.

    process(iq) takes raw complex IQ at in_rate and returns the complex channel at
    out_rate (the tuned signal centred at 0 Hz, band limited to the channel)."""

    def __init__(self, np, in_rate, out_rate, passband_hz, stop_hz, offset_hz=0.0,
                 sideband=None):
        self.np = np
        self.in_rate = float(in_rate)
        self.offset_hz = float(offset_hz)
        self.sideband = sideband          # None, 'usb' or 'lsb' for a one-sided channel
        total = max(1, int(round(in_rate / out_rate)))
        self.out_rate = in_rate / total
        self.stages = []
        # Proper polyphase FIR decimation, staged (e.g. 2.4 MS/s -> /10 -> 240 kHz -> /5 ->
        # 48 kHz). Each stage anti-aliases with a real windowed-sinc skirt; the final stage
        # sets the channel selectivity. All of it runs at the output rate (polyphase), so it
        # is both clean and cheap.
        seq = decimation_stages(total) or [1]
        rate = in_rate
        for idx, f in enumerate(seq):
            next_rate = rate / f
            if idx == len(seq) - 1:
                # final stage sets the real selectivity of the channel
                cut = passband_hz
                trans = max(stop_hz - passband_hz, passband_hz * 0.3, 200.0)
            else:
                # Intermediate stages only have to keep the bands that would alias INTO the
                # final channel out; the final stage does the sharp selectivity. So keep the
                # passband well above the channel and use a wide transition: the Hamming
                # stopband is still deep long before the first alias zone (~input rate minus
                # the channel), and a wide transition means far fewer taps -> cheap.
                cut = 0.4 * next_rate
                trans = 0.3 * next_rate
            taps = _aa_taps(np, cut, rate, trans, f)
            self.stages.append(_Decimator(np, taps, f))
            rate = next_rate
        self._bandpass = None
        if sideband in ("usb", "lsb"):
            # one-sided complex band-pass at the channel rate: a low-pass prototype of
            # half the audio width, shifted up (USB) or down (LSB) by that half width, so
            # the pass band is [0, width] or [-width, 0] and real() recovers full audio.
            half = passband_hz
            proto = lowpass_taps(np, half, self.out_rate, max(half * 0.4, 150.0))
            m = np.arange(len(proto)) - (len(proto) - 1) / 2.0
            sign = 1.0 if sideband == "usb" else -1.0
            shift = np.exp(1j * 2 * np.pi * sign * half * m / self.out_rate)
            self._bandpass = (proto * shift).astype(np.complex64)
            self._bp_tail = None
        self._phase_turns = 0.0

    def reset(self):
        for st in self.stages:
            st.reset()
        self._phase_turns = 0.0
        if self._bandpass is not None:
            self._bp_tail = None

    def process(self, iq):
        np = self.np
        x = iq
        # frequency shift (table NCO; -offset to bring the channel to 0 Hz)
        frac = -self.offset_hz / self.in_rate
        if frac != 0.0:
            osc, self._phase_turns = nco(np, self._phase_turns, frac, len(x), dtype=x.dtype)
            x = x * osc
        for st in self.stages:
            x = st.process(x)
            if len(x) == 0:
                return x
        if self._bandpass is not None:
            if self._bp_tail is None:
                self._bp_tail = np.zeros(len(self._bandpass) - 1, dtype=x.dtype)
            buf = np.concatenate([self._bp_tail, x])
            self._bp_tail = buf[-(len(self._bandpass) - 1):]
            x = np.convolve(buf, self._bandpass, mode="valid")
        return x


# Playback levels. Detectors are normalised so full deviation reaches ~1.0; the volume
# ladder defaults to 20 dB (x10). AUDIO_NOMINAL_LEVEL is the fixed gain for broadcast FM
# (gqrx-style): full deviation -> ~0.9 at the default volume, with programme RMS landing
# around 0.14-0.18 and headroom before the limiter. NFM deviation varies a lot station to
# station, so NFM gets a slow AGC on top aiming for a healthy RMS.
AUDIO_NOMINAL_LEVEL = 0.09
AUDIO_NFM_TARGET_RMS = 0.015          # pre-volume RMS target; x10 default volume -> ~0.15 RMS
AUDIO_NFM_AGC_RANGE_DB = 12.0         # how far the NFM AGC may trim around the fixed nominal
AUDIO_NFM_AGC_ATTACK_S = 0.015        # gain comes down fast when the signal gets louder
AUDIO_NFM_AGC_RELEASE_S = 0.4         # and rises slowly when it gets quieter
AUDIO_LIMIT_THRESH = 0.7              # soft limiter: linear below this...
AUDIO_LIMIT_CEIL = 0.95              # ...tanh knee compressing up to this ceiling
SQUELCH_FADE_S = 0.007               # 5-10 ms fade in/out so squelch does not click

WAVE_BARS = 12                              # how many levels the shape of the sound is given in
HEARD_SNR_DB = 8.0                   # over the noise, before it counts as a station and not hiss


def soft_limit(np, x, thresh=AUDIO_LIMIT_THRESH, ceil=AUDIO_LIMIT_CEIL):
    """Soft limiter: pass through below `thresh`, then a tanh knee that compresses peaks up
    to `ceil` instead of the hard clip that made over-deviation and tails rasp."""
    if len(x) == 0:
        return x
    ax = np.abs(x)
    over = ax > thresh
    if not np.any(over):
        return x
    y = np.array(x, dtype=np.float32, copy=True)
    knee = ceil - thresh
    y[over] = np.sign(x[over]) * (thresh + knee * np.tanh((ax[over] - thresh) / knee))
    return y


def fm_discriminate(np, x, last_sample, rate_hz, deviation_hz):
    """Quadrature FM/NFM detector. Returns (audio, new_last_sample). Audio is scaled by
    the channel rate and the expected deviation so NFM (small deviation) and WFM (large
    deviation) come out at a comparable loudness instead of NFM being ~30 dB quieter."""
    if last_sample is None:
        y = x
    else:
        y = np.concatenate(([last_sample], x))
    prod = y[1:] * np.conj(y[:-1])
    audio = np.angle(prod)
    scale = rate_hz / (2 * np.pi * max(1.0, float(deviation_hz)))
    audio = (audio * scale).astype(np.float32)
    return audio, (x[-1] if len(x) else last_sample)


MORSE_MODES = ("USB", "LSB", "CW")


class SDR:
    # FM broadcast presets (#524). There is no fixed list any more: a fixed list of names is only right for
    # one transmitter area. FM_PRESETS is worked out from the user's saved stations, then what the last FM
    # scan found, then the built-in set (ops_agent.fm_stations) only when the user has turned it on.
    FM_NAMES_CACHE_S = 2.0

    def _fm_lists(self):
        """(step list, named list), read from the saved stores at most every FM_NAMES_CACHE_S seconds."""
        now = time.monotonic()
        scanned = tuple(getattr(self, "fm_scan_found", None) or ())
        cache = getattr(self, "_fm_lists_cache", None)
        if cache and cache[1] == scanned and now - cache[0] < self.FM_NAMES_CACHE_S:
            return cache[2]
        saved = fm_stations.saved_stations()
        builtin = fm_stations.builtin_stations(fm_stations.builtin_enabled())
        lists = (fm_stations.step_list(saved, scanned, builtin), fm_stations.named(saved, builtin))
        self._fm_lists_cache = (now, scanned, lists)
        return lists

    @property
    def FM_PRESETS(self):
        """[(label, MHz)] preset stepping walks. A label is a true name or the frequency itself."""
        override = getattr(self, "_fm_presets_override", None)
        if override is not None:
            return list(override)
        return list(self._fm_lists()[0])

    @FM_PRESETS.setter
    def FM_PRESETS(self, value):
        self._fm_presets_override = None if value is None else list(value)

    def fm_station_name(self, mhz):
        """The saved (or opted-in built-in) name for an FM frequency, or None. Never a guess from a
        neighbouring channel."""
        override = getattr(self, "_fm_presets_override", None)
        names = override if override is not None else self._fm_lists()[1]
        return fm_stations.name_for(mhz, [(n, m) for n, m in names if not fm_stations.is_frequency_label(n, m)])

    def forget_fm_names(self):
        """Drop the cached lists, so a just-saved station or a changed setting shows at once."""
        self._fm_lists_cache = None

    UK_CB_CHANNELS = [
        {"channel": i + 1, "freq_mhz": round(27.60125 + (i * 0.01), 5)}
        for i in range(40)
    ]
    CEPT_CB_CHANNELS = [
        {"channel": 1, "freq_mhz": 26.965},
        {"channel": 2, "freq_mhz": 26.975},
        {"channel": 3, "freq_mhz": 26.985},
        {"channel": 4, "freq_mhz": 27.005},
        {"channel": 5, "freq_mhz": 27.015},
        {"channel": 6, "freq_mhz": 27.025},
        {"channel": 7, "freq_mhz": 27.035},
        {"channel": 8, "freq_mhz": 27.055},
        {"channel": 9, "freq_mhz": 27.065},
        {"channel": 10, "freq_mhz": 27.075},
        {"channel": 11, "freq_mhz": 27.085},
        {"channel": 12, "freq_mhz": 27.105},
        {"channel": 13, "freq_mhz": 27.115},
        {"channel": 14, "freq_mhz": 27.125},
        {"channel": 15, "freq_mhz": 27.135},
        {"channel": 16, "freq_mhz": 27.155},
        {"channel": 17, "freq_mhz": 27.165},
        {"channel": 18, "freq_mhz": 27.175},
        {"channel": 19, "freq_mhz": 27.185},
        {"channel": 20, "freq_mhz": 27.205},
        {"channel": 21, "freq_mhz": 27.215},
        {"channel": 22, "freq_mhz": 27.225},
        {"channel": 23, "freq_mhz": 27.255},
        {"channel": 24, "freq_mhz": 27.235},
        {"channel": 25, "freq_mhz": 27.245},
        {"channel": 26, "freq_mhz": 27.265},
        {"channel": 27, "freq_mhz": 27.275},
        {"channel": 28, "freq_mhz": 27.285},
        {"channel": 29, "freq_mhz": 27.295},
        {"channel": 30, "freq_mhz": 27.305},
        {"channel": 31, "freq_mhz": 27.315},
        {"channel": 32, "freq_mhz": 27.325},
        {"channel": 33, "freq_mhz": 27.335},
        {"channel": 34, "freq_mhz": 27.345},
        {"channel": 35, "freq_mhz": 27.355},
        {"channel": 36, "freq_mhz": 27.365},
        {"channel": 37, "freq_mhz": 27.375},
        {"channel": 38, "freq_mhz": 27.385},
        {"channel": 39, "freq_mhz": 27.395},
        {"channel": 40, "freq_mhz": 27.405},
    ]
    BAND_PROFILES = [
        {"name": "FM BC", "freq_mhz": 98.0, "modulation": "WFM", "if_bw_khz": 200, "range_low_mhz": 87.5, "range_high_mhz": 108.0, "candidate_spacing_mhz": 0.15, "freq_digits": 2, "raster_mhz": 0.1},
        {"name": "Airband", "freq_mhz": 121.5, "modulation": "AM", "if_bw_khz": 8, "range_low_mhz": 118.0, "range_high_mhz": 137.0, "candidate_spacing_mhz": 0.025, "freq_digits": 3},
        {"name": "NOAA WX", "freq_mhz": 162.55, "modulation": "NFM", "if_bw_khz": 12, "range_low_mhz": 162.4, "range_high_mhz": 162.6, "candidate_spacing_mhz": 0.01, "freq_digits": 3},
        {"name": "2m Ham", "freq_mhz": 145.5, "modulation": "NFM", "if_bw_khz": 12, "range_low_mhz": 144.0, "range_high_mhz": 148.0, "candidate_spacing_mhz": 0.025, "freq_digits": 3},
        {"name": "70cm Ham", "freq_mhz": 433.5, "modulation": "NFM", "if_bw_khz": 12, "range_low_mhz": 430.0, "range_high_mhz": 440.0, "candidate_spacing_mhz": 0.025, "freq_digits": 3},
        {"name": "UK CB FM", "freq_mhz": 27.78125, "modulation": "NFM", "if_bw_khz": 10, "range_low_mhz": 27.60125, "range_high_mhz": 27.99125, "candidate_spacing_mhz": 0.01, "freq_digits": 5, "channel_plan": "UK", "gain": "max"},
        {"name": "CEPT CB", "freq_mhz": 27.185, "modulation": "NFM", "if_bw_khz": 10, "range_low_mhz": 26.965, "range_high_mhz": 27.405, "candidate_spacing_mhz": 0.01, "freq_digits": 3, "channel_plan": "CEPT", "gain": "max"},
        {"name": "CB 11m", "freq_mhz": 27.185, "modulation": "AM", "if_bw_khz": 10, "range_low_mhz": 26.9, "range_high_mhz": 27.5, "candidate_spacing_mhz": 0.01, "freq_digits": 3, "gain": "max"},
        {"name": "10m USB", "freq_mhz": 28.4, "modulation": "USB", "if_bw_khz": 3, "range_low_mhz": 28.0, "range_high_mhz": 29.7, "candidate_spacing_mhz": 0.01, "freq_digits": 3},
        {"name": "40m LSB", "freq_mhz": 7.2, "modulation": "LSB", "if_bw_khz": 3, "range_low_mhz": 7.0, "range_high_mhz": 7.3, "candidate_spacing_mhz": 0.005, "freq_digits": 3},
        # UK and EU additions. All receive only, public broadcast or licence free use.
        {"name": "Marine VHF", "freq_mhz": 156.8, "modulation": "NFM", "if_bw_khz": 16, "range_low_mhz": 156.0, "range_high_mhz": 162.025, "candidate_spacing_mhz": 0.025, "freq_digits": 3},
        {"name": "PMR446", "freq_mhz": 446.00625, "modulation": "NFM", "if_bw_khz": 10, "range_low_mhz": 446.0, "range_high_mhz": 446.2, "candidate_spacing_mhz": 0.0125, "freq_digits": 5, "channel_plan": "PMR446"},
        {"name": "Mil Air UHF", "freq_mhz": 243.0, "modulation": "AM", "if_bw_khz": 8, "range_low_mhz": 225.0, "range_high_mhz": 400.0, "candidate_spacing_mhz": 0.025, "freq_digits": 3},
        {"name": "WX Sat 137", "freq_mhz": 137.62, "modulation": "NFM", "if_bw_khz": 40, "range_low_mhz": 137.0, "range_high_mhz": 138.0, "candidate_spacing_mhz": 0.02, "freq_digits": 3},
        {"name": "6m Ham", "freq_mhz": 51.5, "modulation": "NFM", "if_bw_khz": 12, "range_low_mhz": 50.0, "range_high_mhz": 52.0, "candidate_spacing_mhz": 0.025, "freq_digits": 3},
        {"name": "4m Ham", "freq_mhz": 70.45, "modulation": "NFM", "if_bw_khz": 12, "range_low_mhz": 70.0, "range_high_mhz": 70.5, "candidate_spacing_mhz": 0.025, "freq_digits": 3},
        # Short wave and amateur bands below 24 MHz. They only appear when an upconverter makes them tunable.
        {"name": "MW AM", "freq_mhz": 0.693, "modulation": "AM", "if_bw_khz": 9, "range_low_mhz": 0.531, "range_high_mhz": 1.602, "candidate_spacing_mhz": 0.009, "freq_digits": 3},
        {"name": "160m", "freq_mhz": 1.85, "modulation": "LSB", "if_bw_khz": 3, "range_low_mhz": 1.81, "range_high_mhz": 2.0, "candidate_spacing_mhz": 0.005, "freq_digits": 3},
        {"name": "80m LSB", "freq_mhz": 3.65, "modulation": "LSB", "if_bw_khz": 3, "range_low_mhz": 3.5, "range_high_mhz": 3.8, "candidate_spacing_mhz": 0.005, "freq_digits": 3},
        {"name": "SW 49m", "freq_mhz": 6.05, "modulation": "AM", "if_bw_khz": 8, "range_low_mhz": 5.9, "range_high_mhz": 6.2, "candidate_spacing_mhz": 0.005, "freq_digits": 3},
        {"name": "SW 31m", "freq_mhz": 9.6, "modulation": "AM", "if_bw_khz": 8, "range_low_mhz": 9.4, "range_high_mhz": 9.9, "candidate_spacing_mhz": 0.005, "freq_digits": 3},
        {"name": "20m USB", "freq_mhz": 14.2, "modulation": "USB", "if_bw_khz": 3, "range_low_mhz": 14.0, "range_high_mhz": 14.35, "candidate_spacing_mhz": 0.005, "freq_digits": 3},
        {"name": "SW 19m", "freq_mhz": 15.4, "modulation": "AM", "if_bw_khz": 8, "range_low_mhz": 15.1, "range_high_mhz": 15.8, "candidate_spacing_mhz": 0.005, "freq_digits": 3},
        {"name": "15m USB", "freq_mhz": 21.2, "modulation": "USB", "if_bw_khz": 3, "range_low_mhz": 21.0, "range_high_mhz": 21.45, "candidate_spacing_mhz": 0.005, "freq_digits": 3},
    ]
    PMR446_CHANNELS = [
        {"channel": i + 1, "freq_mhz": round(446.00625 + (i * 0.0125), 5)}
        for i in range(16)
    ]

    # Drop-out bookkeeping. Class defaults so an engine built without __init__ still reads them.
    drop_counts = None              # {fixed key: count}, made on first use
    drop_case = None                # the DROP_* key of the drop-out in progress, None while the capture is fine
    drop_since = 0.0
    drop_notice = None              # a line for the panel to show once ("SDR back after 4 s ...")
    _streamed = False               # this engine has delivered a spectrum, so a vanished dongle was really there
    _pan_polled_at = 0.0
    _audio_wanted = False           # the user asked for sound, so a failed output may be restarted
    _audio_restarts = 0
    _audio_resume_at = 0.0
    _audio_started_at = 0.0
    _audio_write_since = 0.0        # when the decoder thread began the write it is in now, 0 between writes

    def __init__(self):
        _require_numpy()
        self.drop_counts = {}
        from . import dongles
        self.receiver_key = dongles.active_key()     # kept for this engine's life: a new choice gets a new engine
        self.upconverter_mhz = load_upconverter_mhz()
        self.rf_gain_mode, self.rf_gain_db = load_rf_gain()
        self.rf_gain_db = snap_rf_gain_db(self.rf_gain_db)
        self.freq_correction_ppm = load_ppm()
        self._dsp = None                 # ChannelDSP for the current tune/mode/width
        self._dsp_plan = None
        self._wfm_audio_dec = None       # audio-rate decimator for WFM
        self.audio_channel_snr = None
        self.duck = 1.0                  # Squelch turns the sound down while somebody is talking to him
        self._ducked = 1.0
        self._wave = ()
        self._heard = (0.0, 0.0)         # (when, how loud) of the last real signal
        self._capture_signature = None   # hardware config the running rtl_sdr was started with
        self.active = False
        self.status_reason = "No RTL-SDR device or tools"
        self.conflict_processes = []
        self.proc = None
        self.freq_mhz = 98.0  # Start at FM radio band
        self.center_mhz = self.freq_mhz  # hardware tuned centre
        self.tune_target_mhz = self.freq_mhz  # UI requested target
        self.audio_target_mhz = self.freq_mhz  # audio target within span
        self.signal_db = None
        self.scan_enabled = False
        self.spectrum = []  # Store recent spectrum data
        self.spectrum_history = []  # For waterfall
        self.max_history = 10
        self.audio_proc = None
        self.audio_enabled = False
        self.paplay_proc = None
        self.audio_thread = None
        self.audio_stop = threading.Event()
        self.demod_running = False
        self.audio_offset_hz = 0.0
        self.audio_phase = 0.0
        self.audio_noise_est = None
        self._audio_last_sample = None
        self._audio_deemph_state = 0.0
        self._nfm_agc_db = 0.0
        self._audio_lp_taps = None
        self._audio_lp_tail = None
        self._audio_hp_sos = None
        self._audio_hp_zi = None
        self._audio_hp_dc = None
        self._audio_hp_hz = None
        self._sq_fade_gain = 1.0
        self.squelch_level = 0  # 0 = off, higher = more aggressive
        self.overview_spectrum = []  # Wider view for navigation
        self.follow_tune = True  # keep tuned freq centred in the overview window
        self.overview_range = 5.0  # MHz window size (what you want visible)
        self.overview_center = 98.0  # will get overwritten on start/tune if follow_tune=True
        self.changing_freq = False  # Flag to pause spectrum during freq changes
        self.pending_freq = None
        self.last_tune_request = 0
        self.tune_delay = 0.25  # seconds
        self.last_spectrum_update = 0
        self.spectrum_interval = 1.0  # seconds
        self.last_line_time = 0
        self.last_scan_start_time = 0
        self.last_scan_restart = 0
        self.min_restart_gap = 0.5
        self.dirty = False
        self.bias_t_enabled = False
        self.rtlsdr_device = os.environ.get("RTLSDR_DEVICE")
        # Per-dongle correction (ops_agent.ppm store) wins over the global sdr_ppm preference;
        # RTLSDR_PPM in the environment wins over both.
        self.freq_correction_ppm = self._ppm_at_start()
        self.scan_low_hz = None
        self.scan_high_hz = None
        self.scan_seek_dir = 0
        self.scan_seek_threshold = -30
        self.audio_gain = 20  # dB
        self.cursor_idx = None
        self.bandwidth_mhz = 1.0
        self.seek_active = False
        self.seek_dir = 0
        self.seek_threshold = -30
        self.modulations = ["WFM", "FM", "NFM", "AM", "DSB", "USB", "LSB", "CW"]
        self.mod_index = 0
        self.modulation = self.modulations[0]
        self.if_bandwidths = {
            "WFM": 200,
            "FM": 150,
            "NFM": 12,
            "AM": 10,
            "DSB": 6,
            "USB": 3,
            "LSB": 3,
            "CW": 1,
        }
        self.if_bw_khz = self.if_bandwidths[self.modulation]
        self.mode_bw_khz = {}           # per-mode IF bandwidth the user has chosen (kHz); persisted
        self.panadapter_proc = None
        self.panadapter_fd = None
        self.panadapter_lock_fd = None  # shared per device dongle lock, held while rtl_sdr runs
        self.panadapter_start_time = 0.0
        self.retune_start_time = 0.0
        self.retune_watchdog_fired = False
        self.fft_size = 2048
        self.sample_rate = 2400000
        self.audio_rate = 48000
        self.iq_chunk_samples = 24000
        self.audio_decim = max(1, int(self.sample_rate / self.audio_rate))
        self.audio_chunk_bytes = self.iq_chunk_samples * 2
        self.max_iq_buffer_seconds = 0.7
        self.iq_ring = collections.deque(
            maxlen=max(1, int((self.sample_rate * self.max_iq_buffer_seconds) / self.iq_chunk_samples))
        )
        self.iq_lock = threading.Lock()
        self.iq_cond = threading.Condition(self.iq_lock)
        self.last_fft_time = 0
        self.panadapter_interval = 0.2
        self.initial_fft_done = False
        self.last_fft_success_time = 0
        self._iq_buf = bytearray()
        self._audio_buf = bytearray()
        self.iq_recorder = None  # optional recorder.IQWriter; gets the full raw stream
        self.audio_recorder = None  # optional recorder.WavWriter; gets the demodulated audio
        self.recording_error = None
        self.recording_stopped = []  # paths closed by a retune, for the panel to report once
        self.rds_enabled = False  # decode RDS in WFM (Settings); off keeps the WFM path as it was
        self.morse_enabled = True  # decode Morse in USB, LSB and CW
        self._rds = None
        self._morse = None
        self.vor_enabled = False  # VOR bearing in AM (Settings); off keeps the AM path as it was
        self._vor = None
        self.foxhunt = None  # an ops_agent.foxhunt.FoxHunt while the fox hunt view is open
        self.spectrum_center_mhz = None  # centre freq that self.spectrum was captured at
        self._steady = None  # running average of the spectrum (linear power) at one hardware centre
        self._steady_center = None
        self._steady_for = None  # the self.spectrum the average was last folded with
        self.capture_floor_db = None
        self.capture_ceil_db = None
        self.freeze_scale = False
        self.scale_floor_db = None
        self.scale_ceil_db = None
        self.peaks = []
        self.peak_threshold_db = 6.0
        self.peak_prominence_db = 4.0
        self.s_meter_db = None
        self.hold_max = []
        self.hold_decay = 0.995
        self.pending_recenter = True
        self.preset_name = None
        self.band_profile_name = None
        self.station_candidates = []
        self.last_bias_t_error = None
        self.last_error = None  # latest user-facing device or audio problem
        self.link_state = "ok"  # ok | retrying | lost
        self.device_failures = 0
        self.max_device_failures = 6
        self.next_restart_at = 0.0
        self.audio_error = None
        self.squelch_open = True
        self._pan_stderr = None
        self._shut_down = False
        self.band_memory = {}  # band name -> last tuned MHz
        self.last_freq_mhz = None  # where to start next time
        self.last_cb_profile = "UK CB FM"
        self.seek_windows_left = 0
        self._memory_dirty = False
        self._squelch_hang_until = 0.0
        self.squelch_hang_s = 0.25
        self.squelch_hysteresis_db = 1.5

        self._update_audio_offset()
        self._update_audio_filter()
        self._load_band_memory()

        self.conflict_processes = self._detect_conflicts()
        if self.conflict_processes:
            labels = ", ".join(self.conflict_processes[:3])
            self.status_reason = f"Busy: {labels}"
            debug(f"SDR: conflict detected ({labels})")
            log(f"SDR: busy - {labels}")
            return

        atexit.register(_shutdown_ref, weakref.ref(self))

        try:
            result = subprocess.run(
                self._for_receiver(["rtl_test", "-t"]),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                timeout=1
            )
        except FileNotFoundError:
            self.status_reason = "rtl-sdr tools not installed (apt install rtl-sdr)"
            debug("SDR: rtl-sdr tools not found")
            log(f"SDR: {self.status_reason}")
        except subprocess.TimeoutExpired:
            self.status_reason = "RTL-SDR did not respond"
            debug("SDR: rtl_test timed out")
            log("SDR: No device or rtl-sdr tools not installed")
        except OSError as exc:                  # the chosen receiver is not there, or cannot be told apart
            self.status_reason = str(exc)
            log(f"SDR: {self.status_reason}")
        else:
            kind, message = classify_rtl_error(result.stderr, dvb_driver_loaded())
            if kind in ("missing", "dvb", "busy", "permission", "open_failed"):
                self.status_reason = message
                debug(f"SDR: rtl_test reported {kind}")
                log(f"SDR: {message}")
            else:
                self.active = True
                self.status_reason = "RTL-SDR ready"
                debug("SDR: rtl-sdr detected")
                log("SDR: RTL-SDR device detected")

    def _detect_conflicts(self):
        known_names = {
            "readsb",
            "dump1090-fa",
            "dump1090",
            "rtl_tcp",
            "rtl_fm",
            "rtl_433",
            "sdrpp",
            "cubic_sdr",
            "gqrx",
        }
        conflicts = []
        try:
            result = subprocess.run(
                ["ps", "-eo", "comm="],
                capture_output=True,
                text=True,
                timeout=1,
            )
        except Exception:
            return conflicts

        for line in result.stdout.splitlines():
            name = line.strip()
            if name in known_names and name not in conflicts:
                conflicts.append(name)
        return conflicts
    
    def update_overview_window(self, target_freq):
        """Keep tuned frequency centred in the visible spectrum window."""
        if self.follow_tune:
            self.overview_center = float(target_freq)
            return

        window_half = self.overview_range / 2
        window_start = self.overview_center - window_half
        window_end = self.overview_center + window_half

        if target_freq < window_start:
            self.overview_center -= window_half
        elif target_freq > window_end:
            self.overview_center += window_half

    def current_preset(self):
        if not self.FM_PRESETS:
            return None
        return min(self.FM_PRESETS, key=lambda item: abs(item[1] - self.freq_mhz))

    def channel_plan(self, profile=None):
        profile = profile or self.active_band_profile()
        if not profile:
            return []
        plan_name = profile.get("channel_plan")
        if plan_name == "UK":
            return self.UK_CB_CHANNELS
        if plan_name == "CEPT":
            return self.CEPT_CB_CHANNELS
        if plan_name == "PMR446":
            return self.PMR446_CHANNELS
        return []

    def current_channel(self, profile=None):
        channels = self.channel_plan(profile)
        if not channels:
            return None
        nearest = min(channels, key=lambda item: abs(item["freq_mhz"] - self.freq_mhz))
        tolerance = 0.006 if profile and profile.get("channel_plan") == "UK" else 0.01
        if abs(nearest["freq_mhz"] - self.freq_mhz) <= tolerance:
            return nearest
        return nearest

    def current_band_profile(self):
        if not self.BAND_PROFILES:
            return None
        matches = [
            profile for profile in self.BAND_PROFILES
            if profile["modulation"] == self.modulation
        ]
        if not matches:
            matches = self.BAND_PROFILES
        return min(matches, key=lambda item: abs(item["freq_mhz"] - self.freq_mhz))

    def active_band_profile(self):
        if self.band_profile_name:
            for profile in self.BAND_PROFILES:
                if profile["name"] == self.band_profile_name:
                    return profile
        return self.current_band_profile()

    def set_modulation(self, modulation, if_bw_khz=None):
        if modulation not in self.modulations:
            return False
        self.mod_index = self.modulations.index(modulation)
        self.modulation = self.modulations[self.mod_index]
        if if_bw_khz is None:
            # a bare mode switch: reuse the width last chosen for this mode, else its band default
            khz = self.mode_bw_khz.get(self.modulation, self.if_bandwidths[self.modulation])
        else:
            khz = if_bw_khz
        self.if_bw_khz = float(khz)
        self.mode_bw_khz[self.modulation] = self.if_bw_khz
        self.bandwidth_mhz = self.if_bw_khz / 1000.0
        self._update_audio_filter()
        self._reset_audio_dsp()
        self.dirty = True
        return True

    def set_if_bw_khz(self, khz):
        """Set the IF bandwidth for the current mode (kHz) and remember it for that mode. It drives the
        readout, the signal/SNR measurement, seek and scan channel width, and the FM/NFM demod audio
        filter (for WFM/AM/SSB/CW the demod audio bandwidth is a fixed per-mode value)."""
        self.if_bw_khz = float(khz)
        self.bandwidth_mhz = self.if_bw_khz / 1000.0
        self.mode_bw_khz[self.modulation] = self.if_bw_khz
        self._memory_dirty = True
        self._update_audio_filter()
        self._reset_audio_dsp()
        self.dirty = True

    def _load_band_memory(self):
        try:
            with open(SDR_MEMORY_PATH, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            debug(f"SDR: could not read band memory: {exc}")
            return
        last = data.get("last") if isinstance(data, dict) else None
        if isinstance(last, (int, float)) and tune_limits(self.upconverter_mhz)[0] <= last <= tune_limits(self.upconverter_mhz)[1]:
            self.last_freq_mhz = float(last)
        widths = data.get("mode_bw") if isinstance(data, dict) else None
        if isinstance(widths, dict):
            for mode, khz in widths.items():
                if mode in self.modulations and isinstance(khz, (int, float)) and 0.0 < float(khz) <= 1000.0:
                    self.mode_bw_khz[mode] = float(khz)
        saved = data.get("bands") if isinstance(data, dict) else None
        if not isinstance(saved, dict):
            return
        for profile in self.BAND_PROFILES:
            freq = saved.get(profile["name"])
            if isinstance(freq, (int, float)) and self._in_profile_range(profile, freq):
                self.band_memory[profile["name"]] = float(freq)

    def save_band_memory(self):
        if not self._memory_dirty:
            return
        tmp = SDR_MEMORY_PATH + ".tmp"
        try:
            os.makedirs(os.path.dirname(SDR_MEMORY_PATH), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump({"bands": self.band_memory, "last": self.last_freq_mhz,
                           "mode_bw": self.mode_bw_khz}, handle, indent=2)
            os.replace(tmp, SDR_MEMORY_PATH)
            self._memory_dirty = False
        except OSError as exc:
            debug(f"SDR: could not save band memory: {exc}")

    @staticmethod
    def _in_profile_range(profile, freq_mhz):
        return profile["range_low_mhz"] - 1e-9 <= freq_mhz <= profile["range_high_mhz"] + 1e-9

    def _remember_frequency(self, freq_mhz):
        if self.last_freq_mhz is None or abs(self.last_freq_mhz - freq_mhz) > 1e-9:
            self.last_freq_mhz = round(float(freq_mhz), 6)
            self._memory_dirty = True
        profile = self.active_band_profile()
        if not profile or not self._in_profile_range(profile, freq_mhz):
            return
        if abs(self.band_memory.get(profile["name"], -1.0) - freq_mhz) > 1e-9:
            self.band_memory[profile["name"]] = round(float(freq_mhz), 6)
            self._memory_dirty = True

    def tune_limits(self):
        return tune_limits(self.upconverter_mhz)

    def hw_mhz(self, shown_mhz):
        """What the dongle is told to tune to: the real frequency plus any upconverter offset."""
        return shown_mhz + self.upconverter_mhz

    def band_profiles(self):
        """The bands you can actually tune right now, so short wave only shows with an upconverter."""
        low, high = self.tune_limits()
        return [p for p in self.BAND_PROFILES if low <= p["freq_mhz"] <= high]

    def set_upconverter(self, mhz, bias_ok=False):
        """Set the upconverter offset (0 for none), remember it, and retune so it takes effect."""
        try:
            mhz = round(float(mhz), 6)
        except (TypeError, ValueError):
            return False
        if not (0.0 <= mhz <= MAX_UPCONVERTER_MHZ):
            return False
        self.upconverter_mhz = mhz
        save_upconverter_mhz(mhz, bias_ok)
        if self.bias_t_enabled and self.bias_problem():
            self.set_bias_t(False)
        low, high = self.tune_limits()
        target = self.pending_freq if self.pending_freq is not None else self.freq_mhz
        if not (low <= target <= high):
            target = HF_START_MHZ if mhz > 0 else 98.0
            self.apply_startup_profile(target)
        self.request_tune(target, recenter=True)
        return True

    def set_rf_gain_mode(self, mode, gain_db=None):
        """Pick how the tuner gain is set: 'auto' (AGC), 'manual' (a chosen dB) or 'weak'
        (maximum gain, for weak-signal work). Remembers it and restarts capture so the new
        gain takes effect even though the frequency has not moved."""
        mode = str(mode).lower()
        if mode not in RF_GAIN_MODES:
            return False
        self.rf_gain_mode = mode
        if gain_db is not None:
            self.rf_gain_db = snap_rf_gain_db(gain_db)
        save_rf_gain(self.rf_gain_mode, self.rf_gain_db)
        # re-queue the current frequency: apply_pending_tune restarts on the signature change
        target = self.pending_freq if self.pending_freq is not None else self.freq_mhz
        self.request_tune(target, recenter=False)
        return True

    def set_rf_gain_db(self, gain_db):
        """Set a manual tuner gain in dB (snapped to a supported R820T step) and select
        manual mode."""
        self.rf_gain_db = snap_rf_gain_db(gain_db)
        return self.set_rf_gain_mode("manual", self.rf_gain_db)

    def ppm_device_key(self):
        """Key this dongle's ppm is stored under (shared with the CLI via ppm.device_key)."""
        from . import ppm as ppm_mod
        return ppm_mod.device_key(self)

    def _ppm_at_start(self):
        from . import ppm as ppm_mod
        try:
            return ppm_mod.ppm_at_start(self.ppm_device_key(), fallback=load_ppm())
        except Exception:  # a broken store must never stop the engine starting
            return load_ppm()

    def _store_ppm(self, ppm, source):
        from . import ppm as ppm_mod
        try:
            return ppm_mod.PpmStore().set(self.ppm_device_key(), ppm, source=source)
        except Exception:
            return False

    def set_ppm(self, ppm, source="manual"):
        """Set the oscillator correction in whole ppm, persist it (globally and for this dongle in
        the per-device ppm store, tagged with `source`) and restart capture so the
        new -p takes effect (it is part of the hardware signature). The displayed channel
        frequency is untouched: this only corrects the dongle's crystal, not the readout."""
        try:
            ppm = int(round(float(ppm)))
        except (TypeError, ValueError):
            return False
        ppm = max(-MAX_PPM, min(MAX_PPM, ppm))
        if ppm == self.freq_correction_ppm:
            return True
        self.freq_correction_ppm = ppm
        from . import dongles
        if self.receiver_key in (None, dongles.ONBOARD):
            save_ppm(ppm)
        self._store_ppm(ppm, source)
        target = self.pending_freq if self.pending_freq is not None else self.freq_mhz
        self.request_tune(target, recenter=False)
        return True

    def calibrate_ppm(self):
        """Measure the residual offset of the strongest carrier near the tuned frequency in the
        current spectrum, propose a new ppm from it and apply it. Returns
        (old_ppm, new_ppm, offset_hz, snr_db), or None when there is no usable spectrum or no
        clear carrier. Calibrate in bypass (no upconverter) on a strong, stable station (an FM
        broadcast carrier); the caller re-measures afterwards to confirm the offset shrank."""
        if not self.spectrum:
            return None
        power = np.asarray([10.0 ** (v / 10.0) for v in self.spectrum], dtype=np.float64)
        # self.spectrum is already fftshifted (DC in the middle) in read_panadapter.
        offset_hz, snr = measure_carrier_offset_hz(
            np, power, self.sample_rate, search_hz=self.sample_rate * 0.2)
        if snr < 10.0:
            return None
        center = self.center_mhz if self.center_mhz is not None else self.freq_mhz
        hw_freq_hz = self.hw_mhz(center) * 1e6
        old = self.freq_correction_ppm
        new = propose_ppm(offset_hz, hw_freq_hz, old)
        new = max(-MAX_PPM, min(MAX_PPM, new))
        self.set_ppm(new, source="carrier")
        return old, new, offset_hz, snr

    def effective_rf_gain_db(self):
        """The gain the tuner will actually use for the current mode, or None for AGC."""
        if self.rf_gain_mode == "auto":
            return None
        if self.rf_gain_mode == "weak":
            return RF_GAIN_MAX_DB
        return self.rf_gain_db

    def _rf_gain_arg(self):
        """The rtl_sdr -g value: '0' means auto (AGC), otherwise the gain in dB."""
        gain = self.effective_rf_gain_db()
        return "0" if gain is None else f"{gain:g}"

    def _hw_signature(self):
        """Everything that, if changed, means the dongle must be re-started rather than
        just re-pointed within the captured span: device, sample rate, tuner gain, ppm and
        the upconverter offset."""
        return (
            self.rtlsdr_device,
            int(self.sample_rate),
            self.rf_gain_mode,
            None if self.effective_rf_gain_db() is None else round(self.effective_rf_gain_db(), 4),
            int(self.freq_correction_ppm),
            round(float(self.upconverter_mhz), 6),
        )

    def profile_for_frequency(self, freq_mhz):
        """Narrowest band profile that contains the frequency, or None."""
        inside = [p for p in self.band_profiles() if self._in_profile_range(p, freq_mhz)]
        if not inside:
            return None
        return min(inside, key=lambda p: p["range_high_mhz"] - p["range_low_mhz"])

    def tune_to_frequency(self, text):
        """Tune to a typed frequency. Returns the MHz tuned, or None if unusable."""
        if not self.active:
            return None
        plan, channel = parse_cb_entry(text)
        if channel is not None:
            picked = self.tune_cb_plan(plan, channel) if plan else self.tune_to_cb_channel(channel)
            return picked["freq_mhz"] if picked else None
        freq = parse_frequency_mhz(text, self.upconverter_mhz)
        if freq is None:
            return None
        profile = self.profile_for_frequency(freq)
        current = self.active_band_profile()
        if profile and (current is None or profile["name"] != current["name"] or not self.band_profile_name):
            self.band_profile_name = profile["name"]
            self.set_modulation(profile["modulation"], profile.get("if_bw_khz"))
        elif not profile:
            self.band_profile_name = None
        self.preset_name = None
        self.request_tune(freq, recenter=True)
        return freq

    def apply_band_profile(self, profile):
        if not profile:
            return None
        self.save_band_memory()
        self.band_profile_name = profile["name"]
        self.preset_name = None
        self.set_modulation(profile["modulation"], profile.get("if_bw_khz"))
        if profile.get("gain") == "max" and self.rf_gain_mode == "auto":
            # a weak-signal band (CB): reach for full tuner gain unless the user set it
            self.set_rf_gain_mode("weak")
        remembered = self.band_memory.get(profile["name"])
        if remembered is not None and self._in_profile_range(profile, remembered):
            self.request_tune(remembered, recenter=True)
        else:
            self.request_tune(profile["freq_mhz"], recenter=True)
        return profile

    CB_PROFILE_NAMES = ("UK CB FM", "CEPT CB", "CB 11m")

    def startup_frequency(self):
        """Where to start: the last frequency used, else the FM broadcast band."""
        if self.last_freq_mhz is not None:
            return self.last_freq_mhz
        return HF_START_MHZ if self.upconverter_mhz > 0 else 98.0

    def apply_startup_profile(self, freq_mhz):
        """Match the modulation to the band the start frequency is in."""
        profile = self.profile_for_frequency(freq_mhz)
        if profile:
            self.band_profile_name = profile["name"]
            self.set_modulation(profile["modulation"], profile.get("if_bw_khz"))
        return profile

    def _cb_profile(self, name):
        for profile in self.BAND_PROFILES:
            if profile["name"] == name:
                return profile
        return None

    def cycle_cb(self, step=1):
        """One key to reach CB: first press goes to the last CB plan used, then it cycles
        UK 27/81 FM, CEPT FM and 11m AM."""
        if not self.active:
            return None
        current = self.active_band_profile()
        if current and current["name"] in self.CB_PROFILE_NAMES:
            index = self.CB_PROFILE_NAMES.index(current["name"])
            name = self.CB_PROFILE_NAMES[(index + step) % len(self.CB_PROFILE_NAMES)]
        else:
            name = self.last_cb_profile
        profile = self._cb_profile(name)
        if profile is None:
            return None
        self.last_cb_profile = name
        return self.apply_band_profile(profile)

    def tune_to_cb_channel(self, number):
        """Tune to CB channel 1 to 40 on the current CB plan (UK 27/81 unless CEPT is active)."""
        if not self.active:
            return None
        current = self.active_band_profile()
        name = current["name"] if current and current.get("channel_plan") in ("UK", "CEPT") else self.last_cb_profile
        profile = self._cb_profile(name)
        if profile is None or not profile.get("channel_plan"):
            profile = self._cb_profile("UK CB FM")
            name = "UK CB FM"
        for channel in self.channel_plan(profile):
            if channel["channel"] == number:
                self.last_cb_profile = name
                self.band_profile_name = name
                self.preset_name = None
                self.set_modulation(profile["modulation"], profile.get("if_bw_khz"))
                self.request_tune(channel["freq_mhz"], recenter=True)
                return dict(channel, plan=profile["channel_plan"], band=name)
        return None

    def tune_cb_plan(self, profile_name, number):
        """Tune CB channel `number` on a named plan ('UK CB FM' or 'CEPT CB') whatever the
        active band, so 'uk19' and the labelled picker are unambiguous."""
        if not self.active:
            return None
        profile = self._cb_profile(profile_name)
        if profile is None or not profile.get("channel_plan"):
            return None
        for channel in self.channel_plan(profile):
            if channel["channel"] == number:
                self.last_cb_profile = profile_name
                self.band_profile_name = profile_name
                self.preset_name = None
                self.set_modulation(profile["modulation"], profile.get("if_bw_khz"))
                self.request_tune(channel["freq_mhz"], recenter=True)
                return dict(channel, plan=profile["channel_plan"], band=profile_name)
        return None

    def seek_begin(self, direction):
        """Start a seek that sweeps window by window through the whole current band."""
        profile = self.active_band_profile()
        span = (profile["range_high_mhz"] - profile["range_low_mhz"]) if profile else 20.0
        step = max(0.05, 0.8 * self.sample_rate / 1e6)
        self.seek_dir = 1 if direction > 0 else -1
        self.seek_active = True
        self.seek_windows_left = int(span / step) + 2

    def seek_next_window(self):
        """Move one window along, wrapping at the band edge. None when the sweep is done."""
        if self.seek_windows_left <= 0:
            self.seek_active = False
            return None
        self.seek_windows_left -= 1
        profile = self.active_band_profile()
        limits = self.tune_limits()
        low = profile["range_low_mhz"] if profile else limits[0]
        high = profile["range_high_mhz"] if profile else limits[1]
        step = max(0.05, 0.8 * self.sample_rate / 1e6)
        new = self.freq_mhz + self.seek_dir * step
        if new > high:
            new = low
        elif new < low:
            new = high
        new = round(new, 5)
        self.request_tune(new, recenter=True)
        return new

    def seek_step(self):
        """One step of an active seek, shared by the console and the app.

        Waits for the radio to settle, tunes to the first strong signal past the centre, or
        slides along the band. Returns a message when something happened, else None.
        """
        if not self.spectrum:
            return None
        if self.changing_freq or time.time() - self.last_tune_request < 0.8:
            return None
        width = len(self.spectrum)
        noise = sorted(self.spectrum)[int(width * 0.2)]
        threshold = noise + 10
        center = width // 2
        step = 1 if self.seek_dir > 0 else -1
        i = center + step
        while 0 <= i < width:
            if self.spectrum[i] > threshold:
                offset_hz = ((i - center) / width) * self.sample_rate
                tuned = round(self.freq_mhz + offset_hz / 1e6, 3)
                self.request_tune(tuned, recenter=True)
                self.stop_seek()
                return f"Seek hit {tuned:.3f} MHz"
            i += step
        if self.seek_next_window() is None:
            return "Seek found nothing in this band"
        return None

    def stop_seek(self):
        self.seek_active = False
        self.seek_windows_left = 0

    def tune_to_band_profile(self, step=1):
        profiles = self.band_profiles()
        if not self.active or not profiles:
            return None
        current = self.active_band_profile()
        if current is None:
            return None
        current_index = profiles.index(current) if current in profiles else -step if step > 0 else 0
        next_index = (current_index + step) % len(profiles)
        return self.apply_band_profile(profiles[next_index])

    def tune_to_channel(self, step=1):
        if not self.active:
            return None
        profile = self.active_band_profile()
        channels = self.channel_plan(profile)
        if not channels:
            return None
        current = self.current_channel(profile)
        current_index = channels.index(current) if current in channels else 0
        next_index = (current_index + step) % len(channels)
        selected = dict(channels[next_index])
        selected["plan"] = profile.get("channel_plan")
        selected["band"] = profile["name"]
        self.band_profile_name = profile["name"]
        self.preset_name = None
        self.set_modulation(profile["modulation"], profile.get("if_bw_khz"))
        self.request_tune(selected["freq_mhz"], recenter=True)
        return selected

    def _estimate_signal_db(self, freq_mhz):
        if not self.spectrum:
            return None
        center_mhz = self.spectrum_center_mhz if self.spectrum_center_mhz is not None else self.freq_mhz
        offset_mhz = freq_mhz - center_mhz
        span_mhz = self.sample_rate / 1e6
        if abs(offset_mhz) > (span_mhz / 2):
            return None
        size = len(self.spectrum)
        idx = int(round(((offset_mhz / span_mhz) * size) + (size / 2)))
        idx = max(0, min(size - 1, idx))
        return self.spectrum[idx]

    def tune_to_preset(self, step=1):
        if not self.active or not self.FM_PRESETS:
            return None

        waiting = getattr(self, "pending_freq", None)
        at = self.freq_mhz if waiting is None else waiting  # a second quick press goes on from the first
        current = min(self.FM_PRESETS, key=lambda item: abs(item[1] - at))
        current_index = self.FM_PRESETS.index(current)
        next_index = (current_index + step) % len(self.FM_PRESETS)
        preset_name, freq_mhz = self.FM_PRESETS[next_index]
        self.preset_name = self.fm_station_name(freq_mhz)
        self.band_profile_name = "FM BC"
        self.set_modulation("WFM")
        self.request_tune(freq_mhz, recenter=True)
        return preset_name, freq_mhz

    def strongest_peaks(self, limit=3):
        if not self.spectrum or not self.peaks:
            return []

        size = len(self.spectrum)
        center = size // 2
        center_mhz = self.spectrum_center_mhz if self.spectrum_center_mhz is not None else self.freq_mhz
        results = []

        for idx in self.peaks:
            if not (0 <= idx < size):
                continue
            offset_hz = ((idx - center) / size) * self.sample_rate
            freq_mhz = center_mhz + (offset_hz / 1e6)
            results.append(
                {
                    "freq_mhz": freq_mhz,
                    "db": self.spectrum[idx],
                    "preset": self.fm_station_name(freq_mhz),
                }
            )

        results.sort(key=lambda item: item["db"], reverse=True)
        return results[:limit]

    def _fold_steady(self, power_db):
        """Fold the newest spectrum into a running average, started afresh when the dongle has moved."""
        linear = np.power(10.0, power_db / 10.0)
        if (self._steady is None or self._steady_center != self.spectrum_center_mhz
                or len(self._steady) != len(linear)):
            self._steady = linear
        else:
            self._steady = self._steady * (1.0 - STEADY_BLEND) + linear * STEADY_BLEND
        self._steady_center = self.spectrum_center_mhz
        self._steady_for = self.spectrum

    def steady_spectrum(self):
        """The spectrum averaged over the last few captures at this hardware centre, in dB. A broadcast
        station's power moves about inside its channel with the programme; the average shows where the
        channel really is. Falls back to the newest spectrum when there is no average for it."""
        steady = getattr(self, "_steady", None)
        if steady is None or getattr(self, "_steady_for", None) is not self.spectrum:
            return self.spectrum
        return (10.0 * np.log10(steady + 1e-30)).tolist()

    def station_scan_candidates(self, limit=5, *, profile=None, remember=True):
        """Return peaks from the current capture, optionally using a specific band without changing the picker."""
        profile = self.active_band_profile() if profile is None else profile
        if profile:
            low_mhz = profile.get("range_low_mhz", self.freq_mhz - (self.sample_rate / 2e6))
            high_mhz = profile.get("range_high_mhz", self.freq_mhz + (self.sample_rate / 2e6))
            dedupe_gap = profile.get("candidate_spacing_mhz", 0.05)
            digits = profile.get("freq_digits", 2)
            label = profile["name"]
        else:
            low_mhz = self.freq_mhz - (self.sample_rate / 2e6)
            high_mhz = self.freq_mhz + (self.sample_rate / 2e6)
            dedupe_gap = 0.05
            digits = 2
            label = "Current"

        channels = self.channel_plan(profile)
        if channels:
            candidates = []
            for channel in channels:
                freq = channel["freq_mhz"]
                if not (low_mhz <= freq <= high_mhz):
                    continue
                db = self._estimate_signal_db(freq)
                if db is None:
                    continue
                candidates.append(
                    {
                        "freq_mhz": freq,
                        "db": db,
                        "band": label,
                        "freq_digits": digits,
                        "channel": channel["channel"],
                        "plan": profile.get("channel_plan"),
                        "tune_tolerance_mhz": max(0.001, dedupe_gap / 2.0),
                    }
                )
            candidates.sort(key=lambda item: item["db"], reverse=True)
            result = candidates[:limit]
            if remember:
                self.station_candidates = result
            return list(result)

        candidates = []
        for peak in self._station_peaks(profile, low_mhz, high_mhz, limit):
            freq = peak["freq_mhz"]
            if not (low_mhz <= freq <= high_mhz):
                continue
            peak = dict(peak)
            peak["band"] = label
            peak["freq_digits"] = digits
            peak["tune_tolerance_mhz"] = max(0.002, dedupe_gap / 2.0)
            candidates.append(peak)

        deduped = []
        for candidate in candidates:
            if candidate.get("raster"):
                deduped.append(candidate)       # already one per raster channel
                continue
            if any(abs(candidate["freq_mhz"] - existing["freq_mhz"]) < dedupe_gap for existing in deduped):
                continue
            deduped.append(candidate)

        deduped.sort(key=lambda item: item["db"], reverse=True)
        result = deduped[:limit]
        if remember:
            self.station_candidates = result
        return list(result)

    def _station_peaks(self, profile, low_mhz, high_mhz, limit):
        """The signals a station scan chooses from. A band on a known raster (broadcast FM) is read
        channel by channel, so a station is reported on its own channel; other bands use the tallest
        bins of the newest spectrum."""
        raster = profile.get("raster_mhz") if profile else None
        if raster and self.spectrum:
            center_mhz = self.spectrum_center_mhz if self.spectrum_center_mhz is not None else self.freq_mhz
            found = raster_stations(self.steady_spectrum(), center_mhz, self.sample_rate, low_mhz, high_mhz,
                                    raster, levels=self.spectrum)
            if found is not None:
                if profile.get("name") == "FM BC":
                    # What this scan found, for preset stepping after the saved stations (#524).
                    self.fm_scan_found = sorted(round(float(s["freq_mhz"]), 1) for s in found)
                for station in found:
                    station["raster"] = True
                    station["preset"] = self.fm_station_name(station["freq_mhz"])
                return found
        return self.strongest_peaks(limit=max(limit * 2, limit))

    def tune_to_station_candidate(self, step=1):
        candidates = self.station_scan_candidates(limit=5)
        if not self.active or not candidates:
            return None

        current_index = min(range(len(candidates)), key=lambda i: abs(candidates[i]["freq_mhz"] - self.freq_mhz))
        next_index = (current_index + step) % len(candidates)
        selected = candidates[next_index]
        profile = self.active_band_profile()
        self.preset_name = selected.get("preset")
        self.band_profile_name = profile["name"] if profile else None
        if profile:
            self.set_modulation(profile["modulation"], profile.get("if_bw_khz"))
        self.request_tune(selected["freq_mhz"], recenter=True)
        return selected
    
    def start_scan(self, freq_mhz=100.0, bandwidth=2.0, recenter=False, force=False):
        """Start scanning at specified frequency with bandwidth in MHz"""
        if not self.active:
            return False

        if not force and time.time() - self.last_scan_restart < self.min_restart_gap:
            return False

        now = time.time()
        self.last_scan_restart = now
        self.last_scan_start_time = now
        self.last_line_time = 0
        self.scan_low_hz = None
        self.scan_high_hz = None
        
        # Set flag to pause spectrum updates
        self.changing_freq = True
        self.dirty = True
        
        # Always recentre if follow_tune is enabled, or if explicitly requested
        if self.follow_tune or recenter:
            self.update_overview_window(freq_mhz)
        
        self.stop_recordings_on_retune(freq_mhz)
        self.freq_mhz = freq_mhz
        self.center_mhz = freq_mhz
        self.tune_target_mhz = freq_mhz
        self.audio_target_mhz = freq_mhz
        self._update_audio_offset()
        self.scan_enabled = True

        try:
            self._iq_buf.clear()
            self._audio_buf.clear()
            with self.iq_cond:
                self.iq_ring.clear()
            self.stop_panadapter()
            self.start_panadapter()
            self.changing_freq = False
            self.initial_fft_done = False
            self.last_fft_time = 0
            self.last_fft_success_time = 0
            self.dirty = True
            return True
        except Exception as e:
            debug(f"SDR: panadapter start failed: {e}")
            self.changing_freq = False
            return False

    def stop_panadapter(self):
        proc = self.panadapter_proc
        if not proc:
            self._drop_sdr_lock()   # no child, but a lock may still be held (e.g. a failed spawn)
            return
        try:
            terminate_process(proc)
        finally:
            self.panadapter_proc = None
            self.panadapter_fd = None
            self._close_pan_stderr()
            self._iq_buf.clear()
            self._audio_buf.clear()
            with self.iq_cond:
                self.iq_ring.clear()
            self._drop_sdr_lock()   # the child is reaped by terminate_process; now free the dongle

    def _take_sdr_lock(self):
        """Take the shared per device dongle lock that the sensor, AIS, DAB, NAVTEX, HFDL and decoder
        screens use, so the main receiver arbitrates the dongle with them rather than racing it. Fail
        closed: refuse on any error, and never assume the dongle is free."""
        if self.panadapter_lock_fd is not None:
            return True
        import fcntl
        from . import sensors433
        try:
            fd = os.open(sensors433._lock_path(), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            try:
                os.close(fd)
            except OSError:
                pass
            return False
        self.panadapter_lock_fd = fd
        return True

    def _drop_sdr_lock(self):
        if self.panadapter_lock_fd is not None:
            try:
                os.close(self.panadapter_lock_fd)
            except OSError:
                pass
            self.panadapter_lock_fd = None

    def _close_pan_stderr(self):
        if self._pan_stderr is not None:
            try:
                self._pan_stderr.close()
            except OSError:
                pass
            self._pan_stderr = None

    def _read_pan_stderr(self):
        """Last part of rtl_sdr's stderr, for error classification."""
        handle = self._pan_stderr
        if handle is None:
            return ""
        try:
            handle.flush()
            handle.seek(0)
            return handle.read()[-2000:].decode("utf-8", errors="replace")
        except (OSError, ValueError):
            return ""

    def start_panadapter(self):
        if self.panadapter_proc:
            if self.panadapter_proc.poll() is None:
                return
            self.panadapter_proc = None
            self.panadapter_fd = None

        if not self._take_sdr_lock():
            # Another SDR screen holds the dongle. Fail closed: do not spawn rtl_sdr into a contended device.
            self.last_error = "Busy: another SDR screen has the dongle"
            self.link_state = "lost"
            log(f"SDR: {self.last_error}")
            return

        center = self.center_mhz if self.center_mhz is not None else self.freq_mhz

        self._close_pan_stderr()
        self._pan_stderr = tempfile.TemporaryFile()
        cmd = [
            "rtl_sdr",
            "-f", str(int(self.hw_mhz(center) * 1e6)),
            "-s", str(self.sample_rate),
            "-g", self._rf_gain_arg(),
            "-p", str(int(self.freq_correction_ppm)),
        ]
        if self.rtlsdr_device is not None:
            cmd += ["-d", str(self.rtlsdr_device)]
        cmd.append("-")
        try:
            self.panadapter_proc = subprocess.Popen(
                self._for_receiver(cmd),
                stdout=subprocess.PIPE,
                stderr=self._pan_stderr,
                preexec_fn=_die_with_parent,
            )
        except OSError as exc:
            self._close_pan_stderr()
            self._drop_sdr_lock()   # spawn failed: release the dongle we just claimed
            if isinstance(exc, FileNotFoundError):
                self.last_error = "rtl_sdr not found (apt install rtl-sdr)"
            else:
                self.last_error = f"Could not start rtl_sdr: {exc}"
            self.link_state = "lost"
            log(f"SDR: {self.last_error}")
            raise

        self.panadapter_fd = self.panadapter_proc.stdout
        if self.panadapter_fd:
            os.set_blocking(self.panadapter_fd.fileno(), False)

        self._capture_signature = self._hw_signature()
        self.panadapter_start_time = time.time()

    def stop_scan(self):
        if self.proc:
            try:
                terminate_process(self.proc)
            finally:
                self.proc = None
        self.stop_panadapter()

    def shutdown(self):
        """Stop every child process and thread. Idempotent, also runs at exit.

        Does not touch bias-t or any power rail; that stays with the caller.
        """
        if self._shut_down:
            return
        self._shut_down = True
        self.save_band_memory()
        self.stop_recordings()
        try:
            self.stop_audio()
        finally:
            self.stop_scan()
            self.scan_enabled = False

    def _handle_panadapter_exit(self):
        """rtl_sdr died on its own: reap it, say why, decide whether to retry."""
        proc = self.panadapter_proc
        code = proc.poll() if proc else None
        tail = self._read_pan_stderr()
        lived = time.time() - self.panadapter_start_time if self.panadapter_start_time else 0.0
        self.stop_panadapter()
        self.initial_fft_done = False
        self.last_fft_time = 0
        self.spectrum = []
        self.peaks = []
        self.s_meter_db = None
        self.signal_db = None

        kind, message = classify_rtl_error(tail, dvb_driver_loaded())
        self.device_failures = self.device_failures + 1 if lived < 8.0 else 1
        if self._streamed and kind in (None, "missing", "dropout", "open_failed"):
            # It was working and then it went: a sagging rail or a USB re-enumeration takes the dongle off
            # the bus for a while. Keep asking for it, on the same frequency and mode, until it returns.
            self._wait_for_capture(DROP_CAPTURE_EXIT if kind is None else DROP_DEVICE_LOST)
            return
        if message is None:
            message = f"rtl_sdr exited (code {code}). Dongle may have dropped out"
        self.last_error = message
        if self.device_failures >= self.max_device_failures or kind in ("missing", "dvb", "permission"):
            self.link_state = "lost"
            self.next_restart_at = 0.0
            self.drop_case = None
            log(f"SDR: {message}. Giving up, retune to retry")
        else:
            self.link_state = "retrying"
            self.next_restart_at = time.time() + min(10.0, 0.5 * (2 ** (self.device_failures - 1)))
            log(f"SDR: {message}. Retrying")
        self.dirty = True

    def _count_drop(self, key):
        if self.drop_counts is None:
            self.drop_counts = {}
        self.drop_counts[key] = self.drop_counts.get(key, 0) + 1

    def _wait_for_capture(self, case, now=None):
        """The capture has gone (`case` says how). Say which case it is, count it once, and schedule another
        attempt to open the dongle. This only ever reopens the device: it never switches a power rail."""
        now = time.time() if now is None else now
        if self.drop_case != case:
            self._count_drop(case)
            log(f"SDR: {DROP_TEXT[case]}")
        if self.drop_case is None:
            self.drop_since = now
        self.drop_case = case
        if now - self.drop_since > DROP_GIVE_UP_S:
            self._count_drop(DROP_GAVE_UP)
            self.drop_case = None
            self.link_state = "lost"
            self.next_restart_at = 0.0
            self.last_error = "SDR did not come back. Check the SDR rail and the dongle, then retune to retry"
            log(f"SDR: {self.last_error}")
        else:
            self.link_state = "retrying"
            self.last_error = DROP_TEXT[case]
            self.next_restart_at = now + drop_backoff(self.device_failures)
        self.dirty = True

    def _handle_capture_fault(self, case):
        """The capture is still running but is no use (no samples, or the pipe cannot be read): stop it and
        treat it like a dongle that went away."""
        self.stop_panadapter()
        self.initial_fft_done = False
        self.last_fft_time = 0
        self.last_fft_success_time = 0
        self.spectrum = []
        self.peaks = []
        self.s_meter_db = None
        self.signal_db = None
        self.device_failures += 1
        self._wait_for_capture(case)

    def _capture_recovered(self, now):
        case, self.drop_case = self.drop_case, None
        self._count_drop(DROP_RECOVERED)
        seconds = max(0, int(round(now - self.drop_since)))
        self.drop_notice = f"SDR back after {seconds} s ({DROP_CAUSE.get(case, 'it had dropped out')})"
        log(f"SDR: {self.drop_notice}")

    def take_drop_notice(self):
        """The "SDR back" line, once, for whoever shows the status line; None when there is nothing new."""
        notice, self.drop_notice = self.drop_notice, None
        return notice

    def squelched(self):
        """True while the sound is silent only because the squelch is shut on a weak signal."""
        return bool(self.audio_enabled and self.squelch_level > 0 and not self.squelch_open)

    def drop_status(self):
        """Which drop-out case the receiver is in now, as one line for a status display, or None when the
        sound is not being held off by any of them."""
        if self.link_state != "ok" and self.last_error:
            return self.last_error
        if self.audio_error:
            return self.audio_error
        if self.squelched():
            return SQUELCHED_TEXT
        return None

    def _restart_allowed(self):
        if self.link_state == "lost":
            return False
        return time.time() >= self.next_restart_at

    def apply_pending_tune(self):
        if self.pending_freq is None:
            if self.changing_freq:
                self.changing_freq = False
                self.dirty = True
            return

        if time.time() - self.last_tune_request < self.tune_delay:
            return

        freq = self.pending_freq
        self.pending_freq = None
        recenter = self.pending_recenter
        span_hz = self.sample_rate / 2
        # A changed hardware config (upconverter offset, tuner gain, sample rate, ppm or
        # device) means the dongle is on the wrong hardware frequency or wrong gain even if
        # the frequency the user sees has not moved, so force a capture restart.
        config_changed = (
            self.panadapter_proc is not None
            and self._capture_signature is not None
            and self._capture_signature != self._hw_signature()
        )
        retune_hardware = (
            self.center_mhz is None
            or config_changed
            or abs((freq - self.center_mhz) * 1e6) > (span_hz * 0.90)
        )

        if retune_hardware:
            self.on_retune_started()
            started = self.start_scan(freq, bandwidth=self.bandwidth_mhz, recenter=recenter, force=True)

            if not started:
                self.pending_freq = freq
                self.last_tune_request = time.time()
                return

            self.center_mhz = freq
            self.freq_mhz = freq
            self.tune_target_mhz = freq
            self.audio_target_mhz = freq
            self._update_audio_offset()
            self.on_retune_complete()
            self._remember_frequency(freq)
        else:
            if self.follow_tune or recenter:
                self.update_overview_window(freq)
            self.stop_recordings_on_retune(freq)
            self._rds = None
            self._morse = None
            self._vor = None
            self.freq_mhz = freq
            self.tune_target_mhz = freq
            self.audio_target_mhz = freq
            self._update_audio_offset()
            self.changing_freq = False
            self.dirty = True
            self._remember_frequency(freq)
    
    def read(self):
        """Read current spectrum"""
        if not self.proc:
            return None
        
        # Skip reading while changing frequency to avoid crashes
        if self.changing_freq:
            return None
        
        try:
            import select

            now = time.time()
            if self.last_line_time == 0 and self.last_scan_start_time and (now - self.last_scan_start_time) > 4:
                debug("SDR: no spectrum output yet, restarting scan")
                self.start_scan(self.freq_mhz)
                return None
            if self.last_line_time and (now - self.last_line_time) > 5:
                debug("SDR: spectrum stalled, restarting scan")
                self.start_scan(self.freq_mhz)
                return None

            r, _, _ = select.select([self.proc.stdout], [], [], 0)
            if not r:
                return None

            line = self.proc.stdout.readline()
            if not line:
                return None
            
            # rtl_power output: date, time, Hz low, Hz high, Hz step, samples, dB values...
            self.last_line_time = time.time()
            parts = [part.strip() for part in line.strip().split(",")]
            now = time.time()
            if now - self.last_spectrum_update < self.spectrum_interval:
                return None

            if len(parts) > 6:
                try:
                    low_hz = float(parts[2])
                    high_hz = float(parts[3])
                    if high_hz > low_hz:
                        self.scan_low_hz = low_hz
                        self.scan_high_hz = high_hz
                except (ValueError, IndexError):
                    pass
                db_values = [float(x) for x in parts[6:]]
                self.spectrum = db_values
                self.signal_db = sum(db_values) / len(db_values)
                
                # Add to history for waterfall
                self.spectrum_history.append(db_values)
                if len(self.spectrum_history) > self.max_history:
                    self.spectrum_history.pop(0)
                
                # Update overview: store current spectrum in wider context
                # This is a simplified approach - just keep the current detailed scan as part of overview
                if len(self.overview_spectrum) == 0:
                    self.overview_spectrum = db_values[:]
                
                debug(f"SDR: {self.signal_db:.1f} dB avg, {len(db_values)} bins")
                self.last_spectrum_update = now
                self.dirty = True
                return self.signal_db
        except Exception as e:
            debug(f"SDR: read error: {e}")
        
        return None

    def read_panadapter(self):
        self._check_audio_health()
        if getattr(getattr(self, "iq_recorder", None), "stopped", None):
            self.stop_iq_recording()
        if self.panadapter_proc and self.panadapter_proc.poll() is not None:
            self._handle_panadapter_exit()
            return

        if not self.panadapter_fd:
            if (
                self.link_state == "retrying"
                and not self.panadapter_proc
                and self._restart_allowed()
            ):
                self._iq_buf.clear()
                self.initial_fft_done = False
                self.last_fft_time = 0
                try:
                    self.start_panadapter()
                except OSError:
                    self.dirty = True
            return

        now = time.time()
        away = self._pan_polled_at and (now - self._pan_polled_at) > DROP_AWAY_S
        self._pan_polled_at = now
        if away:
            # Nobody read the capture for a while (a busy window, a dialog). That is not a stalled dongle.
            if self.last_fft_success_time:
                self.last_fft_success_time = now
        elif (
            not self.initial_fft_done
            and self.retune_watchdog_fired
            and self.panadapter_start_time
            and (now - self.panadapter_start_time) > DROP_FIRST_STALL_S
        ):
            self._handle_capture_fault(DROP_READ_STALL)
            return
        if (
            not self.initial_fft_done
            and self.panadapter_start_time
            and (now - self.panadapter_start_time) > 1.5
            and not self.retune_watchdog_fired
        ):
            self.retune_watchdog_fired = True
            debug("SDR: no FFT after panadapter start, restarting panadapter once")
            self._iq_buf.clear()
            self.stop_panadapter()
            self.start_panadapter()
            return
        if self.initial_fft_done:
            if now - self.last_fft_time < self.panadapter_interval:
                pass

        if self.panadapter_proc and self.panadapter_proc.poll() is None:
            if self.last_fft_success_time and (now - self.last_fft_success_time) > DROP_STALL_S:
                self._handle_capture_fault(DROP_READ_STALL)
                return

        read_size = max(self.audio_chunk_bytes * 2, self.fft_size * 2 * 2)
        need = self.fft_size * 2 * 2
        # Keep only a bounded, sample-aligned tail for the spectrum. rtl_sdr delivers about
        # 4.8 MB/s but each FFT uses one ~40 KB window, so without a cap the buffer would
        # grow without bound and the display would drift ever further into stale samples.
        iq_cap = need * 4
        while True:
            try:
                raw = self.panadapter_fd.read(read_size)
            except BlockingIOError:
                break
            except (OSError, ValueError):
                # The pipe itself failed (the capture went away under the read).
                self._handle_capture_fault(DROP_READ_ERROR)
                return

            if not raw:
                break

            self._iq_buf.extend(raw)
            rec = self.iq_recorder
            if rec is not None:
                try:
                    rec.write(raw)
                except Exception as exc:
                    self.recording_error = f"I/Q recording stopped: {exc}"
                    self.stop_iq_recording()
            if len(self._iq_buf) > iq_cap:
                # drop the oldest bytes, keeping byte (I/Q) alignment
                drop = (len(self._iq_buf) - iq_cap) & ~1
                if drop:
                    del self._iq_buf[:drop]
            if self.audio_enabled or self.demod_running:
                self._audio_buf.extend(raw)

                if self.audio_chunk_bytes > 0:
                    while len(self._audio_buf) >= self.audio_chunk_bytes:
                        chunk = bytes(self._audio_buf[:self.audio_chunk_bytes])
                        del self._audio_buf[:self.audio_chunk_bytes]
                        with self.iq_cond:
                            self.iq_ring.append(chunk)
                            self.iq_cond.notify()

        if self.initial_fft_done and (now - self.last_fft_time) < self.panadapter_interval:
            return

        if len(self._iq_buf) < need:
            return

        # Compute the FFT from the NEWEST complete window so the display is always fresh;
        # the bounded tail above keeps this cheap. The audio queue is fed separately above
        # and is untouched by this.
        # A short read can leave an odd byte at the end: stop on a whole I/Q pair so I and Q are not swapped.
        end = len(self._iq_buf) & ~1
        chunk = bytes(self._iq_buf[end - need:end])

        _require_numpy()                # an engine reached without the usual start path must not crash each tick
        iq = np.frombuffer(chunk, dtype=np.uint8).astype(np.float32)
        iq = iq - 127.5
        i = iq[0::2]
        q = iq[1::2]
        samples = i + 1j * q

        window = np.hanning(len(samples))
        fft = np.fft.fftshift(np.fft.fft(samples * window))
        power = 20 * np.log10(np.abs(fft) + 1e-6)

        self.spectrum = power.tolist()
        self.spectrum_center_mhz = self.center_mhz if self.center_mhz is not None else self.freq_mhz
        self._fold_steady(power)
        spec = self.spectrum
        self.capture_floor_db = min(spec) if spec else None
        self.capture_ceil_db = max(spec) if spec else None
        if self.capture_floor_db is not None and self.capture_ceil_db is not None:
            self.scale_floor_db = self.capture_floor_db
            self.scale_ceil_db = self.capture_ceil_db
            self.freeze_scale = False
        self.peaks = []

        if len(spec) >= 3:
            noise_floor = sorted(spec)[int(len(spec) * 0.2)]
            threshold = noise_floor + self.peak_threshold_db
            w = 8

            for i in range(1, len(spec) - 1):
                if spec[i] <= threshold:
                    continue
                if not (spec[i] > spec[i - 1] and spec[i] > spec[i + 1]):
                    continue

                left = spec[max(0, i - w):i]
                right = spec[i + 1:min(len(spec), i + w + 1)]
                if not left or not right:
                    continue
                local_base = max(max(left), max(right))
                if (spec[i] - local_base) < self.peak_prominence_db:
                    continue

                self.peaks.append(i)

        # --- cluster peaks ---
        clustered = []
        cluster_radius = 6  # bins

        for p in sorted(self.peaks):
            if not clustered or p - clustered[-1] > cluster_radius:
                clustered.append(p)
            else:
                if spec[p] > spec[clustered[-1]]:
                    clustered[-1] = p

        self.peaks = clustered

        center = len(spec) // 2
        if_bw_bins = int((self.if_bw_khz * 1000 / self.sample_rate) * len(spec))
        half = max(1, if_bw_bins // 2)
        lo = max(0, center - half)
        hi = min(len(spec), center + half)
        if hi > lo and not self.changing_freq:
            self.s_meter_db = sum(spec[lo:hi]) / (hi - lo)

        if not self.hold_max:
            self.hold_max = spec[:]
        elif len(self.hold_max) == len(spec):
            for i in range(len(spec)):
                self.hold_max[i] = max(
                    self.hold_max[i] * self.hold_decay,
                    spec[i]
                )
        else:
            self.hold_max = spec[:]
        self.initial_fft_done = True
        self.last_fft_time = now
        self.last_fft_success_time = now
        self._streamed = True
        if self.drop_case is not None:
            self._capture_recovered(now)
        if self.link_state != "ok" or self.last_error:
            self.link_state = "ok"
            self.device_failures = 0
            self.last_error = None
        self.dirty = True

    def prime_spectrum(self):
        self.last_fft_time = 0
        self.read_panadapter()
        self.dirty = True

    def on_retune_started(self):
        self.changing_freq = True
        self.initial_fft_done = False
        self.last_fft_time = 0
        self.last_fft_success_time = 0
        self.retune_start_time = time.time()
        self.retune_watchdog_fired = False
        self.peaks = []
        self.s_meter_db = None
        self.hold_max = []
        self._iq_buf.clear()
        self.dirty = True

    def on_retune_complete(self):
        self.changing_freq = False
        self.initial_fft_done = False
        self.last_fft_time = 0
        self.last_fft_success_time = 0
        self.dirty = True

    def request_tune(self, new_freq_mhz, recenter=True):
        # A hardware retry changes last_tune_request without a new tuning decision.
        self.tune_sequence = getattr(self, "tune_sequence", 0) + 1
        if self.link_state == "lost":
            # A tune is the user asking again, so allow a fresh attempt.
            self.link_state = "retrying"
            self.device_failures = 0
            self.next_restart_at = 0.0
        self.pending_freq = new_freq_mhz
        self.pending_recenter = recenter
        self.last_tune_request = time.time()
        self.changing_freq = True
        if self.center_mhz is None or abs((new_freq_mhz - self.center_mhz) * 1e6) <= (self.sample_rate / 2) * 0.90:
            self.audio_target_mhz = new_freq_mhz
            self._update_audio_offset()
        self.freeze_scale = True
        if self.capture_floor_db is not None and self.capture_ceil_db is not None:
            self.scale_floor_db = self.capture_floor_db
            self.scale_ceil_db = self.capture_ceil_db
        self.dirty = True

    def sweep_tune(self, freq_mhz, center_mhz=None):
        """Step a sweep to `freq_mhz` now, without the settle delay request_tune gives a hand on the dial.

        Inside the captured window only the audio offset moves, so the sound does not stop. `center_mhz`,
        when it is not where the hardware is, restarts the capture there first (a short gap). Receive only.
        Returns False, having changed nothing, while the capture is away in a drop-out: the sweep waits and
        the reopen puts the receiver back where it was."""
        if not self.active or self.link_state != "ok":
            return False
        freq = float(freq_mhz)
        reach = (self.sample_rate / 2.0) * 0.90 / 1e6
        centre = self.center_mhz if center_mhz is None else float(center_mhz)
        if centre is None or abs(freq - centre) > reach:
            centre = freq
        running = self.panadapter_proc is not None and self.panadapter_proc.poll() is None
        self.tune_sequence = getattr(self, "tune_sequence", 0) + 1
        self.pending_freq = None
        if self.center_mhz is None or abs(centre - self.center_mhz) > 1e-6 or not running:
            self.on_retune_started()
            if not self.start_scan(centre, bandwidth=self.bandwidth_mhz, recenter=True, force=True):
                self.changing_freq = False
                return False
            self.on_retune_complete()
        self.stop_recordings_on_retune(freq)
        self._rds = None
        self._morse = None
        self._vor = None
        self.freq_mhz = freq
        self.tune_target_mhz = freq
        self.audio_target_mhz = freq
        self._update_audio_offset()
        if self.follow_tune:
            self.update_overview_window(freq)
        self.changing_freq = False
        self.dirty = True
        return True

    def finish_startup_tune(self):
        """
        Ensure startup is not treated as an in-progress tune.
        Allows panadapter FFT to start immediately.
        """
        self.changing_freq = False
        self.pending_freq = None
    
    def get_spectrum_display(self, width=40, height=8, show_labels=True):
        """Generate ASCII spectrum display with optional frequency labels"""
        if not self.spectrum:
            return "Scanning..."

        # Normalize spectrum to current data range
        min_db = min(self.spectrum)
        max_db = max(self.spectrum)
        db_range = max_db - min_db if max_db > min_db else 1
        
        # Downsample spectrum to fit width
        bins_per_char = max(1, len(self.spectrum) // width)
        display_bins = []
        for i in range(0, len(self.spectrum), bins_per_char):
            chunk = self.spectrum[i:i+bins_per_char]
            avg = sum(chunk) / len(chunk)
            display_bins.append(avg)
        
        # Limit to width
        display_bins = display_bins[:width]
        
        # Build display
        lines = []
        for row in range(height):
            threshold = max_db - (row * db_range / height)
            line = ""
            for db in display_bins:
                if db >= threshold:
                    line += "█"
                elif db >= threshold - (db_range / height / 2):
                    line += "▄"
                else:
                    line += " "
            lines.append(line)
        
        # Add frequency labels and dB range if requested
        if show_labels and width >= 40:
            # Calculate frequency range
            bw_khz = self.scan_enabled if hasattr(self, 'scan_enabled') else 2000
            start_mhz = self.freq_mhz - 1.0  # Approximate based on 2 MHz default
            end_mhz = self.freq_mhz + 1.0
            
            # Build label line
            label = f"{start_mhz:.1f} MHz"
            center_label = f" {self.freq_mhz:.1f} "
            end_label = f"{end_mhz:.1f} MHz"
            
            # Center the center label
            left_padding = (width - len(center_label)) // 2
            right_padding = width - left_padding - len(center_label)
            
            # Build the label line with proper spacing
            if width >= 60:
                freq_line = label.ljust(left_padding) + center_label + end_label.rjust(right_padding)
            else:
                # Simplified for narrow displays
                freq_line = f"{self.freq_mhz:.1f} MHz".center(width)
            
            lines.append("─" * width)
            lines.append(freq_line[:width])
            
            # Add dB range info
            if width >= 50:
                db_info = f"Range: {min_db:.0f} to {max_db:.0f} dB"
                lines.append(db_info.center(width)[:width])
        
        return "\n".join(lines)

    def get_overview_bounds(self):
        if self.scan_low_hz is not None and self.scan_high_hz is not None:
            return self.scan_low_hz / 1e6, self.scan_high_hz / 1e6

        return (
            self.overview_center - (self.overview_range / 2),
            self.overview_center + (self.overview_range / 2),
        )
    
    def get_overview_display(self, width=40, height=8, bandwidth_mhz=1.0):
        """Generate overview spectrum showing current position within wider range"""
        span_mhz = self.sample_rate / 1e6
        display_freq = self.freq_mhz
        if self.changing_freq and self.pending_freq is not None:
            display_freq = self.pending_freq
        center_freq = self.spectrum_center_mhz if self.spectrum_center_mhz is not None else self.center_mhz
        if center_freq is None:
            center_freq = display_freq
        lock_spectrum = (
            not self.changing_freq
            and self.spectrum_center_mhz is not None
            and abs(display_freq - self.spectrum_center_mhz) * 1e6 <= (self.sample_rate / 2) * 0.90
        )
        overview_center = center_freq if lock_spectrum else display_freq
        overview_start = overview_center - (span_mhz / 2)
        overview_end = overview_center + (span_mhz / 2)
        overview_span = span_mhz

        CURSOR_COLOURS = {
            "WFM": "bright_blue",
            "FM": "bright_yellow",
            "NFM": "bright_yellow",
            "AM": "bright_magenta",
            "DSB": "bright_magenta",
            "USB": "bright_green",
            "LSB": "bright_green",
            "CW": "bright_red",
        }
        cursor_colour = CURSOR_COLOURS.get(self.modulation, "bright_white")
        cursor_marker = f"[{cursor_colour} bold]┃[/{cursor_colour} bold]"
        BW_BG = "on grey35"
        IF_BG = "on grey30"

        have_spectrum = bool(self.spectrum)
        
        # The spectrum data now spans the full overview range
        # Downsample to fit display width
        display_bins = []
        hold_bins = []
        peak_cols = set()
        shift_cols = 0
        if have_spectrum:
            n = len(self.spectrum)
            step = max(1, n // width)
            shift_bins = 0
            if n > 0 and self.spectrum_center_mhz is not None:
                delta_mhz = 0.0 if lock_spectrum else (display_freq - self.spectrum_center_mhz)
                shift_bins = int(round((delta_mhz / overview_span) * n))
            if step > 0:
                shift_cols = int(round(shift_bins / step))

            floor = (
                self.scale_floor_db
                if self.scale_floor_db is not None
                else (min(self.spectrum) if self.spectrum else -120.0)
            )

            for i in range(0, n, step):
                src_start = i + shift_bins
                src_end = src_start + step

                if src_end <= 0 or src_start >= n:
                    chunk = []
                    hm = []
                else:
                    a = max(0, src_start)
                    b = min(n, src_end)
                    chunk = self.spectrum[a:b]
                    hm = self.hold_max[a:b] if self.hold_max and b > a else []

                if chunk:
                    display_bins.append(sum(chunk) / len(chunk))
                    hold_bins.append(max(hm) if hm else None)
                else:
                    display_bins.append(floor)
                    hold_bins.append(None)
        else:
            display_bins = [0.0] * width
            hold_bins = [None] * width
        
        # Ensure we have exactly 'width' bins
        if len(display_bins) < width:
            # Pad with last value if needed
            while len(display_bins) < width:
                display_bins.append(display_bins[-1] if display_bins else -50)
                hold_bins.append(hold_bins[-1] if hold_bins else None)
        display_bins = display_bins[:width]
        hold_bins = hold_bins[:width]

        # ---- Peaks: map bins -> freq -> columns, include offscreen + labels ----
        n = len(self.spectrum)
        shift_bins = 0
        if n > 0 and self.spectrum_center_mhz is not None:
            delta_mhz = 0.0 if lock_spectrum else (display_freq - self.spectrum_center_mhz)
            shift_bins = int(round((delta_mhz / overview_span) * n))

        def bin_to_freq_mhz(bin_idx: int) -> float:
            # spectrum bins span [overview_start, overview_end]
            if n <= 1:
                return display_freq
            return overview_start + (bin_idx / (n - 1)) * overview_span

        def freq_to_col_clamped(freq_mhz: float) -> int:
            if overview_span <= 0:
                return 0
            col = int(round((freq_mhz - overview_start) / overview_span * (width - 1)))
            return max(0, min(width - 1, col))

        # Build list of peaks with frequencies and columns
        peak_points = []  # (freq_mhz, col, offscreen_dir)
        # offscreen_dir: -1 left, +1 right, 0 in-range
        if self.peaks and n > 1:
            for p in self.peaks:
                p_shifted = p - shift_bins
                f_mhz = bin_to_freq_mhz(p_shifted)
                off_dir = 0
                if f_mhz < overview_start:
                    off_dir = -1
                elif f_mhz > overview_end:
                    off_dir = 1
                col = freq_to_col_clamped(f_mhz)
                peak_points.append((f_mhz, col, off_dir))

        # Sort strictly by frequency so we can place labels in correct order
        peak_points.sort(key=lambda x: x[0])
        
        # Normalize to height
        if len(display_bins) > 0:
            if have_spectrum:
                if self.freeze_scale and self.scale_floor_db is not None and self.scale_ceil_db is not None:
                    min_db = self.scale_floor_db
                    max_db = self.scale_ceil_db
                elif self.changing_freq and self.capture_floor_db is not None and self.capture_ceil_db is not None:
                    min_db = self.capture_floor_db
                    max_db = self.capture_ceil_db
                else:
                    min_db = min(display_bins)
                    max_db = max(display_bins)
                db_range = max_db - min_db if max_db > min_db else 1
            else:
                min_db = 0.0
                max_db = 1.0
                db_range = 1.0
        else:
            min_db = 0.0
            max_db = 1.0
            db_range = 1.0
        
        cursor_pos = width // 2
        if lock_spectrum:
            offset_cols = int(round((display_freq - overview_center) / overview_span * (width - 1)))
            cursor_pos = max(0, min(width - 1, (width // 2) + offset_cols))
        mask_center = cursor_pos if not self.changing_freq else max(0, min(width - 1, cursor_pos - shift_cols))

        disp_bins_per_mhz = width / overview_span if overview_span else 0
        bw_cols = int(bandwidth_mhz * disp_bins_per_mhz) if disp_bins_per_mhz > 0 else 0
        half_bw = max(0, bw_cols // 2)
        if_bw_mhz = self.if_bw_khz / 1000.0
        if_bw_cols = int(if_bw_mhz * disp_bins_per_mhz) if disp_bins_per_mhz > 0 else 0
        half_if_bw = max(1, if_bw_cols // 2)

        # Build display
        lines = []

        # Marker line (directional markers)
        peak_line = [" "] * width
        for f_mhz, col, off_dir in peak_points:
            if off_dir == 0:
                peak_line[col] = "▲"
            elif off_dir < 0:
                peak_line[col] = "◀"
            else:
                peak_line[col] = "▶"
        lines.append("".join(peak_line))

        # Label line (frequencies next to the triangles), non-overlapping
        label_line = [" "] * width
        occupied = [False] * width

        def can_place(start: int, text: str) -> bool:
            end = start + len(text)
            if start < 0 or end > width:
                return False
            return all(not occupied[i] for i in range(start, end))

        def place_text(start: int, text: str):
            for i, ch in enumerate(text):
                idx = start + i
                label_line[idx] = ch
                occupied[idx] = True

        for f_mhz, col, off_dir in peak_points:
            # Frequency label (1dp is usually enough; bump to 2dp if you prefer)
            txt = f"{f_mhz:.1f}"

            # Prefer placing centred on the marker, but fall back to right/left if needed
            preferred_starts = []

            # If offscreen, bias the label inward so it stays visible
            if off_dir < 0:
                # left edge: place to the right of the marker
                preferred_starts = [col + 1, col, col + 2, col - len(txt)]
            elif off_dir > 0:
                # right edge: place to the left of the marker
                preferred_starts = [col - len(txt), col - len(txt) - 1, col - len(txt) - 2, col]
            else:
                # in-range: try centred then near
                preferred_starts = [
                    col - (len(txt) // 2),
                    col + 1,
                    col - len(txt),
                    col - (len(txt) // 2) - 1,
                    col - (len(txt) // 2) + 1,
                ]

            placed = False
            for start in preferred_starts:
                start = max(0, min(width - len(txt), start))
                if can_place(start, txt):
                    place_text(start, txt)
                    placed = True
                    break

            # If we can't place (too crowded), just skip that label.
            # The ▲ still shows the peak exists.

        lines.append("".join(label_line))
        for row in range(height):
            threshold = max_db - (row * db_range / height)
            line = ""
            for i, db in enumerate(display_bins):
                if db < min_db:
                    db = min_db
                elif db > max_db:
                    db = max_db
                char = " "
                if have_spectrum:
                    if db >= threshold:
                        char = "█"
                    elif db >= threshold - (db_range / height / 2):
                        char = "▄"

                ghost_char = " "
                if char == " " and hold_bins and hold_bins[i] is not None:
                    if hold_bins[i] >= threshold:
                        ghost_char = "·"

                in_if = half_if_bw and abs(i - mask_center) <= half_if_bw
                in_bw = half_bw and abs(i - mask_center) <= half_bw

                # Highlight current cursor position as a single bin
                if i == cursor_pos:
                    line += cursor_marker
                elif char.strip():
                    if in_if:
                        line += f"[{IF_BG}]{char}[/{IF_BG}]"
                    elif in_bw:
                        line += f"[{BW_BG}]{char}[/{BW_BG}]"
                    else:
                        line += char
                else:
                    if in_if:
                        if ghost_char.strip():
                            line += "[grey35 on grey30]·[/grey35 on grey30]"
                        else:
                            line += f"[{IF_BG}] [/{IF_BG}]"
                    elif in_bw:
                        if ghost_char.strip():
                            line += "[grey35 on grey35]·[/grey35 on grey35]"
                        else:
                            line += f"[{BW_BG}] [/{BW_BG}]"
                    else:
                        if ghost_char.strip():
                            line += "[grey35]·[/grey35]"
                        else:
                            line += " "
            lines.append(line)
        
        # Add detailed frequency labels
        major_tick_mhz = 0.5
        minor_tick_mhz = 0.1

        def freq_to_col(freq):
            return int((freq - overview_start) / overview_span * width)

        tick_line = [" "] * width
        f = overview_start
        while f <= overview_end:
            col = freq_to_col(f)
            if 0 <= col < width:
                if abs((f / major_tick_mhz) - round(f / major_tick_mhz)) < 1e-6:
                    tick_line[col] = "┼"
                else:
                    tick_line[col] = "┬"
            f += minor_tick_mhz

        lines.append("".join(tick_line))

        labels = [" "] * width

        def put_label(text, pos):
            start = max(0, pos - len(text) // 2)
            end = min(width, start + len(text))
            for i, c in enumerate(text[:end - start]):
                labels[start + i] = c

        f = overview_start
        while f <= overview_end:
            if abs((f / major_tick_mhz) - round(f / major_tick_mhz)) < 1e-6:
                col = freq_to_col(f)
                put_label(f"{f:.1f}", col)
            f += major_tick_mhz

        put_label(f"{overview_start:.1f}", 1)
        put_label(f"{overview_end:.1f}", width - 4)
        put_label(f"{display_freq:.1f}", cursor_pos)

        lines.append("".join(labels))
        
        return "\n".join(lines)

    # Expected peak deviation per FM mode, so the discriminator scales each to a similar
    # loudness instead of narrowband FM coming out ~30 dB quieter than broadcast FM.
    MODE_DEVIATION_HZ = {"WFM": 75000.0, "FM": 5000.0, "NFM": 2500.0}

    def _reset_audio_dsp(self):
        """Drop the channel filter, oscillator and decimation state so the next audio block
        rebuilds them cleanly. Called on any tune, mode or width change."""
        self._dsp = None
        self._wfm_audio_dec = None
        self._audio_last_sample = None
        self._audio_deemph_state = 0.0
        self._agc_gain = None
        self._nfm_agc_db = 0.0
        self._cw_phase = 0.0
        self.audio_phase = 0.0
        # audio band-limit filter state
        self._audio_lp_taps = None
        self._audio_lp_tail = None
        self._audio_hp_sos = None
        self._audio_hp_zi = None
        self._audio_hp_dc = None
        self._audio_hp_hz = None
        self._sq_fade_gain = 1.0        # squelch fade envelope (0 shut .. 1 open)
        self._rds = None
        self._morse = None
        self._vor = None

    def _channel_plan(self):
        """Per-mode channel/audio parameters derived from the mode and the IF bandwidth.

        Returns a dict with the complex channel rate, its pass/stop band, any sideband, the
        FM deviation and the audio post-filter. The passband is derived from if_bw_khz so the
        passband drag (PR #229) actually changes selectivity."""
        mode = self.modulation
        bw_hz = max(1000.0, float(self.if_bw_khz) * 1000.0)
        audio = float(self.audio_rate)
        if mode == "WFM":
            # discriminate at a wide intermediate rate, then decimate the audio down. The
            # audio-rate decimator already low-passes at 15 kHz, so there is no separate
            # audio band-limit (audio_lp/hp None); de-emphasis finishes the job.
            total = max(1, int(round(self.sample_rate / 240000.0)))
            out_rate = self.sample_rate / total
            passband = min(bw_hz / 2.0, 100000.0)
            stop = min(out_rate / 2.0 * 0.9, passband + 40000.0)
            audio_decim = max(1, int(round(out_rate / audio)))
            return {"out_rate": out_rate, "passband": passband, "stop": stop,
                    "sideband": None, "deviation": self.MODE_DEVIATION_HZ["WFM"],
                    "audio_decim": audio_decim, "audio_cut": 15000.0, "detector": "fm",
                    "level": "fixed", "audio_lp": None, "audio_hp": None}
        # everything else lands directly at the audio rate
        if mode == "NFM":
            # pass the whole channel (if_bw is the channel width, +-bw/2); then a 300 Hz-3 kHz
            # speech band (drops CTCSS + the tuning-offset DC) and a slow AGC for varying dev
            passband = bw_hz / 2.0
            stop = bw_hz / 2.0 * 1.4
            return {"out_rate": audio, "passband": passband, "stop": stop, "sideband": None,
                    "deviation": self.MODE_DEVIATION_HZ["NFM"], "audio_decim": 1,
                    "detector": "fm", "level": "nfm_agc", "audio_lp": 3600.0, "audio_hp": 250.0}
        if mode == "FM":
            passband = bw_hz / 2.0
            stop = bw_hz / 2.0 * 1.4
            return {"out_rate": audio, "passband": passband, "stop": stop, "sideband": None,
                    "deviation": self.MODE_DEVIATION_HZ["FM"], "audio_decim": 1,
                    "detector": "fm", "level": "fixed",
                    "audio_lp": min(bw_hz / 2.0, 12000.0), "audio_hp": 50.0}
        if mode in ("USB", "LSB"):
            width = min(bw_hz, 4000.0)
            return {"out_rate": audio, "passband": width, "stop": width * 1.3,
                    "sideband": mode.lower(), "deviation": 0.0, "audio_decim": 1,
                    "detector": "ssb", "level": "agc", "audio_lp": 2800.0, "audio_hp": 300.0}
        if mode == "CW":
            width = max(bw_hz, 500.0)
            return {"out_rate": audio, "passband": width, "stop": width * 1.5,
                    "sideband": "usb", "deviation": 0.0, "audio_decim": 1,
                    "detector": "cw", "level": "agc", "audio_lp": 1200.0, "audio_hp": 300.0}
        if mode == "AM":
            passband = bw_hz / 2.0 * 0.9
            return {"out_rate": audio, "passband": passband, "stop": bw_hz / 2.0 * 1.2,
                    "sideband": None, "deviation": 0.0, "audio_decim": 1,
                    "detector": "am", "level": "agc",
                    "audio_lp": min(bw_hz / 2.0, 5000.0), "audio_hp": 50.0}
        # DSB and anything else
        passband = bw_hz / 2.0 * 0.9
        return {"out_rate": audio, "passband": passband, "stop": bw_hz / 2.0 * 1.2,
                "sideband": None, "deviation": 0.0, "audio_decim": 1,
                "detector": "dsb", "level": "agc",
                "audio_lp": min(bw_hz / 2.0, 4500.0), "audio_hp": 50.0}

    def _build_audio_dsp(self):
        """Build (or rebuild) the channel processor for the current tune/mode/width."""
        plan = self._channel_plan()
        self._dsp = ChannelDSP(
            np, self.sample_rate, plan["out_rate"], plan["passband"], plan["stop"],
            offset_hz=self.audio_offset_hz, sideband=plan["sideband"],
        )
        self._dsp_plan = plan
        self._wfm_audio_dec = None
        if plan["audio_decim"] > 1:
            taps = lowpass_taps(np, plan["audio_cut"], plan["out_rate"],
                                max(plan["out_rate"] * 0.05, 2000.0))
            self._wfm_audio_dec = _FirDecimator(np, taps.astype(np.float32), plan["audio_decim"])
        self._design_audio_filters(plan)
        return plan

    def _update_audio_offset(self):
        if self.center_mhz is None:
            self.audio_offset_hz = 0.0
        else:
            self.audio_offset_hz = (self.audio_target_mhz - self.center_mhz) * 1e6
        # a frequency change within the span invalidates the channel oscillator offset
        self._dsp = None

    def _build_fir_taps(self, cutoff_hz, trans_hz=None):
        """Windowed-sinc audio low-pass, normalised against the AUDIO rate (48 kHz). The old
        code divided by sample_rate (2.4 MS/s), which put the cutoff ~50x too low (~450 Hz)
        and muffled the whole speech/presence band. `cutoff_hz` is the -6 dB point."""
        if not cutoff_hz or cutoff_hz <= 0:
            return None
        # a fairly tight transition so the passband is flat well before the -6 dB cutoff
        trans = trans_hz or max(cutoff_hz * 0.2, 400.0)
        return lowpass_taps(np, cutoff_hz, self.audio_rate, trans).astype(np.float32)

    def _update_audio_filter(self):
        """(Re)design the post-detector audio band-limit for the current mode. Safe to call
        on any config change; the channel DSP itself is rebuilt lazily in _build_audio_dsp."""
        self._design_audio_filters(self._channel_plan())

    def _design_audio_filters(self, plan):
        lp = plan.get("audio_lp")
        hp = plan.get("audio_hp")
        self._audio_lp_taps = self._build_fir_taps(lp) if lp else None
        self._audio_lp_tail = None
        self._audio_hp_sos = None
        self._audio_hp_zi = None
        self._audio_hp_dc = None
        if hp:
            try:
                from scipy.signal import butter
                # order 4 so the corner is steep: ~flat at the edge but CTCSS/DC well down
                self._audio_hp_sos = butter(4, hp, btype="highpass", fs=self.audio_rate, output="sos")
            except Exception:
                self._audio_hp_sos = None       # fall back to the one-pole DC blocker below
            self._audio_hp_hz = float(hp)
        else:
            self._audio_hp_hz = None

    def _audio_bandlimit(self, x):
        """High-pass (removes CTCSS/sub-audible rumble and the tuning-offset DC) then
        low-pass (speech/programme band), with filter state carried across blocks."""
        if len(x) == 0:
            return x
        # --- high-pass ---
        if self._audio_hp_hz:
            if self._audio_hp_sos is not None:
                try:
                    from scipy.signal import sosfilt, sosfilt_zi
                    if self._audio_hp_zi is None:
                        self._audio_hp_zi = sosfilt_zi(self._audio_hp_sos) * float(x[0])
                    x, self._audio_hp_zi = sosfilt(self._audio_hp_sos, x, zi=self._audio_hp_zi)
                    x = x.astype(np.float32)
                except Exception:
                    self._audio_hp_sos = None
            if self._audio_hp_sos is None:
                x = self._dc_block(x)
        # --- low-pass ---
        taps = self._audio_lp_taps
        if taps is not None:
            if self._audio_lp_tail is None:
                self._audio_lp_tail = np.zeros(len(taps) - 1, dtype=np.float32)
            buf = np.concatenate([self._audio_lp_tail, x.astype(np.float32)])
            self._audio_lp_tail = buf[-(len(taps) - 1):]
            x = np.convolve(buf, taps, mode="valid")
        return x.astype(np.float32)

    def _dc_block(self, x):
        """One-pole high-pass DC blocker, used when scipy is missing. Keeps state so the
        stream stays continuous."""
        r = self._audio_hp_dc
        if r is None:
            r = max(0.0, 1.0 - 2.0 * np.pi * self._audio_hp_hz / self.audio_rate)
            self._audio_hp_dc = r
            self._hp_x1 = 0.0
            self._hp_y1 = 0.0
        y = np.empty_like(x, dtype=np.float32)
        x1, y1 = self._hp_x1, self._hp_y1
        for i in range(len(x)):
            y1 = x[i] - x1 + r * y1
            x1 = x[i]
            y[i] = y1
        self._hp_x1, self._hp_y1 = x1, y1
        return y

    def _nfm_agc(self, audio):
        """Slow audio AGC for NFM (CB/PMR/ham), whose deviation varies widely. Aims for a
        healthy RMS, trims only +-AGC_RANGE dB around the fixed nominal, attacks fast and
        releases slow, and is frozen while the squelch is shut so silence does not pump up
        into hiss."""
        if len(audio) == 0:
            return audio
        cur = self._nfm_agc_db
        if self.squelch_open:
            rms = float(np.sqrt(np.mean(audio.astype(np.float64) ** 2))) + 1e-9
            desired = 20.0 * np.log10(AUDIO_NFM_TARGET_RMS / rms)
            desired = max(-AUDIO_NFM_AGC_RANGE_DB, min(AUDIO_NFM_AGC_RANGE_DB, desired))
            dt = len(audio) / float(self.audio_rate)
            tau = AUDIO_NFM_AGC_ATTACK_S if desired < cur else AUDIO_NFM_AGC_RELEASE_S
            alpha = float(np.exp(-dt / tau))
            cur = alpha * cur + (1.0 - alpha) * desired
            self._nfm_agc_db = cur
        return (audio * (10.0 ** (cur / 20.0))).astype(np.float32)

    def _apply_deemph(self, x):
        if self.modulation != "WFM" or len(x) == 0:
            return x
        tau = 50e-6                            # 50 us: the European FM de-emphasis time constant
        alpha = float(np.exp(-1.0 / (self.audio_rate * tau)))
        b = [1.0 - alpha]
        a = [1.0, -alpha]
        try:
            from scipy.signal import lfilter, lfiltic
            if not isinstance(self._audio_deemph_state, np.ndarray):
                # carry the one-pole state across blocks (zi) so there is no click
                self._audio_deemph_state = lfiltic(b, a, [self._audio_deemph_state or 0.0])
            y, self._audio_deemph_state = lfilter(b, a, x, zi=self._audio_deemph_state)
            return y.astype(np.float32)
        except Exception:
            # fallback one-pole IIR (correct, just not vectorised) if scipy is missing
            y = np.empty_like(x)
            prev = self._audio_deemph_state if np.isscalar(self._audio_deemph_state) else 0.0
            for i in range(len(x)):
                prev = alpha * prev + (1 - alpha) * x[i]
                y[i] = prev
            self._audio_deemph_state = prev
            return y

    def _ssb_bfo_hz(self, mode):
        if mode == "CW":
            return 700.0
        return 0.0

    def fine_tune_step_mhz(self):
        if self.modulation in ("USB", "LSB"):
            return 0.001
        if self.modulation == "CW":
            return 0.0005
        # On a channelised band (PMR446, CB) nudge by the plan's own spacing so a step lands on
        # the next channel instead of knocking a 12.5 kHz grid off by a flat 10 kHz.
        profile = self.active_band_profile()
        if profile and profile.get("channel_plan"):
            spacing = profile.get("candidate_spacing_mhz")
            if spacing:
                return round(float(spacing), 6)
        if self.modulation in ("AM", "DSB", "NFM"):
            return 0.01
        return 0.1

    def _audio_demod_loop(self):
        try:
            self._audio_demod_body()
        except Exception as exc:  # surfaced to the user, not swallowed
            self.audio_error = f"Audio decoder stopped: {exc}"[:80]
            log(f"SDR: {self.audio_error}")
            self.audio_stop.set()
        finally:
            self.demod_running = False

    def _squelch_update(self, snr_db, now=None):
        """Squelch decision on the tuned channel's dB over noise.

        Opens above squelch_level / 3 dB (level 30 -> 10 dB over noise),
        with hysteresis and a short hang time.
        """
        if self.squelch_level <= 0:
            self.squelch_open = True
            return True
        now = time.time() if now is None else now
        open_at = self.squelch_level / 3.0
        close_at = open_at - self.squelch_hysteresis_db
        was_open = self.squelch_open
        if snr_db > open_at or (self.squelch_open and snr_db > close_at):
            self.squelch_open = True
            self._squelch_hang_until = now + self.squelch_hang_s
        elif now < self._squelch_hang_until:
            self.squelch_open = True
        else:
            self.squelch_open = False
        if was_open and not self.squelch_open and self.audio_enabled:
            self._count_drop(DROP_SQUELCH)          # the sound went quiet because the signal did, not a fault
        return self.squelch_open

    def snr_db(self):
        """Tuned signal level above the noise floor of the current spectrum."""
        if self.s_meter_db is None or not self.spectrum:
            return None
        floor = sorted(self.spectrum)[int(len(self.spectrum) * 0.2)]
        return self.s_meter_db - floor

    def _check_audio_health(self, now=None):
        """Notice a sound output that has died or stopped taking audio, and put it back when the user had
        asked for sound: the player is restarted, a few times, with a growing wait. A decoder that failed
        is only reported, as before."""
        now = time.time() if now is None else now
        if not self.audio_enabled:
            if (self._audio_wanted and self._audio_resume_at and now >= self._audio_resume_at
                    and self.link_state == "ok"):
                self._audio_resume_at = 0.0
                self.start_audio(_resume=True)
                if self.audio_enabled:
                    self._count_drop(DROP_AUDIO_RESTARTED)
                    self.drop_notice = "Audio output restarted"
                    log("SDR: audio output restarted")
                else:
                    self._audio_wanted = False       # start_audio has said why in audio_error
                    self._count_drop(DROP_GAVE_UP)
            return
        thread_dead = self.audio_thread is None or not self.audio_thread.is_alive()
        player_dead = self.paplay_proc is not None and self.paplay_proc.poll() is not None
        since = self._audio_write_since
        stalled = bool(not thread_dead and not player_dead and since and now - since > AUDIO_STALL_S)
        if not (thread_dead or player_dead or stalled):
            if self._audio_restarts and now - self._audio_started_at > AUDIO_SETTLED_S:
                self._audio_restarts = 0
            return
        if thread_dead and not player_dead and self.audio_error:
            log(f"SDR: {self.audio_error}")          # the decoder itself failed: report it, do not loop on it
            self.stop_audio()
            return
        self._count_drop(DROP_SINK_STALL if stalled else DROP_SINK_EXIT)
        what = ("Audio output stalled" if stalled else
                "Audio output stopped (paplay exited)" if player_dead else "Audio decoder stopped")
        wanted = self._audio_wanted
        self._audio_restarts += 1
        self.stop_audio(_keep_wanted=True, _player_first=stalled)
        if wanted and self._audio_restarts <= AUDIO_RESTARTS_MAX:
            self.audio_error = f"{what}, restarting it"
            self._audio_resume_at = now + drop_backoff(self._audio_restarts, 8.0)
        elif wanted:
            self._audio_wanted = False
            self._count_drop(DROP_GAVE_UP)
            self.audio_error = f"{what}. It keeps stopping: check the sound output, then turn Listen on again"
        else:
            self.audio_error = what
        log(f"SDR: {self.audio_error}")

    def _audio_demod_body(self):
        self.demod_running = True
        self._update_audio_filter()

        while not self.audio_stop.is_set():
            with self.iq_cond:
                if not self.iq_ring:
                    self.iq_cond.wait(timeout=0.1)
                    if self.audio_stop.is_set():
                        break
                    if not self.iq_ring:
                        continue
                # drain everything queued and process it as one block: fewer Python
                # iterations and bigger vectorised ops, which matters on the Pi
                chunk = b"".join(self.iq_ring)
                self.iq_ring.clear()

            if not chunk:
                continue

            _require_numpy()
            iq_u8 = np.frombuffer(chunk, dtype=np.uint8).astype(np.float32)
            iq_u8 -= 127.5
            i = iq_u8[0::2]
            q = iq_u8[1::2]
            # complex64 keeps the full-rate mix and filters at half the cost of complex128
            x = (i + 1j * q).astype(np.complex64)
            if len(x) == 0:
                continue

            audio = self._demod_block(x)
            if audio is None or len(audio) == 0:
                continue

            audio = self._apply_squelch_fade(audio)     # fade, not a hard mute, so no click
            gain = 10 ** (self.audio_gain / 20.0)
            audio = soft_limit(np, audio * gain)         # soft knee instead of a hard clip
            pcm16 = (np.clip(audio, -1.0, 1.0) * 32767.0).astype(np.int16)
            rec = self.audio_recorder
            if rec is not None:
                try:
                    rec.write(pcm16)
                except Exception as exc:
                    self.recording_error = f"Audio recording stopped: {exc}"
                    if self.audio_recorder is rec:
                        self.stop_audio_recording()
            self._note_heard(pcm16)
            pcm = self._turned_down(pcm16).tobytes()

            player = self.paplay_proc                    # the health check may take the player away meanwhile
            if player and player.stdin:
                self._audio_write_since = time.time()    # a write that never returns is a stalled output
                try:
                    player.stdin.write(pcm)
                except (BrokenPipeError, OSError, ValueError):
                    self.audio_stop.set()
                    break
                finally:
                    self._audio_write_since = 0.0

        self.demod_running = False

    def _note_heard(self, pcm16):
        """How loud a real signal is, 0 to 1. Plain noise with the squelch open is not one."""
        snr = self.audio_channel_snr
        if snr is None or snr < HEARD_SNR_DB:
            return
        level = float(np.sqrt(np.mean(np.square(pcm16[::4], dtype=np.float32)))) / 32767.0
        if level > 0.003:
            self._heard = (time.monotonic(), min(1.0, (level * 5) ** 0.6))
            parts = np.array_split(np.abs(pcm16[::4].astype(np.float32)), WAVE_BARS)
            peaks = np.array([part.max() if len(part) else 0.0 for part in parts])
            self._wave = tuple((peaks / max(1.0, peaks.max()) * self._heard[1]).tolist())

    def heard_level(self, now=None):
        """0 when no station is coming in now, otherwise how loud it is up to 1."""
        when, level = self._heard
        return level if self.audio_enabled and (time.monotonic() if now is None else now) - when < 0.6 else 0.0

    def heard_wave(self):
        """The shape of the newest piece of a real signal, as WAVE_BARS levels from 0 to 1, or () when there is none."""
        return self._wave if self.heard_level() else ()

    def _turned_down(self, pcm16):
        """The sound as it goes to the speaker, which slides to a new level so that it never clicks. Recordings are not touched."""
        want, was = min(1.0, max(0.0, float(self.duck))), self._ducked
        self._ducked = want
        if want == was == 1.0:
            return pcm16
        slide = np.minimum(1.0, np.arange(len(pcm16), dtype=np.float32) / (0.03 * self.audio_rate))
        return (pcm16 * (was + (want - was) * slide)).astype(np.int16)

    def _demod_block(self, x):
        """Turn one block of raw complex IQ (at sample_rate) into 48 kHz audio using the
        channel filter path. Pure given the persistent DSP state; shared with the tests.

        IQ -> frequency shift -> complex channel filter + staged decimation -> demodulator
        -> audio filter/resample -> volume (applied by the caller)."""
        if self._dsp is None:
            self._build_audio_dsp()
        plan = self._dsp_plan

        # squelch measured on the raw span at the channel offset. channel_snr_db only looks
        # at a short prefix, so only mix that prefix rather than the whole block at 2.4 MS/s.
        probe_n = min(len(x), SNR_SEGMENT * SNR_SEGMENTS)
        probe = x[:probe_n]
        if self.audio_offset_hz:
            probe = probe * np.exp(
                -1j * (2 * np.pi * self.audio_offset_hz / self.sample_rate)
                * np.arange(probe_n)).astype(probe.dtype)
        snr = channel_snr_db(probe, self.sample_rate, self.if_bw_khz * 1000.0)
        self.audio_channel_snr = snr
        self._squelch_update(snr)

        chan = self._dsp.process(x)       # complex channel at plan['out_rate']
        if len(chan) == 0:
            return None
        rate = plan["out_rate"]
        detector = plan["detector"]

        if detector == "fm":
            audio, self._audio_last_sample = fm_discriminate(
                np, chan, self._audio_last_sample, rate, plan["deviation"])
            if self.rds_enabled and self.modulation == "WFM":
                self._feed_rds(audio, rate)
        elif detector == "cw":
            # keep a BFO: shift the one-sided channel up so a zero-beat carrier becomes an
            # audible tone, then take the real part.
            bfo = self._ssb_bfo_hz("CW")
            n = np.arange(len(chan))
            ph = getattr(self, "_cw_phase", 0.0)
            chan = chan * np.exp(1j * (ph + 2 * np.pi * bfo / rate * n))
            self._cw_phase = (ph + 2 * np.pi * bfo / rate * len(chan)) % (2 * np.pi)
            audio = np.real(chan).astype(np.float32)
            audio = audio - np.mean(audio)
        elif detector == "am":
            audio = np.abs(chan).astype(np.float32)
            # Let VOR remove DC over its full window. Subtracting each short
            # block's mean distorts the 30 Hz phase before the decoder sees it.
            if self.vor_enabled:
                self._feed_vor(audio, rate)
            audio = audio - np.mean(audio)
        else:  # SSB and DSB
            audio = np.real(chan).astype(np.float32)
            audio = audio - np.mean(audio)

        # WFM: _wfm_audio_dec is the 15 kHz audio low-pass + decimation to 48 kHz; then
        # 50 us de-emphasis at the audio rate. WFM needs no separate speech band-limit.
        if self._wfm_audio_dec is not None:
            audio = self._wfm_audio_dec.process(audio).astype(np.float32)
            if len(audio) == 0:
                return None
        if detector == "fm" and self.modulation == "WFM":
            audio = self._apply_deemph(audio)

        # speech / programme audio band-limit (300 Hz-3 kHz for NFM etc.); no-op for WFM
        audio = self._audio_bandlimit(audio)

        # loudness: broadcast FM is a fixed gain; NFM gets a slow AGC on top; the rest use a
        # peak AGC so a weak channel is audible and a strong one is not clipped
        level = plan.get("level", "agc")
        if level == "fixed":
            audio = (audio * AUDIO_NOMINAL_LEVEL).astype(np.float32)
        elif level == "nfm_agc":
            audio = self._nfm_agc((audio * AUDIO_NOMINAL_LEVEL).astype(np.float32))
        else:
            audio = self._agc(audio)
        if self.morse_enabled and self.modulation in MORSE_MODES:
            self._feed_morse(audio)
        return audio

    def _apply_squelch_fade(self, audio):
        """Fade the audio in/out over ~5-10 ms as the squelch opens/closes, carrying the
        envelope across blocks, so a shut squelch mutes cleanly instead of clicking."""
        target = 1.0 if self.squelch_open else 0.0
        cur = self._sq_fade_gain
        n = len(audio)
        if cur == target:
            if target == 0.0:
                return np.zeros(n, dtype=np.float32)
            return audio
        fade = max(1, int(SQUELCH_FADE_S * self.audio_rate))
        step = n / float(fade)                      # fraction of a full fade in this block
        newg = min(target, cur + step) if target > cur else max(target, cur - step)
        env = np.linspace(cur, newg, n, endpoint=True).astype(np.float32)
        self._sq_fade_gain = float(newg)
        return (audio * env).astype(np.float32)

    def _agc(self, audio):
        """Gentle automatic level for AM/SSB/CW so a weak channel is audible and a strong
        one is not clipped, instead of the old raw-amplitude path."""
        if len(audio) == 0:
            return audio
        peak = float(np.max(np.abs(audio))) + 1e-9
        target = AUDIO_NOMINAL_LEVEL          # same headroom as FM, so volume behaves the same across modes
        g = target / peak
        g = min(g, 1000.0)
        prev = getattr(self, "_agc_gain", None)
        if prev is None:
            self._agc_gain = g
        else:
            # smooth so the level does not pump between blocks
            self._agc_gain = 0.9 * prev + 0.1 * g
        return (audio * self._agc_gain).astype(np.float32)
    
    def start_audio(self, freq_mhz=None, _resume=False):
        """Start FM audio demodulation and route to PulseAudio"""
        if not self.active:
            return
        if self.audio_enabled:
            return
        if not _resume:
            self._audio_restarts = 0
        self._audio_wanted = True
        self._audio_resume_at = 0.0
        self._audio_write_since = 0.0
        self._audio_started_at = time.time()

        if freq_mhz is None:
            freq_mhz = self.freq_mhz

        self.audio_target_mhz = freq_mhz
        self._update_audio_offset()
        self._update_audio_filter()
        self.audio_stop.clear()
        self.audio_noise_est = None
        self._reset_audio_dsp()
        self._audio_buf.clear()
        with self.iq_cond:
            self.iq_ring.clear()
            self.iq_cond.notify_all()

        if not (self.panadapter_proc and self.panadapter_proc.poll() is None):
            self.start_panadapter()
            self.prime_spectrum()

        try:
            self.audio_error = None
            self.paplay_proc = subprocess.Popen(
                [
                    "paplay",
                    "--client-name=AIO v2 SDR",         # so a volume remembered for another program cannot silence it
                    "--volume=65536",
                    "--format=s16le",
                    "--rate=48000",
                    "--channels=1",
                    "--raw",
                ],
                stdin=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                preexec_fn=_die_with_parent,
            )

            self.audio_enabled = True
            self.audio_thread = threading.Thread(target=self._audio_demod_loop, daemon=True)
            self.audio_thread.start()
            self.dirty = True
            debug(f"SDR audio started at {freq_mhz} MHz")
            log(f"SDR audio: {freq_mhz} MHz → PulseAudio (gain {self.audio_gain} dB)")
        except Exception as e:
            self.audio_enabled = False
            if isinstance(e, FileNotFoundError):
                self.audio_error = "paplay not found (install pulseaudio-utils)"
            else:
                self.audio_error = f"Audio start failed: {e}"[:80]
            debug(f"SDR audio start failed: {e}")
            log(f"SDR audio failed: {e}")
            self.paplay_proc = None
            self.audio_thread = None
            self._audio_wanted = False

    def stop_audio(self, _keep_wanted=False, _player_first=False):
        """Stop FM audio demodulation"""
        if not _keep_wanted:
            if self._audio_resume_at:
                self.audio_error = None             # a restart was waiting: the user has turned the sound off
            self._audio_wanted = False
            self._audio_resume_at = 0.0
        if not self.audio_enabled:
            return

        self.audio_enabled = False
        self.audio_stop.set()
        with self.iq_cond:
            self.iq_ring.clear()
            self.iq_cond.notify_all()

        if _player_first and self.paplay_proc:
            # The decoder is stuck in a write the player will never take: ending the player frees it.
            try:
                terminate_process(self.paplay_proc)
            finally:
                self.paplay_proc = None

        if self.audio_thread:
            self.audio_thread.join(timeout=1.0)
            self.audio_thread = None
        self.stop_audio_recording()

        if self.paplay_proc:
            try:
                terminate_process(self.paplay_proc)
            finally:
                self.paplay_proc = None

        self.dirty = True
        debug("SDR audio stopped")
        log("SDR audio stopped")

    # ---- recording (#451) and decoders (#453). Receive only: none of this transmits.
    def recording_freq_hz(self):
        return float(self.freq_mhz) * 1e6

    def start_iq_recording(self, folder=None):
        """Record the raw cu8 stream the reader already takes from rtl_sdr. Returns the path or None."""
        if not self.active or self.iq_recorder is not None:
            return getattr(self.iq_recorder, "path", None)
        from . import recorder
        self.iq_recorder = recorder.IQWriter(
            self.recording_freq_hz(), self.sample_rate, gain=self._rf_gain_arg(),
            upconverter_mhz=self.upconverter_mhz, folder=folder, threaded=True,
            center_hz=float(self.center_mhz or self.freq_mhz) * 1e6)
        if self.iq_recorder.stopped:
            self.stop_iq_recording()
            raise OSError(self.recording_error)
        self.dirty = True
        log(f"SDR: recording I/Q to {self.iq_recorder.path}")
        return self.iq_recorder.path

    def stop_iq_recording(self):
        rec, self.iq_recorder = self.iq_recorder, None
        if rec is None:
            return None
        self.dirty = True
        try:
            path = rec.close()
        except Exception as e:
            self.recording_error = f"Could not finalise the I/Q recording: {e}"
            return None
        if getattr(rec, "stopped", None):
            reason = "low disk space" if rec.stopped == "low_disk" else "write failed"
            self.recording_error = f"I/Q recording stopped: {reason}. Check the partial file in Media."
            return None
        return path

    def start_audio_recording(self, folder=None):
        """Record the demodulated audio as WAV. Needs Listen on, since the audio thread writes it."""
        if not self.active or self.audio_recorder is not None:
            return getattr(self.audio_recorder, "path", None)
        from . import recorder
        self.audio_recorder = recorder.WavWriter(self.recording_freq_hz(), self.audio_rate,
                                                 folder=folder, mode=self.modulation)
        self.dirty = True
        log(f"SDR: recording audio to {self.audio_recorder.path}")
        return self.audio_recorder.path

    def stop_audio_recording(self):
        rec, self.audio_recorder = self.audio_recorder, None
        if rec is None:
            return None
        self.dirty = True
        try:
            return rec.close()
        except Exception as e:
            self.recording_error = f"Could not finalise the audio recording: {e}"
            return None

    def stop_recordings(self):
        return [p for p in (self.stop_iq_recording(), self.stop_audio_recording()) if p]

    def stop_recordings_on_retune(self, freq_mhz):
        """A recording belongs to one frequency, so a retune away from it ends it."""
        if self.iq_recorder is None and self.audio_recorder is None:
            return
        if freq_mhz is not None and self.freq_mhz is not None and abs(float(freq_mhz) - float(self.freq_mhz)) < 1e-9:
            return
        self.recording_stopped.extend(self.stop_recordings())

    def _feed_rds(self, mpx, rate):
        try:
            if self._rds is None:
                from .rds import RdsReceiver
                self._rds = RdsReceiver(rate)
            self._rds.feed(mpx)
        except Exception as e:
            debug(f"SDR: RDS decode off after error: {e}")
            self.rds_enabled = False
            self._rds = None

    def _feed_morse(self, audio):
        try:
            if self._morse is None:
                from .morse import MorseDecoder
                self._morse = MorseDecoder(self.audio_rate)
            self._morse.feed(audio)
        except Exception as e:
            debug(f"SDR: Morse decode off after error: {e}")
            self.morse_enabled = False
            self._morse = None

    def _feed_vor(self, audio, rate):
        try:
            if self._vor is None or self._vor.rate != int(rate):
                from .vor import Decoder
                self._vor = Decoder(rate)
            self._vor.feed(audio)
        except Exception as e:
            debug(f"SDR: VOR decode off after error: {e}")
            self.vor_enabled = False
            self._vor = None

    def vor_state(self):
        v = self._vor
        return v.state() if (v is not None and self.vor_enabled and self.modulation == "AM") else None

    def rds_state(self):
        r = self._rds
        return r.state() if (r is not None and self.modulation == "WFM") else None

    def morse_state(self):
        m = self._morse
        return m.state() if (m is not None and self.modulation in MORSE_MODES) else None

    def _for_receiver(self, argv):
        """argv told which receiver this engine is for. RTLSDR_DEVICE, when set, was already put in."""
        from . import dongles
        return argv if self.rtlsdr_device is not None else dongles.with_device(argv, self.receiver_key)

    def bias_problem(self):
        """Why antenna power must stay off here, or ''."""
        from . import dongles
        return "" if self.rtlsdr_device is not None else dongles.bias_problem(self.receiver_key, self.upconverter_mhz)

    def _rtl_biast_cmds(self, enabled):
        """Always names the receiver. Without -d the tool takes the first one it finds, which with two plugged in
        could put voltage on the other one's antenna lead."""
        device = str(self.rtlsdr_device) if self.rtlsdr_device is not None else "0"
        direct = self._for_receiver(["rtl_biast", "-d", device, "-b", "1" if enabled else "0"])
        return [["sudo", "-n", *direct], direct]

    def set_bias_t(self, enabled):
        """Enable or disable RTL-SDR bias-t"""
        if not self.active:
            return False
        problem = self.bias_problem()
        if problem and (enabled or not self.bias_t_enabled):
            self.last_bias_t_error = problem if enabled else None
            if enabled:
                log(f"SDR: bias-t stays off: {problem}")
            return not enabled

        was_panadapter_running = bool(self.panadapter_proc and self.panadapter_proc.poll() is None)
        if was_panadapter_running:
            debug("SDR: pausing panadapter for bias-t toggle")
            self.stop_panadapter()

        try:
            last_error = ""
            for cmd in self._rtl_biast_cmds(enabled):
                result = subprocess.run(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=1,
                )
                if power.DEBUG:
                    debug(f"SDR: bias-t cmd: {' '.join(cmd)}")
                    debug(f"SDR: bias-t rc={result.returncode}")
                    out = (result.stderr or result.stdout or "").strip()
                    if out:
                        debug(f"SDR: bias-t out: {out[:120]}")
                if result.returncode == 0:
                    self.bias_t_enabled = enabled
                    self.last_bias_t_error = None
                    debug(f"SDR: bias-t {'enabled' if enabled else 'disabled'}")
                    log(f"SDR: bias-t {'ON' if enabled else 'OFF'}")
                    if was_panadapter_running:
                        self.start_panadapter()
                        self.prime_spectrum()
                    return True
                last_error = (result.stderr or result.stdout or "").strip()

            self.last_bias_t_error = last_error or "unknown error"
            debug(f"SDR: bias-t toggle failed: {self.last_bias_t_error[:120]}")
            log(f"SDR: bias-t toggle failed - {self.last_bias_t_error[:60]}")
            return False
        except (OSError, subprocess.TimeoutExpired) as e:
            self.last_bias_t_error = str(e)
            debug(f"SDR: bias-t toggle failed: {e}")
            log(f"SDR: bias-t toggle failed - {str(e)[:60]}")
            return False
        finally:
            if was_panadapter_running and not self.panadapter_proc:
                self.start_panadapter()
                self.prime_spectrum()
    
    def get_status(self):
        """Return status string"""
        if not self.active:
            return self.status_reason

        if self.link_state != "ok" and self.last_error:
            return self.last_error

        audio_status = f" 🔊 Sq:{self.squelch_level}" if self.audio_enabled else ""

        if not self.scan_enabled:
            return f"Ready (not scanning){audio_status}"

        if self.seek_active:
            direction = "→" if self.seek_dir > 0 else "←"
            return f"Seeking {direction} {self.freq_mhz:.1f} MHz...{audio_status}"

        if self.changing_freq or self.pending_freq is not None:
            display_freq = self.pending_freq if self.pending_freq is not None else self.freq_mhz
            return f"Tuning {display_freq:.1f} MHz | BW {self.bandwidth_mhz:.1f} MHz...{audio_status}"

        if self.s_meter_db is not None:
            return f"{self.modulation} | {self.freq_mhz:.2f} MHz | BW {self.bandwidth_mhz:.1f} MHz{audio_status}"

        return f"{self.modulation} | {self.freq_mhz:.2f} MHz | BW {self.bandwidth_mhz:.1f} MHz{audio_status}"
