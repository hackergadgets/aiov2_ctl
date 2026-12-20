"""The satellite pictures browser: pictures grouped by pass from the Files tab's satellite folder, stepping,
the recording mark and the empty state. The pure helpers need no screen; one test builds the panel offscreen."""
import os
import time

import pytest

from ops_agent.files_store import FilesStore
from ops_gui import files_panel, satpass_panel


def _png(path, mtime=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n")
    if mtime is not None:
        os.utime(path, (mtime, mtime))


@pytest.fixture
def sat_store(tmp_path):
    root = tmp_path / "satpass"
    root.mkdir()
    return root, FilesStore(roots={"satpass": (str(root), "Satellite passes and images", False)})


def test_no_folder_or_empty_folder_gives_no_groups(tmp_path):
    store = FilesStore(roots={"satpass": (str(tmp_path / "missing"), "sat", False)})
    assert files_panel.picture_groups(store) == []
    assert "No satellite pictures yet" in satpass_panel.pictures_empty_text([])


def test_groups_by_pass_newest_first_with_nested_pictures(sat_store):
    root, store = sat_store
    old, new = 1_000_000.0, 1_100_000.0
    _png(root / "pass-a" / "MSU-MR" / "rgb.png", old)
    _png(root / "pass-a" / "MSU-MR" / "ch1.png", old)
    (root / "pass-a" / "MSU-MR" / "log.txt").write_text("x")
    os.utime(root / "pass-a" / "MSU-MR" / "log.txt", (old, old))
    os.utime(root / "pass-a" / "MSU-MR", (old, old))
    os.utime(root / "pass-a", (old, old))
    _png(root / "pass-b" / "img.jpg", new)
    os.utime(root / "pass-b", (new, new))
    _png(root / "loose.png", old - 10)
    groups = files_panel.picture_groups(store, now=new + 3600)
    assert [g["name"] for g in groups] == ["pass-b", "pass-a", files_panel.LOOSE]
    assert [os.path.basename(p) for p in groups[1]["pictures"]] == ["ch1.png", "rgb.png"]
    assert not any(g["recording"] for g in groups)
    assert satpass_panel.pictures_empty_text(groups) == ""


def test_fresh_pass_folder_is_recording(sat_store):
    root, store = sat_store
    (root / "pass-now").mkdir()
    (root / "pass-now" / "baseband.cs8").write_bytes(b"\x00" * 8)
    groups = files_panel.picture_groups(store, now=time.time())
    assert groups[0]["recording"] is True and groups[0]["pictures"] == []
    assert satpass_panel.RECORDING_MARK in satpass_panel.picture_caption(groups[0], 0)
    assert satpass_panel.RECORDING_MARK in satpass_panel.pictures_empty_text(groups)


def test_step_index_wraps_both_ways():
    assert files_panel.step_index(0, 3, 1) == 1
    assert files_panel.step_index(2, 3, 1) == 0
    assert files_panel.step_index(0, 3, -1) == 2
    assert files_panel.step_index(5, 0, 1) == 0


def test_caption_names_pass_position_and_file():
    g = {"name": "Meteor-M2 4", "pictures": ["/x/a.png", "/x/b.png"], "recording": False}
    cap = satpass_panel.picture_caption(g, 1)
    assert "M2-4" in cap and "2 of 2" in cap and "b.png" in cap
    assert satpass_panel.RECORDING_MARK not in cap
    assert satpass_panel.picture_caption(None, 0) == ""


def test_open_folder_needs_the_files_tab():
    class Win:
        names = ["Home"]
        pages = {}
    ok, msg = files_panel.open_folder(Win(), files_panel.SAT_KEY)
    assert not ok and "Files" in msg


def test_open_folder_switches_tab_and_folder():
    went = []

    class Page:
        def show_folder(self, key):
            went.append(key)
            return True

    class Win:
        names = ["Home", files_panel.TAB]
        pages = {files_panel.TAB: Page()}

        def goto(self, i):
            went.append(i)

    assert files_panel.open_folder(Win(), files_panel.SURVEY_KEY) == (True, "")
    assert went == [files_panel.SURVEY_KEY, 1]


def test_store_roots_adds_survey_logs_without_dropping_the_rest(tmp_path):
    roots = files_panel.store_roots({"notes": (str(tmp_path), "Notes", True)})
    assert set(roots) == {"notes", files_panel.SURVEY_KEY}


def test_panel_browses_pictures_offscreen(sat_store, monkeypatch):
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QColor, QImage
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    root, _store = sat_store
    (root / "pass-1").mkdir()
    for n in ("a.png", "b.png", "c.png"):
        img = QImage(8, 8, QImage.Format.Format_RGB32)
        img.fill(QColor("red"))
        img.save(str(root / "pass-1" / n))
    old = time.time() - 3600
    for n in ("a.png", "b.png", "c.png", ""):
        os.utime(root / "pass-1" / n if n else root / "pass-1", (old, old))
    monkeypatch.setattr(files_panel, "store_roots",
                        lambda roots=None: {"satpass": (str(root), "sat", False)})
    monkeypatch.setattr(satpass_panel.satpass.TleCache, "refresh", lambda self, timeout=20: None)

    class Win:
        theme = "dark"
        gps = None
        sdr = None

    for theme in ("dark", "light"):
        Win.theme = theme
        widget, on, off = satpass_panel.build_panel(Win())
        on()
        pics = widget.pictures
        assert pics.passes.count() == 1
        assert "1 of 3" in pics.caption.text()
        widget.keyPressEvent(_key(Qt.Key.Key_Right))
        assert "2 of 3" in pics.caption.text()
        widget.keyPressEvent(_key(Qt.Key.Key_Left))
        widget.keyPressEvent(_key(Qt.Key.Key_Left))
        assert "3 of 3" in pics.caption.text()
        assert not pics.image.pixmap().isNull()
        off()
    app.processEvents()


def test_panel_empty_state_offscreen(tmp_path, monkeypatch):
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(files_panel, "store_roots",
                        lambda roots=None: {"satpass": (str(tmp_path / "none"), "sat", False)})
    monkeypatch.setattr(satpass_panel.satpass.TleCache, "refresh", lambda self, timeout=20: None)

    class Win:
        theme = "light"
        gps = None
        sdr = None

    widget, on, off = satpass_panel.build_panel(Win())
    on()
    assert "No satellite pictures yet" in widget.pictures.image.text()
    from types import SimpleNamespace
    from unittest.mock import Mock
    focus = Mock(return_value=True)
    Win.pages = {"Decoders": SimpleNamespace(focus_decoder=focus)}
    Win.names = ["Satellites"]
    Win.set_flag = Mock(side_effect=lambda key, value: Win.names.append("Decoders"))
    Win.goto = Mock()
    Win.current_name = Mock(return_value="Decoders")
    widget.pictures.decoder_b.click()
    Win.set_flag.assert_called_once_with("decoders_tab", True)
    Win.goto.assert_called_once_with(1)
    focus.assert_called_once_with("wxsat")
    off()
    app.processEvents()


def _key(k):
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent
    return QKeyEvent(QEvent.Type.KeyPress, k, Qt.KeyboardModifier.NoModifier)


def test_new_picture_replacing_a_preview_with_the_same_name(sat_store, monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtGui import QColor, QImage
    from types import SimpleNamespace
    root, _ = sat_store
    monkeypatch.setattr(files_panel, "store_roots", lambda: {"satpass": (str(root), "sat", False)})
    widget, _, _ = satpass_panel.build_panel(SimpleNamespace(theme="dark", gps=None, sdr=None))
    pics = widget.pictures
    path = root / "pass" / "composite.png"
    path.parent.mkdir()
    try:
        for colour in ("red", "blue"):
            image = QImage(12, 12, QImage.Format.Format_RGB32)
            image.fill(QColor(colour))
            temporary = path.with_name("stage.png")
            assert image.save(str(temporary))
            os.utime(temporary, (100, 100))
            temporary.replace(path)
            pics.reload(force=True)
            assert pics.image.pixmap().toImage().pixelColor(0, 0) == QColor(colour)
        path.write_bytes(b"partial output")
        pics.reload(force=True)
        assert "could not be read" in pics.image.text()
    finally:
        widget.deleteLater()
