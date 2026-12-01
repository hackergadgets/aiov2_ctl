"""Run the real Qt input fixture in its own process, separate from QCoreApplication tests."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from ops_gui import clicks


class DeviceTests(unittest.TestCase):
    def test_only_stock_trackball_enables_the_hardware_mapping(self):
        with tempfile.TemporaryDirectory() as folder:
            name = Path(folder, 'event7/device/name')
            name.parent.mkdir(parents=True)
            name.write_text('USB Mouse\n')
            self.assertFalse(clicks.uconsole_trackball_present(folder))
            name.write_text('ClockworkPI uConsole Mouse\n')
            self.assertTrue(clicks.uconsole_trackball_present(folder))


class InputProcessTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec('PyQt6'), 'requires PyQt6')
    def test_qt_dispatch(self):
        subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'qt_trackball_probe.py'],
                       cwd=Path(__file__).resolve().parents[1], env=dict(os.environ, QT_QPA_PLATFORM='offscreen'),
                       check=True, timeout=25)
