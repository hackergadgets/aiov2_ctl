"""
Tests for the --doctor group membership check (#486). check_groups takes plain
sets, so no uConsole is needed.
"""
import os
import sys
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import aiov2_ctl as a  # noqa: E402

ALL = {"plugdev", "dialout", "gpio", "netdev", "users"}


class CheckGroups(unittest.TestCase):
    def test_all_present_is_ok(self):
        (level, msg), = a.check_groups("pi", set(a.RADIO_GROUPS), ALL)
        self.assertEqual(level, "ok")
        self.assertIn("pi", msg)

    def test_missing_gives_exact_fix(self):
        (level, msg), = a.check_groups("pi", {"plugdev", "netdev"}, ALL)
        self.assertEqual(level, "warn")
        self.assertIn("sudo usermod -aG dialout,gpio pi", msg)

    def test_only_groups_that_exist(self):
        (level, msg), = a.check_groups("pi", {"dialout"}, {"dialout", "plugdev"})
        self.assertEqual(level, "warn")
        self.assertIn("sudo usermod -aG plugdev pi", msg)
        self.assertNotIn("gpio", msg)

    def test_no_groups_exist(self):
        (level, _), = a.check_groups("pi", set(), set())
        self.assertEqual(level, "ok")

    def test_root_is_info(self):
        (level, _), = a.check_groups("root", set(), ALL)
        self.assertEqual(level, "info")

    def test_gather_uses_primary_group(self):
        import grp
        import pwd
        G = lambda n, gid, mem: mock.Mock(gr_name=n, gr_gid=gid, gr_mem=mem)
        groups = [G("pi", 1000, []), G("dialout", 20, ["pi"]), G("gpio", 997, [])]
        with mock.patch.object(a, "target_user", return_value="pi"), \
             mock.patch.object(grp, "getgrall", return_value=groups), \
             mock.patch.object(grp, "getgrgid", return_value=groups[0]), \
             mock.patch.object(pwd, "getpwnam", return_value=mock.Mock(pw_gid=1000)):
            (level, msg), = a._doctor_groups()
        self.assertEqual(level, "warn")
        self.assertIn("sudo usermod -aG gpio pi", msg)


    def test_reason_per_group(self):
        (level, msg), = a.check_groups("pi", {"netdev", "gpio"}, ALL)
        self.assertIn("plugdev (RTL-SDR and HackRF over USB)", msg)
        self.assertIn("dialout (GPS and serial radios)", msg)

    def test_added_since_login(self):
        (level, msg), = a.check_groups("pi", set(a.RADIO_GROUPS), ALL, session={"pi", "plugdev", "netdev", "gpio"})
        self.assertEqual(level, "warn")
        self.assertIn("since logging in", msg)
        self.assertIn("dialout", msg)
        self.assertNotIn("usermod", msg)

    def test_missing_and_stale_both_reported(self):
        out = a.check_groups("pi", {"plugdev", "dialout", "netdev"}, ALL, session={"plugdev", "netdev"})
        self.assertEqual([lvl for lvl, _ in out], ["warn", "warn"])
        self.assertIn("usermod -aG gpio pi", out[0][1])
        self.assertIn("dialout", out[1][1])

    def test_session_matches_is_ok(self):
        (level, _), = a.check_groups("pi", set(a.RADIO_GROUPS), ALL, session=set(a.RADIO_GROUPS))
        self.assertEqual(level, "ok")

    def test_gather_reads_live_groups_when_same_user(self):
        import grp
        import pwd
        G = lambda n, gid, mem: mock.Mock(gr_name=n, gr_gid=gid, gr_mem=mem)
        groups = [G("pi", 1000, []), G("dialout", 20, ["pi"])]
        by_gid = {g.gr_gid: g for g in groups}
        with mock.patch.object(a, "target_user", return_value="pi"), \
             mock.patch.object(grp, "getgrall", return_value=groups), \
             mock.patch.object(grp, "getgrgid", side_effect=lambda gid: by_gid[gid]), \
             mock.patch.object(pwd, "getpwnam", return_value=mock.Mock(pw_gid=1000, pw_uid=1000)), \
             mock.patch.object(a.os, "getuid", return_value=1000), \
             mock.patch.object(a.os, "getgid", return_value=1000), \
             mock.patch.object(a.os, "getgroups", return_value=[1000]):
            (level, msg), = a._doctor_groups()
        self.assertEqual(level, "warn")
        self.assertIn("since logging in", msg)


if __name__ == "__main__":
    unittest.main()
