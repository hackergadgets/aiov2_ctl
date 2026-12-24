"""A closed page that Python has yet to collect must not be destroyed while Qt restyles every widget of the app."""
import gc
import subprocess
import sys
from pathlib import Path

from PyQt6.QtCore import QEvent
from PyQt6.QtGui import QColor, QFont, QPalette
from PyQt6.QtWidgets import QApplication, QWidget

from ops_gui import spectral_style, style

RESTYLE = '''
import faulthandler, gc
faulthandler.enable()
from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget
from ops_gui import style
app = QApplication([])
closed, gone, told = [], [0], [0]


class Live(QWidget):
    def changeEvent(self, event):
        if event.type() == QEvent.Type.StyleChange:
            told[0] += 1
            closed.clear()                                 # the last use of them ends here, in the middle of the restyle
            if gc.isenabled():
                gc.collect()                               # as Python may do by itself at any moment
        super().changeEvent(event)


def count(*_):
    gone[0] += 1


def closed_page():
    page = QWidget()
    layout = QVBoxLayout(page)
    for n in range(6):
        layout.addWidget(QLabel(str(n)))
    for widget in (page, *page.findChildren(QLabel)):
        widget.ensurePolished()
    page.itself = lambda: page                             # like most pages: only the collector can end it
    page.destroyed.connect(count)
    closed.append(page)


app.setStyleSheet("QWidget { color: red; }")
live = [Live() for _ in range(20)]
for widget in live:
    widget.ensurePolished()
for turn in range(1, 31):
    for _ in range(10):
        closed_page()
    told[0], before = 0, gone[0]
    with style.restyling():                                # replaced directly, as apply_app_sheet does on Debian 12 and 13
        app.setStyleSheet("QWidget { color: #%06x; }" % turn)
        assert told[0] and gone[0] == before, (told, gone)
    gc.collect()
    assert gone[0] > before, gone
print("restyled")
'''


def test_closed_pages_waiting_to_be_collected_survive_a_restyle():
    done = subprocess.run([sys.executable, "-c", RESTYLE], capture_output=True, text=True, timeout=120,
                          cwd=Path(__file__).resolve().parents[1])
    assert done.returncode == 0 and "restyled" in done.stdout, done.stderr[-2000:]


def test_python_collects_nothing_during_any_app_wide_change_and_goes_on_after():
    app = QApplication.instance()
    kept = app.styleSheet(), QFont(app.font()), QPalette(app.palette())
    during = []

    class Watcher(QWidget):
        def changeEvent(self, event):
            if event.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange, QEvent.Type.PaletteChange):
                during.append((event.type(), gc.isenabled()))
            super().changeEvent(event)

    watcher = Watcher()
    watcher.show()
    colours = QPalette(app.palette())
    colours.setColor(QPalette.ColorRole.Window, QColor("#123456"))
    app.setPalette(colours)
    during.clear()
    try:
        for look in (*spectral_style.look_ids(), None):
            style.switch(app, look, save=False)
        assert {kind for kind, _ in during} >= {QEvent.Type.StyleChange, QEvent.Type.PaletteChange}
        assert not any(collecting for _, collecting in during)
        assert gc.isenabled()
        gc.disable()
        try:
            with style.restyling():
                pass
            assert not gc.isenabled()                      # off before, so left off
        finally:
            gc.enable()
    finally:
        watcher.deleteLater()
        style.apply_app_sheet(app, kept[0])
        app.setFont(kept[1])
        app.setPalette(kept[2])
