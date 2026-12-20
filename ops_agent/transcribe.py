"""Offline transcription of recorded audio with whisper.cpp (#491).

A recorded audio WAV (see ops_agent.recorder) is turned into text on the kit, on demand, and the text is
kept beside the recording as a .txt of the same name, so a long recording can be searched later without
running the model again.

whisper.cpp is an external tool, the same way welle-cli or rtl_433 are: nothing here bundles a model or a
binary. The command is whisper-cli (current whisper.cpp builds), with the older whisper-cpp and main names
also accepted. A ggml model file is looked for in the usual places; tiny.en and base.en are the sensible
sizes for a Pi.

whisper.cpp wants 16 kHz mono 16 bit PCM. Our audio recordings are often at another rate, so the samples
are resampled here in one-second blocks into a temporary WAV before the tool sees them.

The transcript file holds one line per whisper segment, "[HH:MM:SS.mmm --> HH:MM:SS.mmm] text", exactly
as whisper prints it, so search results can point at a moment in the recording.

Everything is injectable (which, run, model search paths) so tests run with recorded tool output and no
model. How fast tiny and base really are on the CM4 can only be measured on the uConsole.
"""

from collections.abc import Iterable
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import wave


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


class SpeechSetupRequired(TranscribeError):
    """The user can install the missing local speech engine or model."""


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


def _check_pair(recording, wav):
    # Extension case is discarded when choosing the sidecar. Probe just the
    # other spellings rather than rescanning the entire folder for each WAV.
    stem, ext = os.path.splitext(recording)
    for suffix in (".wav", ".Wav", ".wAv", ".waV", ".WAv", ".WaV", ".wAV", ".WAV"):
        if ext == suffix:
            continue
        try:
            other = os.stat(stem + suffix)
        except FileNotFoundError:
            continue
        if stat.S_ISREG(other.st_mode) and not os.path.samestat(wav, other):
            raise TranscribeError("Two WAV files share the same transcript path. "
                                  "Give each recording a distinct name and check which one the text belongs to.")


def has_transcript(recording):
    try:
        wav = os.stat(recording)
        saved = os.stat(transcript_path(recording), follow_symlinks=False)
        _check_pair(recording, wav)
        return stat.S_ISREG(wav.st_mode) and stat.S_ISREG(saved.st_mode) and saved.st_mtime_ns >= wav.st_mtime_ns
    except (OSError, TranscribeError):
        return False


def resample(samples, rate, target=WHISPER_RATE):
    """Linear resample of float samples from rate to target. Fine for speech going down to 16 kHz."""
    import numpy as np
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
    import numpy as np
    pcm = np.frombuffer(raw, dtype="<i2")
    if channels > 1:
        pcm = pcm.reshape(-1, channels)[:, 0]
    return pcm.astype(np.float32) / 32767.0, rate


def write_whisper_wav(samples, rate, out_path):
    """Write samples as the 16 kHz mono 16 bit WAV whisper.cpp wants."""
    import numpy as np
    data = resample(samples, rate)
    pcm = (np.clip(data, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(out_path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(WHISPER_RATE)
        w.writeframes(pcm.tobytes())
    return out_path


def _mono_pcm(raw, channels, rate):
    """Convert one PCM block even when the optional visualiser libraries are absent."""
    if channels == 1 and rate == WHISPER_RATE:
        return raw
    try:
        import numpy as np
    except (ImportError, OSError):
        from array import array
        pcm = array("h", raw)
        if sys.byteorder != "little":
            pcm.byteswap()
        values = ([(a + b) / 2 for a, b in zip(pcm[::2], pcm[1::2])] if channels == 2 else pcm)
        count = max(1, round(len(values) * WHISPER_RATE / rate))
        scale = (len(values) - 1) / max(1, count - 1)
        output = array("h")
        for index in range(count):
            position = index * scale
            left = min(int(position), len(values) - 1)
            right = min(left + 1, len(values) - 1)
            output.append(int(values[left] + (values[right] - values[left]) * (position - left)))
        if sys.byteorder != "little":
            output.byteswap()
        return output.tobytes()
    pcm = np.frombuffer(raw, dtype="<i2")
    if channels == 2:
        pcm = pcm.reshape(-1, 2).mean(axis=1)
    return resample(pcm, rate).astype("<i2").tobytes()


def prepare_wav(recording, destination):
    """Convert a second at a time so long recordings fit in the kit's memory."""
    try:
        with wave.open(recording, "rb") as src:
            rate, channels = src.getframerate(), src.getnchannels()
            if src.getsampwidth() != 2 or channels not in (1, 2) or not 1 <= rate <= 384000:
                raise TranscribeError("expected a mono or stereo 16 bit PCM WAV")
            frames = src.getnframes()
            if not frames:
                raise TranscribeError("recording is empty")
            with wave.open(destination, "wb") as dst:
                dst.setparams((1, 2, WHISPER_RATE, 0, "NONE", ""))
                while frames:
                    count = min(rate, frames)
                    raw = src.readframes(count)
                    if len(raw) != count * channels * 2:
                        raise TranscribeError("incomplete recording")
                    dst.writeframesraw(_mono_pcm(raw, channels, rate))
                    frames -= count
    except (wave.Error, EOFError) as exc:
        raise TranscribeError(f"not a WAV recording: {exc}") from exc


def build_command(tool, model, wav, threads=DEFAULT_THREADS, language="en"):
    """The whisper.cpp command line. Segments go to stdout with timestamps; nothing else is written."""
    return [tool, "-m", model, "-f", wav, "-t", str(int(threads)), "-l", language, "-np"]


def _secs(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def parse_segments(text: str | Iterable[str] | None, *, warn=None) -> list[tuple[float, float, str]]:
    """[(start_s, end_s, text)] from whisper.cpp stdout. Blank segments and other lines are skipped."""
    out = []
    skipped = 0
    damaged = 0
    # Read long saved transcripts a line at a time. A damaged byte must
    # neither hide later matches nor be silently replaced inside a word.
    for line in (text.splitlines() if isinstance(text, str) else text or ()):
        if re.search(r"[\udc80-\udcff]", line):
            damaged += 1
            continue
        match = _SEGMENT.match(line)
        if not match:
            if line.lstrip().startswith("[") and "-->" in line:
                skipped += 1
            continue
        g = match.groups()
        words = g[8].strip()
        if not words or words in ("[BLANK_AUDIO]", "(silence)"):
            continue
        # Bound the hours before integer conversion and reject impossible clock fields.
        if len(g[0]) > 6 or len(g[4]) > 6 or any(int(g[i]) >= 60 for i in (1, 2, 5, 6)):
            skipped += 1
            continue
        start, end = _secs(*g[:4]), _secs(*g[4:8])
        if end < start:
            skipped += 1
            continue
        out.append((start, end, words))
    if damaged and warn:
        warn(f"Skipped {damaged} line{'s' if damaged != 1 else ''} with invalid UTF-8.")
    if skipped and warn:
        warn(f"Skipped {skipped} invalid timestamp{'s' if skipped != 1 else ''}.")
    return out


def format_stamp(seconds):
    ms = int(round(seconds * 1000))
    h, rem = divmod(ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def format_transcript(segments):
    return "".join(f"[{format_stamp(a)} --> {format_stamp(b)}] {t}\n" for a, b, t in segments)


def _same_revision(before, after):
    return (os.path.samestat(before, after) and before.st_size == after.st_size
            and before.st_mtime_ns == after.st_mtime_ns and before.st_ctime_ns == after.st_ctime_ns)


def read_transcript(recording, *, warn=None):
    """Read a complete transcript, or salvage usable lines when given a warning callback."""
    path = transcript_path(recording)
    try:
        wav = os.stat(recording)
        saved = os.stat(path, follow_symlinks=False)
        if (not stat.S_ISREG(wav.st_mode) or not stat.S_ISREG(saved.st_mode)
                or saved.st_mtime_ns < wav.st_mtime_ns):
            return []
        _check_pair(recording, wav)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        # Search reports partial results. Keep strict decoding for cache reuse
        # so transcription never claims a damaged file is complete.
        errors = "surrogateescape" if warn is not None else "strict"
        with os.fdopen(fd, encoding="utf-8", errors=errors) as fh:
            if not _same_revision(saved, os.fstat(fd)):
                return []
            problems = []
            segments = parse_segments(fh, warn=warn if warn is not None else problems.append)
            if problems:
                return []  # A partial transcript is not a successful cache hit.
            # A long search can outlive either input. Never report matches from an obsolete pair.
            if (not _same_revision(saved, os.stat(path, follow_symlinks=False))
                    or not _same_revision(wav, os.stat(recording))):
                if warn:
                    warn("Recording or saved text changed while reading. Search again.")
                return []
            _check_pair(recording, wav)
            return segments
    except TranscribeError as exc:
        if warn:
            warn(str(exc))
        return []
    except (OSError, UnicodeError):
        return []


def _recognise(command, run, *, benchmark_only=False):
    try:
        proc = run(command, capture_output=True, text=True, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        raise TranscribeError("whisper took too long and was stopped") from exc
    except OSError as exc:
        raise TranscribeError(f"whisper would not start: {exc}") from exc
    if proc.returncode != 0:
        if benchmark_only:
            # Tool diagnostics can contain recognised speech and private file paths.
            if proc.returncode < 0:
                raise TranscribeError(f"whisper stopped by signal {-proc.returncode}")
            raise TranscribeError(f"whisper exited with status {proc.returncode}. Check the model and whisper.cpp version")
        tail = (proc.stderr or "").strip().splitlines()[-1:] or ["no detail"]
        raise TranscribeError(f"whisper failed: {tail[0]}")

    def invalid_timing(_message):
        raise TranscribeError("whisper returned invalid timestamps. No transcript was written")

    segments = parse_segments(proc.stdout, warn=invalid_timing)
    if not segments:
        raise TranscribeError("whisper returned no timestamped speech. No transcript was written")
    return segments


def _finished_wav(recording):
    """A paused writer can hold a valid, unchanged WAV for the whole recognition."""
    import fcntl

    fd = os.open(recording, os.O_RDONLY | os.O_NONBLOCK)
    try:
        original = os.fstat(fd)
        if not stat.S_ISREG(original.st_mode):
            raise TranscribeError("choose a finished audio WAV recording")
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise TranscribeError("Recording is still in use. Wait for it to finish and try again.") from exc
        return original
    finally:
        os.close(fd)


def _check_recording(recording, original, operation="transcription"):
    try:
        current = os.stat(recording)
    except OSError as exc:
        raise TranscribeError(f"recording unavailable during {operation}") from exc
    if not _same_revision(original, current):
        raise TranscribeError(f"recording changed during {operation}. Wait for it to finish")


def _model_pair(folders):
    """Choose both variants from one family and directory, ignoring the single-model override."""
    problem = None
    for suffix in (".en", ""):
        for folder in folders:
            pair = [os.path.join(folder, f"ggml-{size}{suffix}.bin") for size in ("tiny", "base")]
            usable = [os.path.isfile(path) and os.path.getsize(path) and os.access(path, os.R_OK)
                      for path in pair]
            if all(usable):
                if os.path.samefile(*pair):
                    raise TranscribeError("tiny and base point to the same model file")
                return pair
            if problem is None and any(os.path.isfile(path) for path in pair):
                problem = ", ".join(os.path.basename(p) for p, ok in zip(pair, usable) if not ok)
    if problem:
        raise TranscribeError(f"missing, empty or unreadable: {problem}. Use a matching pair in one folder")
    raise TranscribeError("put both ggml-tiny.en.bin and ggml-base.en.bin in one local folder "
                          "or use the matching multilingual pair")


def _benchmark_stamp(path, label):
    """Compare file identity and change metadata without warming the model cache."""
    try:
        info = os.stat(path)
    except OSError as exc:
        raise TranscribeError(f"{label} unavailable during benchmark") from exc
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def benchmark(recording, folders=MODEL_DIRS, which=shutil.which, run=subprocess.run, clock=time.perf_counter):
    """Time two local recognitions on one prepared audio snapshot. Never read or write a transcript."""
    recording = os.fspath(recording)
    if not os.path.isfile(recording) or not recording.lower().endswith(".wav"):
        raise TranscribeError("choose a finished audio WAV recording")
    original = _finished_wav(recording)
    tool = find_tool(which)
    if not tool and which is shutil.which:
        from .speech_setup import installed
        pair = installed()
        tool = pair[0] if pair else None
    if not tool:
        raise SpeechSetupRequired(INSTALL_HINT)
    models = _model_pair(folders)
    timings = []
    with tempfile.TemporaryDirectory(prefix="whisper-benchmark-") as directory:
        wav = os.path.join(directory, "input.wav")
        prepare_wav(recording, wav)
        _check_recording(recording, original, "benchmark")
        with wave.open(wav, "rb") as audio:
            seconds = audio.getnframes() / audio.getframerate()
        inputs = [(wav, "prepared audio"), *((p, os.path.basename(p)) for p in models)]
        stamps = {path: _benchmark_stamp(path, label) for path, label in inputs}
        for model in models:
            command = build_command(tool, model, wav)
            started = clock()
            try:
                _recognise(command, run, benchmark_only=True)
            except UnicodeError as exc:
                raise TranscribeError(f"{os.path.basename(model)}: could not decode whisper output") from exc
            except TranscribeError as exc:
                raise TranscribeError(f"{os.path.basename(model)}: {exc}") from exc
            elapsed = clock() - started
            if not math.isfinite(elapsed) or elapsed <= 0:
                raise TranscribeError(f"{os.path.basename(model)}: could not measure elapsed time")
            _check_recording(recording, original, "benchmark")
            for path, label in inputs:
                if _benchmark_stamp(path, label) != stamps[path]:
                    raise TranscribeError(f"{label} changed during benchmark. Retry with stable files")
            timings.append((os.path.basename(model), elapsed))
    return seconds, timings


def transcribe(recording, which=shutil.which, run=subprocess.run, model=None, threads=DEFAULT_THREADS,
               language="en", force=False):
    """Transcribe one audio recording and save the text beside it. Returns (transcript_path, segments).

    An existing transcript is reused unless force is set. Raises TranscribeError with a user-facing
    message when the tool, a model or the recording is missing, or whisper fails.
    """
    recording = os.fspath(recording)
    if not os.path.isfile(recording):
        raise TranscribeError("recording not found")
    if not recording.lower().endswith(".wav"):
        raise TranscribeError("only audio recordings (.wav) can be transcribed, not raw I/Q")
    out_path = transcript_path(recording)
    original = _finished_wav(recording)
    _check_pair(recording, original)
    previous = None
    if os.path.lexists(out_path):
        previous = os.stat(out_path, follow_symlinks=False)
        if not stat.S_ISREG(previous.st_mode):
            raise TranscribeError("unsafe transcript path")
        if not force:
            cached = read_transcript(recording)
            if not cached:
                raise TranscribeError("existing text is stale, damaged or unreadable. Review it before using --force")
            return out_path, cached
    tool = find_tool(which)
    if which is shutil.which:
        from .speech_setup import installed
        pair = installed()
        if pair:
            tool = pair[0]
            if not model and not os.environ.get("AIO_WHISPER_MODEL"):
                model = pair[1]
    if not tool:
        raise SpeechSetupRequired(INSTALL_HINT)
    model = model or find_model()
    if not model:
        if os.environ.get("AIO_WHISPER_MODEL"):
            raise TranscribeError("The selected AIO_WHISPER_MODEL file cannot be found.")
        raise SpeechSetupRequired(MODEL_HINT)
    fd, tmp = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        prepare_wav(recording, tmp)
        segments = _recognise(build_command(tool, model, tmp, threads, language), run)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    _check_recording(recording, original)
    folder = os.path.dirname(os.path.abspath(out_path))
    fd, partial = tempfile.mkstemp(dir=folder, prefix=".transcript-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(format_transcript(segments))
            fh.flush()
            os.fsync(fh.fileno())
        _check_recording(recording, original)
        _check_pair(recording, original)
        if previous is not None:
            latest = os.stat(out_path, follow_symlinks=False)
            if not _same_revision(previous, latest):
                raise TranscribeError("text changed during transcription. Keeping the newer file")
            os.replace(partial, out_path)
        else:
            os.link(partial, out_path)
        from .persistence import sync_directory
        sync_directory(folder)
    finally:
        if os.path.exists(partial):
            os.unlink(partial)
    return out_path, segments


def search(query, folder, recordings=None, *, warn=None):
    """[(recording, start_s, text)] for transcript lines containing query (case blind) under folder."""
    needle = (query or "").strip().casefold()
    if not needle:
        return []
    if recordings is None:
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            if warn:
                warn("Could not read the recordings folder. Check its location and permissions.")
            return []
        recordings = [os.path.join(folder, n) for n in names if n.lower().endswith(".wav")]
    hits = []
    for rec in recordings:
        warnings = []
        segments = read_transcript(rec, warn=warnings.append)
        if warn and not segments and not warnings:
            try:
                os.lstat(transcript_path(rec))
            except FileNotFoundError:
                continue  # A recording without a transcript is normal.
            except OSError:
                pass
            warnings.append("Saved text is stale, unreadable or has no usable timestamps.")
        if warn:
            for message in warnings:
                warn(f"{os.path.basename(rec)}: {message}")
        for start, _end, text in segments:
            if needle in text.casefold():
                hits.append((rec, start, text))
    return hits


def main(argv=None, out=print, err=None):
    """python -m ops_agent.transcribe FILE.wav [--force] | --search WORDS [--dir FOLDER]
    python -m ops_agent.transcribe --benchmark FILE.wav [--models FOLDER]
    python -m ops_agent.transcribe --install
    Install whisper.cpp and tiny.en for this user, or compare local models with --benchmark."""
    argv = list(sys.argv[1:] if argv is None else argv)
    emit = err or (lambda msg: print(msg, file=sys.stderr))
    if not argv or argv[0] in ("-h", "--help"):
        out(main.__doc__)
        return 0 if argv else 2
    if argv[0] == "--install":
        if len(argv) != 1:
            emit("Use --install on its own.")
            return 2
        from . import speech_setup
        try:
            if speech_setup.missing_packages() and sys.stdin.isatty():
                details, command = speech_setup.package_review()
                out(details)
                if input("Install these build packages and continue? [y/N] ").strip().lower() not in ("y", "yes"):
                    emit("Speech setup cancelled.")
                    return 1
                folder = speech_setup.install_reviewed(command)
            else:
                folder = speech_setup.install()
        except (EOFError, OSError, ValueError, RuntimeError, TranscribeError, subprocess.SubprocessError) as exc:
            emit(f"Speech setup failed: {exc}")
            return 1
        out(f"Verified whisper.cpp and tiny.en in {folder}")
        return 0
    if argv[0] == "--benchmark":
        if (len(argv) not in (2, 4) or argv[1].startswith("--")
                or len(argv) == 4 and (argv[2] != "--models" or argv[3].startswith("--"))):
            emit("usage: --benchmark FILE.wav [--models FOLDER]")
            return 2
        try:
            seconds, timings = benchmark(argv[1], folders=[argv[3]] if len(argv) == 4 else MODEL_DIRS)
        except (TranscribeError, OSError, UnicodeError) as exc:
            emit(f"Benchmark failed: {exc}")
            return 1
        out(f"{seconds:.3f} s of audio, {DEFAULT_THREADS} threads, English, one run each including model loading")
        for name, elapsed in timings:
            out(f"{name}: {elapsed:.3f} s ({seconds / elapsed:.2f}x real time)")
        return 0
    if argv[0] == "--search":
        folder = None
        if "--dir" in argv:
            i = argv.index("--dir")
            if i + 1 >= len(argv):
                emit("--dir needs a folder")
                return 2
            folder = argv[i + 1]
            argv = argv[:i] + argv[i + 2:]
        if not " ".join(argv[1:]).strip():
            emit("--search needs words")
            return 2
        if folder is None:
            from .preferences import PREFERENCES_DIR
            folder = os.path.join(PREFERENCES_DIR, "recordings")
        warnings = []
        for rec, start, text in search(" ".join(argv[1:]), folder, warn=warnings.append):
            out(f"{os.path.basename(rec)} {format_stamp(start)} {text}")
        for message in warnings:
            emit(message)
        return int(bool(warnings))
    if "--benchmark" in argv or "--models" in argv or "--install" in argv:
        emit("usage: --benchmark FILE.wav [--models FOLDER]")
        return 2
    force = "--force" in argv
    files = [a for a in argv if a != "--force"]
    if not files:
        emit("choose a WAV recording")
        return 2
    status = 0
    for path in files:
        try:
            saved, segments = transcribe(path, force=force)
        except (TranscribeError, OSError, UnicodeError) as exc:
            emit(f"{os.path.basename(path)}: {exc}")
            status = 1
            continue
        out(f"{saved} ({len(segments)} lines)")
    return status


if __name__ == "__main__":
    sys.exit(main())
