"""Saved Flock sightings (#471): what is written and when, how it is deleted, and the Map tab's layer."""
import os
import stat
import time
from types import SimpleNamespace

import pytest

from ops_agent import flock_log
from ops_gui import data, flock_view, mapview, position

FIX = {"class": "TPV", "mode": 3, "lat": 53.38, "lon": -1.47}
CAMERA = {"ssid": "Flock-a1b2c3", "bssid": "b4:1e:52:00:00:01", "rssi": -60, "last": 100.0}


@pytest.fixture
def writer(tmp_path, monkeypatch):
    w = flock_log.Writer(str(tmp_path / "flock"))
    monkeypatch.setattr(flock_log, "WRITER", w)
    monkeypatch.setattr(flock_log, "folder", lambda: str(tmp_path / "flock"))
    return w


def _win(monkeypatch, on=True, fix=FIX):
    monkeypatch.setattr(position, "current", lambda win: fix)
    return SimpleNamespace(settings={"flock_watch": on}, notify_user=lambda *a: None)


def saved(writer):
    writer.wait()
    return flock_log.read(writer.directory)


def test_a_match_is_saved_privately_with_its_position(writer, monkeypatch):
    win = _win(monkeypatch)
    flock_view.check_wifi(win, [CAMERA], 100.0)
    flock_view.check_ble(win, [{"addr": "b4:1e:52:00:00:02", "name": "FS-1234", "rssi": -70, "last": 99.0}], 100.0)
    rows = saved(writer)
    assert {(r["name"], r["lat"], r["lon"], r["rssi"]) for r in rows} == {
        ("Flock-a1b2c3", 53.38, -1.47, -60.0), ("FS-1234", 53.38, -1.47, -70.0)}
    where = flock_log.path(writer.directory)
    assert stat.S_IMODE(os.stat(where).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(writer.directory).st_mode) == 0o700


@pytest.mark.parametrize("on, fix, item, now", [
    (False, FIX, CAMERA, 100.0),                                             # the watch is off
    (True, None, CAMERA, 100.0), (True, {"mode": 1}, CAMERA, 100.0),         # no fix
    (True, FIX, dict(CAMERA, last=20.0), 100.0),                             # heard streets ago, still listed
    (True, FIX, dict(CAMERA, rssi=None), 100.0),
    (True, FIX, {"ssid": "Kitchen", "bssid": "58:8e:81:00:00:01", "rssi": -50, "last": 100.0}, 100.0),
])
def test_nothing_else_is_written(writer, monkeypatch, on, fix, item, now):
    flock_view.check_wifi(_win(monkeypatch, on, fix), [item], now)
    assert saved(writer) == [] and not os.path.exists(writer.directory)


def note(writer, lat=53.38, rssi=-60, now=1000.0, address="aa", score=60, level="high"):
    return writer.note(address, lat, -1.47, rssi, level, score, "Wi-Fi network", "Flock\nx", now)


def test_the_same_place_is_one_row_and_another_place_is_another(writer):
    assert note(writer)
    assert not note(writer, now=1005.0)                                      # just written
    assert note(writer, lat=53.3801, rssi=-50, now=1010.0, score=35, level="probable")      # nearer
    assert note(writer, lat=53.3802, rssi=-80, now=1100.0)                   # weaker: the best position stays
    [row] = saved(writer)
    assert (row["lat"], row["rssi"], row["first"], row["last"]) == (53.3801, -50.0, 1000.0, 1100.0)
    assert (row["level"], row["score"], row["name"]) == ("high", 60, "Flock x")
    assert note(writer, lat=53.40, now=1200.0) and len(saved(writer)) == 2


def test_the_oldest_go_first(monkeypatch):
    monkeypatch.setattr(flock_log, "MAX_ROWS", 3)
    rows = []
    for i in range(5):
        rows = flock_log.merge(rows, {"address": str(i), "lat": 1.0, "lon": 1.0, "rssi": -1.0, "last": float(i)})
    assert [r["address"] for r in rows] == ["2", "3", "4"]


def test_deleting_removes_everything_and_nothing_comes_back(writer):
    note(writer)
    saved(writer)
    with open(os.path.join(writer.directory, "renamed.csv"), "w") as f:
        f.write("x")
    assert writer.clear() == 2 and os.listdir(writer.directory) == []
    assert writer.clear() == 0
    note(writer, now=1001.0, address="bb")                                   # still in range after a delete
    assert [r["address"] for r in saved(writer)] == ["bb"]


def test_delete_local_data_covers_them(writer):
    from ops_agent import encyclopedia, toolbox
    from ops_gui import bt_memory, everything, fieldlog, reports
    note(writer)
    writer.wait()
    with pytest.MonkeyPatch.context() as m:                 # only the sightings, not what another test left behind
        m.setattr(toolbox, "log_path", lambda: writer.directory + "/no-calls")
        m.setattr(encyclopedia, "clear_recent", lambda: 0)
        m.setattr(bt_memory, "clear_files", lambda: 0)
        m.setattr(everything, "all_files", lambda: [])
        m.setattr(fieldlog, "files", lambda: [])
        m.setattr(reports, "pending_crashes", lambda: [])
        m.setattr(reports, "log_path", lambda: writer.directory + "/none")
        m.setattr(reports, "state_dir", lambda: writer.directory)
        assert reports.clear_all() == 1
    assert flock_log.read(writer.directory) == []


def test_a_damaged_row_is_skipped_and_a_foreign_file_is_never_written_over(writer):
    note(writer)
    saved(writer)
    where = flock_log.path(writer.directory)
    with open(where, "a") as f:
        f.write("2026-01-01 00:00:00,x,91,0,-1,high,60,a,b,c\ncut")
    assert len(flock_log.read(writer.directory)) == 1
    with open(where, "w") as f:
        f.write("my own notes\n")
    note(writer, now=2000.0)
    writer.wait()
    assert "not one of ours" in writer.error and open(where).read() == "my own notes\n"


def test_a_write_that_fails_is_reported_and_does_not_raise(tmp_path):
    (tmp_path / "file").write_text("x")
    w = flock_log.Writer(str(tmp_path / "file"))
    note(w)
    w.wait()
    assert w.error


@pytest.fixture
def page(writer, tmp_path, monkeypatch):
    from ops_agent import aircraft, tiles
    from tests.test_mapview import _dispose_page
    kept = {}
    monkeypatch.setattr(data, "load_settings", lambda: dict(kept))
    monkeypatch.setattr(data, "save_settings", kept.update)
    monkeypatch.setattr(aircraft, "read_file", lambda store: None)
    monkeypatch.setattr(tiles.TileCache, "get", lambda self, *xyz: None)
    win = SimpleNamespace(settings={"map_cache_dir": str(tmp_path), "map_view": {"lat": 53.38, "lon": -1.47, "z": 15}},
                          theme="dark", answer=False)
    win.ask = lambda text: win.answer
    p = mapview.build(win)
    p.win, p.kept = win, kept
    p.resize(1280, 400)
    p.show()
    yield p
    p.stop_all()
    p.canvas.shutdown()
    _dispose_page(p)


def until(check, seconds=5):
    from PyQt6.QtTest import QTest
    end = time.monotonic() + seconds
    while not check() and time.monotonic() < end:
        QTest.qWait(20)
    assert check()


def test_the_map_layer(page, writer, monkeypatch):
    note(writer)
    writer.wait()
    assert not page.flock_btn.isChecked() and page.flock_note.parent().isHidden()
    from PyQt6.QtTest import QTest
    QTest.qWait(50)
    assert page.canvas.flock == []                                           # off reads nothing
    page.flock_btn.click()
    until(lambda: page.canvas.flock)
    assert page.kept["map_flock"] is True and page.flock_note.text().startswith("1 place where")

    def has_colour():
        from PyQt6.QtGui import QColor
        image, want = page.canvas.grab().toImage(), QColor(mapview.FLOCK_COLOUR)
        cx, cy = image.width() // 2, image.height() // 2
        return any(image.pixelColor(x, y) == want for x in range(cx - 10, cx + 60) for y in range(cy - 10, cy + 10))

    assert has_colour()
    page.flock_delete.click()                                                # the question was answered No
    assert page.canvas.flock and flock_log.read(writer.directory)
    page.win.answer = True
    page.flock_delete.click()
    assert page.canvas.flock == [] and flock_log.read(writer.directory) == []
    assert "No Flock sightings saved" in page.flock_note.text() and not page.flock_delete.isEnabled()
    assert not has_colour()
    page.flock_btn.click()
    assert page.kept["map_flock"] is False and page.flock_note.parent().isHidden()


def test_the_layer_says_when_the_file_cannot_be_read(page, writer):
    os.makedirs(writer.directory)
    with open(flock_log.path(), "w") as f:
        f.write("something else\n")
    page.flock_btn.click()
    until(lambda: "could not be read" in page.flock_note.text())
    assert page.flock_delete.isEnabled()


def test_words():
    row = {"last": 0.0}
    assert mapview.flock_words(None).startswith("Reading")
    assert "2 places" in mapview.flock_words([row, row]) and "not proof" in mapview.flock_words([row])
    assert mapview.flock_label(row).startswith("Flock? ")
