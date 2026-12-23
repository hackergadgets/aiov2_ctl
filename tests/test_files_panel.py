"""Tests for ops_gui.files_panel's pure helpers over a temp FilesStore (no Qt, no screen)."""
import os
import time

import pytest

from ops_agent.files_store import Denied, FilesStore
from ops_gui import files_panel


@pytest.fixture
def store(tmp_path):
    recordings = tmp_path / "recordings"
    notes = tmp_path / "notes"
    recordings.mkdir()
    notes.mkdir()
    (recordings / "capture.iq").write_bytes(b"\x00" * 2048)
    (recordings / "readme.txt").write_text("hello\n")
    roots = {
        "recordings": (str(recordings), "SDR recordings", False),
        "notes": (str(notes), "Notes written here", True),
    }
    return FilesStore(roots=roots)


def test_fmt_bytes():
    assert files_panel.fmt_bytes(0) == "0 bytes"
    assert files_panel.fmt_bytes(820) == "820 bytes"
    assert files_panel.fmt_bytes(2048) == "2.0 KB"
    assert files_panel.fmt_bytes(5 * 1024 * 1024) == "5.0 MB"
    assert files_panel.fmt_bytes(None) == "0 bytes"


def test_fmt_when():
    now = 1_000_000.0
    assert files_panel.fmt_when(now, now) == "just now"
    assert files_panel.fmt_when(now - 300, now) == "5 min ago"
    assert files_panel.fmt_when(now - 7200, now) == "2 h ago"
    assert files_panel.fmt_when(now - 3 * 86400, now) == "3 days ago"
    assert files_panel.fmt_when(None, now) == ""


def test_entry_label():
    now = 1_000_000.0
    folder = {"name": "logs", "dir": True, "mtime": now}
    assert files_panel.entry_label(folder, now) == "logs  -  folder  -  just now"
    f = {"name": "a.txt", "dir": False, "bytes": 2048, "mtime": now - 60, "note": True}
    label = files_panel.entry_label(f, now)
    assert "a.txt" in label and "2.0 KB" in label and "has a note" in label


def test_folder_rows(store):
    rows = files_panel.folder_rows(store)
    keys = {r["key"] for r in rows}
    assert keys == {"recordings", "notes"}
    rec = next(r for r in rows if r["key"] == "recordings")
    assert rec["files"] == 2
    assert "2 files" in rec["label"]


def test_file_rows_newest_first(store):
    base = store.roots["recordings"][0]
    os.utime(os.path.join(base, "capture.iq"), (time.time(), time.time()))
    rows = files_panel.file_rows(store, "recordings")
    names = [r["name"] for r in rows]
    assert set(names) == {"capture.iq", "readme.txt"}
    assert names[0] == "capture.iq"  # touched last, so newest
    txt = next(r for r in rows if r["name"] == "readme.txt")
    assert files_panel.openable(txt) is True
    iq = next(r for r in rows if r["name"] == "capture.iq")
    assert files_panel.openable(iq) is False


def test_file_rows_unknown_folder():
    empty = FilesStore(roots={"notes": ("/does/not/matter", "x", True)})
    assert files_panel.file_rows(empty, "nope") == []


def test_save_note(store):
    ok, msg, name = files_panel.save_note(store, "my first note", "jotting this down")
    assert ok and name and name.endswith(".txt")
    assert files_panel.save_note is not None
    text = store.read_text("notes", name)
    assert text == "jotting this down"


def test_save_note_too_long(store):
    ok, msg, name = files_panel.save_note(store, "big", "x" * (64 * 1024 + 1))
    assert ok is False and name is None


def test_rename_file(store):
    ok, msg, new = files_panel.rename_file(store, "recordings", "readme.txt", "notes.txt")
    assert ok and new == "notes.txt"
    names = {r["name"] for r in files_panel.file_rows(store, "recordings")}
    assert "notes.txt" in names and "readme.txt" not in names


def test_rename_file_rejects_escape(store):
    ok, msg, new = files_panel.rename_file(store, "recordings", "readme.txt", "../escape.txt")
    assert ok is False and new is None
    assert os.path.isfile(os.path.join(store.roots["recordings"][0], "readme.txt"))


def test_rename_file_blank(store):
    ok, msg, new = files_panel.rename_file(store, "recordings", "readme.txt", "   ")
    assert ok is False and new is None


def test_rename_file_collision(store):
    ok, msg, new = files_panel.rename_file(store, "recordings", "readme.txt", "capture.iq")
    assert ok is False and new is None


def test_delete_file(store):
    ok, msg, result = files_panel.delete_file(store, "recordings", "readme.txt")
    assert ok and result["name"] == "readme.txt"
    assert not os.path.exists(os.path.join(store.roots["recordings"][0], "readme.txt"))


def test_delete_missing_file(store):
    ok, msg, result = files_panel.delete_file(store, "recordings", "ghost.txt")
    assert ok is False and result is None


# ---- the shared recordings catalogue (one source for the Media and Files tabs) --------------------

def test_recordings_catalogue_matches_recorder(store):
    """FilesStore.recordings() is the recorder's catalogue over the store's own recordings root."""
    from ops_agent import recorder
    base = store.roots["recordings"][0]
    with open(os.path.join(base, "cap-433.920MHz.cu8"), "wb") as fh:
        fh.write(b"\x00" * 1024)
    cat = store.recordings()
    assert [e["name"] for e in cat] == [e["name"] for e in recorder.list_recordings(base)]
    assert any(e["name"] == "cap-433.920MHz.cu8" and e["kind"] == "iq" for e in cat)


def test_recording_path_guards_escape(store):
    base = store.roots["recordings"][0]
    assert store.recording_path(os.path.join(base, "capture.iq")) == os.path.realpath(
        os.path.join(base, "capture.iq"))
    with pytest.raises(Denied):
        store.recording_path(os.path.join(base, "..", "escape.iq"))
    with pytest.raises(Denied):
        store.recording_path(base)                 # the folder itself is not a recording
    with pytest.raises(Denied):
        store.recording_path("")


def test_delete_recording_removes_capture_and_sidecar(store):
    base = store.roots["recordings"][0]
    path = os.path.join(base, "cap.cu8")
    sidecar = os.path.splitext(path)[0] + ".json"
    with open(path, "wb") as fh:
        fh.write(b"\x00" * 1024)
    with open(sidecar, "w") as fh:
        fh.write("{}")
    assert store.delete_recording(path) is True
    assert not os.path.exists(path)
    assert not os.path.exists(sidecar)             # the sidecar goes with it, the shared delete route
    assert not any(e["name"] == "cap.cu8" for e in store.recordings())


def test_delete_recording_refuses_outside_root(store):
    outside = os.path.join(os.path.dirname(store.roots["recordings"][0]), "notes", "x.txt")
    with open(outside, "w") as fh:
        fh.write("keep me")
    with pytest.raises(Denied):
        store.delete_recording(outside)
    assert os.path.exists(outside)


def test_media_reads_recordings_through_files_store(monkeypatch):
    """The Media tab's SDR list comes through the shared FilesStore catalogue, not a second scan."""
    from ops_gui import media
    import ops_agent.files_store as fs
    sentinel = [{"name": "demo.wav", "path": "/x/demo.wav", "kind": "audio"}]
    monkeypatch.setattr(fs.FilesStore, "recordings", lambda self, now=None: sentinel)
    assert media._sdr_recordings() == sentinel


@pytest.mark.parametrize("name", ["../outside", "/etc", "folder/../file", "bad\x00name", r"C:\escape"])
def test_guard_rejects_non_relative_names(store, name):
    with pytest.raises(Denied):
        store.safe_path("recordings", name)


def test_linked_note_does_not_delete_capture_or_external_data(store, tmp_path):
    outside = tmp_path / "private.txt"
    outside.write_text("private")
    capture = tmp_path / "recordings" / "capture.iq"
    note = capture.with_name(capture.name + ".note.txt")
    note.symlink_to(outside)
    for action in (store.read_field_note, store.shred):
        with pytest.raises(Denied):
            action("recordings", capture.name)
    note.unlink()
    os.link(outside, note)
    with pytest.raises(Denied):
        store.shred("recordings", capture.name)
    assert outside.read_text() == "private" and capture.is_file()


def test_fallback_handles_short_writes_and_removes_the_note(store, monkeypatch):
    store._which = lambda _: None
    store.write_field_note("recordings", "capture.iq", "field test")
    original = os.write
    written = []

    def short(fd, data):
        written.append(original(fd, data[:128]))
        return written[-1]

    monkeypatch.setattr(os, "write", short)
    result = store.shred("recordings", "capture.iq")
    assert sum(written) == 2048 + len("field test")
    assert result["overwritten"] and result["field_note"] == "capture.iq.note.txt"
    assert "not a forensic wipe" in result["note"] and "vault" in result["note"]
    assert not store.read_field_note("recordings", "capture.iq")


def test_field_note_ui_rename_and_cancel_delete(store, monkeypatch):
    from PyQt6.QtWidgets import QInputDialog, QMessageBox, QPushButton
    monkeypatch.setattr(files_panel, "store_roots", lambda: store.roots)
    panel, _, stop = files_panel.build_panel(object())
    try:
        assert panel.show_folder("recordings")
        panel.list.setCurrentRow(next(i for i, item in enumerate(panel._rows) if item["name"] == "capture.iq"))
        field = next(b for b in panel.findChildren(QPushButton) if b.text() == "Field note")
        monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *args: ("seen at 9", True))
        field.click()
        assert store.read_field_note("recordings", "capture.iq") == "seen at 9"
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
        panel._delete()
        assert files_panel.rename_file(store, "recordings", "capture.iq", "moved.iq")[0]
        assert store.read_field_note("recordings", "moved.iq") == "seen at 9"
        assert not store.read_field_note("recordings", "capture.iq")
    finally:
        stop()
        panel.close()


def test_confirmed_delete_refuses_changed_capture(store, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox
    monkeypatch.setattr(files_panel, "store_roots", lambda: store.roots)
    panel, _, stop = files_panel.build_panel(object())
    try:
        assert panel.show_folder("recordings")
        name = panel._current_row()["name"]
        path = store.safe_path("recordings", name)

        def replace_while_asking(*args):
            assert "vault" in args[2] and "not a forensic wipe" in args[2]
            with open(path, "wb") as output:
                output.write(b"replacement")
            return QMessageBox.StandardButton.Yes

        monkeypatch.setattr(QMessageBox, "question", replace_while_asking)
        panel._delete()
        with open(path, "rb") as saved:
            assert saved.read() == b"replacement"
    finally:
        stop()
        panel.close()


LOG = ("WigleWifi-1.6,appRelease=x\n"
       "MAC,SSID,AuthMode,FirstSeen,Channel,Frequency,RSSI,CurrentLatitude,CurrentLongitude,AltitudeMeters,"
       "AccuracyMeters,RCOIs,MfgrId,Type\n"
       "AA,later,[ESS],2026-12-22 10:05:00,6,2437,-50,51.500000,-0.120000,,,,,WIFI\n"
       "BB,first,[ESS],2026-12-22 10:00:00,6,2437,-50,53.400000,-1.470000,,,,,WIFI\n")


@pytest.mark.parametrize("on", (True, False))
def test_a_wardrive_log_shows_the_nearest_place_to_its_start(on, tmp_path, monkeypatch):
    qt = pytest.importorskip("PyQt6.QtWidgets")
    from types import SimpleNamespace

    from PyQt6.QtTest import QTest

    from ops_gui import coverage
    assert qt.QApplication.instance() or qt.QApplication([])
    folder = tmp_path / "logs"
    folder.mkdir()
    (folder / "wardrive-1.wigle.csv").write_text(LOG)
    monkeypatch.setattr(files_panel, "store_roots",
                        lambda roots=None: {files_panel.SURVEY_KEY: (str(folder), "Survey logs", False)})
    asked, reads = [], []
    places = SimpleNamespace(ready=True, error="", nearest=lambda lat, lon: asked.append((lat, lon)) or {
        "name": "Sheffield", "region": "England", "country": "United Kingdom", "distance": 1200.0, "bearing": 180.0})
    real = coverage.log_start
    monkeypatch.setattr(coverage, "log_start", lambda path: reads.append(path) or real(path))
    win = SimpleNamespace(theme="dark", together_on=on, together_places=places)
    panel, _activate, deactivate = files_panel.build_panel(win)
    try:
        panel.refresh()
        for _ in range(100):
            if asked:
                break
            QTest.qWait(10)
        panel.refresh()
        assert panel.near.isHidden() is not on
        assert panel.near.text() == ("Started near Sheffield, England, United Kingdom, 1.2 km S." if on else "")
        assert set(asked) == ({(53.4, -1.47)} if on else set()) and len(reads) == (1 if on else 0)
        if on:
            (folder / "wardrive-1.wigle.csv").write_text("no positions here\n")
            for _ in range(100):
                panel.refresh()
                if panel.near.isHidden() and len(reads) == 2:
                    break
                QTest.qWait(10)
            assert panel.near.isHidden()
    finally:
        deactivate()
        QTest.qWait(20)
        panel.deleteLater()


def test_a_log_with_no_place_or_no_file_has_no_start(tmp_path):
    from ops_gui import coverage
    assert coverage.log_start(str(tmp_path / "gone")) is None
    (tmp_path / "x").write_text("MAC,CurrentLatitude\nAA,1\n")
    assert coverage.log_start(str(tmp_path / "x")) is None
    assert not files_panel.is_survey_log("notes", {"name": "a.wigle.csv"})
    assert not files_panel.is_survey_log(files_panel.SURVEY_KEY, {"name": "survey-1.pcap"})
