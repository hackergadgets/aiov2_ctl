"""Tests for ops_gui.tiles_panel's pure helpers: the bbox maths, the zoom span, the size and coverage
formatting and the download summary. No Qt widget, no disk cache and no network are built here."""
from ops_agent import tiles
from ops_gui import tiles_panel


def test_zoom_span_orders_and_clamps():
    assert tiles_panel.zoom_span(10, 15) == [10, 11, 12, 13, 14, 15]
    assert tiles_panel.zoom_span(15, 10) == [10, 11, 12, 13, 14, 15]   # reversed bounds are sorted
    assert tiles_panel.zoom_span(12, 12) == [12]
    assert tiles_panel.zoom_span(-5, tiles.MAX_ZOOM + 9) == list(range(0, tiles.MAX_ZOOM + 1))


def test_bbox_around_is_centred_and_ordered():
    west, south, east, north = tiles_panel.bbox_around(53.0, -1.5, 5.0)
    assert west < -1.5 < east
    assert south < 53.0 < north
    # Longitude half-width is widened by 1/cos(lat), so it exceeds the latitude half-width away from 0.
    assert (east - west) > (north - south)


def test_bbox_around_clamps_to_valid_range():
    west, south, east, north = tiles_panel.bbox_around(84.9, 179.9, 200.0)
    assert west >= -180.0 and east <= 180.0
    assert south >= -85.05112878 and north <= 85.05112878


def test_bbox_around_zero_radius_is_a_point():
    west, south, east, north = tiles_panel.bbox_around(10.0, 20.0, 0.0)
    assert abs(west - east) < 1e-9 and abs(north - south) < 1e-9
    assert abs(west - 20.0) < 1e-9 and abs(north - 10.0) < 1e-9


def test_format_size_units():
    assert tiles_panel.format_size(0) == "0 bytes"
    assert tiles_panel.format_size(512) == "512 bytes"
    assert tiles_panel.format_size(1536) == "1.5 KiB"
    assert tiles_panel.format_size(5 * 1024 * 1024) == "5.0 MiB"
    assert tiles_panel.format_size(3 * 1024 * 1024 * 1024) == "3.0 GiB"
    assert tiles_panel.format_size(-10) == "0 bytes"


def test_coverage_summary_with_and_without_cap():
    assert tiles_panel.coverage_summary(5 * 1024 * 1024) == "5.0 MiB cached"
    summ = tiles_panel.coverage_summary(256 * 1024 * 1024, 512 * 1024 * 1024)
    assert summ == "256.0 MiB cached (50% of the 512.0 MiB cap)"


def test_download_summary_sentences():
    full = tiles.DownloadResult(fetched=12, cached=3, failed=1)
    assert tiles_panel.download_summary(full) == (
        "Saved 12 new tiles; 3 already cached; 1 could not be fetched.")

    plain = tiles.DownloadResult(fetched=4)
    assert tiles_panel.download_summary(plain) == "Saved 4 new tiles."

    cut = tiles.DownloadResult(fetched=2, cached=1, stopped=True)
    assert tiles_panel.download_summary(cut) == "Stopped early. Saved 2 new tiles; 1 already cached."
