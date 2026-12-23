"""Small cards that slide out of a port's edge glow when Squelch does something with it.

`show(win, card)` takes {"kind", "title", "detail", "port"}. A radio or station card has a Stop key. A card goes by
itself after a while; one with a Stop key stays for as long as the full Squelch view is
open and what it stops is still playing. Pressing a card hides it."""
from PyQt6 import sip
from PyQt6.QtCore import QEasingCurve, QEvent, QObject, QPoint, QPropertyAnimation, QRect, Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout

from . import ace_controls, style

WIDTH, HEIGHT, GAP, INSET, EDGE = 288, 60, 8, 22, 44
MOST, STAY = 4, 10                                          # cards at once; seconds
STOPS = {"sdr": "stop_sdr", "radio": "stop_audio"}
OVER = ("Stopped", "Sound off")                            # details that say there is nothing left to stop
ALSO = {"usb": ("usb-a", "usb-c", "internal-usb-c"), "radio": ("audio",), "speaker": ("audio",)}


def anchor(win, port):
    """(edge, rectangle, colour) of this port's glow in the window, or None when it has none on show."""
    glow = getattr(win, "edge_overlay", None)
    if not port or glow is None or sip.isdeleted(glow) or glow.isHidden():
        return None
    for name in (port, *ALSO.get(port, ())):
        for row in glow._ports:
            if row.get("id") == name and (glow.expansion or row["edge"] == "right"):
                rect = glow._geometry(row)
                if not rect.isEmpty():
                    return row["edge"], rect, row["colour"]
    return None


def places(size, edge, rect, strip=False, taken=()):
    """Every spot a card may rest in, nearest the glow first. With `strip`, cards from the sides rest along the top, so
    they take no width from the full view."""
    wide, high = size.width(), size.height()
    if strip and edge in ("left", "right"):
        rect, edge = QRect(0 if edge == "left" else wide, 0, 1, 1), "top"
    if edge in ("top", "bottom"):
        base = max(EDGE, min(rect.center().x() - WIDTH // 2, wide - EDGE - WIDTH))
        beside = {x for t in taken for x in (t.x() - GAP - WIDTH, t.right() + 1 + GAP) if EDGE <= x <= wide - EDGE - WIDTH}
        steps = sorted({base, *beside}, key=lambda x: abs(x - base))
        for row in range(3):
            y = INSET + row * (HEIGHT + GAP)
            for x in steps:
                yield QRect(x, y if edge == "top" else high - y - HEIGHT, WIDTH, HEIGHT)
        return
    base = max(EDGE, min(rect.center().y() - HEIGHT // 2, high - EDGE - HEIGHT))
    beside = {y for t in taken for y in (t.y() - GAP - HEIGHT, t.bottom() + 1 + GAP) if EDGE <= y <= high - EDGE - HEIGHT}
    steps = sorted({base, *beside}, key=lambda y: abs(y - base))
    for y in steps:
        yield QRect(INSET if edge == "left" else wide - INSET - WIDTH, y, WIDTH, HEIGHT)


class Card(QFrame):
    def __init__(self, deck, card, edge, colour):
        super().__init__(deck.win)
        self.deck, self.kind, self.port, self.edge = deck, str(card.get("kind") or ""), str(card.get("port") or ""), edge
        self.rest, self.left, self.lane, self.age = QRect(), STAY, edge, 0
        self.live = self.kind in STOPS and card.get("detail") not in OVER
        self.setObjectName("squelchCard")
        self.setFixedSize(WIDTH, HEIGHT)
        t = style.TOKENS[style.theme()]
        colour = colour if QColor(colour).isValid() else t["accent"]
        self.setStyleSheet(f"QFrame#squelchCard {{ background: {t['card']}; border: 2px solid {colour}; border-radius: 0px; }}"
                           f"QFrame#squelchCard QLabel {{ color: {t['text']}; background: transparent; border: none; }}")
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 6, 8, 6)
        words = QVBoxLayout()
        words.setSpacing(0)
        row.addLayout(words, 1)
        self.labels = []
        room = WIDTH - 26 - (78 if self.live else 0)
        for text, size in ((card.get("title"), 24), (card.get("detail"), 16)):
            label = QLabel()
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setFont(style.pixel_font(size))
            label.setText(label.fontMetrics().elidedText(" ".join(str(text or "").split()), Qt.TextElideMode.ElideRight, room))
            words.addWidget(label)
            self.labels.append(label)
        self.setAccessibleName(" ".join(str(card.get(k) or "") for k in ("title", "detail")).strip())
        self.stop_key = None
        if self.live:
            self.stop_key = ace_controls.DepthButton("Stop")
            self.stop_key.setProperty("aceCompact", True)
            self.stop_key.setFixedSize(70, 40)
            self.stop_key.setAccessibleName("Stop " + str(card.get("title") or "the radio"))
            self.stop_key.setFocusPolicy(Qt.FocusPolicy.StrongFocus if deck.view() else Qt.FocusPolicy.NoFocus)
            self.stop_key.clicked.connect(self.stop)
            row.addWidget(self.stop_key)
        self.slide = QPropertyAnimation(self, b"pos", self)
        self.slide.setDuration(240)
        self.slide.setEasingCurve(QEasingCurve.Type.OutCubic)

    def go(self, rect, fresh):
        """Slide to `rect`: from beyond the edge when it is new, else from where it is."""
        self.rest = rect
        start = self.pos()
        if fresh:
            size = self.deck.win.size()
            start = {"top": QPoint(rect.x(), -HEIGHT), "bottom": QPoint(rect.x(), size.height()),
                     "left": QPoint(-WIDTH, rect.y())}.get(self.edge, QPoint(size.width(), rect.y()))
        self.slide.stop()
        if (getattr(self.deck.win, "settings", None) or {}).get("reduce_motion"):
            self.move(rect.topLeft())
        else:
            self.move(start)
            self.slide.setStartValue(start)
            self.slide.setEndValue(rect.topLeft())
            self.slide.start()
        self.show()

    def stop(self):
        from . import squelch_view
        squelch_view.control(self.deck.win, STOPS[self.kind], {}, lambda _result: None)
        self.deck.remove(self)

    def mouseReleaseEvent(self, event):
        self.deck.remove(self)
        event.accept()

    def mousePressEvent(self, event):
        event.accept()                                      # never through to the page under it


class Deck(QObject):
    """The cards on show in one window."""

    def __init__(self, win):
        super().__init__(win)
        self.win, self.cards = win, []
        self.clock = QTimer(self)
        self.clock.setInterval(1000)
        self.clock.timeout.connect(self.tick)
        win.installEventFilter(self)

    def view(self):
        view = getattr(self.win, "squelch", None)
        return view if view is not None and not sip.isdeleted(view) and view.isVisible() else None

    def add(self, card):
        found = anchor(self.win, card.get("port"))
        edge, rect, colour = found or ("right", QRect(self.win.width(), self.win.height(), 0, 0),
                                       style.TOKENS[style.theme()]["accent"])
        new = Card(self, card, edge, colour)
        for old in list(self.cards):
            if old.kind == new.kind and (old.port == new.port or new.kind in STOPS) or \
                    new.kind == "tab" and old.kind == "tab":
                self.remove(old, settle=False)
        while len(self.cards) >= MOST:
            self.remove(self.cards[0], settle=False)
        self.place(new, rect, True)
        self.cards.append(new)
        self.clock.start()
        self.settle()
        return new

    def place(self, card, rect, fresh):
        taken = [other.rest for other in self.cards if other is not card]
        strip = self.view() is not None
        card.lane = "top" if strip and card.edge in ("left", "right") else card.edge
        spots = list(places(self.win.size(), card.edge, rect, strip, taken))
        card.go(next((s for s in spots if not any(s.intersects(t) for t in taken)), spots[0]), fresh)

    def remove(self, card, settle=True):
        if card in self.cards:
            self.cards.remove(card)
        card.slide.stop()
        card.hide()
        card.deleteLater()
        if not self.cards:
            self.clock.stop()
        if settle:
            self.settle()

    def clear(self):
        for card in list(self.cards):
            self.remove(card)

    def settle(self):
        """Make room in the full view, and keep the glows on top of the cards."""
        for card in self.cards:
            card.raise_()
        glow = getattr(self.win, "edge_overlay", None)
        if glow is not None and not sip.isdeleted(glow):
            glow.raise_()
        view = self.view()
        if view is not None:
            deep = {edge: 0 for edge in ("left", "top", "right", "bottom")}
            for card in self.cards:                         # one that came out before the view opened may be at a side
                deep[card.lane] = max(deep[card.lane], {"left": card.rest.right(), "top": card.rest.bottom(),
                                                        "right": self.win.width() - card.rest.left(),
                                                        "bottom": self.win.height() - card.rest.top()}[card.lane])
            view.make_room(**deep)

    def still_on(self, card):
        from . import squelch_control
        try:
            return squelch_control.still_on(self.win, card.kind)
        except (AttributeError, KeyError, TypeError):
            return True                                     # it cannot be told, so the card stays

    def tick(self):
        for card in list(self.cards):
            card.age += 1
            if card.live and card.age > 5 and not self.still_on(card):
                self.remove(card)
                continue
            if card.live and self.view() is not None or card.underMouse():
                continue
            card.left -= 1
            if card.left <= 0:
                self.remove(card)

    def eventFilter(self, obj, event):
        if obj is self.win and event.type() == QEvent.Type.Resize and self.cards:
            for card in self.cards:
                card.rest = QRect()
            for card in self.cards:
                found = anchor(self.win, card.port)
                self.place(card, found[1] if found else QRect(self.win.width(), self.win.height(), 0, 0), False)
            QTimer.singleShot(0, self.settle)
        return False


def deck(win):
    made = getattr(win, "squelch_deck", None)
    if made is None:
        made = win.squelch_deck = Deck(win)
    return made


def show(win, card):
    """Show one card. Anything that is not a card is ignored."""
    if not isinstance(card, dict) or not card.get("title") or getattr(win, "_closing", False):
        return None
    return deck(win).add(card)
