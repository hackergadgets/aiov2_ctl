"""Temporary layouts, mocked controller, real offscreen menu and editor."""
import sys
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QLabel, QLineEdit, QMenu, QPushButton, QVBoxLayout, QWidget

from ops_gui import kit_modes as modes


@pytest.fixture(autouse=True)
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))


@pytest.mark.parametrize("key", modes.MODES)
def test_layout_only_reorders_present_tabs(key):
    names = ["Home", "Everything", "Settings", "Power", "Map", "LoRa", "GPS"]
    modes.select(key)
    result = modes.layout(names, modes.active())
    assert result[0] == "Home"
    assert sorted(result) == sorted(names)
    assert result[1] == modes.priority(key)[0]
    modes.select("off")
    assert modes.layout(names, modes.active()) == names


@pytest.mark.parametrize("bad", [[], ["Map", "Map"], ["Custom"], [None], [["Map"]]])
def test_invalid_layout_keeps_previous(bad):
    modes.save("aircraft", ["GPS"])
    with pytest.raises(ValueError):
        modes.save("aircraft", bad)
    assert modes.priority("aircraft") == ("GPS",)


def test_malformed_and_oversized_files(tmp_path):
    assert modes.main(["list"]) == 0
    assert not (tmp_path / "ops_gui").exists()
    assert modes.main(["Walk survey"]) == 0
    assert modes.main(["../../file"]) == 1
    assert modes.active() == "walk-survey"
    modes._path("active").write_text("[]")
    assert modes.active() == "off"
    modes._path("aircraft").write_text(" " * 2050 + '{"tabs":["GPS"]}')
    assert modes.priority("aircraft") == ("Map", "SDR")


def test_cli_avoids_initialisation(monkeypatch):
    import aiov2_ctl as ctl
    monkeypatch.setattr(ctl.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(ctl, "source_repo", lambda: None)
    monkeypatch.setattr(ctl, "apply_configured_resistance", lambda: pytest.fail("hardware initialised"))
    monkeypatch.setattr(sys, "argv", ["aiov2_ctl", "--mode", "Mesh only"])
    with pytest.raises(SystemExit) as exc:
        ctl.main()
    assert exc.value.code == 0
    assert modes.active() == "mesh-only"


def test_tray_follows_cli_selection_and_reports_failure(monkeypatch):
    root = QMenu()
    notify = Mock()
    menu = modes.tray_menu(root, notify)
    modes.select("aircraft")
    menu.aboutToShow.emit()
    assert menu.actions()[0].isChecked()
    menu.actions()[1].trigger()
    assert modes.active() == "mesh-only"
    monkeypatch.setattr(modes, "select", Mock(side_effect=OSError("read-only")))
    menu.actions()[-1].trigger()
    assert menu.actions()[1].isChecked()
    assert "read-only" in notify.call_args.args[0]


def test_settings_edits_persist_and_restore():
    def page():
        widget = QWidget()
        return widget, QVBoxLayout(widget)

    def card(title, layout):
        group = QVBoxLayout()
        layout.addLayout(group)
        return group

    win = Mock()
    panel, sync = modes.editor(win, page, card, QLabel, QPushButton)
    buttons = {b.text(): b for b in panel.findChildren(QPushButton)}
    buttons["Walk survey"].click()
    field = panel.findChild(QLineEdit)
    field.setText("Map, GPS")
    buttons["Save layout"].click()
    assert modes.priority(modes.active()) == ("Map", "GPS")
    assert win.rebuild_tabs.call_count == 2
    buttons["Usual tab order"].click()
    assert modes.active() == "off"
    modes.select("low-power")
    sync()
    assert any("Low power" in label.text() for label in panel.findChildren(QLabel))


def test_window_reorders_without_changing_current_page_or_saved_order(monkeypatch):
    import subprocess
    import threading
    from ops_gui import app, controls, data

    monkeypatch.setattr(controls, "open_device", lambda: None)
    monkeypatch.setattr(controls, "initialise_radio_key", lambda: None)

    monkeypatch.setattr(threading.Thread, "start", lambda self: None)
    monkeypatch.setattr(subprocess, "Popen", Mock(side_effect=FileNotFoundError))
    monkeypatch.setattr(data, "has_ethernet", lambda: False)
    monkeypatch.setattr(data, "fetch_snapshot", Mock(side_effect=AssertionError))
    saved = ["Home", "Everything", "Power", "Settings", "Help"]
    data.save_settings({"tab_order": saved, "guided_tour_seen": True, "theme": "dark"})
    win = app.build_window()
    try:
        settings = win.pages["Settings"]
        assert "Kit modes" in [settings.tabText(i) for i in range(settings.count())]
        win.tabs.setCurrentIndex(win.names.index("Help"))
        before = list(win.names)
        current = win.tabs.currentWidget()
        modes.select("low-power")
        win.rebuild_tabs()
        assert win.names[1] == "Power"
        assert win.tabs.currentWidget() is current
        assert not win.tabs.isMovable()
        assert data.load_settings()["tab_order"] == saved
        modes.save("low-power", ["Everything"], modes.OFF)
        win.rebuild_tabs()
        assert win.names[1] == "Everything"
        assert any("Current layout: Low power • Everything" in label.text()
                   for label in settings.findChildren(QLabel))
        assert any(field.accessibleName() == "Priority tabs" and field.text() == "Everything"
                   for field in settings.findChildren(QLineEdit))
        assert win.tabs.currentWidget() is current
        modes.select("off")
        win.rebuild_tabs()
        assert win.names == before
        assert win.tabs.isMovable()
    finally:
        win.close()
        win.deleteLater()
        from PyQt6.QtCore import QCoreApplication, QEvent
        QCoreApplication.sendPostedEvents(win, QEvent.Type.DeferredDelete)


def test_a_setup_proposal_reads_the_layout_once(monkeypatch):
    modes.save("aircraft", ["Map"], "receiver")
    original = modes._read
    reads = []

    def changing(key):
        value = original(key)
        if key == "aircraft":
            reads.append(key)
            modes.save("aircraft", ["Power"], modes.OFF)
        return value

    monkeypatch.setattr(modes, "_read", changing)
    plan = modes.proposal("aircraft")
    assert reads == ["aircraft"]
    assert plan[1:3] == ("receiver", ("Map",))
    apply = Mock()
    monkeypatch.setattr(modes.kit_setup, "apply", apply)
    assert not modes.execute(plan)[0]
    apply.assert_not_called()


def test_legacy_tabs_and_broken_layout_link_cannot_offer_hardware_setup(tmp_path):
    modes.select("off")
    path = modes._path("aircraft")
    assert modes.setup_choice("aircraft") == "aircraft"
    path.write_text('{"tabs":["Power"]}')
    assert modes.priority("aircraft") == ("Power",)
    assert modes.setup_choice("aircraft") == modes.OFF
    path.unlink()
    path.symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError):
        modes.proposal("aircraft")


def test_editor_does_not_replace_a_newer_tabs_only_choice():
    modes.save("aircraft", ["Map"], "receiver")
    root = QWidget()
    panel, _ = modes.editor(Mock(), lambda: (root, QVBoxLayout(root)),
                            lambda title, layout: layout, QLabel, QPushButton)
    modes.save("aircraft", ["GPS"], modes.OFF)
    panel.findChild(QLineEdit).setText("Power")
    next(b for b in panel.findChildren(QPushButton) if b.text() == "Save layout").click()
    assert modes.priority("aircraft") == ("GPS",)
    assert modes.setup_choice("aircraft") == modes.OFF
    assert any("changed" in label.text() for label in panel.findChildren(QLabel))


def test_editor_follows_cli_and_tray_without_discarding_a_draft(monkeypatch):
    from PyQt6.QtWidgets import QComboBox
    monkeypatch.setattr(modes.kit_setup, "apply", Mock(side_effect=AssertionError("unexpected setup")))
    root = QWidget()
    panel, sync = modes.editor(Mock(), lambda: (root, QVBoxLayout(root)),
                               lambda title, layout: layout, QLabel, QPushButton)
    field = panel.findChild(QLineEdit)
    choice = next(c for c in panel.findChildren(QComboBox) if not c.accessibleName())
    run = next(b for b in panel.findChildren(QPushButton) if b.text().startswith("Apply setup"))
    modes.save("walk-survey", ["GPS"], modes.OFF)
    assert modes.main(["Walk survey"]) == 0
    sync()
    assert choice.currentData() == "walk-survey"
    assert field.text() == "GPS" and not run.isEnabled()
    modes.save("walk-survey", ["Power", "Map"], "gps")
    sync()
    assert field.text() == "Power, Map" and run.isEnabled()
    field.setText("GPS, Home")
    parent = QMenu()
    menu = modes.tray_menu(parent, Mock())
    menu.actions()[0].trigger()
    sync()
    assert modes.active() == "aircraft"
    assert choice.currentData() == "walk-survey" and field.text() == "GPS, Home"
    assert any("Current layout: Aircraft" in label.text() for label in panel.findChildren(QLabel))
    modes.kit_setup.apply.assert_not_called()
    panel.close()


def test_duplicate_setup_cannot_override_off():
    modes.select("off")
    modes._path("aircraft").write_text('{"tabs":["Map"],"setup":"off","setup":"receiver"}')
    assert modes.setup_choice("aircraft") == modes.OFF
    with pytest.raises(ValueError):
        modes.proposal("aircraft")


def test_pipe_does_not_block_layout_refresh():
    import os
    import subprocess
    modes.select("off")
    os.mkfifo(modes._path("aircraft"))
    # Run separately so a regression cannot block the test runner on a FIFO.
    result = subprocess.run([sys.executable, "-c",
                             "from ops_gui import kit_modes as m; print(m.setup_choice('aircraft'))"],
                            capture_output=True, text=True, timeout=5, check=True)
    assert result.stdout.strip() == modes.OFF


@pytest.mark.parametrize("target", ["Low power", "Usual tab order"])
def test_settings_layout_buttons_keep_unsaved_edits(target, monkeypatch):
    from PyQt6.QtWidgets import QComboBox

    monkeypatch.setattr(modes.kit_setup, "apply", Mock(side_effect=AssertionError("unexpected setup")))
    modes.select("walk-survey")
    root = QWidget()
    panel, sync = modes.editor(Mock(), lambda: (root, QVBoxLayout(root)),
                               lambda title, layout: layout, QLabel, QPushButton)
    buttons = {b.text(): b for b in panel.findChildren(QPushButton)}
    field = panel.findChild(QLineEdit)
    choice = next(c for c in panel.findChildren(QComboBox) if not c.accessibleName())
    setup = next(c for c in panel.findChildren(QComboBox) if c.accessibleName())
    field.setText("Map, GPS")
    setup.setCurrentIndex(setup.findData(modes.OFF))
    buttons[target].click()
    sync()
    active = "low-power" if target == "Low power" else modes.OFF
    assert modes.active() == active
    assert choice.currentData() == "walk-survey"
    assert field.text() == "Map, GPS" and setup.currentData() == modes.OFF
    buttons["Save layout"].click()
    assert modes.priority("walk-survey") == ("Map", "GPS")
    assert modes.setup_choice("walk-survey") == modes.OFF
    assert modes.active() == active
    modes.kit_setup.apply.assert_not_called()
    panel.close()


@pytest.mark.parametrize("keep", [True, False])
def test_conflict_preserves_draft_until_explicit_review(keep, monkeypatch):
    from PyQt6.QtWidgets import QComboBox

    monkeypatch.setattr(modes, "request_setup", Mock(side_effect=AssertionError("unexpected setup")))
    modes.save("aircraft", ["Map"], "receiver")
    root = QWidget()
    panel, sync = modes.editor(Mock(), lambda: (root, QVBoxLayout(root)),
                               lambda title, layout: layout, QLabel, QPushButton)
    controls = {b.text(): b for b in panel.findChildren(QPushButton)}
    field = panel.findChild(QLineEdit)
    setup = next(c for c in panel.findChildren(QComboBox) if c.accessibleName())
    field.setText("Power, Home")
    modes.save("aircraft", ["GPS"], modes.OFF)
    sync()
    controls["Save layout"].click()
    assert field.text() == "Power, Home" and setup.currentData() == "receiver"
    assert any("GPS" in lab.text() and "Tabs only" in lab.text() for lab in panel.findChildren(QLabel))
    assert not controls["Save layout"].isEnabled()
    assert not controls["Apply setup and layout…"].isEnabled()
    assert modes.priority("aircraft") == ("GPS",)
    assert modes.setup_choice("aircraft") == modes.OFF
    if keep:
        modes.save("aircraft", ["Files"], modes.OFF)
        controls["Keep draft"].click()
        assert not controls["Save layout"].isEnabled()
        assert any("Latest tabs: Files" in lab.text() for lab in panel.findChildren(QLabel))
        controls["Keep draft"].click()
        assert modes.priority("aircraft") == ("Files",)
        assert modes.setup_choice("aircraft") == modes.OFF
        controls["Save layout"].click()
        assert modes.priority("aircraft") == ("Power", "Home")
        assert modes.setup_choice("aircraft") == "receiver"
    else:
        controls["Discard draft and reload"].click()
        assert field.text() == "GPS" and setup.currentData() == modes.OFF
        assert not controls["Apply setup and layout…"].isEnabled()
    assert controls["Save layout"].isEnabled()
    assert controls["Keep draft"].isHidden()
    panel.close()


@pytest.mark.parametrize("draft", ["tabs", "setup", "both"])
@pytest.mark.parametrize("answer", [False, None, True])
def test_editor_dropdown_asks_before_discarding_a_draft(monkeypatch, draft, answer):
    from PyQt6.QtWidgets import QComboBox
    from ops_gui import dialogs

    modes.save("aircraft", ["Map"], "receiver")
    modes.select("aircraft")
    root = QWidget()
    panel, sync = modes.editor(Mock(), lambda: (root, QVBoxLayout(root)),
                               lambda title, layout: layout, QLabel, QPushButton)
    choice, setup = (next(c for c in panel.findChildren(QComboBox) if bool(c.accessibleName()) == named)
                     for named in (False, True))
    field = panel.findChild(QLineEdit)
    if draft != "setup":
        field.setText("Files, GPS")
    if draft != "tabs":
        setup.setCurrentIndex(setup.findData(modes.OFF))
    before = field.text(), setup.currentData()
    confirm = Mock(return_value=answer)
    monkeypatch.setattr(dialogs, "confirm", confirm)
    monkeypatch.setattr(modes, "request_setup", Mock(side_effect=AssertionError("unexpected setup")))
    choice.setCurrentIndex(choice.findData("mesh-only"))
    confirm.assert_called_once()
    assert confirm.call_args.kwargs["default"] == "no"
    assert modes.active() == "aircraft"
    assert modes.priority("aircraft") == ("Map",)
    assert modes.setup_choice("aircraft") == "receiver"
    if answer is True:
        assert choice.currentData() == "mesh-only"
        assert (field.text(), setup.currentData()) == ("LoRa, Power", "mesh")
        choice.setCurrentIndex(choice.findData("aircraft"))
        confirm.assert_called_once()
        assert (field.text(), setup.currentData()) == ("Map", "receiver")
    else:
        sync()
        assert choice.currentData() == "aircraft"
        assert (field.text(), setup.currentData()) == before
        next(b for b in panel.findChildren(QPushButton) if b.text() == "Save layout").click()
        assert (", ".join(modes.priority("aircraft")), modes.setup_choice("aircraft")) == before
    panel.close()


def test_two_editors_cannot_both_publish_against_the_same_layout(monkeypatch):
    modes.save("aircraft", ["Map"], modes.OFF)

    def editor(draft):
        root = QWidget()
        panel, _ = modes.editor(Mock(), lambda: (root, QVBoxLayout(root)),
                                lambda title, layout: layout, QLabel, QPushButton)
        panel.findChild(QLineEdit).setText(draft)
        buttons = {b.text(): b for b in panel.findChildren(QPushButton)}
        return panel, buttons

    left, first = editor("GPS")
    right, second = editor("Files")
    publish = modes.atomic_write_text

    def interleaved(*args, **kwargs):
        # First editor has checked the old layout but not published it yet.
        monkeypatch.setattr(modes, "atomic_write_text", publish)
        second["Save layout"].click()
        publish(*args, **kwargs)

    monkeypatch.setattr(modes, "atomic_write_text", interleaved)
    try:
        first["Save layout"].click()
        assert modes.priority("aircraft") == ("GPS",)
        assert right.findChild(QLineEdit).text() == "Files"
        assert any("try again" in label.text() for label in right.findChildren(QLabel))
        second["Save layout"].click()
        assert not second["Keep draft"].isHidden()
        assert modes.priority("aircraft") == ("GPS",)
        second["Keep draft"].click()
        second["Save layout"].click()
        assert modes.priority("aircraft") == ("Files",)
    finally:
        left.close()
        right.close()


def test_tray_and_cli_cannot_both_claim_an_interleaved_selection(monkeypatch):
    root = QMenu()
    notify = Mock()
    menu = modes.tray_menu(root, notify)
    publish = modes.atomic_write_text
    result = []

    def interleaved(path, *args, **kwargs):
        monkeypatch.setattr(modes, "atomic_write_text", publish)
        result.append(modes.main(["low-power"]))
        publish(path, *args, **kwargs)

    monkeypatch.setattr(modes, "atomic_write_text", interleaved)
    menu.actions()[0].trigger()
    assert result == [1]
    assert modes.active() == "aircraft" and menu.actions()[0].isChecked()
    assert modes.main(["low-power"]) == 0
    menu.aboutToShow.emit()
    assert modes.active() == "low-power" and menu.actions()[3].isChecked()


def test_setup_publication_does_not_overwrite_a_cli_change(monkeypatch):
    modes.select("aircraft")
    plan = modes.proposal("walk-survey")
    monkeypatch.setattr(modes.kit_setup, "apply", Mock())
    original = modes._read
    reads = 0
    results = []

    def interleaved(key):
        nonlocal reads
        value = original(key)
        if key == "active":
            reads += 1
            if reads == 2:
                results.append(modes.main(["low-power"]))
        return value

    monkeypatch.setattr(modes, "_read", interleaved)
    ok, _ = modes.execute(plan)
    assert results == [1]
    assert ok and modes.active() == "walk-survey"


def test_cli_change_while_setup_is_running_wins(monkeypatch):
    modes.select("aircraft")
    plan = modes.proposal("walk-survey")

    def change_selection(_):
        assert modes.main(["low-power"]) == 0

    monkeypatch.setattr(modes.kit_setup, "apply", change_selection)
    ok, message = modes.execute(plan)
    assert not ok and "changed during setup" in message
    assert modes.active() == "low-power"
