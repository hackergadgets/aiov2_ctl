"""Offline transcription of recorded audio with whisper.cpp (#491).

A recorded audio WAV (see ops_agent.recorder) is turned into text on the kit, on demand, and the text is
kept beside the recording as a .txt of the same name, so a long recording can be searched later without
running the model again.

whisper.cpp is an external tool, the same way welle-cli or rtl_433 are: nothing here bundles a model or a
binary. The command is whisper-cli (current whisper.cpp builds), with the older whisper-cpp and main names
also accepted. A ggml model file is looked for in the usual places; tiny.en and base.en are the sensible
sizes for a Pi.

whisper.cpp wants 16 kHz mono 16 bit PCM. Our audio recordings are often at another rate, so the samples
are resampled here with numpy into a temporary WAV before the tool sees them.

The transcript file holds one line per whisper segment, "[HH:MM:SS.mmm --> HH:MM:SS.mmm] text", exactly
as whisper prints it, so search results can point at a moment in the recording.

Everything is injectable (which, run, model search paths) so tests run with recorded tool output and no
model. How fast tiny and base really are on the CM5 can only be measured on the uConsole.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import wave

import numpy as np

WHISPER_RATE = 16000
TRANSCRIPT_EXT = ".txt"
TOOL_NAMES = ("whisper-cli", "whisper-cpp", "main")
INSTALL_HINT = ("whisper.cpp not found: build it from github.com/ggml-org/whisper.cpp "
                "(cmake -B build && cmake --build build -j4) and put build/bin/whisper-cli on PATH")
MODEL_HINT = ("no whisper model found: run whisper.cpp's models/download-ggml-model.sh tiny.en "
              "and copy ggml-tiny.en.bin to ~/.local/share/whisper")
MODEL_PREFERENCE = ("ggml-tiny.en.bin", "ggml-base.en.bin", "ggml-tiny.bin", "ggml-base.bin")
MODEL_DIRS = (
    os.path.expanduser("~/.local/share/whisper"),
    os.path.expanduser("~/.local/share/whisper.cpp/models"),
    os.path.expanduser("~/whisper.cpp/models"),
    "/usr/local/share/whisper",
    "/usr/share/whisper",
)
DEFAULT_THREADS = 4
TIMEOUT_S = 6 * 3600

_SEGMENT = re.compile(r"^\s*\[(\d+):(\d\d):(\d\d)[.,](\d{3})\s*-->\s*(\d+):(\d\d):(\d\d)[.,](\d{3})\]\s*(.*)$")


class TranscribeError(Exception):
    """A transcription could not run; the message is fit to show the user."""


def find_tool(which=shutil.which):
    """Path of the whisper.cpp command, or None. The bare name main only counts if it looks like whisper."""
    for name in TOOL_NAMES:
        path = which(name)
        if path and (name != "main" or "whisper" in path):
            return path
    return None


def find_model(dirs=MODEL_DIRS, exists=os.path.isfile, env=None):
    """Path of a ggml model, smallest English first; AIO_WHISPER_MODEL overrides. None when there is none."""
    env = os.environ if env is None else env
    override = env.get("AIO_WHISPER_MODEL")
    if override:
        return override if exists(override) else None
    for name in MODEL_PREFERENCE:
        for folder in dirs:
            path = os.path.join(folder, name)
            if exists(path):
                return path
    return None


def transcript_path(recording):
    """The .txt kept beside a recording."""
    return os.path.splitext(recording)[0] + TRANSCRIPT_EXT


def has_transcript(recording):
    return os.path.isfile(transcript_path(recording))


def resample(samples, rate, target=WHISPER_RATE):
    """Linear resample of float samples from rate to target. Fine for speech going down to 16 kHz."""
    samples = np.asarray(samples, dtype=np.float32)
    if int(rate) == int(target) or samples.size == 0:
        return samples
    n_out = max(1, int(round(samples.size * float(target) / float(rate))))
    src = np.arange(samples.size, dtype=np.float64)
    dst = np.linspace(0.0, samples.size - 1, n_out)
    return np.interp(dst, src, samples).astype(np.float32)


def read_audio(path):
    """(float32 mono samples, rate) from a 16 bit PCM WAV, first channel only."""
    try:
        with wave.open(path, "rb") as w:
            rate, width, channels = w.getframerate(), w.getsampwidth(), w.getnchannels()
            raw = w.readframes(w.getnframes())
    except (wave.Error, EOFError) as exc:
        raise TranscribeError(f"not a WAV recording: {exc}") from exc
    if width != 2:
        raise TranscribeError("only 16 bit WAV recordings can be transcribed")
    pcm = np.frombuffer(raw, dtype="<i2")
    if channels > 1:
        pcm = pcm.reshape(-1, channels)[:, 0]
    return pcm.astype(np.float32) / 32767.0, rate


def write_whisper_wav(samples, rate, out_path):
    """Write samples as the 16 kHz mono 16 bit WAV whisper.cpp wants."""
    data = resample(samples, rate)
    pcm = (np.clip(data, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(out_path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(WHISPER_RATE)
        w.writeframes(pcm.tobytes())
    return out_path


def build_command(tool, model, wav, threads=DEFAULT_THREADS, language="en"):
    """The whisper.cpp command line. Segments go to stdout with timestamps; nothing else is written."""
    return [tool, "-m", model, "-f", wav, "-t", str(int(threads)), "-l", language, "-np"]


def _secs(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def parse_segments(text):
    """[(start_s, end_s, text)] from whisper.cpp stdout. Blank segments and other lines are skipped."""
    out = []
    for line in (text or "").splitlines():
        match = _SEGMENT.match(line)
        if not match:
            continue
        g = match.groups()
        words = g[8].strip()
        if not words or words in ("[BLANK_AUDIO]", "(silence)"):
            continue
        out.append((_secs(*g[0:4]), _secs(*g[4:8]), words))
    return out


def format_stamp(seconds):
    ms = int(round(seconds * 1000))
    h, rem = divmod(ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def format_transcript(segments):
    return "".join(f"[{format_stamp(a)} --> {format_stamp(b)}] {t}\n" for a, b, t in segments)


def read_transcript(recording):
    """Segments from the transcript beside a recording, or [] when there is none."""
    path = transcript_path(recording)
    try:
        with open(path, encoding="utf-8") as fh:
            return parse_segments(fh.read())
    except OSError:
        return []


def transcribe(recording, which=shutil.which, run=subprocess.run, model=None, threads=DEFAULT_THREADS,
               language="en", force=False):
    """Transcribe one audio recording and save the text beside it. Returns (transcript_path, segments).

    An existing transcript is reused unless force is set. Raises TranscribeError with a user-facing
    message when the tool, a model or the recording is missing, or whisper fails.
    """
    if not os.path.isfile(recording):
        raise TranscribeError("recording not found")
    if not recording.lower().endswith(".wav"):
        raise TranscribeError("only audio recordings (.wav) can be transcribed, not raw I/Q")
    out_path = transcript_path(recording)
    if not force and os.path.isfile(out_path):
        return out_path, read_transcript(recording)
    tool = find_tool(which)
    if not tool:
        raise TranscribeError(INSTALL_HINT)
    model = model or find_model()
    if not model:
        raise TranscribeError(MODEL_HINT)
    samples, rate = read_audio(recording)
    fd, tmp = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        write_whisper_wav(samples, rate, tmp)
        try:
            proc = run(build_command(tool, model, tmp, threads, language), capture_output=True, text=True,
                       timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired as exc:
            raise TranscribeError("whisper took too long and was stopped") from exc
        except OSError as exc:
            raise TranscribeError(f"whisper would not start: {exc}") from exc
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()[-1:] or ["no detail"]
        raise TranscribeError(f"whisper failed: {tail[0]}")
    segments = parse_segments(proc.stdout)
    partial = out_path + ".part"
    with open(partial, "w", encoding="utf-8") as fh:
        fh.write(format_transcript(segments))
    os.replace(partial, out_path)
    return out_path, segments


def search(query, folder, recordings=None):
    """[(recording, start_s, text)] for transcript lines containing query (case blind) under folder."""
    needle = (query or "").strip().lower()
    if not needle:
        return []
    if recordings is None:
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            return []
        recordings = [os.path.join(folder, n) for n in names if n.lower().endswith(".wav")]
    hits = []
    for rec in recordings:
        for start, _end, text in read_transcript(rec):
            if needle in text.lower():
                hits.append((rec, start, text))
    return hits


def main(argv=None, out=print, err=None):
    """python -m ops_agent.transcribe FILE.wav [--force] | --search WORDS [--dir FOLDER]"""
    argv = list(sys.argv[1:] if argv is None else argv)
    emit = err or (lambda msg: print(msg, file=sys.stderr))
    if not argv or argv[0] in ("-h", "--help"):
        out(main.__doc__)
        return 0 if argv else 2
    if argv[0] == "--search":
        folder = None
        if "--dir" in argv:
            i = argv.index("--dir")
            folder = argv[i + 1] if i + 1 < len(argv) else None
            argv = argv[:i] + argv[i + 2:]
        if folder is None:
            from .recorder import recordings_dir
            folder = recordings_dir(create=False)
        for rec, start, text in search(" ".join(argv[1:]), folder):
            out(f"{os.path.basename(rec)} {format_stamp(start)} {text}")
        return 0
    force = "--force" in argv
    files = [a for a in argv if a != "--force"]
    status = 0
    for path in files:
        try:
            saved, segments = transcribe(path, force=force)
        except TranscribeError as exc:
            emit(f"{os.path.basename(path)}: {exc}")
            status = 1
            continue
        out(f"{saved} ({len(segments)} lines)")
    return status


if __name__ == "__main__":
    sys.exit(main())
