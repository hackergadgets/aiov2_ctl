"""The single-instance lock's pure logic: the per-user socket name (ops_gui/single_instance.py). No screen or
Qt is needed, so this runs on the dev box; the parent verifies the live raise/exit behaviour on the device."""
import os
import unittest

from ops_gui import single_instance


class ServerNameTests(unittest.TestCase):
    def test_name_is_prefixed_and_carries_the_uid(self):
        self.assertEqual(single_instance.server_name(1000), "aiov2_ctl_ops_gui_1000")
        self.assertEqual(single_instance.server_name(0), "aiov2_ctl_ops_gui_0")

    def test_name_is_stable_for_a_given_uid(self):
        self.assertEqual(single_instance.server_name(1000), single_instance.server_name(1000))

    def test_different_users_get_different_names(self):
        self.assertNotEqual(single_instance.server_name(1000), single_instance.server_name(1001))

    def test_default_uid_uses_the_real_uid_when_available(self):
        if hasattr(os, "getuid"):
            self.assertEqual(single_instance.server_name(), f"aiov2_ctl_ops_gui_{os.getuid()}")
        else:                                            # no getuid (e.g. Windows dev box): falls back to pid
            self.assertTrue(single_instance.server_name().startswith("aiov2_ctl_ops_gui_"))

    def test_the_name_has_no_separators_that_a_socket_path_would_reject(self):
        name = single_instance.server_name(1000)
        for bad in ("/", "\\", " "):
            self.assertNotIn(bad, name)


if __name__ == "__main__":
    unittest.main()

