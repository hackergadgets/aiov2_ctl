"""Shared test setup.

Make the one Qt application a full QtWidgets QApplication before any test runs, the same kind the Ops app
itself creates on the uConsole. Qt keeps a single application object for the whole process; whichever test
touched Qt first used to decide its type, so a test that only needed QGuiApplication could leave later tests
(the Spectral skin, which calls setStyleSheet) without the widgets application they need.

This is done at import time, not in a fixture: conftest is imported before any test module runs, so the
widgets application exists before a test can create a bare QGuiApplication, and the order dependency is gone.
It matches the real device, where the Ops app is always a QApplication.
"""
import os
import tempfile

# Each worker needs real, private device locks, even when the desktop's
# runtime directory is shared with other test runs or mounted read-only.
_RUNTIME = tempfile.TemporaryDirectory(prefix="aiov2-tests-")
os.environ["XDG_RUNTIME_DIR"] = _RUNTIME.name

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    _QAPP = QApplication.instance() or QApplication([])
except ImportError:
    _QAPP = None
