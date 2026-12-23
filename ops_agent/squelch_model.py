"""Keeps the local model loaded between Squelch's questions. Started by squelch_agent in the model's own Python.

It reads JSON lines: first how to start, then one question a line. It writes one line back for each. It ends when the
app does, or when nothing has been asked for a while, so the memory is not held for long."""
import json
import os
import select
import sys

LONGEST = 80                                                # tokens in a reply


def answer(engine, start, question):
    said = engine.create_chat_completion(
        messages=[*start, {"role": "user", "content": question}], max_tokens=LONGEST, temperature=0.0)
    text = said["choices"][0]["message"]["content"].rsplit("</think>", 1)[-1].strip()
    return "" if "<think>" in text else text


def lines(source, idle, wait=select.select):
    """Whole lines until the end of input, or until `idle` seconds pass without one."""
    held = b""
    while True:
        while b"\n" in held:
            line, held = held.split(b"\n", 1)
            yield line
        if not wait([source], [], [], idle())[0]:
            return
        part = os.read(source, 65536)
        if not part:
            return
        held += part


def main(source=0, out=None, load=None):
    out = out or sys.stdout
    idle = [30.0]
    feed = lines(source, lambda: idle[0])
    setup = json.loads(next(feed, b"{}") or b"{}")
    if not setup.get("model"):
        return 2
    if load is None:
        from llama_cpp import Llama as load
    threads = max(1, min(3, (os.cpu_count() or 1) - 1))
    engine = load(model_path=setup["model"], n_ctx=2048, n_threads=threads, n_threads_batch=threads, n_gpu_layers=0,
                  verbose=False)
    idle[0] = float(setup["idle"])
    answer(engine, setup["start"], "hello")                 # read the instructions once, before anybody is waiting
    print(json.dumps({"ready": True}), file=out, flush=True)
    for line in feed:
        try:
            asked = json.loads(line)
            said = answer(engine, [*setup["start"], *asked.get("before", ())], asked["question"])
        except (ValueError, KeyError, TypeError, RuntimeError):
            said = ""
        print(json.dumps({"said": said}), file=out, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
