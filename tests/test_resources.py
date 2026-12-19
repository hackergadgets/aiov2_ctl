import unittest

from ops_gui import resources as r


class RailForTests(unittest.TestCase):
    def test_rail_names(self):
        self.assertEqual(r.rail_for("sdr"), "SDR")
        self.assertEqual(r.rail_for("gps"), "GPS")
        self.assertEqual(r.rail_for("lora"), "LoRa")

    def test_wifi_monitor_has_no_rail(self):
        self.assertIsNone(r.rail_for("wifi_monitor"))


class NeedsTests(unittest.TestCase):
    def test_needs_none_consumers(self):
        for name in ("Home", "Everything", "Power", "Settings",
                     "Help", "Wiki", "Apps", "Network", "Bluetooth", "IGA"):
            self.assertEqual(r.needs_for(name), set(), name)

    def test_needs_radio_consumers(self):
        self.assertEqual(r.needs_for("SDR"), {"sdr"})
        self.assertEqual(r.needs_for("GPS"), {"gps"})
        self.assertEqual(r.needs_for("LoRa"), {"lora"})
        self.assertEqual(r.needs_for("Marauder"), {"wifi_monitor"})
        self.assertEqual(r.needs_for("Wi-Fi"), {"wifi_monitor"})

    def test_only_sdr_is_background_capable(self):
        self.assertTrue(r.is_background_capable("SDR"))
        self.assertFalse(r.is_background_capable("GPS"))
        self.assertFalse(r.is_background_capable("Marauder"))


class MonitorHandoffTests(unittest.TestCase):
    def test_refusal_keeps_the_original_holder(self):
        owned = {"Wi-Fi": object()}
        self.assertIn("still running", r.release_monitor_for("Marauder", lambda: owned, lambda _: False,
                                                              lambda _: self.fail("stopped without consent")))

    def test_both_directions_wait_for_the_old_process(self):
        for holder, target in (("Wi-Fi", "Marauder"), ("Marauder", "Wi-Fi")):
            with self.subTest(holder=holder):
                owned = {holder: object()}
                self.assertIn("has not released", r.release_monitor_for(target, lambda: owned,
                                                                         lambda _: True, lambda _: None))
                self.assertEqual(r.release_monitor_for(target, lambda: owned, lambda _: True, owned.pop), "")
                self.assertFalse(owned)

    def test_confirmation_does_not_apply_to_a_replaced_process(self):
        owned = {"Wi-Fi": object()}

        def confirm(_text):
            owned["Wi-Fi"] = object()
            return True

        self.assertIn("changed", r.release_monitor_for("Marauder", lambda: owned, confirm,
                                                       lambda _: self.fail("stopped the replacement")))


class PlanTests(unittest.TestCase):
    def test_sdr_to_browser_keeps_sdr_no_prompt(self):
        # Listening on the SDR tab, then opening the IGA browser: the SDR keeps playing, silently.
        p = r.plan("IGA", r.needs_for("IGA"),
                   held={"sdr": "SDR"}, background_users={"sdr"},
                   rail_state={"SDR": True}, user_locked=set())
        self.assertIn("sdr", p.keep)
        self.assertEqual(p.stop, set())
        self.assertEqual(p.rails_off, [])
        self.assertEqual(p.prompts, [])

    def test_unpowered_background_sdr_is_released_without_a_prompt(self):
        for holder in ("SDR", "Radio"):
            with self.subTest(holder=holder):
                held = {"sdr": holder}
                p = r.plan("Home", set(), held, {"sdr"}, {"SDR": False}, set())
                self.assertEqual(p.stop, {"sdr"})
                self.assertEqual(p.keep, set())
                self.assertEqual(p.start, set())
                self.assertEqual(p.rails_on, [])
                self.assertEqual(p.prompts, [])
                self.assertEqual(r.after_plan(p, held, "Home"), {})

    def test_foreground_sdr_request_can_still_turn_the_rail_on(self):
        p = r.plan("SDR", {"sdr"}, {}, set(), {"SDR": False}, set())
        self.assertEqual(p.start, {"sdr"})
        self.assertEqual(p.rails_on, ["SDR"])
        self.assertEqual([prompt["kind"] for prompt in p.prompts], ["rail_on"])

    def test_read_only_tab_switch_preserves_the_owner_of_background_sdr(self):
        owner = {"sdr": "SDR"}
        for target, needed in (("Home", set()), ("Ghost", {"sdr"}), ("IGA", set())):
            plan = r.plan(target, needed, owner, {"sdr"}, {"SDR": True}, set())
            owner = r.after_plan(plan, owner, target)
            self.assertEqual(owner, {"sdr": "SDR"})

    def test_after_plan_distinguishes_kept_started_and_released_engines(self):
        plan = r.Plan(keep={"sdr"}, start={"gps"}, stop={"lora"})
        self.assertEqual(r.after_plan(plan, {"sdr": "SDR", "lora": "LoRa"}, "Ghost"),
                         {"sdr": "SDR", "gps": "Ghost"})

    def test_needs_none_consumer_empty_plan(self):
        p = r.plan("Home", r.needs_for("Home"),
                   held={}, background_users=set(),
                   rail_state={}, user_locked=set())
        self.assertFalse(p.changes)
        self.assertEqual(p.prompts, [])
        self.assertEqual(p.start, set())
        self.assertEqual(p.stop, set())

    def test_handover_prompt_when_target_needs_held_resource(self):
        # Marauder needs the Wi-Fi radio that the active Wi-Fi capture is holding -> hand over.
        p = r.plan("Marauder", r.needs_for("Marauder"),
                   held={"wifi_monitor": "Wi-Fi"}, background_users=set(),
                   rail_state={}, user_locked=set())
        self.assertIn("wifi_monitor", p.stop)
        self.assertIn("wifi_monitor", p.start)
        kinds = [pr["kind"] for pr in p.prompts]
        self.assertIn("handover", kinds)
        handover = next(pr for pr in p.prompts if pr["kind"] == "handover")
        self.assertEqual(handover["resource"], "wifi_monitor")
        self.assertIn("Wi-Fi radio", handover["text"])
        self.assertIn("Wi-Fi capture", handover["text"])  # the WHY / context

    def test_rail_on_prompt_when_rail_off_and_needed(self):
        # Moving to the GPS tab with the GPS rail off -> a rail_on prompt with context.
        p = r.plan("GPS", r.needs_for("GPS"),
                   held={}, background_users=set(),
                   rail_state={"GPS": False}, user_locked=set())
        self.assertIn("gps", p.start)
        self.assertEqual(p.rails_on, ["GPS"])
        rail_on = next(pr for pr in p.prompts if pr["kind"] == "rail_on")
        self.assertEqual(rail_on["rail"], "GPS")
        self.assertIn("GPS", rail_on["text"])
        self.assertIn("rail on", rail_on["text"])

    def test_no_rail_on_prompt_when_rail_already_on(self):
        p = r.plan("GPS", r.needs_for("GPS"),
                   held={}, background_users=set(),
                   rail_state={"GPS": True}, user_locked=set())
        self.assertEqual(p.rails_on, [])
        self.assertEqual([pr for pr in p.prompts if pr["kind"] == "rail_on"], [])

    def test_user_locked_rail_not_auto_turned_off(self):
        # Leaving the GPS tab for a passive tab would free the GPS rail, but the user locked it on.
        p = r.plan("Home", r.needs_for("Home"),
                   held={"gps": "GPS"}, background_users=set(),
                   rail_state={"GPS": True}, user_locked={"GPS"})
        self.assertIn("gps", p.stop)          # the engine still stops
        self.assertNotIn("GPS", p.rails_off)  # but the rail is left on
        self.assertEqual([pr for pr in p.prompts if pr["kind"] == "rail_off"], [])

    def test_rail_off_prompt_when_resource_torn_down(self):
        # Leaving GPS for a passive tab, rail not locked -> tear down and offer to free the rail.
        p = r.plan("Home", r.needs_for("Home"),
                   held={"gps": "GPS"}, background_users=set(),
                   rail_state={"GPS": True}, user_locked=set())
        self.assertIn("gps", p.stop)
        self.assertEqual(p.rails_off, ["GPS"])
        rail_off = next(pr for pr in p.prompts if pr["kind"] == "rail_off")
        self.assertEqual(rail_off["rail"], "GPS")

    def test_ghost_sharing_running_sdr_no_handover(self):
        # SDR already playing (background), move to Ghost whose active tool needs sdr: it reads the
        # running engine, so keep it - no hand-over, no prompt.
        p = r.plan("Ghost", {"sdr"},
                   held={"sdr": "SDR"}, background_users={"sdr"},
                   rail_state={"SDR": True}, user_locked=set())
        self.assertIn("sdr", p.keep)
        self.assertEqual(p.stop, set())
        self.assertEqual(p.prompts, [])

    def test_keeping_own_resource_no_prompt(self):
        # Staying on the SDR tab with SDR already up: nothing to do.
        p = r.plan("SDR", r.needs_for("SDR"),
                   held={"sdr": "SDR"}, background_users=set(),
                   rail_state={"SDR": True}, user_locked=set())
        self.assertIn("sdr", p.keep)
        self.assertEqual(p.start, set())
        self.assertEqual(p.prompts, [])


class ExclusiveTuneTests(unittest.TestCase):
    def test_driver_request_prompts_before_taking_over_a_background_receiver(self):
        result = r.plan("SDR", {"sdr"}, {"sdr": "Ghost sweep"}, {"sdr"},
                        {"SDR": True}, {"SDR"}, exclusive={"sdr"})
        self.assertEqual(result.stop, {"sdr"})
        self.assertEqual(result.start, {"sdr"})
        self.assertEqual([prompt["kind"] for prompt in result.prompts], ["handover"])
        self.assertIn("Ghost sweep", result.prompts[0]["text"])
        self.assertEqual(result.rails_on, [])

    def test_idle_owned_receiver_needs_no_extra_confirmation(self):
        result = r.plan("SDR", {"sdr"}, {"sdr": "SDR"}, {"sdr"},
                        {"SDR": True}, {"SDR"}, exclusive={"sdr"})
        self.assertEqual(result.keep, {"sdr"})
        self.assertEqual(result.prompts, [])


if __name__ == "__main__":
    unittest.main()


def test_sdr_handover_checks_release_before_allowing_start():
    owned = {"Radio": object()}
    prompts = []
    reason = r.release_for("AIS ships", lambda: owned, lambda text: prompts.append(text) or True,
                           owned.pop, resource="sdr", released=lambda: False)
    assert prompts == ["The radio is in use by Radio. Take it over for AIS ships?"]
    assert not owned and "has not released" in reason


def test_sdr_handover_refuses_replaced_owner():
    owned = {"SDR": object()}
    stopped = []

    def confirm(text):
        owned["SDR"] = object()
        return True

    assert "changed" in r.release_for("APRS", lambda: owned, confirm, stopped.append, resource="sdr")
    assert not stopped
