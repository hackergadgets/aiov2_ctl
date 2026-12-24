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

import pytest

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


@pytest.fixture(autouse=True)
def _deleted_means_gone():
    """What a test gave to deleteLater() is really deleted after it, so its timers cannot fire in a later test."""
    yield
    if _QAPP is not None:
        from PyQt6.QtCore import QCoreApplication, QEvent
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)


@pytest.fixture(autouse=True, scope="session")
def _flock_sightings_elsewhere(tmp_path_factory):
    """Tests of Delete local data must never reach the saved sightings of whoever runs them."""
    from ops_agent import flock_log
    flock_log.WRITER.directory = str(tmp_path_factory.mktemp("flock"))


@pytest.fixture(autouse=True, scope="session")
def _tool_calls_elsewhere(tmp_path_factory):
    """Tools used by a test never go in the list of whoever runs it."""
    from ops_agent import toolbox
    path, real = str(tmp_path_factory.mktemp("tools") / "tool-calls.log"), toolbox.log_path
    toolbox.log_path = lambda: real() if os.environ.get("XDG_STATE_HOME") else path


@pytest.fixture(autouse=True, scope="session")
def _encyclopedia_elsewhere(tmp_path_factory):
    """Delete local data clears its recent entries too, and must not reach those of whoever runs a test."""
    from ops_agent import encyclopedia
    path, real = str(tmp_path_factory.mktemp("encyclopedia")), encyclopedia.folder
    encyclopedia.folder = lambda: real() if os.environ.get("XDG_DATA_HOME") else path


@pytest.fixture(autouse=True, scope="session")
def _no_card_by_itself():
    """The first-run page and the What's new card open by themselves in the app. In a test they would take the keys."""
    from ops_gui import welcome
    welcome.AUTO = False


@pytest.fixture(scope="module")
def offline_layout(tmp_path_factory):
    """Exercise the actual Qt window without talking to the host board.

    A private HOME alone still allows a shared board snapshot or installed controller.
    A real snapshot can trigger a modal rail prompt on tab change, even offscreen.
    """
    from ops_gui import controls, data
    import subprocess

    from tests._settle import close_window

    def unavailable(*args, **kwargs):
        raise FileNotFoundError("External commands are disabled during layout tests")

    with pytest.MonkeyPatch.context() as patch:
        home = tmp_path_factory.mktemp("layout-home")
        patch.setenv("HOME", str(home))
        patch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
        patch.setenv("XDG_DATA_HOME", str(home / ".local" / "share"))
        patch.setenv("XDG_CACHE_HOME", str(home / ".cache"))
        patch.setattr(controls, "open_device", lambda: None)
        patch.setattr(controls, "initialise_radio_key", lambda: None)
        patch.setattr(data, "fetch_snapshot", lambda **kw: data.SnapshotResult({}, None, "Offline layout"))
        patch.setattr(data, "fetch_companions", lambda snapshot=None: {})
        patch.setattr(data, "fetch_radios", lambda: {})
        # Also cover page-specific probes, such as Network's refresh on show.
        patch.setattr(subprocess, "Popen", unavailable)
        yield close_window


@pytest.fixture(autouse=True, scope="session")
def _no_real_sound_devices():
    """No test reads, changes or listens to the sound devices of whoever runs it. A test that wants some makes its own."""
    from ops_agent import sound_devices
    from ops_gui import audio_devices
    audio_devices._shared = audio_devices.Devices(run=lambda argv: None, which=lambda name: None, start=lambda work: work())
    sound_devices.look.__defaults__ = (lambda argv: None, lambda name: None)
