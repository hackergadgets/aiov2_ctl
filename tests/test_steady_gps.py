"""Fixing gpsd at the receiver's speed (#556). The system file is a temporary one and no service is touched."""
import pytest

import aiov2_ctl as a


@pytest.fixture
def dropin(tmp_path, monkeypatch):
    def write(where, text):
        path.parent.mkdir(exist_ok=True)
        return path.write_text(text) > 0
    path, calls = tmp_path / "gpsd.service.d" / "aiov2-speed.conf", []
    monkeypatch.setattr(a, "GPS_SPEED_DROPIN_PATH", str(path))
    monkeypatch.setattr(a, "call_command", lambda argv, **kw: calls.append(argv[1:]) or 0)
    monkeypatch.setattr(a, "_write_system_file", write)
    monkeypatch.setattr(a, "verify_unit", lambda text, kind: (True, ""))
    return path, calls


def test_on_and_off_again(dropin):
    path, calls = dropin
    assert a._act_gps_speed({}, {}) == ("done", "")
    assert 'Environment="OPTIONS=-s 9600 -f 8N1"' in path.read_text()
    assert calls == [["daemon-reload"], ["try-restart", "gpsd.service"]]        # never started if it was stopped
    assert a._act_gps_speed({}, {}) == ("already", "")
    assert a._un_gps_speed({}, {}) == ("done", "") and not path.parent.exists()
    assert a._un_gps_speed({}, {}) == ("already", "")


def test_a_file_someone_changed_is_left_alone(dropin):
    path, _ = dropin
    path.parent.mkdir()
    path.write_text("mine")
    assert a._un_gps_speed({}, {})[0] == "note" and path.read_text() == "mine"


def test_another_setting_in_the_same_folder_stays(dropin):
    path, _ = dropin
    a._act_gps_speed({}, {})
    other = path.with_name("mine.conf")
    other.write_text("mine")
    assert a._un_gps_speed({}, {})[0] == "done" and other.exists()


def test_it_is_a_choice_that_brings_gpsd_with_it():
    row = a.feature_row("gpsspeed")
    assert not row["default"] and "gpsspeed" not in a.default_features()
    assert "gps" in a.resolve_features(["gpsspeed"])
    assert a.feature_installed("gpsspeed", {"present": {"gps-speed"}}) == "yes"
    assert a.feature_installed("gpsspeed", {"present": set()}) == "no"
