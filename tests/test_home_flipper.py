"""Home's Flipper block: nothing at all with no Flipper plugged in, a small status block while one is.

Everything that decides whether the block is there and what it says is a pure function
(flipper_session.home_status / home_lines, home_panel.rack_slots / slot_action), so none of this needs Qt
or a Flipper."""
import unittest

from ops_gui import flipper_session as fs, home_panel as hp, pixel as px

DEVICE = {"hardware_model": "Flipper Zero", "hardware_name": "Acorn", "firmware_version": "1.3.4",
          "firmware_origin_fork": "Official", "protobuf_version_major": "0", "protobuf_version_minor": "24"}
CLI = {"mode": "cli", "device": DEVICE, "battery": {"charge.level": "83", "charge.state": "discharging"},
       "sd_card": "present", "port": "/dev/ttyACM0"}
BRIDGE = {"mode": "bridge", "device": {}, "battery": {}, "sd_card": "unknown", "port": "/dev/ttyACM0"}
SNAP = {"rails": {"GPS": "off", "LORA": "off", "SDR": "off", "USB": "on"}}


def home_rack(status, present, bt=None, live=False, busy=False, chars=36):
    """What Home's refresh() does for the rack, without the widget."""
    flipper = fs.home_status(status, present, live, busy)
    mode = (status or {}).get("mode") if flipper else None
    return hp.rack_slots(px.rack_rows(SNAP, flip_mode=mode, bt=bt), flipper, chars)


def names(slots):
    return [s[0] if s else None for s in slots]


class AbsentTests(unittest.TestCase):
    def test_no_flipper_means_no_record(self):
        for status in (None, {}, {"absent": True}, "junk", {"mode": None}):
            self.assertIsNone(fs.home_status(status))
        self.assertIsNone(fs.home_lines(None))

    def test_a_stale_status_does_not_count_once_the_app_says_it_is_unplugged(self):
        self.assertIsNone(fs.home_status(CLI, present=False))

    def test_home_has_no_flipper_row_and_never_says_none(self):
        slots = home_rack({}, False)
        self.assertEqual(names(slots), ["GPS", "LORA", "SDR", "USB", "WIFI", None])
        for slot in slots:
            self.assertNotIn("NONE", slot or ())
            self.assertNotIn("FLIPPER", slot or ())

    def test_the_bluetooth_radio_keeps_the_companion_slot(self):
        slots = home_rack({}, False, bt=4)
        self.assertEqual(names(slots), ["GPS", "LORA", "SDR", "USB", "BLUETOOTH", "WIFI"])
        self.assertTrue(all(s[3] is None for s in slots))

    def test_there_are_always_six_slots(self):
        for status, present, bt in (({}, False, None), ({}, False, 0), (CLI, True, None), (CLI, True, 9)):
            self.assertEqual(len(home_rack(status, present, bt)), 6)

    def test_an_empty_slot_does_nothing_when_tapped(self):
        self.assertIsNone(hp.slot_action(""))
        self.assertIsNone(hp.slot_action(None))
        self.assertIsNone(hp.slot_action("GPS"))
        self.assertEqual(hp.slot_action("WIFI"), ("key", 0))
        self.assertEqual(hp.slot_action("FLIPPER"), ("tab", "Flipper"))
        self.assertEqual(hp.slot_action("BLUETOOTH"), ("tab", "Bluetooth"))


class PresentTests(unittest.TestCase):
    def test_the_record_holds_what_the_flipper_reported(self):
        info = fs.home_status(CLI)
        self.assertEqual(info, {"name": "Acorn", "firmware": "1.3.4 (Official)", "state": "CONNECTED",
                                "level": "good", "doing": "CLI READY", "battery": "83%", "sd": "SD OK",
                                "port": "ttyACM0"})

    def test_the_block_takes_the_companion_slot_with_its_lines(self):
        slots = home_rack(CLI, True, bt=3)
        self.assertEqual(names(slots), ["GPS", "LORA", "SDR", "USB", "FLIPPER", "WIFI"])
        name, level, value, lines = slots[hp.COMPANION_SLOT]
        self.assertEqual((level, value), ("good", "CONNECTED"))
        self.assertEqual(lines, ("FLIPPER ACORN", "CONNECTED", "CLI READY  FW 1.3.4 (OFFICIAL)"))
        self.assertEqual(home_rack(CLI, True, chars=40)[hp.COMPANION_SLOT][3][2],
                         "CLI READY  FW 1.3.4 (OFFICIAL)  BAT 83%")

    def test_what_it_is_doing(self):
        self.assertEqual(fs.home_status(CLI)["doing"], "CLI READY")
        self.assertEqual(fs.home_status(CLI, live=True)["doing"], "SHOWING ITS DISPLAY")
        self.assertEqual(fs.home_status(CLI, busy=True)["doing"], "RUNNING A COMMAND")

    def test_bridge_mode(self):
        info = fs.home_status(BRIDGE, live=True)
        self.assertEqual((info["state"], info["level"], info["doing"]), ("BRIDGE", "good", "USB-UART BRIDGE"))
        self.assertEqual((info["name"], info["firmware"], info["battery"], info["sd"]), ("", "", "", ""))
        self.assertEqual(fs.home_lines(info), ("FLIPPER", "BRIDGE", "USB-UART BRIDGE  TTYACM0"))

    def test_plugged_in_but_not_answering(self):
        info = fs.home_status({"port": "/dev/ttyACM0"})
        self.assertEqual((info["state"], info["level"], info["doing"]), ("NO ANSWER", "warn", "WAITING FOR ITS CLI"))
        # and it still has the companion slot, even with the Bluetooth radio there
        self.assertEqual(names(home_rack({"port": "/dev/ttyACM0"}, True, bt=2))[hp.COMPANION_SLOT], "FLIPPER")

    def test_nothing_is_invented_for_a_flipper_that_said_little(self):
        info = fs.home_status({"mode": "cli", "device": {"hardware_model": "Flipper Zero"}})
        self.assertEqual((info["name"], info["firmware"], info["battery"], info["sd"], info["port"]), ("",) * 5)
        self.assertEqual(fs.home_lines(info), ("FLIPPER", "CONNECTED", "CLI READY"))

    def test_a_silly_battery_level_is_left_out(self):
        for bad in ({"charge.level": "abc"}, {"charge.level": "250"}, {}, "83", None):
            self.assertEqual(fs.home_status(dict(CLI, battery=bad))["battery"], "")

    def test_the_sd_card_is_only_stated_when_known(self):
        self.assertEqual(fs.home_status(dict(CLI, sd_card="missing"))["sd"], "NO SD")
        self.assertEqual(fs.home_status(dict(CLI, sd_card="unknown"))["sd"], "")

    def test_control_characters_from_the_device_are_dropped(self):
        dev = dict(DEVICE, hardware_name="Ac\x1b[31morn\x07")
        self.assertEqual(fs.home_status(dict(CLI, device=dev))["name"], "Ac[31morn")


class LineFitTests(unittest.TestCase):
    def test_lines_fit_the_width_they_are_given(self):
        long = dict(CLI, device=dict(DEVICE, hardware_name="A" * 60, firmware_version="unlshd-079e-extra-long"))
        for status in (CLI, BRIDGE, long, {"port": "/dev/ttyACM0"}):
            for flags in ((False, False), (True, False), (False, True)):
                info = fs.home_status(status, True, *flags)
                for chars in (12, 20, 28, 36, 48, 80):
                    head, state, detail = fs.home_lines(info, chars)
                    self.assertLessEqual(len(detail), chars)
                    self.assertLessEqual(len(head) + 2 + len(state), max(chars, 7 + 2 + len(state)))
                    self.assertTrue(head.startswith("FLIPPER"))
                    self.assertTrue(detail.startswith(info["doing"][:chars - 1]))

    def test_facts_are_dropped_whole_not_cut(self):
        info = fs.home_status(CLI)
        self.assertEqual(fs.home_lines(info, 80)[2], "CLI READY  FW 1.3.4 (OFFICIAL)  BAT 83%  SD OK  TTYACM0")
        self.assertEqual(fs.home_lines(info, 20)[2], "CLI READY  BAT 83%")
        self.assertEqual(fs.home_lines(info, 12)[2], "CLI READY")

    def test_room_in_a_rack_row(self):
        row_w = px.layout(1256, 560)["rack"][hp.COMPANION_SLOT][2]
        self.assertGreaterEqual(hp.flipper_chars(row_w), 30)
        self.assertEqual(hp.flipper_chars(0), 12)
        for width in (900, 1024, 1256, 1280, 1920):          # the two lines always end inside the row
            w = px.layout(width, 560)["rack"][hp.COMPANION_SLOT][2]
            self.assertLessEqual(hp.FLIPPER_TEXT_LEFT + hp.flipper_chars(w) * 8, w - 16)

    def test_two_small_lines_fit_the_shortest_rack_row(self):
        h = px.layout(900, 480)["rack"][hp.COMPANION_SLOT][3]
        self.assertGreaterEqual(h, 4 + 16 + 2 + 16)


class PlugAndUnplugTests(unittest.TestCase):
    def test_the_block_comes_and_goes_with_the_flipper(self):
        seen = []
        for status, present in (({}, False), (CLI, True), (CLI, True), ({}, False), (BRIDGE, True), (CLI, False)):
            seen.append("FLIPPER" in names(home_rack(status, present)))
        self.assertEqual(seen, [False, True, True, False, True, False])

    def test_a_failed_probe_keeps_the_last_status_and_the_block(self):
        # the window keeps its last status while the tab is still there (port busy, timeout)
        self.assertEqual(home_rack(CLI, True)[hp.COMPANION_SLOT][3][1], "CONNECTED")

    def test_the_block_changes_while_connected(self):
        before = home_rack(CLI, True)[hp.COMPANION_SLOT]
        self.assertNotEqual(before, home_rack(CLI, True, live=True)[hp.COMPANION_SLOT])
        self.assertNotEqual(before, home_rack(BRIDGE, True)[hp.COMPANION_SLOT])
        wide = home_rack(CLI, True, chars=60)[hp.COMPANION_SLOT]
        self.assertNotEqual(wide, home_rack(dict(CLI, battery={"charge.level": "82"}), True, chars=60)[hp.COMPANION_SLOT])
        self.assertNotEqual(wide, home_rack(dict(CLI, sd_card="missing"), True, chars=60)[hp.COMPANION_SLOT])


def luminance(hex_colour):
    def chan(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hex_colour[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * chan(r) + 0.7152 * chan(g) + 0.0722 * chan(b)


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class ThemeTests(unittest.TestCase):
    """The block's wording is drawn in palette colours only, each readable on the panel in every theme."""

    def test_every_level_the_block_uses_is_a_palette_colour(self):
        for status in (CLI, BRIDGE, {"port": "/dev/ttyACM0"}):
            self.assertIn(fs.home_status(status)["level"], fs.HOME_ROLES)

    def test_wording_is_legible_in_dark_light_and_high_contrast(self):
        tables = {"normal": px.PALETTES, "high contrast": px.CONTRAST_PALETTES}
        for kind, table in tables.items():
            for mode in ("dark", "light"):
                pal = table[mode]
                for role in fs.HOME_ROLES:
                    self.assertGreaterEqual(contrast(pal[role], pal["panel"]), 3.0, (kind, mode, role))

    def test_high_contrast_is_stronger_still(self):
        for mode in ("dark", "light"):
            pal = px.CONTRAST_PALETTES[mode]
            for role in fs.HOME_ROLES:
                self.assertGreaterEqual(contrast(pal[role], pal["panel"]), 7.0, (mode, role))

    def test_the_wording_is_plain_capitals_the_pixel_font_has(self):
        for status in (CLI, BRIDGE, {"port": "/dev/ttyACM0"}):
            for line in fs.home_lines(fs.home_status(status), 80):
                self.assertEqual(line, line.upper())
                self.assertTrue(all(32 <= ord(c) < 127 for c in line), line)

    def test_the_accent_only_frames_the_block(self):
        # text never uses the feature colour, so any accent the owner picks leaves the wording readable
        self.assertNotIn("accent", fs.HOME_ROLES)
        self.assertNotIn("accent2", fs.HOME_ROLES)


if __name__ == "__main__":
    unittest.main()

