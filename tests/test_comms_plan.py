"""The comms plan: its private file, what it accepts, and proof that nothing which leaves the device reads it (#536)."""
import json
import os
import re
import stat
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent import comms_channels, comms_plan as cp, mqtt_bridge, selfcheck
from ops_gui import bandplan, comms_plan_page as page, everything, mqtt_telemetry, recovery_bundle, reports

ROOT = Path(__file__).resolve().parents[1]
CANARY = "Zebedee-Quillfeather"
OPENED = {"watch": None, "hits": []}


def _audit(event, args):
    if OPENED["watch"] and event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
        if OPENED["watch"] in os.fsdecode(args[0]):
            OPENED["hits"].append(os.fsdecode(args[0]))


sys.addaudithook(_audit)


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def secret_plan():
    plan = cp.set_pace(cp.empty(), "primary", {"method": f"Call {CANARY}", "details": "Give up after 10 minutes"})
    plan, _ = cp.put_row(plan, "checkins", {"time": "1830", "who": CANARY, "how": "PMR446 channel 3"})
    plan, _ = cp.put_row(plan, "contacts", {"name": CANARY, "reach": "07700 900123"})
    plan, _ = cp.put_row(plan, "repeaters", {"name": CANARY, "output": "145.725", "input": "145.125"})
    return plan


@pytest.fixture
def stored(tmp_path, monkeypatch):
    """A plan with a name in every section, where the app would keep it."""
    path = str(tmp_path / "config" / "comms" / "plan.json")
    monkeypatch.setattr(cp, "PLAN_PATH", path)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    cp.save(secret_plan(), path)
    OPENED.update(watch=os.path.dirname(path), hits=[])
    yield path
    OPENED.update(watch=None, hits=[])


# ---- the file

def test_the_file_is_created_private_even_with_a_loose_umask(tmp_path):
    path = str(tmp_path / "comms" / "plan.json")
    old = os.umask(0)
    try:
        cp.save(secret_plan(), path)
    finally:
        os.umask(old)
    assert mode(path) == 0o600 and mode(tmp_path / "comms") == 0o700
    assert cp.load(path) == (secret_plan(), "ok", "")
    assert os.listdir(tmp_path / "comms") == ["plan.json"]


@pytest.mark.parametrize("act", ["load", "save"])
def test_a_file_and_folder_that_became_too_open_are_tightened(tmp_path, act):
    path = str(tmp_path / "comms" / "plan.json")
    cp.save(secret_plan(), path)
    os.chmod(path, 0o664)
    os.chmod(tmp_path / "comms", 0o755)
    cp.load(path) if act == "load" else cp.save(secret_plan(), path)
    assert mode(path) == 0o600 and mode(tmp_path / "comms") == 0o700


def test_the_default_place_is_a_folder_of_its_own():
    assert os.path.dirname(cp.PLAN_PATH) == cp.PLAN_DIR
    assert os.path.basename(cp.PLAN_DIR) == "comms"


def test_a_missing_file_is_an_empty_plan_and_writes_nothing(tmp_path):
    assert cp.load(str(tmp_path / "comms" / "plan.json")) == (cp.empty(), "new", "")
    assert os.listdir(tmp_path) == []


def test_a_damaged_file_is_kept_beside_the_next_save(tmp_path):
    path = tmp_path / "comms" / "plan.json"
    cp.save(cp.empty(), str(path))
    path.write_text('{"contacts": [')
    loaded = cp.load(str(path))
    assert loaded.state == "damaged" and "damaged" in loaded.note
    cp.save(secret_plan(), str(path), loaded.state)
    kept = tmp_path / "comms" / "plan.json.damaged-1"
    assert kept.read_text() == '{"contacts": [' and mode(kept) == 0o600
    assert cp.load(str(path)).state == "ok"


def test_unusable_rows_are_counted_not_lost_quietly(tmp_path):
    path = tmp_path / "comms" / "plan.json"
    cp.save(cp.empty(), str(path))
    path.write_text(json.dumps({"version": 1, "contacts": [{"name": "Ann"}, {"callsign": "no name"}, 7]}))
    loaded = cp.load(str(path))
    assert [c["name"] for c in loaded.plan["contacts"]] == ["Ann"]
    assert loaded.state == "damaged" and loaded.note.startswith("2 parts")


def test_a_newer_or_unreadable_file_is_never_replaced(tmp_path):
    path = tmp_path / "comms" / "plan.json"
    cp.save(cp.empty(), str(path))
    path.write_text('{"version": 99}')
    assert cp.load(str(path)).state == "locked"
    with pytest.raises(OSError):
        cp.save(cp.empty(), str(path), "locked")
    assert path.read_text() == '{"version": 99}'
    path.unlink()
    other = tmp_path / "elsewhere.json"
    other.write_text("{}")
    path.symlink_to(other)
    assert cp.load(str(path)).state == "locked"


# ---- what it accepts

@pytest.mark.parametrize("typed,kept", [("18:30", "18:30"), ("1830", "18:30"), ("8.05", "08:05"), ("8", "08:00"),
                                        ("0:00", "00:00")])
def test_times_people_type(typed, kept):
    assert cp.clean_time(typed) == kept


@pytest.mark.parametrize("typed", ["", "24:00", "12:60", "noon", "183", "-1:00", "٣:00"])
def test_times_that_are_not(typed):
    with pytest.raises(ValueError):
        cp.clean_time(typed)


def test_frequencies():
    assert cp.clean_mhz("145.725") == "145.725" and cp.clean_mhz("433.5 MHz") == "433.500"
    assert cp.clean_mhz("27.60125") == "27.60125" and cp.clean_mhz(" ") == ""
    for bad in ("0", "nan", "1e9", "-5", "7000", "145,725"):
        with pytest.raises(ValueError):
            cp.clean_mhz(bad)


def test_errors_name_the_box_and_leave_the_plan_alone():
    plan = secret_plan()
    before = json.dumps(plan)
    with pytest.raises(ValueError, match="^Output MHz:"):
        cp.put_row(plan, "repeaters", {"name": "X", "output": ""})
    with pytest.raises(ValueError, match="^Name:"):
        cp.put_row(plan, "contacts", {"name": "x" * 201})
    changed, _ = cp.put_row(plan, "contacts", {"name": "Bob\nJones\x00"})
    assert changed["contacts"][-1]["name"] == "Bob Jones"
    assert json.dumps(plan) == before


def test_checkins_stay_in_time_order_and_the_next_one_is_found():
    plan = cp.empty()
    assert cp.next_checkin_text(plan, 0) == "No check-in times yet."
    plan, _ = cp.put_row(plan, "checkins", {"time": "20:00", "who": "Ann"})
    plan, where = cp.put_row(plan, "checkins", {"time": "08:00", "how": "CB 14"})
    assert where == 0 and [r["time"] for r in plan["checkins"]] == ["08:00", "20:00"]
    plan, where = cp.put_row(plan, "checkins", {"time": "21:15"}, 0)
    assert where == 1
    assert cp.next_checkin_text(plan, 19 * 60) == "Next check-in: 20:00 with Ann, in 1 h."
    assert cp.next_checkin_text(plan, 20 * 60) == "Next check-in: 20:00 with Ann, now."
    assert cp.next_checkin_text(plan, 22 * 60).endswith("in 22 h.")
    assert len(cp.remove_row(plan, "checkins", 0)["checkins"]) == 1


# ---- it stays here

def test_the_debug_report_neither_opens_nor_holds_it(stored, monkeypatch):
    monkeypatch.setattr(reports, "_run", lambda *a, **k: "test output")
    monkeypatch.setattr(selfcheck, "run_all", lambda: [])
    reports.write_log("the app started", True)
    try:
        cp.put_row(cp.load(stored).plan, "repeaters", {"name": CANARY, "output": CANARY})
    except ValueError as exc:
        reports.save_crash(ValueError, exc, exc.__traceback__)       # even a crash in the editor names no names
    OPENED["hits"].clear()
    text = reports.build_report(["Home", page.TAB])
    assert "Crash reports on disk" in text and "the app started" in text
    assert CANARY not in text and OPENED["hits"] == []


def test_the_recovery_bundle_neither_opens_nor_holds_it(stored, tmp_path, monkeypatch):
    monkeypatch.setattr(selfcheck, "run_all", lambda: [])
    now = 1750000000
    target = tmp_path / ("test" + recovery_bundle.EXTENSION)
    recovery_bundle.write(target, [everything.start_record(now, []), everything.stop_record(now + 3, {})], [])
    with zipfile.ZipFile(target) as archive:
        assert set(archive.namelist()) == set(recovery_bundle.LIMITS)
        assert all(CANARY.encode() not in archive.read(name) for name in archive.namelist())
    assert OPENED["hits"] == []


def test_the_network_report_does_not_hold_it(stored):
    assert CANARY not in reports.net_report_html({"hosts": []})
    assert OPENED["hits"] == []


def test_the_mqtt_bridge_neither_opens_nor_sends_it(stored, monkeypatch):
    opts = dict(mqtt_bridge.DEFAULTS, allow={s: True for s in mqtt_bridge.SOURCES}, position=True, alias_seed="s")
    monkeypatch.setattr(mqtt_telemetry.radio_snapshot, "capture", lambda *a, **k: {})
    # the page is open with the plan loaded, which is the most the bridge could ever find
    held = SimpleNamespace(loaded=cp.load(stored))
    OPENED["hits"].clear()
    win = SimpleNamespace(snap={"power": {"capacity": 87}, "rails": {"GPS": "on"}}, pages={page.TAB: held})
    client = Mock()
    bridge = mqtt_bridge.MqttBridge(opts, client_factory=lambda _: client)
    assert bridge.start()
    batch = list(mqtt_telemetry.readings(win, opts))
    assert batch
    for kind, args in batch:
        getattr(bridge, "publish_" + kind)(*args)
    bridge.stop()
    sent = str(client.publish.call_args_list)
    assert "87" in sent and CANARY not in sent and OPENED["hits"] == []
    assert not any("comms" in source for source in mqtt_bridge.SOURCES)


def test_only_the_page_knows_where_the_plan_is():
    """Anything new that reads the plan has to be added here on purpose."""
    known = {"ops_agent/comms_plan.py", "ops_gui/comms_plan_page.py", "ops_agent/data_sources.py"}
    named = re.compile(r"\bcomms_plan\b(?!_|=)|comms/plan|PLAN_PATH")
    found = {str(p.relative_to(ROOT)) for folder in ("ops_agent", "ops_gui", "aio_controller")
             for p in (ROOT / folder).rglob("*.py") if named.search(p.read_text(encoding="utf-8"))}
    # data.py only has the switch that shows the tab
    assert found - {"ops_gui/data.py"} == known
    assert "import comms_plan" not in (ROOT / "ops_gui/data.py").read_text(encoding="utf-8")


def test_the_page_never_puts_the_plan_where_the_log_could_pick_it_up():
    source = (ROOT / "ops_gui/comms_plan_page.py").read_text(encoding="utf-8").split('"""', 2)[2]
    assert not re.search(r"win\.say|notif|write_log|print\(|clipboard", source)


def test_the_files_tab_and_its_phone_listing_do_not_reach_it():
    source = (ROOT / "ops_agent/files_store.py").read_text(encoding="utf-8")
    assert "'comms'" not in source and '"comms"' not in source


# ---- the channels

def shipped():
    return bandplan.load(bandplan.DEFAULT_PATH)


def test_the_reference_is_in_the_asked_for_order_and_matches_the_band_plan():
    plan = shipped()
    rows = comms_channels.reference(plan)
    assert list(dict.fromkeys(c.group for c in rows)) == ["PMR446", "CB", "Marine", "Amateur", "Air"]
    by_name = {c.name: c for c in rows}
    assert by_name["PMR446 ch 1"].hz == 446_006_250 and sum(c.group == "PMR446" for c in rows) == 16
    assert by_name["Marine channel 16"].hz == 156_800_000
    assert (by_name["Air emergency 121.5 MHz"].hz, by_name["Air emergency 121.5 MHz"].mode) == (121_500_000, "AM")
    assert comms_channels.mhz_text(by_name["CB UK channel 14, calling"].hz) == "27.73125"
    assert comms_channels.mhz_text(by_name["CB CEPT channel 9, emergencies"].hz) == "27.065"
    assert comms_channels.mhz_text(by_name["2 m FM calling"].hz) == "145.500"
    for c in rows:
        if c.group == "Amateur":
            assert any(b["kind"] == "amateur" and b["lo"] <= c.hz <= b["hi"] for b in plan["bands"]), c
        assert c.who and c.detail and c.source and c.name in comms_channels.describe(c)


def test_the_cb_channels_agree_with_the_receivers_own_tables():
    from ops_agent import sdr
    engine = next(v for v in vars(sdr).values() if hasattr(v, "UK_CB_CHANNELS"))
    for name, hz, _ in comms_channels._CB:
        table = engine.UK_CB_CHANNELS if " UK " in name else engine.CEPT_CB_CHANNELS
        number = int(name.split("channel ")[1].split(",")[0])
        row = next(c for c in table if c["channel"] == number)
        assert abs(row["freq_mhz"] * 1e6 - hz) < 1, name


def test_an_edited_band_plan_cannot_lose_the_distress_channels():
    rows = comms_channels.reference({"bands": []}, shipped())
    assert {"Marine", "Air", "PMR446"} <= {c.group for c in rows}


def test_only_hobby_radio_is_called_open_to_listen_to():
    rows = comms_channels.reference(shipped())
    assert {c.group for c in rows if c.open_listening} == {"CB", "Amateur"}
    assert all("can be an offence" in comms_channels.describe(c) for c in rows if not c.open_listening)


# ---- the page

@pytest.fixture
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class Receiver:
    def __init__(self, takes=True):
        self.sdr = SimpleNamespace(pending_freq=None, freq_mhz=98.0, modulation="WFM")
        self.takes, self.calls = takes, []

    def jump_to(self, mhz):
        self.calls.append(mhz)
        if self.takes:
            self.sdr.pending_freq = mhz

    def set_mode(self, wanted):
        self.calls.append(wanted)


def window(receiver, opens=True):
    def open_tab(name, then):
        if opens:
            then()
        return opens
    return SimpleNamespace(pages={"SDR": receiver}, open_tab=open_tab, current_name=lambda: "SDR")


@pytest.fixture
def built(app, stored, monkeypatch):
    monkeypatch.setattr(bandplan, "user_path", lambda: bandplan.DEFAULT_PATH)
    receiver = Receiver()
    widget = page.build(window(receiver))
    widget.resize(1240, 560)
    widget.show()
    app.processEvents()
    yield widget, receiver
    widget.close()
    widget.deleteLater()
    app.processEvents()


def test_the_page_shows_every_section(built):
    widget, _ = built
    assert widget.list.rowCount() == 4 and widget.list.item(0, 1).text() == f"Call {CANARY}"
    assert [widget.list.item(r, 0).text() for r in range(4)] == ["Primary", "Alternate", "Contingency", "Emergency"]
    assert not widget.add_b.isVisible() and widget.edit_b.isVisible()
    for key, _ in page.SECTIONS:
        widget.section_buttons[key].click()
        assert widget.section == key and widget.list.columnCount() == len(page.headers(key))
    assert widget.listen_b.isVisible() and not widget.edit_b.isVisible()
    assert "Next check-in: 18:30" in widget.next.text()


def test_a_contact_is_written_with_the_keyboard_alone(built, stored, app):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    widget, _ = built
    widget.show_section("contacts")
    box = widget.form()
    box.show()
    app.processEvents()
    QTest.keyClick(box.entries["name"], Qt.Key.Key_Return)          # nothing typed yet
    assert box.isVisible() and box.problem.text().startswith("Name:")
    QTest.keyClicks(box.entries["name"], "Ann")
    QTest.keyClick(box.entries["name"], Qt.Key.Key_Return)
    assert not box.isVisible()
    assert [c["name"] for c in cp.load(stored).plan["contacts"]] == [CANARY, "Ann"]
    assert widget.list.currentRow() == 1 and mode(stored) == 0o600


def test_enter_on_a_pace_line_edits_that_line(built, stored, monkeypatch):
    widget, _ = built
    opened = []
    monkeypatch.setattr(widget, "open_form", opened.append)
    widget.list.selectRow(2)
    widget.list.itemActivated.emit(widget.list.item(2, 0))
    assert opened == [2]
    box = widget.form(2)
    box.entries["method"].setText("Mesh, channel 1")
    box.save.click()
    assert cp.load(stored).plan["pace"]["contingency"]["method"] == "Mesh, channel 1"


def test_remove_asks_first(built, stored, monkeypatch):
    widget, _ = built
    widget.show_section("repeaters")
    monkeypatch.setattr("ops_gui.dialogs.confirm", lambda *a, **k: False)
    widget.remove()
    assert len(cp.load(stored).plan["repeaters"]) == 1
    monkeypatch.setattr("ops_gui.dialogs.confirm", lambda *a, **k: True)
    widget.remove()
    assert cp.load(stored).plan["repeaters"] == [] and not widget.listen_b.isEnabled()


def test_choosing_a_channel_only_tunes_the_receiver(built):
    widget, receiver = built
    widget.show_section("channels")
    row = next(i for i, c in enumerate(widget.channels) if c.group == "Air")
    widget.list.selectRow(row)
    assert "can be an offence" in widget.note.text()
    widget.list.itemActivated.emit(widget.list.item(row, 0))
    assert receiver.calls == [121.5, "AM"] and widget.note.text().startswith("Listening to Air emergency")
    receiver.calls.clear()
    widget.show_section("repeaters")
    widget.listen_b.click()
    assert receiver.calls == [145.725, "NFM"]


def test_it_says_so_when_nothing_was_tuned(built):
    widget, receiver = built
    widget.show_section("channels")
    receiver.takes = False
    widget.listen()
    assert "could not tune" in widget.note.text() and len(receiver.calls) == 1


def test_an_unreadable_plan_cannot_be_edited_over(app, tmp_path, monkeypatch):
    monkeypatch.setattr(bandplan, "user_path", lambda: bandplan.DEFAULT_PATH)
    path = tmp_path / "comms" / "plan.json"
    cp.save(cp.empty(), str(path))
    path.write_text('{"version": 99}')
    widget = page.build(window(Receiver()), str(path))
    assert not widget.edit_b.isEnabled() and "newer version" in widget.note.text()
    widget.edit()
    assert path.read_text() == '{"version": 99}'
    widget.deleteLater()


def test_the_tab_is_off_until_asked_for():
    from ops_gui import data, settings_sections
    assert page.TAB not in data.tab_names({}, False)
    assert page.TAB in data.tab_names({}, False, comms_plan=True)
    assert any(key == page.FLAG for key, _, _ in settings_sections.PLATFORM_TOGGLES)


def test_the_real_window_opens_it_from_its_switch(tmp_path, monkeypatch, app):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from ops_gui import app as ops_app, data
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(cp, "PLAN_PATH", str(tmp_path / "comms" / "plan.json"))
    data.save_settings({"theme": "dark", "guided_tour_seen": True, page.FLAG: True})
    win = ops_app.build_window()
    try:
        win.resize(1280, 720)
        win.show()
        win.rebuild_tabs()
        app.processEvents()
        win.goto(win.names.index(page.TAB))
        app.processEvents()
        assert win.pages[page.TAB].list.rowCount() == 4
        shot = os.environ.get("COMMS_SHOT")
        if shot:
            widget = win.pages[page.TAB]
            for name in ("pace", "channels"):
                widget.show_section(name)
                app.processEvents()
                win.grab().save(f"{shot}-{name}.png")
            widget.show_section("repeaters")
            box = widget.form()
            box.show()
            app.processEvents()
            box.grab().save(f"{shot}-form.png")
            box.close()
        # round the page with the arrows only, the way the D-pad does it
        widget = win.pages[page.TAB]
        widget.show_section("pace")
        win.activateWindow()
        widget.pace_b.setFocus()
        app.processEvents()
        assert app.focusWidget() is widget.pace_b
        for _ in range(4):
            win.nav("right")
        assert app.focusWidget() is widget.section_buttons["channels"]
        assert win.nav_press() and widget.section == "channels"       # the A button
        win.nav("down")
        assert app.focusWidget() is widget.list
        win.nav("down")
        assert widget.list.currentRow() == 1
        chosen = []
        widget.listen = lambda: chosen.append(widget.row())
        QTest.keyClick(widget.list, Qt.Key.Key_Return)
        assert chosen == [1]
        widget.list.selectRow(widget.list.rowCount() - 1)
        win.nav("down")
        assert app.focusWidget() is widget.listen_b
        win.set_flag(page.FLAG, False)
        assert page.TAB not in win.names
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()
