"""The alert watch (#538): raising, showing, ending and "not listening", from decoder output."""
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from ops_agent import alert_watch as aw
from ops_agent import epirb, navtex, same

NOW = 1_700_000_000.0                   # 14 November 2023, 22:13 UTC: day 318
TOR = "ZCZC-WXR-TOR-048113-048085+0045-3182210-KFWD/NWS-"
TOA = "ZCZC-WXR-TOA-048113+0400-3182200-KFWD/NWS-"
RWT = "ZCZC-WXR-RWT-048113+0100-3182205-KFWD/NWS-"


def same_event(header, now=NOW, conf="voted"):
    parsed = same.parse(header, now, conf)
    assert parsed is not None
    return {"kind": "alert", "fields": parsed, "text": ""}


def navtex_event(raw, freq=518.0):
    """What the NAVTEX card emits for received text."""
    msg = navtex.MessageFramer(freq, clock=lambda: NOW).feed(raw)[0]
    return {"kind": "message", "text": msg.text,
            "fields": {"station_name": msg.station_name, "freq_khz": msg.freq_khz, "complete": msg.complete,
                       "subject": msg.subject_name, "ident": msg.ident}}


BEACON = {"kind": "beacon", "text": "",
          "fields": {"hex_id": "1D0F2A", "country_name": "France", "lat": 48.1, "lon": -5.2},
          "notify": {"source": "epirb", "title": "Recorded beacon 1D0F2A (France)",
                     "body": "Recorded 406 MHz distress signal. " + epirb.UK_COASTGUARD, "level": "hot"}}


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def store():
    s = aw.AlertStore(Clock())
    s.enabled = True
    return s


# ---- decoder output into alerts

def test_same_header_becomes_an_alert_with_its_own_end_time():
    a = aw.from_decoder("same", same_event(TOR), NOW)
    assert (a.kind, a.headline, a.severity, a.level) == ("same", "Tornado Warning", "warning", "hot")
    assert a.area == "TX (2 areas)" and a.source == "SAME, National Weather Service, KFWD/NWS"
    assert a.ends - a.starts == 45 * 60 and a.until == a.ends
    assert aw.from_decoder("same", same_event(TOR, conf="once"), NOW).detail.startswith("Heard once")


def test_same_heard_from_two_stations_is_one_alert(store):
    other = TOR.replace("KFWD/NWS", "KDFW/NWS")
    assert store.raise_alert(aw.from_decoder("same", same_event(TOR), NOW)) == "new"
    assert store.raise_alert(aw.from_decoder("same", same_event(other), NOW)) == "repeat"
    assert len(store.in_force()) == len(store.history) == 1


def test_a_live_same_burst_reaches_the_watch():
    """The decoder's own callback carries everything the watch needs."""
    heard = []
    decoder = same.Decoder(on_alert=heard.append, clock=lambda: NOW)
    decoder.found = []
    decoder.bursts = [(0, TOR), (0, TOR)]
    decoder._collect()
    alert = aw.from_decoder("same", {"kind": "alert", "fields": heard[0]}, NOW)
    assert alert.headline == "Tornado Warning"


def test_navtex_warnings_are_raised_and_forecasts_are_not():
    gale = aw.from_decoder("navtex", navtex_event("ZCZC GB12\nGALE WARNING HUMBER\nNNNN"), NOW)
    assert (gale.severity, gale.headline) == ("warning", "Meteorological warning")
    assert gale.source == "NAVTEX 518 kHz, station G (probably Cullercoats)"
    assert gale.ends is None and gale.until == NOW + aw.HOLD_S["navtex"] and gale.detail == "GALE WARNING HUMBER"
    assert aw.from_decoder("navtex", navtex_event("ZCZC GA07\nBUOY UNLIT\nNNNN"), NOW).severity == "watch"
    assert aw.from_decoder("navtex", navtex_event("ZCZC GE12\nSW 5 TO 7\nNNNN"), NOW) is None
    assert aw.from_decoder("navtex", navtex_event("ZCZC XB01\nGALE\nNNNN"), NOW).source.endswith("station X")


def test_navtex_serial_00_messages_are_not_mistaken_for_each_other():
    first, second = (aw.from_decoder("navtex", navtex_event(f"ZCZC GD00\n{t}\nNNNN"), NOW) for t in ("ONE", "TWO"))
    assert first.key != second.key


def test_a_damaged_repeat_does_not_replace_the_clean_copy_but_keeps_it_up(store):
    clean = aw.from_decoder("navtex", navtex_event("ZCZC GB12\nGALE WARNING HUMBER\nNNNN"), NOW)
    store.raise_alert(clean)
    part = aw.from_decoder("navtex", navtex_event("ZCZC GB12\nGA*E WA**ING\nZCZC GE01\n"), NOW + 60)
    assert part.detail.startswith("Only part was received.")
    assert store.raise_alert(part) == "repeat"
    kept = store.in_force()[0]
    assert kept.detail == clean.detail and kept.heard == NOW + 60
    # The other way round, the clean copy wins.
    store.alerts[part.key] = part
    store.raise_alert(clean)
    assert store.in_force()[0].detail == clean.detail


def test_beacon_needs_a_clean_reading_and_keeps_its_instructions_whole():
    a = aw.from_decoder("epirb", BEACON, NOW)
    assert (a.kind, a.severity, a.ends, a.area) == ("beacon", "warning", None, "48.1000, -5.2000")
    title, body, level = aw.notice(a, NOW)
    assert title == "Recorded beacon 1D0F2A (France)" and level == "hot"
    from ops_gui import notify
    assert epirb.UK_COASTGUARD in notify.system_args(title, body, level, "alerts")[1]
    assert aw.from_decoder("epirb", {k: v for k, v in BEACON.items() if k != "notify"}, NOW) is None


@pytest.mark.parametrize("key, event", [
    ("ais", {"kind": "message", "fields": {"ident": "GB12"}, "text": "x"}), ("same", None), ("same", {}),
    ("same", {"kind": "alert", "fields": {"event_name": "Distress", "states": []}}),
    ("navtex", {"kind": "message", "fields": {"ident": "B"}}), ("navtex", {"kind": "message", "fields": None})])
def test_anything_else_is_left_alone(key, event):
    assert aw.from_decoder(key, event, NOW) is None


# ---- the store

def test_off_by_default_and_silent():
    s = aw.AlertStore(Clock())
    assert s.raise_alert(aw.from_decoder("epirb", BEACON, NOW)) == "off"
    assert not s.history and s.in_force() == []


def test_most_serious_alert_comes_first_and_ends_on_time(store):
    for header in (RWT, TOA, TOR):
        store.raise_alert(aw.from_decoder("same", same_event(header), NOW))
    assert [a.severity for a in store.in_force()] == ["warning", "watch", "test"]
    ends = store.in_force()[0].ends
    assert store.in_force(ends - 1)[0].severity == "warning"
    assert store.in_force(ends)[0].severity == "watch"
    store.clock.t = ends
    assert [a.headline for a in store.expire()] == ["Tornado Warning"]
    assert [a.headline for a in store.heard_before()] == ["Tornado Warning"]


def test_an_alert_already_over_by_the_clock_is_told_once_and_not_shown(store):
    store.clock.t = NOW + 6 * 3600
    a = aw.from_decoder("same", same_event(TOR), store.clock.t)
    assert store.raise_alert(a) == "over" and store.raise_alert(a) == "repeat"
    assert not store.in_force() and len(store.history) == 1
    assert "Check that the clock is right" in aw.notice(a, store.clock.t, over=True)[1]


def test_dismissing_lasts_until_the_alert_ends(store):
    a = aw.from_decoder("epirb", BEACON, NOW)
    store.raise_alert(a)
    store.dismiss(a.key)
    assert store.raise_alert(a) == "repeat" and not store.in_force() and store.heard_before() == [a]
    store.clock.t += aw.HOLD_S["beacon"] + 1
    assert store.raise_alert(aw.from_decoder("epirb", BEACON, store.clock.t)) == "new"
    assert store.in_force()


def test_history_is_short(store):
    for i in range(aw.HISTORY + 5):
        store.raise_alert(aw.Alert("navtex", "s", f"n{i}", key=str(i), heard=NOW))
    assert len(store.history) == aw.HISTORY and store.history[0].headline == f"n{aw.HISTORY + 4}"


def test_list_survives_a_restart_and_a_bad_file_changes_nothing(store, tmp_path):
    path = tmp_path / "alert_watch.json"
    old, live = (aw.from_decoder("same", same_event(h), NOW) for h in (TOR, TOA))
    store.raise_alert(old)
    store.raise_alert(live)
    assert store.save(path) and path.stat().st_mode & 0o777 == 0o600
    again = aw.AlertStore(Clock(old.ends + 1))
    again.enabled = True
    assert again.load(path)
    assert again.in_force() == [live] and again.heard_before() == [old]
    saved = json.loads(path.read_text())
    saved["history"][0]["ends"] = "soon"
    path.write_text(json.dumps(saved))
    assert again.load(path) and again.history == [old]
    for bad in ("", "[]", '{"history": 5}', '{"history": [], "dismissed": 5}'):
        path.write_text(bad)
        assert not again.load(path) and again.history == [old]


def test_other_screens_can_ask_for_the_alert_in_force(monkeypatch, store):
    monkeypatch.setattr(aw, "WATCH", store)
    assert aw.alert_in_force() is None
    a = aw.from_decoder("same", same_event(TOR), NOW)
    store.raise_alert(a)
    assert aw.alert_in_force() is a
    store.enabled = False
    assert aw.alert_in_force() is None


# ---- words

def test_state_says_plainly_when_it_is_not_listening():
    feeds = [("SAME", False, ""), ("NAVTEX", False, "")]
    assert aw.listening(False, feeds) == (False, "The alert watch is off.")
    assert aw.listening(True, feeds, "SDR is using the receiver.") == (
        False, "Not listening. SDR is using the receiver. Start SAME or NAVTEX in Decoders.")
    assert aw.listening(True, feeds) == (False, "Not listening. Start SAME or NAVTEX in Decoders.")
    assert aw.listening(True, [("SAME", False, ""), ("NAVTEX", True, "518 kHz")]) == (
        True, "Listening for NAVTEX (518 kHz).")


def test_strip_says_what_where_from_and_when():
    alerts = [aw.from_decoder("same", same_event(h), NOW) for h in (TOR, TOA)]
    text = aw.strip_text(alerts, NOW)
    assert text == ("Tornado Warning | +1 more | ends %s | TX (2 areas) | SAME, National Weather Service, KFWD/NWS"
                    % aw.when(alerts[0].ends, NOW))
    assert "no end time given, shown until" in aw.strip_text([aw.from_decoder("epirb", BEACON, NOW)], NOW)
    assert aw.strip_text([], NOW) == ""


# ---- on screen

class Card:
    def __init__(self, key, title, on=False):
        self.spec, self.on = SimpleNamespace(key=key, title=title), on
        self.adapter = SimpleNamespace(freq_khz=518.0, status="Listening on 162.550 MHz")

    def running(self):
        return self.on

    def stop(self):
        self.on = False


class Win:
    theme = "dark"

    def __init__(self, on=True, tab="Home"):
        self.settings, self.notices = {"alert_watch": on}, []
        self.names, self.pages, self.res_held = ["Home", "Decoders", "SDR"], {}, {}
        self.tabs = SimpleNamespace(currentIndex=lambda: self.names.index(self.at))
        self.at = tab
        self.same, self.nav, self.ais = Card("same", "SAME"), Card("navtex", "NAVTEX"), Card("ais", "Ships")
        self.dec_widget = SimpleNamespace(cards=[self.same, self.nav, self.ais])

    def flag(self, key):
        return self.settings.get(key)

    def set_flag(self, key, value):
        self.settings[key] = value

    def notify_user(self, *notice):
        self.notices.append(notice)


def watch_for(win, tmp_path):
    from ops_gui import alert_watch_view
    clock = Clock()
    return alert_watch_view.AlertWatch(win, aw.AlertStore(clock), str(tmp_path / "w.json"), clock)


def test_watch_announces_once_and_leaves_events_alone_when_off(tmp_path):
    win = Win(on=False)
    watch = watch_for(win, tmp_path)
    assert watch.decoder_event("same", same_event(TOR)) is False and not win.notices
    watch.set_enabled(True)
    assert watch.decoder_event("same", same_event(TOR)) and watch.decoder_event("same", same_event(TOR))
    assert not watch.decoder_event("ais", {"kind": "message", "fields": {}, "text": ""})
    assert len(win.notices) == 1
    source, title, body, level = win.notices[0]
    assert (source, title, level) == ("alerts", "Tornado Warning", "hot") and "Ends " in body


def test_receiver_carries_on_until_another_screen_needs_it(tmp_path):
    win = Win(tab="Decoders")
    watch = watch_for(win, tmp_path)
    win.nav.on = True
    assert not watch.keeps("navtex")                    # on its own screen nothing is being kept
    win.at = "Home"
    watch.tab_changed()
    assert watch.keeps("navtex") and not watch.keeps("ais") and win.nav.on
    watch.tick()
    assert watch.state() == (True, "Listening for NAVTEX (518 kHz).")
    win.at = "SDR"
    watch.tab_changed()
    assert not win.nav.on and not watch.keeps("navtex")
    watch.tick()
    assert win.notices[-1][:2] == ("alerts", "Alert watch not listening")
    assert "The receiver was freed for the SDR screen." in win.notices[-1][2]
    watch.tick()
    assert len(win.notices) == 1
    win.pages["SDR"] = SimpleNamespace(sdr=object())
    assert "SDR is using the receiver." in watch.state()[1]
    win.pages, win.names, watch.reason = {}, ["Home"], ""
    win.at = "Home"
    assert "The Decoders tab is switched off" in watch.state()[1]


def test_a_decoder_that_dies_is_reported_and_off_means_off(tmp_path):
    win = Win()
    watch = watch_for(win, tmp_path)
    win.same.on = True
    watch.tick()
    assert watch.state() == (True, "Listening for SAME (162.550 MHz).")
    win.same.on = False
    watch.tick()
    assert "SAME stopped at" in win.notices[-1][2]
    win.same.on = True
    watch.set_enabled(False)
    assert not win.same.on and not watch.keeps("same") and watch.chips({}) == []


def test_strip_and_window_build(tmp_path):
    from PyQt6.QtWidgets import QApplication, QLabel, QPushButton
    qt = QApplication.instance() or QApplication([])
    from ops_gui import alert_watch_view as view
    watch = watch_for(Win(), tmp_path)
    strip = watch.build_strip()
    strip.resize(500, 30)
    assert strip.isHidden()
    watch.decoder_event("same", same_event(TOR))
    watch.decoder_event("epirb", BEACON)
    assert not strip.isHidden()
    assert strip.full.startswith(("Tornado Warning | +1", "Recorded beacon 1D0F2A (France) | +1"))
    qt.processEvents()
    dlg = view.build_window(None, watch)
    try:
        assert dlg.findChild(QLabel, "watchState").text().startswith("Not listening.")
        words = "\n".join(label.text() for label in dlg.findChildren(QLabel))
        assert "untested on the air" in words and "Tornado Warning" in words
        away = [b for b in dlg.findChildren(QPushButton) if b.text() == "DISMISS"]
        assert len(away) == 2
        for alert in watch.store.in_force():
            watch.dismiss(alert.key)
        assert strip.isHidden() and len(watch.store.heard_before()) == 2
    finally:
        dlg.close()
        strip.close()


def test_real_window_shows_an_alert_from_another_screen(tmp_path):
    # The real app uses finish() to avoid a Qt teardown crash after closing its window.
    subprocess.run([sys.executable, "-c",
                    "import runpy; runpy.run_path('tests/test_alert_watch.py')['_window_probe']()"],
                   env=dict(os.environ, XDG_CONFIG_HOME=str(tmp_path), QT_QPA_PLATFORM="offscreen"),
                   check=True, timeout=60)


def _window_probe():
    import time
    from PyQt6.QtWidgets import QApplication, QLabel
    from ops_gui import app, data, decoders_panel as dp

    data.save_settings({"reduce_motion": True, "decoders_tab": True})
    qt = QApplication.instance() or QApplication([])
    win = app.build_window()
    shot = os.environ.get("ALERT_WATCH_SHOT")
    try:
        win.resize(1280, 720)
        win.goto(win.names.index("Decoders"))
        win.show()
        qt.processEvents()
        assert not win.alert_watch.enabled() and win.alert_watch.strip.isHidden()
        card = next(c for c in win.dec_widget.cards if c.spec.key == "same")

        class Runner:
            decoder, on, status = same.Decoder(), True, "Listening on 162.550 MHz"

            def running(self):
                return self.on

            def stop(self):
                self.on = False

        card.adapter = dp.SameAdapter(Runner())
        card.adapter.status = Runner.status
        win.goto(win.names.index("Home"))
        assert not card.running()                       # off: leaving Decoders frees the receiver, as ever
        win.alert_watch.set_enabled(True)
        assert data.load_settings()["alert_watch"] is True
        win.goto(win.names.index("Decoders"))
        card.adapter.runner.on = True
        win.goto(win.names.index("Home"))
        assert card.running()
        win.update_stats()
        assert "Alerts: listening" in win.stats_label.text()

        now = time.time()
        header = time.strftime("ZCZC-WXR-TOR-048113+0045-%j%H%M-KFWD/NWS-", time.gmtime(now))
        parsed = same.parse(header, now)
        card.adapter.runner.decoder.alerts.append(parsed)
        card.adapter.runner.decoder.on_alert(parsed)
        qt.processEvents()
        win.update_stats()
        assert win.alert_watch.strip.isVisible() and "Tornado Warning" in win.alert_watch.strip.full
        assert aw.alert_in_force().headline == "Tornado Warning"
        for height in (720, 480):                       # readable on the uConsole's short screen, not squashed
            win.resize(1280, height)
            for _ in range(20):
                qt.processEvents()
            assert win.alert_watch.strip.height() == 30, (height, win.alert_watch.strip.height())
        win.resize(1280, 720)
        told = [e for e in win.notifier.history if e["source"] in ("alerts", "same")]
        assert [e["source"] for e in told] == ["alerts"]  # announced once, not by both paths
        win.alert_watch.decoder_event("epirb", BEACON)
        qt.processEvents()
        toast = win.notifier.stack[-1]                  # a title on two lines must not cut the instructions off
        body = toast.findChild(QLabel, "toastBody")
        assert epirb.UK_COASTGUARD in body.text() and body.height() >= body.heightForWidth(body.width())
        if shot:
            for _ in range(5):
                qt.processEvents()
            win.grab().save(shot + "/window.png")
            from ops_gui import alert_watch_view
            win.alert_watch.decoder_event("navtex", navtex_event("ZCZC GB12\nGALE WARNING HUMBER\nNNNN"))
            win.alert_watch.dismiss(win.alert_watch.store.history[0].key)
            dlg = alert_watch_view.build_window(win, win.alert_watch)
            dlg.show()
            qt.processEvents()
            dlg.grab().save(shot + "/dialog.png")
            dlg.close()
            win.goto_settings("Notifications")
            qt.processEvents()
            win.grab().save(shot + "/settings.png")
    finally:
        win.close()
    assert not card.running()                           # closing the app frees the receiver
    app.finish(0)


def test_home_weather_line_follows_the_watch_and_never_claims_quiet_when_deaf(tmp_path):
    win = Win(on=False)
    watch = watch_for(win, tmp_path)
    watch.tick()
    assert win.weather_watch is None                                    # off
    watch.set_enabled(True)
    for card in win.dec_widget.cards:
        card.on = False
    watch.tick()
    assert win.weather_watch is None                                    # on, but hearing nothing
    win.same.on = True
    watch.tick()
    assert win.weather_watch["alert"] is None and win.weather_watch["checked_at"] == watch.clock()
    watch.decoder_event("same", same_event(TOR))
    watch.tick()
    assert win.weather_watch["alert"] == "Tornado Warning" and win.weather_watch["severity"] == "severe"
