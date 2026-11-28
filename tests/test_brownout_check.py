import json
import unittest

import aiov2_ctl as a

MOUNTS_DEFAULT = "/dev/mmcblk0p2 / ext4 rw,relatime 0 0\n/dev/mmcblk0p1 /boot/firmware vfat rw 0 0\n"
MOUNTS_GOOD = "/dev/mmcblk0p2 / ext4 rw,noatime,commit=60 0 0\n"
FSTAB = "proc /proc proc defaults 0 0\nPARTUUID=abc-02 / ext4 defaults,noatime 0 1\n"
FSTAB_NOPASS = "PARTUUID=abc-02 / ext4 defaults 0 0\n"


class BrownoutTests(unittest.TestCase):
    def test_mount_options(self):
        bad = a.brownout_root_mount(MOUNTS_DEFAULT)
        self.assertTrue(bad["risk"])
        self.assertIn("commit=60", bad["fix"])
        self.assertIn("/etc/fstab", bad["fix"])
        self.assertFalse(a.brownout_root_mount(MOUNTS_GOOD)["risk"])
        self.assertTrue(a.brownout_root_mount("/dev/x / ext4 rw,noatime,commit=5 0 0")["risk"])

    def test_fsck_on_boot(self):
        self.assertFalse(a.brownout_fsck("console=tty1 root=PARTUUID=abc-02 fsck.repair=yes", FSTAB)["risk"])
        missing = a.brownout_fsck("console=tty1", FSTAB_NOPASS)
        self.assertTrue(missing["risk"])
        self.assertIn("cmdline.txt", missing["fix"])
        self.assertIn("last field", missing["fix"])

    def test_logs_in_ram(self):
        self.assertTrue(a.brownout_logs("[Journal]\n#Storage=auto\n", False)["risk"])
        self.assertFalse(a.brownout_logs("[Journal]\nStorage=volatile\n", False)["risk"])
        self.assertFalse(a.brownout_logs("", True)["risk"])

    def test_peak_draw_is_reported_only(self):
        item = a.brownout_peak_draw("[all]\n#arm_freq=1500\n", "ondemand\n")
        self.assertTrue(item["risk"])
        self.assertIn("--power-profile battery", item["fix"])
        self.assertFalse(a.brownout_peak_draw("arm_freq=1800\n", "ondemand")["risk"])

    def test_upower_percentage_action_is_flagged(self):
        item = a.brownout_upower("[UPower]\nUsePercentageForPolicy=true\nPercentageAction=2\nCriticalPowerAction=HybridSleep\n")
        self.assertTrue(item["risk"])
        self.assertIn("voltage guard", item["fix"])
        self.assertFalse(a.brownout_upower("")["risk"])

    def test_report_and_command_change_nothing(self):
        sources = {"mounts": MOUNTS_DEFAULT, "cmdline": "", "fstab": FSTAB, "journald": "", "log2ram": False,
                   "config": "", "governor": "ondemand", "upower": ""}
        report = a.brownout_report(sources)
        self.assertFalse(report["applied"])
        self.assertEqual(report["items"][0]["item"], "Voltage guard")
        self.assertTrue(report["risks"] >= 4)
        self.assertIn("voltage guard", report["summary"])
        out = []
        self.assertEqual(a.brownout_command(["--json"], sources_fn=lambda: sources, out=out.append), 0)
        self.assertIn("items", json.loads(out[0]))
        level, text = a.brownout_doctor(report)[0]
        self.assertEqual(level, "info")
        self.assertIn("--brownout-check", text)


if __name__ == "__main__":
    unittest.main()

