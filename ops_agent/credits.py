"""Who made what: the data behind the Credits panel, plus its little end-of-film tune.

Pure and testable. CREDITS is a plain list; credits_for(installed) keeps only the entries whose features
are present on this device. Entries can also group individual credit lines by installer feature keys.
The software as a whole, the board it runs on and the project it forks are always credited.

The tune is a short square-ish chiptune melody rendered to WAV bytes with ops_agent.alert_tones.wav_bytes,
so it plays through the same aplay path the alert tones use, and fails silent with no sound device.
"""
import subprocess

import numpy as np

# The installer reports feature bundles, so group related contributions by those keys.
# Empty keys mark credits that apply to every installation.
CREDITS = [
    {"role": "Original hardware and software", "names": ["Vileer, Hacker Gadgets"],
     "detail": "The original uConsole AIO v2 hardware, aiov2_ctl code and tooling this fork builds on",
     "features": ()},
    {"role": "Software", "names": ["Shane Rounce"],
     "detail": "The app and the fork's software features",
     "groups": [
         ((), ("Controller and command line additions",
               "Wiring and integration")),
         (("app",), ("Contextual notifications",
                     "Three-skin system and Ace Controls depth skin",
                     "Dashboard, maps and field logging",
                     "Settings, updates and installer interface")),
         (("browser",), ("IGA browser",)),
         (("media",), ("Music and video player",)),
         (("terminal",), ("Interactive terminal",)),
         (("ghost",), ("Ghost hunt view",)),
         (("wiki",), ("Offline wiki viewer",)),
         (("flipper",), ("Flipper and Marauder integration",)),
         (("wifi-active",), ("Authorised Wi-Fi testing",)),
         (("mesh",), ("Meshtastic and LoRa integration",)),
         (("app", "console"), ("The band plan and MQTT bridge",)),
         (("sdr",), ("DAB, NAVTEX and HFDL",
                     "Automatic PPM calibration",
                     "Clean-room DMR classifier",
                     "Retro FM radio")),
         (("adsb",), ("ADS-B aircraft tracking",)),
         (("gps",), ("GNSS warnings and GPS time",
                     "GPS tracking and position sharing")),
         (("listening",), ("Remote ID",
                           "Passive Wi-Fi and Bluetooth surveying")),
     ]},
    {"role": "Contributed features", "names": ["Stephen Paul"],
     "groups": [
         (("sdr",), ("AIS and APRS receive",
                     "VOR bearings and the fox hunt",
                     "RDS and Morse",
                     "I/Q and audio recording",
                     "rigctl remote control",
                     "rtl_433 sensor screen",
                     "ACARS, VDL2, radiosondes and pagers",
                     "406 MHz beacon reading",
                     "P25, TETRA and SAME",
                     "Sub-GHz survey, remotes and gated transmit builders")),
         (("sdr", "gps"), ("Weather and amateur satellite passes",)),
         (("mesh",), ("MeshCore engine",)),
         (("listening",), ("Bluetooth advert decode and names",
                           "MAC vendor lookup",
                           "Wi-Fi CSI sensing",
                           "WiGLE wardrive log",
                           "Flock camera watch",
                           "Presence scope")),
         (("app", "console"), ("Network scans and profiles",
                               "Passive traffic monitor",
                               "Offline map tiles",
                               "Phone web access",
                               "Favourites, files and notes",
                               "Self-check and alert tones",
                               "iPhone charge control and tether keeper")),
         (("app",), ("Tool index",
                     "Spectral design (alternative skin look)")),
     ]},
    {"role": "Contributors", "names": ["p35h0z (petardenev)", "Jing Dong (j1n6)", "phutur1st", "Vileer"],
     "detail": "Fixes and improvements on GitHub", "features": ()},
    {"role": "Dependencies", "names": [],
     "groups": [
         (("app", "tray"), ("PyQt6 / Qt",)),
         (("app",), ("Spleen bitmap font by Frederic Cambus (BSD-2-Clause)",
                     "Press Start 2P by CodeMan38 (Cody Boisclair) (SIL Open Font Licence)",
                     "Terminus by Dimitar Toshkov Zhekov (SIL Open Font Licence)")),
         (("app", "console", "sdr"), ("NumPy, SciPy, Pillow, paho-mqtt",)),
         (("app", "console", "listening"), ("bluetooth-numbers (MIT licence)",
                                            "Bluetooth company and service names",
                                            "IEEE OUI vendor registry")),
         (("app", "console", "gps"), ("OpenStreetMap map data (ODbL)",
                                     "OpenStreetMap contributors")),
         (("sdr",), ("rtl_433, rtl-sdr, AIS-catcher",
                     "direwolf, dumphfdl, welle.io",
                     "acarsdec, dumpvdl2, multimon-ng",
                     "SatDump and SoX")),
         (("adsb",), ("readsb",)),
         (("gps",), ("gpsd",)),
         (("mesh",), ("meshtasticd",)),
     ]},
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
        if installed is not None and feats and not any(f in installed for f in feats):
            continue
        if installed is not None and "groups" in entry:
            groups = [(keys, lines) for keys, lines in entry["groups"]
                      if not keys or any(key in installed for key in keys)]
            if not groups:
                continue
            entry = dict(entry, groups=groups)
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
        for _, details in e.get("groups", ()):
            lines.extend(details)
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
