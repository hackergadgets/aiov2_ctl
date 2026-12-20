"""Synthetic weather data only. No receiver, tools, capture or network."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent import files_store
from ops_gui import decoders_panel as panel


@pytest.fixture
def folders(tmp_path, monkeypatch):
    roots = {"notes": (str(tmp_path / "notes"), "", True),
             "satpass": (str(tmp_path / "passes"), "", False)}
    monkeypatch.setattr(files_store, "default_roots", lambda: roots)
    return tmp_path


def test_weather_readings_are_bounded_and_saved_only_on_request(folders):
    adapter = panel.WeatherAirAdapter("sonde")
    adapter.event({"temp_c": float("nan"), "humidity": 120, "alt": True})
    assert not adapter.weather_rows()
    assert "No radiosonde" in panel.save_weather_note("sonde")
    for i in range(panel.MAX_LINES + 1):
        adapter.event({"serial": "secret", "lat": 53.17, "lon": -3.45, "alt": i, "temp_c": -12.5,
                       "humidity": 60, "type": "private", "text": "raw"})
    assert not (folders / "notes").exists()
    assert "Saved in Files" in panel.save_weather_note("sonde", *adapter.weather_snapshot())
    store = files_store.FilesStore()
    note, = store.listing("notes")
    text = store.read_text("notes", note["name"])
    assert "Older entries omitted: 1." in text
    assert text.count("-12.5 °C") == panel.MAX_LINES and "60 % RH" in text
    assert "UTC  0 m" not in text and "UTC  200 m" in text
    assert all(word not in text for word in ("private", "secret", "53.17", "-3.45", "raw"))
    assert (folders / "notes" / note["name"]).stat().st_mode & 0o777 == 0o600


def test_meteor_index_uses_saved_passes_and_skips_empty_folders_and_links(folders):
    passes = folders / "passes"
    (passes / "Meteor-12345678").mkdir(parents=True)
    assert "No Meteor" in panel.save_weather_note("wxsat")
    assert not (folders / "notes").exists()
    channel = passes / "Meteor-abcd1234" / "channel"
    channel.mkdir(parents=True)
    (channel / "fixture.png").write_bytes(b"synthetic file")
    (channel / "linked.png").symlink_to(channel / "fixture.png")
    (passes / "Meteor-87654321").symlink_to(channel, target_is_directory=True)
    assert "Saved in Files" in panel.save_weather_note("wxsat")
    store = files_store.FilesStore()
    note, = store.listing("notes")
    text = store.read_text("notes", note["name"])
    assert "Meteor-abcd1234  Image files: 1" in text and "12345678" not in text and "87654321" not in text
    assert "fixture" not in text and str(folders) not in text


def test_weather_card_reports_failed_save_without_starting_receiver(folders, monkeypatch):
    from PyQt6.QtCore import QCoreApplication
    from PyQt6.QtTest import QTest

    messages = []
    monkeypatch.setattr(panel, "decoder_status", lambda *_: (False, []))
    monkeypatch.setattr(panel, "start_decoder", lambda *_: pytest.fail("unexpected receiver"))
    monkeypatch.setattr(files_store.FilesStore, "write_note", Mock(side_effect=OSError("full")))
    page, _, close = panel.build_panel(SimpleNamespace(theme="dark", say=messages.append))
    try:
        cards = {card.spec.key: card for card in page.cards if hasattr(card, "save_weather")}
        assert set(cards) == {"sonde", "wxsat"}
        card = cards["sonde"]
        card.adapter = panel.WeatherAirAdapter("sonde")
        card.adapter.event({"temp_c": 0})
        card.save_weather.click()
        for _ in range(100):
            if messages:
                break
            QTest.qWait(10)
        assert messages and "Could not save" in messages[0]
        assert card.save_weather.isEnabled()
    finally:
        close()
        page.close()
        page.deleteLater()
        QCoreApplication.processEvents()


def test_pass_index_marks_changes_and_counts_omissions(folders, monkeypatch):
    from ops_gui import files_panel
    groups = [{"name": f"Meteor-{i:08}", "pictures": ["image"], "recording": i == 0} for i in range(4)]
    monkeypatch.setattr(panel, "MAX_LINES", 2)
    monkeypatch.setattr(files_panel, "picture_groups", lambda store: groups)
    assert "Saved in Files" in panel.save_weather_note("wxsat")
    store = files_store.FilesStore()
    note, = store.listing("notes")
    text = store.read_text("notes", note["name"])
    assert "Latest 2 shown. Older entries omitted: 2." in text
    assert "Meteor-00000002" not in text and text.count("count may change") == 1
