from unittest.mock import patch

import pytest
from PyQt6.QtCore import QRect

from ops_gui import helpview, tour


def test_general_steps_cover_only_shared_ui_and_home():
    steps = tour.build_steps(tour.GENERAL, "Home")
    assert [step.title for step in steps] == [
        "Tabs", "Status row", "Power rails", "Vitals", "Live features", "Depth controls",
    ]
    assert steps[-1].text == helpview.TOUR_GUIDANCE["Depth controls"]
    assert steps[2].text == helpview.TAB_PURPOSE["Home"]
    assert [step.target for step in tour.build_steps(tour.GENERAL, "Settings")] == ["tabs", "status"]


def test_each_section_has_its_own_steps():
    assert set(tour.SECTION_STEPS) == set(helpview.TAB_PURPOSE)
    for name in tour.SECTION_STEPS:
        steps = tour.build_steps(name, name)
        assert steps
        assert all(step.target not in ("tabs", "status") for step in steps)
        if name != "Home":
            assert steps[0].text == helpview.TAB_PURPOSE[name]
            assert len(steps) > 1
    assert not tour.build_steps("Missing section", "Home")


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


def test_section_availability_uses_actual_tab_visibility():
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QTabWidget, QWidget

    tabs = QTabWidget()
    tabs.addTab(QWidget(), "Home")
    tabs.addTab(QWidget(), "SDR")
    win = SimpleNamespace(names=["Home", "SDR"], tabs=tabs)
    assert tour.section_available(win, "Home")
    assert tour.section_available(win, "SDR")
    tabs.setTabVisible(1, False)
    assert not tour.section_available(win, "SDR")
    tabs.setTabVisible(1, True)
    tabs.setTabEnabled(1, False)
    assert not tour.section_available(win, "SDR")
    assert not tour.section_available(win, "LoRa")


@pytest.mark.parametrize("dismiss_with", ["skip_button", "dismiss_button", "next_button"])
def test_depth_tour_card(tmp_path, dismiss_with):
    from types import SimpleNamespace

    from PyQt6.QtCore import Qt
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
    win.goto = lambda index: pytest.fail("Tour must not change tabs")
    style.set_depth_controls(True)
    try:
        style.switch(app, None, "dark", save=False)
        win.show()
        with patch.object(tour, "resolve_target", return_value=QRect(0, 0, 400, 30)):
            overlay = tour.TourOverlay(win)
            win.tour_overlay = overlay
            overlay.start()
            app.processEvents()
            assert overlay.title.font().pixelSize() == 24
            assert overlay.title.font().bold()
            assert overlay.dismiss_button.accessibleName() == "Dismiss guided tour"
            assert overlay.dismiss_button.text() == "X"
            assert {key.font().pixelSize() for key in overlay.buttons} == {16}
            assert overlay.exit_keys.buttons == (overlay.skip_button, overlay.dismiss_button)
            assert overlay.exit_keys.width() == sum(key.width() for key in overlay.exit_keys.buttons)
            assert overlay.skip_button.width() > overlay.dismiss_button.width()
            skip = overlay.skip_button
            assert skip.text() == "Skip"
            assert skip.property("aceCompact")
            assert skip.height() == ace_controls.COMPACT_HEIGHT
            assert skip.width() > skip.height()
            assert skip.geometry().right() + 1 == overlay.dismiss_button.geometry().left()
            assert skip.geometry().center().y() == overlay.dismiss_button.geometry().center().y()
            assert overlay.exit_keys.geometry().bottom() < overlay.nav.geometry().top()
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
            seat = ace_controls.KEYWAY_PALETTE[style.theme()]
            for strip in (overlay.nav, overlay.exit_keys):
                keys = strip.grab().toImage()
                seam = strip.buttons[1].x()
                assert keys.pixelColor(seam, keys.height() // 2).name() in seat
                assert strip.width() == sum(key.width() for key in strip.buttons)
            next_width = overlay.next_button.width()
            assert not overlay.back_button.isEnabled()
            QTest.mousePress(overlay.next_button, Qt.MouseButton.LeftButton)
            # Wait for the press animation to finish rather than a fixed 150 ms: under a loaded
            # parallel run the timer can land a frame short (0.9997), which made this flaky.
            for _ in range(200):                        # up to ~2 s; usually done after the first ~150 ms
                if overlay.next_button._ace_motion.currentValue() >= 1.0:
                    break
                QTest.qWait(10)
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
            app.processEvents()
            assert overlay.next_button.width() > next_width
            assert overlay.nav.width() == sum(key.width() for key in overlay.nav.buttons)
            assert overlay.card.rect().contains(overlay.nav.geometry())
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


def test_real_window_general_and_section_replay(tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication
    from ops_gui import app, data

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    data.save_settings({"theme": "dark"})
    win = app.build_window()
    qt = QApplication.instance()
    try:
        win.resize(1280, 480)
        win.show()
        qt.processEvents()
        initial = win.tour_overlay
        assert initial is not None and initial.section == tour.GENERAL
        assert win.current_name() == "Home"
        changes = []
        win.tabs.currentChanged.connect(changes.append)
        while win.tour_overlay is not None:
            assert not initial.spotlight.isEmpty()
            initial.move(1)
        assert not changes
        assert win.settings[tour.SEEN_KEY] is True

        win.goto(win.names.index("Wi-Fi"))
        qt.processEvents()
        changes.clear()
        win.settings.pop(tour.SEEN_KEY)
        data.save_settings(win.settings)
        win.start_section_tour()
        overlay = win.tour_overlay
        assert overlay is not None and overlay.section == "Wi-Fi"
        assert len(overlay.steps) > 1
        while win.tour_overlay is not None:
            assert not overlay.spotlight.isEmpty()
            overlay.move(1)
        assert not changes
        assert win.current_name() == "Wi-Fi"
        assert tour.should_show(win.settings)
        assert tour.should_show(data.load_settings())

        win.start_section_tour()
        assert win.tour_overlay is not None
        win.tour_overlay.dismiss()
        win.start_guided_tour("Home")
        assert win.tour_overlay is None
        win.start_guided_tour("SDR")
        assert win.tour_overlay is None
        win.start_guided_tour()
        assert win.tour_overlay is not None
        assert [step.target for step in win.tour_overlay.steps] == ["tabs", "status"]
        win.tour_overlay.dismiss()
        assert not changes
        win.start_section_tour()
        win.goto(win.names.index("Home"))
        assert win.tour_overlay is None
        assert win.current_name() == "Home"
    finally:
        win.close()
