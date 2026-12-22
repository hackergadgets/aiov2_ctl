"""Mesh quick replies (#533): the list and its rules, the Settings editor, and sending on both meshes with fake
radios. A quick reply leaves only when it is pressed, by the typed message's route, and never carries a position."""
import json
import time
from types import SimpleNamespace
from unittest import mock

import pytest
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QCheckBox, QFrame, QLabel, QPushButton, QVBoxLayout

from ops_gui import data, lora_panel, meshcore_link, quick_replies as qr
from tests.test_mesh_connection import Bus, engine
from tests.test_mesh_delivery import Radio
from tests.test_meshcore_link import FakeSwitch


class Switch(QCheckBox):
    def show_state(self, value):
        self.setChecked(bool(value))


@pytest.fixture(autouse=True)
def private_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))


# ---- the list
def test_defaults_are_usable_and_an_emptied_list_stays_empty():
    assert qr.replies({}) == list(qr.DEFAULTS) == qr.clean(qr.DEFAULTS)
    assert qr.replies(None) == list(qr.DEFAULTS)
    assert qr.replies({qr.SETTINGS_KEY: []}) == []


@pytest.mark.parametrize("bad", ["", "   ", None, 7, "\n", "copy  THAT", "a\x00b", "\ud800", "x" * (qr.MAX_BYTES + 1),
                                 "é" * (qr.MAX_BYTES // 2 + 1)])
def test_bad_entries_are_refused_with_a_reason_and_dropped_on_load(bad):
    assert qr.refusal(bad, ["Copy that"])
    assert qr.clean(["Copy that", bad, "OK"]) == ["Copy that", "OK"]


def test_the_limit_is_bytes_and_fits_both_meshes():
    from ops_agent import meshcore_engine
    assert qr.refusal("x" * qr.MAX_BYTES) == ""
    assert qr.MAX_BYTES <= meshcore_engine.MAX_TEXT
    assert meshcore_link.length_reason("x" * qr.MAX_BYTES) == ""


@pytest.mark.parametrize("where", ["53.3811, -1.4701", "at 53.3811N 1.4701W", "geo:53,-1", "53° 22' N",
                                   "https://example.org/?q=53.38110,-1.47010"])
def test_a_position_is_refused(where):
    assert "position" in qr.refusal(where)
    assert qr.clean([where]) == []


@pytest.mark.parametrize("fine", ["Back at 12.30", "On 145.500 now", "It is 20°C", "Give me 5"])
def test_ordinary_figures_are_not_mistaken_for_a_position(fine):
    assert qr.refusal(fine) == ""


def test_add_change_move_and_remove():
    start = ["A", "B"]
    assert qr.add(start, "  C  c ") == (["A", "B", "C c"], "")
    assert qr.add(start, "a")[0] == start and qr.add(start, "a")[1]
    full = [str(n) for n in range(qr.MAX_REPLIES)]
    assert qr.add(full, "more") == (full, f"The list is full ({qr.MAX_REPLIES} replies). Remove one first.")
    assert qr.change(start, "A", "a") == (["a", "B"], "")
    assert qr.change(start, "A", "b")[1] and qr.change(start, None, "z")[1]
    assert qr.move(start, "A", 1) == (["B", "A"], "") and qr.move(start, "A", -1) == (start, "")
    assert qr.remove(start, "A") == (["B"], "") and qr.remove(start, "Z")[1]
    assert start == ["A", "B"]


def test_saving_keeps_other_settings_and_a_damaged_list_falls_back():
    data.save_settings({"theme": "dark"})
    assert qr.save(["One", "one", "Two"])
    assert qr.load() == ["One", "Two"]
    assert data.load_settings()["theme"] == "dark"
    with open(data.settings_path(), "w", encoding="utf-8") as f:
        json.dump({qr.SETTINGS_KEY: "not a list"}, f)
    assert qr.load() == list(qr.DEFAULTS)


def test_bar_state_holds_a_reply_that_would_go_elsewhere():
    assert qr.bar_state("", "", None, 0, "to 0") == (True, "to 0")
    assert qr.bar_state("", "handed over", 0, 0, "to 0") == (True, "handed over")
    assert not qr.bar_state("", "", 2, 0, "to 0")[0]
    assert not qr.bar_state("", "", None, None, "to 0")[0]
    assert qr.bar_state("Sending is off.", "", None, 0, "to 0") == (False, "Sending is off.")


# ---- sending, on both meshes
def spin(until, seconds=3.0):
    end = time.monotonic() + seconds
    while not until() and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.005)
    assert until()


class Rig:
    """The real LoRa tab, worker and engine (or MeshCore link) over a fake radio."""

    def __init__(self, stack, on=True):
        flags = {qr.SHOW_FLAG: on, "meshcore_engine": stack == "meshcore", "meshcore": stack == "meshcore",
                 "meshcore_send": True}
        self.win = SimpleNamespace(mesh_hub=mock.Mock(), settings={}, theme="dark", flag=flags.get)
        self.win.mesh_hub.owner.return_value = stack
        self.panel, activate, self.deactivate = lora_panel.build_panel(self.win, Switch)
        self.page, self.bar = self.panel.mesh, self.panel.messages.quick
        activate()
        if stack == "meshcore":
            self.link = meshcore_link.MeshCoreLink(FakeSwitch())
            self.link.connect()
            self.radio = self.link.engine
            self.sent = lambda: [text for text, _ in self.radio.sent]
        else:
            self.radio = Radio()
            self.link = engine(Bus(), self.radio)
            self.sent = lambda: [text for text, _ in self.radio.calls]
        self.page.started({"hint": "", "lora": self.link})
        spin(lambda: self.page.last_snap)
        self.panel.setCurrentWidget(self.panel.messages)

    def close(self):
        self.deactivate()
        self.panel.close()
        self.panel.deleteLater()
        QApplication.processEvents()


@pytest.fixture
def rig():
    made = []

    def make(*args, **kwargs):
        made.append(Rig(*args, **kwargs))
        return made[-1]
    yield make
    for r in made:
        r.close()


STACKS = pytest.mark.parametrize("stack", ["meshtastic", "meshcore"])


@STACKS
def test_a_press_sends_that_reply_once_by_the_typed_route(rig, stack):
    r = rig(stack)
    r.page.entry.setText("half a thought")
    r.page.toggle_allow()
    assert r.sent() == []                                   # switching sending on sends nothing
    assert r.bar.holder.isEnabled()
    with mock.patch.object(r.page, "send_text", wraps=r.page.send_text) as shared:
        r.bar.buttons[1].click()
        r.bar.buttons[1].click()                            # a double tap cannot send twice
        assert not r.bar.holder.isEnabled()
        spin(lambda: not r.page.send_pending)
        assert shared.call_count == 1
        assert r.sent() == ["On my way"]
        assert r.page.entry.text() == "half a thought"      # the draft is not the reply's to clear
        r.page.send()
        spin(lambda: not r.page.send_pending)
        assert shared.call_count == 2                       # a typed message uses the very same function
    assert r.sent() == ["On my way", "half a thought"] and r.page.entry.text() == ""


@STACKS
def test_nothing_is_sent_without_a_press_or_with_sending_off(rig, stack):
    r = rig(stack)
    assert not r.bar.holder.isEnabled() and "Sending is off" in r.bar.line.text()
    r.bar.buttons[0].click()
    assert not r.page.send_quick_reply("Copy that", None)
    r.page.toggle_allow()
    if stack == "meshcore":
        r.radio.messages.append({"id": 2, "thread": "mc:public", "from": "abc", "text": "Are you there?",
                                 "t": 1700000001})
    for _ in range(3):                                      # messages heard and shown, view opened, list reloaded
        before = r.page.last_snap
        r.page.tick()
        spin(lambda: r.page.last_snap is not before)
        r.panel.setCurrentWidget(r.page)
        r.panel.setCurrentWidget(r.panel.messages)
    assert r.sent() == []


@STACKS
def test_the_reply_goes_as_written_with_no_position(rig, stack):
    r = rig(stack)
    r.page.toggle_allow()
    r.radio.sendPosition = mock.Mock()
    with mock.patch("ops_gui.position.checkin_fix") as fix, \
            mock.patch.object(type(r.link), "format_checkin_message", create=True) as checkin:
        for i, text in enumerate(qr.DEFAULTS):
            r.bar.buttons[i].click()
            spin(lambda: not r.page.send_pending)
    fix.assert_not_called()
    checkin.assert_not_called()
    r.radio.sendPosition.assert_not_called()
    assert r.sent() == list(qr.DEFAULTS)
    if stack == "meshtastic":
        assert all(kwargs == {"channelIndex": 0} for _, kwargs in r.radio.calls)


def test_a_reply_is_held_while_another_conversation_is_on_screen(rig):
    r = rig("meshcore")
    r.page.toggle_allow()
    channel = r.panel.messages.channel
    channel.addItem("Ops", "mc:ops")
    channel.setCurrentIndex(channel.count() - 1)
    r.panel.messages.sync_quick()
    assert not r.bar.holder.isEnabled() and "Send on" in r.bar.line.text()
    assert not r.page.send_quick_reply("Copy that", "mc:ops")
    assert r.sent() == []


def test_the_meshcore_send_setting_holds_quick_replies_too(rig):
    r = rig("meshcore")
    r.page.toggle_allow()
    r.win.flag = {qr.SHOW_FLAG: True, "meshcore_engine": True, "meshcore": True}.get
    r.page.update_send()
    assert not r.bar.holder.isEnabled() and "listen only" in r.bar.line.text()
    assert not r.page.send_quick_reply("Copy that", None)
    assert r.sent() == []


def test_the_reply_goes_to_the_channel_named_even_if_the_selection_moves(rig):
    r = rig("meshcore")
    r.page.toggle_allow()
    r.link.selected = "mc:ops"                              # moved since the bar was drawn
    r.bar.buttons[0].click()
    spin(lambda: not r.page.send_pending)
    assert r.radio.sent == [("Copy that", "mc:public")]


def test_the_bar_is_off_by_default_and_follows_settings(rig):
    r = rig("meshtastic", on=False)
    assert r.bar.isHidden() and not r.bar.buttons
    r.win.flag = {qr.SHOW_FLAG: True}.get
    qr.save(["Only & this"])
    r.panel.messages.load_quick()
    assert not r.bar.isHidden() and [b.reply for b in r.bar.buttons] == ["Only & this"]
    qr.save([])
    r.panel.messages.load_quick()
    assert not r.bar.buttons and "Settings, LoRa" in r.bar.line.text()


# ---- the Settings card
def test_editing_in_settings():
    def onoff(changed):
        b = Switch()
        b.clicked.connect(changed)
        return b

    frame = QFrame()
    v = QVBoxLayout(frame)
    win = SimpleNamespace(flag=lambda key: None, set_flag=mock.Mock(), ask=mock.Mock(return_value=False))
    card = qr.build_settings(win, v, onoff, lambda v, title, hint, control: v.addWidget(control),
                             lambda text="", muted=False: QLabel(text), QPushButton)
    shown = lambda: [card.list.item(i).text() for i in range(card.list.count())]  # noqa: E731
    assert shown() == list(qr.DEFAULTS) and not card.show_switch.isChecked()
    card.show_switch.click()
    win.set_flag.assert_called_once_with(qr.SHOW_FLAG, True)
    QTest.keyClicks(card.entry, "Tea is ready")
    card.buttons["Add"].click()
    assert qr.load()[-1] == "Tea is ready" and card.entry.text() == ""
    assert card.list.currentItem().text() == "Tea is ready"
    card.entry.setText("tea is READY")
    card.buttons["Add"].click()
    assert "already" in card.warn.text() and shown() == qr.load()
    card.buttons["Change selected"].click()                 # a change of case only is still a change
    card.buttons["Up"].click()
    assert qr.load()[-2] == "tea is READY" and card.warn.text() == ""
    card.buttons["Remove"].click()
    assert qr.load() == list(qr.DEFAULTS)
    card.buttons["Remove"].click()
    assert "Choose" in card.warn.text()
    qr.save(["Mine"])
    card.buttons["Use defaults"].click()
    assert qr.load() == ["Mine"]                            # asked, and the answer was no
    win.ask.return_value = True
    card.buttons["Use defaults"].click()
    assert shown() == qr.load() == list(qr.DEFAULTS)
    frame.deleteLater()