import io
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from ops_agent import netscan as ns
from ops_gui import net_panel as panel


def test_speed_consent():
    prompt = panel.speed_consent(None, "https://example.org:8080/file?token=secret")
    assert "example.org:8080" in prompt and "secret" not in prompt
    assert "25 MB" in prompt and "IP address" in prompt and "your network" in prompt
    for url in ("file:///test", "http://example.org", "https://a:b@example.org", "https://x:bad"):
        with pytest.raises(ValueError):
            panel.speed_consent(None, url)
    with pytest.raises(ValueError):
        panel.speed_consent("-J", "")


def test_speed_download_cancel_and_empty():
    cancel = threading.Event()
    response = io.BytesIO(b"x" * 3000)

    def read(size):
        cancel.set()
        return response.read(size)

    response.read1 = read
    with pytest.raises(InterruptedError):
        ns.http_download(opener=lambda *a, **kw: response, cancel=cancel)
    assert response.closed
    with pytest.raises(OSError, match="no measurable"):
        ns.http_download(opener=lambda *a, **kw: io.BytesIO(b""))
    with pytest.raises(OSError, match="redirected"):
        ns._NoRedirect().redirect_request()


def test_speed_iperf_cancel(monkeypatch):
    cancel = threading.Event()
    proc = MagicMock()
    proc.poll.return_value = None

    def stop(timeout):
        cancel.set()
        raise ns.subprocess.TimeoutExpired("iperf3", timeout)

    proc.communicate.side_effect = stop
    popen = MagicMock()
    popen.return_value.__enter__.return_value = proc
    monkeypatch.setattr(ns.subprocess, "Popen", popen)
    with pytest.raises(InterruptedError):
        ns.speed_test("server", url="", which=lambda n: n, cancel=cancel)
    proc.kill.assert_called_once()
    proc.wait.assert_called_once()
    with pytest.raises(OSError, match="not installed"):
        ns.speed_test("server", url="", which=lambda n: None, cancel=threading.Event())


def test_speed_confirm_cancel(monkeypatch):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    if not isinstance(app, QApplication):
        pytest.skip("a QCoreApplication already exists")
    win = SimpleNamespace(settings={"speedtest_server": "local.example"}, ask=Mock(return_value=False),
                          activity=Mock())
    widget = panel.build_panel(win)
    widget.info = {"carrier": True}
    widget.sync()
    test = Mock(return_value={"mbps": 10})
    monkeypatch.setattr(ns, "speed_test", test)
    thread = Mock()
    monkeypatch.setattr(panel.threading, "Thread", thread)
    widget.speed()
    thread.assert_not_called()
    assert "local.example" in win.ask.call_args.args[0]
    win.ask.return_value = True
    widget.speed()
    assert widget.speed_b.text() == "Cancel test"
    widget.speed()
    assert widget.speed_cancel.is_set()
    thread.call_args.kwargs["target"]()
    test.assert_called_once_with(server="local.example", url="", cancel=widget.speed_cancel)
    assert "cancelled" in widget.note.text()
    win.activity.add.assert_not_called()
    win.settings = {}
    test.side_effect = OSError("signed URL with secret")
    widget.speed()
    assert "speed.cloudflare.com" in win.ask.call_args.args[0]
    thread.call_args.kwargs["target"]()
    assert "failed" in widget.note.text() and "secret" not in widget.note.text()
    win.activity.add.assert_not_called()


def test_speed_payload_cap():
    response = io.BytesIO(b"x" * 25_000_001)
    result = ns.http_download(opener=lambda *a, **kw: response)
    assert result["bytes"] == 25_000_000
