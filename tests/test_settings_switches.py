"""Settings shares the rail switch and its state at the uConsole's screen size."""
import pytest
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QCheckBox, QLineEdit, QListWidget, QPushButton, QScrollArea

from ops_gui import app, dashboard, data, home_panel, slideswitch, style, watchlist


@pytest.mark.parametrize("skin", [None, "orbiter"])
def test_settings_switches_offscreen(offline_layout, tmp_path, monkeypatch, skin):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(watchlist, "WATCHLIST_PATH", str(tmp_path / "watchlist.json"))
    data.save_settings({"theme": "dark", "guided_tour_seen": True, "reduce_motion": True,
                        "quiet_mode": True, "mesh_want_ack": True})
    qt = QApplication.instance()
    monkeypatch.setattr("ops_gui.port_activity.sample", lambda *args: {})
    win = app.build_window()
    try:
        if style.SPECTRAL != skin:
            win.set_spectral_look(skin)
        win.tabs.setCurrentIndex(list(win.names).index("Settings"))
        win.resize(1280, 480)
        win.show()
        qt.processEvents()
        settings = win.pages["Settings"]
        Switch = type(win.power_page.auto_switch)
        switches = settings.findChildren(Switch)
        assert len(switches) >= 40
        assert (win.width(), win.height()) == (1280, 480)
        assert all((sw.width(), sw.height()) == (slideswitch.WIDTH, slideswitch.HEIGHT) for sw in switches)
        system = next(settings.widget(i) for i in range(settings.count()) if settings.tabText(i) == "System")
        monkeypatch.setattr(system, "reload", lambda: None)
        for index in range(settings.count()):
            settings.setCurrentIndex(index)
            qt.processEvents()
            page = settings.widget(index)
            assert not [box.text() for box in page.findChildren(QCheckBox) if box.isVisible()], settings.tabText(index)
            if isinstance(page, QScrollArea) and page.findChildren(Switch):
                assert page.horizontalScrollBar().maximum() == 0, settings.tabText(index)

        def switch(name):
            return next(sw for sw in switches if sw.accessibleName() == name)

        glow = switch("Edge glow")
        assert glow.isChecked()
        stock = next(b for b in settings.findChildren(QPushButton) if b.text() == "Stock")
        internal = next(b for b in settings.findChildren(QPushButton) if b.text() == "Internal USB-C")
        assert internal.isEnabled()
        stock.click()
        assert not internal.isEnabled()
        assert not win.edge_overlay.expansion
        assert data.load_settings()["edge_glow_v2"] is False
        right = next(b for b in settings.findChildren(QPushButton) if b.text() == "Right USB-A")
        detections = iter([{"1-1"}, {"1-1", "1-3"}])
        monkeypatch.setattr("ops_gui.port_activity.usb_sockets", lambda: next(detections))
        monkeypatch.setattr("ops_gui.dialogs.confirm", lambda *args, **kwargs: True)
        right.click()
        assert data.load_settings()["edge_glow_usb"] == {"usb-a": "1-3"}
        glow.click()
        assert data.load_settings()["edge_glow"] is False
        assert win.edge_overlay is None
        glow.click()
        assert data.load_settings()["edge_glow"] is True
        assert win.edge_overlay is not None
        mode = next(b for b in settings.findChildren(QPushButton) if b.text() == "Per port")
        mode.click()
        assert mode.isChecked()
        assert data.load_settings()["edge_glow_theme"] is False
        assert win.edge_overlay is not None
        glow.click()
        assert data.load_settings()["edge_glow"] is False
        assert win.edge_overlay is None

        network_time = switch("Network time")
        assert not network_time.isEnabled()
        system.state = {"clock": {"NTP": "yes"}}
        system.ntp.setEnabled(True)
        assert network_time.isEnabled() and network_time.isChecked()
        requests = []
        monkeypatch.setattr(system, "apply", lambda _cmd, expected: requests.append(expected))
        network_time.click()
        assert requests == [("ntp", False)]
        assert network_time.isChecked()
        system.state["clock"]["NTP"] = "no"
        system.ntp.setEnabled(False)
        assert not network_time.isEnabled() and not network_time.isChecked()

        quiet = switch("Quiet mode")
        assert quiet.isChecked()
        QTest.qWait(150)
        assert quiet.get_knob() == 1.0
        quiet.click()
        assert not quiet.isChecked() and quiet.get_knob() == 0.0
        assert data.load_settings()["quiet_mode"] is False
        win.settings["quiet_mode"] = True
        win.settings_refresh()
        assert quiet.isChecked() and quiet.get_knob() == 1.0
        assert data.load_settings()["quiet_mode"] is False

        battery = switch("Battery")
        assert battery.isChecked()
        battery.click()
        assert not dashboard.status_shown(win.dash, "battery")
        win.set_dashboard(dashboard.default())
        assert battery.isChecked() and battery.get_knob() == 1.0

        map_tab = switch("Show the Map tab")
        was_shown = map_tab.isChecked()
        map_tab.click()
        assert data.load_settings()["map_tab"] is not was_shown
        assert map_tab.isChecked() is not was_shown

        tile = switch("Wi-Fi")
        assert tile.isChecked()
        tile.click()
        assert "Wi-Fi" in data.load_settings()[home_panel.HIDDEN_TILES_KEY]

        rule = switch("Selected watch rule enabled")
        assert not rule.isEnabled()
        win.watchlist.add("word", "test rule")
        win.settings_refresh()
        watch_page = next(settings.widget(i) for i in range(settings.count()) if settings.tabText(i) == "Watch list")
        rules = watch_page.findChild(QListWidget)
        rules.setCurrentRow(0)
        assert rule.isEnabled() and rule.isChecked()
        rule.click()
        assert not win.watchlist.rules[0]["enabled"]
        assert rules.currentRow() == 0 and not rule.isChecked()
        rule.click()
        assert win.watchlist.rules[0]["enabled"]

        # The utilities are tools, not preferences: they live on the Tools tab and share the same switch.
        tools = win.pages["Tools"]
        assert "Utilities" not in [settings.tabText(i) for i in range(settings.count())]
        win.tabs.setCurrentIndex(list(win.names).index("Tools"))
        qt.processEvents()
        symbols = next(sw for sw in tools.findChildren(Switch) if sw.accessibleName() == "Include symbols")
        assert (symbols.width(), symbols.height()) == (slideswitch.WIDTH, slideswitch.HEIGHT)
        assert symbols.isChecked()
        symbols.click()
        assert not symbols.isChecked() and symbols.get_knob() == 0.0
        utilities = next(tools.widget(i) for i in range(tools.count()) if tools.tabText(i) == "Utilities")
        generate = next(b for b in utilities.findChildren(QPushButton) if b.text() == "Generate")
        password = next(w for w in utilities.findChildren(QLineEdit) if w.accessibleName() == "Generated password")
        generate.click()
        assert password.text().isalnum()
        symbols.click()
        assert not password.text()
    finally:
        offline_layout(win)
        style.set_depth_controls(False)
        style.switch(qt, None, save=False)
