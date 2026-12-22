"""The optional security tool groups: off by default, the same on Debian and Kali, and never stopped by one
package a system does not carry."""
import pytest

import aiov2_ctl as ctl

GROUPS = {
    "nettools": ("nmap", "iperf3", "tcpdump", "masscan", "arp-scan", "netdiscover", "nbtscan", "smbclient", "snmp",
                 "onesixtyone", "sslscan", "testssl.sh"),
    "webtools": ("nikto", "whatweb", "dirb", "gobuster", "ffuf", "wfuzz", "sqlmap", "dnsrecon", "dnsenum", "whois"),
    "passtools": ("john", "hashcat", "hydra", "medusa", "ncrack", "cewl", "crunch"),
    "wirelesstools": ("aircrack-ng", "hcxtools", "hcxdumptool", "reaver", "bully", "wifite", "macchanger",
                      "bettercap", "wireshark", "tshark"),
}
FACTS = ctl.hardware_facts(usb_ids=set(), environ={}, exists=lambda p: False, listdir=lambda p: [])
CORE = {"exe", "completion", "rails-unit"}
TAB_TOOLS = {"nettools-nmap", "nettools-iperf3", "nettools-tcpdump"}


def state(installed=(), unavailable=(), present=()):
    return {"installed": set(installed), "unavailable": set(unavailable), "present": set(present)}


def report_row(key, st, recorded=(), policy=None):
    report = ctl.features_report(st, {"features": ["core", *recorded]}, FACTS, policy=policy)
    return next(r for r in report["features"] if r["key"] == key)


@pytest.mark.parametrize("key", GROUPS)
def test_each_group_is_offered_and_off_by_default(key):
    row = ctl.feature_row(key)
    assert row["apt"] == GROUPS[key]
    assert (row["required"], row["default"], row.get("hidden", False)) == (False, False, False)
    assert row["title"] in ctl.format_features(state(), FACTS)
    assert key not in ctl.default_features()
    assert key not in ctl.select_features(["--bootstrap"], FACTS, state())
    assert ctl.select_features(["--only", key], FACTS, state()) == ["core", key]
    shown = report_row(key, state())
    assert (shown["tier"], shown["installed"], shown["wanted"], shown["adds"]) == ("optional", False, False, [])
    assert "\u2014" not in row["summary"] and "\u2013" not in row["summary"]


def test_the_security_group_ticks_the_four_and_nothing_else():
    assert ctl.feature_group("security", ctl.feature_keys()) == ("Security tools", list(GROUPS))


@pytest.mark.parametrize("key,gone", [("nettools", "masscan"), ("webtools", "nikto"), ("passtools", "ncrack"),
                                      ("wirelesstools", "bully")])
def test_an_unavailable_package_is_reported_and_the_rest_still_goes_in(key, gone, monkeypatch):
    st = state(unavailable={gone})
    plan = [s for s in ctl.install_plan([key], FACTS, st) if s["feature"] == key]
    assert [s["kind"] for s in plan] == ["apt", "note"]
    assert gone in plan[1]["detail"] and "skipped" in plan[1]["detail"] and not plan[1].get("blocks")
    monkeypatch.setattr(ctl, "package_preview", lambda commands, unavailable, dirs, **_: {
        "commands": commands, "unavailable": unavailable, "notes": [], "errors": []})
    preview = ctl.plan_package_preview(plan, st)
    assert preview["commands"] == [ctl.apt_install_argv([p for p in GROUPS[key] if p != gone])]
    assert preview["unavailable"] == {gone} and not preview["errors"]

    here, ran = set(), []

    def install(argv, **_):
        ran.append(argv)
        here.update(p for p in GROUPS[key] if p in argv)
        return 0

    monkeypatch.setattr(ctl, "package_installed", lambda p: p in here)
    monkeypatch.setattr(ctl, "package_available", lambda p: p != gone)
    monkeypatch.setattr(ctl, "_missing_decoder_tools", lambda k: [p for p in ctl.NETWORK_TAB_TOOLS if p not in here])
    monkeypatch.setattr(ctl, "install_call", install)
    status, words = ctl._act_apt(plan[0], {"apt_updated": True})
    assert (status, words) == ("done", f"{gone} not in the package sources, skipped")
    assert ran == preview["commands"]
    # A second run, or a repair, finds nothing to do and still does not fail.
    assert ctl._act_apt(plan[0], {"apt_updated": True})[0] == "note"
    assert len(ran) == 1


@pytest.mark.parametrize("key", GROUPS)
def test_missing_counts_only_what_this_system_can_have(key):
    packages = GROUPS[key]
    last = packages[-1]
    present = CORE | (TAB_TOOLS if key == "nettools" else set())
    without = state(packages[:-1], {last}, present)
    assert ctl.feature_installed(key, without) == "yes"
    assert ctl.feature_missing(key, without) == []
    assert report_row(key, without, [key])["installed"] and report_row(key, without, [key])["usable"]
    # The same package, once it can be had, is missing and a repair goes for it.
    lost = state(packages[:-1], (), present)
    assert ctl.feature_installed(key, lost) == "partly"
    assert ctl.feature_missing(key, lost) == [f"the package {last}"]
    assert ctl.repair_selection(lost, {"features": ["core", key]}) == ["core", key]
    assert f"missing: the package {last}" in ctl.format_repair(["core", key], lost)
    # A system that has none of them has not got the feature.
    assert ctl.feature_installed(key, state((), packages, CORE)) == "no"


def test_a_repair_puts_back_only_what_was_lost(monkeypatch):
    here, ran = set(GROUPS["passtools"]) - {"hydra"}, []
    monkeypatch.setattr(ctl, "package_installed", lambda p: p in here)
    monkeypatch.setattr(ctl, "package_available", lambda p: True)
    monkeypatch.setattr(ctl, "install_call", lambda argv, **_: ran.append(argv) or 0)
    step = next(s for s in ctl.install_plan(["passtools"], FACTS, state(here)) if s["id"] == "passtools.apt")
    assert ctl._act_apt(step, {"apt_updated": True}) == ("done", "")
    assert ran == [ctl.apt_install_argv(["hydra"])]


def test_a_broken_network_tab_program_is_repaired_even_with_a_package_skipped(monkeypatch):
    here, broken, ran = set(GROUPS["nettools"]) - {"masscan"}, ["nmap"], []

    def install(argv, **_):
        ran.append(argv)
        broken.clear()
        return 0

    monkeypatch.setattr(ctl, "package_installed", lambda p: p in here)
    monkeypatch.setattr(ctl, "package_available", lambda p: p != "masscan")
    monkeypatch.setattr(ctl, "_missing_decoder_tools", lambda k: list(broken))
    monkeypatch.setattr(ctl, "install_call", install)
    monkeypatch.setattr(ctl, "package_preview", lambda commands, unavailable, dirs, **_: {
        "commands": commands, "notes": [], "errors": []})
    st = state(here, {"masscan"}, CORE | TAB_TOOLS - {"nettools-nmap"})
    plan = ctl.install_plan(["nettools"], FACTS, st)
    commands = ctl.plan_package_preview(plan, st)["commands"]
    assert commands == [ctl._decoder_repair_argv(["nmap"])]
    step = next(s for s in plan if s["id"] == "nettools.apt")
    assert ctl._act_apt(step, {"apt_updated": True}) == ("note", "masscan not in the package sources, skipped")
    assert ran == commands


def test_an_update_skips_an_extra_but_not_a_program_the_network_tab_needs(monkeypatch):
    monkeypatch.setattr(ctl, "_missing_decoder_tools", lambda k: ["nmap"])
    policy = {p: {"installed": "1", "candidate": "1"} for p in GROUPS["nettools"] if p != "masscan"}
    plan = ctl.feature_update_plan("nettools", policy)
    assert (plan["unavailable"], plan["install"], plan["repair"]) == (["masscan"], [], ["nmap"])
    assert ctl.required_unavailable("nettools", plan["unavailable"]) == []
    assert ctl.required_unavailable("nettools", ["nmap", "masscan"]) == ["nmap"]
    assert ctl.required_unavailable("aprs", ["direwolf"]) == ["direwolf"]


@pytest.mark.parametrize("key", GROUPS)
def test_removing_takes_only_packages_nothing_else_uses(key):
    assert ctl.uninstall_selection([key]) == [key]
    assert ctl.uninstall_plan([key], state(GROUPS[key])) == []
    assert ctl.packages_to_remove([key], ["core", key], set(GROUPS[key])) == list(GROUPS[key])
    others = [k for k in GROUPS if k != key]
    assert ctl.packages_to_remove([key], ["core", *others], set(GROUPS[key])) == list(GROUPS[key])


def test_packages_shared_with_authorised_wifi_testing_stay_while_it_is_installed():
    here = set(GROUPS["wirelesstools"])
    gone = ctl.packages_to_remove(["wirelesstools"], ["core", "wirelesstools", "wifi-active"], here)
    assert gone == ["wifite", "macchanger", "wireshark", "tshark"]


def test_the_wireless_group_does_not_open_the_wifi_testing_gate():
    st = state(GROUPS["wirelesstools"] + ctl.feature_row("wifi-active")["apt"], (), CORE)
    assert ctl.feature_installed("wifi-active", st) == "no"
    steps = [s for s in ctl.install_plan(["wirelesstools"], FACTS, st) if s["feature"] == "wirelesstools"]
    assert [s["kind"] for s in steps] == ["apt"]
    assert "wifi-active" not in ctl.resolve_features(["wirelesstools"])


def test_tools_a_system_came_with_are_not_adopted():
    st = state([p for packages in GROUPS.values() for p in packages], (), CORE | TAB_TOOLS)
    assert not set(GROUPS) & set(ctl.features_in_place(st))


def test_the_installer_window_offers_the_groups(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication, QPushButton
    app = QApplication.instance() or QApplication([])
    if not isinstance(app, QApplication):
        pytest.skip("a QCoreApplication already exists")
    monkeypatch.setattr(ctl, "load_install_meta", lambda *a, **k: None)
    window = ctl.build_installer_window(state=state(), facts=FACTS, how="sudo")
    assert set(GROUPS) <= set(window.boxes)
    assert not any(window.boxes[key].isChecked() for key in GROUPS)
    next(b for b in window.findChildren(QPushButton) if b.text() == "Security tools").click()
    assert all(window.boxes[key].isChecked() for key in GROUPS)
    assert not window.boxes["autostart"].isChecked()
    window.deleteLater()
