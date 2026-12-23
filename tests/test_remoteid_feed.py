"""remoteid.feed_ble_devices (shared by `--remote-id` and the Drones view), the Drones view's rows and age-out,
and the map's drone markers. Byte vectors come from test_remoteid."""
import types
import unittest

from ops_agent import cli_sense
from ops_agent import remoteid as rid
from tests.test_remoteid import basic_id, location, operator_id, system


def ble(msg, counter=1):
    """Service data as the --bt-scan snapshot keeps it: hex of app code, counter, one 25 byte message."""
    return (bytes([rid.BLE_APP_CODE, counter]) + msg).hex()


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def drone_devices(addr="AA:BB:CC:DD:EE:01", rssi=-61):
    return [{"addr": addr, "rssi": rssi, "service_data": {"fffa": ble(m)}}
            for m in (basic_id(), location(), system(), operator_id())]


class FeedTest(unittest.TestCase):
    def test_merges_one_drone_from_several_adverts(self):
        tr = rid.DroneTracker(clock=Clock())
        devices = drone_devices() + [{"addr": "11:22:33:44:55:66", "rssi": -70, "service_data": {"feaa": "00"}},
                                     {"addr": "11:22:33:44:55:67"}, "junk",
                                     {"addr": "11:22:33:44:55:68", "service_data": {"fffa": "zz"}}]
        self.assertEqual(rid.feed_ble_devices(tr, devices), 4)
        [rec] = tr.records()
        self.assertEqual(rec["source"], "AA:BB:CC:DD:EE:01")
        self.assertEqual(rec["serial"], "1596F12345678901")
        self.assertAlmostEqual(rec["lat"], 53.3811, places=4)
        self.assertAlmostEqual(rec["operator_lon"], -1.47, places=4)
        self.assertEqual(rec["operator_id"], "GBR-OP-ABC123")
        self.assertEqual(rec["rssi"], -61)
        self.assertEqual(rec["transport"], "ble")

    def test_nothing(self):
        tr = rid.DroneTracker()
        self.assertEqual(rid.feed_ble_devices(tr, None), 0)
        self.assertEqual(rid.feed_ble_devices(tr, []), 0)
        self.assertEqual(tr.records(), [])

    def test_cli_uses_it(self):
        snaps = iter([{"t": 1, "devices": []}, {"t": 2, "devices": drone_devices()}])
        [rec] = cli_sense.run_remote_id({"json": False}, snaps)
        self.assertEqual(rec["operator_id"], "GBR-OP-ABC123")
        self.assertEqual(cli_sense.OPEN_DRONE_ID_UUID, rid.BLE_SERVICE_UUID)


class RowsTest(unittest.TestCase):
    def test_row_cells_and_map_marks(self):
        from ops_gui import drones_view as dv
        clock = Clock()
        d = dv.Drones(clock=clock)
        d.feed({"devices": drone_devices()})
        clock.t += 10
        [rec] = d.records()
        cells = dv.row_cells(rec, clock())
        self.assertEqual(cells["id"], "1596F12345678901")
        self.assertEqual(cells["height"], "120 m")
        self.assertEqual(cells["pos"], "53.38110, -1.47010")
        self.assertEqual(cells["op_pos"], "53.38000, -1.47000")
        self.assertEqual(cells["op_type"], "live gnss")
        self.assertEqual(cells["signal"], "-61 dBm")
        self.assertEqual(cells["age"], "10 s ago")
        self.assertNotIn("_", cells["type"])
        [(label, drone, op)] = dv.map_marks([rec])
        self.assertEqual(label, "1596F12345678901")
        self.assertAlmostEqual(drone[0], 53.3811, places=4)
        self.assertAlmostEqual(op[1], -1.47, places=4)
        blank = dv.row_cells({"source": "X"}, 0)
        self.assertEqual((blank["id"], blank["pos"], blank["age"]), ("X", "-", "-"))
        self.assertEqual(dv.map_marks([{"source": "X", "lat": None}]), [])

    def test_cached_snapshot_cannot_refresh_a_position(self):
        from ops_gui import drones_view as dv
        clock = Clock()
        d = dv.Drones(clock=clock)
        packet = drone_devices()[1]
        packet["last"] = clock()
        d.feed({"devices": [packet]})
        clock.t += dv.STALE + 1
        packet["last"] = clock()
        self.assertEqual(d.feed({"devices": [packet]}), 0)
        d.feed({"devices": drone_devices()[:1]})
        self.assertEqual(dv.map_marks(d.records()), [])
        self.assertEqual(dv.row_cells(d.records()[0], clock())["status"], "stale")
        self.assertEqual(dv.coord_text(100, 0), "-")
        self.assertEqual(dv.coord_text(1, float("inf")), "-")
        d.clear()
        self.assertEqual(d.records(), [])

    def test_newer_unrelated_packet_does_not_date_cached_service_data(self):
        from ops_gui import drones_view as dv
        d = dv.Drones(clock=Clock())
        dev = drone_devices()[1]
        packet = "1e16faff" + dev["service_data"]["fffa"]
        dev["advertisements"] = ["020106", packet]
        self.assertEqual(d.feed({"devices": [dev]}), 0)
        dev["advertisements"].reverse()
        self.assertEqual(d.feed({"devices": [dev]}), 1)

    def test_old_and_malformed_readings_are_ignored(self):
        from ops_gui import drones_view as dv
        d = dv.Drones(clock=Clock())
        devices = [{"addr": "A", "service_data": {"fffa": 10**10}},
                   {"addr": "B", "service_data": ["fffa"]},
                   dict(drone_devices()[1], last=0), dict(drone_devices()[1], addr=None)]
        self.assertEqual(d.feed({"devices": devices}), 0)
        self.assertEqual(d.records(), [])

    def test_age_out_forgets(self):
        from ops_gui import drones_view as dv
        clock = Clock()
        d = dv.Drones(clock=clock)
        d.feed({"devices": drone_devices()})
        clock.t += dv.AGE_OUT + 1
        self.assertEqual(d.records(), [])
        self.assertEqual(d.tracker.drones, {})


class ViewTest(unittest.TestCase):
    def test_view_rows_and_age_out(self):
        from PyQt6.QtWidgets import QApplication
        from ops_gui import drones_view as dv
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        clock = Clock()
        d = dv.Drones(clock=clock)
        view = dv.build_view(types.SimpleNamespace(theme="dark"), d)
        view.refresh()
        self.assertEqual(view.row_texts(), [])
        self.assertEqual(view.note.text(), dv.EMPTY)
        d.feed({"devices": drone_devices()})
        d.feed({"devices": drone_devices(addr="AA:BB:CC:DD:EE:02", rssi=-80)[:1]})
        view.refresh()
        rows = view.row_texts()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0], "1596F12345678901")
        self.assertIn("Unverified", view.note.text())
        view.table.selectRow(1)
        clock.t += 10
        d.feed({"devices": drone_devices()})                         # first drone newer, second keeps its place
        view.refresh()
        self.assertEqual(view.keys[view.table.currentRow()], "AA:BB:CC:DD:EE:02")
        clock.t += dv.AGE_OUT - 5                                    # the second drone ages out, the first stays
        view.refresh()
        self.assertEqual(len(view.row_texts()), 1)
        self.assertEqual(view.row_texts()[0][-1], "1 min ago")

    def test_switch_uses_only_existing_reports_and_forgets_on_exit(self):
        import time
        from unittest.mock import patch
        from PyQt6.QtWidgets import QApplication
        from ops_gui import bt_panel, mapview
        app = QApplication.instance() or QApplication([])
        win = types.SimpleNamespace(theme="dark")
        with patch.object(bt_panel.BtLog, "recover", return_value=None), \
                patch.object(bt_panel.threading, "Thread"), patch.object(bt_panel, "Feed") as feed:
            page = bt_panel.build_page(win)
            try:
                page.last_snap = {"t": time.time(), "devices": drone_devices()}
                self.assertEqual(mapview.drone_marks(win), [])
                page.drones_btn.click()
                self.assertIs(page.stack.currentWidget(), page.drones_page)
                self.assertEqual(len(mapview.drone_marks(win)), 1)
                self.assertEqual(len(page.drones_page.row_texts()), 1)
                page.drones_btn.click()
                self.assertIs(page.stack.currentWidget(), page.table)
                self.assertEqual(mapview.drone_marks(win), [])
                self.assertEqual(page.drones_page.row_texts(), [])
                feed.assert_not_called()
            finally:
                page.close()
                page.deleteLater()
                app.processEvents()

    def test_map_marks_from_win(self):
        from ops_gui import mapview
        self.assertEqual(mapview.drone_marks(types.SimpleNamespace()), [])
        d = __import__("ops_gui.drones_view", fromlist=["Drones"]).Drones(clock=Clock())
        d.feed({"devices": drone_devices()})
        [(label, drone, op)] = mapview.drone_marks(types.SimpleNamespace(drone_records=d.records))
        self.assertTrue(drone and op)


def wifi_snap(t, last=None, addr="aa:bb:cc:00:11:22"):
    from tests.test_remoteid import pack
    body = rid.WIFI_OUI + bytes([rid.WIFI_OUI_TYPE, 1]) + pack(basic_id(), location(), system())
    return {"t": t, "remote_id": [{"addr": addr, "rssi": -58, "last": t if last is None else last,
                                   "elements": (bytes([0xDD, len(body)]) + body).hex()}]}


class WifiFeedTest(unittest.TestCase):
    def test_wifi_reports_join_the_bluetooth_ones(self):
        from ops_gui import drones_view as dv, mapview
        win = types.SimpleNamespace()
        d = dv.shared(win)
        self.assertIs(dv.shared(win), d)
        d.clock = Clock()
        d.feed({"devices": drone_devices()})
        self.assertEqual(d.feed_wifi(wifi_snap(1000.0)), 1)
        self.assertEqual({dv.row_cells(r, 1000)["over"] for r in d.records()}, {"Bluetooth", "Wi-Fi"})
        self.assertEqual(len(mapview.drone_marks(win)), 2)

    def test_a_broadcast_listed_again_does_not_stay_fresh(self):
        from ops_gui import drones_view as dv
        clock = Clock()
        d = dv.Drones(clock=clock)
        d.feed_wifi(wifi_snap(1000.0))
        clock.t += dv.STALE + 1
        self.assertEqual(d.feed_wifi(wifi_snap(clock.t, last=1000.0)), 0)
        self.assertEqual(dv.map_marks(d.records()), [])
        self.assertEqual(d.feed_wifi(wifi_snap(clock.t)), 1)
        self.assertEqual(len(dv.map_marks(d.records())), 1)

    def test_rubbish_is_ignored(self):
        from ops_gui import drones_view as dv
        d = dv.Drones(clock=Clock())
        good = wifi_snap(1000.0)["remote_id"][0]
        bad = ["junk", dict(good, addr=None), dict(good, addr=["a"]), dict(good, elements="zz"),
               dict(good, elements=5), dict(good, elements=good["elements"][:20]), dict(good, last=None),
               dict(good, last=1.0), dict(good, elements="dd" * 9000)]
        self.assertEqual(d.feed_wifi({"remote_id": bad}), 0)
        self.assertEqual(d.feed_wifi(None), 0)
        self.assertEqual(d.records(), [])

    def test_the_command_line_can_listen_over_wifi(self):
        [rec] = cli_sense.run_remote_id({"json": False}, iter([wifi_snap(1.0)]), source="wifi")
        self.assertEqual(rec["transport"], "wifi")
        self.assertEqual(cli_sense._parse_remote_id([])["sources"], ("ble",))
        self.assertEqual(cli_sense._parse_remote_id(["--wifi", "--json"])["sources"], ("wifi",))
        with self.assertRaises(cli_sense.SenseError):
            cli_sense._parse_remote_id(["--ble", "--wifi"])

    def test_the_survey_page_lists_them(self):
        from unittest.mock import patch
        from PyQt6.QtWidgets import QApplication
        from ops_gui import survey
        app = QApplication.instance() or QApplication([])
        win = types.SimpleNamespace(theme="dark", bssid_registry=types.SimpleNamespace(
            observe_survey=lambda s: (False, [])))
        with patch.object(survey.WigleLog, "recover", return_value=None):
            page = survey.build_page(win)
        try:
            import time
            snap = survey.parse_snapshot(__import__("json").dumps(dict(wifi_snap(time.time()), aps=[], channels={})))
            page.feed = types.SimpleNamespace(finished=lambda: False, records=lambda: [snap])
            page.tick()
            page.drones_page.refresh()
            [row] = page.drones_page.row_texts()
            self.assertIn("Wi-Fi", row)
            self.assertIn("Drones", [page.tabs.tabText(i) for i in range(page.tabs.count())])
        finally:
            page.feed = None
            page.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
