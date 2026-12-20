"""Tests for ops_gui.satpass_panel's pure helpers: pass formatting, the downlink lookup, the empty state
and the tune-message degrade path. No Qt widget and no live radio are built here."""
from ops_gui import satpass_panel


# A minimal pass dict in the shape ops_agent.satpass.passes() returns.
def _pass(**over):
    p = {"sat": "AO-91", "norad": 43017, "aos": 1000, "tca": 1300, "los": 1600,
         "max_el": 42.4, "az_aos": 200, "az_tca": 270, "az_los": 20, "secs": 600,
         "id": "43017-1000"}
    p.update(over)
    return p


def test_pass_direction_is_a_compass_phrase():
    assert satpass_panel.pass_direction(_pass(az_aos=200, az_los=20)) == "S to N"


def test_pass_row_before_and_on_now():
    before = satpass_panel.pass_row(_pass(aos=1600, los=2200), now=1000)
    assert before["name"] == "AO-91"
    assert before["on_now"] is False
    assert before["when"].startswith("in ")
    assert before["elevation"] == "up to 42 deg"
    assert before["direction"] == "S to N"

    live = satpass_panel.pass_row(_pass(aos=900, los=1600), now=1000)
    assert live["on_now"] is True
    assert live["when"] == "on now"


def test_downlink_lookup_known_and_unknown():
    assert satpass_panel.downlink_hz(_pass(norad=43017)) == 145960000
    assert abs(satpass_panel.downlink_mhz(_pass(norad=43017)) - 145.96) < 1e-6
    assert satpass_panel.downlink_hz(_pass(norad=99999)) is None
    assert satpass_panel.downlink_mhz(_pass(norad=99999)) is None


def test_upcoming_drops_finished_and_sorts():
    a = _pass(aos=3000, los=3600, id="a")
    b = _pass(aos=1200, los=1800, id="b")
    done = _pass(aos=100, los=500, id="done")
    out = satpass_panel.upcoming([a, b, done], now=1000)
    assert [p["id"] for p in out] == ["b", "a"]


def test_empty_state_message_order():
    assert "GPS fix" in satpass_panel.empty_state_text(False, False, False)
    assert "orbit data" in satpass_panel.empty_state_text(True, False, False)
    assert "degrees" in satpass_panel.empty_state_text(True, True, False)
    assert satpass_panel.empty_state_text(True, True, True) == ""


def test_tune_message_degrades():
    p = _pass()
    # no known downlink
    did, msg = satpass_panel.tune_message(p, None, has_sdr=True, sdr_active=True)
    assert did is False and "no listed" in msg
    # no SDR present
    did, msg = satpass_panel.tune_message(p, 145.96, has_sdr=False, sdr_active=False)
    assert did is False and "No SDR" in msg
    # SDR present but asleep
    did, msg = satpass_panel.tune_message(p, 145.96, has_sdr=True, sdr_active=False)
    assert did is False and "power up" in msg
    # all good
    did, msg = satpass_panel.tune_message(p, 145.96, has_sdr=True, sdr_active=True)
    assert did is True and "145.960 MHz" in msg


def test_downlink_label_and_missing_norad():
    assert satpass_panel.downlink_label(_pass()) == "RX 145.960 MHz"
    assert satpass_panel.downlink_label({}) == "No listed downlink"


def test_offset_carries_only_for_the_same_pass():
    assert satpass_panel.carried_offset_hz("a", 1500.0, "a") == 1500.0
    assert satpass_panel.carried_offset_hz("a", 1500.0, "b") == 0.0
    assert satpass_panel.carried_offset_hz(None, 1500.0, None) == 0.0


def test_visible_passes_filters_and_sorts_with_stable_ties():
    unknown = _pass(norad=999, aos=1100, id="unknown")
    uhf = _pass(norad=27607, aos=1200, id="uhf")
    vhf = _pass(norad=43017, aos=1300, id="vhf")
    same = _pass(norad=43017, aos=1400, id="same")
    done = _pass(los=999, id="done")
    passes = [same, vhf, done, unknown, uhf]

    def ids(filter_by="all", sort_by="time"):
        return [p["id"] for p in satpass_panel.visible_passes(passes, 1000, filter_by, sort_by)]

    assert ids() == ["unknown", "uhf", "vhf", "same"]
    assert ids("receivable") == ["uhf", "vhf", "same"]
    assert ids("unknown") == ["unknown"]
    assert ids(sort_by="receivable") == ["uhf", "vhf", "same", "unknown"]
    assert ids(sort_by="frequency") == ["vhf", "same", "uhf", "unknown"]
    assert ids("receivable", "frequency") == ["vhf", "same", "uhf"]
    assert satpass_panel.visible_passes([unknown], 1000, "receivable") == []
    assert passes == [same, vhf, done, unknown, uhf]


def test_unreadable_schedule_blocks_tuning(tmp_path):
    from types import SimpleNamespace
    from ops_agent import capture_schedule

    path = tmp_path / "captures.json"
    path.write_text("{")
    schedule = capture_schedule.Schedule(str(path))
    assert "Cannot verify" in satpass_panel.recording_block(SimpleNamespace(), schedule, 1234)
