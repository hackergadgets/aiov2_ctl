"""The version flag reports the running controller without reading hardware or configuration."""
import subprocess
import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import aiov2_ctl as controller


class VersionTests(unittest.TestCase):
    def test_identifies_the_controller_independent_of_working_directory(self):
        source = Path(controller.__file__).resolve()
        fingerprint = sha256(source.read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, str(source), "--version"], cwd=directory,
                                    capture_output=True, text=True, timeout=10, check=True)
        self.assertEqual(result.stdout.splitlines()[0], f"aiov2_ctl {controller.__version__} (controller SHA-256 {fingerprint})")
        self.assertEqual(result.stderr, "")

    def test_skips_normal_startup(self):
        from io import StringIO

        with (patch.object(sys, "argv", ["aiov2_ctl", "--version"]),
              patch.object(controller, "apply_configured_resistance") as configure,
              patch.object(controller, "GpioController") as gpio,
              patch.object(sys, "stdout", StringIO())):
            controller.main()
        configure.assert_not_called()
        gpio.get_gpio.assert_not_called()
