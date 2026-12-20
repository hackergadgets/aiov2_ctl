"""
The Ghost hunt tools: which there are, what each reads and says, which are switched on, and what a session
keeps of them. Plain Python: no display, no QApplication, no radio.

    python3 -m unittest discover -s tests
"""
import inspect
import json
import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops_gui import ghost, ghost_draw, ghost_tools as gt  # noqa: E402

BANNED = ("detected", "confirmed", "proof", "metre", "meter away", "direction", "behind you", "someone", "person",
          "spirit is", "entity", "haunt")
SDR = {"floor": -42.0, "seed": 123457, "mhz": 98.0}
SENSE = {"db": 7.4, "state": "movement", "links": 2}
GPS = {"sats": [[10.0, 40.0, 41.0], [200.0, 15.0, 18.5], [90.0, 70.0, 24.9]], "live": True}


def heard(wifi=(), bt=()):
    return {"wifi": [{"id": f"aa:bb:cc:dd:ee:{i:02x}", "rssi": v} for i, v in enumerate(wifi)],
            "bt": [{"id": f"11:22:33:44:55:{i:02x}", "rssi": v} for i, v in enumerate(bt)]}


def history_of(*readings):
    h = []
    for i, r in enumerate(readings):
        ghost.remember(h, ghost.make_frame(r, 1000.0 + i))
    return h


def all_readings(sources, history=None, memory=None, now=1001.0):
    history = history or history_of(heard([-50, -60], [-70]), heard([-52, -61], [-70, -80]))
    frame = history[-1]
    return gt.readings(gt.IDS, ghost.instruments(history), ghost.details(history),
                       ghost.heard_strengths(frame["bands"]), frame["ids"].get("bt"), sources,
                       memory or gt.new_memory(), now)


EVERYTHING_ON = {"sense": SENSE, "sdr": SDR, "gps": GPS}


class ToolListTests(unittest.TestCase):
    def test_the_first_four_are_the_original_meters(self):
        self.assertEqual(len(gt.IDS), 11)
        self.assertEqual(len(set(gt.IDS)), 11)
        self.assertEqual([gt.BY_ID[i]["name"] for i in gt.FIRST_FOUR], list(ghost.INSTRUMENTS))
        self.assertEqual([t["name"] for t in gt.TOOLS[4:]],
                         ["VISITORS", "DISTURBANCE", "STATIC", "SPIRIT BOX", "COLD SPOTS", "STATIONS", "SIGNALS"])

    def test_every_tool_has_a_picture_the_tab_can_draw(self):
        source = inspect.getsource(ghost.build)
        for t in gt.TOOLS:
            self.assertIn(f'"{t["kind"]}": draw_{t["kind"]}', source, t["id"])

    def test_the_tools_that_need_something_say_so_in_the_drawer(self):
        self.assertEqual(gt.drawer_label("energy", True), "[ON] ENERGY")
        self.assertEqual(gt.drawer_label("static", False), "[  ] STATIC   (needs the SDR on)")
        self.assertIn("needs Sense watching", gt.drawer_label("disturbance", False))
        for t in gt.TOOLS:
            self.assertTrue(t["about"].endswith("."))

    def test_the_explainer_is_word_for_word(self):
        self.assertEqual(gt.EXPLAINER, "This is theatre. The numbers are real. The ghosts are not.")
        self.assertEqual(gt.HERO, ("This is theatre.", "The numbers are real.", "The ghosts are not."))
        self.assertIn("never switches a radio on by itself", gt.EXPLAINER_MORE)
        self.assertIn("not evidence", gt.EXPLAINER_MORE)


class FirstScreenTests(unittest.TestCase):
    def test_there_is_a_card_for_each_tool_in_a_few_words_not_sentences(self):
        cards = gt.cards()
        self.assertEqual([c[0] for c in cards], [t["name"] for t in gt.TOOLS])
        for name, reads, needs in cards:
            self.assertLessEqual(len(reads), 36, reads)
            self.assertLessEqual(len(reads.split()), 7, reads)
            self.assertEqual(reads, reads.upper())
            self.assertFalse(reads.endswith("."))
            self.assertIn(needs, gt.CARD_NEEDS.values())
        by = {c[0]: c for c in cards}
        self.assertEqual(by["ENERGY"][2], "ALWAYS READY")
        self.assertEqual(by["STATIC"][1:], ("RADIO NOISE, NOT MAGNETISM", "NEEDS THE SDR ON"))
        self.assertIn("NOT COLD", by["COLD SPOTS"][1])
        self.assertIn("FM STATION", by["SPIRIT BOX"][1])

    def test_the_first_screen_keeps_its_promises_in_one_line(self):
        for words in ("ONLY LISTENS", "NEVER SWITCHES A RADIO ON", "FOR FUN, NOT EVIDENCE"):
            self.assertIn(words, gt.INTRO_FOOT)
        self.assertEqual(gt.INTRO_TITLE, "WHAT EACH INSTRUMENT REALLY READS")
        source = inspect.getsource(ghost.build)
        for used in ("gt.HERO", "gt.cards()", "gt.INTRO_FOOT", "gt.INTRO_TITLE", "gd.intro_stage(", "gd.intro_layout("):
            self.assertIn(used, source)

    def test_every_face_has_its_own_words_and_none_borrows_a_brand(self):
        for t in gt.TOOLS:
            self.assertIn(t["kind"], gt.FACE_NOTES)
        self.assertIn("BEARING IS ARBITRARY", gt.FACE_NOTES["radar"])
        self.assertIn("STRENGTH JUST CHANGED", gt.FACE_NOTES["radar"])
        self.assertIn("NOT A MAGNETIC FIELD", gt.FACE_NOTES["needle"])
        self.assertIn("NOT RECORDED", gt.FACE_NOTES["sky-unplaced"])
        everything = " ".join(list(gt.FACE_NOTES.values()) + [t["about"] + t["reads"] for t in gt.TOOLS]).lower()
        for brand in ("k-ii", "k2", "kii", "mel meter", "ovilus", "sb7", "sb-7", "rem pod", "ghost box", "geiger"):
            self.assertNotIn(brand, everything)


class SoundTests(unittest.TestCase):
    def test_the_tick_sound_is_off_unless_switched_on_and_only_for_a_live_jump(self):
        off, on = gt.default_state(), dict(gt.default_state(), sound=True)
        self.assertFalse(gt.wants_tick(off, ["energy"]))
        self.assertTrue(gt.wants_tick(on, ["energy"]))
        self.assertFalse(gt.wants_tick(on, []), "a quiet room is silent")
        self.assertFalse(gt.wants_tick(on, ["energy"], replaying=True))
        self.assertEqual(gt.sound_label(off), "Tick sound: off  (M)")
        self.assertEqual(gt.sound_label(on), "Tick sound: on  (M)")
        self.assertIn("Key_M", inspect.getsource(ghost.build))


class HonestyTests(unittest.TestCase):
    def every_case(self):
        quiet = history_of({"wifi": [], "bt": []})
        return (all_readings(EVERYTHING_ON) + all_readings({}) + all_readings({}, quiet)
                + all_readings({"sense": dict(SENSE, state="calibrating"), "gps": dict(GPS, live=False)})
                + [gt.prompt(i) for i in gt.IDS if gt.BY_ID[i]["needs"]])

    def test_every_reading_always_has_its_really_caption_in_full_and_short(self):
        for r in self.every_case():
            self.assertTrue(r["really"].startswith("Really: "), r)
            self.assertTrue(r["short"].startswith("Really: "), r)
            self.assertGreater(len(r["really"]), 30)
            self.assertLessEqual(len(r["short"]), 130, r["short"])

    def test_no_wording_claims_anything_was_found_or_places_anyone(self):
        texts = [gt.EXPLAINER, gt.EXPLAINER_MORE] + list(gt.PROMPTS.values()) + [t["about"] for t in gt.TOOLS]
        for r in self.every_case():
            texts += [r["really"], r["short"], r["says"], r["readout"]]
        for words in gt.SAYS.values():
            texts += list(words)
        for text in texts:
            for bad in BANNED:
                self.assertNotIn(bad, text.lower(), text)

    def test_the_captions_say_what_the_design_promised(self):
        by = {r["id"]: r for r in all_readings(EVERYTHING_ON)}
        self.assertIn("radio noise at 98.000 MHz, not a magnetic field", by["static"]["really"])
        self.assertIn("SDR radio noise at 98.000 MHz", by["static"]["short"])
        self.assertIn("not magnetism", by["static"]["short"])
        self.assertIn("sweeping the FM broadcast band", by["spiritbox"]["really"])
        self.assertIn("never switches it on by itself", by["spiritbox"]["really"])
        self.assertIn("not a voice", by["spiritbox"]["short"])
        self.assertIn("Nobody is speaking", by["spiritbox"]["short"])
        self.assertIn("not temperature", by["coldspots"]["really"])
        self.assertIn("not temperature", by["coldspots"]["short"])
        self.assertIn("Sense page", by["disturbance"]["really"])
        self.assertIn("changing its random address", by["visitors"]["really"])

    def test_no_reading_holds_an_address(self):
        for r in self.every_case():
            self.assertIsNone(ghost.ADDRESS.search(json.dumps(r)))
            self.assertNotIn("11:22", json.dumps(r))

    def test_the_spirit_box_catches_a_station_never_a_voice(self):
        # No word list any more: a real ghost box catches a real FM station, and nobody is speaking.
        box = {r["id"]: r for r in all_readings(EVERYTHING_ON)}["spiritbox"]
        for text in (box["really"], box["short"], box["says"]):
            for banned in ("word", "list", "transcript", "voice from"):
                self.assertNotIn(banned, text.lower(), text)
        self.assertIn("not a voice", box["short"])
        self.assertIn("draw_spiritbox", inspect.getsource(ghost.build))


class NeverSwitchesAnythingTests(unittest.TestCase):
    def test_with_a_radio_off_each_tool_gives_a_calm_prompt_and_no_reading(self):
        by = {r["id"]: r for r in all_readings({"sense": None, "sdr": None, "gps": None})}
        for tool_id, words in (("static", "Turn on the SDR to use this"), ("spiritbox", "Turn on the SDR to use this"),
                               ("disturbance", "Open Sense and start watching to use this."),
                               ("coldspots", "Turn on GPS to use this")):
            r = by[tool_id]
            self.assertEqual((r["state"], r["value"], r["says"], r["readout"]), ("prompt", 0.0, "waiting", "--"))
            self.assertIn(words, r["really"])
            self.assertIn("never switches it on by itself", r["really"])
            self.assertTrue(r["really"].startswith("Really: nothing is being measured."))
            self.assertEqual(r["short"], r["really"], "the full prompt now fits; no trimmed short")
            self.assertIn("never switches it on by itself", r["short"])
        self.assertEqual(gt.visitors(None, gt.new_memory(), 0.0)["state"], "prompt")
        for tool_id in gt.FIRST_FOUR:
            self.assertEqual(by[tool_id]["state"], "ok")

    def test_no_ghost_module_runs_a_command_or_switches_or_tunes_anything(self):
        for module in (ghost, gt, ghost_draw):
            with open(module.__file__, encoding="utf-8") as f:
                source = f.read()
            for bad in ("subprocess", "os.system", "Popen", "set_rail", "toggle_rail", "aiov2_ctl.py", "start_scan",
                        "requests", "urllib", "socket", "sdr_on", "gps_on", ".activate(", ".start(1",
                        "read_panadapter", "watch_only"):
                self.assertNotIn(bad, source, f"{bad} in {module.__name__}")

    def test_reading_the_sources_only_looks_and_calls_nothing_on_a_radio(self):
        touched = []

        class Engine:                                   # the SDR engine: anything but looking is a failure
            def __getattribute__(self, name):
                touched.append(name)
                if name == "spectrum":
                    return [-40.0, -41.0, -42.0, -43.0, -44.0]
                if name == "freq_mhz":
                    return 145.5
                raise AttributeError(name)

        class Timer:
            def isActive(self):
                return True

        class Win:
            pages = {"SDR": type("Panel", (), {"sdr": Engine()})()}
            wifi_panel = type("W", (), {"sense": type("S", (), {
                "timer": Timer(), "engine": type("E", (), {"db": 3.25, "state": "quiet", "links": {"a": 1}})()})()})()
            gps_widget = type("G", (), {"live": type("L", (), {"gps": object(), "sky": type("K", (), {"sats": [
                {"PRN": 3, "az": 10, "el": 20, "ss": 30}, {"PRN": 4, "az": 1, "el": 2, "ss": 0}, "junk"]})()})()})()
        out = gt.read_sources(Win())
        self.assertEqual(sorted(set(touched)), ["active", "freq_mhz", "last_error", "last_fft_success_time", "spectrum"])
        self.assertEqual(out["sdr"], {"floor": -43.0, "mhz": 145.5})
        self.assertEqual(out["sense"], {"db": 3.25, "state": "quiet", "links": 1})
        self.assertEqual(out["gps"], {"sats": [[10, 20, 30.0]], "live": True})

    def test_a_source_that_is_not_running_is_none(self):
        class Timer:
            def isActive(self):
                return False

        class Win:
            pages = {"SDR": type("Panel", (), {"sdr": None})()}       # the SDR page is there, the SDR is off
            wifi_panel = type("W", (), {"sense": type("S", (), {"timer": Timer(), "engine": object()})()})()
            gps_widget = type("G", (), {"live": type("L", (), {"gps": None, "sky": type("K", (), {"sats": []})()})()})()
        self.assertEqual(gt.read_sources(Win()), {"sense": None, "sdr": None, "gps": None})
        self.assertEqual(gt.read_sources(object()), {"sense": None, "sdr": None, "gps": None})
        empty = type("Win", (), {"pages": {"SDR": type("P", (), {"sdr": type("E", (), {"spectrum": [], "freq_mhz": 98.0})()})()}})()
        self.assertIsNone(gt.read_sources(empty)["sdr"], "an SDR with no spectrum yet gives nothing")

    def test_the_sources_are_only_read_when_a_tool_that_is_on_needs_them(self):
        self.assertFalse(gt.needs_sources(list(gt.FIRST_FOUR) + ["visitors"]))
        for tool_id in ("disturbance", "static", "spiritbox", "coldspots"):
            self.assertTrue(gt.needs_sources(["energy", tool_id]))
        self.assertIn("radio_snapshot.ghost_sources(snapshot) if extra else {}", inspect.getsource(ghost.build))


class NewToolTests(unittest.TestCase):
    def test_visitors_counts_bluetooth_devices_first_heard_in_the_last_minute(self):
        m = gt.new_memory()
        self.assertEqual(gt.visitors({"a", "b"}, m, 100.0)["readout"], "0 new", "what was already there is no newcomer")
        r = gt.visitors({"a", "b", "c"}, m, 110.0)
        self.assertEqual((r["readout"], r["data"]["ages"]), ("1 new", [0.0]))
        r = gt.visitors({"a", "d", "e"}, m, 130.0)
        self.assertEqual((r["readout"], r["data"]["ages"]), ("3 new", [0.0, 0.0, 20.0]))
        self.assertEqual(r["value"], 0.5)
        self.assertIn("3 Bluetooth devices heard for the first time in the last 60 s (3 since this tab opened)", r["really"])
        r = gt.visitors({"a"}, m, 175.0)
        self.assertEqual(r["readout"], "2 new", "one has aged past a minute")
        self.assertEqual(gt.visitors(set(), m, 400.0)["readout"], "0 new")
        self.assertIn("1 Bluetooth device first heard", gt.visitors({"z"}, m, 401.0)["short"])

    def test_visitors_memory_is_bounded(self):
        m = gt.new_memory()
        gt.visitors(set(), m, 0.0)
        gt.visitors({f"id{i}" for i in range(gt.VISITOR_MOST + 50)}, m, 1.0)
        self.assertEqual(len(m["first"]), gt.VISITOR_MOST)

    def test_disturbance_is_the_sense_pages_score_and_hatched_while_it_learns(self):
        r = gt.disturbance(SENSE)
        self.assertEqual((r["readout"], r["value"], r["unsure"]), ("7.4 dB", 0.37, False))
        self.assertIn("7.4 dB over its learned calm level (2 links)", r["really"])
        learning = gt.disturbance({"db": 0.0, "state": "calibrating", "links": 1})
        self.assertEqual((learning["readout"], learning["unsure"], learning["says"]), ("--", True, "learning the room"))
        self.assertEqual(gt.disturbance({"db": 99.0, "state": "movement", "links": 1})["value"], 1.0)

    def test_static_is_the_noise_floor_over_its_quietest_at_this_frequency(self):
        m = gt.new_memory()
        self.assertEqual(gt.static(dict(SDR, floor=-42.0), m)["readout"], "+0.0 dB")
        r = gt.static(dict(SDR, floor=-36.0), m)
        self.assertEqual((r["readout"], r["value"], r["data"]),
                         ("+6.0 dB", 0.5, {"rise": 6.0, "mhz": 98.0, "full": gt.STATIC_FULL_DB}))
        self.assertEqual(gt.static(dict(SDR, floor=-45.0), m)["readout"], "+0.0 dB", "a new quietest")
        self.assertEqual(gt.static(dict(SDR, floor=-33.0), m)["value"], 1.0)
        self.assertEqual(gt.static(dict(SDR, floor=-20.0, mhz=433.92), m)["readout"], "+0.0 dB",
                         "another frequency has another floor")
        self.assertIn("433.920 MHz", gt.static(dict(SDR, floor=-20.0, mhz=433.92), m)["really"])

    def test_noise_floor_comes_only_from_the_numbers_given(self):
        self.assertEqual(gt.noise_floor([5, 1, 4, 2, 3, float("nan"), "x", True]), 2.0)
        self.assertIsNone(gt.noise_floor([]))
        self.assertIsNone(gt.noise_floor(None))
        self.assertFalse(hasattr(gt, "noise_seed"), "the noise seed only fed the old word dial; it is retired")
        self.assertFalse(hasattr(gt, "pick"), "pick() only fed the old word dial; it is retired")

    def test_the_spirit_box_reads_the_caught_frequency_vu_and_recent_list(self):
        # SDR off -> the calm prompt, no auto-start.
        self.assertEqual(gt.spiritbox_live(None, None)["state"], "prompt")
        # SDR on, sweeping (no hold): the channel it is passing, the level from the VU.
        hop = gt.spiritbox_live(SDR, {"phase": "hop", "freq": 98.0, "vu": 0.25, "recent": []})
        self.assertEqual((hop["readout"], hop["value"], hop["data"]["held"]), ("98.0 MHz", 0.25, False))
        self.assertEqual(hop["data"]["mhz"], 98.0)
        self.assertIn("sweeping the FM band", hop["says"])
        # SDR on, holding a caught station: the frequency large, and it in the recent list.
        hold = gt.spiritbox_live(SDR, {"phase": "hold", "freq": 98.4, "vu": 0.8, "recent": [98.4, 99.5]})
        self.assertEqual((hold["readout"], hold["value"], hold["data"]["held"]), ("98.400 MHz", 0.8, True))
        self.assertEqual(hold["data"]["recent"], [98.4, 99.5])
        self.assertIn("98.400", hold["short"])
        self.assertIn("not a voice", hold["short"])
        # the recent list is cut to RECENT_WORDS newest, numbers only
        many = gt.spiritbox_live(SDR, {"phase": "hold", "freq": 90.0, "recent": list(range(90, 100))})
        self.assertEqual(len(many["data"]["recent"]), gt.RECENT_WORDS)

    def test_cold_spots_are_weak_satellites_and_stale_sky_is_marked(self):
        r = gt.coldspots(GPS)
        self.assertEqual((r["readout"], r["unsure"]), ("2 of 3", False))
        self.assertAlmostEqual(r["value"], 0.667, places=3)
        self.assertIn("3 GPS satellites heard; 2 are weak (under 25 dB-Hz)", r["really"])
        stale = gt.coldspots(dict(GPS, live=False))
        self.assertTrue(stale["unsure"])
        self.assertIn("not live", stale["really"])
        self.assertIn("Not live", stale["short"])
        self.assertEqual(gt.coldspots({"sats": [], "live": True})["state"], "prompt")
        self.assertIn("1 GPS satellite heard; 1 is weak", gt.coldspots({"sats": [[1, 2, 3.0]], "live": True})["really"])

    def test_the_four_ported_meters_show_their_real_number_large(self):
        by = {r["id"]: r for r in all_readings({})}
        self.assertEqual(by["energy"]["readout"], "1.0 dB")
        self.assertEqual(by["presences"]["readout"], "4")
        self.assertEqual(by["presences"]["data"]["heard"]["wifi"], [0.686, 0.557])
        self.assertEqual((by["arrivals"]["readout"], by["arrivals"]["data"]), ("+1 -0", {"came": 1, "went": 0}))
        self.assertEqual((by["stillness"]["readout"], by["stillness"]["unsure"]), ("00:00", False))
        steady = history_of(heard([-50]), heard([-50]), heard([-50]))
        still = {r["id"]: r for r in all_readings({}, steady)}["stillness"]
        self.assertEqual((still["readout"], still["unsure"]), (">00:02", True))
        self.assertIn("at least 2 s", still["short"])
        for name, meter in zip(ghost.INSTRUMENTS, ghost.instruments(steady)):
            self.assertEqual(still["really"] if name == "STILLNESS" else meter["really"], meter["really"])

    def test_energy_and_static_carry_their_real_db_scale_for_honest_lamp_and_arc_labels(self):
        by = {r["id"]: r for r in all_readings({"sdr": SDR})}
        self.assertEqual(by["energy"]["data"].get("full"), ghost.ENERGY_FULL_DB)
        self.assertIn("db", by["energy"]["data"])
        self.assertEqual(by["static"]["data"].get("full"), gt.STATIC_FULL_DB)
        kept = gt.clean(gt.for_session(by["energy"]))      # the scale survives a session round trip
        self.assertEqual(kept["data"].get("full"), ghost.ENERGY_FULL_DB)

    def test_with_nothing_received_the_four_say_so(self):
        for r in all_readings({}, history_of({"wifi": [], "bt": []}))[:4]:
            self.assertEqual((r["says"], r["readout"], r["really"]), ("silence", "silence", ghost.NOTHING_REALLY))


class SwitchingTests(unittest.TestCase):
    def test_it_starts_with_the_four_original_meters_and_the_explainer_unseen(self):
        self.assertEqual(gt.default_state(), {"active": list(gt.FIRST_FOUR), "main": "energy", "explained": False,
                                              "sound": False, "layout": "focus",
                                              "sweep": {"rate_ms": 200, "direction": 1, "linger_s": 1.0}})

    def test_whatever_a_file_held_becomes_a_sound_state(self):
        for junk in (None, 7, [], {"active": "energy"}, {"active": [], "main": 3}, {"active": [None, "nope"]}):
            s = gt.normalise(junk)
            self.assertTrue(s["active"] and s["main"] in s["active"], junk)
        s = gt.normalise({"active": ["static", "static", "bogus", "energy"], "main": "bogus", "explained": 1})
        self.assertEqual(s, {"active": ["static", "energy"], "main": "static", "explained": False, "sound": False,
                             "layout": "focus", "sweep": gt.sweep_config(None)})
        self.assertFalse(gt.normalise({"sound": "yes"})["sound"], "only a plain true switches the sound on")
        self.assertEqual(len(gt.normalise({"active": list(gt.IDS)})["active"]), gt.MOST_ACTIVE)

    def test_tools_switch_on_and_off_live(self):
        s, why = gt.toggle(gt.default_state(), "static")
        self.assertEqual((s["active"][-1], why), ("static", ""))
        s, why = gt.toggle(s, "energy")
        self.assertEqual((s["active"], s["main"], why), (["presences", "arrivals", "stillness", "static"], "presences", ""))
        self.assertEqual(gt.toggle(s, "nope")[1], "There is no such tool.")

    def test_at_most_five_at_once_and_one_always_stays(self):
        s, _ = gt.toggle(gt.default_state(), "visitors")
        again, why = gt.toggle(s, "static")
        self.assertEqual(again, s)
        self.assertEqual(why, "5 tools at once is the most that fits. Switch one off first.")
        one = gt.normalise({"active": ["static"]})
        self.assertEqual(gt.toggle(one, "static"), (one, "One tool always stays on."))

    def test_a_tap_on_a_small_tile_swaps_it_with_the_main_one(self):
        s = gt.default_state()
        self.assertEqual(gt.minis(s), ["presences", "arrivals", "stillness"])
        ui = {"expanded": False}
        s2, ui2 = gt.tapped(s, ui, 1)
        self.assertEqual((s2["main"], gt.minis(s2), ui2), ("arrivals", ["presences", "energy", "stillness"], ui))
        self.assertEqual(gt.tapped(s, ui, 7), (s, ui))
        self.assertEqual(gt.tapped(s, ui, None), (s, ui))
        self.assertEqual(gt.set_main(s, "static"), s, "a tool that is off cannot be the main tile")

    def test_a_tap_on_the_main_tile_grows_it_and_esc_closes_things_innermost_first(self):
        s = gt.default_state()
        _, ui = gt.tapped(s, {"expanded": False}, "main")
        self.assertTrue(ui["expanded"])
        self.assertEqual(gt.tapped(s, ui, 0)[0], s, "no small tiles to tap while it is expanded")
        self.assertFalse(gt.tapped(s, ui, "main")[1]["expanded"])
        self.assertFalse(gt.tapped(gt.normalise({"active": ["energy"]}), {"expanded": False}, "main")[1]["expanded"])
        ui = {"explainer": True, "sessions": True, "drawer": True, "expanded": True}
        closed = []
        while True:
            ui, done = gt.escape(ui)
            if not done:
                break
            closed.append([k for k, v in ui.items() if v])
        self.assertEqual(closed, [["sessions", "drawer", "expanded"], ["drawer", "expanded"], ["expanded"], []])

    def test_the_layout_mode_cycles_and_is_kept(self):
        self.assertEqual(gt.LAYOUT_MODES, ("focus", "equal", "solo"))
        self.assertEqual(gt.default_state()["layout"], "focus", "today's look is the start")
        self.assertEqual(gt.layout_of({}), "focus", "an unknown layout reads as focus")
        self.assertEqual(gt.layout_of({"layout": "bogus"}), "focus")
        self.assertEqual([gt.next_layout(m) for m in ("focus", "equal", "solo")], ["equal", "solo", "focus"])
        self.assertEqual(gt.next_layout("focus", -1), "solo", "it steps backwards too")
        s = gt.default_state()
        for want in ("equal", "solo", "focus"):                              # L walks round the loop
            s = gt.cycle_layout(s)
            self.assertEqual(s["layout"], want)
        self.assertEqual(gt.set_layout(s, "solo")["layout"], "solo")
        self.assertEqual(gt.set_layout(s, "bogus")["layout"], s["layout"], "an unknown mode is left alone")

    def test_cycle_main_walks_the_active_set_without_reordering_it(self):
        s = gt.default_state()                                              # energy, presences, arrivals, stillness
        order = list(s["active"])
        got = [s["main"]]
        for _ in range(len(order) + 1):
            s = gt.cycle_main(s)
            got.append(s["main"])
            self.assertEqual(s["active"], order, "cycling the big panel never reorders the active tools")
        self.assertEqual(got, order + [order[0], order[1]], "it loops round the active set")
        self.assertEqual(gt.cycle_main(s, -1)["main"], order[0], "and steps backwards")
        one = gt.normalise({"active": ["energy"]})
        self.assertEqual(gt.cycle_main(one), one, "with one panel there is nowhere to go")

    def test_the_state_is_kept_privately_in_the_ghost_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = os.path.join(tmp, "ghost")
            self.assertEqual(gt.load_state(folder), gt.default_state())
            state = {"active": ["static", "energy"], "main": "energy", "explained": True, "sound": True,
                     "layout": "solo", "sweep": {"rate_ms": 100, "direction": -1, "linger_s": 0.0}}
            self.assertTrue(gt.save_state(folder, state))
            path = os.path.join(folder, "state.json")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
            self.assertEqual(gt.load_state(folder), state)
            self.assertEqual(os.listdir(folder), ["state.json"])
            with open(path, "w") as f:
                f.write("{broken")
            self.assertEqual(gt.load_state(folder), gt.default_state())
            self.assertFalse(gt.save_state(os.path.join(path, "under-a-file"), state))

    def test_a_driver_script_gets_everything_as_plain_data(self):
        shown = all_readings(EVERYTHING_ON)[:5]
        state = {"active": [r["id"] for r in shown], "main": "energy", "explained": True}
        d = gt.describe(state, {"drawer": True}, shown, False, False)
        self.assertEqual(json.loads(json.dumps(d)), d)
        self.assertEqual((d["main"], d["drawer"], d["explainer"], d["recording"]), ("energy", True, False, False))
        self.assertEqual(sorted(d["tools"]["energy"]), ["name", "readout", "really", "says", "short", "state", "unsure", "value"])
        source = inspect.getsource(ghost.build)
        for hook in ("page.ghost_state = ", "page.ghost_set_tool = ", "page.ghost_set_main = ", "page.ghost_open = ",
                     "page.ghost_escape = ", "page.ghost_tick = "):
            self.assertIn(hook, source)


class CaptionFitTests(unittest.TestCase):
    # Line one of a mini caption is 50 characters, lines two and three 58, on the real 1264x440 screen (the
    # REALLY chip eats into line one). The test holds the captions to the narrower (46, 54): if they flow into
    # three rows there, with room to spare, they flow on the device. Spleen 8x16 is a fixed width, so the fit
    # is exact without a screen. Nothing is ever ellipsised: gd.flow wraps without cutting.
    FIRST, REST, LINES, BUDGET = 46, 54, 3, 120

    def worst_cases(self):
        """Every tool in every state, with the widest realistic values, as the concise `short` caption."""
        def meter(name):
            return {"name": name, "value": 0.5, "says": "x", "really": "Really: y"}
        m = gt.new_memory()
        gt.visitors(set(), m, 0.0)
        many = gt.visitors({f"id{i}" for i in range(999)}, m, 1.0)      # 999 newcomers at once
        floor = gt.new_memory()
        gt.static({"floor": -200.0, "mhz": 1575.42, "seed": 1}, floor)
        cases = [
            gt.ported(meter("ENERGY"), {"db": 123.4, "window": 10.0}),
            gt.ported(meter("PRESENCES"), {"total": 199, "counts": {"wifi": 50, "bt": 50, "mesh": 50, "gps": 49}}),
            gt.ported(meter("ARRIVALS"), {"came": 999, "went": 999, "span": 60.0}),
            gt.ported(meter("STILLNESS"), {"seconds": 999999, "sure": True, "threshold": ghost.STILL_DB}),
            gt.ported(meter("STILLNESS"), {"seconds": 999999, "sure": False, "threshold": ghost.STILL_DB}),
            gt.ported(dict(meter("ENERGY"), says="silence")),          # nothing heard, one honest line
            many,
            gt.disturbance({"db": 123.4, "state": "movement", "links": 99}),
            gt.disturbance({"db": 0.0, "state": "calibrating", "links": 1}),
            gt.static({"floor": 0.0, "mhz": 1575.42, "seed": 1}, floor),
            gt.spiritbox_live({"mhz": 108.0}, {"phase": "hold", "freq": 108.0, "vu": 1.0, "recent": [107.9, 99.5]}),
            gt.coldspots({"sats": [[1, 2, 3.0]] * 99, "live": True}),
            gt.coldspots({"sats": [[1, 2, 3.0]] * 99, "live": False}),
        ]
        cases += [gt.prompt(i) for i in gt.IDS if gt.BY_ID[i]["needs"]]
        return cases

    def test_every_short_caption_is_complete_and_flows_into_three_rows_without_ellipsis(self):
        for r in self.worst_cases():
            short = r["short"]
            self.assertTrue(short.startswith("Really: "), short)
            stripped = ghost.strip_really(short)
            self.assertLessEqual(len(stripped), self.BUDGET, f"over the 120-char budget: {short!r}")
            rows = ghost_draw.flow(stripped, self.FIRST, self.REST)
            self.assertLessEqual(len(rows), self.LINES, f"too long for three rows: {short!r}")
            self.assertLessEqual(len(rows[0]), self.FIRST, f"row one over the chip width: {short!r}")
            for row in rows[1:]:
                self.assertLessEqual(len(row), self.REST, f"a row is too wide: {short!r}")
            self.assertFalse(any(row.endswith("...") for row in rows), f"ellipsised: {short!r}")
            self.assertEqual(" ".join(rows), " ".join(stripped.split()), f"flow dropped words: {short!r}")

    def test_flow_never_ellipsises_and_splits_an_overlong_word(self):
        self.assertEqual(ghost_draw.flow("", 46, 54), [])
        self.assertEqual(ghost_draw.flow("one two three", 100, 100), ["one two three"])
        rows = ghost_draw.flow("abcdefghij short", 4, 5)
        self.assertEqual(rows, ["abcd", "efghi", "j", "short"], "an overlong word is split, never cut with dots")
        self.assertFalse(any(r.endswith("...") for r in ghost_draw.flow("x" * 200, 10, 10)))


class ToolsBoardTests(unittest.TestCase):
    def test_the_full_face_tools_are_the_ones_whose_face_is_the_data(self):
        self.assertEqual(set(gt.FULL_FACE), {"disturbance", "visitors", "spiritbox", "stations", "signals"})
        for tool_id in gt.FULL_FACE:
            self.assertTrue(gt.full_face(tool_id))
        for tool_id in ("energy", "presences", "static", "coldspots"):
            self.assertFalse(gt.full_face(tool_id))

    def test_running_is_read_only_from_read_sources_and_bluetooth_cannot_be_told(self):
        self.assertTrue(gt.running("", {}))
        self.assertTrue(gt.running("sdr", {"sdr": {"floor": -42.0}}))
        self.assertFalse(gt.running("sdr", {"sdr": None}))
        self.assertFalse(gt.running("gps", {}))
        self.assertIsNone(gt.running("bt", {}), "a Bluetooth scan is not held in read_sources")

    def test_the_needs_chip_says_what_is_needed_and_whether_it_is_running(self):
        self.assertEqual(gt.needs_chip("energy", {}), ("ALWAYS READY", True))
        self.assertEqual(gt.needs_chip("static", {"sdr": SDR}), ("NEEDS THE SDR ON  RUNNING", True))
        self.assertEqual(gt.needs_chip("static", {"sdr": None}), ("NEEDS THE SDR ON  NOT RUNNING", False))
        self.assertEqual(gt.needs_chip("coldspots", {"gps": GPS}), ("NEEDS GPS  RUNNING", True))
        self.assertEqual(gt.needs_chip("visitors", {}), ("NEEDS A BLUETOOTH SCAN", False),
                         "a Bluetooth scan cannot be told from read_sources, so no running state")


class SessionVersionTwoTests(unittest.TestCase):
    def setUp(self):
        self.h = history_of(heard([-50, -60], [-70]), heard([-52, -61], [-70, -80]))
        self.meters = ghost.instruments(self.h)
        self.tools = all_readings(EVERYTHING_ON, self.h)

    def line(self, tools=None, main="static"):
        return ghost.session_line(self.h[-1], self.meters, 1000.0, self.tools if tools is None else tools, main)

    def test_the_header_is_version_two_and_keeps_the_honesty_note(self):
        head = json.loads(ghost.header_line(1000.0))
        self.assertEqual((head["version"], head["note"]), (2, "entertainment: not evidence of anything"))
        self.assertEqual(ghost.VERSIONS, (1, 2))

    def test_a_line_keeps_every_tools_reading_and_still_the_four_meters(self):
        line = json.loads(self.line())
        self.assertEqual([t["id"] for t in line["tools"]], list(gt.IDS))
        self.assertEqual(line["main"], "static")
        self.assertEqual([m["name"] for m in line["instruments"]], list(ghost.INSTRUMENTS))
        for t in line["tools"]:
            self.assertTrue(t["really"].startswith("Really: "))

    def test_nothing_private_gets_into_a_line(self):
        text = self.line()
        self.assertIsNone(ghost.ADDRESS.search(text))
        for bad in ("aa:bb", "11:22", '"az"', '"el"', "\"lat", "\"lon", "position", "PRN"):
            self.assertNotIn(bad, text)
        cold = next(t for t in json.loads(text)["tools"] if t["id"] == "coldspots")
        self.assertEqual(cold["data"]["sats"], [[None, None, 41.0], [None, None, 18.5], [None, None, 24.9]],
                         "a satellite keeps its strength but not its place in the sky")
        sly = [dict(self.tools[0], really="Really: de:ad:be:ef:00:01")]
        with self.assertRaises(ValueError):
            self.line(sly)
        sneaky = [dict(self.tools[0], data={"db": 1, "addr": "de:ad:be:ef:00:01", "name": "Bob's phone"})]
        self.assertNotIn("Bob", self.line(sneaky))

    def test_a_version_two_session_round_trips_and_replays_its_tools(self):
        text = "\n".join([ghost.header_line(1000.0), self.line(self.tools[4:9], "static")]) + "\n"
        head, records = ghost.parse_session(text)
        self.assertEqual(head["version"], 2)
        shown = ghost.replay_readings(records[0])
        self.assertEqual([r["id"] for r in shown], ["visitors", "disturbance", "static", "spiritbox", "coldspots"])
        self.assertEqual(records[0]["main"], "static")
        want = {r["id"]: r for r in self.tools}
        for r in shown:
            for key in ("value", "says", "really", "short", "readout", "state", "unsure"):
                self.assertEqual(r[key], want[r["id"]][key], (r["id"], key))
        self.assertEqual(gt.shown_state(gt.default_state(), shown)["main"], "visitors")
        self.assertEqual(gt.shown_state({"active": [], "main": "static", "explained": True}, shown)["main"], "static")

    def test_a_version_one_session_still_replays_as_the_four_original_meters(self):
        old_line = json.loads(ghost.session_line(self.h[-1], self.meters, 1000.0))
        self.assertNotIn("tools", old_line)
        head = json.dumps({"format": ghost.FORMAT, "version": 1, "app": "x", "started": 1000.0,
                           "note": ghost.ENTERTAINMENT})
        _head, records = ghost.parse_session(head + "\n" + json.dumps(old_line) + "\n")
        shown = ghost.replay_readings(records[0])
        self.assertEqual([r["id"] for r in shown], list(gt.FIRST_FOUR))
        for r, m in zip(shown, self.meters):
            self.assertEqual((r["value"], r["says"], r["really"]), (m["value"], m["says"], m["really"]))
            self.assertTrue(r["short"].startswith("Really: "))
        self.assertEqual(shown[1]["data"]["heard"]["wifi"], [0.686, 0.557], "the radar is drawn from the saved bands")

    def test_an_empty_or_odd_session_still_shows_four_sound_tiles(self):
        self.assertEqual([r["id"] for r in ghost.replay_readings(None)], list(gt.FIRST_FOUR))
        record = {"bands": [], "instruments": [], "tools": ["junk", {"id": "nope"}, {"id": "static", "value": "x"}]}
        shown = ghost.replay_readings(record)
        self.assertEqual([(r["id"], r["value"]) for r in shown], [("static", 0.0)])
        self.assertEqual([r["id"] for r in ghost.replay_readings({"bands": [], "instruments": [], "tools": []})],
                         list(gt.FIRST_FOUR))

    def test_an_edited_file_cannot_put_words_in_the_spirit_boxs_mouth(self):
        box = next(r for r in self.tools if r["id"] == "spiritbox")
        forged = dict(box, readout="GET OUT 13", says="A VOICE SAID GET OUT",
                      data=dict(box["data"], word="GET OUT", mhz=98.4, held=True))
        shown = gt.from_record([forged], self.meters)
        # the forged readout, says and "word" are all rebuilt from the safe data: only a real caught frequency.
        self.assertEqual(shown[0]["state"], "ok")
        self.assertEqual(shown[0]["readout"], "98.400 MHz")
        self.assertNotIn("GET OUT", json.dumps(shown[0]))
        self.assertNotIn("word", shown[0]["data"])
        # frequencies only in the recent list: words do not survive
        kept = gt.from_record([dict(box, data=dict(box["data"], mhz=98.4, recent=["LAMP", "GET OUT", 98.4]))],
                              self.meters)
        self.assertEqual(kept[0]["data"]["recent"], [98.4])
        # a reading with no caught frequency (an old word-only session) is the calm prompt
        self.assertEqual(gt.from_record([dict(box, data={"word": "LAMP"})], self.meters)[0]["state"], "prompt")
        self.assertLessEqual(len(gt.clean(dict(box, really="Really: " + "x" * 5000))["really"]), 600)

    def test_a_tile_flares_with_a_direction_when_its_reading_jumps_but_the_spirit_box_never_does(self):
        before = [gt.make("energy", 0.10, "", "", "", ""), gt.make("static", 0.5, "", "", "", ""),
                  gt.make("spiritbox", 0.0, "", "", "", "")]
        after = [gt.make("energy", 0.30, "", "", "", ""), gt.make("static", 0.55, "", "", "", ""),
                 gt.make("spiritbox", 0.9, "", "", "", ""), gt.make("visitors", 1.0, "", "", "", "")]
        # energy jumped UP; static moved only 0.05 (under the threshold); the spirit box is always left out;
        # visitors is new (no 'before'), so it is not a jump.
        self.assertEqual(ghost.jumped(before, after), {"energy": "UP"})
        falling = [gt.make("energy", 0.90, "", "", "", "")]
        self.assertEqual(ghost.jumped(falling, [gt.make("energy", 0.50, "", "", "", "")]), {"energy": "DOWN"})
        lit = ghost.keep_jumps({}, ghost.jumped(before, after), 10.0)
        self.assertIn(("tool", "energy"), lit)
        self.assertEqual(lit[("tool", "energy")][1], "UP", "the stored flare carries its direction")
        self.assertEqual(ghost.keep_jumps(lit, {}, 10.0 + ghost.FLARE_HOLD + 0.1), {})

    def test_the_limits_and_stopping_on_close_are_kept(self):
        self.assertEqual((ghost.RECORD_MOST_SECONDS, ghost.RECORD_MOST_BYTES), (4 * 3600, 20 * 1000 * 1000))
        source = inspect.getsource(ghost.build)
        self.assertIn("recording_limit(st[\"rec_started\"], now, st[\"rec_bytes\"], size)", source)
        self.assertIn("page.stop = stop_recording", source)


class ThemeTests(unittest.TestCase):
    def test_the_tab_no_longer_draws_dark_whatever_the_theme(self):
        source = inspect.getsource(ghost.build)
        self.assertNotIn('pixel.palette("dark")', source)
        self.assertIn("pixel.palette(mode())", source)
        self.assertIn('getattr(win, "theme", "dark")', source)


class BadgeTests(unittest.TestCase):
    def test_a_badge_names_only_a_real_state_and_otherwise_nothing(self):
        # nothing received: the first four say NOTHING HEARD, and only they
        quiet = {r["id"]: r for r in all_readings({}, history_of({"wifi": [], "bt": []}))}
        for i in gt.FIRST_FOUR:
            self.assertEqual(gt.badge(quiet[i], False), "NOTHING HEARD", i)
        # a lively live reading flags nothing
        live = {r["id"]: r for r in all_readings(EVERYTHING_ON)}
        for i in ("energy", "presences", "arrivals", "static", "spiritbox"):
            self.assertIsNone(gt.badge(live[i], False), i)
        # waiting for a rail or source that is off: the same conditions as the calm prompt
        self.assertEqual(gt.badge(gt.prompt("static"), False), "WAITING FOR SDR")
        self.assertEqual(gt.badge(gt.prompt("spiritbox"), False), "WAITING FOR SDR")
        self.assertEqual(gt.badge(gt.prompt("coldspots"), False), "WAITING FOR GPS")
        self.assertEqual(gt.badge(gt.prompt("disturbance"), False), "WAITING FOR SENSE")
        self.assertEqual(gt.badge(gt.prompt("visitors"), False), "WAITING FOR BT SCAN")
        # CALIBRATING: Sense is still learning the calm room, so there is no reading yet
        self.assertEqual(gt.badge(gt.disturbance({"db": 0.0, "state": "calibrating", "links": 1}), False),
                         "CALIBRATING")
        self.assertIsNone(gt.badge(gt.disturbance(SENSE), False), "a real wobble reading flags nothing")
        # LAST KNOWN GPS: a stale fix, but not in a replay (the REPLAY mark already says nothing is live)
        self.assertEqual(gt.badge(gt.coldspots(dict(GPS, live=False)), False), "LAST KNOWN GPS")
        self.assertIsNone(gt.badge(gt.coldspots(dict(GPS, live=False)), True))
        self.assertIsNone(gt.badge(gt.coldspots(GPS), False), "a live fix flags nothing")
        # AT LEAST: STILLNESS whose elapsed time is history-capped (unsure)
        steady = history_of(heard([-50]), heard([-50]), heard([-50]))
        self.assertEqual(gt.badge({r["id"]: r for r in all_readings({}, steady)}["stillness"], False), "AT LEAST")
        self.assertIsNone(gt.badge({r["id"]: r for r in all_readings({})}["stillness"], False),
                          "a sure stillness flags nothing")
        # junk in, None out
        self.assertIsNone(gt.badge({"id": "nope"}, False))
        self.assertIsNone(gt.badge(None, False))

    def test_jump_dir_is_the_direction_of_a_real_change_only(self):
        self.assertEqual(gt.jump_dir(0.10, 0.30), "UP")
        self.assertEqual(gt.jump_dir(0.50, 0.10), "DOWN")
        self.assertIsNone(gt.jump_dir(0.50, 0.55), "under the threshold")
        self.assertIsNone(gt.jump_dir(0.50, 0.50))
        self.assertIsNone(gt.jump_dir(None, 0.30), "a non-number either side is no jump")
        self.assertIsNone(gt.jump_dir(0.30, float("nan")))
        self.assertEqual(gt.jump_dir(0.0, 0.5, 0.4), "UP")
        self.assertIsNone(gt.jump_dir(0.0, 0.3, 0.4), "a bigger threshold swallows it")



class OnboardingTests(unittest.TestCase):
    def test_the_three_steps_advance_and_begin_and_esc_skips(self):
        self.assertEqual(gt.ONBOARDING_STEPS, 3)
        self.assertEqual(gt.onboarding_step(0, "next"), {"step": 1, "done": False})
        self.assertEqual(gt.onboarding_step(1, "next"), {"step": 2, "done": False})
        self.assertEqual(gt.onboarding_step(2, "next"), {"step": 2, "done": True})   # past the last step: begin
        for s in (0, 1, 2):
            self.assertEqual(gt.onboarding_step(s, "skip"), {"step": s, "done": True})
        self.assertEqual(gt.onboarding_step(9, "next"), {"step": 1, "done": False})  # a bad step clamps to zero
        self.assertEqual(gt.onboarding_step(True, "next")["step"], 1)                # a bool is not a step
        self.assertFalse(gt.onboarding_step(1, "nudge")["done"])                     # an unknown action does nothing

    def test_step_two_groups_instruments_by_availability(self):
        groups = gt.grouped_cards()
        self.assertEqual([label for label, _names in groups], list(gt.GROUP_ORDER))
        names = [n for _label, ns in groups for n in ns]
        self.assertEqual(sorted(names), sorted(t["name"] for t in gt.TOOLS))
        self.assertEqual(len(names), 11)
        by = dict(groups)
        self.assertEqual(by[gt.GROUP_READY], ["ENERGY", "PRESENCES", "ARRIVALS", "STILLNESS", "SIGNALS"])
        self.assertEqual(set(by[gt.GROUP_SENSE]), {"VISITORS", "DISTURBANCE"})
        self.assertEqual(set(by[gt.GROUP_RADIO]), {"STATIC", "SPIRIT BOX", "COLD SPOTS", "STATIONS"})
        self.assertEqual(gt.group_of(""), gt.GROUP_READY)
        self.assertEqual(gt.group_of("bt"), gt.GROUP_SENSE)
        self.assertEqual(gt.group_of("sense"), gt.GROUP_SENSE)
        self.assertEqual(gt.group_of("sdr"), gt.GROUP_RADIO)
        self.assertEqual(gt.group_of("gps"), gt.GROUP_RADIO)

    def test_every_grouped_name_has_a_reads_line_on_the_cards(self):
        reads = {name: line for name, line, _needs in gt.cards()}
        for _label, names in gt.grouped_cards():
            for name in names:
                self.assertIn(name, reads)
                self.assertTrue(reads[name])

    def test_the_listening_microstate_is_on_and_waiting_not_a_radio_that_is_off(self):
        silent = gt.make("energy", 0.0, gt.NOTHING_SAYS, "Really: nothing.", "Really: nothing.", "0")
        self.assertTrue(gt.listening(silent))
        self.assertFalse(gt.listening(gt.prompt("static")))                          # a radio that is off: the prompt
        busy = gt.make("energy", 0.5, "a ripple", "Really: x.", "Really: x.", "0.5")
        self.assertFalse(gt.listening(busy))
        self.assertFalse(gt.listening(None))
        self.assertEqual(gt.LISTENING_NOTE, "ON AND WAITING")

    def test_the_key_guide_is_honest_and_the_question_mark_only_replays(self):
        keys = dict(gt.KEY_GUIDE)
        self.assertEqual(set(keys), {"1-9", "N S", "L", "0", "?"})
        self.assertIn("layout", keys["L"])
        self.assertIn("replay", keys["?"])
        self.assertIn("TOOLS", keys["0"])

if __name__ == "__main__":
    unittest.main()



