import unittest

from ops_gui import net_panel as n


class ScanHelperTests(unittest.TestCase):
    def test_scan_link_from_status(self):
        info = {"name": "eth0", "addresses": ["fe80::1/64", "192.168.1.5/24"]}
        link, own = n.scan_link(info)
        self.assertEqual(link, {"iface": "eth0", "net": "192.168.1.0/24"})
        self.assertEqual(own, ["192.168.1.5"])
        self.assertEqual(n.scan_link({"addresses": []}), (None, []))
        self.assertEqual(n.scan_link(None), (None, []))

    def test_scan_hosts_skip_own_and_merge(self):
        profs = [{"ip": "192.168.1.9", "mac": "AA:BB:CC:00:11:22", "maker": "Acme", "guess": "printer"},
                 {"ip": "192.168.1.5", "mac": "x", "is_kit": True}]
        rows = n.scan_hosts(profs)
        self.assertEqual(len(rows), 1)
        merged = n.merge_hosts(("scanned", rows))
        self.assertEqual(merged[0]["name"], "printer")
        self.assertEqual(merged[0]["via"], ["scanned"])

    def test_texts(self):
        self.assertEqual(n.progress_text({"step": 2, "steps": 3, "label": "ports", "pct": 41.7}),
                         "Step 2 of 3: ports (41%)")
        self.assertIn("stopped", n.scan_summary({"error": "stopped"}))
        self.assertIn("nothing to flag", n.scan_summary({"profiles": [{}], "findings": []}))
        self.assertIn("1 things", n.scan_summary({"profiles": [{}], "findings": [{"what": "x: telnet."}]}))
        self.assertEqual(n.speed_summary({"method": "http", "mbps": 94.25, "seconds": 10, "first_byte_ms": 20}),
                         "Download 94.2 Mbit/s over 10 s (http), first byte 20 ms.")
        self.assertIn("jitter", n.speed_summary({"method": "iperf3", "mbps": 1, "seconds": 1, "jitter_ms": 0.5}))
        self.assertTrue(n.speed_summary("timed out").startswith("Speed test failed"))
        for t in (n.scan_summary({"error": "x"}), n.speed_summary("x")):
            self.assertNotIn("—", t)
            self.assertNotIn("–", t)


class ScanWidgetTests(unittest.TestCase):
    def test_panel_builds_with_scan_controls(self):
        from PyQt6.QtWidgets import QApplication
        ScanWidgetTests.app = QApplication.instance() or QApplication([])
        if not isinstance(ScanWidgetTests.app, QApplication):     # another test made a bare QCoreApplication
            self.skipTest("a QCoreApplication already exists")

        class Win:
            settings = {"netscan_gentle": True}
            activity = type("A", (), {"add": lambda self, t: None})()
            def ask(self, t): return False
        p = n.build_panel(Win())
        self.assertTrue(p.gentle.isChecked())
        self.assertEqual(p.tier.count(), 3)
        self.assertEqual(p.scan_b.text(), "Scan")
        self.assertFalse(p.scan_b.isEnabled())             # no link yet
        p.info = {"name": "eth0", "carrier": True, "addresses": ["192.168.1.5/24"]}
        p.sync()
        self.assertTrue(p.scan_b.isEnabled())
        p.scan()                                            # declined: nothing starts
        self.assertIsNone(p.runner)
        p.on_scan_done({"profiles": [{"ip": "192.168.1.9", "mac": "aa:bb", "guess": "camera", "flags": []}],
                        "findings": [], "error": None})
        self.assertIn("1 devices", p.note.text())
        self.assertTrue(any(h["ip"] == "192.168.1.9" for h in p.hosts))


if __name__ == "__main__":
    unittest.main()
