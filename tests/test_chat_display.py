"""An isolated local reply is only a proposal. Use a synthetic subprocess and settings."""
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6 import QtCore, QtWidgets
from PyQt6.QtTest import QTest

from ops_gui import dialogs, local_chat as chat


@pytest.mark.parametrize("case", ["yes", "no", "power", "replace", "change", "clear", "draft",
                                  "ordinary", "extra", "unknown", "expired", "glow", "already"])
def test_display_proposal_requires_a_current_local_choice(tmp_path, monkeypatch, case):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(chat, "MODEL_DIR", tmp_path)
    model = tmp_path / "sample.gguf"
    model.write_bytes(b"sample")
    flags = {"reduce_motion": case == "already", "edge_glow": True}
    guard = SimpleNamespace(last={"percent": 90}, last_tick=time.monotonic(), active=lambda: "ok",
                            shed=False, countdown_ends=None)
    win = SimpleNamespace(batt_guard=guard, throttled=0, flag=flags.get,
                          set_flag=Mock(side_effect=flags.__setitem__))
    reply = {"glow": "Edge glow off", "unknown": "Other on",
             "extra": "Reduce motion on\nEdge glow off"}.get(case, "Reduce motion on")
    real_start = QtCore.QProcess.start

    def fake(proc, exe, args):
        assert args[0] == "-I" and args[1].endswith("local_chat.py")
        code = ("import json,sys; messages=json.load(sys.stdin)['messages']; "
                "assert len(messages)==2; print(" + repr(json.dumps(reply)) + ")")
        real_start(proc, exe, ["-I", "-c", code])

    monkeypatch.setattr(QtCore.QProcess, "start", fake)
    page = chat.build(win)
    field = page.findChild(QtWidgets.QLineEdit)
    _, probe = page.findChildren(QtWidgets.QComboBox)
    buttons = {b.text(): b for b in page.findChildren(QtWidgets.QPushButton)}
    review = buttons["Review display change"]

    def approve(parent, prompt, **opts):
        assert opts["default"] == "no" and reply in prompt
        if case == "power":
            guard.shed = True
        if case == "replace":
            model.write_bytes(b"new contents")
        if case == "change":
            flags["reduce_motion"] = True
        if case == "clear":
            buttons["Clear"].click()
        if case == "expired":
            now = time.monotonic() + 31
            guard.last_tick = now
            monkeypatch.setattr(chat, "time", SimpleNamespace(monotonic=lambda: now))
        return case != "no"

    confirm = Mock(side_effect=approve)
    monkeypatch.setattr(dialogs, "confirm", confirm)
    try:
        if case != "ordinary":
            probe.setCurrentIndex(probe.findData(chat.DISPLAY))
        field.setText("Change the display")
        field.returnPressed.emit()
        for _ in range(300):
            if field.isEnabled():
                break
            QTest.qWait(10)
        assert field.isEnabled() and not field.text() and probe.currentIndex() == 0
        win.set_flag.assert_not_called()
        if case == "draft":
            field.setText("another question")
        if case in ("unknown", "extra", "ordinary", "draft"):
            assert review.isHidden()
        else:
            assert not review.isHidden()
        review.click()
        review.click()
        assert review.isHidden()
        if case in ("ordinary", "unknown", "extra", "already", "draft"):
            confirm.assert_not_called()
        else:
            confirm.assert_called_once()
        if case == "yes":
            win.set_flag.assert_called_once_with("reduce_motion", True)
        elif case == "glow":
            win.set_flag.assert_called_once_with("edge_glow", False)
        else:
            win.set_flag.assert_not_called()
    finally:
        page.stop()
        page.close()
        page.deleteLater()
        app.processEvents()
