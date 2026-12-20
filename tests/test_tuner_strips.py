from ops_gui import ace_controls, sdr_panel


def test_tuner_strips_preserve_boundaries_and_flat_spacing():
    for width in (800, 1263, 1280):
        flat = sdr_panel.layout(width, 480)
        depth = sdr_panel.layout(width, 480, depth=True)
        for name in ("modes", "steps"):
            row = depth[name]
            assert all(a[0] + a[2] == b[0] for a, b in zip(row, row[1:]))
            assert row[0][0] == flat[name][0][0]
            assert row[-1][0] + row[-1][2] == flat[name][-1][0] + flat[name][-1][2]
            assert flat[name][0][0] + flat[name][0][2] < flat[name][1][0]
        x, y, w, h = depth["listen"]["switch"]
        for name in ("vol_down", "vol_up", "sq_down", "sq_up", "gain"):
            _, top, _, height = depth[name]
            assert height == ace_controls.COMPACT_HEIGHT
            assert abs((2 * top + height) - (2 * y + h)) <= 1


def test_handheld_tuner_has_compact_modes_and_matching_selectors(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QApplication, QCheckBox
    from ops_gui import style
    from tests.test_text_fit_short_screen import assert_full_depth_label

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    previous = style.DEPTH_CONTROLS
    page, _, _ = sdr_panel.build_panel(SimpleNamespace(theme="dark"), QCheckBox)
    if hasattr(page, "sched_timer"):
        page.sched_timer.stop()
    try:
        page.show()
        for depth in (False, True, False):
            style.set_depth_controls(depth)
            page.setStyleSheet(style.stylesheet("dark"))
            for height in (480, 720):
                page.resize(1280, height)
                app.processEvents()
                modes = list(page.mode_buttons.values())
                assert [b.text() for b in modes] == list(sdr_panel.MODES)
                buttons = modes + [page.scan_btn, page.ant_btn]
                assert all(b.width() <= 84 and b.fontMetrics().horizontalAdvance(b.text()) < b.width()
                           for b in buttons)
                if not style.SPECTRAL and not style.FONT_OVERRIDE:
                    for control in (*buttons, *page.step_buttons, page.band, page.cb, page.preset, page.upconv):
                        assert control.font().pixelSize() == 16, control.font().toString()
                assert page.scan_btn.x() == page.ant_btn.x()
                for field in (page.entry, page.band, page.cb, page.preset, page.upconv):
                    assert field.y() == page.ant_btn.y()
                    assert field.height() == page.ant_btn.height()
                if depth:
                    for b in buttons:
                        assert_full_depth_label(b)
                    assert page.ant_btn.height() == page.scan_btn.height() == ace_controls.COMPACT_HEIGHT
                    h = modes[0].height()
                    assert h == ace_controls.COMPACT_HEIGHT
                    rim, _, drop, _ = ace_controls.depth_metrics(h)
                    assert h - rim - drop >= sdr_panel.DEPTH_FACE_MIN
                    assert modes[0]._ace_shoulder == "first" and modes[-1]._ace_shoulder == "last"
                    assert all(b._ace_shoulder == "middle" for b in modes[1:-1])
                else:
                    assert all(not hasattr(b, "_ace_shoulder") for b in modes)
    finally:
        page.close()
        page.deleteLater()
        style.set_depth_controls(previous)


def test_tuning_menu_fits_complete_rows_and_long_channels(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QApplication, QCheckBox

    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    app = QApplication.instance() or QApplication([])
    panel, _, _ = sdr_panel.build_panel(SimpleNamespace(theme="dark"), QCheckBox)
    panel.sched_timer.stop()
    panel.resize(800, 480)
    panel.show()
    try:
        panel.cb.addItems([f"CEPT{n} - 27.185000 - FM" for n in range(1, 41)])
        for picker in (panel.upconv, panel.cb):
            picker.setEnabled(True)
            selected = picker.currentIndex()
            picker.showPopup()
            app.processEvents()
            view = picker.view()
            assert view.isVisible()
            assert view.viewport().width() >= view.sizeHintForColumn(0)
            rows = min(picker.count(), picker.maxVisibleItems())
            assert view.viewport().height() >= rows * view.sizeHintForRow(0)
            picker.hidePopup()
            assert picker.currentIndex() == selected
    finally:
        panel.close()
        panel.deleteLater()
