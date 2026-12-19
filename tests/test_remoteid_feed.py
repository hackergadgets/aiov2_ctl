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
        clock.t += 75
        [rec] = d.records()
        cells = dv.row_cells(rec, clock())
        self.assertEqual(cells["id"], "1596F12345678901")
        self.assertEqual(cells["height"], "120 m")
        self.assertEqual(cells["pos"], "53.38110, -1.47010")
        self.assertEqual(cells["op_pos"], "53.38000, -1.47000")
        self.assertEqual(cells["op_id"], "GBR-OP-ABC123")
        self.assertEqual(cells["signal"], "-61 dBm")
        self.assertEqual(cells["age"], "1 min ago")
        self.assertNotIn("_", cells["type"])
        [(label, drone, op)] = dv.map_marks([rec])
        self.assertEqual(label, "1596F12345678901")
        self.assertAlmostEqual(drone[0], 53.3811, places=4)
        self.assertAlmostEqual(op[1], -1.47, places=4)
        blank = dv.row_cells({"source": "X"}, 0)
        self.assertEqual((blank["id"], blank["pos"], blank["age"]), ("X", "-", "-"))
        self.assertEqual(dv.map_marks([{"source": "X", "lat": None}]), [])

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
        QApplication.instance() or QApplication([])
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
        self.assertEqual(view.note.text(), "2 drones heard.")
        view.table.selectRow(1)
        clock.t += 10
        d.feed({"devices": drone_devices()})                         # first drone newer, second keeps its place
        view.refresh()
        self.assertEqual(view.keys[view.table.currentRow()], "AA:BB:CC:DD:EE:02")
        clock.t += dv.AGE_OUT - 5                                    # the second drone ages out, the first stays
        view.refresh()
        self.assertEqual(len(view.row_texts()), 1)
        self.assertEqual(view.row_texts()[0][-1], "1 min ago")

    def test_map_marks_from_win(self):
        from ops_gui import mapview
        self.assertEqual(mapview.drone_marks(types.SimpleNamespace()), [])
        d = __import__("ops_gui.drones_view", fromlist=["Drones"]).Drones(clock=Clock())
        d.feed({"devices": drone_devices()})
        [(label, drone, op)] = mapview.drone_marks(types.SimpleNamespace(drone_records=d.records))
        self.assertTrue(drone and op)


if __name__ == "__main__":
    unittest.main()
