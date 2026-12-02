import builtins
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import aiov2_ctl as controller


class GuiPythonFallbackTests(unittest.TestCase):
    def test_symlinked_venv_retries_the_system_python(self):
        real_import = builtins.__import__

        def missing_qt(name, *args, **kwargs):
            if name.startswith("PyQt6"):
                raise ImportError(name)
            return real_import(name, *args, **kwargs)

        with TemporaryDirectory() as folder:
            python = Path(folder, "python3")
            python.symlink_to("/usr/bin/python3")
            with patch.object(sys, "executable", str(python)), patch.object(sys, "argv", ["aiov2_ctl.py", "--gui"]), \
                 patch.object(controller, "has_desktop_session", return_value=True), \
                 patch.object(controller.os, "geteuid", return_value=1000), \
                 patch.dict(os.environ), patch("builtins.__import__", side_effect=missing_qt), \
                 patch.object(controller.os, "execv", side_effect=SystemExit(0)) as retry:
                os.environ.pop("AIOV2_CTL_REEXEC", None)
                with self.assertRaises(SystemExit) as exit_result:
                    controller.run_gui()
                self.assertEqual(exit_result.exception.code, 0)
                retry.assert_called_once_with("/usr/bin/python3",
                                              ["/usr/bin/python3", controller.__file__, "--gui"])
                self.assertEqual(os.environ["AIOV2_CTL_REEXEC"], "1")
