"""Exercise the restart boundary without touching a desktop or hardware."""
import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_gui import relaunch


def pair(full=True, peek=False, accept=True):
    window = SimpleNamespace(isFullScreen=lambda: full, peek={"peeking": peek}, _closing=False,
                             close=Mock(return_value=accept), say=Mock())
    return window, SimpleNamespace(quit=Mock(), _single_instance_server=Mock())


@pytest.mark.parametrize("full,peek", [(True, False), (False, False), (False, True)])
def test_restart_after_cleanup(monkeypatch, full, peek):
    win, app = pair(full, peek)
    calls = []
    app._single_instance_server.close.side_effect = lambda: calls.append("unlock")
    monkeypatch.setattr(os, "chdir", lambda root: calls.append(root.name))
    monkeypatch.setattr(os, "execv", lambda exe, argv: calls.append((exe, argv)))
    assert relaunch.request(win, app)
    assert not relaunch.request(win, app)
    assert calls == []
    app.quit.assert_called_once()
    win.close.assert_called_once()
    relaunch.after_loop(win, app, 0)
    args = [sys.executable, "-m", "ops_gui"] + (["--fullscreen"] if full or peek else [])
    assert calls == ["unlock", win._restart_plan[0].name, (sys.executable, args)]


def test_vault_veto_and_normal_exit(monkeypatch):
    win, app = pair(accept=False)
    monkeypatch.setattr(os, "execv", Mock(side_effect=AssertionError))
    assert not relaunch.request(win, app)
    app.quit.assert_not_called()
    assert relaunch.after_loop(win, app, 0) == 0
    app._single_instance_server.close.assert_not_called()


def test_missing_launcher_keeps_window(monkeypatch):
    win, app = pair()
    monkeypatch.setattr(os, "access", lambda *args: False)
    assert not relaunch.request(win, app)
    win.close.assert_not_called()
    win.say.assert_called_once()


def test_failed_restart_is_visible(monkeypatch):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    win, app = pair()
    monkeypatch.setattr(os, "chdir", Mock())
    monkeypatch.setattr(os, "execv", Mock(side_effect=OSError("no executable")))
    message = Mock()
    monkeypatch.setattr(widgets.QMessageBox, "critical", message)
    assert relaunch.request(win, app)
    assert relaunch.after_loop(win, app, 0) == 1
    assert "no executable" in message.call_args.args[2]
