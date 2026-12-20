"""Only explicitly damaged presentation fields may borrow a previous value."""
import json

import pytest

from ops_gui import data


@pytest.mark.parametrize("key,value", [
    ("font", "Example"), ("accent", "#c0ffee"), ("background", "plain"), ("theme", "dark"),
])
def test_unrelated_save_preserves_recoverable_display_choice(tmp_path, key, value):
    path = tmp_path / "settings.json"
    backup = tmp_path / "settings.json.last-good"
    assert data.save_settings({key: value, "refresh_s": 5}, path)
    good = backup.read_bytes()
    damaged = {key: 42, "refresh_s": 10, "extra": {"new": True}}
    path.write_text(json.dumps(damaged))
    recovered = data.load_settings(path)
    assert recovered == {**damaged, key: value}
    assert backup.read_bytes() == good and json.loads(path.read_text()) == damaged
    changed = "theme" if key != "theme" else "background"
    recovered[changed] = "light" if changed == "theme" else "black"
    assert data.save_settings(recovered, path)
    assert json.loads(path.read_text()) == json.loads(backup.read_text()) == recovered


def test_missing_and_explicit_reset_choices_stay_removed(tmp_path):
    path = tmp_path / "settings.json"
    assert data.save_settings({"font": "Old", "theme": "dark", "accent": "#abc", "background": "plain",
                               "online_album_art": True, "saver_on": True, "refresh_s": 5, "unknown": True}, path)
    path.write_text(json.dumps({"font": "", "accent": [], "background": "black", "online_album_art": {},
                                "saver_on": None, "refresh_s": "bad"}))
    assert data.load_settings(path) == {"font": "", "accent": "#abc", "background": "black"}


@pytest.mark.parametrize("bad", [
    '{"font":false,"background":[],"theme":3,"accent":{}}',
    '{"font":"Bad\\u0000Name","background":"invalid","theme":"unknown","accent":"xyz"}',
    '{"font":"One","font":"Two"}', "broken",
])
def test_bad_recovery_values_never_fill_in_damaged_fields(tmp_path, bad):
    path = tmp_path / "settings.json"
    path.write_text('{"font":42,"theme":false,"accent":[],"background":null,"refresh_s":10}')
    (tmp_path / "settings.json.last-good").write_text(bad)
    assert data.load_settings(path) == {"refresh_s": 10}
