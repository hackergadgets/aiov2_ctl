"""Wait for a Qt window to come to rest before a test reads its geometry.

On a loaded parallel run a fixed number of processEvents() is not enough, and neither is "the geometry looked
the same twice": the main window starts a background refresh at build time (win.refresh -> a worker thread)
whose results are queued back as signals (bridge.got / comps / radios). Those can land seconds later and
rebuild the tab strip or change the header, after the layout had looked settled. So settle() also waits for
that worker (win.busy) to finish and for its queued signals to be delivered, then for the geometry to hold
still for several consecutive rounds.
"""
import time


def close_window(window):
    # A closed window can still own child timers. Deliver its deferred
    # deletion before restoring access to external commands.
    from PyQt6.QtCore import QCoreApplication, QEvent
    assert window.close()
    # Pages built for unticked tabs have never entered the tab stack. Qt
    # still restyles these hidden top-level widgets on every theme change.
    from PyQt6.QtWidgets import QWidget
    for page in getattr(window, "pages", {}).values():
        if isinstance(page, QWidget) and page.parent() is None and page is not window:
            page.setParent(window)
    window.deleteLater()
    QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete.value)


def _flush():
    from PyQt6.QtCore import QCoreApplication, QEvent
    from PyQt6.QtWidgets import QApplication
    QApplication.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest.value)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    QCoreApplication.sendPostedEvents()
    QApplication.processEvents()


def _geometry(widget):
    from PyQt6.QtWidgets import QWidget
    if widget is None:
        return None
    return [widget.geometry().getRect()] + \
           [w.geometry().getRect() for w in widget.findChildren(QWidget) if w.isVisible()]


def settle(widget=None, until=None, win=None, timeout=20.0, stable=4, step_ms=20):
    """Process events until the window's background refresh has finished (``win.busy`` false), ``until()`` (if
    given) is true, and the visible geometry under ``widget`` is unchanged for ``stable`` consecutive rounds.
    Returns ``until()``'s last value (True when no predicate), so a caller can assert on it."""
    from PyQt6.QtTest import QTest
    deadline = time.monotonic() + timeout
    last, same = None, 0
    while True:
        _flush()
        idle = win is None or not getattr(win, "busy", False)
        ok = until is None or bool(until())
        now = _geometry(widget)
        same = same + 1 if (now == last and idle and ok) else 0
        last = now
        if same >= stable or time.monotonic() > deadline:
            return True if until is None else bool(until())
        QTest.qWait(step_ms)


def close_widget(widget):
    """Dispose of this test's widget tree before another test changes the application style."""
    from PyQt6.QtCore import QCoreApplication, QEvent
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(widget, QEvent.Type.DeferredDelete.value)


def restyle(app, sheet=None, font=None, palette=None):
    """Give the whole app these, the way the app itself does: Python collects no closed page while Qt goes through them all."""
    from ops_gui import style
    with style.restyling():
        if sheet is not None:
            app.setStyleSheet(sheet)
        if font is not None:
            app.setFont(font)
        if palette is not None:
            app.setPalette(palette)
