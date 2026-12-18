"""Who made what: the data behind the Credits panel, plus its little end-of-film tune.

Pure and testable. CREDITS is a plain list; credits_for(installed) keeps only the entries whose features
are present on this device, so the roll only thanks people for what is actually installed. An entry with
no `features` is always shown (the software as a whole, the board it runs on, the project it forks).

The tune is a short square-ish chiptune melody rendered to WAV bytes with ops_agent.alert_tones.wav_bytes,
so it plays through the same aplay path the alert tones use, and fails silent with no sound device.
"""
import subprocess

import numpy as np

# Features whose code was brought across from Spectral (see CREDITS.md): the app and its radio tools.
SPECTRAL_FEATURES = ("app", "sdr", "mesh", "gps", "adsb", "listening", "flipper", "wifi-active")

CREDITS = [
    {"role": "Software", "names": ["Shane Rounce"],
     "detail": "All the software in this fork", "features": ()},
    {"role": "Spectral", "names": ["Stephen Paul"],
     "detail": "The parts brought in from Spectral", "features": SPECTRAL_FEATURES},
    {"role": "Hardware", "names": ["Vileer, Hacker Gadgets"],
     "detail": "The uConsole AIO board", "features": ()},
    {"role": "Original aiov2_ctl", "names": ["Hacker Gadgets"],
     "detail": "The project this fork builds on", "features": ()},
    {"role": "Contributors", "names": ["p35h0z", "Jing Dong (j1n6)", "phutur1st", "Vileer"],
     "detail": "Fixes and improvements on GitHub", "features": ()},
]


def installed_keys(report):
    """The set of installed feature keys from a parsed features report ({'features': [row]}), or None
    when there is no report (an older aiov2_ctl), meaning 'assume everything'."""
    if not report or not isinstance(report.get("features"), list):
        return None
    return {r["key"] for r in report["features"] if isinstance(r, dict) and r.get("installed")}


def credits_for(installed=None, credits=None):
    """The credit entries to roll for this set of installed feature keys. None means no report: show all."""
    out = []
    for entry in (CREDITS if credits is None else credits):
        feats = entry.get("features") or ()
        if installed is None or not feats or any(f in installed for f in feats):
            out.append(entry)
    return out


def roll_lines(entries, title="aiov2_ctl", footer="Thanks for installing!"):
    """The text of the roll, one string per line (blank lines are spacing), top to bottom."""
    lines = [title, "", "", "CREDITS", "", ""]
    for e in entries:
        lines.append(e["role"].upper())
        lines.extend(e["names"])
        if e.get("detail"):
            lines.append("(" + e["detail"] + ")")
        lines += ["", ""]
    lines += ["", footer]
    return lines


def scroll_offset(elapsed_ms, view_h, content_h, px_per_s=40.0):
    """Where the top of the roll sits, in pixels from the top of the view. It starts just below the view
    and rises at px_per_s; once fully off the top it wraps round and starts again (a looping film roll)."""
    travel = view_h + content_h
    if travel <= 0:
        return 0.0
    moved = (max(0, elapsed_ms) / 1000.0 * px_per_s) % travel
    return view_h - moved


# ---- the tune: (MIDI note, beats); 0 is a rest. A cheery little I-V-vi-IV loop.
TUNE = [(72, 1), (76, 1), (79, 1), (76, 1), (74, 1), (79, 1), (83, 2),
        (76, 1), (81, 1), (84, 1), (81, 1), (77, 1), (81, 1), (79, 2), (0, 1)]
RATE = 22050


def midi_hz(note):
    """Equal-temperament frequency of a MIDI note number (69 is A4, 440 Hz)."""
    return 440.0 * 2 ** ((note - 69) / 12.0)


def tune_samples(tune=TUNE, bpm=200, rate=RATE, volume=0.25):
    """int16 samples for the tune: soft square waves with a quick decay so it chimes rather than buzzes."""
    beat = 60.0 / bpm
    parts = []
    for note, beats in tune:
        n = int(rate * beat * beats)
        if note <= 0:
            parts.append(np.zeros(n))
            continue
        t = np.arange(n) / rate
        wave_ = np.sign(np.sin(2 * np.pi * midi_hz(note) * t)) * 0.5 + np.sin(2 * np.pi * midi_hz(note) * t) * 0.5
        env = np.exp(-t * 5.0)
        env[: min(n, 64)] *= np.linspace(0, 1, min(n, 64))
        parts.append(wave_ * env)
    s = np.concatenate(parts) if parts else np.zeros(0)
    return (s * volume * 32767).astype(np.int16)


def tune_wav(rate=RATE):
    from .alert_tones import wav_bytes
    return wav_bytes(tune_samples(rate=rate), rate)


def start_tune(run=subprocess.Popen):
    """Start one play of the tune through aplay and return the process, or None (no aplay, no device).
    The panel calls this again when the last play ends, so it loops; stop it with stop_tune."""
    try:
        p = run(["aplay", "-q", "-"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        p.stdin.write(tune_wav())
        p.stdin.close()
        return p
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return None


def stop_tune(proc):
    try:
        if proc is not None and proc.poll() is None:
            proc.terminate()
    except (OSError, AttributeError):
        pass
