"""The Network tab names a missing nmap, iperf3 or tcpdump and offers the installer's Network tools feature."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import aiov2_ctl as ctl
from ops_agent import netscan
from ops_gui import net_panel as panel

LINK = {"name": "eth0", "carrier": True, "addresses": ["192.168.1.5/24"]}


def lacking(*gone):
    return lambda name: None if name in gone else "/usr/bin/" + name


def test_the_installer_feature_brings_the_three_programs_and_is_off_by_default():
    row = ctl.feature_row(panel.NET_TOOLS_FEATURE)
    assert row["title"] == "Network tools"
    assert row["apt"][:3] == tuple(name for name, _ in panel.NET_TOOLS) == ctl.NETWORK_TAB_TOOLS
    assert (row["required"], row["default"], row.get("hidden", False)) == (False, False, False)
    assert ctl.feature_tier("nettools") == "optional"
    assert ctl.resolve_features(["nettools"]) == ["core", "nettools"]
    assert "nettools" not in ctl.default_features()


def test_full_kit_and_the_security_group_tick_it_and_no_other_does():
    offered = ctl.feature_keys()
    for name, _, _ in ctl.FEATURE_GROUPS:
        assert ("nettools" in ctl.feature_group(name, offered)[1]) == (name in ("full", "security")), name


def test_the_plan_installs_only_through_the_reviewed_apt_step():
    facts = ctl.hardware_facts(usb_ids=set(), environ={}, exists=lambda p: False, listdir=lambda p: [])
    state = {"installed": set(), "unavailable": set(), "present": set()}
    steps = [s for s in ctl.install_plan(["nettools"], facts, state) if s["feature"] == "nettools"]
    assert [(s["kind"], tuple(s["packages"])) for s in steps] == [("apt", ctl.feature_row("nettools")["apt"])]
    assert not any(s.get("enables") or s.get("starts_at_login") for s in steps)


def test_a_missing_program_makes_the_feature_incomplete():
    extras = set(ctl.SKIPPABLE_PACKAGES["nettools"])
    state = {"installed": {"nmap", "iperf3", "tcpdump"} | extras, "present": {"nettools-nmap", "nettools-iperf3"}}
    assert ctl.feature_missing("nettools", state) == ["the tcpdump executable"]
    assert ctl.feature_missing("nettools", {"installed": {"nmap"} | extras, "present": set()}) == [
        "the package iperf3", "the package tcpdump"]
    # Programs someone installed themselves are never adopted as this tool's to manage.
    present = {"exe", "completion", "rails-unit", "nettools-nmap", "nettools-iperf3", "nettools-tcpdump"}
    assert "nettools" not in ctl.features_in_place({"installed": {"nmap", "iperf3", "tcpdump"}, "present": present})


def test_missing_tools_and_the_words_for_them():
    assert panel.missing_tools(lacking()) == ()
    assert panel.missing_tools(lacking("nmap", "tcpdump")) == ("nmap", "tcpdump")
    assert panel.tools_notice(()) == ""
    notice = panel.tools_notice(("nmap", "iperf3", "tcpdump"))
    assert notice.startswith("Not installed: nmap (scan), iperf3 (speed test against your own server), "
                             "tcpdump (traffic listening).")
    assert "Set up network tools" in notice and "review and approve" in notice
    assert "Set up network tools" not in panel.tools_notice(("nmap",), offer=False)
    assert panel.tool_missing_text("nmap") == ("Scan needs nmap, which is not installed. "
                                               "Choose Set up network tools to review and add it.")
    assert "installer" in panel.tool_missing_text("tcpdump", offer=False)
    for text in (notice, panel.tool_missing_text("iperf3"), panel.tool_missing_text("iperf3", offer=False)):
        assert "\u2014" not in text and "\u2013" not in text


@pytest.fixture
def page(monkeypatch):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    if not isinstance(app, QApplication):
        pytest.skip("a QCoreApplication already exists")

    def make(*gone, setup=True, settings=None):
        monkeypatch.setattr(panel.shutil, "which", lacking(*gone))
        win = SimpleNamespace(settings={"traffic_monitor": True, **(settings or {})},
                              ask=Mock(return_value=True), activity=Mock())
        if setup:
            win.show_decoder_feature = Mock()
        widget = panel.build_panel(win)
        widget.info = dict(LINK)
        widget.check_tools()
        widget.sync()
        return widget, win

    # Nothing here may run a program, start a thread or open a capture unless a test says so.
    monkeypatch.setattr(panel.subprocess, "run", Mock(side_effect=AssertionError("ran a program")))
    monkeypatch.setattr(panel.threading, "Thread", Mock())
    monkeypatch.setattr(netscan, "NmapRunner", Mock())
    return make


def test_nothing_is_offered_while_every_program_is_there(page):
    widget, win = page()
    assert widget.tools_note.isHidden() and widget.tools_b.isHidden()
    assert widget.scan_b.toolTip() == "" and widget.traffic_b.toolTip() == ""
    widget.scan()                                            # unchanged: the usual question, then the runner
    assert win.ask.call_count == 1
    netscan.NmapRunner.assert_called_once()
    win.show_decoder_feature.assert_not_called()


def test_a_scan_without_nmap_says_so_and_starts_nothing(page):
    widget, win = page("nmap")
    assert not widget.tools_note.isHidden() and not widget.tools_b.isHidden()
    assert widget.tools_b.text() == "Set up network tools"
    assert "nmap (scan)" in widget.tools_note.text() and "iperf3" not in widget.tools_note.text()
    assert widget.scan_b.toolTip() == "nmap is not installed"
    widget.scan()
    assert widget.note.text() == panel.tool_missing_text("nmap")
    win.ask.assert_not_called()
    netscan.NmapRunner.assert_not_called()
    assert widget.runner is None
    win.show_decoder_feature.assert_not_called()             # looking and refusing never opens setup by itself


def test_the_one_action_opens_the_feature_review_and_nothing_else(page):
    widget, win = page("nmap", "iperf3", "tcpdump")
    widget.tools_b.click()
    win.show_decoder_feature.assert_called_once_with("nettools")
    win.ask.assert_not_called()
    panel.threading.Thread.assert_not_called()
    netscan.NmapRunner.assert_not_called()
    assert widget.runner is None and widget.capture is None and not widget.speeding


def test_setup_waits_for_running_work(page):
    widget, win = page("iperf3")
    widget.runner = Mock()
    widget.setup_tools()
    win.show_decoder_feature.assert_not_called()
    assert "before opening setup" in widget.note.text()
    widget.runner = None
    widget.setup_tools()
    win.show_decoder_feature.assert_called_once_with("nettools")


def test_a_speed_test_needs_iperf3_only_for_a_named_server(page, monkeypatch):
    monkeypatch.setattr(netscan, "speed_test", Mock())
    widget, win = page("iperf3", settings={"speedtest_server": "local.example"})
    widget.speed()
    assert widget.note.text() == panel.tool_missing_text("iperf3")
    win.ask.assert_not_called()
    panel.threading.Thread.assert_not_called()
    assert not widget.speeding
    win.settings.pop("speedtest_server")                     # the download test runs without it, as before
    widget.speed()
    assert "speed.cloudflare.com" in win.ask.call_args.args[0]
    assert widget.speeding


def test_traffic_without_tcpdump_says_so_and_opens_no_capture(page, monkeypatch):
    widget, win = page("tcpdump")
    widget.traffic_mod = Mock()
    widget.traffic_mod.Capture.return_value.start.return_value = None
    assert widget.traffic_b.toolTip() == "tcpdump is not installed"
    assert widget.traffic_note.text() == panel.tool_missing_text("tcpdump")
    widget.toggle_traffic()
    widget.traffic_mod.Capture.assert_not_called()
    assert widget.capture is None
    assert widget.traffic_note.text() == panel.tool_missing_text("tcpdump")
    monkeypatch.setattr(panel.shutil, "which", lacking())    # added since: the line goes and the tab works
    widget.check_tools()
    assert widget.tools_note.isHidden() and widget.tools_b.isHidden()
    assert "tcpdump" not in widget.traffic_note.text()
    widget.toggle_traffic()
    widget.traffic_mod.Capture.assert_called_once()


def test_without_the_settings_page_the_tab_still_says_what_is_missing(page):
    widget, win = page("nmap", setup=False)
    assert not widget.tools_note.isHidden() and widget.tools_b.isHidden()
    assert "installer" in widget.tools_note.text()
    widget.scan()
    assert "Set up network tools" not in widget.note.text() and "nmap" in widget.note.text()
    win.ask.assert_not_called()
