"""A control that needs a rail asks for it where it is used: never a dead button, never a silent switch."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_gui import desktop_saver, rail_links, resources


def window(rails, names=("Home", "Shortcuts"), yes=True, **extra):
    win = SimpleNamespace(names=list(names), snap={"rails": dict(rails)}, settings={"radio_tab": True},
                          rail_busy=False, said=[], asked=[], switched=[], pending_tab=None)
    win.ask = lambda text: (win.asked.append(text), yes)[1]
    win.say = lambda text, *_: win.said.append(text)
    win.goto = Mock()
    win.current_name = lambda: win.names[win.goto.call_args[0][0]] if win.goto.called else "Home"
    win.arbitrate_rail = lambda rail, on: win.switched.append((rail, on))
    vars(win).update(extra)
    return win


def test_tab_offer_opens_asks_or_declines():
    assert resources.tab_offer("GPS", ["Home", "GPS"], {"GPS": "off"}) == {"kind": "open", "index": 1}
    offer = resources.tab_offer("LoRa", ["Home"], {"LORA": "off"})
    assert offer == {"kind": "rail_on", "rail": "LORA", "label": "LoRa",
                     "text": "LoRa needs LoRa - turn the LoRa rail on?"}
    assert resources.tab_offer("Radio", ["Home"], {"SDR": "off"})["rail"] == "SDR"
    # An unknown rail state, a rail that is on (the tab is hidden for another reason) and a tab with no rail.
    for tab, rails in (("GPS", {}), ("GPS", None), ("SDR", {"SDR": "on"}), ("Media", {"SDR": "off"})):
        assert resources.tab_offer(tab, ["Home"], rails) == {"kind": "none"}


def test_rail_offer_for_an_action():
    assert resources.rail_offer("Occupancy", "SDR", {"SDR": "on"}) == ("ok", "")
    assert resources.rail_offer("Occupancy", "SDR", {}) == ("ok", "")
    assert resources.rail_offer("Occupancy", "SDR", {"SDR": "off"}) == (
        "ask", "Occupancy needs SDR - turn the SDR rail on?")
    assert resources.rail_offer("Occupancy", "SDR", {"SDR": "off"}, busy=True)[0] == "wait"


def test_open_tab_goes_straight_to_a_visible_tab():
    win, then = window({"GPS": "on"}, names=("Home", "GPS")), Mock()
    assert rail_links.open_tab(win, "GPS", then)
    win.goto.assert_called_once_with(1)
    then.assert_called_once_with()
    assert not win.asked and not win.switched


def test_open_tab_asks_then_opens_once_the_rail_is_up():
    win, then, timers = window({"GPS": "off"}), Mock(), []
    later = lambda ms, fn: timers.append((ms, fn))
    assert rail_links.open_tab(win, "GPS", then, later=later)
    assert win.asked == ["GPS needs GPS - turn the GPS rail on?"]
    assert win.switched == [("GPS", True)] and win.pending_tab == ("GPS", then)
    win.goto.assert_not_called()
    then.assert_not_called()
    assert not rail_links.resume_pending_tab(win)          # the tab has not appeared yet
    win.snap["rails"]["GPS"] = "on"
    win.names.append("GPS")
    assert rail_links.resume_pending_tab(win)
    win.goto.assert_called_once_with(2)
    then.assert_called_once_with()
    assert win.pending_tab is None
    timers[0][1]()                                          # the expiry is a no-op once the tab opened
    assert not win.said


def test_open_tab_never_switches_without_a_yes():
    win = window({"SDR": "off"}, yes=False)
    assert not rail_links.open_tab(win, "SDR")
    assert win.asked and not win.switched and win.pending_tab is None
    busy = window({"SDR": "off"}, rail_busy=True)
    assert not rail_links.open_tab(busy, "SDR") and not busy.asked
    unknown = window({})
    assert not rail_links.open_tab(unknown, "SDR") and not unknown.asked
    no_radio = window({"SDR": "off"}, settings={})
    assert not rail_links.open_tab(no_radio, "Radio") and not no_radio.asked


def test_a_hidden_bluetooth_tab_offers_the_usb_rail_and_says_what_drops():
    win, timers = window({"USB": "off"}), []
    offer = resources.tab_offer("Bluetooth", win.names, win.snap["rails"])
    assert (offer["kind"], offer["rail"], offer["label"]) == ("rail_on", "USB", "USB")
    assert rail_links.open_tab(win, "Bluetooth", later=lambda ms, fn: timers.append(fn), note=lambda rail: "Caution.")
    assert win.asked == [f"Caution. Bluetooth needs USB - turn the USB rail on? {rail_links.USB_DROPS}"]
    assert win.switched == [("USB", True)]
    win.snap["rails"]["USB"] = "on"
    timers[0]()                                             # the rail came up, but no card is fitted
    assert win.said == ["The USB rail is on, but the Bluetooth tab did not appear."] and win.pending_tab is None


def test_a_hidden_bluetooth_tab_is_never_switched_without_a_yes():
    win = window({"USB": "off"}, yes=False)
    assert not rail_links.open_tab(win, "Bluetooth") and win.asked and not win.switched
    for rails in ({"USB": "on"}, {}):                       # no card at all, or the rail has not been read
        quiet = window(rails)
        assert not rail_links.open_tab(quiet, "Bluetooth") and not quiet.asked


def test_a_tab_asked_for_on_the_command_line_is_not_a_waiting_link():
    for text in ("", "Home", "Settings/Power"):
        win = window({}, pending_tab=text)
        assert not rail_links.resume_pending_tab(win) and win.pending_tab == text


def test_open_tab_gives_up_when_the_rail_never_comes():
    win, timers = window({"LORA": "off"}), []
    assert rail_links.open_tab(win, "LoRa", later=lambda ms, fn: timers.append((ms, fn)))
    assert timers[0][0] == rail_links.WAIT_MS
    timers[0][1]()
    assert win.pending_tab is None and win.said == ["LoRa power did not become ready. Try again."]


def test_offer_rail_for_an_action():
    assert rail_links.offer_rail(window({"SDR": "on"}), "Occupancy", "SDR") == ""
    assert rail_links.offer_rail(window({}), "Occupancy", "SDR") == ""
    win = window({"SDR": "off"})
    assert rail_links.offer_rail(win, "Occupancy", "SDR").startswith("Turning the SDR rail on")
    assert win.asked == ["Occupancy needs SDR - turn the SDR rail on?"] and win.switched == [("SDR", True)]
    no = window({"SDR": "off"}, yes=False)
    assert rail_links.offer_rail(no, "Occupancy", "SDR") == "Occupancy needs the SDR rail on."
    assert not no.switched
    optional = window({"SDR": "off"}, yes=False)
    assert rail_links.offer_rail(optional, "AIS", "SDR", required=False) == "" and not optional.switched
    busy = window({"SDR": "off"}, rail_busy=True)
    assert "changing" in rail_links.offer_rail(busy, "AIS", "SDR") and not busy.asked


def test_lock_timeout_says_why_it_is_unavailable():
    assert desktop_saver.lock_available({"WAYLAND_DISPLAY": "wayland-0"}, lambda tool: "/usr/bin/" + tool) == (True, "")
    assert desktop_saver.lock_available({}, lambda tool: "/usr/bin/" + tool)[1].startswith("it needs a Wayland")
    ready, why = desktop_saver.lock_available({"WAYLAND_DISPLAY": "w"}, lambda tool: None if tool == "swaylock" else "x")
    assert not ready and "swaylock not installed" in why and "swayidle" not in why


# ---- the pages that use it (Qt, offscreen)
qt = pytest.importorskip("PyQt6.QtWidgets")


@pytest.fixture
def app():
    return qt.QApplication.instance() or qt.QApplication([])


def test_occupancy_start_asks_for_the_rail_instead_of_failing(app, tmp_path):
    from ops_gui.occupancy_view import OccupancyPanel
    notes = ["Turning the SDR rail on. Start again once it is up."]
    panel = OccupancyPanel(folder=str(tmp_path), power=lambda: notes[0])
    try:
        panel.start()
        assert panel.busy.text() == notes[0]
        assert panel.recorder is None and not panel.running() and not list(tmp_path.iterdir())
        ran = []
        notes[0] = ""
        panel.start(run=lambda *a, **k: ran.append(a) or (1, b"", "stopped"))   # an injected run skips the offer
        assert panel.recorder is not None
    finally:
        panel.stop()
        panel.close()


def test_shortcut_to_a_rail_tab_offers_the_rail(app, monkeypatch):
    from ops_gui import data, shortcuts_panel as shortcuts
    monkeypatch.setattr(data, "load_settings", dict)
    monkeypatch.setattr(data, "save_settings", lambda values: True)
    win = SimpleNamespace(names=["Home", "Shortcuts", "Decoders", "Help"], settings={shortcuts.KEY: ["GPS", "Media", "Decoders"] + [""] * 6},
                          snap={"rails": {"GPS": "off"}}, goto=Mock(), open_tab=Mock())
    page = shortcuts.build_panel(win)
    chosen = []
    monkeypatch.setattr(page, "choose", chosen.append)
    try:
        assert "Turn on the rail for" in page.tiles[0].accessibleName() and "GPS: rail off" in page.tiles[0].accessibleName()
        assert page.tiles[0].toolTip() == "Needs the GPS rail. Press to turn it on."
        page.tiles[0].click()
        win.open_tab.assert_called_once_with("GPS")
        page.tiles[1].click()                               # Media is absent for another reason: the picker
        assert chosen == [1] and "Unavailable" in page.tiles[1].accessibleName()
        page.tiles[2].click()
        win.goto.assert_called_once_with(2)
        page.edit.click()
        page.tiles[0].click()                               # editing still edits
        assert chosen == [1, 0] and win.open_tab.call_count == 1
    finally:
        page.close()
        page.deleteLater()


def test_tool_index_offers_the_rail_and_the_installer(app):
    from ops_gui import tool_index_page
    report = {"features": [{"key": "gps", "title": "GPS", "installed": True},
                           {"key": "mesh", "title": "LoRa mesh", "installed": False}]}
    win = SimpleNamespace(names=["Home", "Tools"], snap={"rails": {"GPS": "off", "LORA": "on"}},
                          features_report=lambda: report, goto=Mock(), open_tab=Mock(), show_decoder_feature=Mock())
    panel, activate, _ = tool_index_page.build_panel(win)

    def select(key):
        for i in range(panel.tools.count()):
            row = panel.tools.item(i).data(0x0100)
            if row and row["key"] == key:
                panel.tools.setCurrentRow(i)
                return row
        raise AssertionError(key)

    try:
        panel.show()
        select("gps")
        assert panel.go.isEnabled() and panel.go.text() == "Turn on GPS rail"
        assert not panel.add_feature.isVisible()
        panel.go.click()
        win.open_tab.assert_called_once_with("GPS")
        row = select("lora")                                # rail on but not installed: the installer, not a rail
        assert row["status"] == "available" and not panel.go.isEnabled() and panel.go.text() == "Go"
        assert panel.add_feature.isVisible()
        panel.add_feature.click()
        win.show_decoder_feature.assert_called_once_with("mesh")
        select("everything")
        assert not panel.add_feature.isVisible()
        win.goto.assert_not_called()
    finally:
        panel.close()
        panel.deleteLater()


def test_favourites_open_navigates_then_tunes_when_the_receiver_is_ready(app, tmp_path, monkeypatch):
    from tests._settle import settle
    from PyQt6.QtWidgets import QPushButton
    from ops_agent import favourites
    from ops_gui import favourites_panel as fp
    path = str(tmp_path / "favourites.json")
    monkeypatch.setattr(favourites, "FAVOURITES_PATH", path)
    monkeypatch.setattr(favourites, "FM_FAVOURITES_PATH", str(tmp_path / "old-fm.json"))
    monkeypatch.setattr(favourites, "STATIONS_PATH", str(tmp_path / "old-sdr.json"))
    doc = favourites.load(path=path)
    fp.add_favourite(doc, "Calling", 145500000)
    favourites.save(doc, path=path)
    calls = []
    page = SimpleNamespace(sdr=None, jump_to=calls.append)
    win = SimpleNamespace(pages={"SDR": page}, names=["Favourites"], current_name=lambda: "SDR" if opened else "Favourites")
    opened = []

    def open_tab(name, then=None):
        if not allow[0]:
            return False
        opened.append(name)
        then()
        return True

    allow = [False]
    win.open_tab = open_tab
    panel, activate, deactivate = fp.build_panel(win)
    buttons = {b.text(): b for b in panel.findChildren(QPushButton)}
    try:
        activate()
        panel.list.selectRow(0)
        buttons["Open"].click()                             # the rail question was refused: say so, tune nothing
        assert not opened and not calls
        allow[0] = True
        buttons["Open"].click()
        assert opened == ["SDR"] and not calls              # the tab is up but the engine is still starting
        page.sdr = object()
        assert settle(until=lambda: calls) and calls == [145.5]
    finally:
        deactivate()
        panel.close()


def test_missing_package_panels_carry_the_way_to_add_the_feature(app):
    from ops_gui import media, terminal
    for module, feature in ((terminal, "terminal"), (media, "media")):
        win = SimpleNamespace(show_decoder_feature=Mock())
        panel = module._note_panel(module.NOT_INSTALLED, win, feature)
        try:
            assert panel.add_feature.text() == "Open Settings > Features"
            panel.add_feature.click()
            win.show_decoder_feature.assert_called_once_with(feature)
            assert not hasattr(module._note_panel("Plain note"), "add_feature")
        finally:
            panel.deleteLater()


# ---- #525: Wi-Fi scan, Sense, Survey and Bluetooth offer the USB rail
def test_usb_rail_question_says_what_it_can_drop():
    win = window({"USB": "off"})
    assert rail_links.offer_rail(win, "Survey", "USB").startswith("Turning the USB rail on")
    assert win.asked == ["Survey needs USB - turn the USB rail on? Switching the USB rail can drop the keyboard, "
                         "a Flipper or a tethered phone for a few seconds."]
    caution = window({"USB": "off"})
    rail_links.offer_rail(caution, "Survey", "USB", note="Brown-out risk.")
    assert caution.asked[0].startswith("Brown-out risk. Survey needs USB")
    assert rail_links.usb_offer_state({"USB": "off"}, False) == "offer"
    assert rail_links.usb_offer_state({"USB": "off"}, True) == "declined"
    assert rail_links.usb_offer_state({"USB": "on"}, True) == rail_links.usb_offer_state({}, False) == ""


def usb_window(rails, yes):
    win = window(rails, yes=yes)
    win.offer_rail = lambda consumer, rail: rail_links.offer_rail(win, consumer, rail)
    return win


def test_usb_offer_asks_once_and_switches_only_on_yes(app):
    from ops_gui import usb_offer
    win = usb_window({"USB": "off"}, yes=False)
    offer = usb_offer.build(win, "Survey", "Survey needs the internal Wi-Fi card (wlan1).")
    try:
        assert not offer.note.isHidden() and not offer.button.isHidden()
        assert not win.asked                                # showing the page asks nothing
        offer.refresh()
        assert not win.asked
        offer.button.click()
        assert len(win.asked) == 1 and not win.switched     # No changes nothing
        assert offer.button.isHidden() and offer.note.text() == "Survey needs the USB rail on."
        offer.press()
        offer.refresh()
        assert len(win.asked) == 1                          # asked once, not again
        win.snap["rails"]["USB"] = "on"
        offer.refresh()
        assert offer.note.isHidden() and offer.button.isHidden()
        win.snap["rails"]["USB"] = "off"                    # off again later: one more offer
        assert offer.refresh() == "offer" and not offer.button.isHidden()
    finally:
        offer.deleteLater()
    yes = usb_window({"USB": "off"}, yes=True)
    offer = usb_offer.build(yes, "Survey", "note")
    try:
        offer.button.click()
        assert yes.switched == [("USB", True)] and offer.note.text().startswith("Turning the USB rail on")
    finally:
        offer.deleteLater()


def test_usb_offer_shows_nothing_with_the_rail_on(app):
    from ops_gui import usb_offer
    for rails in ({"USB": "on"}, {}):
        win = usb_window(rails, yes=True)
        offer = usb_offer.build(win, "Survey", "note")
        try:
            assert offer.note.isHidden() and offer.button.isHidden()
            offer.press()
            assert not win.asked and not win.switched
        finally:
            offer.deleteLater()


def test_the_four_pages_carry_the_usb_offer():
    import inspect
    from ops_gui import bt_panel, sense, survey, wifi_panel
    for module in (wifi_panel, sense, survey, bt_panel):
        assert "usb_offer.build(win," in inspect.getsource(module), module.__name__
