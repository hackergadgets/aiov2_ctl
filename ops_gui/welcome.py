"""What the app says by itself once: What works on my kit after a first install, and What's new after an update.

The headlines are in data/whats_new.json, which comes with the app, so its `version` is the version installed. To announce a
release, change that file. A release that leaves it alone shows no card. Nothing here uses the network."""
import json
import re
from pathlib import Path

NEWS = Path(__file__).resolve().parent / "data" / "whats_new.json"
CHANGELOG = Path(__file__).resolve().parent.parent / "CHANGELOG.md"
WORKS, SEEN = "kit_works_seen", "whats_new_seen"            # settings keys: False is owed; the last version shown
MOST, LINES = 6, 40
LOOK_MS = 3000
AUTO = True                                                 # tests turn this off


def news(path=None):
    """(version, [(title, text)]) from the headlines file, or ('', []) when it cannot be read."""
    try:
        held = json.loads(Path(path or NEWS).read_text(encoding="utf-8"))
        lines = [(str(line["title"]), str(line["text"])) for line in held["headlines"]][:MOST]
        return (str(held["version"]), lines) if held["version"] and lines else ("", [])
    except (OSError, ValueError, KeyError, TypeError):
        return "", []


def changes(path=None, most=LINES):
    """The first lines of the newest part of the changelog, as plain text."""
    try:
        text = Path(path or CHANGELOG).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return []
    found = []
    for line in text.partition("\n## ")[2].splitlines()[1:]:
        if line.startswith("## ") or len(found) == most:
            break
        if line.startswith("- "):
            line = re.sub(r"\[([^]]*)\]\([^)]*\)", r"\1", line[2:])
            found.append(line.replace("**", "").replace("`", ""))
    return found


def first_run(settings):
    """True when nothing has been saved yet. The app fills debug_log in by itself."""
    return not set(settings) - {"debug_log"}


def due(settings, version):
    """What to show next: "works", "news" or ''."""
    if settings.get(WORKS) is False:
        return "works"
    return "news" if version and settings.get(SEEN) != version else ""


def in_the_way(win):
    """Something else has the screen or the keys, so wait."""
    from PyQt6.QtWidgets import QApplication
    from .tour import should_show
    media = getattr(win, "media_page", lambda: None)()
    return bool(
        getattr(win, "_closing", False) or not win.isVisible() or not win.isActiveWindow() or win.isMinimized()
        or win.tour_overlay is not None or should_show(win.settings)            # the kit test uses the tour's place too
        or win.rail_busy or win.squelch_open() is not None or win.saver_showing() or win.typing()
        or getattr(win.device_offers, "shown", "")
        or (media is not None and getattr(media, "fullscreen_active", lambda: False)())
        or QApplication.activeModalWidget() is not None or QApplication.activePopupWidget() is not None)


def save(win, **values):
    from . import data
    win.settings.update(values)                             # held for this run even if it cannot be saved
    data.save_settings(dict(data.load_settings(), **values))


def show_changes(win):
    """The changelog's newest lines, or the Wiki when there is no changelog here."""
    from . import kit_works_page as page
    lines = changes()
    if not lines:
        win.open_tab("Wiki")
        return None
    sheet = page.make_sheet()(win, "Changes", (("Close", None),))
    sheet.say(f"The newest {len(lines)}. The whole list is in CHANGELOG.md.")
    for line in lines:
        sheet.line(line)
    sheet.filled()
    return page.show(win, sheet)


def show_news(win):
    from . import kit_works_page as page
    _version, lines = news()

    def more():
        sheet.accept()
        show_changes(win)
    sheet = page.make_sheet()(win, "What's new", (("Read more", more), ("Close", None)), wide=820, high=560)
    sheet.say("")
    for title, text in lines:
        sheet.line(title, text)
    sheet.filled()
    return page.show(win, sheet)


def build(win):
    from PyQt6.QtCore import QObject, QTimer

    class Welcome(QObject):
        def __init__(self):
            super().__init__(win)
            self.version = news()[0]
            self.first = first_run(win.settings)
            self.timer = QTimer(self)
            self.timer.setInterval(LOOK_MS)
            self.timer.timeout.connect(self.look)
            if AUTO and (self.first or due(win.settings, self.version)):
                self.timer.start()

        def look(self):
            """Show what is due once nothing is in the way, one thing at a time."""
            if self.first:                                  # nothing is new on a first install, and the kit page is owed
                self.first = False
                save(win, **{WORKS: False, SEEN: self.version})
            what = due(win.settings, self.version)
            if not what:
                self.timer.stop()
                return
            if in_the_way(win):
                return
            if what == "works":
                from . import kit_works_page
                save(win, **{WORKS: True})
                kit_works_page.open(win)
            else:
                save(win, **{SEEN: self.version})
                show_news(win)

    return Welcome()
