"""What works on my kit: the rules, the page, and the marks that say what has been seen working."""
import subprocess
import threading
import types

import pytest
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

from ops_agent import proven
from ops_gui import decoders_panel, kit_works as kw, kit_works_page as page, tool_index
from tests.test_squelch_view import press, settle, win  # noqa: F401 (win is a fixture)

SPECS = decoders_panel.DECODERS + decoders_panel.EXTRAS
FEATURES = {item.feature for item in kw.ITEMS if item.feature} | set(decoders_panel.SETUP_FEATURES.values())


def facts(**changed):
    """A kit with everything on it."""
    held = {"report": {"features": [{"key": key, "title": key.title(), "installed": True, "usable": True} for key in FEATURES]},
            "parts": dict.fromkeys(kw.PARTS, True), "rails": dict.fromkeys(("GPS", "LORA", "SDR", "USB"), "on"),
            "flags": dict.fromkeys(kw.FLAGS, True), "programs": {name for item in kw.ITEMS for name in item.programs},
            "decoders": {spec.key: (True, "") for spec in SPECS}, "speech": (True, True), "chat": "", "failed": {}, "codename": "trixie"}
    return {**held, **changed}


def without(*keys):
    report = facts()["report"]
    return {"features": [dict(row, installed=row["key"] not in keys, usable=row["key"] not in keys) for row in report["features"]]}


def found(**changed):
    return {row.key: row for row in kw.judge(facts(**changed))}


# ---- the table

def test_every_decoder_and_every_line_of_the_page_has_an_entry():
    for key in [spec.key for spec in SPECS] + [item.key for item in kw.ITEMS]:
        assert proven.TABLE[key].state in proven.WORDS and proven.TABLE[key].note.endswith(".")
    assert not set(proven.SAME_AS) & set(proven.TABLE) and set(proven.SAME_AS.values()) <= set(proven.TABLE)


def test_nothing_is_called_proven_that_was_not_seen():
    assert {key for key, entry in proven.TABLE.items() if entry.state == proven.PROVEN} == {
        "flipper", "marauder", "iphone", "webaccess", "antenna_ab", "adsb",
        "rails", "kit_test", "install", "wifi_scan", "bt_scan", "gps", "mesh", "sdr", "fm", "record", "dab_scan", "media",
        "together", "squelch"}


def test_the_tool_index_carries_the_mark():
    rows = {row["key"]: row for row in tool_index.rows()}
    assert rows["sdr"]["mark"] == "Proven in use" and rows["aprs"]["mark"] == rows["sat"]["mark"] == "Bench tested"
    assert rows["settings"]["mark"] == rows["no-jammer"]["mark"] == ""
    assert all(row["mark"] for row in rows.values() if row["tab"] == "Decoders" and row["group"] == "inside")
    assert rows["kit-works"]["tab"] == "Help"


# ---- the rules

def test_a_full_kit_is_ready_or_only_bench_tested():
    rows = found()
    assert {row.state for row in rows.values()} == {kw.READY, kw.BENCH} and not [row for row in rows.values() if row.action]
    assert rows["gps"].state == rows["squelch"].state == kw.READY and rows["ais"].state == rows["dab"].state == kw.BENCH
    assert rows["ais"].reason.startswith("Not proven yet: ") and rows["gps"].reason.startswith("Seen on a uConsole: ")
    areas = [row.area for row in kw.judge(facts())]
    assert areas == sorted(areas, key=kw.AREAS.index) and set(areas) == set(kw.AREAS)


def test_without_the_board_the_rail_features_name_it():
    parts = dict.fromkeys(kw.PARTS, False) | {"wifi": True, "bluetooth": True}
    rows = found(parts=parts, report=without(*FEATURES))
    for key in ("rails", "gps", "mesh", "lorawan"):
        assert rows[key].state == kw.PART and rows[key].reason == "Needs the AIO v2 board."
    for key in ("sdr", "fm", "adsb", "dab"):
        assert rows[key].state == kw.PART and "RTL-SDR dongle" in rows[key].reason
    assert "AIO v2 board" in rows["drones"].reason and rows["drones"].state == kw.PART
    assert rows["wifi_scan"].state == rows["bt_scan"].state == kw.READY
    dongle = found(parts=dict(parts, sdr=True))
    assert dongle["sdr"].state == kw.READY and dongle["gps"].state == kw.PART


def test_a_card_that_is_only_switched_off_is_not_called_missing():
    parts = dict(facts()["parts"], card=False)
    assert found(parts=parts, rails={"USB": "off"})["drones"].state == kw.SETUP
    assert "USB rail is off" in found(parts=parts, rails={"USB": "off"})["drones"].reason
    assert found(parts=parts)["drones"].state == kw.PART
    assert found(rails={"LORA": "off"})["mesh"].reason.endswith("Its LoRa rail is off now.")


def test_what_is_not_set_up_says_what_and_where():
    rows = found(report=without("gps", "adsb"), decoders={**facts()["decoders"], "adsb": (False, "Not installed: readsb"),
                 "ais": (False, "Not installed: AIS-catcher"), "tetra": (False, "Not installed: tetra-rx")}, programs=set(),
                 flags={}, speech=(False, True), chat="No model file was found.")
    assert rows["gps"][3:] == (kw.SETUP, "Not installed. Add Gps.", ("feature", "gps"))
    assert rows["adsb"].action == ("feature", "adsb") and rows["ais"].action == ("decoder", "ais")
    assert rows["tetra"].action is None and "by hand" in rows["tetra"].reason
    assert rows["kismet"].action == ("extras", "") and rows["occupancy"].action == ("settings", "")
    assert rows["squelch"].action == ("speech", "") and rows["local_ai"].action == ("feature", "localai")
    assert all(row.state == kw.SETUP for row in rows.values() if row.action)


@pytest.mark.parametrize("codename, action", [("bookworm", "extras"), ("trixie", "feature"), ("kali-rolling", "feature")])
def test_debian_12_is_sent_to_the_extras_for_what_it_has_no_package_of(codename, action):
    rows = found(report=without("adsb"), codename=codename, decoders={**facts()["decoders"], "adsb": (False, "Not installed: readsb")})
    assert rows["adsb"].action[0] == action


def test_what_cannot_be_read_is_not_guessed():
    rows = found(report=None)
    assert rows["gps"].state == kw.UNKNOWN and rows["gps"].action is None and rows["wifi_scan"].state == kw.READY
    assert found(parts=dict(facts()["parts"], marauder=None))["marauder"].state == kw.UNKNOWN
    assert found(report={"features": []})["gps"].state == kw.UNKNOWN


def test_a_part_that_failed_the_kit_test_is_not_called_ready():
    row = found(failed={"gps": "2026-12-24 09:00: nothing heard"})["gps"]
    assert row.state == kw.SETUP and "nothing heard" in row.reason


def test_the_parts_are_read_from_the_kernels_own_files(tmp_path):
    def usb(name, vendor, product):
        folder = tmp_path / "bus/usb/devices" / name
        folder.mkdir(parents=True)
        (folder / "idVendor").write_text(vendor + "\n")
        (folder / "idProduct").write_text(product + "\n")
    bare = kw.parts_here(root=tmp_path, exists=lambda path: False)
    assert not any(value for key, value in bare.items() if key != "modem")
    usb("1-1", "0bda", "2838")
    (tmp_path / "class/net/wlan0/wireless").mkdir(parents=True)
    dongle = kw.parts_here(root=tmp_path, exists=lambda path: False)
    assert dongle["sdr"] and dongle["wifi"] and not dongle["board"] and not dongle["card"]
    usb("1-2", *kw.CARD_ID)
    assert kw.parts_here(root=tmp_path, exists=lambda path: False)["board"]


def test_looking_runs_only_the_list_of_features_and_never_a_rail(monkeypatch):
    """Nothing gather() starts may switch a rail or reach the network."""
    from ops_gui import data
    ran = []

    def run(argv, *_args, **_kwargs):
        ran.append(list(argv))
        return types.SimpleNamespace(returncode=3, stdout="", stderr="")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(kw.read_report, "__defaults__", (run,))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("a program was started"))
    monkeypatch.setattr(data, "set_rail", lambda *a: pytest.fail("a rail was switched"))
    monkeypatch.setattr("socket.socket.connect", lambda *a: pytest.fail("the network was used"))
    assert kw.judge(kw.gather())
    assert ran[0] == ["aiov2_ctl", "--features", "--json"]
    assert all("find_spec('llama_cpp')" in argv[-1] for argv in ran[1:])


def test_the_command_prints_the_same_lines():
    said = []
    assert kw.command([], said.append, lambda flags: facts(flags=flags)) == 0
    assert "GPS position" in said[0] and all(area in said[0] for area in kw.AREAS)
    assert kw.command(["now"], said.append) == 2


# ---- the page

@pytest.fixture
def opened(win):  # noqa: F811
    made = []

    def go(**changed):
        made.append(page.open(win, lambda **_asked: facts(**changed)))
        assert settle(lambda: made[-1].stops)
        return made[-1]
    yield go
    for sheet in made:
        try:
            sheet.reject()
        except RuntimeError:
            pass
    QApplication.processEvents()


def test_it_says_checking_until_the_look_is_done(win):  # noqa: F811
    gate, where = threading.Event(), []

    def look(**asked):
        where.append((threading.current_thread() is threading.main_thread(), set(asked)))
        gate.wait(5)
        return facts()
    sheet = page.open(win, look)
    QApplication.processEvents()
    assert sheet.said.text() == page.CHECKING and not sheet.keys[0].isEnabled() and QApplication.focusWidget() is sheet.keys[-1]
    gate.set()
    assert settle(lambda: sheet.stops) and sheet.said.text() == kw.summary(kw.judge(facts())) and sheet.keys[0].isEnabled()
    assert where == [(False, {"rails", "flags", "marauder"})]
    sheet.reject()
    assert win.sheet is None


def test_a_look_that_breaks_says_so(win):  # noqa: F811
    sheet = page.open(win, lambda **_asked: 1 / 0)
    assert settle(lambda: "did not finish" in sheet.said.text()) and sheet.keys[0].isEnabled()
    sheet.reject()


@pytest.mark.parametrize("height", [720, 480])
def test_every_line_and_key_is_reached_and_scrolls_into_sight(win, opened, height):  # noqa: F811
    win.resize(1280, height)
    QApplication.processEvents()
    sheet = opened(report=without("gps", "sdr"), flags={})
    QApplication.processEvents()
    assert sheet.height() < height and sheet.width() < 1280 and any(isinstance(stop, QPushButton) for stop in sheet.stops)
    for _ in range(len(sheet.stops)):
        press(win, Qt.Key.Key_Up)
    assert QApplication.focusWidget() is sheet.stops[0]
    for at, line in enumerate(sheet.lines):
        assert QApplication.focusWidget() is sheet.stops[at]
        QApplication.processEvents()
        inside = QRect(line.mapTo(sheet.scroll.viewport(), QPoint(0, 0)), line.size())
        assert sheet.scroll.viewport().rect().contains(inside)
        for label in line.findChildren(QLabel):
            assert label.height() >= label.heightForWidth(label.width())
        press(win, Qt.Key.Key_Down)
    assert QApplication.focusWidget() is sheet.keys[-1]
    press(win, Qt.Key.Key_Left)
    assert QApplication.focusWidget() is sheet.keys[0]
    press(win, Qt.Key.Key_Escape)
    assert win.sheet is None


def test_its_keys_open_the_right_places(win, opened, monkeypatch):  # noqa: F811
    from ops_gui import sdr_panel, squelch_view
    went, started = [], []
    monkeypatch.setattr(win, "show_decoder_feature", lambda key: went.append(("feature", key)))
    monkeypatch.setattr(sdr_panel, "open_decoder", lambda _win, key: went.append(("decoder", key)))
    monkeypatch.setattr(squelch_view, "go_to_setup", lambda _win, what: went.append(("speech", what)))
    monkeypatch.setattr(win, "goto_settings", lambda name: went.append(("settings", name)))
    monkeypatch.setattr(page.subprocess, "Popen", lambda argv, **_k: started.append(argv) if "--extras" in argv else None)
    sheet = opened(report=without("gps"))
    next(stop for stop in sheet.stops if isinstance(stop, QPushButton)).click()
    assert went == [("feature", "gps")] and win.sheet is None
    for action in (("decoder", "ais"), ("speech", ""), ("extras", ""), ("settings", "")):
        page.act(win, action)
    assert went[1:] == [("decoder", "ais"), ("speech", squelch_view.SPEECH), ("settings", "Platform")]
    assert started == [["aiov2_ctl", "--extras", "--window"]]


def test_help_and_the_tool_index_open_it(win, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.setattr(page, "open", seen.append)
    next(b for b in win.pages["Help"].findChildren(QPushButton) if b.text() == kw.TITLE).click()
    index = win.pages["Tool index"]
    index.find_tool(kw.TITLE)
    assert index.tools.currentItem().data(Qt.ItemDataRole.UserRole)["key"] == "kit-works" and index.go.isEnabled()
    index.go.click()
    assert seen == [win, win]
    index.find_tool("ads-b")
    assert index.tools.currentItem().text() == "Aircraft  [Proven in use]"
    assert any(proven.MEANING in label.text() for label in index.findChildren(QLabel))


def test_the_kit_tests_results_open_it(win, monkeypatch):  # noqa: F811
    from ops_gui import kit_results
    from PyQt6.QtWidgets import QWidget
    seen, holder = [], QWidget()
    ended = kit_results.Results(holder, [{"key": "speed", "title": "Speed", "state": "pass", "detail": ""}], "", False, True,
                                lambda: None, lambda: None, lambda: seen.append("works"))
    ended.lay_out(500, 400)
    assert ended.works_key.accessibleName() == kw.TITLE and sum(key.width() for key in ended.buttons) + 32 <= 500 - 24
    ended.works_key.click()
    assert seen == ["works"]
    holder.deleteLater()
