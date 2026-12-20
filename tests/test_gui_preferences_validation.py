"""Only temporary desktop settings files."""
import pytest

from ops_gui import data


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity", "1e9999"])
def test_damaged_numbers_never_replace_a_good_backup(tmp_path, token):
    path = tmp_path / "settings.json"
    backup = tmp_path / "settings.json.last-good"
    original = {"theme": "light", "iphone_charge_control": False, "extension": {"enabled": True}}
    assert data.save_settings(original, path)
    good = backup.read_bytes()
    raw = ('{"iphone_charge_control":' + token + ',"refresh_s":' + token + '}').encode()
    path.write_bytes(raw)
    assert data.load_settings(path) == original
    assert backup.read_bytes() == good
    assert (tmp_path / "settings.json.corrupt").read_bytes() == raw
    backup.write_bytes(raw)
    assert data.load_settings(path) == {}


def test_invalid_save_and_coercion_leave_both_settings_files_intact(tmp_path):
    path = tmp_path / "settings.json"
    backup = tmp_path / "settings.json.last-good"
    assert data.save_settings({"theme": "dark"}, path)
    good = path.read_bytes()
    assert not data.save_settings({"unknown": [float("nan")]}, path)
    assert path.read_bytes() == backup.read_bytes() == good
    path.write_text('{"theme":"light","refresh_s":"1e9999"}')
    assert data.load_settings(path) == {"theme": "light"}
    assert backup.read_bytes() == good


@pytest.mark.parametrize("raw", [
    b'{"theme":"dark","theme":"light"}',
    b'{"extension":[{"enabled":false,"enabled":true}]}',
    br'{"theme":"dark","th\u0065me":"light"}',
])
def test_duplicate_keys_never_replace_a_good_backup(tmp_path, raw):
    path = tmp_path / "settings.json"
    backup = tmp_path / "settings.json.last-good"
    original = {"theme": "dark", "refresh_s": 11}
    assert data.save_settings(original, path)
    good = backup.read_bytes()
    path.write_bytes(raw)
    assert data.load_settings(path) == original
    assert backup.read_bytes() == good
    assert (tmp_path / "settings.json.corrupt").read_bytes() == raw
    backup.write_bytes(raw)
    assert data.load_settings(path) == {}


def test_keys_that_collide_after_json_encoding_do_not_replace_settings(tmp_path):
    path = tmp_path / "settings.json"
    backup = tmp_path / "settings.json.last-good"
    assert data.save_settings({"theme": "dark"}, path)
    good = path.read_bytes()
    assert not data.save_settings({"extension": {1: "one", "1": "other"}}, path)
    assert path.read_bytes() == backup.read_bytes() == good
