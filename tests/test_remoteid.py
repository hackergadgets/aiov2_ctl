import struct
import unittest

from ops_agent import remoteid as rid


def pad(b):
    return bytes(b).ljust(25, b"\0")


def basic_id(serial=b"1596F12345678901", id_type=1, ua=2):
    return pad(bytes([0x02, id_type << 4 | ua]) + serial.ljust(20, b"\0"))


def location(lat=53.3811, lon=-1.4701, heading=270, speed_raw=40, height=120.0):
    ew = 1 if heading >= 180 else 0
    flags = 2 << 4 | ew << 1
    b = bytes([0x12, flags, heading - 180 * ew, speed_raw]) + struct.pack("<b", 4)
    b += struct.pack("<ii", round(lat * 1e7), round(lon * 1e7))
    enc = lambda m: int((m + 1000) * 2)
    b += struct.pack("<HHH", enc(100.0), enc(150.5), enc(height))
    b += bytes([0x4A, 0x32]) + struct.pack("<H", 12345) + bytes([0x03, 0])
    return pad(b)


def system(lat=53.38, lon=-1.47):
    b = bytes([0x42, 1 << 2 | 1]) + struct.pack("<ii", round(lat * 1e7), round(lon * 1e7))
    b += struct.pack("<HBHH", 1, 0, 0, 0) + bytes([1 << 4 | 2]) + struct.pack("<H", 2140)
    b += struct.pack("<I", 100) + b"\0"
    return pad(b)


def operator_id():
    return pad(bytes([0x52, 0]) + b"GBR-OP-ABC123")


def self_id():
    return pad(bytes([0x32, 0]) + b"Survey flight")


def auth0():
    return pad(bytes([0x22, 1 << 4 | 0, 1, 30]) + struct.pack("<I", 50) + b"A" * 17)


def pack(*msgs):
    return bytes([0xF2, 25, len(msgs)]) + b"".join(msgs)


class RemoteIdTests(unittest.TestCase):
    def test_basic_id(self):
        m = rid.decode_message(basic_id())[0]
        self.assertEqual((m["uas_id"], m["id_type"], m["ua_type"], m["protocol_version"]),
                         ("1596F12345678901", "serial", "multirotor", 2))

    def test_location(self):
        m = rid.decode_message(location())[0]
        self.assertEqual(m["status"], "airborne")
        self.assertAlmostEqual(m["lat"], 53.3811)
        self.assertAlmostEqual(m["lon"], -1.4701)
        self.assertEqual(m["heading_deg"], 270.0)
        self.assertEqual(m["speed_ms"], 10.0)
        self.assertEqual(m["vertical_speed_ms"], 2.0)
        self.assertEqual((m["pressure_alt_m"], m["geodetic_alt_m"], m["height_m"]), (100.0, 150.5, 120.0))
        self.assertEqual((m["h_accuracy_m"], m["v_accuracy_m"], m["speed_accuracy_ms"]), (10.0, 10.0, 3.0))
        self.assertEqual(m["seconds_after_hour"], 1234.5)

    def test_location_fast_speed_and_unknowns(self):
        b = bytearray(location(speed_raw=10))
        b[1] |= 1
        self.assertAlmostEqual(rid.decode_message(bytes(b))[0]["speed_ms"], 10 * 0.75 + 63.75)
        b = bytearray(location())
        b[3] = 255
        b[5:13] = b"\0" * 8
        b[17:19] = b"\0\0"
        m = rid.decode_message(bytes(b))[0]
        self.assertIsNone(m["speed_ms"]); self.assertIsNone(m["lat"]); self.assertIsNone(m["height_m"])

    def test_system_operator_self_auth(self):
        s = rid.decode_message(system())[0]
        self.assertAlmostEqual(s["operator_lat"], 53.38)
        self.assertEqual((s["eu_category"], s["eu_class"], s["operator_alt_m"]), ("open", "C1", 70.0))
        self.assertEqual(s["timestamp"], rid.RID_EPOCH + 100)
        self.assertEqual(rid.decode_message(operator_id())[0]["operator_id"], "GBR-OP-ABC123")
        self.assertEqual(rid.decode_message(self_id())[0]["description"], "Survey flight")
        a = rid.decode_message(auth0())[0]
        self.assertEqual((a["page"], a["last_page"], a["length"], a["auth_type"]), (0, 1, 30, "uas_id_signature"))
        p1 = rid.decode_message(pad(bytes([0x22, 1 << 4 | 1]) + b"B" * 23))[0]
        self.assertEqual(p1["data"], b"B" * 23)

    def test_pack_and_junk(self):
        msgs = rid.decode_message(pack(basic_id(), location(), system(), operator_id()))
        self.assertEqual([m["type"] for m in msgs], ["basic_id", "location", "system", "operator_id"])
        self.assertEqual(rid.decode_message(b"\x12\x00"), [])
        self.assertEqual(rid.decode_message(pack(basic_id())[:20]), [])
        self.assertEqual(rid.decode_message(pad(b"\x72")), [])

    def test_wifi_beacon(self):
        body = rid.WIFI_OUI + bytes([0x0D, 7]) + pack(basic_id(), location())
        ies = bytes([0, 4]) + b"test" + bytes([0xDD, len(body)]) + body + bytes([0xDD, 4]) + b"\x00\x50\xf2\x01"
        self.assertEqual([m["type"] for m in rid.parse_wifi_elements(ies)], ["basic_id", "location"])
        self.assertEqual(rid.parse_wifi_vendor_element(b"\x00\x50\xf2\x0d\x01" + basic_id()), [])
        self.assertEqual(rid.parse_wifi_elements(ies[:-3]), rid.parse_wifi_elements(ies)[:2])

    def test_ble(self):
        self.assertEqual(rid.parse_ble_service_data(bytes([0x0D, 1]) + basic_id())[0]["type"], "basic_id")
        self.assertEqual(rid.parse_ble_service_data((b"\xfa\xff\x0d\x02" + location()).hex())[0]["type"], "location")
        self.assertEqual(len(rid.parse_ble_service_data(bytes([0x0D, 3]) + pack(basic_id(), system()))), 2)
        self.assertEqual(rid.parse_ble_service_data(b"\x0e\x01" + basic_id()), [])
        self.assertEqual(rid.parse_ble_service_data("zz"), [])

    def test_tracker(self):
        t = [1000.0]
        tr = rid.DroneTracker(clock=lambda: t[0])
        tr.update("aa:bb", rid.decode_message(pack(basic_id(), location(), system(), operator_id())), rssi=-70,
                  transport="wifi")
        t[0] = 1100.0
        rec = tr.update("aa:bb", rid.decode_message(self_id()))
        self.assertEqual(rec["serial"], "1596F12345678901")
        self.assertEqual((rec["height_m"], rec["speed_ms"], rec["heading_deg"]), (120.0, 10.0, 270.0))
        self.assertAlmostEqual(rec["operator_lon"], -1.47)
        self.assertEqual((rec["operator_id"], rec["self_id"], rec["rssi"]), ("GBR-OP-ABC123", "Survey flight", -70))
        self.assertEqual((rec["first_seen"], rec["last_seen"], rec["position_time"]), (1000.0, 1100.0, 1000.0))
        self.assertEqual(len(tr.records(max_age_s=50)), 1)
        t[0] = 1200.0
        self.assertEqual(tr.records(max_age_s=50), [])
        self.assertIsNone(tr.update("x", []))


if __name__ == "__main__":
    unittest.main()
