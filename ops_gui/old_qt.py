"""What newer versions of Qt offer and Debian 12's does not.

Debian 12 has Qt 6.4. A call that came later has to go through here, or carry its own guard; tests/test_old_qt.py
takes the later ones away and builds the app, and names any use that is not known to be guarded."""


def system_is_dark(app):
    """Whether the desktop asks for a dark theme. Qt says so itself from 6.5. Before that the palette the app
    started with tells: a dark window colour means a dark desktop."""
    from PyQt6.QtCore import Qt
    try:
        return app.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except AttributeError:
        # The app puts its own palette on later, so the first answer is kept.
        kept = app.property("aiov2_started_dark")
        if kept is None:
            kept = app.palette().window().color().lightness() < 128
            app.setProperty("aiov2_started_dark", kept)
        return bool(kept)


def when_system_theme_changes(app, act):
    """Run `act` when the desktop goes light or dark. Returns False where this Qt never says so (before 6.5)."""
    changed = getattr(app.styleHints(), "colorSchemeChanged", None)
    if changed is None:
        return False
    changed.connect(lambda *_: act())
    return True
