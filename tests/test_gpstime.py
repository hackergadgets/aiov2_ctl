import types
import pytest
from ops_agent import gpstime as g

TRACK = """Reference ID    : 50505300 (PPS)
Stratum         : 1
Ref time (UTC)  : Fri Dec 18 10:00:00 2026
System time     : 0.000001234 seconds slow of NTP time
Last offset     : -0.000000500 seconds
RMS offset      : 0.000002000 seconds
Frequency       : 12.345 ppm fast
Residual freq   : +0.001 ppm
Skew            : 0.050 ppm
Root delay      : 0.000000001 seconds
Root dispersion : 0.000010000 seconds
Update interval : 16.0 seconds
Leap status     : Normal
"""
SRC = """MS Name/IP address         Stratum Poll Reach LastRx Last sample
===============================================================================
#- GPS                           0   4   377    12   +120ms[ +120ms] +/-  200ms
#* PPS                           0   4   377    13   -250ns[ -300ns] +/-  1100ns
^? 192.168.1.1                   2   6     1    40   +1.5ms[ +1.5ms] +/-   20ms
"""

def test_fragment_pps_and_allow():
    t = g.build_fragment("/dev/pps0", ["192.168.4.7/24"])
    assert "noselect" in t and "refclock PPS /dev/pps0 refid PPS lock GPS prefer" in t
    assert "allow 192.168.4.0/24" in t

def test_fragment_no_pps_and_bad_cidr():
    t = g.build_fragment()
    assert "SHM 1" in t and "noselect" not in t and "allow" not in t
    with pytest.raises(ValueError):
        g.build_fragment(allow_networks=["nonsense"])

def test_tracking():
    r = g.parse_tracking(TRACK)
    assert r["ref_name"] == "PPS" and r["stratum"] == 1
    assert r["offset_s"] == pytest.approx(-1.234e-6) and r["frequency_ppm"] == 12.345
    assert r["leap_status"] == "Normal"

def test_sources_and_summary():
    s = g.parse_sources(SRC)
    assert [x["name"] for x in s] == ["GPS", "PPS", "192.168.1.1"]
    assert s[1]["state_name"] == "selected" and s[1]["offset_s"] == pytest.approx(-300e-9)
    assert s[0]["reach"] == 255 and s[2]["mode_name"] == "server"
    assert g.summarise(g.parse_tracking(TRACK), s).startswith("Synchronised to PPS (GPS)")
    assert g.summarise({}, []) == "Not synchronised"

def test_adapters():
    nets = g.adapter_networks({"wlan0": ["192.168.4.1/24", "fe80::1/64"], "lo": ["127.0.0.1/8"]})
    assert nets == {"wlan0": ["192.168.4.0/24"]}
    assert g.allow_list(nets, ["wlan0", "eth0"]) == ["192.168.4.0/24"]

def test_apply_and_status_with_mock():
    calls = []
    def run(argv, inp=None):
        calls.append((argv, inp))
        out = TRACK if argv[-1] == "tracking" else SRC
        return types.SimpleNamespace(returncode=0, stdout=out, stderr="")
    assert g.apply_fragment("x\n", run)[0]
    assert calls[0] == (["sudo", "-n", "tee", g.FRAGMENT_PATH], "x\n")
    assert calls[1][0][-2:] == ["restart", "chrony"]
    assert g.read_status(run)[0]["stratum"] == 1
    fail = lambda argv, inp=None: types.SimpleNamespace(returncode=1, stdout="", stderr="denied")
    ok, msg = g.apply_fragment("x", fail)
    assert not ok and "denied" in msg
    def missing(argv, inp=None):
        raise FileNotFoundError
    assert g.read_status(missing) == ({}, [])
    assert g.remove_fragment(run)[0]


IP_JSON = """[{"ifname":"lo","addr_info":[{"family":"inet","local":"127.0.0.1","prefixlen":8}]},
{"ifname":"wlan0","addr_info":[{"family":"inet","local":"192.168.4.1","prefixlen":24},
{"family":"inet6","local":"fe80::1","prefixlen":64}]},
{"ifname":"eth0","addr_info":[]}]"""


def test_parse_ip_and_networks():
    addrs = g.parse_ip_addr_json(IP_JSON)
    assert addrs["wlan0"] == ["192.168.4.1/24", "fe80::1/64"]
    assert g.adapter_networks(addrs) == {"wlan0": ["192.168.4.0/24"]}
    assert g.parse_ip_addr_json("not json") == {}


def test_read_adapter_networks_runner():
    run = lambda argv: types.SimpleNamespace(stdout=IP_JSON, returncode=0)
    assert g.read_adapter_networks(run) == {"wlan0": ["192.168.4.0/24"]}
    def boom(argv):
        raise OSError("no ip")
    assert g.read_adapter_networks(boom) == {}


def test_serve_choice_toggle_and_fragment():
    prefs = g.toggle_adapter({"other": 1}, "wlan0")
    assert g.chosen_adapters(prefs) == ["wlan0"] and prefs["other"] == 1
    assert g.chosen_adapters(g.toggle_adapter(prefs, "wlan0")) == []
    assert g.chosen_adapters({g.SERVE_PREF: "junk"}) == []
    nets = {"wlan0": ["192.168.4.0/24"]}
    assert "allow 192.168.4.0/24" in g.build_fragment(None, g.allow_list(nets, ["wlan0", "usb0"]))
    assert g.serve_text([], nets) == "Next Apply: no NTP client networks"
    assert g.serve_text(["wlan0", "usb0"], nets) == "Select just one adapter before applying: wlan0 (192.168.4.0/24); usb0 (no address)"


def test_no_wildcards_or_unreviewed_networks():
    for net in ("0.0.0.0/0", "::/0", "224.0.0.0/4"):
        with pytest.raises(ValueError):
            g.build_fragment(allow_networks=[net])
    assert not g.adapter_networks({"vpn": ["10.0.0.1/0", "::/0"]})
    reviewed = {"usb0": ["192.168.4.0/24"], "eth0": ["10.0.0.0/8"]}
    fragment = g.checked_fragment(["usb0"], reviewed, reviewed)
    assert "allow 192.168.4.0/24" in fragment and "10.0.0.0" not in fragment
    assert "binddevice usb0" in fragment
    assert "allow" not in g.checked_fragment([], reviewed, {})
    for current in ({}, {"usb0": ["192.168.0.0/16"]}):
        with pytest.raises(ValueError):
            g.checked_fragment(["usb0"], reviewed, current)


def test_apply_is_gated_confirmed_and_rechecked(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QApplication, QCheckBox, QMessageBox
    from ops_gui import gps_panel
    from ops_agent import preferences
    import threading
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("HOME", str(tmp_path))
    win = types.SimpleNamespace(theme="dark", snap=None, flag=lambda key: False)
    panel, _, _ = gps_panel.build_panel(win, QCheckBox)
    live = panel.live
    calls, prompts = [], []
    nets = {"usb0": ["192.168.4.0/24"]}
    monkeypatch.setattr(preferences, "load_preferences", lambda: {g.SERVE_PREF: ["usb0"]})
    monkeypatch.setattr(g, "detect_pps", lambda: None)
    monkeypatch.setattr(g, "read_adapter_networks", lambda: nets)
    monkeypatch.setattr(g, "read_fragment", lambda: None)
    monkeypatch.setattr(g, "read_status", lambda: ({}, []))
    monkeypatch.setattr(g, "apply_fragment", lambda text: (calls.append(text) is None, "mock"))
    monkeypatch.setattr(threading.Thread, "start", lambda thread: thread.run())
    answer = QMessageBox.StandardButton.No
    def ask(parent, title, prompt, buttons, default):
        assert default == QMessageBox.StandardButton.No
        prompts.append(prompt)
        return answer
    monkeypatch.setattr(QMessageBox, "question", ask)
    live.show_serve_networks(nets)
    live.apply_gpstime()
    assert not prompts and not calls
    win.flag = lambda key: True
    live.apply_gpstime()
    assert "192.168.4.0/24" in prompts[-1] and not calls
    answer = QMessageBox.StandardButton.Yes
    nets = {"usb0": ["10.0.0.0/8"]}
    live.apply_gpstime()
    assert not calls and "changed" in live.gpstime_label.text()
    assert "192.168.4.0/24" not in live.serve_label.text()
    assert "10.0.0.0/8" in live.serve_label.text()
    assert live._gpstime_nets == nets
    live.apply_gpstime()
    assert len(calls) == 1 and "allow 10.0.0.0/8" in calls[0]
    assert "binddevice usb0" in calls[0]
    monkeypatch.setattr(preferences, "load_preferences", lambda: {})
    existing = {"adapter": "usb0", "networks": nets["usb0"], "pps": None}
    monkeypatch.setattr(g, "read_fragment", lambda: existing)
    live.show_serve_networks(nets)
    assert "On disk: gpsd, usb0" in live.serve_label.text()
    assert "Next Apply: no NTP client networks" in live.serve_label.text()
    answers = iter([QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No])
    monkeypatch.setattr(QMessageBox, "question", lambda *args: next(answers))
    live.apply_gpstime()
    assert len(calls) == 1
    panel.deleteLater()
    app.processEvents()


def test_pps_input_rejects_files_and_unreviewed_values(tmp_path):
    fake = tmp_path / "pps0"
    fake.touch()
    assert not g.detect_pps(fake)
    for value in ("other", "/dev/pps0\ninvalid"):
        with pytest.raises(ValueError):
            g.build_fragment(pps_device=value)
    with pytest.raises(ValueError):
        g.build_fragment(nmea_offset=float("nan"))


def test_unavailable_or_contradictory_tracking():
    from ops_gui import gps_panel
    rows = g.parse_sources(SRC)
    for tracking in ({"leap_status": "Not synchronised"}, {"stratum": 0}, {"stratum": 16}):
        assert not g.selected_source(tracking, rows)
        assert "Not synchronised" in g.summarise(tracking, rows)
        assert "Not synchronised" in gps_panel.gpstime_readout(tracking, rows)
    rows[1]["name"] = "RTC"
    assert "reference clock" in gps_panel.gpstime_readout({"stratum": 2}, rows)
    failed = lambda argv: types.SimpleNamespace(returncode=1, stdout=TRACK if argv[-1] == "tracking" else SRC)
    assert g.read_status(failed) == ({}, [])


def test_restart_failure_distinguishes_an_already_written_fragment():
    def fake(argv, inp=None):
        return types.SimpleNamespace(returncode=int(inp is None), stderr="mock error")

    ok, message = g.apply_fragment(g.build_fragment(), runner=fake)
    assert not ok and "Fragment written" in message and "restart failed" in message


def test_direct_pps_review_and_recheck(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QApplication, QCheckBox, QMessageBox
    from ops_gui import gps_panel
    from ops_agent import preferences
    import threading

    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("HOME", str(tmp_path))
    win = types.SimpleNamespace(theme="dark", snap=None, flag=lambda key: False)
    panel, _, _ = gps_panel.build_panel(win, QCheckBox)
    live = panel.live
    calls, prompts, nets = [], [], []
    monkeypatch.setattr(preferences, "load_preferences", lambda: {})
    monkeypatch.setattr(g, "read_adapter_networks", lambda: nets.append("read") or {})
    monkeypatch.setattr(g, "read_fragment", lambda: None)
    monkeypatch.setattr(g, "read_status", lambda: ({}, []))
    monkeypatch.setattr(g, "apply_fragment", lambda text: (calls.append(text) is None, "mock"))
    monkeypatch.setattr(threading.Thread, "start", lambda thread: thread.run())
    monkeypatch.setattr(QMessageBox, "question",
                        lambda parent, title, prompt, *a: prompts.append(prompt) or QMessageBox.StandardButton.Yes)
    devices = iter([None, g.PPS_DEVICE, None, g.PPS_DEVICE, g.PPS_DEVICE])
    monkeypatch.setattr(g, "detect_pps", lambda: next(devices))
    try:
        live.refresh_gpstime()
        assert not nets and live.use_pps.isHidden()
        win.flag = lambda key: True
        live.sync_gpstime_gate()
        assert not live.use_pps.isChecked()
        live.apply_gpstime()
        assert "SHM 1" in calls.pop() and "/dev/pps0" not in prompts.pop()
        live.use_pps.setChecked(True)
        live.apply_gpstime()
        assert not calls and not prompts and "No /dev/pps0" in live.gpstime_label.text()
        live.apply_gpstime()
        assert not calls and "changed" in live.gpstime_label.text()
        live.apply_gpstime()
        assert "PPS /dev/pps0" in calls.pop() and "/dev/pps0" in prompts[-1]
        assert live.gpstime_refresh_b.isEnabled()
    finally:
        panel.deleteLater()
        app.processEvents()


def test_single_interface_binding_and_legacy_choices(tmp_path):
    nets = {"eth0": ["192.168.7.0/24", "fd00:1::/64"], "usb0": ["10.10.0.0/16"]}
    selected = ["eth0", "usb0"]
    with pytest.raises(ValueError, match="only one"):
        g.checked_fragment(selected, nets, nets)
    assert selected == ["eth0", "usb0"]
    for name in ["lo", "eth 0", "eth0\nother", "a" * 16, "usb0#"]:
        with pytest.raises(ValueError):
            g.checked_fragment([name], {name: nets["eth0"]}, {name: nets["eth0"]})
    path = tmp_path / "example.conf"
    assert g.read_fragment(path) is None
    path.write_text(g.checked_fragment(["eth0"], nets, nets))
    assert "binddevice eth0\n" in path.read_text()
    old = g.read_fragment(path)
    assert old["networks"] == nets["eth0"] and old["adapter"] == "eth0"
    assert "On disk" in g.fragment_text(old) and "fd00:1::/64" in g.fragment_text(old)
    assert g.preserve_clients(old) == path.read_text()
    path.write_text(g.build_fragment(allow_networks=nets["usb0"]))
    old = g.read_fragment(path)
    assert old["adapter"] is None and "no device binding" in g.fragment_text(old)
    assert g.preserve_clients(old) == path.read_text()


def test_refuse_nonstandard_client_fragment(tmp_path):
    path = tmp_path / "example.conf"
    for text in ("", "user managed\n", g.build_fragment() + "allow all\n",
                 g.build_fragment() + "allow 192.168.1.6/24\n", g.build_fragment() + "deny 10.0.0.0/8\n"):
        path.write_text(text)
        with pytest.raises(ValueError):
            g.read_fragment(path)
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(OSError):
        g.read_fragment(link)


def test_inactive_and_unusable_addresses_stay_out_of_selection():
    data = """[{"ifname":"usb0","operstate":"DOWN","addr_info":[{"local":"10.0.0.1","prefixlen":24}]},
               {"ifname":"eth0","addr_info":[{"local":"fd00::1","prefixlen":64,"tentative":true},
               {"local":"10.2.0.3","prefixlen":24},{"local":"10.2.0.4","prefixlen":24}]}]"""
    assert g.adapter_networks(g.parse_ip_addr_json(data)) == {"eth0": ["10.2.0.0/24"]}


def test_missing_tracking_or_contradictory_selection_never_confirms_lock():
    def run(argv):
        return types.SimpleNamespace(returncode=0, stdout=SRC if argv[-1] == "sources" else "")

    assert g.read_status(run) == ({}, [])
    rows = g.parse_sources(SRC)
    tracking = g.parse_tracking(TRACK)
    assert not g.selected_source({}, rows)
    assert not g.selected_source({**tracking, "ref_name": "GPS"}, rows)
    assert not g.selected_source(tracking, rows + [rows[1]])
    assert not g.selected_source(tracking, [{**rows[1], "reach": 0}])


def test_clock_snapshot_expires_without_polling_or_erasing_errors(tmp_path, monkeypatch):
    import threading
    from PyQt6.QtWidgets import QApplication, QCheckBox
    from ops_gui import gps_panel

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(g, "read_fragment", lambda: None)
    monkeypatch.setattr(g, "read_status", lambda: (g.parse_tracking(TRACK), g.parse_sources(SRC)))
    monkeypatch.setattr(g, "read_adapter_networks", lambda: pytest.fail("unexpected adapter read"))
    monkeypatch.setattr(threading.Thread, "start", lambda thread: thread.run())
    app = QApplication.instance() or QApplication([])
    panel, _, _ = gps_panel.build_panel(types.SimpleNamespace(theme="dark", snap=None, flag=lambda key: False),
                                       QCheckBox)
    try:
        page = panel.live
        page.refresh_gpstime()
        assert "stratum 1" in page.gpstime_label.text()
        assert page.gpstime_expiry.isActive() and page.gpstime_expiry.interval() == 60000
        page.gpstime_expiry.timeout.emit()
        assert "expired" in page.gpstime_label.text() and "stratum" not in page.gpstime_label.text()
        page.refresh_gpstime()
        page.show_gpstime("failed")
        assert not page.gpstime_expiry.isActive()
    finally:
        panel.deleteLater()
        app.processEvents()


def test_adapter_menu_rejects_stale_selection(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QApplication, QCheckBox, QMenu
    from ops_gui import gps_panel
    from ops_agent import preferences

    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("HOME", str(tmp_path))
    win = types.SimpleNamespace(theme="dark", snap=None, flag=lambda key: True)
    prefs = {g.SERVE_PREF: ["usb0"]}
    saved = []
    monkeypatch.setattr(preferences, "load_preferences", lambda: prefs.copy())
    monkeypatch.setattr(preferences, "save_preferences", lambda value: saved.append(value) or True)
    monkeypatch.setattr(g, "read_fragment", lambda: None)

    def pick(menu, point):
        action = next(a for a in menu.actions() if a.data() == "usb0")
        assert action.isChecked()
        prefs[g.SERVE_PREF] = ["eth0"]
        return action

    monkeypatch.setattr(QMenu, "exec", pick)
    panel, _, _ = gps_panel.build_panel(win, QCheckBox)
    try:
        live = panel.live
        live.show_serve_networks({"usb0": ["192.168.4.0/24"], "eth0": ["192.168.5.0/24"]})
        live.pick_serve_adapter()
        assert not saved
        assert "changed" in live.gpstime_label.text()
        assert "eth0" in live.serve_label.text() and "usb0" not in live.serve_label.text()
    finally:
        panel.deleteLater()
        app.processEvents()
