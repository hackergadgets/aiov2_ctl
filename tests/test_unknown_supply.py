"""Only injected telemetry and status dependencies. No board, firmware or service reads."""
import pytest

import aiov2_ctl as installed
from aio_controller import status as modular, telemetry
from ops_gui import data


@pytest.fixture(params=[(installed, installed), (modular, telemetry)], ids=["installed", "modules"])
def source(request, monkeypatch):
    status, readings = request.param
    meter = readings.Telemetry
    monkeypatch.setattr(meter, "battery_v_i_w", lambda: dict(voltage=3.35, current=-0.25, power=0.84))
    monkeypatch.setattr(meter, "battery_status", lambda: "Discharging")
    monkeypatch.setattr(meter, "battery_capacity", lambda: 5)
    monkeypatch.setattr(meter, "_read_int", lambda path: None)
    monkeypatch.setattr(readings, "battery_path", lambda: "/synthetic")
    monkeypatch.setattr(status.GpioController, "rail_state", lambda pin: "off")
    for name, result in (("read_throttled", 0), ("read_safe_shutdown", False), ("uptime_seconds", 600),
                         ("read_load_shed", False), ("blackbox_unclean", None), ("detect_companions", [])):
        monkeypatch.setattr(status, name, lambda value=result: value)
    return status, readings


def test_unknown_supply_is_not_reported_as_battery_or_mains(source, monkeypatch):
    status, readings = source
    reports = []
    for online, expected in [(True, "AC"), (None, "unknown"), (False, "BAT"), (None, "unknown"), (True, "AC")]:
        monkeypatch.setattr(readings.Telemetry, "ac_online", lambda value=online: value)
        snap = status.status_data()
        assert snap["power"]["source"] == expected
        assert data.on_battery(snap) is (online is False)
        if online is None:
            assert "unknown" in snap["power"]["mode"].lower()
            assert readings.Telemetry.power_summary()["source"] == "BAT"
        reports.append(snap["battery_guard"])
    for index in (1, 3):
        assert reports[index]["charger"] is False
        assert reports[index]["warning"] == reports[2]["warning"] != "ok"


def test_unknown_supply_in_all_text_views(source, monkeypatch, capsys):
    status, readings = source
    monkeypatch.setattr(readings.Telemetry, "ac_online", lambda: None)
    monkeypatch.setattr(status.GpioController, "get_pin_state", lambda pin: (False, "unknown"))
    monkeypatch.setattr(status, "companions_summary_line", lambda rows: "")
    monkeypatch.setattr(status, "print_firmware_power", lambda word: None)

    def interrupt(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(status.time, "sleep", interrupt)
    for show, expected in [(status.show_status, "Source    : unknown"),
                           (status.show_power_live, "Source: unknown"), (status.show_watch, "Src:unknown")]:
        show()
        text = capsys.readouterr().out
        assert expected in text and "Battery powering system" not in text
