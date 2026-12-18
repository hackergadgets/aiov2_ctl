"""TETRA (pi/4 DQPSK) demod and SAME/EAS decode, driven by synthetic signals.

The signal sources in this file are TEST-ONLY. The TETRA modulator and the SAME AFSK burst builder exist here
so the decoders have something to read; neither module under test can synthesise or transmit, and these
helpers must never be wired to a radio. Generating a real-looking SAME/EAS alert tone on the air is out of
scope by design.
"""
import os
import stat
import wave

import numpy as np

from ops_agent import same, tetra


# ----------------------------------------------------------------- TEST-ONLY TETRA signal source (no TX)
def _rrc(rolloff, span, sps):
    n = int(round(span * sps))
    t = np.arange(-n, n + 1) / float(sps)
    b = float(rolloff)
    h = np.empty_like(t)
    for i, x in enumerate(t):
        if abs(x) < 1e-12:
            h[i] = 1.0 - b + 4.0 * b / np.pi
        elif b > 0 and abs(abs(x) - 1.0 / (4.0 * b)) < 1e-9:
            h[i] = (b / np.sqrt(2.0)) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * b))
                                         - (1 - 2 / np.pi) * np.cos(np.pi / (4 * b)))
        else:
            h[i] = ((np.sin(np.pi * x * (1 - b)) + 4 * b * x * np.cos(np.pi * x * (1 + b)))
                    / (np.pi * x * (1 - (4 * b * x) ** 2)))
    return h / np.sqrt(np.sum(h ** 2))


def _mod_tetra(bits, rate, sps, off=0.0, rolloff=tetra.ROLLOFF, span=8):
    """TEST-ONLY: pi/4 DQPSK baseband from a bit stream. Not a transmitter."""
    pairs = np.asarray(bits, dtype=int).reshape(-1, 2)
    steps = np.array([tetra.STEPS[(int(p[0]), int(p[1]))] for p in pairs], dtype=float)
    phase = np.cumsum(steps * np.pi / 4.0)
    syms = np.exp(1j * phase)
    up = np.zeros(len(syms) * sps, dtype=complex)
    up[::sps] = syms
    sig = np.convolve(up, _rrc(rolloff, span, sps))
    n = np.arange(len(sig))
    return sig * np.exp(2j * np.pi * off * n / rate)


SYM_RATE = tetra.SYM_RATE
RATE = int(SYM_RATE * 10)          # 10 samples a symbol, above the 62.5 kHz floor for a 25 kHz channel


def test_tetra_demod_recovers_clean_symbols():
    rng = np.random.default_rng(1)
    bits = rng.integers(0, 2, size=4000)
    sig = _mod_tetra(bits, RATE, sps=10)
    out_bits, steps, info = tetra.demod(sig, RATE)
    assert info["symbols"] > 1500
    assert set(np.unique(out_bits)).issubset({0, 1})
    # the phase steps land on the pi/4 DQPSK constellation
    assert tetra.quality(steps) < 0.1


def test_tetra_quality_rejects_noise():
    rng = np.random.default_rng(2)
    noise = rng.standard_normal(40000) + 1j * rng.standard_normal(40000)
    _b, steps, _i = tetra.demod(noise, RATE)
    assert tetra.quality(steps) > 0.3


def test_tetra_find_channel_locates_offset():
    rng = np.random.default_rng(3)
    bits = rng.integers(0, 2, size=4000)
    off = 20000.0
    sig = _mod_tetra(bits, RATE, sps=10, off=off)
    assert abs(tetra.find_channel(sig, RATE) - off) < 3000.0
    _b, steps, info = tetra.demod(sig, RATE)          # offset found and removed
    assert abs(info["offset_hz"] - off) < 3000.0
    assert tetra.quality(steps) < 0.1


def test_tetra_bits_in_from_iq_wav(tmp_path):
    rng = np.random.default_rng(4)
    bits = rng.integers(0, 2, size=12000)
    sig = _mod_tetra(bits, RATE, sps=10)
    sig = sig / np.max(np.abs(sig)) * 0.8
    inter = np.empty(2 * len(sig), dtype=np.float64)
    inter[0::2] = sig.real
    inter[1::2] = sig.imag
    pcm = (inter * 32767).astype("<i2")
    path = tmp_path / "rx.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    info = tetra.bits_in(str(path), out_path=str(tmp_path / "rx.bits"))
    assert info["bits"] > 3000
    assert info["quality"] < 0.1
    assert os.path.getsize(str(tmp_path / "rx.bits")) == info["bits"]


def test_tetra_frames_in_reads_decoder_metadata(tmp_path):
    bits_path = tmp_path / "rx.bits"
    bits_path.write_bytes(bytes([0, 1] * 100))
    dec = tmp_path / "tetra-decoder"
    dec.write_text("#!/bin/sh\n")
    dec.chmod(dec.stat().st_mode | stat.S_IXUSR)

    class FakeResult:
        stdout = ("AACH   : TN/FN/MN = 1/ 3/ 42  len=14\n"
                  "BSCH   : TN/FN/MN = 1/18/ 42  cell info\n"
                  "noise line that is not a slot\n")
        stderr = ""

    calls = {}

    def fake_run(argv, **kw):
        calls["argv"] = argv
        return FakeResult()

    out = tetra.frames_in(str(bits_path), decoder=str(dec), run=fake_run)
    assert calls["argv"] == [str(dec), "-i", str(bits_path)]
    assert out["synced"] and out["slots"] == 2
    assert out["channels"] == {"AACH": 1, "BSCH": 1}
    assert out["rows"][0] == {"channel": "AACH", "tn": 1, "fn": 3, "mn": 42, "detail": "len=14"}


def test_tetra_refuses_missing_decoder(tmp_path):
    bits_path = tmp_path / "rx.bits"
    bits_path.write_bytes(b"\x00\x01")
    try:
        tetra.frames_in(str(bits_path), decoder=str(tmp_path / "nope"))
        assert False, "expected Refused"
    except tetra.Refused:
        pass


# ----------------------------------------------------------------- TEST-ONLY SAME signal source (no TX)
def _same_afsk(header, rate=48000, repeats=3, gap_s=0.4):
    """TEST-ONLY: build the SAME preamble-and-header AFSK burst as a signal to decode. This is a test
    fixture, NOT a transmit path: it must never be fed to a radio or used to emit a real alert tone."""
    data = bytes([0xAB] * 16) + header.encode("ascii")
    bits = [(byte >> i) & 1 for byte in data for i in range(8)]       # low bit first
    L = rate / same.BAUD
    total = int(len(bits) * L)
    which = np.clip((np.arange(total) / L).astype(int), 0, len(bits) - 1)
    freqs = np.where(np.array(bits)[which] == 1, same.MARK, same.SPACE)
    burst = np.sin(np.cumsum(2 * np.pi * freqs / rate))              # sample-accurate continuous phase
    sil = np.zeros(int(gap_s * rate))
    pieces = []
    for _ in range(repeats):
        pieces.extend([burst, sil])
    return pieces


SAME_HEADER = "ZCZC-WXR-TOR-039173-039051+0030-1001200-KCLE/NWS-"


def test_same_parse_header_fields():
    a = same.parse(SAME_HEADER, now=1_600_000_000.0)
    assert a is not None
    assert a["org"] == "WXR" and a["org_name"] == "National Weather Service"
    assert a["event"] == "TOR" and a["event_name"] == "Tornado Warning"
    assert a["kind"] == "warning"
    assert a["areas"] == ["039173", "039051"]
    assert a["states"] == ["OH"]
    assert a["station"] == "KCLE/NWS"
    assert a["expires"] - a["issued"] == 30 * 60


def test_same_parse_rejects_malformed():
    assert same.parse("ZCZC-WXR-TOR-BADAREA+0030-1001200-KCLE/NWS-") is None
    assert same.parse("not a header") is None


def test_same_vote_majority_and_bitwise():
    good = SAME_HEADER
    bad = good[:20] + ("X" if good[20] != "X" else "Y") + good[21:]
    assert same.vote([good, good, bad]) == ("voted", good)
    # three unlike copies, one wrong bit each in a different place, voted bit by bit
    v1 = good[:20] + ("X" if good[20] != "X" else "Y") + good[21:]
    v2 = good[:30] + ("X" if good[30] != "X" else "Y") + good[31:]
    v3 = good[:40] + ("X" if good[40] != "X" else "Y") + good[41:]
    conf, text = same.vote([v1, v2, v3])
    assert conf == "voted" and text == good


def test_same_kind_of():
    assert same.kind_of("TOR") == "warning"
    assert same.kind_of("TOA") == "watch"
    assert same.kind_of("SVS") == "statement"
    assert same.kind_of("RWT") == "test"


def test_same_decoder_reads_synthetic_burst():
    got = []
    dec = same.Decoder(rate=48000, on_alert=got.append, clock=lambda: 1_600_000_000.0)
    for piece in _same_afsk(SAME_HEADER, rate=48000):
        dec.feed(piece)
    assert got, "no alert decoded from the synthetic burst"
    a = got[0]
    assert a["org"] == "WXR" and a["event"] == "TOR"
    assert a["states"] == ["OH"]
    assert a in dec.alerts
    assert dec.active(now=a["issued"] + 60) == [a]      # in force a minute after it was issued


# ----------------------------------------------------------------- receive-only guarantees
def test_modules_are_decode_only():
    for mod in (tetra, same):
        src = open(mod.__file__, encoding="utf-8").read()
        imports = " ".join(ln for ln in src.splitlines()
                           if ln.strip().startswith(("import ", "from ")))
        for tx in ("txguard", "txlib", "txmodes", "txstream", "remotes_tx", "rdstx"):
            assert tx not in imports, "%s must not import %s" % (mod.__name__, tx)
        # no transmit entry points in the module
        assert "def transmit" not in src and "def send(" not in src
        # the MIT attribution header is carried over
        assert "Stephen Paul" in src and "MIT licence" in src
