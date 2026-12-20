"""No live mesh, radio calls or real timers."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent import lora, txguard
from ops_gui import kit_alerts, mesh_hub
from tests.test_kit_alerts import on


@pytest.fixture
def notice(monkeypatch):
    channel = SimpleNamespace(name="kits", psk=b"k" * 16, downlink_enabled=False, uplink_enabled=False)
    node = SimpleNamespace(channels=[SimpleNamespace(role=2, index=1, settings=channel)])
    engine = lora.LoRa()
    engine.active = True
    engine.interface = SimpleNamespace(localNode=node, sendText=Mock(return_value=None))
    hub = SimpleNamespace(engine=engine, kit_cfg=on(), kit_state=kit_alerts.State(), kit_queue=[],
                          _usable=True, _kit_busy=False, signals=Mock(), wanted=Mock(return_value=True))
    monkeypatch.setattr(txguard, "radio_silenced", Mock(return_value=False))
    monkeypatch.setattr(lora, "log", Mock())
    thread = Mock()
    monkeypatch.setattr(mesh_hub.threading, "Thread", thread)
    done, confirm, enabled = Mock(), Mock(return_value=True), Mock(return_value=True)

    def send():
        return mesh_hub.silence_notice(hub, engine, hub.kit_cfg, enabled, confirm, done)

    def work():
        thread.call_args.kwargs["target"]()
        hub._kit_busy = False

    return SimpleNamespace(hub=hub, engine=engine, channel=channel, thread=thread, confirm=confirm, enabled=enabled,
                           done=done, sent=engine.interface.sendText, send=send, work=work)


def test_one_confirmed_attempt_and_no_replay(notice):
    n = notice
    assert not n.send()
    message = kit_alerts.format_message(kit_alerts.PLANNED)
    n.confirm.assert_called_once_with(1, message)
    assert "I plan" in message and len(message.encode()) <= kit_alerts.MAX_BYTES
    n.work()
    n.sent.assert_called_once_with(message, channelIndex=1)
    n.done.assert_called_once_with(True)
    assert not n.hub.kit_queue
    assert "limit" in n.send()
    n.thread.assert_called_once()
    assert kit_alerts.parse(message)[0] == "silence"


@pytest.mark.parametrize("reason", ["disabled", "allow", "public", "mqtt", "meshcore", "silent",
                                     "busy", "offline", "queue", "cancel", "changed", "rate", "missing"])
def test_refusal_never_starts_worker(notice, reason):
    n = notice
    if reason == "disabled":
        n.hub.kit_cfg["enabled"] = False
    elif reason == "allow":
        n.enabled.return_value = False
    elif reason == "public":
        n.channel.psk = b"\x01"
    elif reason == "mqtt":
        n.channel.downlink_enabled = True
    elif reason == "meshcore":
        n.engine.mesh = "meshcore"
    elif reason == "silent":
        txguard.radio_silenced.return_value = True
    elif reason == "busy":
        n.hub._kit_busy = True
    elif reason == "offline":
        n.hub.wanted.return_value = False
    elif reason == "queue":
        n.hub.kit_queue = ["existing"]
    elif reason == "cancel":
        n.confirm.return_value = False
    elif reason == "changed":
        n.confirm.side_effect = lambda *_: setattr(n.channel, "psk", b"y" * 16) or True
    elif reason == "rate":
        n.hub.kit_state.sent = [kit_alerts.time.time()] * 3
    elif reason == "missing":
        del n.channel.uplink_enabled
    assert n.send()
    n.thread.assert_not_called()
    n.sent.assert_not_called()


@pytest.mark.parametrize("change", ["expired", "key", "silenced", "generation", "disabled", "handoff"])
def test_guard_after_confirmation(notice, monkeypatch, change):
    n = notice
    assert not n.send()
    if change == "expired":
        monkeypatch.setattr(mesh_hub.time, "monotonic", lambda: 1e30)
    elif change == "key":
        n.channel.psk = b"x" * 16
    elif change == "silenced":
        # Change immediately before the library call, after the worker checked.
        txguard.radio_silenced.side_effect = [False, True]
    elif change == "generation":
        n.engine._generation += 1
    elif change == "disabled":
        n.hub.kit_cfg = on()
    else:
        n.hub.wanted.return_value = False
    n.work()
    n.sent.assert_not_called()
    n.done.assert_called_once_with(False)
    assert not n.hub.kit_queue


def test_manual_button_with_saved_opt_in_and_no_silence_hook(notice, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = pytest.importorskip("PyQt6.QtWidgets")
    from ops_gui import dialogs, lora_panel
    app = qt.QApplication.instance() or qt.QApplication([])
    if not isinstance(app, qt.QApplication):
        pytest.skip("A QCoreApplication already exists")
    monkeypatch.setattr(kit_alerts, "load", on)
    confirm = Mock(return_value=False)
    monkeypatch.setattr(dialogs, "confirm", confirm)
    win = SimpleNamespace(mesh_hub=notice.hub, notifier=SimpleNamespace(listeners=[]), settings={}, theme="dark")

    class Switch(qt.QCheckBox):
        def show_state(self, value):
            self.setChecked(value)

    panel, _, _ = lora_panel.build_panel(win, Switch)
    page = panel.mesh
    page.worker, page.lora = Mock(), notice.engine
    page.sync_kit({"configured_channels": lora.configured_channels(notice.engine.interface.localNode.channels)})
    page.update_send()
    assert not page.notice_b.isEnabled()
    page.toggle_allow()
    assert page.notice_b.isEnabled()
    page.notice_b.click()
    assert "channel 1" in confirm.call_args.args[1]
    assert kit_alerts.format_message(kit_alerts.PLANNED) in confirm.call_args.args[1]
    assert confirm.call_args.kwargs["default"] == "no"
    notice.thread.assert_not_called()
    assert not page.send_pending
    confirm.return_value = True
    page.notice_b.click()
    assert page.send_pending
    notice.work()
    assert not page.send_pending
    assert "unconfirmed" in page.note.text()
    page.worker.submit_send.assert_not_called()
    notice.sent.assert_called_once()
    panel.close()
    hub = mesh_hub.build_hub(win)
    hub.kit_send = Mock()
    hub.kit_listener({"source": "silence", "title": "Silence"})
    hub.kit_send.assert_not_called()
