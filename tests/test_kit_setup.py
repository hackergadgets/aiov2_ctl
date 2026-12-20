"""Only synthetic board state, mocked commands and temporary advisory locks."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_gui import dialogs, kit_modes as modes, kit_setup as setup


@pytest.fixture
def kit(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(setup.handoff, "_owner", None)
    monkeypatch.setattr(setup.handoff, "radio_directory", lambda: str(tmp_path))
    monkeypatch.setattr(setup.txguard, "RADIO_SILENCE_PATH", str(tmp_path / "silence.json"))
    snap = dict(board_profile="v2", kit_mode_silence_lock=True, rails=dict(SDR="off", LORA="off", GPS="off"),
                battery_guard=dict(reading=True, warning="ok", under_floor=False),
                firmware_power=dict(undervoltage_now=False))
    model = SimpleNamespace(snap=snap, service="inactive", writes=[], processes="init", fail=False)
    read = Mock(return_value=SimpleNamespace(status=snap, error=""))
    monkeypatch.setattr(setup.data, "fetch_snapshot", read)

    def run(args, **kw):
        assert not kw.get("shell") and kw["timeout"] > 0
        out = ""
        if args[0] == "ps":
            out = model.processes
        elif args[0] == "systemctl":
            substate = getattr(model, "substate", "running" if model.service == "active" else "dead")
            out = f"LoadState=loaded\nActiveState={model.service}\nSubState={substate}"
        elif args == ["aiov2_ctl", "--power-profile", "status"]:
            out = "Profile: battery"
        else:
            model.writes.append(args)
            if args[0] == "aiov2_ctl" and not model.fail:
                snap["rails"][args[1]] = "on"
                if args[1] == "LORA":
                    model.service = "active"
            if args[:4] == ["sudo", "-n", "systemctl", "start"]:
                model.service = "active"
        return SimpleNamespace(returncode=0, stdout=out)

    monkeypatch.setattr(setup.subprocess, "run", run)
    return model


@pytest.mark.parametrize("key,writes", [
    ("aircraft", [["aiov2_ctl", "SDR", "on"], ["sudo", "-n", "systemctl", "start", "readsb.service"]]),
    ("mesh-only", [["aiov2_ctl", "LORA", "on"]]),
    ("walk-survey", [["aiov2_ctl", "GPS", "on"]]),
    ("low-power", [["sudo", "-n", "aiov2_ctl", "--power-profile", "battery"]]),
])
def test_confirmed_commands_only(kit, key, writes, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert modes.main([key, "--apply"]) == 1
    assert not kit.writes and modes.active() == "off"
    monkeypatch.setattr("builtins.input", lambda _: "APPLY")
    assert modes.main([key, "--apply"]) == 0
    assert kit.writes == writes and modes.active() == key
    setup.data.fetch_snapshot.assert_called_with(max_age=0)
    assert modes.main(["off"]) == 0 and kit.writes == writes


@pytest.mark.parametrize("problem", ["board", "unknown", "power", "low", "voltage", "service", "busy", "lock"])
def test_refuse_before_any_writes(kit, problem):
    lock = setup.meshcore_engine.RadioLock(setup.sensors433._lock_path())
    if problem == "board":
        kit.snap["board_profile"] = None
    elif problem == "unknown":
        kit.snap["rails"]["SDR"] = "unknown"
    elif problem == "power":
        kit.snap["battery_guard"] = None
    elif problem == "low":
        kit.snap["battery_guard"]["warning"] = "low"
    elif problem == "voltage":
        kit.snap["firmware_power"]["undervoltage_now"] = True
    elif problem == "service":
        kit.service = "activating"
    elif problem == "busy":
        kit.processes = "rtl_sdr"
    elif problem == "lock":
        assert lock.take()
    try:
        assert not modes.execute(modes.proposal("aircraft"))[0]
        assert not kit.writes and modes.active() == "off"
    finally:
        lock.drop()


def test_no_retry_or_service_if_readback_fails(kit):
    kit.fail = True
    assert not modes.execute(modes.proposal("aircraft"))[0]
    assert kit.writes == [["aiov2_ctl", "SDR", "on"]]
    assert modes.active() == "off"


def test_running_services_are_left_alone(kit):
    kit.service = "active"
    kit.snap["rails"]["SDR"] = "on"
    assert modes.execute(modes.proposal("aircraft"))[0]
    assert not kit.writes


def test_mesh_refuses_silence_and_old_controller(kit, tmp_path):
    marker = tmp_path / "silence.json"
    marker.write_text("damaged")
    plan = modes.proposal("mesh-only")
    assert not modes.execute(plan)[0]
    marker.unlink()
    kit.snap.pop("kit_mode_silence_lock")
    assert not modes.execute(plan)[0]
    assert not kit.writes


def test_controller_and_mesh_share_first_use_lock(kit, monkeypatch, tmp_path):
    import aiov2_ctl as controller
    monkeypatch.setattr(controller.os, "geteuid", lambda: 0)
    monkeypatch.setattr(controller, "RADIO_SILENCE_PATH", str(tmp_path / "silence.json"))
    monkeypatch.setattr(controller, "radio_silence_snapshot", Mock(side_effect=AssertionError))
    with setup._reserve("LORA"):
        assert controller.radio_silence_command(["on", "--json"]) == 1
    controller.radio_silence_snapshot.assert_not_called()


def test_changed_or_invalid_setup_never_executes(kit):
    plan = modes.proposal("aircraft")
    modes.save("aircraft", ["Map"], "receiver")
    assert not modes.execute(plan)[0] and not kit.writes
    assert modes.execute(modes.proposal("aircraft"))[0]
    assert kit.writes == [["aiov2_ctl", "SDR", "on"]]
    for value in ("mesh", "sudo x", "off"):
        modes._path("aircraft").write_text('{"tabs":["Map"],"setup":"' + value + '"}')
        with pytest.raises(ValueError):
            modes.proposal("aircraft")


def test_tray_asks_before_setup(kit, monkeypatch):
    from PyQt6.QtWidgets import QMenu
    root = QMenu()
    notify = Mock()
    menu = modes.tray_menu(root, notify)
    confirm = Mock(return_value=False)
    monkeypatch.setattr(dialogs, "confirm", confirm)
    submenu = next(a.menu() for a in menu.actions() if a.menu())
    modes.save("aircraft", ["Map"], modes.OFF)
    menu.aboutToShow.emit()
    assert not submenu.actions()[0].isEnabled()
    assert submenu.actions()[1].isEnabled()
    modes.save("aircraft", ["Map"], "receiver")
    menu.aboutToShow.emit()
    assert submenu.actions()[0].isEnabled()
    submenu.actions()[1].trigger()
    assert "may transmit" in confirm.call_args.args[1]
    assert confirm.call_args.kwargs["default"] == "no"
    assert not kit.writes and modes.active() == "off"


def test_editor_uses_saved_receiver_only_choice(kit, monkeypatch):
    from PyQt6.QtWidgets import QComboBox, QLabel, QPushButton, QVBoxLayout, QWidget
    import threading

    def page():
        panel = QWidget()
        return panel, QVBoxLayout(panel)

    def card(_name, layout):
        inner = QVBoxLayout()
        layout.addLayout(inner)
        return inner

    win = SimpleNamespace(res_held={}, rebuild_tabs=Mock())
    panel, _ = modes.editor(win, page, card, QLabel, QPushButton)
    buttons = {b.text(): b for b in panel.findChildren(QPushButton)}
    action = next(w for w in panel.findChildren(QComboBox) if w.accessibleName() == "Optional hardware setup")
    action.setCurrentIndex(action.findData("receiver"))
    confirm = Mock(return_value=True)
    monkeypatch.setattr(dialogs, "confirm", confirm)
    apply = buttons["Apply setup and layout…"]
    action.setCurrentIndex(action.findData(modes.OFF))
    assert not apply.isEnabled()
    apply.click()
    confirm.assert_not_called()
    action.setCurrentIndex(action.findData("receiver"))
    assert apply.isEnabled()
    apply.click()
    confirm.assert_not_called()  # unsaved choice
    buttons["Save layout"].click()
    win.res_held["sdr"] = "Radio"
    apply.click()
    confirm.assert_not_called()
    win.res_held.clear()
    monkeypatch.setattr(threading.Thread, "start", lambda self: self.run())
    apply.click()
    assert "rail only" in confirm.call_args.args[1]
    assert kit.writes == [["aiov2_ctl", "SDR", "on"]]
    assert modes.active() == "aircraft"
    assert panel._setup_job is None


def test_release_on_failed_service_start(kit, monkeypatch):
    run = setup._run

    def fail(args, **kw):
        if args[0] == "sudo":
            raise setup.Refused("Cannot start service")
        return run(args, **kw)

    monkeypatch.setattr(setup, "_run", fail)
    ok, note = modes.execute(modes.proposal("aircraft"))
    assert not ok and "Check Power" in note and modes.active() == "off"
    assert kit.writes == [["aiov2_ctl", "SDR", "on"]]
    with setup._reserve("SDR"):
        pass


@pytest.mark.parametrize("substate", ["exited", "failed", "running\nActiveState=failed"])
def test_active_without_a_running_daemon_is_not_ready(kit, substate):
    kit.service, kit.substate = "active", substate
    kit.snap["rails"]["SDR"] = "on"
    ok, _ = modes.execute(modes.proposal("aircraft"))
    assert not ok and not kit.writes and modes.active() == "off"


def test_changed_layout_during_selection_is_not_success(kit, monkeypatch):
    original = modes.atomic_write_text

    def changed(path, text, **kwargs):
        original(path, text, **kwargs)
        if path == modes._path("active"):
            # Simulate an external editor which ignores the publication lock.
            modes._path("walk-survey").write_text('{"tabs":["Map"],"setup":"off"}')

    monkeypatch.setattr(modes, "atomic_write_text", changed)
    ok, note = modes.execute(modes.proposal("walk-survey"))
    assert not ok and "layout" in note.lower()
    assert kit.writes == [["aiov2_ctl", "GPS", "on"]]


def test_lost_selection_and_save_are_not_reported_as_success(kit, monkeypatch):
    monkeypatch.setattr(modes, "atomic_write_text", Mock())
    assert modes.main(["off"]) == 1
    with pytest.raises(OSError):
        modes.save("aircraft", ["Map", "SDR"], "aircraft")
    assert not modes.execute(modes.proposal("walk-survey"))[0]
    assert kit.writes == [["aiov2_ctl", "GPS", "on"]]


@pytest.mark.parametrize("entry", ["tray", "settings"])
@pytest.mark.parametrize("key", modes.MODES)
def test_confirmed_graphical_setup_matches_cli(kit, monkeypatch, key, entry):
    import threading
    from PyQt6.QtWidgets import QComboBox, QLabel, QMenu, QPushButton, QVBoxLayout, QWidget

    monkeypatch.setattr(threading.Thread, "start", lambda self: self.run())
    confirm = Mock(return_value=True)
    monkeypatch.setattr(dialogs, "confirm", confirm)
    if entry == "tray":
        root = QMenu()
        menu = modes.tray_menu(root, Mock())
        submenu = next(a.menu() for a in menu.actions() if a.menu())
        next(a for a in submenu.actions() if a.text() == modes.MODES[key][0]).trigger()
    else:
        root = QWidget()
        panel, _ = modes.editor(SimpleNamespace(res_held={}, rebuild_tabs=Mock()),
                                lambda: (root, QVBoxLayout(root)), lambda title, layout: layout, QLabel, QPushButton)
        choice = next(c for c in panel.findChildren(QComboBox) if not c.accessibleName())
        choice.setCurrentIndex(choice.findData(key))
        next(b for b in panel.findChildren(QPushButton) if b.text().startswith("Apply setup")).click()
    confirm.assert_called_once()
    assert confirm.call_args.kwargs["default"] == "no"
    assert modes.active() == key
    assert kit.writes
    writes = list(kit.writes)
    kit.writes.clear()
    kit.service = "inactive"
    kit.snap["rails"] = dict(SDR="off", LORA="off", GPS="off")
    modes.select(modes.OFF)
    monkeypatch.setattr("builtins.input", lambda _: "APPLY")
    assert modes.main([key, "--apply"]) == 0
    assert kit.writes == writes
    root.close()
