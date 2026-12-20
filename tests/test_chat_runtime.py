"""Check model runtime advice without importing a model or sending a question."""
from types import SimpleNamespace
from unittest.mock import Mock

from PyQt6.QtCore import QProcess
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton

from ops_gui import local_chat, model_check


def test_missing_isolated_package_and_refresh(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(local_chat, "MODEL_DIR", tmp_path)
    (tmp_path / "demo.gguf").write_bytes(b"fixture")
    probe = Mock(side_effect=["missing", "found"])
    monkeypatch.setattr(model_check, "chat_package", probe)
    start = Mock()
    monkeypatch.setattr(QProcess, "start", start)
    page = local_chat.build(SimpleNamespace(settings={}))
    page.show()
    try:
        field = page.findChild(QLineEdit)
        field.setText("keep my question")
        buttons = {b.text(): b for b in page.findChildren(QPushButton)}
        send = buttons["Send"]
        for enabled in (False, True):
            for _ in range(100):
                if send.isEnabled() == enabled:
                    break
                QTest.qWait(10)
            assert send.isEnabled() == enabled
            assert field.text() == "keep my question"
            assert ("llama-cpp-python" in page.findChild(QLabel).text()) != enabled
            if not enabled:
                field.returnPressed.emit()
                start.assert_not_called()
                buttons["Refresh"].click()
        assert probe.call_count == 2
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
