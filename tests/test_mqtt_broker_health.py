"""Broker responses are synthetic. No socket is opened."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent import mqtt_bridge as mb


def client_with(monkeypatch, *responses):
    sock = Mock()
    sock.recv.side_effect = responses
    monkeypatch.setattr(mb.socket, "create_connection", Mock(return_value=sock))
    clock = SimpleNamespace(monotonic=Mock(return_value=100))
    monkeypatch.setattr(mb, "time", clock)
    client = mb.MiniClient("example.invalid")
    return client, sock, clock


def test_frequent_writes_do_not_mask_broker_silence(monkeypatch):
    client, sock, clock = client_with(monkeypatch, b"\x20\x02", b"\x00\x00", b"\xd0", b"\x00")
    client.connect()
    clock.monotonic.return_value = 129
    client.publish("test", "reading")
    assert not client.ping_if_due(129)
    assert client.ping_if_due(130)
    sock.sendall.assert_called_with(mb.PINGREQ)
    assert not client.ping_if_due(131)
    assert sock.recv.call_count == 4


@pytest.mark.parametrize("reply", [TimeoutError(), b"", b"\xd0\x01"])
def test_unanswered_ping_marks_client_offline(monkeypatch, reply):
    client, sock, _ = client_with(monkeypatch, b"\x20\x02\x00\x00", reply)
    client.connect()
    with pytest.raises(OSError):
        client.ping_if_due(130)
    assert not client.connected
    sock.close.assert_called_once()


@pytest.mark.parametrize("reply", [TimeoutError(), b"\x20\x00\x00\x00", b"\x20\x02\x01\x00"])
def test_invalid_ack_never_reports_connected(monkeypatch, reply):
    client, sock, _ = client_with(monkeypatch, reply)
    with pytest.raises(OSError):
        client.connect()
    assert not client.connected
    sock.close.assert_called_once()


def test_desktop_session_clears_online_after_broker_silence(monkeypatch):
    from contextlib import nullcontext
    from ops_gui.mqtt_telemetry import DesktopSession

    client, sock, clock = client_with(monkeypatch, b"\x20\x02\x00\x00", TimeoutError("private-address"))
    owner = Mock()
    owner.stopping.side_effect = [False, True]
    settings = dict(mb.DEFAULTS, allow={"battery": True})
    session = DesktopSession(settings, lambda s: mb.MqttBridge(s, client_factory=lambda _: client),
                             lambda _: nullcontext(owner))

    def advance(seconds):
        assert session.online
        clock.monotonic.return_value = 130
        return False

    monkeypatch.setattr(session.done, "wait", advance)
    session.run()
    assert not session.online and session.done.is_set()
    assert "broker" in session.last_error and "private-address" not in session.last_error
    sock.close.assert_called_once()
