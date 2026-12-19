from unittest.mock import patch

import pytest
from PyQt6.QtCore import QRect

from ops_gui import helpview, tour


def test_steps_follow_home_then_radio_mesh_map_settings():
    steps = tour.build_steps(["Settings", "Home", "Map", "SDR", "LoRa", "Radio"])
    assert [step.title for step in steps] == [
        "Tabs", "Power rails", "Vitals", "Live features", "Depth controls",
        "SDR", "Radio", "LoRa", "Map", "Settings",
    ]
    assert steps[5].text == helpview.TAB_PURPOSE["SDR"]
    assert steps[4].text == helpview.TOUR_GUIDANCE["Depth controls"]


def test_missing_tabs_use_existing_discovery_guidance():
    steps = tour.build_steps(["Settings"])
    assert all(step.target in ("tab", "tabs") for step in steps)
    assert dict(helpview.DIRECTORY)["SDR"].lower() in next(s.text.lower() for s in steps if s.title == "SDR")
    assert helpview.TOUR_GUIDANCE["Optional tab"] in next(s.text for s in steps if s.title == "Map")


def test_seen_flag_merges_and_persists(tmp_path):
    path = tmp_path / "settings.json"
    with patch("ops_gui.data.settings_path", return_value=str(path)):
        assert tour.data.save_settings({"theme": "dark", "unrelated": 12})
        settings = {}
        assert tour.should_show(settings)
        assert tour.remember_seen(settings)
        assert not tour.should_show(settings)
        assert tour.data.load_settings() == {"theme": "dark", "unrelated": 12, tour.SEEN_KEY: True}


def test_failed_save_does_not_claim_persistence():
    settings = {}
    with patch("ops_gui.data.load_settings", return_value={}), patch("ops_gui.data.save_settings", return_value=False):
        assert not tour.remember_seen(settings)
    assert tour.should_show(settings)


def test_tab_target_uses_current_order_and_falls_back_to_settings():
    assert tour.tab_target(["Settings", "SDR", "Home"], "SDR") == 1
    assert tour.tab_target(["Home", "Settings"], "LoRa") == 1
    assert tour.tab_target(["Home"], "LoRa") is None


def test_tab_rect_is_clipped_to_drawn_zone():
    class Bar:
        def tabRect(self, index):
            return QRect(-20, 0, 100, 30)

        def inset(self):
            return 25

        def zone(self):
            return 25, 175

        def height(self):
            return 30

    assert tour.tab_rect(Bar(), 0) == QRect(25, 0, 80, 30)


def test_unpowered_radio_and_mesh_spotlight_the_home_rails():
    steps = tour.build_steps(["Home", "Settings"])
    assert next(s.target for s in steps if s.title == "SDR") == "rail"
    assert next(s.target for s in steps if s.title == "LoRa") == "rail"


@pytest.mark.parametrize("dismiss_with", ["skip_button", "dismiss_button", "next_button"])
def test_depth_tour_card(tmp_path, dismiss_with):
    from types import SimpleNamespace

    from PyQt6.QtCore import QSize, Qt
    from PyQt6.QtGui import QColor
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QTabWidget, QWidget

    from ops_gui import ace_controls, style

    app = QApplication.instance()
    win = QWidget()
    win.resize(900, 480)
    win.settings = {}
    win.names = ["Home", "Settings"]
    win.tabs = QTabWidget(win)
    for name in win.names:
        win.tabs.addTab(QWidget(), name)
    win.home = SimpleNamespace(tiles_view=False, rect_of=lambda target: QRect(0, 0, 50, 50))
    win.current_name = lambda: "Home"
    win.goto = lambda index: None
    style.set_depth_controls(True)
    try:
        style.switch(app, None, "dark", save=False)
        win.show()
        overlay = tour.TourOverlay(win)
        win.tour_overlay = overlay
        with patch.object(tour, "resolve_target", return_value=QRect(0, 0, 400, 30)):
            overlay.start()
            app.processEvents()
            assert overlay.title.font().pixelSize() == 24
            assert overlay.title.font().bold()
            assert overlay.dismiss_button.objectName() == "iconbtn"
            assert overlay.dismiss_button.size() == QSize(ace_controls.CIRCLE_SIZE, ace_controls.CIRCLE_SIZE)
            skip = overlay.skip_button
            assert skip.text() == "Skip"
            assert skip.property("aceCompact")
            assert skip.height() == ace_controls.COMPACT_HEIGHT
            assert skip.width() > skip.height()
            assert skip.geometry().right() < overlay.dismiss_button.geometry().left()
            assert skip.geometry().center().y() == overlay.dismiss_button.geometry().center().y()
            assert skip.geometry().bottom() < overlay.nav.geometry().top()
            assert not ace_controls.round_key(skip.rect(), skip.text(), skip.icon(), skip.objectName())
            assert overlay.nav.height() == ace_controls.COMPACT_HEIGHT
            assert overlay.nav.buttons == (overlay.back_button, overlay.next_button)
            assert [button.text() for button in overlay.nav.buttons] == ["Back", "Next"]
            for button in overlay.nav.buttons:
                assert button.property("aceCompact")
                assert button.height() == ace_controls.COMPACT_HEIGHT
            for left, right in zip(overlay.nav.buttons, overlay.nav.buttons[1:]):
                assert left.geometry().right() + 1 == right.geometry().left()
            image = overlay.nav.grab().toImage()
            seat = ace_controls.pixel_colours()[-1]
            assert image.pixelColor(image.width() // 2, image.height() // 2) == seat
            x = overlay.card.grab().toImage().copy(overlay.dismiss_button.geometry())
            assert x.pixelColor(0, 0) == QColor(style.TOKENS["dark"]["card"])
            assert x.pixelColor(x.width() // 2, 0) != x.pixelColor(0, 0)
            assert not overlay.back_button.isEnabled()
            QTest.mousePress(overlay.next_button, Qt.MouseButton.LeftButton)
            QTest.qWait(150)
            assert overlay.next_button._ace_motion.currentValue() == 1.0
            assert overlay.nav.grab().toImage() != image
            QTest.mouseRelease(overlay.next_button, Qt.MouseButton.LeftButton)
            assert overlay.index == 1
            assert overlay.back_button.isEnabled()
            assert overlay.next_button.hasFocus()
            overlay.act("left")
            assert overlay.back_button.hasFocus()
            overlay.act("right")
            assert overlay.next_button.hasFocus()
            overlay.act("up")
            assert app.focusWidget() in (skip, overlay.dismiss_button)
            if overlay.dismiss_button.hasFocus():
                overlay.act("left")
            assert skip.hasFocus()
            overlay.act("right")
            assert overlay.dismiss_button.hasFocus()
            overlay.act("tab")
            assert overlay.back_button.hasFocus()
            overlay.act("backtab")
            assert overlay.dismiss_button.hasFocus()
            overlay.act("down")
            assert overlay.next_button.hasFocus()
            QTest.mouseClick(overlay.back_button, Qt.MouseButton.LeftButton)
            assert overlay.index == 0
            overlay.index = len(overlay.steps) - 1
            overlay.show_step()
            assert overlay.next_button.text() == "Finish"
            with patch("ops_gui.data.settings_path", return_value=str(tmp_path / "settings.json")):
                QTest.mouseClick(getattr(overlay, dismiss_with), Qt.MouseButton.LeftButton)
                assert win.tour_overlay is None
                assert not overlay.isVisible()
                assert win.settings[tour.SEEN_KEY] is True
                assert tour.data.load_settings()[tour.SEEN_KEY] is True
    finally:
        win.close()
        style.set_depth_controls(False)
        style.switch(app, None, save=False)
