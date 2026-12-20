"""
The installer's optional IGA browser feature: off unless asked for, its one package, a switch file and a
start-menu entry written as the user, both removed again on uninstall. No network, no display, no root.

    python3 -m unittest discover -s tests
"""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import aiov2_ctl as a  # noqa: E402
from ops_gui import apps, iga, launchers  # noqa: E402

FACTS = {"aio_board": True, "internal_card": True, "flipper": True, "desktop": True}


def state(**changes):
    base = {"user": "u", "home": "/home/u", "app_source": "/home/u/aiov2_ctl", "old_checkout": False,
            "installed": set(), "unavailable": set(), "sudoers_listening": False, "present": set(),
            "wiki_pictures": {"count": 0, "bytes": 0}, "remote": None}
    base.update(changes)
    return base


class BrowserFeatureTests(unittest.TestCase):
    def test_it_is_off_by_default_needs_the_app_and_installs_qt_webengine(self):
        row = a.feature_row("browser")
        self.assertEqual(row["title"], "IGA browser")
        self.assertFalse(row["default"])
        self.assertFalse(row["required"])
        self.assertEqual(row["apt"], ("python3-pyqt6.qtwebengine",))
        self.assertEqual(row["needs"], ("app",))
        self.assertIn("350 MB", row["summary"])
        self.assertEqual(a.resolve_features(["browser"]), ["core", "app", "browser"])

    def test_it_is_not_in_the_usual_set_but_is_in_all(self):
        self.assertNotIn("browser", a.select_features([], FACTS))
        self.assertIn("browser", a.select_features(["--all"], FACTS))

    def test_it_appears_in_the_feature_table_as_off(self):
        text = a.format_features(state(), FACTS)
        rows = {line.split()[0]: line.split() for line in text.splitlines() if line.split()[:1] == ["browser"]}
        self.assertEqual(rows["browser"][1], "off")
        self.assertIn("IGA browser", text)

    def test_switching_it_on_installs_the_package_then_one_step_as_the_user(self):
        plan = [s for s in a.install_plan(["browser"], FACTS, state()) if s["feature"] == "browser"]
        own = [s for s in plan if s["kind"] != "apt"]
        self.assertTrue(any(s["kind"] == "apt" and "python3-pyqt6.qtwebengine" in s["detail"] for s in plan))
        self.assertEqual([(s["id"], s["kind"], s["root"]) for s in own], [("browser.on", "browser-on", False)])
        self.assertEqual(own[0]["path"], "/home/u/.local/share/aiov2_ctl/iga")
        self.assertEqual(own[0]["source"], "/home/u/aiov2_ctl")
        for words in ("/enabled", "start-menu entry", "standalone browser window",
                      "only the pages you ask for", "switches no rail"):
            self.assertIn(words, own[0]["detail"])
        self.assertIsNotNone(a.step_action(own[0]))

    def test_without_a_user_it_stops_and_writes_nothing(self):
        plan = [s for s in a.install_plan(["browser"], FACTS, state(user=None, home=None))
                if s["feature"] == "browser" and s["kind"] != "apt"]
        self.assertEqual([s["kind"] for s in plan], ["note"])
        self.assertTrue(plan[0].get("blocks"))

    def test_the_switch_and_the_launcher_are_written_as_the_user(self):
        seen = []

        def run(cmd, cwd=None, timeout=None):
            seen.append((cmd, cwd))
            return 0, "", ""
        with mock.patch.object(a.os, "geteuid", return_value=0), \
                mock.patch.object(a.os.path, "isfile", return_value=False), \
                mock.patch.object(a, "app_source", return_value="/home/u/aiov2_ctl"):
            status, _ = a._act_browser_on({"path": "/home/u/.local/share/aiov2_ctl/iga",
                                           "source": "/home/u/aiov2_ctl"}, {"user": "u"}, run)
        self.assertEqual(status, "done")
        self.assertEqual(len(seen), 2)
        for cmd, _ in seen:
            self.assertEqual(cmd[:5], ["sudo", "-u", "u", "-H", "--"])
        self.assertIn("folder.chmod(0o700)", " ".join(seen[0][0]))
        self.assertIn("--install-iga-launcher", seen[1][0])
        self.assertEqual(seen[1][1], "/home/u/aiov2_ctl")
        self.assertEqual(a._act_browser_on({"path": "/x"}, {"user": None}, run)[0], "failed")

    def test_it_counts_as_installed_only_with_its_switch_and_its_package(self):
        self.assertEqual(a.feature_installed("browser", state(present={"browser-on", "browser-launcher"},
                                                              installed={"python3-pyqt6.qtwebengine"})), "yes")
        self.assertNotEqual(a.feature_installed("browser", state(present={"browser-on"})), "yes")
        self.assertNotEqual(a.feature_installed("browser", state()), "yes")

    def test_removing_takes_the_switch_and_the_launcher_and_leaves_the_bookmarks(self):
        plan = a.uninstall_plan(["browser"], state())
        self.assertEqual([s["id"] for s in plan], ["un.browser.off"])
        self.assertEqual(plan[0]["kind"], "user-file")
        self.assertFalse(plan[0]["root"])
        self.assertEqual(plan[0]["paths"], ("/home/u/.local/share/aiov2_ctl/iga/enabled",
                                            "/home/u/.local/share/applications/iga-browser.desktop"))
        self.assertIn("stay in", plan[0]["detail"])
        self.assertIn(plan[0]["kind"], a.UNINSTALL_ACTIONS)
        self.assertFalse(plan[0].get("units"))
        self.assertFalse(plan[0].get("trees"))

    def test_missing_browser_launcher_is_reported_as_repairable(self):
        current = state(present={"browser-on"}, installed={"python3-pyqt6.qtwebengine"})
        self.assertEqual(a.feature_installed("browser", current), "partly")
        self.assertTrue(a.feature_runtime_ready("browser", current))
        self.assertEqual(a.feature_missing("browser", current), ["the IGA start-menu entry"])

    def test_purge_is_explicit_and_cannot_delete_an_open_profile(self):
        plan = a.uninstall_plan(["browser"], state(), purge_browser_profile=True)
        self.assertEqual([step["kind"] for step in plan], ["user-file", "browser-profile-gone"])
        self.assertFalse(plan[1]["root"])
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(iga.os, "geteuid", return_value=1000):
            folder = os.path.join(directory, "iga")
            os.mkdir(folder)
            marker = os.path.join(folder, "enabled")
            open(marker, "w").close()
            with self.assertRaisesRegex(ValueError, "Remove the IGA feature"):
                iga.purge_profile(folder)
            os.unlink(marker)
            with iga.profile_lock(folder, iga.fcntl.LOCK_SH):
                with self.assertRaisesRegex(ValueError, "Close IGA"):
                    iga.purge_profile(folder)
            iga.purge_profile(folder)
            self.assertFalse(os.path.exists(folder))


class IgaLauncherTests(unittest.TestCase):
    def test_the_entry_launches_the_standalone_browser_with_an_optional_url(self):
        text = launchers.iga_entry("/r", isfile=lambda p: False)
        self.assertIn("Name=IGA browser\n", text)
        self.assertIn("-m ops_gui --iga %u\n", text)
        self.assertIn("Icon=web-browser\n", text)
        self.assertIn("Icon=" + os.path.join(os.path.realpath("/r"), "img", "iga.png"),
                      launchers.iga_entry("/r", isfile=lambda p: True))

    def test_install_and_remove(self):
        with tempfile.TemporaryDirectory() as target:
            with mock.patch.object(launchers.os, "geteuid", return_value=1000):
                path = launchers.install_iga(REPO, target)
            self.assertEqual(os.path.basename(path), launchers.IGA_FILE)
            self.assertEqual(launchers.IGA_FILE, a.IGA_LAUNCHER_FILE)
            self.assertEqual(launchers.remove_iga(target), [path])
            self.assertEqual(launchers.remove_iga(target), [])

    def test_apps_discovers_the_installed_browser_and_drops_it_on_removal(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, "applications")

            def discover():
                return apps.find_apps([directory], os.listdir,
                                      lambda path: Path(path).read_text(encoding="utf-8"),
                                      lambda program: program if program == "/usr/bin/python3" else None)

            self.assertEqual(discover(), [])
            with mock.patch.object(launchers.os, "geteuid", return_value=1000):
                launchers.install_iga(REPO, target)
            entry, = discover()
            self.assertEqual(entry["id"], "iga-browser")
            self.assertEqual(entry["argv"], ["/usr/bin/python3", "-m", "ops_gui", "--iga"])
            self.assertEqual(entry["folder"], REPO)
            self.assertFalse(entry["terminal"])
            launchers.remove_iga(target)
            self.assertEqual(discover(), [])

    def test_it_refuses_root(self):
        with mock.patch.object(launchers.os, "geteuid", return_value=0):
            with self.assertRaises(PermissionError):
                launchers.install_iga(REPO, "/nowhere")


def test_missing_engine_is_reported_only_when_the_browser_tab_is_shown(tmp_path):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    application = widgets.QApplication.instance() or widgets.QApplication([])
    folder = tmp_path / "iga"
    window = widgets.QWidget()
    with mock.patch.object(iga, "user_folder", return_value=str(folder)), \
            mock.patch.object(iga.browser, "load_engine", side_effect=ImportError("missing engine")) as load:
        page = iga.build(window)
        try:
            application.processEvents()
            load.assert_not_called()
            page.show()
            application.processEvents()
            load.assert_called_once_with()
            assert "missing engine" in page.findChild(widgets.QLabel).text()
            assert iga.FIX_COMMAND in page.findChild(widgets.QLabel).text()
            page.hide()
            page.show()
            application.processEvents()
            load.assert_called_once_with()
            assert not folder.exists()
        finally:
            page.close()
            page.deleteLater()
            window.close()


def test_iga_switch_launcher_repair_and_removal_in_user_tree(tmp_path, monkeypatch):
    """Real user marker, launcher and discovery in a disposable home. No system installer or WebEngine."""
    import subprocess
    home = tmp_path / "desktop user"
    share = home / ".local" / "share"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_DATA_HOME", str(share))
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    current = state(home=str(home), app_source=REPO)
    ctx = {"user": "u"}
    step, = a._browser_steps("browser", current)
    folder = Path(step["path"])
    launcher = share / "applications" / launchers.IGA_FILE
    marker = folder / "enabled"
    failing = True

    def run(argv, cwd, timeout):
        if argv[1:3] == ["-I", "-c"]:
            assert argv[-1] == str(folder)
            p = subprocess.run(argv, check=False, cwd=cwd, timeout=timeout, capture_output=True, text=True)
            return p.returncode, p.stdout, p.stderr
        if argv[:3] == ["rm", "-f", "--"]:
            for raw in argv[3:]:
                assert Path(raw) in (marker, launcher)
                Path(raw).unlink(missing_ok=True)
            return 0, "", ""
        assert argv[1:] == ["-m", "ops_gui", "--install-iga-launcher"]
        if failing:
            return 1, "", "disk full"
        return launchers.command(argv[3:], repo=REPO), "", ""

    def discovered():
        return apps.find_apps([str(share)], os.listdir, lambda path: Path(path).read_text(),
                              lambda program: program if program == "/usr/bin/python3" else None)

    assert not iga.wanted()
    status, reason = a._act_browser_on(step, ctx, run)
    assert status == "failed" and "disk full" in reason
    assert not iga.wanted() and not launcher.exists()
    failing = False
    assert a._act_browser_on(step, ctx, run)[0] == "done"
    assert iga.wanted() and discovered()[0]["id"] == "iga-browser"
    assert folder.stat().st_mode & 0o777 == 0o700
    bookmark = folder / "bookmarks.json"
    bookmark.write_text("[]")
    launcher.unlink()
    failing = True
    assert a._act_browser_on(step, ctx, run)[0] == "failed"
    assert iga.wanted()
    failing = False
    status, reason = a._act_browser_on(step, ctx, run)
    assert status == "done" and "restored" in reason and launcher.exists()
    remove, = a.uninstall_plan(["browser"], current)
    assert a._un_user_file(remove, ctx, run)[0] == "done"
    assert not iga.wanted() and not discovered()
    assert bookmark.read_text() == "[]"


def test_iga_launcher_interrupted_before_swap(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    launcher = tmp_path / launchers.IGA_FILE
    launcher.write_bytes(b"original")
    with mock.patch.object(os, "replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            launchers.install_iga(REPO, tmp_path)
    assert launcher.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [launcher]


if __name__ == "__main__":
    unittest.main()
