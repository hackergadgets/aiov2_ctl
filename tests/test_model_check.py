"""Local model readiness with dummy files and no inference."""
import subprocess
import sys
import threading
from unittest.mock import Mock

from ops_agent import transcribe
from ops_gui import local_chat, model_check


def test_files_and_isolated_worker(tmp_path, monkeypatch):
    model = tmp_path / "private.gguf"
    monkeypatch.setattr(local_chat, "MODEL_DIR", tmp_path)
    monkeypatch.setenv("AIO_WHISPER_MODEL", str(tmp_path / "private.bin"))
    monkeypatch.setattr(transcribe, "find_tool", lambda: None)
    probe = Mock(return_value=subprocess.CompletedProcess([], 3))
    monkeypatch.setattr(subprocess, "run", probe)
    model.touch()
    result = model_check.summary()
    assert "private" not in result and "AIO_WHISPER_MODEL" in result
    assert "missing from PATH" in result and "GGUF file found" not in result
    assert "llama-cpp-python missing" in result
    assert probe.call_count == 1
    assert probe.call_args.args[0][:4] == [sys.executable, "-I", "-B", "-c"]
    assert "import llama_cpp" not in probe.call_args.args[0][-1]
    model.write_bytes(b"fixture")
    (tmp_path / "private.bin").write_bytes(b"fixture")
    probe.return_value = subprocess.CompletedProcess([], 0)
    monkeypatch.setattr(transcribe, "find_tool", lambda: "/private/whisper-cli")
    result = model_check.summary()
    assert "private" not in result
    assert "GGUF file found" in result and "model file found" in result and "llama-cpp-python found" in result
    probe.side_effect = subprocess.TimeoutExpired([], 5)
    assert model_check.chat_package() == "check unavailable"


def test_check_button_is_on_demand(tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QPushButton, QLabel
    from PyQt6.QtCore import QCoreApplication, QEvent
    from ops_gui import app, data
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(threading.Thread, "start", lambda self: None)
    monkeypatch.setattr(subprocess, "Popen", Mock(side_effect=FileNotFoundError))
    monkeypatch.setattr(data, "has_ethernet", lambda: False)
    monkeypatch.setattr(data, "fetch_snapshot", Mock(side_effect=AssertionError))
    data.save_settings({"guided_tour_seen": True, "theme": "dark"})
    summary = Mock(return_value="Synthetic readiness")
    monkeypatch.setattr(model_check, "summary", summary)
    win = app.build_window()
    try:
        page = win.pages["Tools"]
        assert not [b for b in win.pages["Settings"].findChildren(QPushButton) if b.text() == "Check local models"]
        btn = next(b for b in page.findChildren(QPushButton) if b.text() == "Check local models")
        summary.assert_not_called()
        with monkeypatch.context() as local:
            local.setattr(threading.Thread, "start", lambda self: self.run())
            btn.click()
        summary.assert_called_once()
        assert btn.isEnabled()
        assert any(label.text() == "Synthetic readiness" for label in page.findChildren(QLabel))
    finally:
        win.close()
        win.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_private_chat_runtime_only_uses_same_interpreter(tmp_path, monkeypatch):
    import os

    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / ".local/share/aiov2_ctl/chat-runtime"
    (root / "bin").mkdir(parents=True)
    root.chmod(0o700)
    entry = root / "bin/python"
    entry.symlink_to(sys.executable)
    assert model_check.chat_python() == sys.executable
    (root / "pyvenv.cfg").write_text("home = /usr/bin")
    assert model_check.chat_python() == (str(entry) if os.getuid() else sys.executable)
    root.chmod(0o755)
    assert model_check.chat_python() == sys.executable
    root.chmod(0o700)
    entry.unlink()
    entry.write_text("not a Python interpreter")
    assert model_check.chat_python() == sys.executable
    entry.unlink()
    entry.symlink_to(sys.executable)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert model_check.chat_python() == sys.executable
