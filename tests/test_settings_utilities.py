"""The Settings utility calculations and existing tool index entry."""
import string

import pytest

from ops_gui import settings_sections, settings_ui, tool_index


def test_antenna_calculation_reuses_sdr_lengths():
    assert settings_sections.antenna_calculation("100") == pytest.approx({
        "quarter": 0.7125, "half": 1.425, "five_eighths": 1.781,
    })
    for value in (None, "", "abc", 0, -100, float("nan"), float("inf"), "1e-320"):
        assert settings_sections.antenna_calculation(value) is None


@pytest.mark.parametrize("symbols", [True, False])
def test_password_length_and_character_groups(symbols):
    for length in (8, 20, 128):
        password = settings_sections.generate_password(length, symbols)
        assert len(password) == length
        for group in (string.ascii_lowercase, string.ascii_uppercase, string.digits):
            assert any(char in group for char in password)
        assert any(char in string.punctuation for char in password) == symbols
        alphabet = string.ascii_letters + string.digits + (string.punctuation if symbols else "")
        assert set(password) <= set(alphabet)
    with pytest.raises(ValueError):
        settings_sections.generate_password(2, symbols)


def test_self_check_summary_counts_and_details():
    passed = {"label": "Morse", "key": "morse", "ok": True, "status": "pass"}
    failed = {"label": "VOR", "key": "vor", "ok": False, "status": "fail"}
    skipped = {"label": "AIS", "key": "ais", "ok": None, "status": "skipped"}
    assert settings_sections.self_check_summary([]) == "0 passed / 0 FAILED"
    assert settings_sections.self_check_summary([passed]) == "1 passed / 0 FAILED"
    result = settings_sections.self_check_summary([passed, failed, skipped])
    assert result.startswith("1 passed / 1 FAILED / 1 skipped")
    assert "VOR" in result


def test_index_promotes_existing_entry(monkeypatch):
    for name in ("ENTRIES", "search", "group_counts"):
        monkeypatch.setattr(tool_index, name, getattr(tool_index, name))
    original_keys = [entry.key for entry in tool_index.ENTRIES]
    settings_ui.register_utilities_index()
    settings_ui.register_utilities_index()
    assert [entry.key for entry in tool_index.ENTRIES] == original_keys
    for query in ("stopwatch", "password generator", "antenna length"):
        row = tool_index.rows(query)[0]
        assert row["key"] == "pack-utils"
        assert row["tab"] == "Settings"
        assert row["status"] == "builtin"
