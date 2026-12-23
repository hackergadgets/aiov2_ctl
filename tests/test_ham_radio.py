"""The optional amateur radio programs: off by default, installed and nothing more, and never stopped by one
package a system does not carry. The grid square they ask for is on the GPS tab."""
from types import SimpleNamespace

import pytest

import aiov2_ctl as ctl

KEY = "hamradio"
PACKAGES = ("wsjtx", "js8call", "fldigi", "pat", "chirp", "klog", "qsstv")
FACTS = ctl.hardware_facts(usb_ids=set(), environ={}, exists=lambda p: False, listdir=lambda p: [])
CORE = {"exe", "completion", "rails-unit"}


def state(installed=(), unavailable=(), present=()):
    return {"installed": set(installed), "unavailable": set(unavailable), "present": set(present)}


def test_it_is_offered_and_off_by_default():
    row = ctl.feature_row(KEY)
    assert row["apt"] == PACKAGES
    assert (row["required"], row["default"], row.get("hidden", False)) == (False, False, False)
    assert row["title"] in ctl.format_features(state(), FACTS)
    assert KEY not in ctl.default_features()
    assert KEY not in ctl.select_features(["--bootstrap"], FACTS, state())
    assert ctl.select_features(["--only", KEY], FACTS, state()) == ["core", KEY]
    assert KEY not in ctl.feature_group("security", ctl.feature_keys())[1]


def test_it_only_installs_packages():
    steps = [s for s in ctl.install_plan([KEY], FACTS, state()) if s["feature"] == KEY]
    assert [(s["kind"], tuple(s["packages"])) for s in steps] == [("apt", PACKAGES)]
    assert not any(s.get("enables") or s.get("starts_at_login") for s in steps)


@pytest.mark.parametrize("gone", PACKAGES)
def test_an_unavailable_package_is_named_and_the_rest_still_goes_in(gone, monkeypatch):
    plan = [s for s in ctl.install_plan([KEY], FACTS, state(unavailable={gone})) if s["feature"] == KEY]
    assert [s["kind"] for s in plan] == ["apt", "note"]
    assert plan[1]["detail"].startswith(gone + " ") and "skipped" in plan[1]["detail"]
    here, ran = set(), []

    def install(argv, **_):
        ran.append(argv)
        here.update(p for p in PACKAGES if p in argv)
        return 0

    monkeypatch.setattr(ctl, "package_installed", lambda p: p in here)
    monkeypatch.setattr(ctl, "package_available", lambda p: p != gone)
    monkeypatch.setattr(ctl, "install_call", install)
    assert ctl._act_apt(plan[0], {"apt_updated": True}) == ("done", f"{gone} not in the package sources, skipped")
    assert ran == [ctl.apt_install_argv([p for p in PACKAGES if p != gone])]


def test_the_report_counts_only_what_this_system_can_have():
    def shown(st):
        report = ctl.features_report(st, {"features": ["core", KEY]}, FACTS)
        return next(r for r in report["features"] if r["key"] == KEY)

    rest = [p for p in PACKAGES if p != "klog"]
    without = state(rest, {"klog"}, CORE)
    assert ctl.feature_missing(KEY, without) == [] and shown(without)["installed"]
    lost = state(rest, (), CORE)
    assert ctl.feature_missing(KEY, lost) == ["the package klog"]
    assert ctl.feature_installed(KEY, lost) == "partly"


def test_removal_takes_its_packages_and_programs_already_here_are_not_adopted():
    assert ctl.uninstall_selection([KEY]) == [KEY]
    assert ctl.packages_to_remove([KEY], ["core", KEY], set(PACKAGES[1:])) == list(PACKAGES[1:])
    assert KEY not in ctl.features_in_place(state(PACKAGES, (), CORE))


def test_the_gps_tab_shows_and_copies_the_grid_square(offline_layout, monkeypatch):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication, QCheckBox, QWidget
    from ops_gui import gps_panel

    win = QWidget()
    page, _, _ = gps_panel.build_panel(win, QCheckBox)
    live = page.live
    clipboard = QApplication.clipboard()
    try:
        assert live.grid_b.focusPolicy() == Qt.FocusPolicy.StrongFocus and not live.grid_b.isEnabled()
        clipboard.setText("before")
        live.gps = SimpleNamespace(current_fix=lambda: None)
        live.copy_grid()
        assert clipboard.text() == "before" and "live GPS fix" in live.status.text()
        live.gps = SimpleNamespace(current_fix=lambda: {"lat": 51.5, "lon": -0.1, "mode": 3})
        live.set_position_ready(True)
        live.grid_b.click()
        assert clipboard.text() == "IO91wm" and live.status.text() == "Grid square IO91wm copied."
    finally:
        live.gps = None
        page.deleteLater()
        win.deleteLater()
