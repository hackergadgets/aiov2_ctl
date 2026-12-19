import csv
import io
import os
import stat

from ops_agent import wardrive16 as w

FIX = {"mode": 3, "lat": 53.38, "lon": -1.47, "alt": 80.0, "eph": 4.2}


def test_channels():
    assert w.channel_of(2412) == 1 and w.channel_of(2484) == 14 and w.channel_of(5180) == 36
    assert w.channel_of(5955) == 1 and w.channel_of(5935) == 2 and w.channel_of(6115) == 33
    assert w.channel_of(1234) is None and w.channel_of("x") is None
    assert w.band_of(2484) == "2.4" and w.band_of(5180) == "5" and w.band_of(5955) == "6"
    assert w.frequency_of(14) == 2484 and w.frequency_of(36) == 5180
    assert w.frequency_of(37, "6") == 6135 and w.frequency_of(2, "6 GHz") == 5935
    assert w.frequency_of(36, "6") != w.frequency_of(36)


def test_auth():
    x = {"sec": {"RSN": {"Pairwise ciphers": "CCMP", "Authentication suites": "PSK SAE"}}, "wps": True}
    assert w.auth_mode(x) == "[WPA2-PSK-CCMP][WPA3-SAE-CCMP][WPS][ESS]"
    assert w.auth_mode({"cap": "ESS Privacy"}) == "[WEP][ESS]"
    assert w.auth_mode({}) == "[ESS]"
    assert w.ble_auth("ble") == "Misc [LE]" and w.ble_auth("x", True) == "Misc [BT]"


def _parse(text):
    lines = text.splitlines()
    assert lines[0].startswith("WigleWifi-1.6,")
    return list(csv.reader(io.StringIO("\n".join(lines[1:]))))


def test_rows_dedup_and_types(tmp_path):
    s = w.Survey(now=0)
    assert not s.heard({"a": "AA:BB:CC:00:00:01", "k": "wifi", "r": -60, "f": 5955}, now=1)  # no fix
    s.gps(FIX, now=1)
    assert s.heard({"a": "AA:BB:CC:00:00:01", "k": "wifi", "r": -60, "ch": 37, "band": "6",
                    "n": "Lab,\"6\"", "security": "WPA3", "rcoi": ["5A03BA"]}, now=2)
    assert not s.heard({"a": "aa:bb:cc:00:00:01", "k": "wifi", "r": -58}, now=3)       # same spot, not better
    assert s.heard({"a": "aa:bb:cc:00:00:01", "k": "wifi", "r": -50}, now=4)           # 6 dB better
    assert s.heard({"a": "11:22:33:44:55:66", "k": "ble", "r": -70, "mfgr": 76}, now=4)
    assert s.heard({"a": "11:22:33:44:55:77", "k": "bt", "r": -70}, now=4)
    rows = _parse(s.csv_text())
    assert tuple(rows[0]) == w.COLUMNS
    r = rows[1]
    assert r[1] == 'Lab,"6"' and r[4] == "37" and r[5] == "6135" and r[11] == "5A03BA" and r[13] == "WIFI"
    assert r[9] == "80.0" and r[10] == "4.2"
    assert rows[3][4] == "0" and rows[3][5] == "" and rows[3][12] == "76" and rows[3][13] == "BLE"
    assert rows[4][2] == "Misc [BT]" and rows[4][13] == "BT"
    s.gps({"mode": 2, "lat": 53.381, "lon": -1.47}, now=5)                            # about 111 m on
    assert s.heard({"a": "11:22:33:44:55:66", "k": "ble", "r": -80}, now=5)
    assert s.counts()["6ghz"] == 1 and s.counts()["wpa3"] == 1


def test_checkpoint_recover_save(tmp_path):
    d = str(tmp_path / "caps")
    s = w.Survey(now=0)
    s.gps(FIX, now=0)
    s.heard({"a": "aa:bb:cc:00:00:02", "k": "wifi", "r": -40, "f": 2484}, now=1)
    p = s.checkpoint(d)
    assert p and stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
    r = w.Survey.recover(d)
    assert r is not None and r.rows == [list(x) for x in s.rows]
    r.gps(FIX, now=2)
    assert not r.heard({"a": "aa:bb:cc:00:00:02", "k": "wifi", "r": -40}, now=2)         # dedup state survived
    out1, out2 = r.save(d, now=0), r.save(d, now=0)
    assert out1 != out2 and stat.S_IMODE(os.stat(out1).st_mode) == 0o600
    assert _parse(open(out1).read())[1][4] == "14"
    assert not os.path.exists(w.Survey.recovery_path(d))
    assert w.Survey.from_state({"kind": "other"}) is None
    with open(w.Survey.recovery_path(d), "w") as fh:
        fh.write("{half")
    assert w.Survey.recover(d) is None
