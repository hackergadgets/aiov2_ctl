"""The hard kill is only "stopped" once it was checked (#295), and every run ends exactly once (#297)."""
import json
import os
import time
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication, QLabel, QLineEdit, QPlainTextEdit, QPushButton

import aiov2_ctl as ctl
from ops_gui import wifi_active as wa


# ---- the controller

@pytest.fixture
def radio(monkeypatch):
    """A controller with every command faked. `running` is what a run started that is still there."""
    held = SimpleNamespace(running=set(), managed=True, ran=[])
    now = [0.0]
    monkeypatch.setattr(ctl.os, "geteuid", lambda: 0)
    monkeypatch.setattr(ctl, "_wifi_active_ours", lambda run=None: held.ran.append(["look"]) or dict(enumerate(held.running, 1)))
    monkeypatch.setattr(ctl.os, "kill", lambda pid, sig: held.ran.append(["kill", pid]))
    monkeypatch.setattr(ctl, "monitor_restore", lambda iface: held.ran.append(["restore", iface]))
    monkeypatch.setattr(ctl, "_wifi_active_managed", lambda iface: held.managed)
    monkeypatch.setattr(ctl.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(ctl.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    return held


def test_a_stop_is_confirmed_only_after_looking(radio, capsys):
    assert ctl._wifi_active_stop(wa) == 0
    assert "Stopped and checked" in capsys.readouterr().out
    assert radio.ran[-2:] == [["restore", wa.AIR_IFACE], ["look"]]


def test_a_stop_works_without_the_app(radio, capsys):
    assert ctl._wifi_active_stop(None) == 0
    radio.running = {"mdk4"}
    assert ctl._wifi_active_stop(None) == 1
    assert "STOP NOT CONFIRMED" in capsys.readouterr().out and ["kill", 1] in radio.ran


@pytest.mark.parametrize("running, managed", [({"mdk4"}, True), (set(), False)])
def test_a_stop_that_did_not_work_says_so(radio, capsys, running, managed):
    radio.running, radio.managed = running, managed
    assert ctl._wifi_active_stop(wa) == 1
    said = capsys.readouterr().out
    assert "STOP NOT CONFIRMED" in said and "Nothing is transmitting" not in said
    assert ("mdk4" in said) == bool(running)


def test_no_radio_is_not_a_failure(radio, capsys):
    radio.managed = None
    assert ctl._wifi_active_stop(wa) == 0
    assert "no " + wa.AIR_IFACE in capsys.readouterr().out


def test_a_look_that_fails_counts_as_running(monkeypatch):
    monkeypatch.setattr(ctl, "_wifi_active_ours", lambda run=None: (_ for _ in ()).throw(PermissionError()))
    assert ctl._wifi_active_left(wait=0)


def test_a_refusal_is_logged_and_a_log_that_cannot_be_written_is_said(tmp_path, capsys):
    who = SimpleNamespace(pw_dir=str(tmp_path))
    ctl._wifi_active_refusal(wa, who, "recon", "aa:bb:cc:dd:ee:ff", "the battery is low")
    folder = os.path.join(ctl.wifi_active_home(str(tmp_path)), "captures")
    (name,) = os.listdir(folder)
    lines = [json.loads(line) for line in open(os.path.join(folder, name))]
    assert lines[1]["kind"] == "refused" and lines[1]["reason"] == "the battery is low"
    assert os.stat(os.path.join(folder, name)).st_mode & 0o777 == 0o600
    broken = SimpleNamespace(open_log=lambda *a: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    ctl._wifi_active_refusal(broken, who, "recon", "", "x")
    assert "No space left" in capsys.readouterr().out


# ---- the page

def wait(until, seconds=8):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not until():
        QApplication.processEvents()
        time.sleep(0.01)
    return until()


@pytest.fixture
def page(monkeypatch):
    app = QApplication.instance() or QApplication([])
    made = wa.build(SimpleNamespace())
    made.show()
    made.kill = next(b for b in made.findChildren(QPushButton) if b.text().startswith("HARD KILL"))
    made.words = lambda: made.findChild(QPlainTextEdit).toPlainText()
    made.says = lambda text: any(text in label.text() for label in made.findChildren(QLabel))
    yield made
    made.close()
    made.deleteLater()
    app.processEvents()


def test_the_page_says_stopped_only_when_the_controller_did(page, monkeypatch):
    monkeypatch.setattr(wa, "STOP_CMD", ["sh", "-c", "sleep 0.2; echo checked"])
    page.kill.click()
    assert page.says("Stopping everything")
    assert wait(lambda: not page.says("Stopping everything"))
    assert "checked" in page.words() and "NOT CONFIRMED" not in page.words()


@pytest.mark.parametrize("cmd", [["sh", "-c", "exit 1"], ["/no/such/program"], ["sh", "-c", "kill -9 $$"]])
def test_a_failed_stop_stays_on_the_page_until_one_works(page, monkeypatch, cmd):
    monkeypatch.setattr(wa, "STOP_CMD", cmd)
    page.kill.click()
    assert wait(lambda: page.says("STOP NOT CONFIRMED"))
    monkeypatch.setattr(wa, "authorisation_ok", lambda auth: True)
    page.findChild(QLineEdit).setText("x")                                  # looks again at what may be pressed
    assert not any(b.isEnabled() for b in page.findChildren(QPushButton) if b is not page.kill)
    monkeypatch.setattr(wa, "STOP_CMD", ["true"])
    page.kill.click()
    assert wait(lambda: any(b.isEnabled() for b in page.findChildren(QPushButton) if b is not page.kill))


def test_a_stop_with_no_answer_is_a_failure(page, monkeypatch):
    monkeypatch.setattr(wa, "STOP_CMD", ["sleep", "3"])
    monkeypatch.setattr(wa, "STOP_SECONDS", 0)
    page.kill.click()
    assert wait(lambda: page.says("STOP NOT CONFIRMED"))


def test_closing_the_app_leaves_the_stop_running(page, monkeypatch):
    from PyQt6.QtCore import QProcess
    ran = []
    monkeypatch.setattr(QProcess, "startDetached", lambda program, args: ran.append([program, *args]) or True)
    page.stop()
    assert ran == [["sudo", "-n", "aiov2_ctl", "--wifi-active", "stop"]]


def test_the_output_is_bounded(page):
    assert page.findChild(QPlainTextEdit).maximumBlockCount() == wa.OUTPUT_LINES


def test_managed_is_read_from_the_radio_itself(monkeypatch):
    said = {"out": "Interface wlan1\n\ttype managed\n"}
    monkeypatch.setattr(ctl.os.path, "isdir", lambda path: True)
    monkeypatch.setattr(ctl.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=said["out"]))
    assert ctl._wifi_active_managed("wlan1") is True
    said["out"] = "Interface wlan1\n\ttype monitor\n"
    assert ctl._wifi_active_managed("wlan1") is False
    monkeypatch.setattr(ctl.os.path, "isdir", lambda path: False)
    assert ctl._wifi_active_managed("wlan1") is None


def test_a_page_that_goes_while_a_tool_runs_is_not_called_back(monkeypatch):
    """Beta 236's first build crashed here: Qt ended the tool with its page and told a page that was half gone."""
    import gc
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(wa, "STOP_CMD", ["sleep", "30"])
    for way in ("later", "now"):
        page, before = wa.build(SimpleNamespace()), set(wa.LIVE)
        next(b for b in page.findChildren(QPushButton) if b.text().startswith("HARD KILL")).click()
        (proc,) = wa.LIVE - before
        assert proc.waitForStarted(5000)
        if way == "later":
            page.deleteLater()
            app.sendPostedEvents(page, 52)              # QEvent.DeferredDelete
        else:
            from PyQt6 import sip
            sip.delete(page)
        del page, proc
        gc.collect()
        assert wait(lambda: wa.LIVE <= before), way
