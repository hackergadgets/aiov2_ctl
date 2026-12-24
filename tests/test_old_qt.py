"""Debian 12 has Qt 6.4. Everything Qt added later is taken away here and the app is built without it.

LATER lists what came after 6.4 (from Qt's own "new in 6.5" to "new in 6.10" pages), leaving out names this code
uses for something of its own. A new use fails the last test until it is guarded and listed in GUARDED."""
import ast
import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("PyQt6.QtWidgets")
from PyQt6.QtCore import QT_VERSION
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication

from ops_gui import old_qt
from tests._settle import restyle

REPO = Path(__file__).resolve().parents[1]
POPEN = subprocess.Popen                                   # the window test stops commands for this whole file

# (module, class or "" for the module itself, names)
LATER = (
    ("QtCore", "", "QPermission QMicrophonePermission QCameraPermission QLocationPermission QBluetoothPermission QChronoTimer "
                   "QDirListing QNativeIpcKey QRangeModel"),
    ("QtCore", "Qt", "ColorScheme ContextMenuTrigger ContrastPreference"),
    ("QtCore", "QCoreApplication", "checkPermission requestPermission"),
    ("QtCore", "QElapsedTimer", "durationElapsed durationTo"),
    ("QtCore", "QFileInfo", "readSymLink"),
    ("QtCore", "QFile", "supportsMoveToTrash"),
    ("QtCore", "QProcess", "setUnixProcessParameters unixProcessParameters failChildProcessModifier"),
    ("QtCore", "QRegularExpression", "globalMatchView matchView"),
    ("QtCore", "QSortFilterProxyModel", "beginFilterChange endFilterChange"),
    ("QtCore", "QThread", "isCurrentThread isMainThread setServiceLevel serviceLevel"),
    ("QtCore", "QTimeZone", "asBackendZone fixedSecondsAheadOfUtc fromSecondsAheadOfUtc isUtcOrFixedOffset hasAlternativeName"),
    ("QtCore", "QUuid", "createUuidV7"),
    ("QtGui", "", "QAccessibilityHints QAccessibleAnnouncementEvent QFontVariableAxis QPainterStateGuard QChildWindowEvent"),
    ("QtGui", "QFont", "Tag setFeature unsetFeature clearFeatures featureTags setVariableAxis unsetVariableAxis "
                       "clearVariableAxes variableAxisTags"),
    ("QtGui", "QFontDatabase", "addApplicationFallbackFontFamily setApplicationFallbackFontFamilies "
                               "addApplicationEmojiFontFamily setApplicationEmojiFontFamilies"),
    ("QtGui", "QGuiApplication", "setBadgeNumber"),
    ("QtGui", "QIcon", "ThemeIcon"),
    ("QtGui", "QImage", "flipped applyColorTransform"),
    ("QtGui", "QPainterPath", "setCachingEnabled isCachingEnabled trimmed"),
    ("QtGui", "QStyleHints", "colorScheme colorSchemeChanged setColorScheme unsetColorScheme contextMenuTrigger "
                             "setContextMenuTrigger keyboardAutoRepeatRateF menuSelectionWraps"),
    ("QtGui", "QWindow", "safeAreaMargins safeAreaMarginsChanged"),
    ("QtWidgets", "", "QRhiWidget"),
    ("QtWidgets", "QAbstractItemView", "updateThreshold setUpdateThreshold"),
    ("QtWidgets", "QCheckBox", "checkStateChanged"),
    ("QtWidgets", "QComboBox", "labelDrawingMode setLabelDrawingMode LabelDrawingMode"),
    ("QtWidgets", "QDateTimeEdit", "timeZone setTimeZone"),
    ("QtWidgets", "QDockWidget", "dockLocation setDockLocation"),
    ("QtWidgets", "QKeySequenceEdit", "setFinishingKeyCombinations finishingKeyCombinations setMaximumSequenceLength "
                                      "maximumSequenceLength"),
    ("QtWidgets", "QLayout", "setSizeConstraints setHorizontalSizeConstraint setVerticalSizeConstraint"),
    ("QtWidgets", "QMessageBox", "setOption testOption setOptions options"),
    ("QtWidgets", "QStackedWidget", "widgetAdded"),
    ("QtWidgets", "QWidget", "accessibleIdentifier setAccessibleIdentifier"),
    ("QtMultimedia", "", "QAudioBufferInput QAudioBufferOutput QCapturableWindow QPlaybackOptions QScreenCapture QVideoFrameInput "
                         "QWindowCapture"),
    ("QtMultimedia", "QMediaPlayer", "audioBufferOutput setAudioBufferOutput audioBufferOutputChanged isPlaying playingChanged "
                                     "pitchCompensation setPitchCompensation setPlaybackOptions playbackOptions"),
    ("QtWebEngineCore", "", "QWebEngineClientHints QWebEngineDesktopMediaRequest QWebEngineFrame QWebEngineGlobalSettings "
                            "QWebEnginePermission QWebEngineProfileBuilder QWebEngineWebAuthUxRequest"),
    ("QtWebEngineCore", "QWebEngineProfile", "setPersistentPermissionsPolicy persistentPermissionsPolicy listAllPermissions "
                                             "queryPermission setPushServiceEnabled clearHttpCacheCompleted clientHints"),
    ("QtWebEngineCore", "QWebEnginePage", "permissionRequested desktopMediaRequested webAuthUxRequested mainFrame "
                                          "findFrameByName zoomFactorChanged devToolsId printRequestedByFrame"),
    ("QtWebEngineCore", "QWebEngineSettings", "ForceDarkMode ReadingFromCanvasEnabled TouchEventsApiEnabled "
                                              "PrintHeaderAndFooter BackForwardCacheEnabled"),
)
# Words this code uses for things of its own, so finding one proves nothing.
COMMON = {"options", "setOption", "setOptions", "testOption", "timeZone", "setTimeZone", "Tag", "trimmed", "flipped", "isPlaying"}
# Where a later name may be used, because the use copes without it.
GUARDED = {("ops_gui/old_qt.py", "colorScheme"), ("ops_gui/old_qt.py", "ColorScheme"),
           ("ops_gui/old_qt.py", "colorSchemeChanged"), ("ops_gui/media.py", "QAudioBufferOutput"),
           ("ops_gui/media.py", "setAudioBufferOutput"), ("ops_gui/squelch_dance.py", "audioBufferOutput")}


def take_away(remove=delattr):
    """Remove every later name this Qt has. Returns those removed."""
    gone = []
    for module, owner, names in LATER:
        try:
            place = importlib.import_module("PyQt6." + module)
        except ImportError:
            continue
        place = getattr(place, owner) if owner else place
        for name in names.split():
            if name in vars(place):
                remove(place, name)
                gone.append(name)
    return gone


@pytest.fixture
def qt64(monkeypatch):
    """This Qt with everything after 6.4 taken away, put back afterwards."""
    for module in ("QtCore", "QtGui", "QtWidgets", "QtMultimedia"):   # filled in on first use, so look first
        try:
            for thing in vars(importlib.import_module("PyQt6." + module)).values():
                isinstance(thing, type) and dir(thing)
        except ImportError:
            pass
    gone = take_away(monkeypatch.delattr)
    app = QApplication.instance()
    app.setProperty("aiov2_started_dark", None)
    yield gone
    app.setProperty("aiov2_started_dark", None)


def test_the_names_are_really_gone(qt64):
    from PyQt6.QtCore import Qt
    if QT_VERSION >= 0x060500:
        assert "colorScheme" in qt64
    assert not hasattr(QApplication.styleHints(), "colorScheme") and not hasattr(Qt, "ColorScheme")


@pytest.mark.parametrize("colour,dark", [("#101010", True), ("#f0f0f0", False)])
def test_without_a_colour_scheme_the_palette_says_dark_or_light(qt64, colour, dark):
    app = QApplication.instance()
    before = QPalette(app.palette())
    try:
        palette = QPalette(before)
        palette.setColor(QPalette.ColorRole.Window, QColor(colour))
        restyle(app, palette=palette)
        assert old_qt.system_is_dark(app) is dark
        restyle(app, palette=before)                       # the app's own colours do not change the answer
        assert old_qt.system_is_dark(app) is dark
    finally:
        restyle(app, palette=before)


def test_a_qt_that_never_says_the_theme_changed_is_left_alone():
    # Qt finds a signal by its name even once it is taken off the class, so this one needs a stand-in.
    class Quiet:
        def styleHints(self):
            return object()
    assert old_qt.when_system_theme_changes(Quiet(), lambda: None) is False
    assert old_qt.when_system_theme_changes(QApplication.instance(), lambda: None) is (QT_VERSION >= 0x060500)


def test_the_loading_screen_shows(qt64):
    from ops_gui import splash
    splash.show(QApplication.instance(), False, settings={}, wait=0).close()


def test_the_window_and_all_its_tabs_build(qt64, offline_layout, monkeypatch, tmp_path):
    from ops_gui import app, media, squelch_view, terminal
    from ops_gui.iga import TAB as IGA
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert media._buffer_output_cls() is None
    made = app.build_window()
    try:
        made.resize(1280, 696)
        made.show()
        for i in range(made.tabs.count()):
            made.goto(i)
            QApplication.processEvents()
        settings = made.pages["Settings"]
        for i in range(settings.count()):
            settings.setCurrentIndex(i)
            QApplication.processEvents()
        for _flag, _wanted, tab, build in made.optional_tabs:
            if tab not in (IGA, terminal.TAB):              # one needs its own process, the other starts a shell
                assert build(made) is not None, tab
        made.set_theme()
        view = squelch_view.open(made)
        QApplication.processEvents()
        assert view.isVisible()
    finally:
        offline_layout(made)


def test_the_dance_falls_back_to_a_steady_beat(qt64):
    pytest.importorskip("PyQt6.QtMultimedia")
    from PyQt6.QtMultimedia import QMediaPlayer

    from ops_gui import squelch_dance
    ear = next(value for value in vars(squelch_dance).values() if isinstance(value, type) and hasattr(value, "hear"))()
    assert ear.hear(QMediaPlayer(), 1.0) is squelch_dance.UNKNOWN and ear.source is None


def test_the_installer_window_builds(qt64, monkeypatch):
    import aiov2_ctl as controller
    monkeypatch.setattr(controller, "install_state", lambda *_a, **_k: {
        "user": "me", "home": "/home/me", "app_source": None, "old_checkout": False, "installed": set(), "unavailable": set(),
        "sudoers_listening": False, "present": set(), "no_package_lists": False})
    window = controller.build_installer_window(how="sudo")
    window.preview_generation += 1
    window.close()


TRAY = """
import os, sys
sys.path.insert(0, {repo!r})
from tests.test_old_qt import take_away
import tests.conftest
take_away()
from PyQt6.QtWidgets import QApplication, QSystemTrayIcon
QSystemTrayIcon.isSystemTrayAvailable = staticmethod(lambda: {tray})
import aiov2_ctl as controller
controller.has_desktop_session = lambda: True
controller.is_ssh_session = lambda: False
controller.ensure_utf8_locale = lambda: True
QApplication.exec = lambda *_: print("TRAY UP") or 0
controller.run_gui()
"""


@pytest.mark.skipif(os.geteuid() == 0, reason="the tray refuses to run as root")
@pytest.mark.parametrize("tray", [True, False])
def test_the_tray_starts(tmp_path, monkeypatch, tray):
    monkeypatch.setattr(subprocess, "Popen", POPEN)
    # Its own process: the tray makes the one Qt application itself.
    code = TRAY.format(repo=str(REPO), tray=tray).replace("import tests.conftest\n", "")
    env = dict(os.environ, HOME=str(tmp_path), QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(REPO))
    done = subprocess.run([sys.executable, "-c", code], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert "TRAY UP" in done.stdout and done.returncode == 0, done.stdout[-500:] + done.stderr[-2000:]


def test_no_later_name_is_used_without_a_guard():
    names = {name for _module, _owner, words in LATER for name in words.split()} - COMMON
    names |= {"DevicePixelRatioChange", "HasHdrContent", "ContextFontMerging", "PreferTypoLineMetrics", "Format_CMYK8888",
              "DisableEmojiParsing", "SafeAreaMarginsChange", "ExpandedClientAreaHint", "GenericStateLocation", "StateLocation"}
    used = set()
    for path in [*REPO.glob("ops_gui/**/*.py"), *REPO.glob("ops_agent/*.py"), *REPO.glob("aio_controller/*.py")]:
        text = path.read_text(encoding="utf-8")
        if "PyQt6" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            word = (node.attr if isinstance(node, ast.Attribute) else node.name if isinstance(node, ast.alias)
                    else node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None)
            if word in names:
                used.add((path.relative_to(REPO).as_posix(), word))
    assert used - GUARDED == set(), "newer than Debian 12's Qt 6.4: guard it, then list it in GUARDED"
