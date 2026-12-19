import subprocess
import wave

import numpy as np
import pytest

from ops_agent import transcribe as tr

# Recorded shape of whisper-cli stdout with -np (segments only).
WHISPER_OUT = """
[00:00:00.000 --> 00:00:03.240]   CQ CQ this is G4ABC portable.
[00:00:03.240 --> 00:00:05.000]   [BLANK_AUDIO]
[00:00:05.000 --> 00:01:02.500]   Weather in the Peak District is fair, wind north westerly.
"""


def _wav(path, rate=48000, seconds=0.5, channels=1):
    t = np.arange(int(rate * seconds)) / rate
    pcm = (np.sin(2 * np.pi * 440 * t) * 10000).astype("<i2")
    if channels == 2:
        pcm = np.repeat(pcm, 2)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return str(path)


def test_parse_segments_skips_blank():
    segs = tr.parse_segments(WHISPER_OUT)
    assert len(segs) == 2
    assert segs[0] == (0.0, 3.24, "CQ CQ this is G4ABC portable.")
    assert segs[1][0] == 5.0 and segs[1][1] == 62.5


def test_format_round_trips():
    segs = tr.parse_segments(WHISPER_OUT)
    assert tr.parse_segments(tr.format_transcript(segs)) == segs
    assert tr.format_stamp(3723.5) == "01:02:03.500"


def test_resample_length():
    out = tr.resample(np.zeros(48000, dtype=np.float32), 48000)
    assert out.size == 16000
    same = np.ones(10, dtype=np.float32)
    assert tr.resample(same, 16000) is not None and tr.resample(same, 16000).size == 10


def test_find_tool_and_model(tmp_path):
    assert tr.find_tool(lambda n: "/usr/bin/whisper-cli" if n == "whisper-cli" else None) == "/usr/bin/whisper-cli"
    assert tr.find_tool(lambda n: "/usr/bin/main" if n == "main" else None) is None
    assert tr.find_tool(lambda n: None) is None
    (tmp_path / "ggml-base.en.bin").write_bytes(b"x")
    assert tr.find_model(dirs=[str(tmp_path)], env={}).endswith("ggml-base.en.bin")
    (tmp_path / "ggml-tiny.en.bin").write_bytes(b"x")
    assert tr.find_model(dirs=[str(tmp_path)], env={}).endswith("ggml-tiny.en.bin")
    assert tr.find_model(dirs=[str(tmp_path)], env={"AIO_WHISPER_MODEL": "/nope"}) is None


def test_build_command():
    cmd = tr.build_command("whisper-cli", "m.bin", "a.wav", threads=2)
    assert cmd == ["whisper-cli", "-m", "m.bin", "-f", "a.wav", "-t", "2", "-l", "en", "-np"]


def test_transcribe_writes_beside_and_resamples(tmp_path):
    rec = _wav(tmp_path / "audio_98.5MHz.wav", channels=2)
    seen = {}

    def run(cmd, **kw):
        wav = cmd[cmd.index("-f") + 1]
        with wave.open(wav, "rb") as w:
            seen["rate"], seen["ch"] = w.getframerate(), w.getnchannels()
        return subprocess.CompletedProcess(cmd, 0, WHISPER_OUT, "")

    path, segs = tr.transcribe(rec, which=lambda n: "/x/whisper-cli", run=run, model="m.bin")
    assert seen == {"rate": 16000, "ch": 1}
    assert path == str(tmp_path / "audio_98.5MHz.txt")
    assert len(segs) == 2 and tr.has_transcript(rec)
    # reused without running again
    path2, segs2 = tr.transcribe(rec, which=lambda n: None, run=None, model="m.bin")
    assert segs2 == segs
    hits = tr.search("peak district", str(tmp_path))
    assert hits == [(rec, 5.0, segs[1][2])]
    assert tr.search("", str(tmp_path)) == []


def test_transcribe_errors(tmp_path):
    rec = _wav(tmp_path / "a.wav")
    with pytest.raises(tr.TranscribeError, match="whisper.cpp not found"):
        tr.transcribe(rec, which=lambda n: None, model="m")
    with pytest.raises(tr.TranscribeError, match="I/Q"):
        iq = tmp_path / "x.cu8"
        iq.write_bytes(b"\0\0")
        tr.transcribe(str(iq))
    fail = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "error: failed to load model\n")
    with pytest.raises(tr.TranscribeError, match="failed to load model"):
        tr.transcribe(rec, which=lambda n: "/x/whisper-cli", run=fail, model="m")
    assert not tr.has_transcript(rec)


def test_main_search(tmp_path):
    rec = _wav(tmp_path / "a.wav")
    (tmp_path / "a.txt").write_text(tr.format_transcript([(1.0, 2.0, "Mayday relay")]))
    lines = []
    assert tr.main(["--search", "mayday", "--dir", str(tmp_path)], out=lines.append) == 0
    assert lines == ["a.wav 00:00:01.000 Mayday relay"]
