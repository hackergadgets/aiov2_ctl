"""DAB card: pick a scanned station with the keys, play it, show its DLS text and slideshow picture (#456)."""
import time

from ops_agent import dab
from ops_gui import decoders_panel as dp


def _png():
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtGui import QColor, QImage
    image = QImage(8, 6, QImage.Format.Format_RGB32)
    image.fill(QColor("#336699"))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buf, "PNG")
    return bytes(buf.data())


class FakeRunner:
    def __init__(self, slide=b""):
        self.stations = dab.StationList()
        self.stations.merge("12B", "BBC National DAB", 0xCE15, [
            dab.Station(0xC221, "Radio 4", "12B", "BBC National DAB", "DAB+"),
            dab.Station(0xC224, "Radio 1", "12B", "BBC National DAB", "DAB+")])
        self.playing = None
        self.played, self.stops, self.slide = [], 0, slide
        self.status = "Stopped"

    def scan(self):
        return True, "Scan done"

    def cancel_scan(self):
        pass

    def play(self, key):
        self.played.append(key)
        self.playing = key
        self.status = "Playing"
        return True, "Playing"

    def stop(self):
        self.stops += 1
        self.playing = None

    def running(self):
        return self.playing is not None

    def fetch_slide(self, key):
        return self.slide


def _wait(cond, timeout=2.0):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        time.sleep(0.01)
    return cond()


def test_play_calls_runner_with_key_and_shows_dls():
    runner = FakeRunner()
    adapter = dp.DabAdapter(runner=runner)
    key = "12B|0xC221"
    adapter.play(key)
    assert _wait(lambda: runner.played == [key] and not adapter.busy)
    assert adapter.running()
    runner.stations.get(key).set_dls("Today with Nick Robinson")
    lines = adapter.lines()
    assert "Now playing: Radio 4" in lines
    assert any("Today with Nick Robinson" in line for line in lines)
    adapter.stop_play()
    assert runner.playing is None and not adapter.running()
    assert not any(line.startswith("Now playing") for line in adapter.lines())


def test_slide_fetched_only_when_stamp_changes():
    runner = FakeRunner(slide=b"\x89PNGdata")
    adapter = dp.DabAdapter(runner=runner)
    runner.playing = "12B|0xC221"
    st = runner.stations.get(runner.playing)
    assert not adapter.poll_slide(fetch_now=True)          # no slide announced yet
    st.has_slide, st.slide_changed = True, 100
    assert adapter.poll_slide(fetch_now=True)
    assert adapter.slide == b"\x89PNGdata"
    version = adapter.slide_version
    assert not adapter.poll_slide(fetch_now=True)          # same stamp: no refetch
    runner.slide, st.slide_changed = b"\x89PNGnew", 200
    assert adapter.poll_slide(fetch_now=True)
    assert adapter.slide == b"\x89PNGnew" and adapter.slide_version == version + 1
    adapter.stop_play()
    assert adapter.slide is None


class W:
    theme = "dark"


def test_dab_card_lists_stations_plays_with_enter_and_loads_slide(monkeypatch):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    widget, activate, deactivate = dp.build_panel(W())
    try:
        card = next(c for c in widget.cards if c.spec.key == "dab")
        runner = FakeRunner(slide=_png())
        card.adapter = dp.DabAdapter(runner=runner)
        monkeypatch.setattr(dp, "decoder_status", lambda spec, which=None: (True, []))
        card.tick()
        assert card.stations.count() == 2
        assert card.stations.currentItem().text().startswith("Radio 1")     # sorted by name
        QTest.keyClick(card.stations, Qt.Key.Key_Down)
        QTest.keyClick(card.stations, Qt.Key.Key_Return)
        assert _wait(lambda: runner.played == ["12B|0xC221"])
        st = runner.stations.get("12B|0xC221")
        st.has_slide, st.slide_changed = True, 5
        card.adapter.poll_slide(fetch_now=True)
        card.tick()
        assert card.slide.pixmap() is not None and not card.slide.pixmap().isNull()
        QTest.keyClick(card.stations, Qt.Key.Key_Escape)
        assert runner.playing is None
        card.tick()
        assert card.slide.isHidden()
        app.processEvents()
    finally:
        deactivate()
        widget.close()


def test_adapter_status_not_stale_after_decoder_exits():
    runner = FakeRunner()
    adapter = dp.DabAdapter(runner=runner)
    adapter.play("12B|0xC221")
    assert _wait(lambda: not adapter.busy)
    assert adapter.status.startswith("Playing")
    runner.playing, runner.status = None, "welle-cli exited (code 1)"     # decoder died on its own
    assert adapter.status == "welle-cli exited (code 1)"


def test_failed_slide_fetch_retries_and_exit_clears_picture():
    runner = FakeRunner(slide=None)
    adapter = dp.DabAdapter(runner=runner)
    runner.playing = "12B|0xC221"
    st = runner.stations.get(runner.playing)
    st.has_slide, st.slide_changed = True, 7
    assert adapter.poll_slide(fetch_now=True) and adapter.slide is None     # fetch failed
    runner.slide = b"\x89PNGdata"
    assert adapter.poll_slide(fetch_now=True)                               # same stamp, retried
    assert adapter.slide == b"\x89PNGdata"
    runner.playing = None                                                   # decoder exited on its own
    adapter.poll_slide(fetch_now=True)
    assert adapter.slide is None


def test_late_slide_after_same_station_restart_is_discarded():
    import threading
    runner = FakeRunner()
    adapter = dp.DabAdapter(runner)
    key = runner.playing = "12B|0xC221"
    st = runner.stations.get(key)
    st.has_slide, st.slide_changed = True, 10
    started, release = threading.Event(), threading.Event()

    def delayed(_key):
        started.set()
        release.wait(2)
        return b"old picture"

    runner.fetch_slide = delayed
    try:
        assert adapter.poll_slide()
        assert started.wait(1)
        adapter.stop_play()
        adapter.play(key)
        assert _wait(lambda: not adapter.busy and runner.playing == key)
    finally:
        release.set()
    assert _wait(lambda: not adapter._slide_fetching)
    assert adapter.slide is None
    runner.fetch_slide = lambda _: b"current picture"
    assert adapter.poll_slide(fetch_now=True)
    assert adapter.slide == b"current picture"
    st.has_slide = False
    assert not adapter.poll_slide(fetch_now=True)
    assert adapter.slide is None


def test_new_slide_stamp_supersedes_inflight_request():
    runner = FakeRunner()
    adapter = dp.DabAdapter(runner)
    runner.playing = "12B|0xC221"
    st = runner.stations.get(runner.playing)
    st.has_slide, st.slide_changed = True, 40

    def delayed(_key):
        st.slide_changed = 41
        return b"superseded"

    runner.fetch_slide = delayed
    assert adapter.poll_slide(fetch_now=True)
    assert adapter.slide is None


def test_incomplete_broadcast_picture_can_recover_once_per_stamp(monkeypatch):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(dp, "decoder_status", lambda spec, which=None: (True, []))
    widget, _, deactivate = dp.build_panel(W())
    try:
        card = next(c for c in widget.cards if c.spec.key == "dab")
        runner = FakeRunner(slide=b"incomplete")
        adapter = card.adapter = dp.DabAdapter(runner)
        runner.playing = "12B|0xC221"
        station = runner.stations.get(runner.playing)
        station.has_slide, station.slide_changed = True, 5
        assert adapter.poll_slide(fetch_now=True)
        card.tick()
        assert card.slide.isHidden()
        runner.slide = _png()
        assert adapter.poll_slide(fetch_now=True)
        card.tick()
        assert not card.slide.isHidden() and not card.slide.pixmap().isNull()
        station.slide_changed = 6
        runner.slide = b"still unreadable"
        for _ in range(2):
            assert adapter.poll_slide(fetch_now=True)
            card.tick()
            assert card.slide.isHidden()
        assert not adapter.poll_slide(fetch_now=True)
    finally:
        deactivate()
        widget.close()
        widget.deleteLater()
        app.processEvents()


def test_escape_stops_the_station_before_the_window_takes_it_and_only_then(monkeypatch):
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent
    from PyQt6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    widget, _, deactivate = dp.build_panel(type("W", (), {"theme": "dark", "settings": {}})())
    try:
        card = next(c for c in widget.cards if c.spec.key == "dab")
        card.adapter = dp.DabAdapter(runner=FakeRunner())

        def claimed():
            event = QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
            event.ignore()
            QApplication.sendEvent(card.stations, event)
            return event.isAccepted()
        assert not claimed()                    # nothing playing: Escape is the window's
        card.adapter.runner.playing = "12B|0xC221"
        assert claimed()
    finally:
        deactivate()
        widget.close()
