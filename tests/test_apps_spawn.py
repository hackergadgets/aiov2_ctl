import subprocess as _real
import unittest
from ops_gui import apps


class SpawnImport(unittest.TestCase):
    def test_subprocess_is_available_at_module_level(self):
        # _spawn() is a module-level function that calls subprocess.Popen, so
        # subprocess must be imported at module scope, not only inside build().
        self.assertIs(apps.subprocess, _real)
