"""Morse decoding, tested with synthetic keyed tones built here: no radio needed.

Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
The 48 kHz cases below are his measured cwrx cases, turned into pytest.
"""
import numpy as np

from ops_agent import morse

RATE = 8000.0
REVERSE = {v: k for k, v in morse.ITU.items() if len(v) == 1}


def keying(text, wpm, drift=1.0):
    """(down, seconds) runs for text at wpm; drift multiplies the dot length steadily over the message."""
    runs = [(False, 0.3)]
    words = text.split(" ")
    n_el = sum(len(REVERSE[c]) for c in text if c != " ")
    k = 0
    for wi, word in enumerate(words):
        for ci, ch in enumerate(word):
            for ei, el in enumerate(REVERSE[ch]):
                dot = 1.2 / wpm * (1 + (drift - 1) * k / max(1, n_el))
                k += 1
                runs.append((True, dot if el == "." else 3 * dot))
                if ei < len(REVERSE[ch]) - 1:
                    runs.append((False, dot))
            if ci < len(word) - 1:
                runs.append((False, 3 * dot))
        if wi < len(words) - 1:
            runs.append((False, 7 * dot))
    runs.append((False, 0.5))
    return runs


def audio(runs, tone=700.0, amp=0.5, noise=0.05, seed=2):
    env = np.concatenate([np.full(int(d * RATE), 1.0 if down else 0.0) for down, d in runs])
    ramp = int(0.004 * RATE)
    env = np.convolve(env, np.ones(ramp) / ramp, mode="same")      # soft edges, as a real keyer has
    t = np.arange(len(env)) / RATE
    rng = np.random.default_rng(seed)
    return amp * env * np.sin(2 * np.pi * tone * t) + noise * rng.standard_normal(len(env))


def decode(x, **kw):
    dec = morse.MorseDecoder(RATE, **kw)
    for i in range(0, len(x), 800):
        dec.feed(x[i:i + 800])
    return dec


def test_itu_alphabet_is_unique():
    assert len(set(morse.ITU.values())) == len(morse.ITU)


def test_timing_from_runs():
    tm = morse.Timing()
    out = "".join(tm.push(d, s) for d, s in keying("CQ CQ DE M0ACE", 20))
    assert out.strip() == "CQ CQ DE M0ACE"
    assert abs(tm.wpm - 20) < 2


def test_decode_audio_finds_tone_and_speed():
    dec = decode(audio(keying("PARIS PARIS 73 TEST", 25), tone=812.0))
    assert dec.text.strip() == "PARIS PARIS 73 TEST"
    assert abs(dec.tone_hz - 812.0) < 5
    assert abs(dec.state()["wpm"] - 25) < 3


def test_speed_tracking_over_a_drifting_fist():
    msg = "THE QUICK BROWN FOX JUMPS OVER THE LAZY DOG 0123456789"
    dec = decode(audio(keying(msg, 15, drift=0.5), tone=600.0))      # ends at 30 wpm
    assert dec.text.strip() == msg
    assert dec.state()["wpm"] > 25


def test_adaptive_threshold_with_level_change_and_noise():
    runs = keying("SOS SOS", 18)
    loud = audio(runs, amp=1.0, noise=0.1, seed=4)
    quiet = audio(runs, amp=0.15, noise=0.03, seed=5)
    dec = decode(np.concatenate([loud, quiet]))
    assert dec.text.split() == ["SOS"] * 4


def test_silence_and_noise_give_nothing():
    rng = np.random.default_rng(9)
    dec = decode(0.05 * rng.standard_normal(int(RATE * 3)))
    assert dec.text == ""


# --- Spectral's measured cases, at the receiver's 48 kHz -------------------------------------------------
import pytest

HI_RATE = 48000


def keyed(text, wpm, tone=700.0, snr_db=None, jitter=0.0, seed=11, rate=HI_RATE):
    """A tone keyed with standard timing and 5 ms raised cosine edges, as the receiver's sound would arrive."""
    rng = np.random.default_rng(seed)
    runs = [(d, s * (1 + rng.uniform(-jitter, jitter)) if jitter else s) for d, s in keying(text, wpm)]
    env = np.concatenate([np.full(int(round(s * rate)), 1.0 if d else 0.0) for d, s in runs])
    e = int(rate * 0.005)
    env = np.convolve(env, np.hanning(2 * e) / np.hanning(2 * e).sum(), mode="same")
    t = np.arange(len(env)) / rate
    sig = 0.5 * env * np.sin(2 * np.pi * tone * t)
    if snr_db is not None:
        sig = sig + np.random.default_rng(5).normal(0, 0.5 / (10 ** (snr_db / 20.0)), len(sig))
    return np.clip(sig, -1, 1)


def run_hi(x, **kw):
    dec = morse.MorseDecoder(HI_RATE, **kw)
    for i in range(0, len(x), 4800):
        dec.feed(x[i:i + 4800])
    dec.flush()
    return dec.text.strip(), dec


@pytest.mark.parametrize("wpm", [12, 20, 30])
def test_clean_speeds_decode_exactly(wpm):
    got, dec = run_hi(keyed("CQ CQ DE W5ABC K", wpm))
    assert got == "CQ CQ DE W5ABC K"
    assert abs(dec.timing.wpm - wpm) / wpm < 0.15


@pytest.mark.parametrize("text", ["OK", "OM DE MOT", "TO MOM", "EE EEE", "HI SIS"])
def test_dash_heavy_and_dot_only_starts(text):
    assert run_hi(keyed(text, 20))[0] == text


@pytest.mark.parametrize("wpm,text", [(8, "QRS DE K"), (40, "QRQ DE K")])
def test_very_slow_and_very_fast(wpm, text):
    assert run_hi(keyed(text, wpm))[0] == text


@pytest.mark.parametrize("snr", [20, 10, 6])
def test_noisy_signal_mostly_right(snr):
    got, _ = run_hi(keyed("PARIS PARIS PARIS", 20, snr_db=snr))
    assert sum(1 for a, b in zip(got, "PARIS PARIS PARIS") if a == b) >= 15


@pytest.mark.parametrize("tone", [420.0, 700.0, 1100.0])
def test_tone_given_loses_nothing(tone):
    assert run_hi(keyed("CQ TEST DE K5X", 20, tone=tone), tone_hz=tone)[0] == "CQ TEST DE K5X"


def test_hand_key_jitter_a_sixth_either_way():
    got, _ = run_hi(keyed("HAND SENT TEST", 18, jitter=0.17), tone_hz=700.0)
    assert sum(1 for a, b in zip(got, "HAND SENT TEST") if a == b) >= 12


def test_speed_change_mid_stream_is_followed():
    dec = morse.MorseDecoder(HI_RATE, tone_hz=700.0)
    for wpm, text in ((12, "SLOW DE K"), (28, "FAST DE K")):
        x = keyed(text, wpm)
        for i in range(0, len(x), 4800):
            dec.feed(x[i:i + 4800])
        dec.flush()
    got = dec.text
    assert "LOW DE K" in got and "AST DE K" in got
    assert abs(dec.timing.wpm - 28) / 28 < 0.2


def test_noise_with_a_given_tone_says_nothing():
    noise = np.random.default_rng(1).normal(0, 0.02, HI_RATE * 3)
    got, dec = run_hi(noise, tone_hz=700.0)
    assert got == "" and dec.state()["signal"] is False


def test_a_click_is_not_a_character():
    x = np.zeros(HI_RATE)
    x[HI_RATE // 2:HI_RATE // 2 + 60] = 0.5 * np.sin(2 * np.pi * 700 * np.arange(60) / HI_RATE)
    assert run_hi(np.concatenate([keyed("E", 20)[:0], x]), tone_hz=700.0)[0] == ""


def test_dropout_inside_a_dash_is_joined():
    tm = morse.Timing(wpm=20)
    runs = [(True, 0.06), (False, 0.06), (True, 0.08), (False, 0.004), (True, 0.1), (False, 0.5)]
    out = "".join(tm.push(d, s) for d, s in runs) + tm.flush()
    assert out.strip() == "A"


def test_tone_moves_and_is_locked_onto_again():
    x = np.concatenate([keyed("TEST DE K", 20, tone=600.0), keyed("CQ CQ", 20, tone=1000.0)])
    got, dec = run_hi(x)
    assert abs(dec.tone_hz - 1000.0) < 30
    assert got.endswith("CQ CQ")


def test_prosigns_and_unknown_pattern():
    assert morse.ITU["...-.-"] == "<SK>" and morse.ITU["-.-.-"] == "<KA>" and morse.ITU["........"] == "<ERR>"
    assert morse.ITU[".-.-."] == "+" and morse.ITU["-...-"] == "="
    tm = morse.Timing(wpm=20)
    tm.symbol = ".-.-.-.-"
    tm._emit()
    assert tm._take_out() == morse.UNKNOWN


def test_dot_estimate_is_clamped():
    tm = morse.Timing(wpm=20)
    tm.runs.extend([10.0])
    tm._re_estimate()
    assert tm.wpm >= morse.MIN_WPM - 0.1
    tm.runs.clear()
    tm.runs.extend([1e-4])
    tm._re_estimate()
    assert tm.wpm <= morse.MAX_WPM + 0.1
