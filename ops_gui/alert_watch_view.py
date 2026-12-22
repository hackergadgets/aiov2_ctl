"""The alert watch on screen (#538): the strip along the top, the status chip, the notices and the watch window.

ops_agent/alert_watch.py decides what is an alert and how long it lasts. This joins it to the app: decoder cards
hand their events in, and an alert goes out through the usual notification centre. The watch never starts a
receiver or tunes one. It does let a SAME or NAVTEX decoder you started carry on when you leave Decoders, until you
stop it or open a screen that needs the receiver, because an alert heard only on its own card is easily missed.
"""
import os
import time

from ops_agent import alert_watch as core

FLAG = "alert_watch"
SOURCE = "alerts"                       # its switch in Settings > Notifications
FEEDS = {"same": "SAME", "navtex": "NAVTEX"}            # the decoder cards that can hear an alert live
DECODERS_TAB = "Decoders"

SETTING_HINT = ("Show SAME, NAVTEX and 406 MHz beacon alerts along the top of every screen and as desktop notices. "
                "It never starts or tunes the receiver. A SAME or NAVTEX decoder you start keeps going when you "
                "leave Decoders, until you stop it or open a screen that needs the receiver.")


def saved_path():
    from . import data
    return os.path.join(os.path.dirname(data.settings_path()), "alert_watch.json")


def chip(enabled, on):
    """(text, token) for the status bar while the watch is switched on, or None."""
    if not enabled:
        return None
    return ("Alerts: listening", "toast_good") if on else ("Alerts: not listening", "toast_warn")


class AlertWatch:
    """Joins the one alert store to the window. Everything here runs on the window's own thread: decoder cards
    already pass their events across from the reader threads."""

    def __init__(self, win, store=None, path=None, clock=time.time):
        self.win, self.store, self.clock = win, store or core.WATCH, clock
        self.path = path or saved_path()
        self.strip = None
        self.reason = ""                # why the last receiver went, until one is listening again
        self.was_on = {}                # decoder key -> running at the last look
        self.store.enabled = self.enabled()
        self.store.load(self.path)

    def enabled(self):
        return self.win.flag(FLAG) is True

    def set_enabled(self, on):
        self.win.set_flag(FLAG, bool(on))
        self.store.enabled = bool(on)
        if not on and self.tab() != DECODERS_TAB:
            self.stop_feeds()           # nothing else would keep it going off its own screen
        self.reason = ""
        self.was_on = {}
        self.refresh()

    # ---- the receiver

    def tab(self):
        names, i = getattr(self.win, "names", None) or [], self.win.tabs.currentIndex()
        return names[i] if 0 <= i < len(names) else ""

    def cards(self):
        return list(getattr(getattr(self.win, "dec_widget", None), "cards", ()))

    def feeds(self):
        """[(title, running, tuned to)] for the decoders that can hear an alert live."""
        out = []
        for card in self.cards():
            if card.spec.key in FEEDS:
                tuned = ""
                if card.running() and card.spec.key == "navtex":
                    tuned = "%g kHz" % card.adapter.freq_khz
                elif card.running():
                    status = str(card.adapter.status or "")
                    tuned = status.removeprefix("Listening on ") if status.startswith("Listening on ") else ""
                out.append((FEEDS[card.spec.key], card.running(), tuned))
        return out

    def holder(self):
        """What else has the receiver, in words, or ""."""
        from .decoders_panel import NON_RECEIVERS
        panel = getattr(self.win, "pages", {}).get("SDR")
        if getattr(panel, "sdr", None) is not None:
            return "%s is using the receiver." % getattr(self.win, "res_held", {}).get("sdr", "SDR")
        for card in self.cards():
            if card.spec.key not in FEEDS and card.spec.key not in NON_RECEIVERS and card.running():
                return f"{card.spec.title} is using the receiver."
        return ""

    def state(self):
        """(listening, in words)."""
        missing = "" if DECODERS_TAB in (getattr(self.win, "names", None) or ()) else (
            "The Decoders tab is switched off in Settings.")
        return core.listening(self.enabled(), self.feeds(), self.holder() or self.reason or missing)

    def needs_receiver(self, tab):
        from . import resources
        needs = resources.needs_for(tab)
        if tab == "Ghost hunt" and hasattr(self.win, "ghost_hardware_needs"):
            needs = needs | self.win.ghost_hardware_needs()
        return "sdr" in needs

    def keeps(self, key):
        """Whether a running decoder may carry on now that its own screen has been left."""
        tab = self.tab()
        return (self.enabled() and key in FEEDS and tab not in ("", DECODERS_TAB)
                and DECODERS_TAB in self.win.names and not self.needs_receiver(tab))

    def stop_feeds(self):
        stopped = False
        for card in self.cards():
            if card.spec.key in FEEDS and card.running():
                card.stop()
                stopped = True
        return stopped

    def release(self, reason):
        """Free the receiver for something else and remember why, so the state can say so."""
        if self.stop_feeds():
            self.reason = reason

    def tab_changed(self, _index=0):
        """Runs before the screen itself opens, so a screen that needs the receiver finds it free."""
        tab = self.tab()
        if self.enabled() and self.needs_receiver(tab):
            self.release(f"The receiver was freed for the {tab} screen.")

    def close(self):
        self.stop_feeds()

    # ---- alerts

    def decoder_event(self, key, event):
        """Offer a decoder event to the watch. True when it was an alert and the watch has dealt with it, so the
        caller must not announce it again."""
        if not self.enabled():
            return False
        self.store.enabled = True
        now = self.clock()
        alert = core.from_decoder(key, event, now)
        if alert is None:
            return False
        outcome = self.store.raise_alert(alert)
        if outcome in ("new", "over"):
            self.win.notify_user(SOURCE, *core.notice(alert, now, over=outcome == "over"))
        self.store.save(self.path)
        self.refresh()
        return True

    def dismiss(self, key):
        self.store.dismiss(key)
        self.store.save(self.path)
        self.refresh()

    def tick(self):
        """Every couple of seconds, whatever screen is showing: end alerts, and notice when listening stops."""
        self.store.enabled = self.enabled()
        self.store.expire()
        now_on = {title: on for title, on, _tuned in self.feeds()} if self.store.enabled else {}
        lost = [title for title, on in self.was_on.items() if on and not now_on.get(title)]
        self.was_on = now_on
        if any(now_on.values()):
            self.reason = ""
        elif lost:
            self.reason = self.reason or f"{lost[0]} stopped at {core.when(self.clock(), self.clock())}."
            if self.tab() != DECODERS_TAB:          # there, the card itself has just said so
                self.win.notify_user(SOURCE, "Alert watch not listening", self.state()[1], "warn")
        self.win.weather_watch = self.weather()
        self.refresh()

    def weather(self):
        """What the Home SITREP's Weather line reads. None when nothing is listening and nothing is in force: a
        watch that cannot hear must never read as 'no alert'. Distress beacons and test messages are not weather."""
        if not self.enabled():
            return None
        alerts = [a for a in self.store.in_force() if a.kind != "beacon" and a.severity != "test"]
        if not alerts and not self.state()[0]:
            return None
        top = alerts[0] if alerts else None
        return {"alert": top.headline if top else None, "checked_at": self.clock(),
                "severity": "severe" if top and top.level == "hot" else "moderate"}

    # ---- drawing

    def build_strip(self):
        """The strip for the top of the window: hidden until there is an alert, and it opens the watch window."""
        from PyQt6.QtCore import QEvent, Qt
        from PyQt6.QtWidgets import QPushButton, QSizePolicy

        class Strip(QPushButton):
            full = ""

            def set_full(self, text):
                self.full = text
                self.setAccessibleName("Alert: " + text)
                self.setToolTip(text)
                self.fit()

            def fit(self):
                shown = self.fontMetrics().elidedText(self.full, Qt.TextElideMode.ElideRight, self.width() - 28)
                self.setText(shown.replace("&", "&&"))

            def event(self, event):
                done = super().event(event)
                if event.type() in (QEvent.Type.Resize, QEvent.Type.FontChange, QEvent.Type.Show):
                    self.fit()
                return done

        self.strip = Strip()
        self.strip.setObjectName("alertStrip")
        self.strip.setFixedHeight(30)
        self.strip.setProperty("aceFixed", True)        # the raised controls must not grow it over the tabs
        self.strip.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.strip.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)  # never widen the window
        self.strip.clicked.connect(lambda: view(self.win, self))
        self.strip.hide()
        self.refresh()
        return self.strip

    def refresh(self):
        if self.strip is None:
            return
        from . import style
        now = self.clock()
        alerts = self.store.in_force(now)
        if alerts:
            t = style.TOKENS["light" if getattr(self.win, "theme", "dark") == "light" else "dark"]
            colour = t["toast_" + alerts[0].level]
            sheet = (f'QPushButton#alertStrip {{ background: {t["panel"]}; color: {colour}; border: 2px solid {colour};'
                     f' font-family: "Spleen 8x16"; font-size: 16px; text-align: left; padding: 0 10px;'
                     f' min-height: 26px; max-height: 26px; }}'      # with its border, 30; without this a short window squashes it
                     f'QPushButton#alertStrip:focus {{ background: {colour}; color: {t["panel"]}; }}')
            if sheet != self.strip.styleSheet():
                self.strip.setStyleSheet(sheet)
            text = core.strip_text(alerts, now)
            if text != self.strip.full:
                self.strip.set_full(text)
        self.strip.setVisible(bool(alerts))

    def chips(self, tokens):
        """The status bar's entry, as chips_html extras."""
        found = chip(self.enabled(), self.state()[0])
        return [(found[0], tokens[found[1]])] if found else []


def add_settings(win, column, onoff, setting, button):
    """The two rows in Settings > Notifications. Returns their refresh."""
    watch = getattr(win, "alert_watch", None)
    box = onoff(lambda on: watch is not None and watch.set_enabled(bool(on)))
    setting(column, "Alert watch", SETTING_HINT + " " + core.UNTESTED_SAME, box)
    show = button("Open")
    show.clicked.connect(lambda: watch is not None and view(win, watch))
    setting(column, "Alerts", "Whether the watch is listening, alerts in force and alerts heard before.", show)
    return lambda: box.setChecked(watch is not None and watch.enabled())


def build_window(parent, watch):
    """The watch window: whether it is listening, the alerts in force and the short list heard before."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout,
                                 QWidget)
    from . import style

    dlg = QDialog(parent)
    dlg.setModal(True)
    dlg.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
    dlg.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    outer = QVBoxLayout(dlg)
    outer.setContentsMargins(0, 0, 0, 0)
    card = QFrame(dlg)
    card.setObjectName("card")
    outer.addWidget(card)
    lay = QVBoxLayout(card)
    lay.setContentsMargins(18, 16, 18, 14)
    lay.setSpacing(8)
    title = QLabel("ALERT WATCH", card)
    title.setObjectName("title")
    lay.addWidget(title)
    t = style.TOKENS["light" if getattr(watch.win, "theme", "dark") == "light" else "dark"]

    def line(text, colour, where, extra=""):
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setStyleSheet(f'font-family: "Spleen 8x16"; font-size: 16px; color: {colour}; {extra}')
        where.addWidget(label, 1)
        return label

    state = line("", t["text"], lay)
    state.setObjectName("watchState")
    scroll = QScrollArea(card)
    scroll.setWidgetResizable(True)
    scroll.setMinimumSize(760, 340)
    lay.addWidget(scroll, 1)
    foot = QHBoxLayout()
    stop = QPushButton("STOP LISTENING", card)
    close = QPushButton("CLOSE", card)
    foot.addWidget(stop)
    foot.addStretch(1)
    foot.addWidget(close)
    lay.addLayout(foot)

    def fill():
        now = watch.clock()
        on, text = watch.state()
        state.setText(text)
        state.setStyleSheet(f'font-family: "Spleen 8x16"; font-size: 16px; '
                            f'color: {t["toast_good" if on else "toast_warn"]};')
        stop.setVisible(on)
        inner = QWidget()
        rows = QVBoxLayout(inner)
        rows.setContentsMargins(0, 0, 8, 0)
        rows.setSpacing(6)
        current = watch.store.in_force(now)
        line("In force" if current else "No alert in force.", t["muted"], rows)
        for alert in current:
            row = QHBoxLayout()
            line(core.row_text(alert, now), t["text"], row,
                 f'border-left: 6px solid {t["toast_" + alert.level]}; padding: 2px 0 2px 10px;')
            put_away = QPushButton("DISMISS")
            put_away.setAccessibleName("Dismiss " + alert.headline)
            put_away.clicked.connect(lambda _=False, key=alert.key: (watch.dismiss(key), fill(), close.setFocus()))
            row.addWidget(put_away, 0, Qt.AlignmentFlag.AlignTop)
            rows.addLayout(row)
        before = watch.store.heard_before(now)
        line("Heard before" if before else "No earlier alerts.", t["muted"], rows)
        for alert in before:
            line(core.row_text(alert, now), t["text"], rows,
                 f'border-left: 6px solid {t["border"]}; padding: 2px 0 2px 10px;')
        line(core.BEACON_NOTE + " " + core.UNTESTED_SAME, t["muted"], rows)
        rows.addStretch(1)
        scroll.setWidget(inner)
        style.crisp_fonts(dlg)

    def stop_now():
        watch.release("You stopped it.")
        watch.was_on = {}               # asked for, so no notice about it
        watch.refresh()
        close.setFocus()
        fill()

    stop.clicked.connect(stop_now)
    close.clicked.connect(dlg.accept)
    fill()
    close.setFocus()
    return dlg


def view(parent, watch):
    build_window(parent, watch).exec()
