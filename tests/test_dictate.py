"""Press to talk: the recording is private and always deleted, one key press stops the last, and nothing presses Enter."""
import os
import signal
import subprocess
import threading
import time
import wave
from types import SimpleNamespace

import pytest

from ops_agent import dictate


class Mic:
    def __init__(self, args, **_):
        self.code = None
        with wave.open(args[-1], "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", ""))
            out.writeframes(b"\0\0" * 1600)

    def poll(self):
        return self.code

    def send_signal(self, _sig):
        self.code = 0

    def wait(self, _timeout=None):
        return 0


def heard(text):
    return lambda *_a, **_k: SimpleNamespace(returncode=0, stdout=f"[00:00:00.000 --> 00:00:01.000]  {text}\n", stderr="")


def recorder():
    made = dictate.Recorder(lambda name: name, Mic)
    made.start()
    return made


def test_the_words_come_back_on_one_line_and_the_recording_is_gone():
    made = recorder()
    folder = made.folder
    assert os.stat(folder).st_mode & 0o77 == 0
    assert made.text(("tool", "model"), heard("Tune to [BLANK_AUDIO] channel nineteen. (music)")) == "Tune to channel nineteen."
    assert not os.path.exists(folder)
    assert "\n" not in dictate.clean([(0, 1, "one\r\nrm\x1b"), (1, 2, "two")])


@pytest.mark.parametrize("run", [heard("[BLANK_AUDIO]"), lambda *_a, **_k: SimpleNamespace(returncode=0, stdout="", stderr=""),
                                 lambda *_a, **_k: SimpleNamespace(returncode=3, stdout="", stderr="secret words")])
def test_silence_and_faults_are_explained_and_still_deleted(run):
    made = recorder()
    folder = made.folder
    with pytest.raises(dictate.DictateError) as why:
        made.text(("tool", "model"), run)
    assert "secret" not in str(why.value) and not os.path.exists(folder)


def test_a_missing_recorder_says_what_to_install():
    with pytest.raises(dictate.DictateError, match="pw-record"):
        dictate.Recorder(lambda name: None).start()


def test_the_second_press_stops_the_first(monkeypatch, tmp_path):
    monkeypatch.setattr(dictate, "engine", lambda: ("tool", "model"))
    lock, typed, made = str(tmp_path / "lock"), [], dictate.Recorder(lambda name: name, Mic)
    monkeypatch.setattr(made, "text", lambda: "hello there")

    def again():
        code = "import sys; from ops_agent import dictate; sys.exit(dictate.press(path=sys.argv[1]))"
        subprocess.run(["python3", "-c", code, lock], check=True, timeout=20, cwd=os.path.dirname(os.path.dirname(dictate.__file__)))
    second = threading.Timer(0.3, again)
    second.start()
    begun, before = time.monotonic(), signal.getsignal(signal.SIGUSR1)
    assert dictate.press(made, lambda _t: None, typed.append, lock, limit=30) == 0
    second.join()
    assert typed == ["hello there"] and time.monotonic() - begun < 25
    assert signal.getsignal(signal.SIGUSR1) == before and open(lock).read() == ""


def test_words_are_typed_from_standard_input():
    seen = []
    dictate.type_out("some words", lambda name: name, lambda args, **how: seen.append((args, how["input"])) or SimpleNamespace(returncode=0))
    assert seen == [(["wtype", "-"], b"some words")]
    with pytest.raises(dictate.DictateError, match="wtype"):
        dictate.type_out("x", lambda name: None)


def test_the_panel_types_where_the_cursor_was_but_never_in_a_password(monkeypatch):
    from PyQt6.QtWidgets import QApplication, QLineEdit, QPlainTextEdit, QWidget
    from ops_gui import dictate_panel
    app = QApplication.instance() or QApplication([])
    win = QWidget()
    win.resize(1280, 480)
    line, notes, secret = QLineEdit(win), QPlainTextEdit(win), QLineEdit(win)
    secret.setEchoMode(QLineEdit.EchoMode.Password)
    win.show()
    monkeypatch.setattr(dictate, "engine", lambda: ("tool", "model"))
    monkeypatch.setattr(dictate, "Recorder", lambda: SimpleNamespace(start=lambda: None, alive=lambda: True, discard=lambda: None,
                                                                     text=lambda: "hello"))
    for box, want in ((line, "hello"), (notes, "hello"), (secret, "")):
        monkeypatch.setattr(QApplication, "focusWidget", staticmethod(lambda b=box: b))
        dictate_panel.toggle(win)
        assert win.dictation.phase == "listening" and win.dictation.isVisible()
        assert win.rect().contains(win.dictation.geometry())
        dictate_panel.toggle(win)
        end = time.monotonic() + 20
        while win.dictation.phase == "thinking" and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.005)
        assert (box.text() if box is not notes else box.toPlainText()) == want
        assert win.dictation.words.text() == ("Typed: hello" if want else "Copied: hello")
    win.dictation.timer.stop()
    win.close()


def test_the_face_moves_only_when_it_should():
    from ops_gui import kit_face as f
    for mood in f.WORDS:
        for tick in range(60):
            assert all(0 <= x < f.COLS and 0 <= y < f.ROWS for x, y in f.cells(mood, tick))
    assert len({frozenset(f.cells(f.TALKING, t)) for t in range(12)}) > 4
    assert f.cells(f.IDLE, 0) == f.cells(f.IDLE, 5)
