"""Boot configuration commands report a failed change with a nonzero exit."""
import unittest
from unittest import mock

import aiov2_ctl as controller


class BootExitStatusTests(unittest.TestCase):
    def test_failed_rail_save_is_not_reported_as_success(self):
        with (mock.patch.object(controller.os, "geteuid", return_value=0),
              mock.patch.object(controller, "load_config", return_value={}),
              mock.patch.object(controller, "save_config", return_value=False),
              mock.patch.object(controller.sys, "argv", ["aiov2_ctl", "--boot-rail", "GPS", "on"]),
              self.assertRaises(SystemExit) as exit_status):
            controller.main()
        self.assertEqual(exit_status.exception.code, 1)

    def test_mesh_commands_propagate_service_refusal(self):
        for args, expected in [
            (["--mesh-on-boot"], True),
            (["--mesh-on-boot", "off"], False),
            (["--mesh-off-boot"], False),
        ]:
            with (self.subTest(args=args),
                  mock.patch.object(controller, "apply_mesh_on_boot", return_value=False) as apply,
                  mock.patch.object(controller.sys, "argv", ["aiov2_ctl", *args]),
                  self.assertRaises(SystemExit) as exit_status):
                controller.main()
            self.assertEqual(exit_status.exception.code, 1)
            apply.assert_called_once_with(expected)
