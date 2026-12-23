"""
Decodes drone Remote ID broadcasts (ASTM F3411 and ASD-STAN EN 4709-002, Open Drone ID).

Drones sold in the UK and EU broadcast who and where they are in plain, unencrypted 25 byte messages. They
arrive two ways, both of which the app already hears passively:
    Wi-Fi beacons, in a vendor specific element (ID 0xDD) with OUI FA:0B:BC and OUI type 0x0D, followed by
    a one byte message counter and a Message Pack.
    Bluetooth LE service data for UUID 0xFFFA, starting with application code 0x0D and a one byte counter,
    followed by a single message (Bluetooth 4 legacy adverts) or a Message Pack (Bluetooth 5 long range).

Nothing here touches a radio. It is pure logic, testable without a screen or a dongle: bytes in, plain dicts
out. Receive only; nothing here transmits.

Message types decoded: Basic ID (0), Location/Vector (1), Authentication pages (2), Self ID (3), System (4),
Operator ID (5) and Message Pack (0xF). DroneTracker merges them into one tidy record per drone.
"""

import struct
import time

MESSAGE_SIZE = 25
WIFI_OUI = b"\xfa\x0b\xbc"
WIFI_OUI_TYPE = 0x0D
VENDOR_ELEMENT_ID = 0xDD
BLE_UUID = 0xFFFA
BLE_APP_CODE = 0x0D

# Seconds between the Unix epoch and 00:00:00 UTC on 1 January 2019, the Remote ID epoch.
RID_EPOCH = 1546300800

ID_TYPES = {0: "none", 1: "serial", 2: "caa_registration", 3: "utm_assigned", 4: "specific_session"}
UA_TYPES = {
    0: "none", 1: "aeroplane", 2: "multirotor", 3: "gyroplane", 4: "vtol", 5: "ornithopter", 6: "glider",
    7: "kite", 8: "free_balloon", 9: "captive_balloon", 10: "airship", 11: "parachute", 12: "rocket",
    13: "tethered", 14: "ground_obstacle", 15: "other",
}
STATUSES = {0: "undeclared", 1: "ground", 2: "airborne", 3: "emergency", 4: "system_failure"}
HEIGHT_TYPES = {0: "above_takeoff", 1: "above_ground"}
OPERATOR_LOCATION_TYPES = {0: "takeoff", 1: "live_gnss", 2: "fixed"}
CLASSIFICATION_TYPES = {0: "undeclared", 1: "eu"}
EU_CATEGORIES = {0: "undeclared", 1: "open", 2: "specific", 3: "certified"}
AUTH_TYPES = {0: "none", 1: "uas_id_signature", 2: "operator_id_signature", 3: "message_set_signature",
              4: "network_remote_id", 5: "specific_method"}

# Horizontal accuracy codes 1 to 12 in metres (code 0 is unknown).
H_ACCURACY_M = (None, 18520.0, 7408.0, 3704.0, 1852.0, 926.0, 555.6, 185.2, 92.6, 30.0, 10.0, 3.0, 1.0)
V_ACCURACY_M = (None, 150.0, 45.0, 25.0, 10.0, 3.0, 1.0)
SPEED_ACCURACY_MS = (None, 10.0, 3.0, 1.0, 0.3)


def _text(raw):
    return raw.split(b"\0", 1)[0].decode("ascii", "replace").strip()


def _coord(value):
    """A latitude or longitude in units of 1e-7 degrees, None when zero (the spec's unknown)."""
    return None if value == 0 else round(value * 1e-7, 7)


def _altitude(raw):
    """Altitudes are 0.5 m steps offset by 1000 m; the raw zero (-1000 m) means unknown."""
    return None if raw == 0 else raw * 0.5 - 1000.0


def _rid_time(raw):
    return None if raw == 0 else RID_EPOCH + raw


def _pick(table, index):
    return table[index] if 0 <= index < len(table) else None


def decode_basic_id(m):
    id_type, ua_type = m[1] >> 4, m[1] & 0x0F
    return {"type": "basic_id", "id_type": ID_TYPES.get(id_type, id_type),
            "ua_type": UA_TYPES.get(ua_type, ua_type), "uas_id": _text(m[2:22])}


def decode_location(m):
    flags = m[1]
    status = flags >> 4
    speed_mult = flags & 1
    direction = m[2] + (180 if flags & 2 else 0)
    speed = None if m[3] == 255 else (m[3] * 0.75 + 255 * 0.25 if speed_mult else m[3] * 0.25)
    vspeed_raw = struct.unpack_from("<b", m, 4)[0]
    lat, lon = struct.unpack_from("<ii", m, 5)
    pressure, geodetic, height = struct.unpack_from("<HHH", m, 13)
    tenths = struct.unpack_from("<H", m, 21)[0]
    ts_acc = m[23] & 0x0F
    return {
        "type": "location", "status": STATUSES.get(status, status),
        "height_type": HEIGHT_TYPES[(flags >> 2) & 1],
        "heading_deg": None if direction > 360 else float(direction % 360),
        "speed_ms": speed,
        "vertical_speed_ms": None if vspeed_raw == 63 else vspeed_raw * 0.5,
        "lat": _coord(lat), "lon": _coord(lon),
        "pressure_alt_m": _altitude(pressure), "geodetic_alt_m": _altitude(geodetic), "height_m": _altitude(height),
        "h_accuracy_m": _pick(H_ACCURACY_M, m[19] & 0x0F), "v_accuracy_m": _pick(V_ACCURACY_M, m[19] >> 4),
        "baro_accuracy_m": _pick(V_ACCURACY_M, m[20] >> 4), "speed_accuracy_ms": _pick(SPEED_ACCURACY_MS, m[20] & 0x0F),
        "seconds_after_hour": None if tenths == 0xFFFF else tenths / 10.0,
        "timestamp_accuracy_s": ts_acc / 10.0 if ts_acc else None,
    }


def decode_auth(m):
    auth_type, page = m[1] >> 4, m[1] & 0x0F
    out = {"type": "auth", "auth_type": AUTH_TYPES.get(auth_type, auth_type), "page": page}
    if page == 0:
        out.update(last_page=m[2], length=m[3], timestamp=_rid_time(struct.unpack_from("<I", m, 4)[0]),
                   data=bytes(m[8:25]))
    else:
        out["data"] = bytes(m[2:25])
    return out


def decode_self_id(m):
    return {"type": "self_id", "description_type": m[1], "description": _text(m[2:25])}


def decode_system(m):
    lat, lon = struct.unpack_from("<ii", m, 2)
    count, radius, ceiling, floor = struct.unpack_from("<HBHH", m, 10)
    classification = (m[1] >> 2) & 0x07
    out = {
        "type": "system", "operator_location_type": OPERATOR_LOCATION_TYPES.get(m[1] & 3, m[1] & 3),
        "classification": CLASSIFICATION_TYPES.get(classification, classification),
        "operator_lat": _coord(lat), "operator_lon": _coord(lon),
        "area_count": count, "area_radius_m": radius * 10, "area_ceiling_m": _altitude(ceiling),
        "area_floor_m": _altitude(floor),
        "operator_alt_m": _altitude(struct.unpack_from("<H", m, 18)[0]),
        "timestamp": _rid_time(struct.unpack_from("<I", m, 20)[0]),
    }
    if classification == 1:
        out["eu_category"] = EU_CATEGORIES.get(m[17] >> 4, m[17] >> 4)
        out["eu_class"] = "C%d" % ((m[17] & 0x0F) - 1) if m[17] & 0x0F else "undeclared"
    return out


def decode_operator_id(m):
    return {"type": "operator_id", "operator_id_type": m[1], "operator_id": _text(m[2:22])}


DECODERS = {0: decode_basic_id, 1: decode_location, 2: decode_auth, 3: decode_self_id, 4: decode_system,
            5: decode_operator_id}


def decode_message(m):
    """One 25 byte message (or a Message Pack) -> a list of dicts. Unknown or short input gives []."""
    m = bytes(m)
    if len(m) < 3:
        return []
    kind, version = m[0] >> 4, m[0] & 0x0F
    if kind == 0x0F:
        size, count = m[1], m[2]
        if size != MESSAGE_SIZE:
            return []
        out = []
        for i in range(count):
            part = m[3 + i * size:3 + (i + 1) * size]
            if len(part) < size or part[0] >> 4 == 0x0F:
                break
            out.extend(decode_message(part))
        return out
    if len(m) < MESSAGE_SIZE or kind not in DECODERS:
        return []
    msg = DECODERS[kind](m[:MESSAGE_SIZE])
    msg["protocol_version"] = version
    return [msg]


def parse_ble_service_data(data):
    """BLE service data for 0xFFFA -> messages. Accepts bytes or hex, with or without the FA FF UUID prefix."""
    if isinstance(data, str):
        try:
            data = bytes.fromhex(data)
        except ValueError:
            return []
    data = bytes(data)
    if data[:2] == b"\xfa\xff" and len(data) > 2 and data[2] == BLE_APP_CODE:
        data = data[2:]
    if len(data) < 2 or data[0] != BLE_APP_CODE:
        return []
    return decode_message(data[2:])


def parse_wifi_vendor_element(body):
    """The body of one vendor specific element (after ID and length) -> messages, [] if not Remote ID."""
    body = bytes(body)
    if body[:3] != WIFI_OUI or len(body) < 5 or body[3] != WIFI_OUI_TYPE:
        return []
    return decode_message(body[5:])


def parse_wifi_elements(ies):
    """A run of beacon information elements (ID, length, body ...) -> every Remote ID message in them."""
    ies, i, out = bytes(ies), 0, []
    while i + 2 <= len(ies):
        eid, length = ies[i], ies[i + 1]
        body = ies[i + 2:i + 2 + length]
        if len(body) < length:
            break
        if eid == VENDOR_ELEMENT_ID:
            out.extend(parse_wifi_vendor_element(body))
        i += 2 + length
    return out


BLE_SERVICE_UUID = "fffa"          # the key a --bt-scan snapshot files Open Drone ID service data under


def feed_ble_devices(tracker, devices):
    """Feed the devices of one passive BLE scan snapshot into a tracker. Each device is a dict with 'addr', 'rssi'
    and 'service_data' ({uuid hex: payload hex}); only 0xFFFA payloads are read. Returns how many devices carried a
    message that decoded. Shared by `--remote-id` on the command line and the Drones view in the app."""
    heard = 0
    for dev in devices or ():
        if not isinstance(dev, dict):
            continue
        data = dev.get("service_data")
        if not isinstance(data, dict) or not isinstance(dev.get("addr"), str) or not dev["addr"].strip():
            continue
        payload = data.get(BLE_SERVICE_UUID)
        if not isinstance(payload, (str, bytes, bytearray)) or len(payload) > 1024:
            continue
        messages = parse_ble_service_data(payload)
        if messages and tracker.update(dev.get("addr"), messages, rssi=dev.get("rssi"), transport="ble"):
            heard += 1
    return heard


def feed_wifi_survey(tracker, senders):
    """Feed the 'remote_id' senders of one passive --wifi-survey snapshot into a tracker. Each is a dict with
    'addr', 'rssi' and 'elements' (hex of the vendor elements). Returns how many carried a message that decoded."""
    heard = 0
    for dev in senders or ():
        if not isinstance(dev, dict) or not isinstance(dev.get("addr"), str) or not dev["addr"].strip():
            continue
        elements = dev.get("elements")
        if not isinstance(elements, str) or len(elements) > 8192:
            continue
        try:
            messages = parse_wifi_elements(bytes.fromhex(elements))
        except ValueError:
            continue
        if messages and tracker.update(dev["addr"], messages, rssi=dev.get("rssi"), transport="wifi"):
            heard += 1
    return heard


class DroneTracker:
    """Merges decoded messages into one record per drone, keyed by the sender (MAC address or BLE address)."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.drones = {}

    def update(self, source, messages, rssi=None, transport=None):
        if not messages:
            return None
        now = self.clock()
        rec = self.drones.setdefault(source, {
            "source": source, "serial": None, "id_type": None, "ua_type": None, "lat": None, "lon": None,
            "height_m": None, "geodetic_alt_m": None, "pressure_alt_m": None, "speed_ms": None,
            "vertical_speed_ms": None, "heading_deg": None, "status": None, "operator_lat": None,
            "operator_lon": None, "operator_alt_m": None, "operator_id": None, "self_id": None,
            "eu_category": None, "eu_class": None, "auth_pages": {}, "first_seen": now, "last_seen": now,
            "position_time": None, "system_time": None, "rssi": None, "transport": None,
        })
        rec["last_seen"] = now
        if rssi is not None:
            rec["rssi"] = rssi
        if transport:
            rec["transport"] = transport
        for msg in messages:
            kind = msg["type"]
            if kind == "basic_id":
                if msg["id_type"] == "serial" or rec["serial"] is None:
                    rec.update(serial=msg["uas_id"], id_type=msg["id_type"], ua_type=msg["ua_type"])
            elif kind == "location":
                for key in ("lat", "lon", "height_m", "geodetic_alt_m", "pressure_alt_m", "speed_ms",
                            "vertical_speed_ms", "heading_deg", "status"):
                    rec[key] = msg[key]
                rec["position_time"] = now
            elif kind == "system":
                for key in ("operator_lat", "operator_lon", "operator_alt_m", "eu_category", "eu_class"):
                    if key in msg:
                        rec[key] = msg[key]
                rec["system_time"] = msg["timestamp"]
                rec["system_seen"] = now
                rec["operator_location_type"] = msg.get("operator_location_type")
            elif kind == "operator_id":
                rec["operator_id"] = msg["operator_id"]
            elif kind == "self_id":
                rec["self_id"] = msg["description"]
            elif kind == "auth":
                rec["auth_pages"][msg["page"]] = msg
        return rec

    def records(self, max_age_s=None):
        now = self.clock()
        return [dict(r) for r in self.drones.values() if max_age_s is None or now - r["last_seen"] <= max_age_s]
