"""One warm voice engine, run as a program of its own by the private Python that holds that engine. The app never imports it.

    python -I voice_worker.py ENGINE [FOLDER]

It reads one JSON request on each line of standard input: {"id", "text", "speed", "pitch", "voice"}. For each it writes one
line of JSON, {"id", "rate", "bytes"}, then that many bytes of signed 16 bit mono samples. A request that fails gets
{"id", "error"} with only the kind of error, never the words. {"id", "check": true} asks whether the engine starts.
It ends when its input closes. Needs nothing from this project."""
import glob
import io
import json
import os
import sys


def pcm(samples):
    """Floats from -1 to 1 as signed 16 bit samples."""
    import numpy as np
    return (np.clip(np.asarray(samples, dtype=np.float32), -1, 1) * 32767).astype("<i2").tobytes()


def one(folder, pattern):
    found = sorted(glob.glob(os.path.join(glob.escape(folder), pattern)))
    if not found:
        raise FileNotFoundError(pattern)
    return found[0]


def piper(folder):
    from piper_tts import PiperVoice, SynthesisConfig
    voice = PiperVoice.load(one(folder, "*.onnx"))
    usual = getattr(voice.config, "length_scale", None) or 1.0

    def speak(asked):
        chunks = list(voice.synthesize(asked["text"], syn_config=SynthesisConfig(length_scale=usual / asked["speed"])))
        return chunks[0].sample_rate, b"".join(chunk.audio_int16_bytes for chunk in chunks)
    return speak


def sherpa(model, speaker, extra=None, steps=None):
    import sherpa_onnx
    config = sherpa_onnx.OfflineTtsConfig(model=model)
    if not config.validate():
        raise ValueError("model")
    engine = sherpa_onnx.OfflineTts(config)

    def speak(asked):
        how = sherpa_onnx.GenerationConfig()
        how.sid, how.speed = speaker, asked["speed"]
        if steps:
            how.num_steps = steps
        for name, value in (extra or {}).items():
            how.extra[name] = value
        made = engine.generate(asked["text"], how)
        return made.sample_rate, pcm(made.samples)
    return speak


def kitten(folder):
    import sherpa_onnx
    return sherpa(sherpa_onnx.OfflineTtsModelConfig(kitten=sherpa_onnx.OfflineTtsKittenModelConfig(
        model=one(folder, "model*.onnx"), voices=one(folder, "voices.bin"), tokens=one(folder, "tokens.txt"),
        data_dir=one(folder, "espeak-ng-data")), num_threads=2, provider="cpu"), speaker=0)     # the voice its makers call Jasper


def supertonic(folder):
    import sherpa_onnx
    parts = {name: one(folder, name + "*.onnx") for name in ("duration_predictor", "text_encoder", "vector_estimator", "vocoder")}
    return sherpa(sherpa_onnx.OfflineTtsModelConfig(supertonic=sherpa_onnx.OfflineTtsSupertonicModelConfig(
        **parts, tts_json=one(folder, "tts.json"), unicode_indexer=one(folder, "unicode_indexer.bin"),
        voice_style=one(folder, "voice.bin")), num_threads=2, provider="cpu"), speaker=6, extra={"lang": "en"}, steps=8)


def from_mp3(data):
    import miniaudio
    made = miniaudio.decode(data, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1, sample_rate=24000)
    return 24000, made.samples.tobytes()


def edge(_folder):
    import asyncio
    import edge_tts

    async def fetch(asked):
        told = edge_tts.Communicate(asked["text"], asked.get("voice") or "en-GB-RyanNeural", rate=f"{round(asked['speed'] * 100 - 100):+d}%",
                                    pitch=f"{round(asked.get('pitch', 0)):+d}Hz", connect_timeout=5, receive_timeout=10, max_retries=0)
        return b"".join([part["data"] async for part in told.stream() if part["type"] == "audio"])
    return lambda asked: from_mp3(asyncio.run(fetch(asked)))


def google(_folder):
    import miniaudio  # noqa: F401  (missing, it should fail at the start)
    from gtts import gTTS

    def speak(asked):
        held = io.BytesIO()
        gTTS(asked["text"], lang="en", tld="co.uk", lang_check=False, timeout=8).write_to_fp(held)
        return from_mp3(held.getvalue())
    return speak


ENGINES = {"piper": piper, "kitten": kitten, "supertonic": supertonic, "edge": edge, "google": google}


def main(argv):
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)                                           # whatever an engine prints must not land among the samples
    speak = None
    for line in sys.stdin.buffer:
        asked = {}
        try:
            asked = json.loads(line)
            speak = speak or ENGINES[argv[1]](argv[2] if len(argv) > 2 else "")
            rate, samples = (24000, b"") if asked.get("check") else speak(asked)
            head = {"id": asked["id"], "rate": int(rate), "bytes": len(samples)}
        except Exception as exc:
            head, samples = {"id": asked.get("id"), "error": type(exc).__name__}, b""
        out.write(json.dumps(head).encode() + b"\n" + samples)
        out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
