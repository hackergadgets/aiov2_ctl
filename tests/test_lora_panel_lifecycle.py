"""Old panel workers cannot keep sending or clear a new connection's draft."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock


def method(name, **namespace):
    path = Path(__file__).resolve().parents[1] / "ops_gui/lora_panel.py"
    tree = ast.parse(path.read_text())
    owner = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "MeshPage")
    body = next(n for n in owner.body if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module(body=[body], type_ignores=[]), str(path), "exec"), namespace)
    return namespace[name]


class PanelLifecycleTests(unittest.TestCase):
    def page(self):
        page = SimpleNamespace(_worker_generation=1, worker=mock.Mock(), lora=mock.Mock(),
                               send_pending=True, allow_on=True, starting=True)
        for name in ("note", "timer", "allow", "status", "signals", "entry"):
            setattr(page, name, mock.Mock())
        page.update_send, page.show_note = mock.Mock(), mock.Mock()
        page._stop_worker = lambda: method("_stop_worker")(page)
        return page

    def test_connection_loss_stops_old_worker_without_waiting_on_qt(self):
        page = self.page()
        old = page.worker
        method("started")(page, {"hint": "Reconnecting", "lora": None})
        old.stop.assert_called_once_with(join_timeout=0)
        self.assertIsNone(page.worker)
        self.assertIsNone(page.lora)
        self.assertFalse(page.allow_on)
        self.assertFalse(page.send_pending)
        self.assertEqual(page._worker_generation, 2)

    def test_replacing_worker_tags_new_deliveries_with_its_generation(self):
        page = self.page()
        old = page.worker
        constructor = mock.Mock()
        constructor.return_value.start.return_value = mock.Mock()
        method("started", lora=SimpleNamespace(LoRaWorker=constructor), TICK_MS=500)(
            page, {"hint": "", "lora": mock.Mock()})
        old.stop.assert_called_once_with(join_timeout=0)
        deliver = constructor.call_args.args[1]
        deliver({"kind": "refresh", "snapshot": {"active": True}, "ok": None})
        self.assertEqual(page.signals.delivered.emit.call_args.args[0]["worker_generation"], 2)
        page.worker.submit_refresh.assert_called_once()

    def test_late_send_completion_cannot_clear_new_draft(self):
        page = self.page()
        page._worker_generation = 3
        method("on_delivered")(page, {"worker_generation": 2, "kind": "send", "ok": True})
        page.entry.clear.assert_not_called()
        self.assertTrue(page.send_pending)
        page.update_send.assert_not_called()

    def test_deactivate_stops_the_worker_and_releases_holder(self):
        page = self.page()
        old = page.worker
        hub = mock.Mock()
        method("deactivate", win=SimpleNamespace(mesh_hub=hub))(page)
        old.stop.assert_called_once_with(join_timeout=0)
        hub.release.assert_called_once_with("tab")
        self.assertIsNone(page.lora)
        self.assertIsNone(page.worker)

    def test_changed_connection_does_not_claim_the_message_definitely_failed(self):
        page = self.page()
        normal_note = mock.Mock()
        method("on_delivered", lora=SimpleNamespace(LoRaWorker=SimpleNamespace(SEND="send")),
               sent_note=normal_note)(page, {"worker_generation": 1, "kind": "send", "ok": False,
                                            "connection_changed": True, "snapshot": None})
        self.assertIn("Check the activity feed", page.show_note.call_args.args[0])
        normal_note.assert_not_called()
        page.entry.clear.assert_not_called()
        self.assertFalse(page.send_pending)

    def test_unknown_send_outcome_releases_composer_and_retains_draft(self):
        page = self.page()
        normal_note = mock.Mock()
        method("on_delivered", lora=SimpleNamespace(LoRaWorker=SimpleNamespace(SEND="send")),
               sent_note=normal_note)(page, {"worker_generation": 1, "kind": "send", "ok": False,
                                            "outcome_unknown": True, "snapshot": None})
        self.assertIn("outcome unknown", page.show_note.call_args.args[0])
        normal_note.assert_not_called()
        page.entry.clear.assert_not_called()
        page.update_send.assert_called_once()
        self.assertFalse(page.send_pending)


def test_disconnect_invalidates_hidden_views_and_keeps_the_draft(monkeypatch):
    from PyQt6.QtWidgets import QApplication, QCheckBox
    from ops_gui import kit_alerts, lora_panel

    class Switch(QCheckBox):
        def show_state(self, value):
            self.setChecked(value)

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(kit_alerts, "load", lambda: kit_alerts.config({}))
    win = SimpleNamespace(mesh_hub=mock.Mock(), settings={}, theme="dark")
    panel, _, deactivate = lora_panel.build_panel(win, Switch)
    page = panel.mesh
    engine = mock.Mock(mesh="meshtastic")
    engine.get_status.return_value = "Connected"
    engine.stale_nodes.return_value = []
    snap = {"active": True, "node_info": {"1": {"user": {"longName": "Example"}}},
            "activities": [], "selected_channel": 2, "chat": [{"kind": "text", "summary": "hello"}]}
    try:
        page.entry.setText("unsent draft")
        page.note_until = 0
        page.lora = engine
        page.worker = mock.Mock()
        page.last_snap = snap
        panel.fan_out(engine, snap, None)
        panel.setCurrentWidget(panel.messages)
        panel.setCurrentWidget(page)
        assert page.table.rowCount() == 1 and "hello" in panel.messages.view.toPlainText()
        panel.setCurrentWidget(panel.radar_page)
        assert panel.radar_page.engine is engine
        page.started({"hint": "Reconnecting", "lora": None})
        assert panel.last_fan is None and panel.radar_page.engine is None
        assert "unavailable" in panel.radar_page.alerts.toPlainText().lower()
        panel.setCurrentWidget(panel.messages)
        assert not panel.messages.rows and "hello" not in panel.messages.view.toPlainText()
        panel.setCurrentWidget(page)
        assert not page.row_ids and not page.table.rowCount() and not page.channel.count()
        assert not page.send_b.isEnabled() and page.entry.text() == "unsent draft"
        page.lora = engine
        page.last_snap = snap
        page.present(snap, None)
        for stale in (dict(snap, active=False), None):
            assert page.table.rowCount() == 1 and page.channel.currentData() == 2
            page.on_delivered({"kind": "refresh", "worker_generation": page._worker_generation, "snapshot": stale})
            assert not page.table.rowCount() and not page.last_snap
            page.last_snap = snap
            page.present(snap, None)
        deactivate()
        assert not page.table.rowCount() and not page.last_snap
        engine.send.assert_not_called()
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()
