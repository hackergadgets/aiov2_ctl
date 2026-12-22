"""The parts of the Together tab that need no network: the nearest town, the night sky and the globe (#557).

A GPS position used here never leaves the uConsole. The only request is the optional towns list, on a press.
"""
import os
import tempfile
import threading

from ops_agent import together, together_places

TOWNS_MB = together_places.TOWNS_SIZE / 1e6
TOWNS_PATH = "/data/" + together_places.TOWNS_NAME
NO_FIX = "There is no GPS position yet. Switch the GPS on and wait for a fix."
NEAR = ("Press Near me for the nearest town to my GPS position, or type a name. This works with no network and "
        "nothing is sent.")
ASK_TOWNS = (f"Get the full list of towns and villages from to.gether.earth? It is a {TOWNS_MB:.0f} MB download, kept "
             "on this uConsole. The cities are here already.")


def far(metres):
    return f"{metres:.0f} m" if metres < 1000 else f"{metres / 1000:.1f} km" if metres < 1e5 else f"{metres / 1000:.0f} km"


def name_of(place):
    """Name, region and country, leaving out one that repeats the last."""
    parts = []
    for part in (place["name"], place["region"], place["country"]):
        if part and part not in parts:
            parts.append(part)
    return ", ".join(parts)


def near_text(place):
    """The nearest place in words. The bearing is from here to the place."""
    from ops_agent.daylight import POINTS
    if place is None:
        return "No place found."
    if place["bearing"] is None:
        return f"At {name_of(place)}"
    return f"{name_of(place)}, {far(place['distance'])} {POINTS[round(place['bearing'] / 45) % 8]}"


def shared_places(win):
    """The lists, one copy for the whole app. Loading starts the first time they are asked for."""
    if getattr(win, "together_places", None) is None:
        win.together_places = together_places.Places()
        win.together_places.load_in_background()
    return win.together_places


def beside(win, lat, lon, again=None):
    """The nearest place in words, for another page to add to a position. "" when Together is off, and while the
    lists are still loading; `again`, a method of the asking page, is then called shortly after."""
    if not getattr(win, "together_on", False):
        return ""
    places = shared_places(win)
    if not places.ready:
        if again is not None and not places.error:
            from PyQt6.QtCore import QTimer
            QTimer.singleShot(500, again)
        return ""
    place = places.nearest(lat, lon)
    return near_text(place) if place else ""


def get_towns(fetch=together.fetch_file, install=together_places.install_towns, folder=None):
    """Download and install the towns list. Raises OSError or ValueError. Worker thread."""
    handle, path = tempfile.mkstemp(prefix="aiov2-towns-")
    try:
        with os.fdopen(handle, "wb") as f:
            fetch(TOWNS_PATH, f, together_places.TOWNS_SIZE)
        return install(path, folder=folder)
    finally:
        os.unlink(path)


def _page(win, widget, credits):
    """A view with a line for the place it shows, a My position button and its credit."""
    from PyQt6.QtCore import Qt, pyqtSignal
    from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget
    from .ace_controls import DepthButton
    from .together_panel import held_position

    class Page(QWidget):
        found = pyqtSignal(object)

        def __init__(self):
            super().__init__()
            self.view = widget
            lay = QVBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 0)
            row = QHBoxLayout()
            self.where = QLabel("Open a place, or use my GPS position. The position stays on this uConsole.")
            self.where.setTextFormat(Qt.TextFormat.PlainText)
            self.where.setWordWrap(True)
            self.mine = DepthButton("My position")
            self.mine.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.mine.setProperty("aceCompact", True)
            self.mine.clicked.connect(self.use_mine)
            self.found.connect(self.show_mine)
            row.addWidget(self.where, 1)
            row.addWidget(self.mine)
            lay.addLayout(row)
            lay.addWidget(widget, 1)
            credit = QLabel("  ·  ".join(credits))
            credit.setTextFormat(Qt.TextFormat.PlainText)
            credit.setWordWrap(True)
            lay.addWidget(credit)

        def show_at(self, lat, lon, label):
            if hasattr(widget, "set_place"):
                widget.set_place(lat, lon, label)
            else:
                widget.set_position(lat, lon)
            self.where.setText(label)

        def set_place(self, place):
            if place and place.get("lat") is not None and place.get("lon") is not None:
                self.show_at(place["lat"], place["lon"], place["label"])

        def use_mine(self):
            self.where.setText("Reading the GPS...")
            threading.Thread(target=lambda: self.found.emit(held_position(win)), daemon=True).start()

        def show_mine(self, at):
            if at is None:
                self.where.setText(NO_FIX)
            else:
                self.show_at(*at, "My position")

    return Page()


def sky_page(win):
    from . import night_sky
    return _page(win, night_sky.build_view(win), night_sky.credits())


def globe_page(win):
    from . import globe
    return _page(win, globe.build_view(win), [globe.credit()])


def nearby_page(win, places=None, confirm=None, where=None, towns=get_towns):
    """The nearest town and a search, both from the lists on the uConsole. The arguments are for tests."""
    from PyQt6.QtCore import Qt, pyqtSignal
    from PyQt6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QListWidget, QVBoxLayout, QWidget
    from . import dialogs
    from .ace_controls import DepthButton
    from .together_panel import held_position

    where = where or (lambda: held_position(win))

    class Nearby(QWidget):
        found, got = pyqtSignal(object, bool), pyqtSignal(str)

        def __init__(self):
            super().__init__()
            self.places = places
            self.busy = False
            lay = QVBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 0)
            row = QHBoxLayout()
            self.query = QLineEdit()
            self.query.setMaxLength(60)
            self.query.setPlaceholderText("Find a place, with no network")
            self.query.setAccessibleName("Find a place on this uConsole")
            self.query.returnPressed.connect(self.search)
            row.addWidget(self.query, 1)
            group = QHBoxLayout()
            group.setProperty("aceCassette", True)
            made = []
            for name, press in (("Search", self.search), ("Near me", self.near_me), ("Get all towns", self.fetch)):
                button = DepthButton(name)
                button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                button.setProperty("aceCompact", True)
                button.clicked.connect(lambda _=False, p=press: p())
                group.addWidget(button)
                made.append(button)
            self.search_b, self.near_b, self.towns_b = made
            row.addLayout(group)
            lay.addLayout(row)
            self.words = QLabel(NEAR)
            self.words.setTextFormat(Qt.TextFormat.PlainText)
            self.words.setWordWrap(True)
            lay.addWidget(self.words)
            self.list = QListWidget()
            self.list.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.list.setAccessibleName("Places found")
            lay.addWidget(self.list, 1)
            credit = QLabel(together_places.credit())
            credit.setTextFormat(Qt.TextFormat.PlainText)
            credit.setWordWrap(True)
            lay.addWidget(credit)
            self.found.connect(self.show_near)
            self.got.connect(self.show_got)

        def showEvent(self, event):
            super().showEvent(event)
            if self.places is None:
                self.places = shared_places(win)

        def lists(self):
            """The lists when they can be asked, or None after saying why not."""
            if self.places is None:
                self.places = shared_places(win)
            if self.places.ready:
                return self.places
            self.words.setText(self.places.error or "Reading the list of places. Try again in a moment.")
            return None

        def search(self):
            lists = self.lists()
            if lists is None:
                return
            rows = lists.search(self.query.text())
            self.list.clear()
            self.list.addItems([name_of(p) for p in rows])
            self.words.setText(f"{len(rows)} found" if rows else "No place found. Type at least two letters.")

        def near_me(self):
            if self.lists() is None:
                return
            self.words.setText("Reading the GPS...")

            def look():
                at = where()
                self.found.emit(self.places.nearest(*at) if at else None, at is not None)
            threading.Thread(target=look, daemon=True).start()

        def show_near(self, place, fixed):
            self.words.setText(near_text(place) if fixed else NO_FIX)

        def fetch(self):
            if self.busy:
                return
            if getattr(self.places, "towns", None) is not None:
                self.words.setText("Every town and village is already here.")
                return
            asked = confirm(ASK_TOWNS) if confirm else dialogs.confirm(win, ASK_TOWNS, title="All towns",
                                                                       yes="Download", no="Cancel")
            if not asked:
                return
            self.busy = True
            self.words.setText("Getting the towns. This can take a minute...")

            def work():
                try:
                    towns()
                    shared = self.places or shared_places(win)
                    shared.load()
                    note = shared.towns_error or "Every town and village is ready, with no network."
                except ValueError as err:
                    note = str(err)
                except OSError:
                    note = "The towns could not be downloaded. Check the network and try again."
                self.got.emit(note)
            threading.Thread(target=work, daemon=True).start()

        def show_got(self, note):
            self.busy = False
            self.words.setText(note)

    return Nearby()
