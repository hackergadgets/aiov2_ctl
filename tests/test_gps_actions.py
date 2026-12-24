"""Current-position actions use a live fix at the moment they act.

Execute the production handlers without loading Qt or Textual: their optional runtime imports otherwise
prevent these boundary tests running on an ordinary headless Debian installation. Clipboard, file and radio
side effects are stand-ins; the GPS engine and the handler bodies are the real implementations.
"""
import ast
from contextlib import nullcontext, redirect_stdout
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from ops_agent import gps, lora
from ops_gui import gps_panel, gps_track

ROOT = Path(__file__).resolve().parents[1]


def handler(path, class_name, name, **namespace):
    tree = ast.parse((ROOT / path).read_text())
    owner = next(node for node in ast.walk(tree)
                 if isinstance(node, ast.ClassDef) and node.name == class_name)
    method = next(node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name == name)
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(ROOT / path), "exec"), namespace)
    return namespace[name]


def receiver(mode=3):
    sock = mock.Mock()
    report = ('{"class":"TPV","mode":%d,"lat":51.5,"lon":-0.1,"alt":42}\n' % mode).encode()
    sock.recv.side_effect = [report, BlockingIOError()]
    with mock.patch.object(gps.socket, "create_connection", return_value=sock):
        engine = gps.GPS()
    engine.read()
    return engine, sock


class CurrentFixTests(unittest.TestCase):
    def test_disconnect_immediately_invalidates_a_recent_fix(self):
        with mock.patch.object(gps.time, "time", return_value=100.0):
            engine, _ = receiver()
            self.assertIsNotNone(engine.current_fix())
            engine._on_disconnect()
            self.assertIsNone(engine.current_fix())
            self.assertEqual(engine.last_valid_tpv["lat"], 51.5)

    def test_reconnection_needs_a_new_fix_even_inside_the_old_ttl(self):
        with mock.patch.object(gps.time, "time", return_value=100.0):
            engine, _ = receiver()
            with mock.patch.object(gps.socket, "create_connection", return_value=mock.Mock()):
                engine._connect()
            self.assertIsNone(engine.current_fix())
            self.assertEqual(engine.last_valid_tpv["lat"], 51.5)

    def test_loss_of_fix_retains_last_position_without_authorising_actions(self):
        with mock.patch.object(gps.time, "time", return_value=100.0) as clock:
            engine, sock = receiver()
            clock.return_value = 101.0
            sock.recv.side_effect = [b'{"class":"TPV","mode":1}\n']
            engine.read()
            self.assertIsNone(engine.current_fix())
            self.assertEqual(engine.last_tpv["mode"], 1)
            self.assertEqual(engine.last_valid_tpv["mode"], 3)
            self.assertEqual(engine.fix_age(), 1.0)

    def test_fix_age_is_independent_of_other_gpsd_traffic(self):
        with mock.patch.object(gps.time, "time", return_value=100.0) as clock:
            engine, sock = receiver()
            clock.return_value += gps.FIX_TTL + 1
            sock.recv.side_effect = [b'{"class":"SKY","satellites":[]}\n']
            engine.read()
            self.assertIsNone(engine.current_fix())
            self.assertEqual(engine.last_valid_tpv["lat"], 51.5)

    def test_two_dimensional_altitude_is_removed_without_mutating_the_reading(self):
        with mock.patch.object(gps.time, "time", return_value=100.0):
            engine, _ = receiver(mode=2)
            self.assertIsNone(engine.current_fix()["alt"])
            self.assertEqual(engine.last_tpv["alt"], 42)
            self.assertIsNotNone(engine.current_fix())

    def test_malformed_fix_quality_or_coordinates_cannot_authorise_an_action(self):
        for tpv in ({"mode": 4, "lat": 1, "lon": 2}, {"mode": 3, "lat": float("nan"), "lon": 2},
                    {"mode": 2, "lat": 91, "lon": 2}, {"mode": "3", "lat": 1, "lon": 2}):
            with self.subTest(tpv=tpv):
                self.assertFalse(gps.fix_is_valid(tpv))


def action_page(**parts):
    """A page with the real way of saying how a press went."""
    page = SimpleNamespace(status=mock.Mock(), **parts)
    page.tell = lambda text: handler("ops_gui/gps_panel.py", "LivePage", "tell", time=gps.time,
                                     NOTE_SECONDS=gps_panel.NOTE_SECONDS)(page, text)
    return page


class PanelActionTests(unittest.TestCase):
    def test_no_fix_reading_displays_the_last_position_with_its_age(self):
        with mock.patch.object(gps.time, "time", return_value=100.0) as clock:
            engine, sock = receiver()
            clock.return_value = 101.0
            sock.recv.side_effect = [b'{"class":"TPV","mode":1}\n']
            engine.last_valid_tpv.update(speed=4, track=90, epx=2, epy=3, time="10:21")
            page = SimpleNamespace(gps=engine, tpv=engine.last_tpv, on_fix=None,
                                   values={key: mock.Mock() for key in ("alt", "speed", "track", "acc", "dop", "sats", "time", "grid")})
            for name in ("status", "fix", "coords", "sky", "bars", "copy_b", "save_b", "grid_b", "position_note"):
                setattr(page, name, mock.Mock())
            tick = handler("ops_gui/gps_panel.py", "LivePage", "tick", time=gps.time,
                           gps_track=gps_track, win=SimpleNamespace(gps_format="decimal"),
                           **{name: getattr(gps_panel, name) for name in
                              ("fix_headline", "fix_age_text", "metres", "speed_text", "compass_point", "sat_rows")})
            page.set_position_ready = lambda live: handler("ops_gui/gps_panel.py", "LivePage", "set_position_ready")(page, live)
            page.show_near = lambda tpv: None
            tick(page)
            self.assertIn("live position", page.position_note.setText.call_args.args[0])
            page.fix.setText.assert_called_once_with("Last known")
            self.assertIn("1s ago", page.coords.setText.call_args.args[0])
            self.assertIn("51.50000", page.coords.setText.call_args.args[0])
            page.copy_b.setEnabled.assert_called_once_with(False)
            page.save_b.setEnabled.assert_called_once_with(False)
            page.grid_b.setEnabled.assert_called_once_with(False)
            for label in page.values.values():
                label.setText.assert_called_once_with("-")

    def test_terminal_widget_drops_course_on_disconnect_with_cached_position(self):
        engine, _ = receiver()
        render = handler("ops_agent/ui.py", "GPSWidget", "render",
                         Panel=lambda text, **kw: text, Text=SimpleNamespace(from_markup=str))
        widget = SimpleNamespace(gps_obj=engine, enabled=True, gps_data=engine.last_tpv,
                                 _format_coord=lambda val, *_: str(val), _format_metric=lambda val, *_: str(val),
                                 _sky_plot_lines=lambda: ["No sky report"])
        self.assertIn("Fix: 3D", render(widget))
        engine.close()
        report = render(widget)
        self.assertIn("Last known position", report)
        self.assertIn("51.5", report)
        self.assertNotIn("Trk:", report)
        self.assertNotIn("Spd:", report)

    def test_stale_actions_refuse_even_if_the_buttons_were_previously_enabled(self):
        with mock.patch.object(gps.time, "time", return_value=100.0) as clock:
            engine, _ = receiver()
            clipboard, save = mock.Mock(), mock.Mock()
            page = action_page(gps=engine, tpv=engine.last_tpv)
            clock.return_value += gps.FIX_TTL + 1
            copy = handler("ops_gui/gps_panel.py", "LivePage", "copy",
                           QApplication=SimpleNamespace(clipboard=lambda: clipboard))
            save_action = handler("ops_gui/gps_panel.py", "LivePage", "save", save_waypoint=save)
            copy(page)
            save_action(page)
            clipboard.setText.assert_not_called()
            save.assert_not_called()

    def test_unconfirmed_waypoint_does_not_raise_or_retry(self):
        engine, _ = receiver()
        page = action_page(gps=engine)
        save = mock.Mock(side_effect=OSError("private path"))
        track = mock.Mock()
        action = handler("ops_gui/gps_panel.py", "LivePage", "save", save_waypoint=save,
                         win=SimpleNamespace(gps_track_page=track))
        action(page)
        save.assert_called_once()
        track.load_waypoints.assert_not_called()
        message = page.status.setText.call_args.args[0]
        self.assertIn("unconfirmed", message)
        self.assertNotIn("private path", message)

    def test_fresh_actions_use_the_current_fix_and_omit_two_dimensional_altitude(self):
        with mock.patch.object(gps.time, "time", return_value=100.0):
            engine, _ = receiver(mode=2)
            clipboard, save = mock.Mock(), mock.Mock(return_value="waypoints.csv")
            page = action_page(gps=engine, tpv={"lat": 0, "lon": 0})
            copy = handler("ops_gui/gps_panel.py", "LivePage", "copy",
                           QApplication=SimpleNamespace(clipboard=lambda: clipboard))
            save_action = handler("ops_gui/gps_panel.py", "LivePage", "save", save_waypoint=save,
                                  win=SimpleNamespace(gps_track_page=mock.Mock()))
            copy(page)
            save_action(page)
            clipboard.setText.assert_called_once_with("51.500000, -0.100000")
            self.assertIsNone(save.call_args.args[0]["alt"])


class CheckinActionTests(unittest.TestCase):
    def send(self, engine, radio, answer):
        action = handler("ops_agent/ui.py", "OpsApp", "action_send_gps_checkin", log=mock.Mock())
        app = SimpleNamespace(gps=engine, lora=radio, _require=lambda feature: True,
                              suspend=nullcontext, _current_local_position=mock.Mock(return_value={"lat": 1, "lon": 2}))
        with mock.patch("builtins.input", side_effect=answer), redirect_stdout(io.StringIO()):
            action(app)
        app._current_local_position.assert_not_called()

    def test_expiry_during_note_prompt_sends_nothing(self):
        with mock.patch.object(gps.time, "time", return_value=100.0) as clock:
            engine, _ = receiver()
            radio = mock.Mock(active=True)
            def answer(_prompt):
                clock.return_value += gps.FIX_TTL + 1
                return "arrived"
            self.send(engine, radio, answer)
            radio.format_checkin_message.assert_not_called()
            radio.send_message.assert_not_called()

    def test_missing_gps_does_not_fall_back_to_an_undated_mesh_position(self):
        radio = mock.Mock(active=True)
        self.send(None, radio, AssertionError("must not prompt"))
        radio.send_message.assert_not_called()

    def test_fresh_two_dimensional_checkin_omits_altitude(self):
        with mock.patch.object(gps.time, "time", return_value=100.0):
            engine, _ = receiver(mode=2)
            radio = mock.Mock(active=True)
            radio.format_checkin_message.side_effect = lora.LoRa().format_checkin_message
            self.send(engine, radio, lambda _prompt: "arrived")
            message = radio.send_message.call_args.args[0]
            self.assertIn("lat=51.50000", message)
            self.assertIn("note=arrived", message)
            self.assertNotIn("alt=", message)

    def test_generic_checkin_formatting_remains_compatible_but_two_dimensional_altitude_is_omitted(self):
        engine = lora.LoRa()
        legacy = {"lat": 1, "lon": 2, "alt": 42}
        self.assertIn("alt=42", engine.format_checkin_message(legacy))
        self.assertNotIn("alt=", engine.format_checkin_message(dict(legacy, mode=2)))
        self.assertIn("alt=42", engine.format_checkin_message(dict(legacy, mode=3)))


if __name__ == "__main__":
    unittest.main()


def test_console_relative_display_and_telemetry_drop_expired_gps_positions():
    display = handler("ops_agent/ui.py", "LoRaWidget", "_local_position_context")
    export_position = handler("ops_agent/ui.py", "OpsApp", "_current_local_position")
    with mock.patch.object(gps.time, "time", return_value=100.0) as clock:
        engine, sock = receiver(mode=2)
        widget = SimpleNamespace(gps_obj=engine)
        app = SimpleNamespace(gps=engine, lora=None)
        assert display(widget, None)["source"] == "GPS"
        assert export_position(app)["alt"] is None
        clock.return_value += gps.FIX_TTL + 1
        assert display(widget, None) is None
        assert export_position(app) is None
        assert display(widget, (1, 2))["source"] == "Mesh"
        sock.recv.side_effect = [b'{"class":"TPV","mode":3,"lat":52,"lon":1,"alt":10}\n']
        engine.read()
        assert display(widget, None)["lat"] == 52
        assert export_position(app)["alt"] == 10
        engine.close()
        assert display(widget, None) is None
        assert export_position(app) is None
