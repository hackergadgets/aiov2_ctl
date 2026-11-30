import unittest

from ops_gui import data, helpview


class CatalogueTests(unittest.TestCase):
    def test_ids_are_unique(self):
        ids = [a.id for a in data.ACTIONS]
        self.assertEqual(len(ids), len(set(ids)))

    def test_no_two_actions_claim_the_same_key(self):
        seqs = [s for a in data.ACTIONS for s in a.seqs]
        self.assertEqual(len(seqs), len(set(seqs)), "a key sequence is bound twice")

    def test_lookup_by_id(self):
        self.assertIs(data.action("refresh"), data.ACTION_BY_ID["refresh"])
        self.assertEqual(data.action("refresh").handler, "refresh")
        self.assertEqual(data.action("rail-gps").arg, "GPS")
        with self.assertRaises(KeyError):
            data.action("nope")

    def test_every_action_names_a_handler_and_a_key(self):
        for a in data.ACTIONS:
            self.assertTrue(a.handler, a.id)
            self.assertTrue(a.seqs, a.id)
            self.assertTrue(a.keys, a.id)


class AvailabilityTests(unittest.TestCase):
    def ctx(self, **kw):
        return data.action_context(**kw)

    def test_always_on_actions_need_nothing(self):
        bare = self.ctx()
        for id in ("refresh", "theme", "drawer", "quit", "fullscreen", "back", "next-tab"):
            self.assertTrue(data.action(id).is_available(bare), id)

    def test_scan_needs_the_wifi_tab(self):
        self.assertFalse(data.action("scan").is_available(self.ctx(names=["Home"])))
        self.assertTrue(data.action("scan").is_available(self.ctx(names=["Home", "Wi-Fi"])))

    def test_live_needs_the_flipper(self):
        self.assertFalse(data.action("live").is_available(self.ctx(flip_shown=False)))
        self.assertTrue(data.action("live").is_available(self.ctx(flip_shown=True)))

    def test_everything_needs_its_tab(self):
        self.assertFalse(data.action("everything").is_available(self.ctx(names=["Home"])))
        self.assertTrue(data.action("everything").is_available(self.ctx(names=["Everything"])))

    def test_a_rail_action_needs_its_rail(self):
        on = self.ctx(rails={"GPS": "on"})
        self.assertTrue(data.action("rail-gps").is_available(on))
        self.assertTrue(data.action("measure-gps").is_available(on))
        self.assertFalse(data.action("rail-sdr").is_available(on))
        self.assertFalse(data.action("measure-sdr").is_available(on))


class GatingTests(unittest.TestCase):
    def test_the_rail_actions_are_gated_and_the_plain_ones_are_not(self):
        for a in data.ACTIONS:
            if a.id.startswith("rail-") or a.id.startswith("measure-"):
                self.assertTrue(a.gated, a.id)
            else:
                self.assertFalse(a.gated, a.id)


class PaletteTests(unittest.TestCase):
    def test_it_lists_only_the_available_actions(self):
        ctx = data.action_context(names=["Home", "Wi-Fi"], flip_shown=False, rails={"GPS": "on"})
        ids = [a.id for a in data.palette_items(ctx)]
        self.assertIn("scan", ids)
        self.assertIn("rail-gps", ids)
        self.assertNotIn("live", ids)              # no Flipper
        self.assertNotIn("rail-sdr", ids)          # no SDR rail

    def test_the_opener_itself_is_not_offered(self):
        self.assertNotIn("palette", [a.id for a in data.palette_items(data.action_context())])

    def test_the_query_matches_the_label_or_the_keys(self):
        ctx = data.action_context(names=["Wi-Fi"])
        self.assertEqual([a.id for a in data.palette_items(ctx, "scan")], ["scan"])
        self.assertEqual([a.id for a in data.palette_items(ctx, "WI-FI")], ["scan"])   # label, any case
        self.assertIn("refresh", [a.id for a in data.palette_items(ctx, "r")])         # the R key
        self.assertEqual(data.palette_items(ctx, "nothing here"), [])

    def test_order_follows_the_catalogue(self):
        ctx = data.action_context(names=["Wi-Fi", "Everything"], flip_shown=True,
                                  rails={"GPS": "on", "LORA": "on", "SDR": "on", "USB": "on"})
        got = [a.id for a in data.palette_items(ctx)]
        want = [a.id for a in data.ACTIONS if a.palette]
        self.assertEqual(got, want)


class HelpWiringTests(unittest.TestCase):
    def test_help_cards_come_straight_from_the_catalogue(self):
        self.assertEqual(helpview.GENERAL_KEYS, data.action_help_rows("general"))
        self.assertEqual(helpview.KEYS, data.action_help_rows("key"))
        self.assertEqual(helpview.RAILS, data.action_help_rows("rail"))

    def test_the_footer_keys_are_the_catalogue_keys(self):
        self.assertIn(f"{data.action('refresh').seqs[0]}: refresh", data.footer_for("Home", 3))
        self.assertIn(f"{data.action('scan').seqs[0]}: scan", data.footer_for("Wi-Fi", 4))

    def test_the_rails_card_keeps_one_measure_row(self):
        rail = data.action_help_rows("rail")
        measures = [text for _, text in rail if text == data.MEASURE_HINT]
        self.assertEqual(len(measures), 1)


if __name__ == "__main__":
    unittest.main()
