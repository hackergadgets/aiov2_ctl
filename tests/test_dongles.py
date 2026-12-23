"""Choosing between the AIO's own receiver and a USB dongle, and keeping each one's settings apart."""
import json
import os
from types import SimpleNamespace

import pytest

from ops_agent import cli_receivers, dongles, ppm, preferences, sdr
from ops_agent import ais, aprs, decoders, hfdl, navtex, sensors433
from ops_agent.dongles import ONBOARD, DongleError, with_device

BOARD = dict(idVendor="0bda", idProduct="2838", manufacturer="HackerGadgets", product="AIO_V2 Ext", serial="25010101")
NESDR = dict(idVendor="0bda", idProduct="2838", manufacturer="Nooelec", product="NESDR SMArt v5", serial="00000001")
HUB = dict(idVendor="05e3", idProduct="0610")
NESDR_KEY = "NESDR SMArt v5:00000001"
LISTED = [(0, "Nooelec, NESDR SMArt v5", "00000001"), (1, "HackerGadgets, AIO_V2 Ext", "25010101")]


@pytest.fixture
def usb(tmp_path, monkeypatch):
    root = tmp_path / "usb"
    root.mkdir()
    monkeypatch.setattr(dongles, "USB_ROOT", str(root))
    monkeypatch.setattr(preferences, "PREFERENCES_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(preferences, "PREFERENCES_PATH", str(tmp_path / "cfg" / "preferences.json"))
    monkeypatch.setattr(ppm, "STORE_PATH", str(tmp_path / "cfg" / "ppm.json"))
    monkeypatch.setattr(dongles, "_library_list", lambda: LISTED)
    monkeypatch.setitem(dongles._cache, "at", None)
    for name in ("RTLSDR_DEVICE", "RTLSDR_PPM"):
        monkeypatch.delenv(name, raising=False)

    def plug(**devices):
        for old in root.iterdir():
            for f in old.iterdir():
                f.unlink()
            old.rmdir()
        for i, fields in enumerate(devices.values()):
            folder = root / f"1-1.{i + 1}"
            folder.mkdir()
            for name, value in fields.items():
                (folder / name).write_text(value + "\n")
        dongles._cache["at"] = None
        return dongles.present()
    return plug


def told(argv, key=None):
    return with_device(argv, key, listing=lambda: LISTED)


def test_receivers_are_known_by_name_with_the_board_first(usb):
    found = usb(hub=HUB, nesdr=NESDR, board=BOARD)
    assert [(r.key, r.name) for r in found] == [(ONBOARD, "AIO on-board receiver"), (NESDR_KEY, "Nooelec NESDR SMArt v5")]
    assert dongles.active_key() == ONBOARD
    usb(nesdr=NESDR)
    assert dongles.active_key() == NESDR_KEY


def test_with_one_receiver_every_command_is_left_alone(usb):
    usb(board=BOARD)
    for argv in (["rtl_fm", "-M", "usb", "-"], ["AIS-catcher", "-d:0", "-o", "1"], ["satdump", "live", "x"],
                 ["welle-cli", "-c", "10B"]):
        assert told(argv) == argv
    usb()
    assert told(["rtl_fm", "-"]) == ["rtl_fm", "-"]


def test_a_small_serial_is_never_passed_where_it_would_be_read_as_an_index(usb):
    """The rtl tools read 00000001 as device 1, which here is the board and not the NESDR."""
    usb(nesdr=NESDR, board=BOARD)
    assert told(["rtl_biast", "-d", "0", "-b", "1"], NESDR_KEY) == ["rtl_biast", "-d", "0", "-b", "1"]
    assert told(["rtl_fm", "-"], ONBOARD) == ["rtl_fm", "-d", "25010101", "-"]
    with pytest.raises(DongleError):                    # the list could not be read: refuse, do not guess
        with_device(["rtl_fm", "-"], NESDR_KEY, listing=lambda: [])


def test_every_program_is_told_which_receiver(usb):
    usb(nesdr=NESDR, board=BOARD)
    dongles.save_choice(ONBOARD)
    assert told(sensors433.rtl433_command())[:3] == ["rtl_433", "-d", ":25010101"]
    assert told(ais.ais_catcher_command())[:3] == ["AIS-catcher", "-d", "25010101"]
    assert "-d:0" not in told(ais.ais_catcher_command())
    assert "driver=rtlsdr,serial=25010101" in told(hfdl.dumphfdl_command([10081]))
    assert told(navtex.rtl_fm_command(125516300))[:3] == ["rtl_fm", "-d", "25010101"]
    fm = told(aprs.rtl_fm_command(144.8))
    assert fm.count("-d") == 1 and fm[fm.index("-d") + 1] == "25010101"
    acars = told(decoders.acars_command()[0])
    assert acars[acars.index("-r") + 1] == "25010101" and acars.count("-r") == 1
    vdl2 = told(decoders.vdl2_command()[0])
    assert vdl2[vdl2.index("--rtlsdr") + 1] == "25010101"
    assert told(["welle-cli", "-c", "10B"])[:5] == ["welle-cli", "-F", "soapysdr", "-s", "driver=rtlsdr,serial=25010101"]
    assert told(["readsb", "--quiet"])[:3] == ["readsb", "--device", "25010101"]
    assert told(["sox", "-", "-"]) == ["sox", "-", "-"]


def test_a_program_that_cannot_be_told_says_so(usb):
    usb(nesdr=NESDR, board=BOARD)
    with pytest.raises(DongleError, match="SatDump cannot be told"):
        told(["timeout", "9", "nice", "-n", "10", "satdump", "live"])


def test_a_missing_choice_is_reported_and_never_swapped(usb):
    usb(nesdr=NESDR, board=BOARD)
    dongles.save_choice(NESDR_KEY)
    usb(board=BOARD)
    with pytest.raises(DongleError, match="Nooelec NESDR SMArt v5 is chosen but not plugged in"):
        told(["rtl_fm", "-"])
    assert (NESDR_KEY, "Nooelec NESDR SMArt v5", False) in dongles.known()


def test_two_alike_are_told_apart_or_refused(usb):
    found = usb(a=NESDR, b=NESDR)
    assert len({r.key for r in found}) == 2
    for argv in (["rtl_433"], ["rtl_fm", "-"]):
        with pytest.raises(DongleError):
            with_device(argv, found[0].key, listing=lambda: [(0, LISTED[0][1], "00000001"), (1, LISTED[0][1], "00000001")])


def test_the_list_the_rtl_tools_print():
    text = "Found 2 device(s):\n  0:  Nooelec, NESDR SMArt v5, SN: 00000001\n  1:  HackerGadgets, AIO_V2 Ext, SN: 25010101\n\nNo matching"
    assert dongles.parse_list(text) == LISTED
    assert dongles.parse_list("No supported devices found.") == []


# ---- settings that belong to a receiver

def test_the_ham_it_up_stays_with_the_receiver_it_is_on(usb):
    usb(nesdr=NESDR, board=BOARD)
    dongles.save_choice(ONBOARD)
    sdr.save_upconverter_mhz(125.0)                     # straight into the AIO's SDR port
    assert sdr.load_upconverter_mhz() == 125.0
    dongles.save_choice(NESDR_KEY)
    assert sdr.load_upconverter_mhz() == 0.0
    sdr.save_upconverter_mhz(125.0)                     # moved to the NESDR
    dongles.save_choice(ONBOARD)
    sdr.save_upconverter_mhz(0.0)
    assert sdr.load_upconverter_mhz() == 0.0
    dongles.save_choice(NESDR_KEY)
    assert sdr.load_upconverter_mhz() == 125.0


def test_settings_from_before_the_picker_stay_with_the_board(usb):
    usb(board=BOARD)
    preferences.update_preferences({"sdr_ppm": 12, "sdr_upconverter_mhz": 125.0})
    assert (sdr.load_ppm(), sdr.load_upconverter_mhz()) == (12, 125.0)
    usb(nesdr=NESDR, board=BOARD)
    dongles.save_choice(NESDR_KEY)
    assert (sdr.load_ppm(), sdr.load_upconverter_mhz()) == (0, 0.0)
    ppm.PpmStore().set(NESDR_KEY, 1)
    assert sdr.load_ppm() == 1
    dongles.save_choice(None)
    assert (sdr.load_ppm(), sdr.load_upconverter_mhz()) == (12, 125.0)


def test_someone_with_only_a_usb_dongle_keeps_their_settings(usb):
    usb(nesdr=NESDR)
    preferences.update_preferences({"sdr_ppm": 7, "sdr_upconverter_mhz": 125.0})
    assert (sdr.load_ppm(), sdr.load_upconverter_mhz()) == (7, 125.0)


# ---- antenna power

def engine(key, mhz=0.0):
    e = SimpleNamespace(rtlsdr_device=None, receiver_key=key, upconverter_mhz=mhz, active=True, bias_t_enabled=False,
                        last_bias_t_error=None, panadapter_proc=None)
    for name in ("_for_receiver", "bias_problem", "_rtl_biast_cmds"):
        setattr(e, name, getattr(sdr.SDR, name).__get__(e))
    return e


def test_antenna_power_always_names_the_receiver(usb):
    usb(nesdr=NESDR, board=BOARD)
    commands = engine(ONBOARD)._rtl_biast_cmds(True)
    assert commands and all(c[c.index("-d") + 1] == "25010101" for c in commands)


def test_antenna_power_stays_off_for_a_usb_powered_ham_it_up(usb, monkeypatch):
    usb(board=BOARD)
    ran = []
    monkeypatch.setattr(sdr.subprocess, "run", lambda *a, **k: ran.append(a) or SimpleNamespace(returncode=0, stdout="", stderr=""))
    e = engine(ONBOARD, 125.0)
    assert sdr.SDR.set_bias_t(e, True) is False
    assert "USB" in e.last_bias_t_error and not ran
    dongles.save_profile(ONBOARD, upconverter_mhz=125.0, bias_ok=True)          # the Nano
    assert sdr.SDR.set_bias_t(e, True) is True and ran
    assert "no antenna power" in dongles.bias_problem(NESDR_KEY, 0.0, usb(nesdr=NESDR))


# ---- the app and the command line

def test_a_usb_receiver_does_not_need_the_sdr_rail(usb):
    from ops_gui import data
    off = {"rails": {"SDR": "off", "GPS": "off"}}
    usb(nesdr=NESDR)
    assert "SDR" in data.tab_names(off, False)
    assert off["rails"]["SDR"] == "off"                 # the rail itself is still shown as it is
    assert "SDR" in data.tab_names(None, False)         # a uConsole with no AIO board has no rails to read
    usb()
    assert "SDR" not in data.tab_names(off, False)
    usb(board=BOARD)
    assert dongles.rails_for_radio({"SDR": "off"}) == {"SDR": "off"}
    assert dongles.rails_for_radio(None) == {}


def test_the_command_line(usb):
    usb(nesdr=NESDR, board=BOARD)
    said = []
    assert cli_receivers.main(["--receivers", "--use", "nesdr", "--converter", "on-board", "ham-it-up", "--json"], said.append) == 0
    rows = {r["key"]: r for r in json.loads(said[-1])}
    assert rows[NESDR_KEY]["in_use"] and rows[ONBOARD]["upconverter_mhz"] == 125.0
    assert not rows[ONBOARD]["bias_allowed"]
    assert cli_receivers.main(["--receivers"], said.append) == 0 and "* Nooelec NESDR SMArt v5: connected" in said[-1]
    for bad in (["--use", "nothing"], ["--converter", "nesdr", "banana"], ["--what"]):
        assert cli_receivers.main(["--receivers", *bad], said.append) != 0
    assert dongles.load_choice() == NESDR_KEY


def test_the_settings_page(usb):
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget
    from ops_gui import settings_sections
    keep = QApplication.instance() or QApplication([])
    usb(nesdr=NESDR, board=BOARD)
    page = QWidget()
    v = QVBoxLayout(page)

    def setting(lay, title, hint, control):
        line = QFrame()
        QHBoxLayout(line).addWidget(control)
        control.setAccessibleName(title)
        lay.addWidget(line)
        return line
    refresh = settings_sections.build_receivers(SimpleNamespace(pages={}, say=print), v, setting, lambda t, _w: QLabel(t))
    boxes = {b.accessibleName(): b for b in page.findChildren(QComboBox)}
    use = boxes["Receiver to use"]
    assert [use.itemText(i) for i in range(use.count())] == ["Automatic", "AIO on-board receiver", "Nooelec NESDR SMArt v5"]
    boxes["AIO on-board receiver"].setCurrentIndex(1)
    boxes["AIO on-board receiver"].activated.emit(1)
    use.setCurrentIndex(2)
    use.activated.emit(2)
    assert dongles.load_choice() == NESDR_KEY and dongles.upconverter(ONBOARD) == 125.0
    assert sdr.load_upconverter_mhz() == 0.0
    refresh()
    keep.processEvents()
    page.close()


def test_the_board_is_the_one_the_controller_resets(tmp_path):
    from pathlib import Path
    source = (Path(__file__).parent.parent / "aio_controller/install.py").read_text(encoding="utf-8")
    body = source[source.index("def rtlsdr_sysfs"):source.index("def rtlsdr_high_speed")]
    assert '"hackergadgets"' in body and os.sep


def test_a_receiver_that_stops_answering_never_holds_anyone_up(tmp_path, monkeypatch):
    """Seen on the uConsole: the kernel kept resetting the receiver, and reading its name froze the whole app for a minute."""
    import threading
    import time
    folder = tmp_path / "1-1.3"
    folder.mkdir()
    for name, words in (("idVendor", "0bda"), ("idProduct", "2838"), ("devnum", "19"), ("manufacturer", "HackerGadgets"),
                        ("product", "AIO_V2 Ext"), ("serial", "25120901")):
        (folder / name).write_text(words)
    real, answers, asked = dongles._read, threading.Event(), []

    def read(where, name):
        if name == "manufacturer":
            asked.append(name)
            answers.wait(20)
        return real(where, name)
    answers.set()
    monkeypatch.setattr(dongles, "_read", read)
    first = dongles.present(str(tmp_path))
    assert first[0].onboard and dongles.present(str(tmp_path)) == first and len(asked) == 1      # asked once, not every second
    answers.clear()
    (folder / "devnum").write_text("20")                    # it came back to the bus and then stopped answering
    began = time.monotonic()
    looks = [dongles.present(str(tmp_path)) for _ in range(30)]
    assert time.monotonic() - began < 3 and all(look == first for look in looks) and len(asked) == 2
    (folder / "product").write_text("NESDR SMArt v5")
    (folder / "manufacturer").write_text("Nooelec")
    answers.set()
    end = time.monotonic() + 5
    while dongles.present(str(tmp_path)) == first and time.monotonic() < end:
        time.sleep(.02)
    assert dongles.present(str(tmp_path))[0].name == "Nooelec NESDR SMArt v5"
