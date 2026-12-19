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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    _QAPP = QApplication.instance() or QApplication([])
except ImportError:
    _QAPP = None


# A closed widget can be retained by a signal or a Python reference cycle.
# Finish Qt's deferred deletes and collect cycles on the GUI thread between
# test modules, away from the next module's application-wide style change.
def pytest_runtest_teardown(item, nextitem):
    if _QAPP is None or (nextitem is not None and item.module is nextitem.module):
        return
    import gc
    from PyQt6.QtCore import QCoreApplication, QEvent

    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    if _QAPP.topLevelWidgets():
        gc.collect()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
