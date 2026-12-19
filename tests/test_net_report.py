import os
import tempfile
import unittest

from ops_gui import net_panel as n
from ops_gui import reports, style

EVIL = "<script>alert(1)</script>"
RESULT = {
    "profiles": [
        {"ip": "192.168.1.9", "mac": "AA:BB:CC:00:11:22", "maker": "Acme & Sons", "guess": EVIL,
         "os": "Linux \"x\"", "flags": ["open to the network: Telnet <23>"],
         "ports": [{"port": 23, "proto": "tcp", "state": "open", "service": "telnet", "product": "<b>busybox</b>"},
                   {"port": 81, "proto": "tcp", "state": "closed", "service": "hidden-port"}]},
        {"ip": "192.168.1.5", "is_kit": True, "guess": "the kit itself"},
    ],
    "findings": [{"what": "192.168.1.9: " + EVIL, "why": "why", "fix": "fix", "severity": "high"}],
    "error": None,
}


class NetReportHtmlTests(unittest.TestCase):
    def test_escapes_every_scanned_string(self):
        page = reports.net_report_html(RESULT, {"tier": "Profile", "net": "192.168.1.0/24", "when": "now"})
        self.assertNotIn("<script>", page)
        self.assertNotIn("<b>busybox", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("Acme &amp; Sons", page)
        self.assertIn("&lt;23&gt;", page)
        self.assertIn("23/tcp telnet", page)
        self.assertNotIn("hidden-port", page)        # closed ports are left out
        self.assertNotIn("the kit itself", page)     # this device is not reported
        self.assertIn("1 device found, 1 thing to check", page)
        self.assertIn('class="high"', page)

    def test_colours_from_tokens_both_skins(self):
        for mode in ("dark", "light"):
            t = style.TOKENS[mode]
            page = reports.net_report_html(RESULT, tokens=t)
            self.assertIn(t["bg"], page)
            self.assertIn(t["toast_hot"], page)
        both = reports.net_report_html(RESULT, both=style.TOKENS)
        self.assertIn(style.TOKENS["dark"]["bg"], both)
        self.assertIn(style.TOKENS["light"]["bg"], both)
        self.assertIn("prefers-color-scheme: dark", both)

    def test_empty_and_error(self):
        page = reports.net_report_html({"profiles": [], "findings": [], "error": "stopped <now>"})
        self.assertIn("Nothing flagged", page)
        self.assertIn("No devices", page)
        self.assertIn("stopped &lt;now&gt;", page)

    def test_save_into_scan_folder(self):
        with tempfile.TemporaryDirectory() as d:
            folder = os.path.join(d, "netscan")
            path = reports.save_net_report("<p>x</p>", folder)
            self.assertEqual(path, os.path.join(folder, "report.html"))
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "<p>x</p>")
            self.assertEqual(reports.save_net_report("again", folder), path)

    def test_default_folder_is_netscan_state_dir(self):
        from ops_agent import netscan
        self.assertEqual(reports.net_report_path(), os.path.join(netscan.STATE_DIR, "report.html"))

    def test_panel_helpers(self):
        meta = n.report_meta("profile", {"iface": "eth0", "net": "10.0.0.0/24"}, True, "/x")
        self.assertEqual(meta["net"], "10.0.0.0/24")
        self.assertTrue(meta["gentle"])
        self.assertEqual(meta["folder"], "/x")
        self.assertIn("/x/report.html", n.report_saved_text("/x/report.html"))
        self.assertIn("could not be saved", n.report_saved_text(None))


class ReportWidgetTests(unittest.TestCase):
    def test_report_button_saves_and_shows(self):
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        if not isinstance(app, QApplication):
            self.skipTest("a QCoreApplication already exists")
        ReportWidgetTests.app = app

        class Win:
            settings = {}
            activity = type("A", (), {"add": lambda self, t: None})()
            def ask(self, t): return False
        p = n.build_panel(Win())
        self.assertFalse(p.report_b.isEnabled())             # no scan yet
        p.show_report()
        self.assertIn("run a scan first", p.note.text())
        with tempfile.TemporaryDirectory() as d:
            p.last_meta = n.report_meta("quick", {"net": "192.168.1.0/24"}, False, d)
            p.on_scan_done(RESULT)
            self.assertTrue(p.report_b.isEnabled())
            p.show_report()
            path = os.path.join(d, "report.html")
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as f:
                self.assertNotIn("<script>", f.read())
            self.assertIn(path, p.note.text())
            self.assertIn("192.168.1.9", p.report_view.findChild(
                __import__("PyQt6.QtWidgets", fromlist=["QTextBrowser"]).QTextBrowser).toPlainText())
            p.report_view.close()


if __name__ == "__main__":
    unittest.main()
