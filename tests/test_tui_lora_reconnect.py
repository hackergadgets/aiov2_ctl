"""Console retry boundaries, using the actual methods without importing optional Textual."""
import ast
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from ops_agent import bootstrap


def method(name, class_name="OpsApp", **globals_):
    path = Path(__file__).resolve().parents[1] / "ops_agent/ui.py"
    tree = ast.parse(path.read_text())
    owner = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    body = next(n for n in owner.body if isinstance(n, ast.FunctionDef) and n.name == name)
    namespace = {"threading": threading, "time": time, **globals_}
    exec(compile(ast.Module(body=[body], type_ignores=[]), str(path), "exec"), namespace)
    return namespace[name]


def test_missing_meshtastic_displays_bootstrap_install_command():
    widget = SimpleNamespace(enabled=True, lora_obj=None)
    panel = mock.Mock()
    render = method("render", "LoRaWidget", bootstrap=SimpleNamespace(MESHTASTIC_AVAILABLE=False),
                    Panel=panel, Text=SimpleNamespace(from_markup=lambda content: content))
    render(widget)
    content = panel.call_args.args[0]
    command = " ".join(bootstrap.install_argv(None, ["meshtastic"]))
    assert f"Install: {command}" in content
    assert "--break-system-packages" not in content


class ConsoleReconnectTests(unittest.TestCase):
    def app(self, **state):
        status = dict(active=False, connecting=False, next_connect_time=0, lifecycle_busy=False)
        status.update(state)
        engine = SimpleNamespace(snapshot=mock.Mock(return_value=status), connect=mock.Mock(), close=mock.Mock())
        return SimpleNamespace(lora=engine, enabled={"LORA": True}), engine

    def test_due_retries_reuse_the_engine_off_the_ui_thread(self):
        app, engine = self.app()
        threads = []
        engine.connect.side_effect = lambda: threads.append(threading.current_thread())
        retry = method("_ensure_lora_connection")
        retry(app)
        app._lora_connect_thread.join(1)
        retry(app)
        app._lora_connect_thread.join(1)
        self.assertEqual(engine.connect.call_count, 2)
        self.assertTrue(all(t is not threading.current_thread() for t in threads))
        self.assertIs(app.lora, engine)

    def test_active_connecting_backoff_and_blocked_library_work_do_not_spawn(self):
        for state in ({"active": True}, {"connecting": True}, {"next_connect_time": time.time() + 60},
                      {"lifecycle_busy": True}):
            with self.subTest(state=state):
                app, engine = self.app(**state)
                with mock.patch.object(threading, "Thread") as constructor:
                    method("_ensure_lora_connection")(app)
                constructor.assert_not_called()
                engine.connect.assert_not_called()

    def test_a_pending_call_is_not_duplicated(self):
        app, engine = self.app()
        entered, release = threading.Event(), threading.Event()
        def connect():
            entered.set()
            release.wait(2)
        engine.connect.side_effect = connect
        retry = method("_ensure_lora_connection")
        try:
            retry(app)
            self.assertTrue(entered.wait(1))
            for _ in range(10):
                retry(app)
            engine.connect.assert_called_once()
        finally:
            release.set()
            app._lora_connect_thread.join(1)

    def test_disabled_or_stopped_console_never_retries(self):
        for enabled, stopping in ((False, False), (True, True)):
            app, engine = self.app()
            app.enabled["LORA"], app._lora_stopping = enabled, stopping
            method("_ensure_lora_connection")(app)
            engine.connect.assert_not_called()

    def test_unmount_releases_the_engine_and_prevents_later_retries(self):
        app, engine = self.app()
        method("on_unmount")(app)
        self.assertIsNone(app.lora)
        engine.close.assert_called_once()
        method("_ensure_lora_connection")(app)
        engine.connect.assert_not_called()

    def test_a_queued_retry_does_not_open_a_replaced_or_stopped_engine(self):
        app, engine = self.app()
        queued = []
        with mock.patch.object(threading, "Thread", side_effect=lambda **kw: queued.append(kw["target"]) or mock.Mock()):
            method("_ensure_lora_connection")(app)
        method("on_unmount")(app)
        queued[0]()
        engine.connect.assert_not_called()
