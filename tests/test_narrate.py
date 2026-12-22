"""The voice that reads kit tests aloud: what it says, that it never blocks, and that it stops when told."""
import threading
import time

import pytest

from ops_agent import narrate


class Proc:
    def __init__(self, args, log, gate=None, code=0):
        self.args, self.log, self.gate, self.returncode, self.code = args, log, gate, None, code

    def communicate(self, text, timeout=None):
        self.log.append(text.decode())
        if self.gate is not None:
            self.gate.wait(5)
        self.returncode = self.code

    def terminate(self):
        self.code = -15
        self.gate.set()


def idle(voice):
    end = time.monotonic() + 10
    while voice.busy():
        assert time.monotonic() < end
        time.sleep(0.005)


def test_lines_are_plain_words():
    say = narrate.spoken
    assert say("Speed: 1281 MB/s, 50 GB free, battery 100%") == "Speed: 1281 megabytes a second, 50 gigabytes free, battery 100 percent"
    assert say("GPS: nothing on /dev/ttyAMA0.") == "G P S: nothing on its port"
    assert say("<b>One</b>\nTwo.\n") == "One. Two."
    assert len(say("word " * 500)) <= narrate.LONGEST and say("  ") == ""


def test_lines_are_said_in_order_and_never_on_the_command_line():
    log, seen = [], []

    def popen(args, **_):
        seen.append(args)
        return Proc(args, log)
    voice = narrate.Narrator(lambda name: "/usr/bin/" + name, popen)
    assert voice.say("one") and voice.say("two") and not voice.say("")
    idle(voice)
    assert log == ["one", "two"] and all("one" not in args and args[-1] == "--stdin" for args in seen)
    voice.close()
    assert not voice.say("three")


def test_hush_stops_this_line_and_drops_the_rest():
    log, gate = [], threading.Event()
    voice = narrate.Narrator(lambda name: name, lambda args, **_: Proc(args, log, gate))
    voice.say("long")
    end = time.monotonic() + 10
    while not log and time.monotonic() < end:
        time.sleep(0.005)
    voice.say("never")
    voice.hush()
    idle(voice)
    assert log == ["long"] and voice.fault == ""
    voice.say("after")
    idle(voice)
    assert log == ["long", "after"]


@pytest.mark.parametrize("fault", [OSError, None])
def test_a_missing_or_broken_voice_never_raises(fault):
    assert not narrate.Narrator(lambda name: None).say("hello")
    log = []

    def popen(args, **_):
        if fault:
            raise fault("gone")
        return Proc(args, log, code=1)
    voice = narrate.Narrator(lambda name: name, popen)
    assert voice.say("hello")
    idle(voice)
    assert voice.fault == ("OSError" if fault else "exit 1")
