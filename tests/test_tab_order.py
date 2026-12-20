"""The pure tab-ordering logic for #156 and #158: which tabs are present, and the saved drag order laid over
them. No Qt: data.apply_order and data.tab_names are plain lists in, a plain list out."""
import unittest

from ops_gui import data


def snap(**rails):
    return {"rails": rails}


class TabPresentSet(unittest.TestCase):
    """#156: the ordered set of tabs that should be present for a given feature/switch state."""

    def test_default_order_minimal(self):
        self.assertEqual(data.tab_names(snap(), False), ["Wi-Fi", "Credits", "Help", "Settings"])

    def test_settings_is_last_whatever_else_is_shown(self):
        names = data.tab_names(snap(SDR="on"), True, home=True, everything=True, tools=True, apps=True, wiki=True,
                               ghost=True, iga=True, media=True, terminal=True, wifi_active=True)
        self.assertEqual(names[-1], "Settings")
        self.assertEqual(names[names.index("Apps") + 1:names.index("Help") + 1],
                         ["Tools", "Everything", "Credits", "Help"])

    def test_optional_features_each_add_their_tab(self):
        names = data.tab_names(snap(), False, home=True, ghost=True, iga=True, wiki=True)
        self.assertEqual(names[0], "Home")
        for tab in ("Ghost hunt", "IGA", "Wiki"):
            self.assertIn(tab, names)
        # the optional, for-fun tabs come after Help, never in front of the working tabs
        self.assertLess(names.index("Help"), names.index("Ghost hunt"))
        self.assertLess(names.index("Help"), names.index("IGA"))

    def test_disabling_a_feature_drops_its_tab(self):
        self.assertNotIn("Ghost hunt", data.tab_names(snap(), False, ghost=False))
        self.assertIn("Ghost hunt", data.tab_names(snap(), False, ghost=True))


class ApplyOrder(unittest.TestCase):
    """#158: a saved drag order laid over the canonical present set."""
    canonical = ["Home", "Everything", "Wi-Fi", "Settings", "Help"]

    def test_a_saved_order_keeps_its_settings_slot_and_tools_slots_in_beside_it(self):
        # Saved before Tools existed and before Settings moved to the end of the default order.
        saved = ["Home", "Wi-Fi", "GPS", "Apps", "Everything", "Settings", "Credits", "Help"]
        canonical = data.tab_names(snap(GPS="on"), False, home=True, everything=True, tools=True, apps=True)
        self.assertEqual(canonical[-5:], ["Tools", "Everything", "Credits", "Help", "Settings"])
        self.assertEqual(data.apply_order(canonical, saved),
                         ["Home", "Wi-Fi", "GPS", "Apps", "Tools", "Everything", "Settings", "Credits", "Help"])

    def test_nothing_saved_keeps_canonical(self):
        self.assertEqual(data.apply_order(self.canonical, None), self.canonical)
        self.assertEqual(data.apply_order(self.canonical, []), self.canonical)

    def test_a_saved_order_is_honoured(self):
        saved = ["Help", "Settings", "Wi-Fi", "Everything", "Home"]
        self.assertEqual(data.apply_order(self.canonical, saved), saved)

    def test_newly_enabled_tab_slots_beside_its_canonical_neighbour(self):
        # Ghost hunt has just been enabled; it is not in the remembered order yet.
        canonical = ["Home", "Everything", "Wi-Fi", "Settings", "Help", "Ghost hunt"]
        saved = ["Help", "Settings", "Wi-Fi", "Everything", "Home"]   # from before Ghost existed
        out = data.apply_order(canonical, saved)
        # the whole saved order is kept, and Ghost hunt lands right after Help, the tab it follows canonically
        self.assertEqual(out, ["Help", "Ghost hunt", "Settings", "Wi-Fi", "Everything", "Home"])

    def test_new_tab_at_the_front_when_it_has_no_earlier_neighbour(self):
        canonical = ["Home", "Everything", "Wi-Fi"]
        saved = ["Everything", "Wi-Fi"]            # Home never dragged, appears now
        self.assertEqual(data.apply_order(canonical, saved), ["Home", "Everything", "Wi-Fi"])

    def test_removed_feature_drops_out_of_the_saved_order(self):
        canonical = ["Home", "Everything", "Wi-Fi", "Settings", "Help"]
        saved = ["Help", "Ghost hunt", "Settings", "Wi-Fi", "Everything", "Home"]   # Ghost since removed
        self.assertEqual(data.apply_order(canonical, saved),
                         ["Help", "Settings", "Wi-Fi", "Everything", "Home"])

    def test_two_new_tabs_keep_their_canonical_order_between_them(self):
        canonical = ["Home", "Everything", "GPS", "SDR", "Wi-Fi"]
        saved = ["Wi-Fi", "Everything", "Home"]    # GPS and SDR both switched on since
        out = data.apply_order(canonical, saved)
        # the saved order stands; GPS and SDR slot in after Everything, the tab they follow, in canonical order
        self.assertEqual(out, ["Wi-Fi", "Everything", "GPS", "SDR", "Home"])
        self.assertLess(out.index("GPS"), out.index("SDR"))

    def test_output_is_always_exactly_the_present_set(self):
        canonical = ["Home", "Everything", "Wi-Fi"]
        saved = ["Gone", "Wi-Fi", "AlsoGone", "Home"]
        self.assertEqual(sorted(data.apply_order(canonical, saved)), sorted(canonical))


if __name__ == "__main__":
    unittest.main()

