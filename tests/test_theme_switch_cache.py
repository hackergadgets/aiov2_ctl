"""Theme and skin switches reuse what they built before, skip what would not change, and leave the app exactly as
a fresh switch would: the same app-wide sheet, palette and font, and hidden pages recoloured when first shown."""
import pytest
from PyQt6.QtCore import QEvent
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import QApplication, QWidget

from ops_gui import app, data, spectral_style, style

ROLES = ("Window", "WindowText", "Base", "AlternateBase", "Text", "Button", "ButtonText", "Highlight",
         "HighlightedText", "ToolTipBase", "ToolTipText", "PlaceholderText")


def app_state():
    qt = QApplication.instance()
    pal = qt.palette()
    return (qt.styleSheet(), tuple(pal.color(getattr(QPalette.ColorRole, r)).name() for r in ROLES),
            tuple(qt.font().families()), qt.font().pointSize(), qt.font().pixelSize())


def page_state(page):
    return [(type(w).__name__, w.objectName(), w.styleSheet(), w.palette().color(QPalette.ColorRole.Window).name(),
             w.palette().color(QPalette.ColorRole.WindowText).name()) for w in [page, *page.findChildren(QWidget)]]


@pytest.fixture
def win(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    data.save_settings({"theme": "dark"})
    qt = QApplication.instance()
    w = app.build_window()
    w.resize(1280, 480)
    w.show()
    qt.processEvents()
    pages = list(w.pages)
    monkeypatch.setattr(data, "tab_names", lambda *a, **k: pages)
    w.rebuild_tabs()
    qt.processEvents()
    yield w
    style.set_depth_controls(False)
    w.set_spectral_look(None)
    w.set_theme_choice("dark")
    w.close()
    w.deleteLater()
    qt.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qt.processEvents()


def go(win, look, theme, depth=False):
    win.set_depth_controls(depth)
    win.set_theme_choice(theme)
    win.set_spectral_look(look)
    QApplication.processEvents()
    return app_state()


@pytest.mark.parametrize("depth", [False, True])
def test_a_to_b_to_a_matches_the_first_visit_and_a_fresh_build(win, depth):
    states = [(None, "dark"), ("orbiter", "dark"), ("cyber", "dark"), ("cyber", "light"), (None, "light"),
              ("terminal", "light")]
    first = {s: go(win, *s, depth=depth) for s in states}
    for s in reversed(states):                      # every state again, each reached from a different one
        again = go(win, *s, depth=depth)
        assert again == first[s], s
        # and the same as a sheet built from nothing, with every cache emptied
        style._SHEET_CACHE.clear()
        spectral_style._sheet_cache.clear()
        mode = win.theme
        skin = None if style.SPECTRAL else win.skin_for_theme(mode)
        assert QApplication.instance().styleSheet() == style.stylesheet(mode, skin), s
    assert len({v[0] for v in first.values()}) > 1   # the states really differ


def test_switching_to_what_is_showing_does_nothing(win, monkeypatch):
    go(win, "orbiter", "dark")
    calls = []
    original = QApplication.setStyleSheet
    monkeypatch.setattr(QApplication, "setStyleSheet", lambda self, s: (calls.append(s), original(self, s)))
    monkeypatch.setattr(style, "switch", lambda *a, **k: calls.append("switch"))
    before = app_state()
    win.set_spectral_look("orbiter")
    win.set_theme_choice("dark")
    win.set_theme()
    assert calls == []
    assert app_state() == before


def test_hidden_pages_are_recoloured_when_first_shown(win, monkeypatch):
    qt = QApplication.instance()
    win.tabs.setCurrentIndex(win.names.index("Home"))
    qt.processEvents()
    name = "Decoders"
    page = win.pages[name]
    assert hasattr(page, "recolour")
    seen = []
    original = page.recolour
    monkeypatch.setattr(page, "recolour", lambda: (seen.append((win.theme, style.SPECTRAL)), original()),
                        raising=False)
    win.set_theme_choice("light")                    # Decoders is hidden: its recolour waits
    assert seen == [] and name in win._needs_recolour
    win.set_spectral_look("cyber")
    assert seen == []
    win.tabs.setCurrentIndex(win.names.index(name))
    qt.processEvents()
    assert seen == [("light", "cyber")]               # once, in the theme and look now showing
    lazy = page_state(page)
    original()                                       # what an eager recolour would have left
    style.crisp_fonts(page)
    assert page_state(page) == lazy
    win.tabs.setCurrentIndex(win.names.index("Home"))
    win.tabs.setCurrentIndex(win.names.index(name))
    qt.processEvents()
    assert len(seen) == 1                            # not again until the next switch
