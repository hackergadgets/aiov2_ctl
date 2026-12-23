"""The sensing CLI: argument parsing, the snapshot to backend mapping, output formatting and the
dispatch and fail-closed paths, all with the scanners and backends faked. No radio, no Qt, no sudo,
no external tools are touched."""
import json

import pytest

from ops_agent import cli_sense as cs


# --- argument parsing ---------------------------------------------------------------------------------

def test_parse_capture_defaults():
    opts = cs.parse_capture([])
    assert opts == {"seconds": cs.DEFAULT_SECONDS, "json": False}


def test_parse_capture_seconds_and_json_any_order():
    assert cs.parse_capture(["--json", "--seconds", "5"]) == {"seconds": 5, "json": True}


def test_parse_seconds_bounds():
    for bad in ["0", "-1", "nope", str(cs.MAX_SECONDS + 1)]:
        with pytest.raises(cs.SenseError) as e:
            cs.parse_seconds(bad)
        assert e.value.code == cs.EXIT_USAGE


def test_parse_capture_rejects_extra():
    with pytest.raises(cs.SenseError) as e:
        cs.parse_capture(["wut"])
    assert e.value.code == cs.EXIT_USAGE


def test_parse_traffic_requires_iface_and_subnet():
    with pytest.raises(cs.SenseError):
        cs.parse_traffic(["--subnet", "192.168.0.0/24"])
    with pytest.raises(cs.SenseError):
        cs.parse_traffic(["--iface", "eth0"])


def test_parse_traffic_collects_authorised():
    opts = cs.parse_traffic(["--iface", "eth0", "--subnet", "10.0.0.0/24",
                             "--authorise", "10.1.0.0/24", "--authorise", "10.2.0.0/24", "--json"])
    assert opts["iface"] == "eth0"
    assert opts["subnet"] == "10.0.0.0/24"
    assert opts["authorised"] == ("10.1.0.0/24", "10.2.0.0/24")
    assert opts["json"] is True


def test_parse_csi_default_is_status():
    assert cs.parse_csi([])["cmd"] == "status"


def test_parse_csi_run_with_minutes():
    opts = cs.parse_csi(["run", "--minutes", "3", "--json"])
    assert opts == {"cmd": "run", "minutes": 3, "json": True}


def test_parse_csi_rejects_unknown_command():
    with pytest.raises(cs.SenseError) as e:
        cs.parse_csi(["frobnicate"])
    assert e.value.code == cs.EXIT_USAGE


def test_radio_choice():
    assert cs._parse_wardrive(["--ble"])["sources"] == ("ble",)
    assert cs._parse_wardrive(["--wifi"])["sources"] == ("wifi",)
    assert cs._parse_wardrive([])["sources"] == ("wifi",)            # what its help says
    assert cs._parse_wardrive(["--ble", "--wifi"])["sources"] == ("wifi",)
    assert cs._parse_flock([])["sources"] == ("ble", "wifi")
    assert cs._parse_flock(["--wifi"])["sources"] == ("wifi",)


# --- byte and advertisement reconstruction ------------------------------------------------------------

def test_as_bytes_accepts_hex_list_and_bytes():
    assert cs.as_bytes("0a0b") == b"\x0a\x0b"
    assert cs.as_bytes([1, 2, 3]) == b"\x01\x02\x03"
    assert cs.as_bytes(b"\x04") == b"\x04"
    assert cs.as_bytes("zz") == b""
    assert cs.as_bytes(None) == b""


def test_device_advert_hex_rebuilds_manufacturer_structure():
    dev = {"name": "Tag", "mfr_data": {"004c": "0215"}, "service_uuids": [], "service_data": {}}
    advert = bytes.fromhex(cs.device_advert_hex(dev))
    # Walk the AD structures and confirm a 0xFF (manufacturer) one carries Apple's 0x004C little-endian.
    found = {}
    i = 0
    while i < len(advert):
        length = advert[i]
        t = advert[i + 1]
        found[t] = advert[i + 2:i + 1 + length]
        i += 1 + length
    assert 0x09 in found and found[0x09] == b"Tag"
    assert 0xFF in found and found[0xFF][:2] == b"\x4c\x00"


# --- traffic formatting -------------------------------------------------------------------------------

def test_format_traffic_json_and_text():
    state = {"net": "192.168.0.0/24", "banner": "own network only", "packets": 3, "bytes": 200,
             "pps": 1.5, "proto": [["TCP", 2]], "apps": [["DNS", 1]],
             "talkers": [["192.168.0.5", 3, 200, True]], "convs": [], "recent": []}
    assert json.loads(cs.format_traffic({"json": True}, state))["packets"] == 3
    text = cs.format_traffic({"json": False}, state)
    assert "192.168.0.0/24" in text and "TCP 2" in text and "(local)" in text


# --- ble-adv ------------------------------------------------------------------------------------------

def test_run_ble_adv_sorts_and_hints():
    snaps = [{"devices": [
        {"addr": "aa:bb", "name": "x", "rssi": -80, "maker": "", "mfr_data": {"004c": "12"},
         "service_uuids": [], "service_data": {}},
        {"addr": "cc:dd", "name": "y", "rssi": -40, "adv": "08ff4c000703011420", "maker": "Apple", "mfr_data": {}, "service_uuids": [],
         "service_data": {}}]}]
    rows = cs.run_ble_adv({"json": False}, iter(snaps))
    assert [r["addr"] for r in rows] == ["cc:dd", "aa:bb"]       # strongest first
    assert rows[0]["hint"] == "AirPods Pro 2"


def test_format_ble_adv_empty():
    assert "No BLE advertisements" in cs.format_ble_adv({"json": False}, [])


# --- remote-id ----------------------------------------------------------------------------------------

def test_run_remote_id_feeds_service_data(monkeypatch):
    seen = {}

    class FakeTracker:
        def __init__(self):
            self.recs = []

        def update(self, source, messages, rssi=None, transport=None):
            seen["source"], seen["transport"] = source, transport
            self.recs.append({"source": source, "serial": "SN1", "rssi": rssi})

        def records(self):
            return self.recs

    from ops_agent import remoteid
    # The loop lives in remoteid.feed_ble_devices (shared with the app's Drones view); fake only the decoder.
    monkeypatch.setattr(remoteid, "parse_ble_service_data",
                        lambda payload: [{"type": "basic_id"}] if payload else [])
    snaps = [{"devices": [
        {"addr": "aa:bb", "rssi": -50, "service_data": {cs.OPEN_DRONE_ID_UUID: "0a..."}},
        {"addr": "cc:dd", "rssi": -60, "service_data": {}}]}]
    recs = cs.run_remote_id({"json": False}, iter(snaps), tracker=FakeTracker())
    assert len(recs) == 1
    assert seen == {"source": "aa:bb", "transport": "ble"}


def test_format_remote_id_text():
    recs = [{"serial": "SN1", "lat": 51.5, "lon": -0.1, "height_m": 40, "operator_id": "GBR-1", "rssi": -55}]
    out = cs.format_remote_id({"json": False}, recs)
    assert "SN1" in out and "operator GBR-1" in out


# --- wardrive -----------------------------------------------------------------------------------------

def test_sightings_from_wifi_and_bt():
    wifi = {"aps": [{"bssid": "aa:bb", "ssid": "Net", "channel": 6, "security": "WPA2", "rssi": -50},
                    {"bssid": "no", "ssid": "x", "rssi": None}]}
    out = cs.sightings_from_wifi(wifi)
    assert out == [{"a": "aa:bb", "k": "wifi", "r": -50, "n": "Net", "ch": 6, "security": "WPA2"}]
    [passpoint] = cs.sightings_from_wifi({"aps": [dict(wifi["aps"][0], rcoi=["5A03BA0000"])]})
    assert passpoint["rcoi"] == ["5A03BA0000"]
    bt = {"devices": [{"addr": "cc:dd", "rssi": -70, "name": "Watch", "kind": "random",
                       "mfr_data": {"004c": "01"}}]}
    assert cs.sightings_from_bt(bt) == [{"a": "cc:dd", "k": "ble", "r": -70, "n": "Watch",
                                         "t": "random", "mfgr": 0x4C}]


def test_run_wardrive_feeds_survey():
    fed = []

    class FakeSurvey:
        rows = [1, 2]

        def heard(self, o):
            fed.append(o)

        def gps(self, tpv):
            pass

        def counts(self):
            return {"wifi": 1, "ble": 0, "bt": 0, "placed": 0, "open": 0, "wep": 0, "wpa": 1, "wpa3": 0}

    snaps = [{"aps": [{"bssid": "aa:bb", "ssid": "Net", "channel": 6, "security": "WPA2", "rssi": -50}]}]
    survey = cs.run_wardrive({"json": False}, iter(snaps), "wifi", survey=FakeSurvey())
    assert len(fed) == 1 and fed[0]["a"] == "aa:bb"
    out = cs.format_wardrive({"json": False}, survey)
    assert "1 Wi-Fi" in out and "2 rows" in out


# --- flock --------------------------------------------------------------------------------------------

def test_run_flock_feeds_both_radios():
    calls = {"ble": [], "wifi": []}

    class FakeWatch:
        def ble(self, dev):
            calls["ble"].append(dev["addr"])

        def wifi(self, row):
            calls["wifi"].append(row["bssid"])

        def hits(self, minimum=1):
            return [{"addr": "aa:bb", "level": "high", "source": "BLE", "why": [["match", 35]]}]

    feeds = {"wifi": iter([{"aps": [{"bssid": "11:22", "ssid": "S", "rssi": -40}]}]),
             "ble": iter([{"devices": [{"addr": "aa:bb", "rssi": -50}]}])}
    hits = cs.run_flock({"json": False}, feeds, watch=FakeWatch())
    assert calls == {"ble": ["aa:bb"], "wifi": ["11:22"]}
    assert "aa:bb" in cs.format_flock({"json": False}, hits)


def test_flock_and_wardrive_print_what_the_real_backends_give(capsys):
    """Through main() with the real Watch and Survey: only the two scan streams are stood in for."""
    deps = {"wifi_feed": lambda seconds: iter([{"t": 1.0, "aps": [
                {"bssid": "aa:bb:cc:00:11:22", "ssid": "Flock-ABCDEF", "channel": 6, "security": "WPA2", "rssi": -50.0}]}]),
            "bt_feed": lambda seconds: iter([{"t": 1.0, "devices": []}]), "gps_factory": lambda: None}
    assert cs.main(["--flock", "--seconds", "1"], deps) == 0
    out = capsys.readouterr().out
    assert "hotspot) (+60)" in out and "[[" not in out
    assert cs.main(["--wardrive", "--seconds", "1"], deps) == 0
    assert "Wardrive: 1 Wi-Fi, 0 BLE" in capsys.readouterr().out


# --- the scanner stream fails closed ------------------------------------------------------------------

class _FakeProc:
    def __init__(self, lines, rc=0, stderr=""):
        self._lines = list(lines)
        self.returncode = rc
        self._stderr = stderr
        self.stdout = self
        self.stderr = _Readable(stderr)
        self._killed = False

    def readline(self):
        return self._lines.pop(0) if self._lines else ""

    def fileno(self):
        return 0

    def poll(self):
        return self.returncode if not self._lines else None

    def terminate(self):
        self._lines = []

    def kill(self):
        self._killed = True


class _Readable:
    def __init__(self, text):
        self._text = text

    def read(self):
        return self._text


def test_scanner_snapshots_yields_then_stops(monkeypatch):
    import ops_agent.cli_sense as mod
    monkeypatch.setattr(mod, "subprocess", mod.subprocess)
    proc = _FakeProc(['{"devices": []}\n', '{"devices": [1]}\n'])

    # select always reports the stdout ready, and the clock advances past the deadline after two reads.
    import select
    monkeypatch.setattr(select, "select", lambda r, w, x, t: (r, [], []))
    # clock() is called once for the deadline, then twice per loop (the while check and the select timeout).
    ticks = iter([0.0, 0.1, 0.1, 0.2, 0.2, 100.0, 100.0, 100.0])
    snaps = list(mod.scanner_snapshots(["x"], 1, popen=lambda *a, **k: proc,
                                       clock=lambda: next(ticks), sleep=lambda s: None))
    assert snaps == [{"devices": []}, {"devices": [1]}]


def test_scanner_snapshots_classifies_busy(monkeypatch):
    import ops_agent.cli_sense as mod
    import select
    monkeypatch.setattr(select, "select", lambda r, w, x, t: ([], [], []))
    proc = _FakeProc([], rc=1, stderr="hci1 is busy: something else is scanning")
    with pytest.raises(cs.SenseError) as e:
        list(mod.scanner_snapshots(["x"], 1, popen=lambda *a, **k: proc,
                                   clock=_clock_once(), sleep=lambda s: None))
    assert e.value.code == cs.EXIT_BUSY


def _clock_once():
    ticks = iter([0.0, 100.0, 100.0])
    return lambda: next(ticks)


# --- dispatch through main ----------------------------------------------------------------------------

def test_main_unknown_flag_shows_help(capsys):
    rc = cs.main(["--nope"])
    assert rc == cs.EXIT_USAGE
    assert "listen only" in capsys.readouterr().err.lower()


def test_main_ble_adv_dispatch(monkeypatch, capsys):
    class FakeBleadv:
        @staticmethod
        def hint(p):
            return None

        @staticmethod
        def describe_hex(h):
            return []

    monkeypatch.setitem(__import__("sys").modules, "ops_agent.bleadv", FakeBleadv)
    monkeypatch.setattr(__import__("ops_agent"), "bleadv", FakeBleadv, raising=False)
    deps = {"bt_feed": lambda seconds, **k: iter([{"devices": []}])}
    rc = cs.main(["--ble-adv", "--seconds", "2"], deps=deps)
    assert rc == cs.EXIT_OK
    assert "No BLE advertisements" in capsys.readouterr().out


def test_main_traffic_reports_refusal_without_traceback(capsys):
    def make_capture(iface, subnet, authorised):
        raise cs.SenseError("refused: 8.8.8.0/24 is not a private network", cs.EXIT_ERROR)

    rc = cs.main(["--traffic", "--iface", "eth0", "--subnet", "8.8.8.0/24"],
                 deps={"make_capture": make_capture})
    assert rc == cs.EXIT_ERROR
    err = capsys.readouterr().err
    assert "refused" in err and "Traceback" not in err
