#!/usr/bin/env python3
"""Time each of Squelch's installed voices on this device, with no sound played.

    python3 tools/voice-bench.py [--online] [--id VOICE]

For two fixed sentences it prints the time to the first sound from cold and when warm, the real-time factor (time to make
the sound over how long it lasts: under 1 keeps up with speech), and the most memory the voice's program used. Nothing is
downloaded. Voices that send words away are left out unless you give --online, which sends the two sentences."""
import argparse
import json
import resource
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ops_agent import voice_setup, voices  # noqa: E402
from ops_gui import data  # noqa: E402

SENTENCES = ("The battery is at eighty percent and the radio is on.",
             "I can hear a station on ninety eight point eight megahertz, and there are three ships on the map near the harbour.")


def peak_mb(voice):
    """The most memory the voice's own program has held, in MB."""
    if voice.kind == "espeak":
        return resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024
    worker = voices.KEEPER.worker
    if worker is None:
        return None
    for line in Path(f"/proc/{worker.proc.pid}/status").read_text().splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1]) / 1024
    return None


def time_one(voice, saved):
    voices.KEEPER.end()
    rows = []
    for at, sentence in enumerate(SENTENCES):
        first = whole = heard = 0.0
        began = time.monotonic()
        for piece in voices.sentences(sentence):
            rate, _mouth, samples = voice.make(piece, saved)
            whole = time.monotonic() - began
            first = first or whole
            heard += len(samples) / 2 / rate
        rows.append(f"  {'cold' if at == 0 else 'warm'}: first sound {first:6.2f} s, whole line {whole:6.2f} s for {heard:5.2f} s of speech, "
                    f"real-time factor {whole / heard:5.2f}")
    memory = peak_mb(voice)
    return rows + [f"  peak memory: {memory:.0f} MB" if memory else "  peak memory: not known"]


def main():
    asked = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    asked.add_argument("--online", action="store_true", help="time the voices that send words away too")
    asked.add_argument("--id", help="time only this voice")
    args = asked.parse_args()
    saved = json.loads(json.dumps(data.load_settings()))
    ready = [v for v in voices.installed(saved) if (args.online or not v.sends_to) and args.id in (None, v.id)]
    print(f"{voice_setup.run_key()}, {len(ready)} voices")
    for voice in ready:
        print(f"{voice.id}: {voice.name}")
        try:
            print("\n".join(time_one(voice, saved)))
        except voices.Failed as exc:
            print(f"  failed: {exc}")
        finally:
            voices.KEEPER.end()
    return 0


if __name__ == "__main__":
    sys.exit(main())
