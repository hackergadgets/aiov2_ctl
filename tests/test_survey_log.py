"""The Survey log (wardrive) screen: its status words, that it writes only with a fix, keeps a walk running when
the page is left, and opens the logs in Files. The pure helper needs no screen; the rest is built offscreen."""
import pytest

from ops_gui import files_panel, survey

FIX = {"class": "TPV", "mode": 3, "lat": 51.5, "lon": -0.1, "time": "2026-01-01T00:00:00Z"}


def test_status_off_wait_and_good():
    head, detail, level = survey.wardrive_status(False, False, True, 0)
    assert level == "off" and "off" in head and "GPS fix" in detail
    head, detail, level = survey.wardrive_status(True, True, False, 3)
    assert level == "wait" and head == "No fix — writing nothing" and "3 networks" in detail
    head, _detail, level = survey.wardrive_status(True, True, True, 1)
    assert level == "good" and head == "Logging: 1 network written"


def test_survey_running_without_wardrive_is_not_a_walk():
    assert survey.wardrive_status(True, False, True, 0)[2] == "off"


def test_no_fix_writes_nothing():
    log = survey.WigleLog()
    snap = {"t": 100.0, "aps": [{"bssid": "aa:bb:cc:dd:ee:ff", "rssi": -50, "ssid": "x", "last": 100.0}]}
    assert log.add(snap, {"class": "TPV", "mode": 1}, now=100.0) == 0
    assert not log.nets


class _Feed:
    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True
        return True


class _Activity:
    def add(self, *_a):
        pass


@pytest.fixture
def page(monkeypatch, tmp_path):
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(survey.WigleLog, "recover", classmethod(lambda cls, directory=None, path=None: None))
    monkeypatch.setattr(survey, "captures_dir", lambda directory=None: str(tmp_path))

    class Win:
        theme = "dark"
        activity = _Activity()
        names = ["Wi-Fi"]
        pages = {}

        def sync_wifi_monitor(self):
            pass

    win = Win()
    p = survey.build_page(win)
    yield p, win, monkeypatch
    app.processEvents()


def test_screen_says_no_fix_and_then_logging(page):
    p, win, monkeypatch = page
    screen = p.logscreen
    p.feed = _Feed()
    p.drive.setChecked(True)
    monkeypatch.setattr(survey.position, "current", lambda w: {"class": "TPV", "mode": 1})
    screen.refresh()
    assert screen.headline.text() == "No fix — writing nothing"
    assert screen.go.text() == "Stop walk"
    monkeypatch.setattr(survey.position, "current", lambda w: FIX)
    for theme in ("dark", "light"):
        win.theme = theme
        screen.refresh()
        assert screen.headline.text().startswith("Logging:")


def test_walk_keeps_running_when_the_page_is_left(page):
    p, _win, _mp = page
    feed = _Feed()
    p.feed = feed
    p.drive.setChecked(True)
    p.leaving()
    assert p.feed is feed and not feed.stopped
    p.drive.setChecked(False)                    # a plain survey still stops on leaving, as before
    p.leaving()
    assert feed.stopped and p.feed is None


def test_stop_walk_from_the_screen(page):
    p, _win, _mp = page
    feed = _Feed()
    p.feed = feed
    p.drive.setChecked(True)
    p.logscreen.toggle()
    assert feed.stopped and p.feed is None
    assert p.logscreen.go.text() == "Start walk"


def test_open_logs_goes_to_files_or_says_where(page):
    p, win, _mp = page
    p.logscreen.open_logs()
    assert "Files" in p.logscreen.note.text()
    went = []

    class Files:
        def show_folder(self, key):
            went.append(key)
            return True

    win.names = ["Wi-Fi", files_panel.TAB]
    win.pages = {files_panel.TAB: Files()}
    win.goto = lambda i: went.append(i)
    p.logscreen.open_logs()
    assert went == [files_panel.SURVEY_KEY, 1] and p.logscreen.note.text() == ""
