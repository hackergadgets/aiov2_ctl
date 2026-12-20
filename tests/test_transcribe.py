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


def test_synthetic_longer_audio_and_local_subprocess(tmp_path):
    rec = _wav(tmp_path / "recording with spaces.wav", rate=44100, seconds=3.25, channels=2)
    # A process fixture checks the file handed to whisper-cli. No recognition or network is used.
    tool = tmp_path / "whisper-cli"
    tool.write_text("""#!/usr/bin/env python3
import sys, wave
with wave.open(sys.argv[sys.argv.index('-f') + 1], 'rb') as stream:
    assert stream.getparams()[:4] == (1, 2, 16000, 52000)
print('[00:00:00.100 --> 00:00:02.500] fixture segment')
""")
    tool.chmod(0o700)
    path, segments = tr.transcribe(rec, which=lambda _: str(tool), model="fixture.bin")
    assert segments == [(0.1, 2.5, "fixture segment")]
    assert tr.search("FIXTURE", tmp_path) == [(rec, 0.1, "fixture segment")]
    assert tr.os.stat(path).st_mode & 0o077 == 0


def test_output_failure_never_replaces_good_text(tmp_path):
    rec = _wav(tmp_path / "voice.wav")
    text = tmp_path / "voice.txt"
    text.write_text("my own notes")
    with pytest.raises(tr.TranscribeError, match="existing text"):
        tr.transcribe(rec)
    for output in ("", "unrecognised format", "[00:00:01.000 --> 00:00:02.000] [BLANK_AUDIO]"):
        with pytest.raises(tr.TranscribeError, match="no timestamped"):
            tr.transcribe(rec, which=lambda _: "fixture", model="fixture.bin", force=True,
                          run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, output, ""))
        assert text.read_text() == "my own notes"
    text.unlink()
    text.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(tr.TranscribeError, match="unsafe"):
        tr.transcribe(rec, force=True)


def test_recording_changed_while_running(tmp_path):
    rec = _wav(tmp_path / "voice.wav")
    def run(cmd, **kwargs):
        _wav(rec, seconds=1)
        return subprocess.CompletedProcess(cmd, 0, WHISPER_OUT, "")
    with pytest.raises(tr.TranscribeError, match="changed"):
        tr.transcribe(rec, which=lambda _: "fixture", model="fixture.bin", run=run)
    assert not tr.has_transcript(rec)


def test_transcript_dialog_keyboard_filter():
    from PyQt6.QtWidgets import QApplication, QLineEdit, QPlainTextEdit
    from ops_gui.media import transcript_dialog
    app = QApplication.instance() or QApplication([])
    dialog = transcript_dialog(None, "demo.txt", tr.parse_segments(WHISPER_OUT))
    field, text = dialog.findChild(QLineEdit), dialog.findChild(QPlainTextEdit)
    assert "CQ CQ" in text.toPlainText() and text.isReadOnly()
    field.setText("PEAK")
    assert "00:00:05.000" in text.toPlainText() and "CQ CQ" not in text.toPlainText()
    field.setText("absent")
    assert text.toPlainText() == "No matching lines."
    dialog.deleteLater()
    app.processEvents()


def test_search_ignores_text_from_an_older_recording(tmp_path):
    rec = _wav(tmp_path / "reused.wav")
    text = tmp_path / "reused.txt"
    text.write_text(WHISPER_OUT)
    tr.os.utime(text, (100, 100))
    assert not tr.has_transcript(rec)
    assert not tr.search("weather", tmp_path)
    with pytest.raises(tr.TranscribeError, match="stale"):
        tr.transcribe(rec)


def test_force_preserves_edits_made_while_recognising(tmp_path):
    rec = _wav(tmp_path / "live.wav")
    text = tmp_path / "live.txt"
    text.write_text(WHISPER_OUT)

    def run(cmd, **kwargs):
        text.write_text("edited while whisper was running")
        return subprocess.CompletedProcess(cmd, 0, WHISPER_OUT, "")

    with pytest.raises(tr.TranscribeError, match="text changed"):
        tr.transcribe(rec, force=True, which=lambda _: "fixture", model="fixture.bin", run=run)
    assert text.read_text() == "edited while whisper was running"
    assert not list(tmp_path.glob(".transcript-*"))


def _pair(tmp_path, suffix=".en"):
    pair = [tmp_path / f"ggml-{size}{suffix}.bin" for size in ("tiny", "base")]
    for path in pair:
        path.write_bytes(path.name.encode())
    return pair


def test_benchmark_same_audio_and_no_sidecar_writes(tmp_path, monkeypatch):
    recording = _wav(tmp_path / "demo audio.wav", rate=44100, seconds=3.25, channels=2)
    notes = tmp_path / "demo audio.txt"
    notes.write_text("edited transcript")
    monkeypatch.setenv("AIO_WHISPER_MODEL", str(tmp_path / "override.bin"))
    _pair(tmp_path, "")
    tiny, base = _pair(tmp_path)
    seen = []

    def run(command, **kwargs):
        wav = command[command.index("-f") + 1]
        with wave.open(wav, "rb") as stream:
            assert stream.getparams()[:4] == (1, 2, 16000, 52000)
        seen.append((wav, command[command.index("-m") + 1]))
        assert kwargs["timeout"] == tr.TIMEOUT_S
        assert command[-5:] == ["-t", "4", "-l", "en", "-np"]
        return subprocess.CompletedProcess(command, 0, WHISPER_OUT, "")

    result = tr.benchmark(recording, folders=[tmp_path], which=lambda _: "fixture", run=run,
                          clock=iter([10, 11.5, 12, 16]).__next__)
    assert result == (3.25, [(tiny.name, 1.5), (base.name, 4)])
    wav = seen[0][0]
    assert seen == [(wav, str(tiny)), (wav, str(base))]
    assert not tr.os.path.exists(wav)
    assert notes.read_text() == "edited transcript"


def test_benchmark_needs_matching_distinct_models(tmp_path):
    recording = _wav(tmp_path / "demo.wav")
    tiny, base = _pair(tmp_path, "")
    assert tr._model_pair([tmp_path]) == [str(tiny), str(base)]
    base.rename(tmp_path / "ggml-base.en.bin")
    with pytest.raises(tr.TranscribeError, match="matching"):
        tr.benchmark(recording, [tmp_path], which=lambda _: "fixture", run=None)
    base.hardlink_to(tiny)
    with pytest.raises(tr.TranscribeError, match="same model"):
        tr.benchmark(recording, [tmp_path], which=lambda _: "fixture", run=None)


def test_benchmark_failed_second_run_cleans_up(tmp_path):
    recording = _wav(tmp_path / "demo.wav")
    _pair(tmp_path)
    seen = []

    def run(command, **kwargs):
        seen.append(command[command.index("-f") + 1])
        if len(seen) == 2:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return subprocess.CompletedProcess(command, 0, WHISPER_OUT, "")

    with pytest.raises(tr.TranscribeError, match="ggml-base.en.bin: whisper took too long"):
        tr.benchmark(recording, [tmp_path], which=lambda _: "fixture", run=run)
    assert len(seen) == 2 and not tr.os.path.exists(seen[0])
    assert not (tmp_path / "demo.txt").exists()


def test_benchmark_cli_output_and_rejected_combinations(monkeypatch):
    lines, errors = [], []

    def compare(path, folders):
        assert path == "demo.wav" and folders == ["local models"]
        return 10, [("ggml-tiny.en.bin", 5), ("ggml-base.en.bin", 20)]

    monkeypatch.setattr(tr, "benchmark", compare)
    assert tr.main(["--benchmark", "demo.wav", "--models", "local models"], lines.append, errors.append) == 0
    assert "4 threads" in lines[0]
    assert "2.00x real time" in lines[1] and "0.50x real time" in lines[2]
    assert not errors
    for args in (["--benchmark"], ["--benchmark", "demo.wav", "--force"], ["demo.wav", "--benchmark"]):
        assert tr.main(args, lines.append, errors.append) == 2


def test_benchmark_cli_with_synthetic_local_tool(tmp_path, monkeypatch):
    recording = _wav(tmp_path / "offline.wav")
    _pair(tmp_path)
    tool = tmp_path / "whisper-cli"
    tool.write_text("""#!/usr/bin/env python3
import sys, wave
with wave.open(sys.argv[sys.argv.index('-f') + 1], 'rb') as samples:
    assert samples.getparams()[:4] == (1, 2, 16000, 8000)
print('[00:00:00.100 --> 00:00:00.300] private fixture speech')
""")
    tool.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + tr.os.pathsep + tr.os.environ["PATH"])
    lines = []
    assert tr.main(["--benchmark", recording, "--models", str(tmp_path)], out=lines.append) == 0
    assert "0.500 s" in lines[0] and "tiny.en" in lines[1] and "base.en" in lines[2]
    assert "private fixture speech" not in " ".join(lines)
    assert not (tmp_path / "offline.txt").exists()


@pytest.mark.parametrize("target", ["model", "audio", "removed"])
def test_benchmark_rejects_unstable_inputs(tmp_path, target):
    recording = _wav(tmp_path / "fixture.wav")
    _, base = _pair(tmp_path)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if target == "model":
            base.write_bytes(b"replacement model")
        elif target == "removed":
            base.unlink()
        else:
            with open(command[command.index("-f") + 1], "ab") as stream:
                stream.write(b"changed")
        return subprocess.CompletedProcess(command, 0, WHISPER_OUT, "")

    with pytest.raises(tr.TranscribeError, match="(ggml-base.en.bin|prepared audio) (changed|unavailable)"):
        tr.benchmark(recording, [tmp_path], which=lambda _: "fixture", run=run)
    assert len(calls) == 1


@pytest.mark.parametrize("code,reason", [(-9, "signal 9"), (1, "status 1")])
def test_benchmark_reports_failed_model_without_private_stderr(tmp_path, code, reason):
    recording = _wav(tmp_path / "fixture.wav")
    _pair(tmp_path)

    def fail(command, **kwargs):
        return subprocess.CompletedProcess(command, code, "", "private fixture speech")

    with pytest.raises(tr.TranscribeError, match="ggml-tiny.en.bin.*" + reason) as exc:
        tr.benchmark(recording, [tmp_path], which=lambda _: "fixture", run=fail)
    assert "private" not in str(exc.value)


def test_benchmark_empty_model_and_invalid_clock(tmp_path):
    recording = _wav(tmp_path / "fixture.wav")
    _, base = _pair(tmp_path)
    base.write_bytes(b"")
    with pytest.raises(tr.TranscribeError, match="empty.*ggml-base.en.bin"):
        tr.benchmark(recording, [tmp_path], which=lambda _: "fixture", run=None)
    base.write_bytes(b"base")
    with pytest.raises(tr.TranscribeError, match="ggml-tiny.en.bin: could not measure"):
        tr.benchmark(recording, [tmp_path], which=lambda _: "fixture",
                     run=lambda *a, **kw: subprocess.CompletedProcess([], 0, WHISPER_OUT, ""),
                     clock=iter([1, float("nan")]).__next__)


def test_search_missing_folder_is_not_a_clean_empty_search(tmp_path):
    messages = []
    assert tr.main(["--search", "weather", "--dir", str(tmp_path / "gone")],
                   err=messages.append) == 1
    assert "folder" in messages[0].lower()


def test_search_reports_incomplete_results_and_keeps_good_lines(tmp_path):
    _wav(tmp_path / "bad.wav")
    (tmp_path / "bad.txt").write_bytes(b"\xff")
    _wav(tmp_path / "unprocessed.wav")
    _wav(tmp_path / "mixed.wav")
    (tmp_path / "mixed.txt").write_text(
        "[00:00:03.000 --> truncated\n"
        "[00:99:02.000 --> 00:99:03.000] weather invalid\n"
        "[00:00:03.000 --> 00:00:02.000] weather reversed\n"
        "[" + "9" * 5000 + ":00:00.000 --> 00:00:02.000] weather oversized\n"
        + WHISPER_OUT)
    hits, errors = [], []
    result = tr.main(["--search", "weather", "--dir", str(tmp_path)], hits.append, errors.append)
    assert result == 1
    assert len(hits) == 1 and hits[0].startswith("mixed.wav 00:00:05.000 Weather")
    assert any("bad.wav" in error for error in errors)
    assert any("mixed.wav: Skipped 4" in error for error in errors)
    assert all("unprocessed" not in error and "weather" not in error.lower() for error in errors)
    assert not tr.search("invalid", tmp_path)


def test_invalid_timestamp_cannot_replace_notes(tmp_path):
    rec = _wav(tmp_path / "voice.wav")
    notes = tmp_path / "voice.txt"
    notes.write_text("handwritten notes")
    output = "[00:01:03.000 --> 00:00:01.000] inverted"
    with pytest.raises(tr.TranscribeError):
        tr.transcribe(rec, force=True, which=lambda _: "fixture", model="fixture",
                      run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, output, ""))
    assert notes.read_text() == "handwritten notes"


@pytest.mark.parametrize("target", ["recording", "transcript"])
def test_search_discards_results_if_pair_changes_during_read(tmp_path, monkeypatch, target):
    rec = tmp_path / "demo.wav"
    _wav(rec)
    notes = rec.with_suffix(".txt")
    notes.write_text(WHISPER_OUT)
    parse = tr.parse_segments

    def changed(text, **kwargs):
        segments = parse(text, **kwargs)
        if target == "recording":
            _wav(rec, seconds=1)
        else:
            replacement = tmp_path / "replacement"
            replacement.write_text("new text")
            replacement.replace(notes)
        return segments

    monkeypatch.setattr(tr, "parse_segments", changed)
    warnings = []
    assert not tr.search("weather", tmp_path, warn=warnings.append)
    assert warnings and "weather" not in str(warnings).lower()


@pytest.mark.parametrize("force", [False, True])
def test_wav_changed_while_staging_text_never_publishes(tmp_path, monkeypatch, force):
    rec = _wav(tmp_path / "demo.wav")
    notes = tmp_path / "demo.txt"
    if force:
        notes.write_text("existing notes")

    def changed(_fd):
        _wav(rec, seconds=1)

    monkeypatch.setattr(tr.os, "fsync", changed)
    with pytest.raises(tr.TranscribeError, match="recording changed"):
        tr.transcribe(rec, force=force, which=lambda _: "fixture", model="fixture.bin",
                      run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, WHISPER_OUT, ""))
    assert (notes.read_text() if notes.exists() else None) == ("existing notes" if force else None)
    assert not list(tmp_path.glob(".transcript-*"))


@pytest.mark.parametrize("change_on", [1, 2])
def test_benchmark_checks_original_wav_after_each_model(tmp_path, change_on):
    recording = _wav(tmp_path / "sample.wav")
    _pair(tmp_path)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if len(calls) == change_on:
            _wav(tmp_path / "sample.wav", seconds=1)
        return subprocess.CompletedProcess(command, 0, WHISPER_OUT, "")

    with pytest.raises(tr.TranscribeError, match="recording changed during benchmark"):
        tr.benchmark(recording, [tmp_path], which=lambda _: "fixture", run=run)
    assert len(calls) == change_on
    assert not (tmp_path / "sample.txt").exists()


@pytest.mark.parametrize("bad", [
    "[00:00:00.100 --> truncated",
    "[00:00:00.200 --> 00:00:00.100] reversed",
    "[00:65:00.000 --> 00:65:00.100] impossible",
])
def test_damaged_timestamps_remain_searchable_but_are_not_a_complete_cache(tmp_path, monkeypatch, bad):
    rec = _wav(tmp_path / "partial.wav")
    text = tmp_path / "partial.txt"
    original = ("[00:00:00.000 --> 00:00:00.100] fixture one\n" + bad +
                "\n[00:00:00.300 --> 00:00:00.400] fixture two\n").encode()
    text.write_bytes(original)
    with monkeypatch.context() as guard:
        guard.setattr(tr, "find_tool", lambda *_: pytest.fail("unexpected recognition"))
        output, errors = [], []
        assert tr.main([rec], output.append, errors.append) == 1
        assert not output and len(errors) == 1 and "--force" in errors[0]
        assert tr.read_transcript(rec) == []
        assert text.read_bytes() == original
        warnings = []
        assert tr.search("fixture", tmp_path, warn=warnings.append) == [
            (rec, 0.0, "fixture one"), (rec, 0.3, "fixture two")]
        assert warnings == ["partial.wav: Skipped 1 invalid timestamp."]

    def failed(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, "", "model unavailable")

    with pytest.raises(tr.TranscribeError, match="model unavailable"):
        tr.transcribe(rec, force=True, which=lambda _: "fixture", model="fixture.bin", run=failed)
    assert text.read_bytes() == original
