"""Transcript search and WAV preparation should work without the optional NumPy package."""
import os
import subprocess
import sys
import wave

import numpy as np
import pytest

from ops_agent import transcribe as tr


@pytest.mark.parametrize("rate,channels", [(16000, 1), (44100, 2), (8000, 1), (48000, 2)])
def test_prepare_without_site_packages(tmp_path, rate, channels):
    samples = np.random.default_rng(491).integers(-32000, 32000, (rate + 73, channels), dtype="<i2")
    src = tmp_path / "speech.wav"
    with wave.open(str(src), "wb") as wav:
        wav.setparams((channels, 2, rate, 0, "NONE", ""))
        wav.writeframes(samples.tobytes())
    normal, minimal = tmp_path / "normal.wav", tmp_path / "minimal.wav"
    tr.prepare_wav(str(src), str(normal))
    subprocess.run([sys.executable, "-S", "-c",
                    "import sys; from ops_agent.transcribe import prepare_wav; prepare_wav(*sys.argv[1:])",
                    str(src), str(minimal)], check=True, timeout=15)
    with wave.open(str(normal)) as a, wave.open(str(minimal)) as b:
        assert a.getparams() == b.getparams()
        x = np.frombuffer(a.readframes(a.getnframes()), "<i2").astype(int)
        y = np.frombuffer(b.readframes(b.getnframes()), "<i2").astype(int)
        assert np.max(np.abs(x - y)) <= 1


def test_search_without_models_or_site_packages(tmp_path):
    recordings = tmp_path / ".config" / "ops-agent" / "recordings"
    recordings.mkdir(parents=True)
    (recordings / "speech.wav").write_bytes(b"recording")
    (recordings / "speech.txt").write_text("[00:00:01.000 --> 00:00:02.000] local forecast\n")
    result = subprocess.run([sys.executable, "-S", "-m", "ops_agent.transcribe", "--search", "forecast"],
                            env=dict(os.environ, HOME=str(tmp_path)), text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "speech.wav" in result.stdout and "local forecast" in result.stdout
