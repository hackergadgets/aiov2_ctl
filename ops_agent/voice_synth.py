"""Turns a line into sound and mouth shapes with the espeak-ng library, on this device and with no network.

Run as a program of its own, so a fault in the library cannot take the app with it. Standard input is JSON: {"text"} with
any of the settings in SETTINGS, each 0 to 100. It writes one line of JSON, {"rate", "mouth": [[seconds, shape], ...]}, then the samples as signed 16 bit mono."""
import ctypes
import json
import re
import sys

LIBRARIES = ("libespeak-ng.so.1", "libespeak-ng.so")
# A small character with a calm manner: spoken slowly and played a little faster, which lifts the voice as a small body would.
LIFT, GAP = 1.07, 2
SETTINGS = {"volume": 80, "pitch": 45, "speed": 45, "tone": 40, "expression": 40}
VOICE = b"en"                                               # the library's name for its British voice
SHAPES = ("rest", "closed", "teeth", "narrow", "mid", "open", "round", "small", "tongue")
SOUNDS = (                                                  # the first match on a phoneme's IPA name wins
    (r"^[mbp]", "closed"), (r"^[fv]", "teeth"), (r"^(?:\u03b8|\u00f0|l|\u026b)", "tongue"),
    (r"^(?:a|\u00e6|\u028c|\u0251|\u0252)", "open"), (r"^(?:o|\u0254)", "round"),
    (r"^(?:u|\u028a|w|\u0289)", "small"), (r"^(?:e|\u025b|\u0259|\u025c|\u025a|\u0250|h)", "mid"),
    (r"^(?:i|\u026a|j|s|z|t|d|n|\u014b|k|\u0261|g|r|\u0279|\u027e|\u0283|\u0292|x)", "narrow"))


def shape(sound):
    """The mouth for one phoneme, such as "closed" for m. Pauses and anything unknown rest."""
    sound = re.sub(r"[\u02c8\u02cc\u02d0'_:;,.|\s]", "", sound)
    return next((name for pattern, name in SOUNDS if re.match(pattern, sound)), "rest")


class Name(ctypes.Union):
    _fields_ = [("number", ctypes.c_int), ("name", ctypes.c_char_p), ("string", ctypes.c_char * 8)]


class Event(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("unique", ctypes.c_uint), ("text_position", ctypes.c_int),
                ("length", ctypes.c_int), ("audio_position", ctypes.c_int), ("sample", ctypes.c_int),
                ("user", ctypes.c_void_p), ("id", Name)]


END, PHONEME = 0, 7


def library(load=ctypes.CDLL):
    for name in LIBRARIES:
        try:
            return load(name)
        except OSError:
            pass
    return None


def chosen(asked):
    """Every setting as a whole number from 0 to 100, with the usual one for anything missing or odd."""
    out = {}
    for name, usual in SETTINGS.items():
        value = asked.get(name, usual)
        out[name] = min(100, max(0, int(value))) if isinstance(value, (int, float)) and value == value else usual
    return out


def finish(samples, rate, tone, volume):
    """Tilt the sound warmer or brighter, bring it to an even level, and round off the peaks so louder never crackles."""
    try:
        import numpy as np
    except ImportError:
        return samples
    wave = np.frombuffer(samples, np.int16).astype(np.float64) / 32768
    size = len(wave)
    pitch = np.maximum(np.fft.rfftfreq(size, 1 / rate), 60)
    tilt = (tone - 50) / 50 * 4 * np.clip(np.log2(pitch / 700), -2, 3)
    wave = np.fft.irfft(np.fft.rfft(wave) * 10 ** (tilt / 20), size)
    loud = np.abs(wave) > 0.02 * (np.abs(wave).max() or 1)
    level = float(np.sqrt(np.mean(wave[loud] ** 2))) if loud.any() else 0
    if level <= 0:
        return samples
    wave = np.tanh(wave * (0.03 * 14 ** (volume / 100) / level)) * 0.98
    return (wave * 32767).astype("<i2").tobytes()


def speak(text, asked=None, lib=None):
    """(rate, [[seconds, shape]], samples) for one line. Raises RuntimeError when the library cannot do it."""
    want = chosen(asked or {})
    lib = lib or library()
    if lib is None:
        raise RuntimeError("espeak-ng is not installed")
    rate = lib.espeak_Initialize(2, 0, None, 0x8003)        # hand the samples over, with IPA phoneme events
    if rate <= 0 or lib.espeak_SetVoiceByName(VOICE) != 0:
        raise RuntimeError("espeak-ng could not start")
    for number, value in ((1, 90 + want["speed"]), (3, want["pitch"]), (4, 10 + want["expression"]), (7, GAP)):
        lib.espeak_SetParameter(number, value, 0)
    samples, mouth = bytearray(), []
    kind = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(ctypes.c_short), ctypes.c_int, ctypes.POINTER(Event))

    def take(wave, count, events):
        if wave and count > 0:
            samples.extend(ctypes.string_at(wave, count * 2))
        at = 0
        while events[at].type != END:
            if events[at].type == PHONEME:
                name = events[at].id.string.decode("utf-8", "ignore")
                mouth.append([events[at].audio_position / 1000 / LIFT, shape(name)])
            at += 1
        return 0
    hold = kind(take)
    lib.espeak_SetSynthCallback(hold)
    words = text.encode()
    if lib.espeak_Synth(words, ctypes.c_size_t(len(words) + 1), 0, 1, 0, 1, None, None) != 0 or not samples:
        raise RuntimeError("espeak-ng made no sound")
    lib.espeak_Synchronize()
    kept = []
    for when, name in sorted(mouth, key=lambda row: row[0]):
        if not kept or kept[-1][1] != name:
            kept.append([round(when, 3), name])
    kept.append([round(len(samples) / 2 / rate / LIFT, 3), "rest"])
    return round(rate * LIFT), kept, finish(bytes(samples), rate, want["tone"], want["volume"])


def main():
    try:
        asked = json.loads(sys.stdin.read())
        rate, mouth, samples = speak(str(asked["text"]), asked)
    except (RuntimeError, AttributeError, ValueError, KeyError, TypeError) as exc:
        print(exc, file=sys.stderr)
        return 1
    sys.stdout.buffer.write(json.dumps({"rate": rate, "mouth": mouth}).encode() + b"\n" + samples)
    return 0


if __name__ == "__main__":
    sys.exit(main())


