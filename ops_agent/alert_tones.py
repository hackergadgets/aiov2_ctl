# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""The Radar page's alert tones, synthesised as numpy arrays.

These are the three sounds the Radar page makes when its Sound option is on, ported from Stephen Paul's native
beeper (native/src/beeper.cpp and beeper.h in Spectral):

  beep()   a tracker is in range   1200 Hz, 50 ms; the page beeps faster the nearer the tag is
  ping()   something is moving      a chirp falling from 1500 Hz to 650 Hz
  flock()  a HIGH Flock match       two falling tones, sounded twice

Stephen rendered these waveforms once and wrote them to ALSA from a thread of its own. Here we keep only the
waveform maths, as pure numpy, so the shapes can be tested without a sound device and handed to whatever plays
them. The values are the page's: the frequencies, the gains, the exponential ramps and the few milliseconds of
raised cosine at each end that take the click off a square start (edge, below).

THESE ARE LOCAL SPEAKER TONES, NOT A RADIO SIGNAL. Nothing here is transmitted and nothing here goes anywhere
near txguard: the samples are audio for the kit's own headphone out, not RF for an antenna. This is a beeper, not
an alerting transmitter: it does not and must not synthesise any over-the-air alert frame (no SAME or EAS, no
406 MHz beacon). Those stay out of this project entirely.

Difference from the page, said plainly: the browser could ramp a gain to exactly zero; an exponential ramp cannot
reach zero, so the page (and Stephen's port) ramp towards a tiny floor (0.001) instead, which we keep.
"""
import io
import subprocess
import wave

import numpy as np

RATE = 48000                       # samples a second, as the native beeper used
FULL = 32767.0                     # full scale for signed 16 bit
_EPS = 1e-9


def ramp(v0, v1, u, T):
    """Web Audio's exponentialRampToValueAtTime, elementwise: v0 * (v1 / v0) ** (u / T), held at the ends.

    From beeper.cpp's ramp(): below u = 0 it is v0, at or past u = T it is v1, and in between it sweeps
    exponentially. u may be a scalar or a numpy array; the result follows its shape. v0 must not be zero (an
    exponential ramp has no zero to start from), which is why the gains ramp towards a small floor, never to 0.
    """
    u = np.asarray(u, dtype=float)
    frac = np.clip(u / float(T), 0.0, 1.0)
    out = float(v0) * np.power(float(v1) / float(v0), frac)
    return out


def edge(n, fade_samples):
    """A raised cosine fade of `fade_samples` at each end of an n sample window, as a numpy array of gains.

    From beeper.cpp's edge(): the browser started and stopped its oscillators square, which clicks, and on the
    kit's own speaker the click is louder than the tone, so a few milliseconds of 0.5 - 0.5 cos(pi * i / fade) are
    applied at each end. With no fade (or a window too short for two) it is all ones.
    """
    n = int(n)
    w = np.ones(n, dtype=float)
    f = int(fade_samples)
    if f <= 0 or n <= 0:
        return w
    f = min(f, n // 2 if n >= 2 else 0)
    if f <= 0:
        return w
    rise = 0.5 - 0.5 * np.cos(np.pi * np.arange(f) / f)
    w[:f] = rise
    w[n - f:] = rise[::-1]
    return w


def _quantise(signal):
    """A float waveform in roughly [-1, 1] to interleavable signed 16 bit, clamped exactly as beeper.cpp's put()
    clamps before it stores each sample."""
    return np.round(np.clip(signal, -1.0, 1.0) * FULL).astype(np.int16)


def beep(rate=RATE):
    """The near-tracker beep: 1200 Hz, 50 ms, gain 0.06. Returns int16 samples (beeper.cpp renderBeep)."""
    n = int(0.05 * rate)
    i = np.arange(n)
    fade = int(0.002 * rate)
    sig = 0.06 * np.sin(2 * np.pi * 1200.0 * i / rate) * edge(n, fade)
    return _quantise(sig)


def ping(rate=RATE):
    """The movement chirp: 1500 Hz to 650 Hz over 0.28 s, gain 0.07 to 0.001 over 0.32 s, stopping at 0.33 s.

    Returns int16 samples. The phase is accumulated the way beeper.cpp renderPing() accumulates it, one step of
    2 pi f / rate per sample, so the falling frequency is integrated rather than evaluated instantaneously.
    """
    n = int(0.33 * rate)
    i = np.arange(n)
    u = i / float(rate)
    f = ramp(1500.0, 650.0, u, 0.28)
    g = ramp(0.07, 0.001, u, 0.32)
    # phase[k] = sum of 2 pi f[j] / rate for j < k, matching the running "phase += ..." before each sample is put.
    phase = np.concatenate(([0.0], np.cumsum(2 * np.pi * f / rate)[:-1]))
    fade = int(0.003 * rate)
    sig = g * np.sin(phase) * edge(n, fade)
    return _quantise(sig)


def flock(rate=RATE):
    """A HIGH Flock match: 990, 740, 990, 740 Hz starting at 0, 0.16, 0.38, 0.54 s, each 0.15 s long and each
    falling in gain 0.07 to 0.001 over 0.14 s. Returns int16 samples (beeper.cpp renderFlock).

    The four tones are laid onto one silent buffer and summed where they would overlap (they do not here), then
    clamped on quantisation exactly as put() clamps.
    """
    n = int(0.69 * rate)
    buf = np.zeros(n, dtype=float)
    tones = ((990.0, 0.0), (740.0, 0.16), (990.0, 0.38), (740.0, 0.54))
    length = int(0.15 * rate)
    fade = int(0.002 * rate)
    win = edge(length, fade)
    i = np.arange(length)
    for hz, start in tones:
        at = int(start * rate)
        g = ramp(0.07, 0.001, i / float(rate), 0.14)
        tone = g * np.sin(2 * np.pi * hz * i / rate) * win
        end = min(n, at + length)
        buf[at:end] += tone[:end - at]
    return _quantise(buf)


# ---- wiring a hit to a tone and out to the speaker (#509) ------------------------------------------------

TONES = {"beep": beep, "ping": ping, "flock": flock}


def tone_for(source, level):
    """Which tone an alert should play, or None for silence (#509). A HIGH Flock match (level 'hot') gets the
    Flock chord, any other Flock match the falling ping, and a watch-list hit the short beep. Pure; the GUI
    passes the notification's source and level, and only plays when the alert_tones Settings gate is on."""
    if source == "flock":
        return "flock" if level == "hot" else "ping"
    if source == "watch":
        return "beep"
    return None


def wav_bytes(samples, rate=RATE):
    """A mono 16-bit WAV file, as bytes, wrapping the int16 samples. Pure and testable; this is what gets
    handed to a player such as aplay."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(rate))
        w.writeframes(np.asarray(samples, dtype=np.int16).tobytes())
    return buf.getvalue()


def volume_percent(value=None):
    """Normalise the saved alert volume, defaulting to the original tone level."""
    try:
        return max(0, min(100, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 100


def render(name, rate=RATE, volume=100):
    """The WAV bytes for a named tone at the given volume percentage, or None for an unknown name."""
    fn = TONES.get(name)
    if fn is None:
        return None
    samples = fn(rate)
    volume = volume_percent(volume)
    if volume != 100:
        samples = np.round(samples.astype(float) * (volume / 100))
    return wav_bytes(samples, rate)


def play(name, run=subprocess.Popen, rate=RATE, volume=100):
    """Play a named tone through aplay, reading the WAV from stdin. Returns True when the samples were handed
    over. Fail-silent: a missing aplay or sound device costs the tone, never the app. Call it off the Qt
    thread, since it waits for aplay to take the few kilobytes of audio."""
    volume = volume_percent(volume)
    if volume == 0:
        return False
    data = render(name, rate, volume)
    if data is None:
        return False
    try:
        p = run(["aplay", "-q", "-"], stdin=subprocess.PIPE)
        p.communicate(data)
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return False
    return True
