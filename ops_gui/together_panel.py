"""The Together tab (#557): places, two places side by side, world moments, stations and receivers, from
https://to.gether.earth. It is optional and off until the installer's feature is added.

Opening the tab asks for nothing. A place, a list or a signal is asked for on a press; only World refreshes itself, at
most once a minute and only while it is showing. Requests run on worker threads. Everything shown is plain text.

Your position leaves only on Find me, rounded to two decimals. Sending signals has its own switch on the page. It is
off each time the app starts, and it reports only counts the app already has.

A place and the world's moments are remembered in the encyclopedia on this device as they are shown. Look up on
Wikipedia is the only thing here that asks another site, and it sends only the place's name.
"""
import json
import os
import threading
from datetime import datetime

from ops_agent import encyclopedia, together

from . import together_views

TAB = "Together"
SECTIONS = (("place", "Place"), ("compare", "Compare"), ("world", "World"), ("listen", "Listen"),
            ("signals", "Signals"))
# Where a night sky and a globe belong: (key, button, make), added after the sections above. make(win) returns the
# widget. If it has set_place(place), that is called with the open place ({"key", "label", "lat", "lon", "tz", ...}).
VIEWS = (("nearby", "Nearby", together_views.nearby_page), ("sky", "Night sky", together_views.sky_page),
         ("globe", "Globe", together_views.globe_page))
WORLD_MS = 60 * 1000
KIWI_CREDIT = "Receivers from the public KiwiSDR list, each run by its owner."     # when the list names no source
CLOSE_SECONDS = 3                       # how long closing the app waits for the last signal to be removed
START = "Type a place and press Search, or press Find me. Nothing is sent until you press one."
COMPARE = "Open a place first. Then search for another, highlight it and press Compare."
LOOK_FIRST = "Open a place first, then save it or look it up."
NOT_FOUND = "Wikipedia gave no page for this place. It may have none, or the network may be down."
SILENCE = "Radio silence is on, so nothing is fetched."
NOT_SAVED = "That could not be saved. Check that the disk is not full."
LISTEN = "Open a place first, then choose stations or receivers to see the nearest ones."
ABOUT_SIGNALS = ("A signal tells Together what this uConsole can hear: counts only, at the place you pick here. It never "
                 "holds a name, an id, a message or your position. It is off until you press Start, and off again when "
                 "the app closes.")


# ---- switched on or not (the same switch file as the other optional tabs) ------------------------------------------

def user_folder(home=None):
    """Where the installer keeps this user's Together switch file."""
    return os.path.join(home or os.path.expanduser("~"), ".local", "share", "aiov2_ctl", "together")


def enabled(user=None, isfile=os.path.isfile):
    from . import feature_switch
    return feature_switch.enabled(user or user_folder(), isfile)


def wanted(user=None, isfile=os.path.isfile):
    """Whether the app should add the tab at all. Only when the feature is installed; never otherwise."""
    return enabled(user, isfile)


# ---- what the window already holds ---------------------------------------------------------------------------------

class Service:
    """What the tab, the map layer and the Home tile share. Making one asks for nothing."""

    def __init__(self, client=None, keep=None):
        self.client = client or together.Client()
        self.keep = keep or together.Keep()
        self.signals = together.Signals(self.client, self.keep)
        self.latest = None                              # (time, words) of the last moment fetched


def shared(win):
    if getattr(win, "together", None) is None:
        win.together = Service()
    return win.together


def held_position(win):
    """(lat, lon) from the GPS reading the app has now, or None. It switches nothing on. Worker thread."""
    from . import position
    if not position.gps_rail_on(getattr(win, "snap", None)):
        return None
    place = position.shared(win)
    place.poll(background=False)
    fix = place.current()
    return (fix["lat"], fix["lon"]) if position.good_fix(fix) else None


def signal_readings(win, share):
    """The ticked readings, from what the app holds. One that is not running is left out, never started."""
    from . import everything, radio_snapshot
    held = radio_snapshot.capture(win, include=[key for key in ("mesh", "gps") if key in share])
    out = {}
    mesh, gps = held.get("mesh"), held.get("gps")
    if mesh and mesh["state"] == "active":
        out["mesh"] = {"nodes": len(mesh["data"].get("node_info") or {})}
    if gps and gps["state"] != "off" and (gps["state"] == "active" or gps["data"].get("fix")):
        out["gps"] = {"fix": bool(gps["data"].get("fix")), "satellites": gps["data"].get("used")}
    if "aircraft" in share:
        planes = everything.read_aircraft()             # the file readsb writes while it runs; None when it does not
        if planes is not None:
            out["aircraft"] = {"count": planes["heard"]}
    if "ships" in share:
        store = getattr((getattr(win, "pages", None) or {}).get("Map"), "store", None)
        ships = [r for r in store.records(source="ais", with_unplaced=True)
                 if r.get("kind") == "vessel" and not r["stale"]] if store is not None else []
        if ships:
            out["ships"] = {"count": len(ships)}
    return out


def wikipedia_names(place):
    """What to ask Wikipedia for, best first: a town's own name, then the name with its country."""
    town = place["label"].split(",")[0].strip()
    return list(dict.fromkeys([place["label"]] if place["key"].startswith("country:") else [town, place["label"]]))


def look_up(place, get=None):
    """The Wikipedia summary of a place from Together, saved, or None. A town of the same name elsewhere is refused.
    Worker thread."""
    town = not place["key"].startswith("country:") and place["lat"] is not None
    near = (place["lat"], place["lon"]) if town else None
    for name in wikipedia_names(place):
        found = encyclopedia.fetch_wikipedia(name, get=get, near=near)
        if found:
            return found
    return None


def hidden(win):
    return bool(getattr(win, "presentation_suspended", False))


def build(win, nearest=None, views=None, confirm=None, open_link=None, where=None, resolve=None,
          wikipedia=None):
    """The page. `nearest(lat, lon)` answers Find me with (place, note), where place has a key and a label: it is
    Together's own lookup unless another, such as one that works with no network, is given. It is only ever handed a
    position already rounded to two decimals. `views` is VIEWS unless given. The other arguments are for tests:
    `wikipedia(url)` stands in for the request to Wikipedia."""
    from PyQt6.QtCore import QObject, QSize, Qt, QTimer, QUrl, pyqtSignal
    from PyQt6.QtWidgets import (QButtonGroup, QCheckBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                                 QPlainTextEdit, QStackedWidget, QVBoxLayout, QWidget)
    from . import dialogs, iga
    from .ace_controls import DepthButton

    service = shared(win)
    client, keep, signals = service.client, service.keep, service.signals
    nearest = nearest or client.nearest
    open_link = open_link or iga.open_link
    where = where or (lambda: held_position(win))
    views = VIEWS if views is None else tuple(views)
    sections = SECTIONS + tuple((key, name) for key, name, _ in views)
    role = Qt.ItemDataRole.UserRole

    def ask(text, title, yes):
        if confirm is not None:
            return confirm(text)
        return dialogs.confirm(win, text, title=title, yes=yes, no="Cancel", scroll_text=True)

    class Jobs(QObject):
        """Work off the screen's thread. A newer job of the same name makes an older answer worthless."""
        done = pyqtSignal(str, int, object, object)

        def __init__(self, parent):
            super().__init__(parent)
            self.turns = {}
            self.done.connect(self.finish)

        def start(self, name, work, then):
            turn = self.turns[name] = self.turns.get(name, 0) + 1

            def run():
                try:
                    result = work()
                except Exception:                           # a strange answer must not take the tab down
                    result = None
                try:
                    self.done.emit(name, turn, then, result)
                except RuntimeError:                        # the app has closed since
                    pass
            thread = threading.Thread(target=run, name=name, daemon=True)
            thread.start()
            return thread

        def finish(self, name, turn, then, result):
            if turn == self.turns[name]:
                then(result)

    class Words(QPlainTextEdit):
        def __init__(self):
            super().__init__()
            self.setReadOnly(True)
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def label(text=""):
        lab = QLabel(text)
        lab.setTextFormat(Qt.TextFormat.PlainText)
        lab.setWordWrap(True)
        return lab

    def keys(row, *names):
        """A joined row of buttons, like the ones on the other pages."""
        group = QHBoxLayout()
        group.setProperty("aceCassette", True)
        made = []
        for name in names:
            button = DepthButton(name)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.setProperty("aceCompact", True)
            group.addWidget(button)
            made.append(button)
        row.addLayout(group)
        return made

    def chooser():
        box = QListWidget()
        box.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        box.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        return box

    def fill(box, entries, height):
        """Rows of (words, what the row is). The highlight stays where it was."""
        at = box.currentRow()
        box.clear()
        for text, value in entries:
            item = QListWidgetItem(text)
            item.setData(role, value)
            item.setSizeHint(QSize(0, height))
            box.addItem(item)
        if entries:
            box.setCurrentRow(max(0, min(at, len(entries) - 1)))

    def chosen(box):
        item = box.currentItem()
        return item.data(role) if item is not None else None

    class Together(QWidget):
        VIEWS, QUIET = views, "Nothing has happened in the last two hours."

        def __init__(self):
            super().__init__()
            self.jobs = Jobs(self)
            self.card = self.other = None                   # the open place, and the one it is compared with
            self.section, self.listing, self.listed = "place", "radio", []
            self.kept = keep.read()
            self.aside = None                               # what was open, while the kit test uses the page
            root = QVBoxLayout(self)
            root.setContentsMargins(12, 8, 12, 8)
            root.setSpacing(6)
            bar = QHBoxLayout()
            self.picker, self.section_buttons = QButtonGroup(self), {}
            self.stack = QStackedWidget()
            made = keys(bar, *(name for _, name in sections))
            for (key, _), button in zip(sections, made):
                button.setCheckable(True)
                button.setMinimumWidth(100)
                button.clicked.connect(lambda _=False, k=key: self.show_section(k))
                self.picker.addButton(button)
                self.section_buttons[key] = button
            bar.addStretch(1)
            root.addLayout(bar)
            for build_section in (self.build_place, self.build_compare, self.build_world, self.build_listen,
                                  self.build_signals):
                page = QWidget()
                lay = QVBoxLayout(page)
                lay.setContentsMargins(0, 0, 0, 0)
                build_section(lay)
                self.stack.addWidget(page)
            self.views = [make(win) for _, _, make in views]
            for view in self.views:
                self.stack.addWidget(view)
            root.addWidget(self.stack, 1)
            self.note = label()
            root.addWidget(self.note)
            self.world_timer = QTimer(self)
            self.world_timer.setInterval(WORLD_MS)
            self.world_timer.timeout.connect(self.fetch_world)
            self.signal_timer = QTimer(self)
            self.signal_timer.setInterval(together.SIGNAL_EVERY * 1000)
            self.signal_timer.timeout.connect(self.send_again)
            self.show_section("place")

        # ---- the sections
        def build_place(self, lay):
            row = QHBoxLayout()
            self.query = QLineEdit()
            self.query.setMaxLength(60)
            self.query.setPlaceholderText("Find a city, town or country")
            self.query.setAccessibleName("Find a place")
            self.query.returnPressed.connect(self.search)
            row.addWidget(self.query, 1)
            self.search_b, self.find_b, self.open_b, self.compare_b = keys(row, "Search", "Find me", "Open", "Compare")
            self.search_b.clicked.connect(self.search)
            self.find_b.clicked.connect(self.find_me)
            self.open_b.clicked.connect(lambda: self.open_place(chosen(self.found)))
            self.compare_b.clicked.connect(lambda: self.compare_with(chosen(self.found)))
            lay.addLayout(row)
            body = QHBoxLayout()
            self.found = chooser()
            self.found.setFixedWidth(330)
            self.found.itemActivated.connect(lambda item: self.open_place(item.data(role)))
            body.addWidget(self.found)
            self.words = Words()
            self.words.setAccessibleName("The place")
            self.words.setPlainText(START)
            read = QVBoxLayout()
            read.addWidget(self.words, 1)
            row = QHBoxLayout()
            self.save_b, self.wiki_b = keys(row, "Save to encyclopedia", "Look up on Wikipedia")
            self.save_b.clicked.connect(self.save_shown)
            self.wiki_b.clicked.connect(self.look_up_shown)
            row.addStretch(1)
            read.addLayout(row)
            body.addLayout(read, 1)
            lay.addLayout(body, 1)
            if self.kept["place"]:
                self.show_found([self.kept["place"]])
            self.sync_found()

        def build_compare(self, lay):
            self.both = Words()
            self.both.setAccessibleName("Two places")
            self.both.setPlainText(COMPARE)
            lay.addWidget(self.both, 1)

        def build_world(self, lay):
            self.world = chooser()
            self.world.setWordWrap(True)
            self.world.setAccessibleName("World moments")
            self.world.itemActivated.connect(lambda item: self.open_place(item.data(role)))
            lay.addWidget(self.world, 1)
            self.world_credit = label()
            lay.addWidget(self.world_credit)

        def build_listen(self, lay):
            row = QHBoxLayout()
            self.radio_b, self.receivers_b, self.play_b = keys(row, "Radio stations", "KiwiSDR receivers", "Play")
            self.radio_b.clicked.connect(lambda: self.fetch_list("radio"))
            self.receivers_b.clicked.connect(lambda: self.fetch_list("receivers"))
            self.play_b.clicked.connect(lambda: self.use_listed(chosen(self.list)))
            self.play_b.setEnabled(False)
            self.list_place = label(LISTEN)
            row.addWidget(self.list_place, 1)
            lay.addLayout(row)
            self.list = chooser()
            self.list.setAccessibleName("Stations and receivers")
            self.list.itemActivated.connect(lambda item: self.use_listed(item.data(role)))
            lay.addWidget(self.list, 1)
            self.list_credit = label()
            lay.addWidget(self.list_credit)

        def build_signals(self, lay):
            lay.addWidget(label(ABOUT_SIGNALS))
            ticks = QHBoxLayout()
            self.ticks = {}
            for key, name in together.SHARE:
                box = QCheckBox(name)
                box.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                box.setChecked(key in self.kept["share"])
                box.toggled.connect(self.share_changed)
                ticks.addWidget(box)
                self.ticks[key] = box
            self.use_b, self.send_b = keys(ticks, "Use the open place", "Start sending")
            ticks.addStretch(1)                             # last, so Right goes along the row and not up a gap
            self.use_b.clicked.connect(self.use_place)
            self.send_b.clicked.connect(self.toggle_sending)
            self.signal_place = label()
            lay.addLayout(ticks)
            lay.addWidget(self.signal_place)
            self.preview = Words()
            self.preview.setAccessibleName("What a signal holds")
            lay.addWidget(self.preview, 1)

        def show_section(self, section):
            self.section = section
            self.section_buttons[section].setChecked(True)
            self.stack.setCurrentIndex([key for key, _ in sections].index(section))
            self.say()
            if section == "signals":
                self.show_preview()
            self.sync_world()

        def say(self, text=""):
            self.note.setText(text or "")
            self.note.setVisible(bool(text))

        def showEvent(self, event):
            super().showEvent(event)
            self.sync_world()
            if self.section == "signals":
                self.show_preview()

        def hideEvent(self, event):
            self.world_timer.stop()
            super().hideEvent(event)

        # ---- finding and opening a place
        def show_found(self, places):
            fill(self.found, [(p["label"], {"key": p["key"], "label": p["label"]}) for p in places], 34)
            self.sync_found()

        def sync_found(self):
            for button in (self.open_b, self.compare_b):
                button.setEnabled(self.found.count() > 0)

        def search(self):
            text = self.query.text()
            self.say("Searching...")

            def show(answer):
                places = together.places_of(answer.data) if answer else []
                self.show_found(places)
                self.say((answer.note if answer else together.UNREADABLE) or ("" if places else "Nothing found."))
                if places and (self.query.hasFocus() or self.search_b.hasFocus()):
                    self.found.setFocus()
            self.jobs.start("found", lambda: client.search(text), show)

        def find_me(self):
            """The only thing that sends a position, and only on a press: rounded here, and again in the client."""
            self.say("Looking for the nearest place...")

            def look():
                at = where()
                if at is None:
                    return None, "There is no GPS position yet. Switch the GPS on, wait for a fix and try again."
                return nearest(round(at[0], 2), round(at[1], 2))

            def show(result):
                place, why = result or (None, together.UNREADABLE)
                if not place:
                    self.say(why)
                    return
                self.show_found([place])
                self.open_place(place)
            self.jobs.start("found", look, show)

        def open_place(self, place):
            if not place or not place.get("key"):
                return
            self.show_section("place")
            self.say(f"Opening {together.words(place.get('label'), 80)}...")
            visiting = self.aside is not None

            def show(card):
                if visiting and self.aside is None:         # the kit test has ended since
                    return
                if not isinstance(card, together.Card):
                    self.say(card.note if card else together.UNREADABLE)
                    return
                self.say()
                self.show_card(card)
                if not visiting:
                    self.kept["place"] = {"key": card.key, "label": card.label}
                    keep.write(place=self.kept["place"])
                    self.remember(card.label, together.card_text(card))
            self.jobs.start("place", lambda: client.card(place["key"]), show)

        def show_card(self, card):
            self.card = card
            self.words.setPlainText(together.card_text(card))
            self.list.clear()                               # they were sorted from the last place
            self.play_b.setEnabled(False)
            self.list_place.setText(f"Nearest to {card.label}")
            self.show_both()
            for view in self.views:
                if callable(getattr(view, "set_place", None)):
                    view.set_place(together.place_of(card.place["place"]))

        # ---- the encyclopedia on this device
        def remember(self, title, text):
            """Off the screen's thread, since it writes a file."""
            self.jobs.start("remember " + title, lambda: encyclopedia.remember(title, text), lambda _: None)

        def save_shown(self):
            card = self.card
            if card is None:
                self.say(LOOK_FIRST)
                return
            text = together.card_text(card)
            self.jobs.start("save", lambda: encyclopedia.save(card.label, text, "together"), lambda entry: self.say(
                f"{card.label} is saved in the encyclopedia, as it is now." if entry else NOT_SAVED))

        def look_up_shown(self):
            """The summary of the open place, shown above what Together says about it, and saved."""
            card = self.card
            if card is None:
                self.say(LOOK_FIRST)
                return
            if encyclopedia.silenced():
                self.say(SILENCE)
                return
            place = together.place_of(card.place["place"])
            self.say(f"Asking Wikipedia about {card.label}...")

            def show(entry):
                if self.card is not card:                   # another place was opened since
                    self.say(f"{entry['title']} is saved in the encyclopedia." if entry else "")
                    return
                if not entry:
                    self.say(NOT_FOUND)
                    return
                self.words.setPlainText("\n".join([
                    entry["title"], "", entry["text"], "", f"From Wikipedia, CC BY-SA 4.0: {entry['url']}", "", "",
                    together.card_text(card)]))
                self.say(f"{entry['title']} is saved in the encyclopedia.")
            self.jobs.start("wikipedia", lambda: look_up(place, wikipedia), show)

        # ---- the kit test borrows the page
        def visit(self):
            if self.aside is None:
                self.aside = (self.card, self.other, self.section)

        def leave(self):
            """Give the page back. The test's places are never saved, and an open place comes back as it was."""
            if self.aside is None:
                return
            (card, self.other, section), self.aside = self.aside, None
            for name in ("place", "other", "list"):         # an answer still on its way is not wanted
                self.jobs.turns[name] = self.jobs.turns.get(name, 0) + 1
            if card is not None:
                self.show_card(card)
            self.show_section(section)

        def is_sending(self):
            return signals.on

        def compare_with(self, place):
            if self.card is None:
                self.say(COMPARE)
                return
            if not place or place["key"] == self.card.key:
                self.say("Highlight a different place to compare it with this one.")
                return
            self.show_section("compare")
            self.say(f"Opening {together.words(place['label'], 80)}...")

            def show(card):
                if not isinstance(card, together.Card):
                    self.say(card.note if card else together.UNREADABLE)
                    return
                self.say()
                self.other = card
                self.show_both()
                if self.section == "compare" and self.isVisible():
                    self.both.setFocus()
            self.jobs.start("other", lambda: client.card(place["key"]), show)

        def show_both(self):
            if self.card and self.other and self.card.key != self.other.key:
                self.both.setPlainText(together.compare_text(self.card, self.other))
            else:
                self.both.setPlainText(COMPARE)

        # ---- world moments
        def sync_world(self):
            """Ask now and then once a minute, only while World is the page on the screen."""
            if self.section == "world" and self.isVisible():
                if not self.world_timer.isActive():
                    self.world_timer.start()
                    self.fetch_world()
            else:
                self.world_timer.stop()

        def fetch_world(self):
            if hidden(win):
                return

            def show(answer):
                if answer is None:
                    return
                rows = together.moment_rows(answer.data)
                if rows and not answer.note and self.aside is None:
                    self.remember(f"World moments, {datetime.now():%d %B %Y}", "\n".join(
                        ["  ".join(x for x in (r["time"], r["text"]) if x) for r in rows] +
                        ["", "Credits", *together.credit_lines(answer.data)]))
                fill(self.world, [("  ".join(x for x in (r["time"], r["text"]) if x),
                                   {"key": r["key"], "label": r["label"]}) for r in rows], 44)
                service.latest = together.latest_moment(answer.data) or service.latest
                self.world_credit.setText("  ".join(together.credit_lines(answer.data)))
                if self.section == "world":
                    self.say(answer.note or ("" if rows else self.QUIET))
            self.jobs.start("world", client.moments, show)

        # ---- stations and receivers
        def fetch_list(self, name):
            if self.card is None:
                self.say(LISTEN)
                return
            at = together.place_of(self.card.place["place"])
            self.listing = name
            self.say("Asking for the list...")

            def show(answer):
                rows = together.listed(name, answer.data if answer else None, at["lat"], at["lon"])
                fill(self.list, [(f"{r['name']}\n" + "  ·  ".join(
                    x for x in (f"{r['km']:,.0f} km" if r["km"] is not None else "", r["about"]) if x), r)
                    for r in rows], 52)
                self.play_b.setText("Play" if name == "radio" else "Open in browser")
                self.play_b.setEnabled(bool(rows))
                credit = together.list_credits(answer.data if answer else None)
                if rows and not credit and name == "receivers":
                    credit = [KIWI_CREDIT]
                self.list_credit.setText("  ".join(credit))
                self.say((answer.note if answer else together.UNREADABLE) or ("" if rows else "Nothing is listed."))
            self.jobs.start("list", lambda: client.listing(name, at["lat"], at["lon"]), show)

        def use_listed(self, row):
            """Play a station or open a receiver, after saying who is contacted."""
            url = together.web_address((row or {}).get("url"))
            if url is None:
                return
            radio = self.listing == "radio"
            if radio and not getattr(win, "media_on", False):
                self.say("Playing a station needs the Media tab. Add it in Settings > Features.")
                return
            kind = "station" if radio else "receiver"
            host = QUrl(url).host()
            if not ask(f"This contacts the {kind} directly, not Together, so its owner can see your internet "
                       f"address.\n\n{row['name']}\n{host}", f"{'Play this' if radio else 'Open this'} {kind}?",
                       "Play" if radio else "Open"):
                return
            self.say(f"Contacting {host}...")

            def go(refused):
                if refused is None or refused:
                    self.say(refused or "That address could not be checked.")
                    return
                self.say()
                if not radio:
                    if not open_link(QUrl(url)):
                        self.say("The browser could not be opened.")
                    return
                if "Media" in getattr(win, "names", ()):
                    win.goto(win.names.index("Media"))
                play = getattr(getattr(win, "pages", {}).get("Media"), "play_stream", None)
                if play is None:
                    self.say("The Media tab cannot play here.")
                    return
                play(url, row["name"])
            check = {"resolve": resolve} if resolve else {}
            self.jobs.start("use", lambda: together.reaches_public(url, **check), go)

        # ---- signals
        def share(self):
            return [key for key, box in self.ticks.items() if box.isChecked()]

        def signal_text(self):
            """The exact JSON of a signal now, or '' when there is no place or nothing to report."""
            place = self.kept["signal_place"]
            readings = signal_readings(win, self.share()) if place else {}
            if not readings:
                return ""
            return json.dumps(together.signal_body(signals.token(), place["key"], readings))

        def show_preview(self):
            place = self.kept["signal_place"]
            self.signal_place.setText(f"Place: {place['label']}" if place else "Place: none chosen")
            self.send_b.setText("Stop sending" if signals.on else "Start sending")
            if not place:
                text = "Open a place, then come back here and press Use the open place."
            elif not self.share():
                text = "Nothing is ticked, so there is nothing to send."
            else:
                text = self.signal_text() or "None of the ticked readings is running, so there is nothing to send."
            self.preview.setPlainText(text)

        def share_changed(self, *_):
            self.kept["share"] = self.share()
            self.changed(share=self.kept["share"])

        def use_place(self):
            if self.card is None:
                self.say("Open a place first.")
                return
            self.kept["signal_place"] = {"key": self.card.key, "label": self.card.label}
            self.changed(signal_place=self.kept["signal_place"])

        def changed(self, **what):
            """A different signal has not been seen yet, so a change always switches sending off."""
            saved = keep.write(**what)
            if signals.on:
                self.stop_sending("You changed what is sent. Press Start sending to send the new signal.")
            elif not saved:
                self.say("That choice could not be saved, so it is only for now.")
            self.show_preview()

        def toggle_sending(self):
            if signals.on:
                self.stop_sending()
                return
            text = self.signal_text()
            self.show_preview()
            if not text:
                self.say("There is nothing to send yet.")
                return
            self.preview.setPlainText(text)
            if not ask("This is what is sent now. The counts are sent again every 10 minutes until you stop.\n\n" + text,
                       "Send this to Together?", "Send"):
                return
            self.send_b.setText("Stop sending")
            self.say("Sending...")
            self.signal_timer.start()
            turn = signals.switch_on()                      # now, so a second press can stop it on its way
            self.jobs.start("signal", lambda: signals.send(text, turn), self.sent)

        def sent(self, note):
            self.say_signal(note or "")
            if not signals.on:
                self.signal_timer.stop()
            self.send_b.setText("Stop sending" if signals.on else "Start sending")

        def send_again(self):
            if not signals.on:
                self.signal_timer.stop()
                return
            text = self.signal_text()
            if not text:
                self.say_signal("None of the ticked readings is running, so nothing was sent this time.")
                return
            if self.section == "signals":
                self.preview.setPlainText(text)
            turn = signals.turn
            self.jobs.start("signal", lambda: signals.send(text, turn), self.sent)

        def say_signal(self, text):
            if self.section == "signals":
                self.say(text)

        def stop_sending(self, note=""):
            """Off, and the last signal removed. Returns the thread that is removing it."""
            signals.switch_off()
            self.signal_timer.stop()
            self.send_b.setText("Start sending")
            return self.jobs.start("signal", signals.remove, lambda said: self.say_signal(note or said or ""))

        def stop(self):
            """The tab was switched off, or the app is closing: no timers, and no signal left behind."""
            self.world_timer.stop()
            self.signal_timer.stop()
            if signals.on or signals.out:
                removing = self.stop_sending()
                if getattr(win, "_closing", False):
                    removing.join(CLOSE_SECONDS)

    return Together()
