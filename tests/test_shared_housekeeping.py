"""Contracts shared by the helpers introduced for #249, without hardware calls."""
import json
from queue import Queue
import subprocess
from unittest.mock import Mock

import pytest

from ops_agent import power
from ops_gui import ghost, iga, media, settings_ui, terminal, wifi_active


@pytest.mark.parametrize("feature", [ghost, iga, media, terminal, wifi_active])
def test_optional_feature_requires_its_own_marker(tmp_path, feature):
    folder = tmp_path / feature.__name__.split(".")[-1]
    folder.mkdir()
    marker = folder / "enabled"
    assert not feature.enabled(folder)
    marker.mkdir()
    assert not feature.wanted(folder)
    marker.rmdir()
    marker.touch()
    assert feature.wanted(folder)


@pytest.mark.parametrize("feature", [ghost, media, terminal])
def test_disable_only_removes_the_marker(tmp_path, feature):
    marker = tmp_path / "enabled"
    marker.touch()
    saved = tmp_path / "saved"
    saved.write_text("keep me")
    feature.disable(tmp_path)
    feature.disable(tmp_path)
    assert not feature.enabled(tmp_path)
    assert saved.read_text() == "keep me"


@pytest.mark.parametrize("answer", ["Y", "N"])
def test_read_yes_no_ignores_other_keys_and_echoes_lowercase(monkeypatch, capsys, answer):
    keys = Mock(side_effect=["\n", "?", answer])
    monkeypatch.setattr(power, "get_key", keys)
    assert power.read_yes_no() == answer.lower()
    assert keys.call_count == 3
    assert capsys.readouterr().out == answer.lower() + "\n"


@pytest.mark.parametrize("code, output", [(0, None), (1, "failed\n"), (None, "cannot run")])
def test_shared_settings_worker_emits_completion(monkeypatch, code, output):
    argv = ["mock-command", "argument"]
    run = Mock()
    if code is None:
        run.side_effect = OSError(output)
    else:
        run.return_value = subprocess.CompletedProcess(argv, code, stdout=output)
    monkeypatch.setattr(settings_ui.subprocess, "run", run)
    messages = Queue()
    settings_ui.run_settings_job(argv, "complete", lambda event, payload: messages.put((event, payload)),
                                 result_record=lambda: {"key": "package"})
    event, payload = messages.get(timeout=5)
    assert event == "complete"
    assert json.loads(payload) == {"code": code, "out": output or "", "record": {"key": "package"}}
    run.assert_called_once_with(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, timeout=3600)


def test_shared_settings_worker_without_a_package_record(monkeypatch):
    argv = ["mock-command"]
    monkeypatch.setattr(settings_ui.subprocess, "run", Mock(
        return_value=subprocess.CompletedProcess(argv, 0, stdout="done")))
    messages = Queue()
    settings_ui.run_settings_job(argv, "finished", lambda event, payload: messages.put((event, payload)))
    event, payload = messages.get(timeout=5)
    assert event == "finished"
    assert json.loads(payload) == {"code": 0, "out": "done"}


def test_shared_panel_widgets_keep_navigation_and_layout_contract():
    pytest.importorskip("PyQt6")
    from PyQt6.QtCore import Qt
    from ops_gui import panel_widgets

    clicked = Mock()
    button = panel_widgets.no_focus_button("Scan", clicked)
    assert button.text() == "Scan"
    assert button.focusPolicy() == Qt.FocusPolicy.NoFocus
    button.click()
    clicked.assert_called_once_with(False)

    card, layout = panel_widgets.compact_card()
    assert card.objectName() == "card"
    assert card.layout() is layout
    assert layout.getContentsMargins() == (10, 4, 10, 4)
    assert layout.spacing() == 3
