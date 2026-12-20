"""Every word on the Ghost hunt page has room, on the 1280x720 screen and on the 1280x480 one.

The page is built in the real window with invented radio data, each layout is drawn off screen, and the page
is asked for every string it drew and where it landed (page.ghost_ink). Nothing may be wider than its place,
outside its own tile or card, or drawn over another string. Words a short tile has to cut are ended '...' and
must be whole in that tile's tooltip. The honesty wording is never dropped to make room.

The pixel font is Spleen, a fixed-width font half as wide as it is tall. It is used when it is installed, or
when GHOST_TEST_FONT_DIR names a folder holding its .otf files (loaded for this process only). Otherwise a
fixed-width stand-in is used, which is a little wider: the rules above must still hold with it (a font chosen
in Settings is not Spleen either), but the checks of exactly which words fit on the device's own screens are
made only with Spleen. With no fixed-width font to be had the drawn-page tests are skipped.
"""
import itertools
import os
import re
import types

import pytest
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QFont, QFontDatabase, QFontInfo, QFontMetrics
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

from ops_gui import app, data, ghost, radio_snapshot, style
from ops_gui import ghost_draw as gd
from ops_gui import ghost_tools as gt

ORIGINAL = ("energy", "presences", "arrivals", "stillness", "spiritbox")
EXTRA = ("static", "visitors", "disturbance", "coldspots", "signals")
SWEPT = ("stations", "spiritbox", "energy", "static", "presences")
WIKI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "wiki", "Ghost-Hunt.md")


# ---- the plain parts
def test_a_note_takes_the_lines_it_needs_but_never_the_well():
    assert gd.note_lines(2, 330) == 2
    assert gd.note_lines(3, 121) == 1, "a short well spares one line and keeps its face"
    assert gd.note_lines(2, 60) == 0, "no note rather than a well too short to draw in"
    assert gd.note_lines(0, 330) == 0


def test_a_main_tile_puts_its_note_under_the_well_and_above_the_caption():
    plain = gd.main_layout(0, 0, 750, 440, readout_chars=6)
    noted = gd.main_layout(0, 0, 750, 440, readout_chars=6, note=2)
    nx, ny, nw, lines = noted["note"]
    wx, wy, ww, wh = noted["well"]
    assert lines == 2
    assert ny >= wy + wh, "under the well"
    assert ny + lines * gd.NOTE_PITCH <= noted["caption"][1], "above the caption"
    assert wh == plain["well"][3] - (2 * gd.NOTE_PITCH + gd.NOTE_GAP), "the well gives up exactly that room"
    assert nx >= 0 and nx + nw <= 750
    assert not noted["compact"] and "column" in noted


def test_a_short_main_tile_is_compact_and_has_no_split():
    lay = gd.main_layout(0, 0, 410, 239, readout_chars=6, note=3)      # the EQUAL layout with five tools
    assert lay["compact"] and lay["full_face"], "the readout rides the head; the face has the whole well"
    assert "column" not in lay and "face" not in lay
    assert lay["note"][3] == 1 and lay["well"][3] >= gd.MIN_WELL
    tiny = gd.main_layout(0, 0, 410, 121, readout_chars=6, note=3)     # the same on the 1280x480 screen
    assert tiny["note"][3] == 0 and tiny["well"][3] < 40, "no room for a face or a note: head and caption only"


def test_a_short_small_tile_is_laid_out_tight():
    lay = gd.mini_layout(760, 0, 504, 56)                              # four minis on the 1280x480 screen
    assert lay["tight"] and lay["readout_px"] == 24
    cx, cy, cw, lines = lay["caption"]
    sx, sy, sw, sh = lay["strip"]
    assert lines == 1
    assert lay["name"][1] + 24 <= cy, "the caption starts under the top row"
    assert cy + lines * 18 <= sy, "and ends above the heat strip"
    assert sy + sh <= 56
    roomy = gd.mini_layout(760, 0, 504, 130)
    assert not roomy["tight"] and roomy["readout_px"] == 32 and roomy["caption"][3] >= 3


def test_a_tools_card_keeps_its_switch_in_the_top_row_and_a_whole_column_for_its_words():
    card = gd.tool_card(0, 0, 300, 142)
    sx, sy, sw, sh = card["switch"]
    tx, ty, tw, lines = card["text"]
    assert sy + sh <= ty, "the switch is above the words, so the words have the column to themselves"
    assert card["name"][0] + card["name"][2] <= sx, "the name stops short of the switch"
    assert tx + tw <= 300 - 12 and lines >= 4, "two rows of reads and two of needs fit"
    short = gd.tool_card(0, 0, 300, 69)                                # the 1280x480 screen
    assert short["face"][2] == 0, "no room for a face"
    assert short["text"][3] >= 2 and short["text"][1] + 2 * 18 <= 69
    assert short["text"][2] >= 34 * 8, "the longest reads line fits on one row"


def test_card_rows_never_drop_words_silently():
    rows, cut = gd.card_rows(["A LIVE FM STATION,", "NOT A VOICE"], ["NEEDS THE SDR ON", "RUNNING"], 4)
    assert not cut and [t for t, _w in rows] == ["A LIVE FM STATION,", "NOT A VOICE", "NEEDS THE SDR ON", "RUNNING"]
    rows, cut = gd.card_rows(["A LIVE FM STATION,", "NOT A VOICE"], ["NEEDS THE SDR ON", "RUNNING"], 2, 21)
    assert cut and len(rows) == 2
    assert all(t.endswith("...") and len(t) <= 21 for t, _w in rows), "what is cut says so"
    assert [w for _t, w in rows] == ["reads", "needs"]


def test_rows_of_words_never_touch():
    tops = gd.text_rows(100, 200, 24)
    assert tops[0] == 100 and len(tops) == 3
    assert all(b - a >= 24 + 4 for a, b in zip(tops, tops[1:])), "the old 20-pixel pitch made 24-pixel rows touch"
    assert tops[-1] + 24 <= 200
    assert gd.text_rows(100, 110, 24) == []


def test_the_spirit_box_shows_the_channel_it_is_passing_while_it_sweeps():
    sdr = {"floor": -42.0, "mhz": 98.0}
    hop = gt.spiritbox_live(sdr, {"phase": "hop", "freq": 98.4, "vu": 0.2, "recent": []})
    assert hop["readout"] == "98.4 MHz"
    assert hop["says"] == "sweeping the FM band" and "not a voice" in hop["short"]
    hold = gt.spiritbox_live(sdr, {"phase": "hold", "freq": 98.4, "vu": 0.8, "recent": [98.4]})
    assert hold["readout"] == "98.400 MHz", "a caught station is given to the kilohertz"
    assert gt.spiritbox_live(None, {"phase": "hop", "freq": 98.4})["readout"] == "--", "the SDR is off"
    assert gt.spiritbox_live(sdr, {"phase": "wait", "freq": 98.4})["readout"] == "WAITING", "the SDR dropped out"
    assert gt.spiritbox_live({"floor": -42.0}, {"phase": "hop"})["readout"] == "-- -- --", "no frequency is known"


def test_static_does_not_start_again_at_every_hop_of_a_sweep():
    memory = gt.new_memory()
    seen = [gt.static({"mhz": mhz, "floor": floor}, memory, True)["readout"]
            for mhz, floor in ((98.1, -70.0), (98.2, -72.0), (98.3, -71.0), (98.4, -64.0))]   # four hops of a sweep
    assert seen == ["+0.0 dB", "+0.0 dB", "+1.0 dB", "+8.0 dB"], \
        "the old code forgot the floor at each hop and read +0.0 dB for as long as the sweep ran"
    far = gt.static({"mhz": 104.3, "floor": -60.0}, memory, True)
    assert far["readout"] == "+0.0 dB", "another part of the dial has another floor"
    back = gt.static({"mhz": 98.0, "floor": -66.0}, memory, True)       # the next pass
    assert back["readout"] == "+6.0 dB", "and the first part is remembered when the sweep comes round again"
    assert back["data"]["mhz"] == 98.0
    assert "near 98 MHz in the sweep" in back["short"] and "not magnetism" in back["short"]
    assert len(back["short"]) <= 135, "the caption still fits three rows of a compact tile"
    assert gt.STATIC_SWEEP_NOTE in back["why"] and gt.STATIC_SWEEP_NOTE in back["really"]
    assert "not a magnetic field" in back["really"]


def test_static_on_a_tuned_radio_still_compares_one_frequency_with_itself():
    memory = gt.new_memory()
    assert gt.static({"mhz": 98.1, "floor": -70.0}, memory)["readout"] == "+0.0 dB"
    assert gt.static({"mhz": 433.92, "floor": -50.0}, memory)["readout"] == "+0.0 dB"
    still = gt.static({"mhz": 98.1, "floor": -67.0}, memory)
    assert still["readout"] == "+3.0 dB", "coming back to a frequency finds its floor again"
    assert "at 98.100 MHz" in still["short"] and gt.STATIC_SWEEP_NOTE not in still["why"]


def test_static_remembers_a_bounded_number_of_frequencies():
    memory = gt.new_memory()
    for i in range(gt.STATIC_FLOORS_MOST + 40):
        gt.static({"mhz": 100.0 + i, "floor": -70.0}, memory)
    assert len(memory["floor"]) == gt.STATIC_FLOORS_MOST
    assert gt._band(100.0) not in memory["floor"], "the oldest frequency goes first"


def test_the_static_reader_knows_when_the_spirit_box_is_sweeping():
    assert gt.sweep_moving({"phase": "hop"}) and gt.sweep_moving({"phase": "hold"})
    assert not gt.sweep_moving(None) and not gt.sweep_moving({"phase": "wait"})
    assert not gt.sweep_moving({"phase": "waiting_for_audio"})
    sources = {"sdr": {"mhz": 98.1, "floor": -70.0}}
    reads = gt.readings(["static"], [], {}, {}, None, sources, gt.new_memory(), 0.0, {"phase": "hop", "freq": 98.1})
    assert gt.STATIC_SWEEP_NOTE in reads[0]["why"]


def test_the_wiki_counts_and_lists_the_instruments_the_app_has():
    text = open(WIKI, encoding="utf-8").read()
    numbers = {4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten", 11: "eleven",
               12: "twelve", 13: "thirteen", 14: "fourteen"}
    count = numbers[len(gt.TOOLS)]
    assert f"{count.capitalize()} instruments" in text
    for n, word in numbers.items():
        if n != len(gt.TOOLS):
            assert f"{word.capitalize()} instruments" not in text and f"the {word} instruments" not in text
    for t in gt.TOOLS:
        assert f"| **{t['name']}** |" in text, f"{t['name']} has a row in the tables"
    rows = [line for line in text.splitlines() if re.match(r"\| \*\*[A-Z ]+\*\* \|", line)]
    named = [re.match(r"\| \*\*([A-Z ]+)\*\* \|", line).group(1) for line in rows]
    assert [n for n in named if n in {t["name"] for t in gt.TOOLS}] == [t["name"] for t in gt.TOOLS], \
        "one row each, in the app's own order"
    rest = numbers[len(gt.TOOLS) - len(gt.FIRST_FOUR)]
    assert f"The other {rest} " in text
    assert "**Stations list**" in text.split("## The screen")[1].split("### The TOOLS")[0], \
        "the top row's buttons are all named"


# ---- the drawn page
def _entry(reading, state="active"):
    return {"state": state, "reason": "", "holder": None, "age": 0.5, "data": reading}


class _Radios:
    """Invented radio data in the shape radio_snapshot.capture returns. No device is read."""
    sdr = gps = True
    calls = 0

    def capture(self, win, *, wall_now=None, monotonic_now=None, include=radio_snapshot.RADIOS, **_kw):
        self.calls += 1
        nets = [{"bssid": f"02:00:00:00:00:{i:02x}", "signal_dbm": dbm}
                for i, dbm in enumerate((-44, -52, -57, -63, -69, -76, -84), 1)]
        devices = [{"addr": f"02:00:00:00:20:{i:02x}", "rssi": -58 - 7 * i} for i in range(5)]
        devices += [{"addr": f"02:00:00:00:30:{j:02x}", "rssi": -74 - 4 * j} for j in range(min(6, self.calls))]
        sats = [{"PRN": prn, "az": az, "el": el, "ss": ss} for prn, az, el, ss in
                ((3, 40, 71, 44), (7, 118, 52, 39), (9, 201, 33, 31), (14, 290, 64, 42), (17, 75, 19, 21),
                 (19, 333, 12, 17), (22, 160, 44, 36), (27, 245, 27, 23))]
        nodes = {f"!demo{i:04d}": {"snr": snr} for i, snr in enumerate((7.5, 2.0, -6.5), 1)}
        full = {
            "wifi": _entry({"present": True, "survey_present": False, "survey_aps": [], "station_labels": (),
                            "networks": nets, "assessment_findings": [], "assessment_at": None}),
            "bt": _entry({"present": True, "devices": devices, "heard_count": len(devices)}),
            "mesh": _entry({"active": True, "node_info": nodes}),
            "gps": _entry({"present": True, "sats": sats if self.gps else [], "fix": None, "used": 7, "live": True},
                          "active" if self.gps else "off"),
            "sdr": _entry({"mhz": 98.1, "floor": -70.0 + (self.calls % 5)} if self.sdr else {},
                          "active" if self.sdr else "off"),
            "sense": _entry({"db": 5.0 + self.calls % 3, "state": "watching", "links": 2}),
        }
        return {key: full[key] for key in include}


class _Engine:
    """A stand-in for the SDR panel's engine: it holds what the real sweep sets and tunes nothing."""
    BAND_PROFILES = ()
    seek_active = False
    link_state = "ok"
    squelch_open = True
    audio_channel_snr = None
    sample_rate = 2_400_000
    if_bw_khz = 180
    active = False

    def __init__(self):
        self.freq_mhz, self.center_mhz, self.modulation = 98.1, 98.1, "WFM"
        self.audio_enabled, self.squelch_level, self.last_fft_success_time = False, 0, 0

    def set_modulation(self, mod):
        self.modulation = mod

    def start_audio(self, *a):
        self.audio_enabled = True

    def stop_audio(self):
        self.audio_enabled = False

    def sweep_tune(self, mhz, center=None):
        self.freq_mhz = mhz
        return True

    def request_tune(self, mhz, recenter=False):
        self.freq_mhz = mhz

    def snr_db(self):
        return 3.0


def _stand_in():
    """The family to draw the pixel font with here: Spleen itself, else a fixed-width font; None with neither."""
    for folder in (os.environ.get("GHOST_TEST_FONT_DIR"), "/usr/share/fonts/opentype/spleen"):
        if folder and os.path.isdir(folder) and not set(style.PIXEL_FAMILY.values()) <= set(QFontDatabase.families()):
            for name in sorted(os.listdir(folder)):
                if name.endswith(".otf"):
                    QFontDatabase.addApplicationFont(os.path.join(folder, name))
    families = set(QFontDatabase.families())
    if set(style.PIXEL_FAMILY.values()) <= families:
        return ""
    wanted = os.environ.get("GHOST_TEST_FONT")
    for family in ([wanted] if wanted else []) + ["Ubuntu Mono", "DejaVu Sans Mono", "Liberation Mono", "Noto Sans Mono",
                                                  QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()]:
        if family in families and QFontInfo(QFont(family)).fixedPitch():
            return family
    return None


@pytest.fixture(scope="module", params=[720, 480], ids=["1280x720", "1280x480"])
def shown(offline_layout, request, tmp_path_factory):
    stand_in = _stand_in()
    if stand_in is None:
        pytest.skip("needs Spleen or another fixed-width font to draw the page with")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("ghost-fit")))
        data.save_settings({"theme": "dark", "guided_tour_seen": True})
        folder = ghost.user_folder()
        os.makedirs(folder, exist_ok=True)
        open(os.path.join(folder, "enabled"), "w").close()         # the installer's Ghost hunt switch file
        gt.save_state(folder, dict(gt.default_state(), explained=True))
        radios = _Radios()
        patch.setattr(radio_snapshot, "capture", radios.capture)
        patch.setattr(gt, "sweep_snr", lambda engine, mhz: 3.0)
        patch.setattr(gt, "capture_stations", lambda engine, sweep, seen, pass_no, last_fft, now, remembered=None: last_fft)
        for family in style.PIXEL_FAMILY.values() if stand_in else ():
            QFont.insertSubstitution(family, stand_in)
        qt = QApplication.instance()
        win = app.build_window()
        win.resize(1280, request.param)
        win.show()
        qt.processEvents()
        if ghost.TAB not in win.names:
            pages = list(win.pages)
            patch.setattr(data, "tab_names", lambda *a, **k: pages)
            win.rebuild_tabs()
            qt.processEvents()
        win.ask = lambda *a, **k: True
        win.sdr_sync = lambda: None
        win.pages["SDR"] = types.SimpleNamespace(sdr=_Engine(), remember_ghost_stations=lambda pending: True)
        win.tabs.setCurrentIndex(list(win.names).index(ghost.TAB))
        for _ in range(5):
            qt.processEvents()
        win.resize(1280, request.param)
        qt.processEvents()
        assert (win.width(), win.height()) == (1280, request.param)
        page = win.pages[ghost.TAB]
        page.ghost_timer.stop()                                    # readings are taken here, one at a time
        try:
            spleen = QFontMetrics(style.pixel_font(16)).horizontalAdvance("M" * 10) == 80
            yield types.SimpleNamespace(win=win, page=page, radios=radios, height=request.param, spleen=spleen)
        finally:
            page.ghost_release_sweep()
            offline_layout(win)
            for family in style.PIXEL_FAMILY.values() if stand_in else ():
                QFont.removeSubstitutions(family)
            style.switch(qt, None, "dark", save=False)


def _settle():
    qt = QApplication.instance()
    for _ in range(4):
        qt.processEvents()


def _layout(page, mode):
    for _ in range(4):
        if page.ghost_state()["layout"] == mode:
            return
        page.ghost_layout(1)
    raise AssertionError(mode)


def _use(shown, tools, main=None, mode="focus", drawer=False):
    page = shown.page
    page.ghost_open("drawer", False)
    for _ in range(2):
        for tool in [t for t in page.ghost_state()["active"] if t not in tools]:
            if len(page.ghost_state()["active"]) > 1:
                page.ghost_set_tool(tool, False)
        for tool in tools:
            page.ghost_set_tool(tool, True)
    assert sorted(page.ghost_state()["active"]) == sorted(tools)
    _layout(page, mode)
    page.ghost_set_main(main or tools[0])
    st = page.ghost_internal
    if st["sweep"] is not None:                                    # a sweep under way, with stations caught
        st["sweep"].update(phase="hop", freq=98.4, vu=0.4, recent=[88.6, 104.3, 97.4, 101.7, 90.3])
        st["stations"].update({88.6: (24.0, 2, 1), 97.4: (33.0, 3, 1), 101.7: (29.0, 1, 1), 104.3: (18.0, 2, 1)})
    page.ghost_tick()
    page.ghost_tick()
    if drawer:
        page.ghost_open("drawer", True)
    _settle()


def _box(e):
    return QRect(e["x"], e["y"], max(1, e["w"]), e["px"])


def _plain(text):
    return " ".join(str(text).split())


def _check(shown, which="board"):
    """Draw one part of the page and check every string on it. Returns the strings, by tile."""
    page = shown.page
    ink = [e for e in page.ghost_ink(which) if e["text"].strip()]
    assert ink, "something was drawn"
    if which == "board":
        rects = {tid: QRect(*rect) for tid, rect, _big in page.ghost_placed()}
    else:
        rects = {tid: QRect(*rect) for tid, rect in page.ghost_cards()}
    tips = page.ghost_tips(which)
    whole = QRect(0, 0, page.ghost_parts[which].width(), page.ghost_parts[which].height())
    problems = []
    for e in ink:
        if e["room"] and e["w"] > e["room"]:
            problems.append(("wider than its place", e))
        home = rects.get(e["tile"], whole)
        if not home.contains(_box(e)):
            problems.append(("outside its tile", e, home.getRect()))
        if e["text"].endswith("...") and e["tile"] in tips:
            if _plain(e["text"][:-3]).lower() not in _plain(tips[e["tile"]]).lower():
                problems.append(("cut, and not whole in the tooltip", e))
    for a, b in itertools.combinations(ink, 2):
        if _box(a).intersects(_box(b)):
            problems.append(("drawn over each other", a, b))
    assert not problems, "\n".join(str(problem) for problem in problems[:6])
    by_tile = {}
    for e in ink:
        by_tile.setdefault(e["tile"], []).append(e["text"])
    return {tile: _plain(" ".join(texts)) for tile, texts in by_tile.items()}


def _fits(label):
    """Whether a label shows all of its text: every line inside its width, and all its lines inside its height."""
    rect, fm = label.contentsRect(), label.fontMetrics()
    if label.wordWrap():
        need = fm.boundingRect(QRect(0, 0, max(1, rect.width()), 10000), int(Qt.TextFlag.TextWordWrap),
                               label.text())
        return need.height() <= rect.height() + 2 and need.width() <= rect.width() + 2
    return fm.horizontalAdvance(label.text()) <= rect.width() and fm.height() <= rect.height() + 2


def _label(page, start):
    """The page's own label whose text starts so (found the way a person would, not through a hook)."""
    return next(lb for lb in page.findChildren(QLabel) if lb.isVisible() and lb.text().startswith(start))


def test_the_page_is_drawn_with_spleen_when_its_folder_is_given(shown):
    if os.environ.get("GHOST_TEST_FONT_DIR"):
        assert shown.spleen, "the device's own font was asked for, so the device's own fit is what is checked"


def _clear_of_buttons(page, label):
    box = QRect(label.mapTo(page, label.rect().topLeft()), label.size())
    assert page.rect().contains(box), (box.getRect(), page.rect().getRect())
    for button in page.findChildren(QPushButton):
        if button.isVisible():
            assert not box.intersects(QRect(button.mapTo(page, button.rect().topLeft()), button.size())), \
                button.text()


def test_the_for_fun_line_is_always_readable_in_full(shown):
    for drawer in (False, True):                                   # 'Close TOOLS' is the widest the button row gets
        _use(shown, ORIGINAL, drawer=drawer)
        label = _label(shown.page, "For fun.")
        assert label.isVisible() and label.text() == ghost.FOR_FUN
        assert "cannot detect ghosts" in label.text() and "real radio or system measurement" in label.text()
        assert _fits(label), (label.contentsRect().getRect(), label.wordWrap())
        _clear_of_buttons(shown.page, label)


def test_the_status_line_is_readable_in_full_and_so_are_the_key_hints(shown):
    _use(shown, ORIGINAL)
    status, legend = _label(shown.page, "LIVE: only what the app's radios"), _label(shown.page, ghost.LEGEND[:10])
    assert status.text().startswith("LIVE: only what the app's radios are already hearing")
    assert _fits(status), (status.text(), status.contentsRect().getRect())
    assert legend.text() == ghost.LEGEND and _fits(legend), legend.contentsRect().getRect()
    for label in (status, legend):
        _clear_of_buttons(shown.page, label)
    longest = ghost.status_text(True, "", True, "Could not save heard stations. AIO will retry.", 3599)
    status.setText(longest)                                        # recording, nothing heard, and a problem
    _settle()
    assert _fits(status), (longest, status.contentsRect().getRect())
    _clear_of_buttons(shown.page, status)
    shown.page.ghost_tick()


@pytest.mark.parametrize("tools", [ORIGINAL, EXTRA, SWEPT], ids=["original", "extra", "swept"])
def test_every_large_tile_draws_its_words_and_its_whole_note_in_room(shown, tools):
    for mode in ("focus", "solo"):
        for main in tools:
            _use(shown, tools, main, mode)
            said = _check(shown)
            tip = shown.page.ghost_tips()[main].split("\n")
            assert "REALLY" in said[main], (mode, main)
            if len(tip) > 2:                                       # this instrument has a note: it is all there
                assert tip[2] in said[main], (mode, main, tip[2], said[main])


def test_the_presences_and_static_notes_are_whole_on_the_large_tile(shown):
    _use(shown, ("presences", "static", "coldspots"), "presences")
    assert _plain(gt.FACE_NOTES["radar"]) in _check(shown)["presences"]
    _use(shown, ("presences", "static", "coldspots"), "static")
    said = _check(shown)["static"]
    assert _plain(gt.FACE_NOTES["needle"]) in said
    if shown.height == 720:
        assert "QUIET 0 dB" in said and "LOUD +12 dB" in said, "the ends of the arc are labelled, inside the face"
        ends = [e for e in shown.page.ghost_ink() if e["text"] in ("QUIET 0 dB", "LOUD +12 dB")]
        assert len(ends) == 2 and ends[0]["x"] + ends[0]["w"] < ends[1]["x"]


def test_the_cold_spots_legend_and_its_note_each_have_their_own_place(shown):
    _use(shown, ("coldspots", "energy", "presences"), "coldspots")
    said = _check(shown)["coldspots"]                              # _check fails if one is drawn over the other
    assert _plain(gt.FACE_NOTES["sky"]) in said
    assert "STRONG" in said and f"WEAK <{gt.WEAK_DBHZ:g}" in said


@pytest.mark.parametrize("tools", [ORIGINAL, EXTRA, SWEPT], ids=["original", "extra", "swept"])
def test_the_equal_layout_with_five_tools_has_room_for_every_word(shown, tools):
    _use(shown, tools, mode="equal")
    said = _check(shown)
    assert set(said) >= set(tools)
    for tool in tools:
        assert "REALLY" in said[tool], tool
    if shown.height != 720 or not shown.spleen:
        return                                                     # the short screen has no room for the faces
    if "signals" in tools:
        assert "WI-FI" in said["signals"] and "BLUETOOTH" in said["signals"], "not an empty well"
        assert "SIGNALS RECEIVED" not in said["signals"]
    if "visitors" in tools:
        assert not re.search(r"AND \d+ MORE", said["visitors"]) or "FIRST HEARD" in said["visitors"], \
            "the log never collapses to 'AND 5 MORE' alone"
    if "static" in tools:
        assert _plain(gt.FACE_NOTES["needle"]) in said["static"]
    if "coldspots" in tools:
        assert _plain(gt.FACE_NOTES["sky"]) in said["coldspots"] and "STRONG" in said["coldspots"]


def test_tools_whose_radio_is_off_say_so_in_room(shown):
    shown.radios.sdr = shown.radios.gps = False
    sdr_panel = shown.win.pages["SDR"]
    shown.win.pages["SDR"] = types.SimpleNamespace(sdr=None)
    try:
        tools = ("static", "spiritbox", "coldspots", "energy", "presences")
        for mode, main in (("focus", "static"), ("focus", "spiritbox"), ("equal", "static"), ("solo", "coldspots")):
            _use(shown, tools, main, mode)
            assert shown.page.ghost_state()["tools"]["static"]["state"] == "prompt"
            said = _check(shown)
            assert "nothing is being measured" in said[main] or "Press" in said[main]
            assert "never switches it on by itself" in said[main] or shown.height == 480
    finally:
        shown.radios.sdr = shown.radios.gps = True
        shown.win.pages["SDR"] = sdr_panel


def test_the_spirit_box_face_shows_the_channel_and_spaces_its_caught_rows(shown):
    _use(shown, SWEPT, "spiritbox", "solo")
    assert shown.page.ghost_sweeping()
    assert shown.page.ghost_state()["tools"]["spiritbox"]["readout"] == "98.4 MHz"
    ink = [e for e in shown.page.ghost_ink() if e["tile"] == "spiritbox"]
    assert any(e["text"] == "98.4 MHz" and e["px"] >= 32 for e in ink), "the channel, large, not dashes"
    assert not any("-- -- --" in e["text"] for e in ink)
    caught = sorted((e for e in ink if re.fullmatch(r"\d+\.\d{3} MHz", e["text"]) and e["px"] == 24),
                    key=lambda e: e["y"])
    if shown.height == 720:
        assert len(caught) >= 3
        assert not any(e["text"].endswith("...") for e in ink), "nothing on the large tile is cut"
    for a, b in zip(caught, caught[1:]):
        assert b["y"] - a["y"] >= 24 + 4, "24-pixel rows with clear space between them"
    _check(shown)


def test_static_reads_against_each_frequency_while_the_spirit_box_sweeps(shown):
    _use(shown, SWEPT, "static")
    assert shown.page.ghost_sweeping()
    reading = next(r for r in shown.page.ghost_internal["shown"] if r["id"] == "static")
    assert gt.STATIC_SWEEP_NOTE in reading["why"]
    assert len(shown.page.ghost_internal["memory"]["floor"]) >= 1


def test_the_tools_board_keeps_every_word_inside_its_card(shown):
    for tools in (ORIGINAL, EXTRA):
        _use(shown, tools, drawer=True)
        said = _check(shown, "tools")
        for t in gt.TOOLS:
            assert t["name"] in said[t["id"]]
            if shown.spleen:                                       # on the device every card says all of both
                assert _plain(t["reads"].upper()) in said[t["id"]], (t["id"], said[t["id"]])
                assert _plain(gt.needs_chip(t["id"], shown.page.ghost_internal["sources"])[0]) in said[t["id"]], t["id"]
                assert "..." not in said[t["id"]]
    shown.page.ghost_set_tool("stations", True)                    # a sixth: refused, and the board says why
    _settle()
    said = _check(shown, "tools")
    assert "Switch one off first" in said[None]
    shown.page.ghost_open("drawer", False)


@pytest.mark.parametrize("step", [0, 1, 2], ids=["hero", "instruments", "keys"])
def test_every_intro_step_is_whole_above_its_button_and_enter_moves_on(shown, step):
    """On the 1280x480 screen step 2's eleven cards and step 3's last rows used to run on under the Next button."""
    page = shown.page
    _use(shown, ORIGINAL)
    page.ghost_open("explainer", True)
    try:
        _settle()
        button = next(b for b in page.findChildren(QPushButton) if b.isVisible() and b.text() == "Next")
        for _ in range(step):
            QTest.keyClick(button, Qt.Key.Key_Return)              # the keyboard's way on, from the button itself
            _settle()
        assert page.ghost_internal["step"] == step
        assert button.text() == ("Next" if step < 2 else gt.INTRO_BUTTON)
        page.ghost_internal["intro_t"] -= 60                       # past the cards' one-off entrance
        _settle()
        said = _check(shown, "intro")[None]                        # nothing outside the intro, nothing overlapping
        intro = page.ghost_parts["intro"]
        intro_box = QRect(intro.mapTo(page, intro.rect().topLeft()), intro.size())
        button_box = QRect(button.mapTo(page, button.rect().topLeft()), button.size())
        assert button.isVisible() and button.isEnabled() and page.rect().contains(button_box), button_box.getRect()
        assert button_box.top() >= intro_box.bottom(), "the button is under the intro, never over its words"
        if step == 1:
            assert gt.INTRO_TITLE in said
            for group, names in gt.grouped_cards():
                assert group in said and names, group
            cards = gt.cards()
            assert len(cards) == len(gt.TOOLS)
            for name, reads, _needs in cards:
                assert name in said, name
                if shown.spleen:                                   # on the device every card says its whole line
                    assert _plain(reads) in said, (name, reads)
            if shown.spleen:
                assert "..." not in said
        if step == 2:
            for key, what in gt.KEY_GUIDE:
                assert what.upper() in said, key
            assert "PRESS " + gt.INTRO_BUTTON.upper() + " TO START." in said
        QTest.keyClick(button, Qt.Key.Key_Return)
        _settle()
        if step < 2:
            assert page.ghost_internal["step"] == step + 1 and page.ghost_state()["explainer"]
        else:
            assert not page.ghost_state()["explainer"], "Enter on the last step begins"
    finally:
        page.ghost_open("explainer", False)
        _settle()


def test_the_short_intro_forms_fit_the_room_the_480_screen_leaves():
    assert gd.INTRO_SHORT > 205, "the intro is about 205px high on the 1280x480 screen"
    cols = gd.group_rows(1232, 155, [5, 2, 4])
    assert [len(rows) for _head, rows in cols] == [5, 2, 4]
    for head, rows in cols:
        assert head[1] == 0 and rows[0][1] >= head[1] + head[3]
        assert all(b[1] >= a[1] + a[3] for a, b in zip(rows, rows[1:])), "rows never touch"
        assert all(r[3] >= gd.INTRO_ROW for r in rows) and rows[-1][1] + rows[-1][3] <= 155
    assert cols[0][1][0][2] >= 8 + 11 * 8 + 12 + 34 * 8 + 8, "room for the longest name and the longest line"
    short = gd.keys_layout(205, 5)
    assert short["rows"][0] >= short["title"] + 24 and short["foot"] + 16 <= 205
    assert all(b - a >= short["chip"] + 2 for a, b in zip(short["rows"], short["rows"][1:]))
    assert short["foot"] >= short["rows"][-1] + short["chip"] and short["chip"] >= 18
    tall = gd.keys_layout(445, 5)
    assert tall["title"] == 30 and tall["rows"][:2] == [86, 130] and tall["chip"] == 28, "unchanged on the tall screen"


def test_every_tools_card_shows_the_key_that_switches_it_and_that_key_works(shown):
    page = shown.page
    _use(shown, ("energy",), drawer=True)
    chips = {e["tile"]: e["text"] for e in page.ghost_ink("tools")
             if e["tile"] and e["room"] == gd.CHIP and e["px"] == 16}
    assert chips == gt.TOOL_KEYS, "each chip shows the card's real key (the eleventh used to say '11')"
    assert chips["signals"] == "S" and chips["stations"] == "N"
    legend = _label(page, "1-9 N S")
    assert legend.text() == ghost.TOOLS_LEGEND and _fits(legend), "the hints are the board's own keys while it is open"
    _clear_of_buttons(page, legend)
    for tool_id in ("signals", "stations", "arrivals"):
        key = getattr(Qt.Key, "Key_" + gt.TOOL_KEYS[tool_id])
        QTest.keyClick(page, key)
        _settle()
        assert tool_id in page.ghost_state()["active"], tool_id
        QTest.keyClick(page, key)
        _settle()
        assert tool_id not in page.ghost_state()["active"], tool_id
    page.ghost_open("drawer", False)
    _settle()
    assert _label(page, ghost.LEGEND[:10]).text() == ghost.LEGEND
    QTest.keyClick(page, Qt.Key.Key_S)                             # only a TOOLS key: nothing on the dashboard
    _settle()
    assert page.ghost_state()["active"] == ["energy"] and not page.ghost_state()["drawer"]
