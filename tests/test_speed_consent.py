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


def test_private_speed_report_without_automatic_requests(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QApplication, QTextBrowser
    app = QApplication.instance() or QApplication([])
    if not isinstance(app, QApplication):
        pytest.skip("a QCoreApplication already exists")
    monkeypatch.setattr(ns, "STATE_DIR", str(tmp_path))
    target = "https://private.example/download?token=secret"
    win = SimpleNamespace(settings={"speedtest_url": target}, ask=Mock(return_value=True), activity=Mock())
    widget = panel.build_panel(win)
    widget.info = {"carrier": True, "name": "eth0", "addresses": ["192.168.1.5/24"]}
    payload = {"method": "http", "url": target, "mbps": 18.5, "seconds": 2, "first_byte_ms": 140,
               "server": "private.example", "raw": "<script>secret</script>"}
    test = Mock(return_value=payload)
    thread = Mock()
    monkeypatch.setattr(ns, "speed_test", test)
    monkeypatch.setattr(panel.threading, "Thread", thread)
    widget.speed()
    thread.call_args.kwargs["target"]()
    assert not list(tmp_path.iterdir())
    assert widget.report_b.isEnabled()
    widget.show_report()
    path = tmp_path / "speed.html"
    assert path.stat().st_mode & 0o777 == 0o600
    page = path.read_text()
    assert "18.5 Mbit/s" in page and "first byte 140 ms" in page and "Devices" not in page
    assert "private.example" not in page and "secret" not in page
    assert "18.5 Mbit/s" in widget.report_view.findChild(QTextBrowser).toPlainText()
    widget.report_view.close()
    widget.last_meta = panel.report_meta("quick", panel.scan_link(widget.info)[0], False, str(tmp_path))
    widget.on_scan_done({"profiles": [], "findings": []})
    widget.show_report()
    combined = (tmp_path / "report.html").read_text()
    assert "18.5 Mbit/s" in combined and "Summary" in combined
    assert "secret" not in combined and "private.example" not in combined
    widget.report_view.close()
    widget.last_meta["iface"] = "another"
    widget.show_report()
    assert "Summary" not in widget.report_view.findChild(QTextBrowser).toPlainText()
    widget.report_view.close()
    assert (tmp_path / "report.html").read_text() == combined
    test.assert_called_once()
    thread.assert_called_once()
    widget.speed()
    widget.speed()
    thread.call_args.kwargs["target"]()
    assert not widget.speed_reading
    widget.show_report()
    assert "18.5 Mbit/s" not in (tmp_path / "report.html").read_text()
    widget.report_view.close()


def test_speed_measurement_rejects_invalid_or_untrusted_fields():
    good = {"method": "iperf3", "mbps": 10, "seconds": 3, "jitter_ms": .5}
    assert "jitter 0.5 ms" in panel.speed_measurement(good)
    for bad in ({"method": "secret"}, {"mbps": float("nan")}, {"seconds": 0}, {"jitter_ms": -1},
                {"mbps": True}, {"seconds": float("inf")}, {"first_byte_ms": "<script>"}):
        assert panel.speed_measurement({**good, **bad}) is None


def test_speed_result_must_still_match_the_link(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    if not isinstance(app, QApplication):
        pytest.skip("a QCoreApplication already exists")
    win = SimpleNamespace(settings={}, ask=Mock(return_value=True), activity=Mock())
    widget = panel.build_panel(win)
    original = {"carrier": True, "name": "eth0", "addresses": ["192.0.2.1/24"]}
    widget.info = original
    monkeypatch.setattr(ns, "STATE_DIR", str(tmp_path))
    old = tmp_path / "speed.html"
    old.write_text("previous")
    test = Mock(return_value={"method": "http", "mbps": 12.3, "seconds": 2})
    thread = Mock()
    monkeypatch.setattr(ns, "speed_test", test)
    monkeypatch.setattr(panel.threading, "Thread", thread)
    def changed_during_prompt(question):
        widget.info = dict(original, addresses=["192.0.2.2/24"])
        return True

    win.ask.side_effect = changed_during_prompt
    widget.speed()
    thread.assert_not_called()
    assert "changed" in widget.note.text()
    win.ask.side_effect = None
    widget.info = original
    widget.speed()
    widget.info = dict(original, name="eth1")
    thread.call_args.kwargs["target"]()
    assert not widget.speed_reading and not widget.report_b.isEnabled()
    assert "changed" in widget.note.text()
    win.activity.add.assert_not_called()
    widget.speed()
    thread.call_args.kwargs["target"]()
    assert widget.report_b.isEnabled()
    widget.info = dict(widget.info, carrier=False)
    widget.show_report()
    assert not widget.speed_reading and not widget.report_b.isEnabled()
    assert "changed" in widget.note.text()
    assert old.read_text() == "previous"
    assert test.call_count == 2
