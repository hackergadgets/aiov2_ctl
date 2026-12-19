"""Kit alerts between your own kits over the mesh (#487)."""
import json
import os
import tempfile
import unittest
from unittest import mock

from ops_agent import lora, txguard
from ops_gui import kit_alerts, lora_panel, mesh_hub, notify


def snap(*channels):
    return {"configured_channels": [dict({"name": "", "primary": False, "uplink": False, "downlink": False}, **c)
                                    for c in channels]}


PRIVATE1 = {"index": 1, "name": "kits", "key": lora.KEY_PRIVATE}
DEFAULT0 = {"index": 0, "primary": True, "key": lora.KEY_DEFAULT}


def on(**extra):
    return kit_alerts.config({"kit_alerts": dict({"enabled": True, "channel_index": 1}, **extra)})


class FakeEngine:
    active, mesh = True, ""

    def __init__(self, snapshot):
        self.snap, self.sent = snapshot, []

    def snapshot(self):
        return self.snap

    def connection_token(self):
        return (1, self)

    def send_message(self, text, channel_index=None, want_ack=False, _expected_connection=None):
        assert _expected_connection == self.connection_token()
        self.sent.append((text, channel_index, want_ack))
        return True


class ConfigTests(unittest.TestCase):
    def test_off_by_default_and_bad_values_ignored(self):
        cfg = kit_alerts.config({})
        self.assertFalse(cfg["enabled"])
        self.assertEqual(cfg["channel_index"], 1)
        cfg = kit_alerts.config({"kit_alerts": {"enabled": "yes", "channel_index": 99, "sources": {"watch": False}}})
        self.assertFalse(cfg["enabled"])
        self.assertEqual(cfg["channel_index"], 1)
        self.assertEqual(cfg["sources"], {"watch": False, "bttrackers": True, "silence": True})

    def test_saved_through_settings_store(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "settings.json")
            with mock.patch("ops_gui.data.settings_path", return_value=path):
                self.assertTrue(kit_alerts.save(dict(on(), channel_index=2)))
                self.assertEqual(kit_alerts.load()["channel_index"], 2)
                self.assertTrue(kit_alerts.load()["enabled"])


class FilterTests(unittest.TestCase):
    def entry(self, source="watch", title="Watch: G4ABC", body="heard on 2m"):
        return {"source": source, "title": title, "body": body}

    def test_only_allowed_sources_when_enabled(self):
        self.assertFalse(kit_alerts.should_send(kit_alerts.config({}), self.entry(), kit_alerts.State(), 0))
        self.assertTrue(kit_alerts.should_send(on(), self.entry(), kit_alerts.State(), 0))
        self.assertFalse(kit_alerts.should_send(on(), self.entry("mesh"), kit_alerts.State(), 0))
        self.assertFalse(kit_alerts.should_send(on(), self.entry("kit"), kit_alerts.State(), 0))
        cfg = on(sources={"watch": False})
        self.assertFalse(kit_alerts.should_send(cfg, self.entry(), kit_alerts.State(), 0))
        self.assertTrue(kit_alerts.should_send(cfg, self.entry("bttrackers"), kit_alerts.State(), 0))

    def test_received_kit_message_never_forwarded(self):
        self.assertFalse(kit_alerts.should_send(on(), self.entry(body="KIT:watch x"), kit_alerts.State(), 0))

    def test_dedupe_and_rate_limit(self):
        state = kit_alerts.State()
        self.assertTrue(kit_alerts.should_send(on(), self.entry(), state, 0))
        self.assertFalse(kit_alerts.should_send(on(), self.entry(), state, 10))
        self.assertTrue(kit_alerts.should_send(on(), self.entry(), state, 400))
        state = kit_alerts.State()
        sent = [kit_alerts.should_send(on(), self.entry(title=f"hit {i}"), state, i) for i in range(5)]
        self.assertEqual(sent, [True, True, True, False, False])
        self.assertTrue(kit_alerts.should_send(on(), self.entry(title="later"), state, 100))


class FormatTests(unittest.TestCase):
    def test_tag_and_byte_limit_at_utf8_boundary(self):
        text = kit_alerts.format_message({"source": "watch", "title": "Watch", "body": "é" * 300})
        self.assertTrue(text.startswith("KIT:watch Watch|"))
        self.assertLessEqual(len(text.encode("utf-8")), kit_alerts.MAX_BYTES)
        text.encode("utf-8").decode("utf-8")
        self.assertEqual(kit_alerts.cut_utf8("aé", 2), "a")

    def test_round_trip(self):
        entry = {"source": "bttrackers", "title": "Tracker | following", "body": "AA:BB seen at 3 places"}
        source, title, body = kit_alerts.parse(kit_alerts.format_message(entry))
        self.assertEqual((source, title, body), ("bttrackers", "Tracker / following", "AA:BB seen at 3 places"))
        self.assertIsNone(kit_alerts.parse("hello"))
        self.assertIsNone(kit_alerts.parse("KIT:watch "))

    def test_incoming_only_on_chosen_channel_and_new(self):
        msg = kit_alerts.format_message({"source": "silence", "title": "Radio silence on", "body": ""})
        acts = [{"time": "1", "from": "Kit2", "from_id": "!2", "kind": "text", "channel": 1, "summary": msg},
                {"time": "2", "from": "X", "from_id": "!3", "kind": "text", "channel": 0, "summary": msg},
                {"time": "3", "from": "Me", "from_id": "!1", "kind": "text", "channel": 1, "summary": msg,
                 "sent": True}]
        self.assertEqual(kit_alerts.incoming(acts, None, on()), [])
        self.assertEqual(kit_alerts.incoming(acts, set(), kit_alerts.config({})), [])
        got = kit_alerts.incoming(acts, set(), on())
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][1][0], "kit")
        self.assertEqual(got[0][1][1], "Kit Kit2: Radio silence on")
        self.assertEqual(got[0][1][3], "hot")
        seen = {notify.activity_key(acts[0])}
        self.assertEqual(kit_alerts.incoming(acts, seen, on()), [])


class ChannelAndSendTests(unittest.TestCase):
    def test_refuses_default_public_and_internet_channels(self):
        self.assertTrue(kit_alerts.channel_refusal(snap(DEFAULT0), 0))
        self.assertTrue(kit_alerts.channel_refusal(snap({"index": 0, "primary": True, "key": lora.KEY_NONE}), 0))
        self.assertTrue(kit_alerts.channel_refusal(snap({"index": 2, "key": lora.KEY_PUBLIC_VARIANT}), 2))
        self.assertTrue(kit_alerts.channel_refusal(snap(dict(PRIVATE1, uplink=True)), 1))
        self.assertTrue(kit_alerts.channel_refusal(snap(PRIVATE1), 3))
        self.assertEqual(kit_alerts.channel_refusal(snap(DEFAULT0, PRIVATE1), 1), "")

    def test_transmit_sends_without_ack_on_private_channel(self):
        engine = FakeEngine(snap(DEFAULT0, PRIVATE1))
        self.assertEqual(mesh_hub.kit_transmit(engine, ["KIT:watch a"], 1, silenced=lambda: False), 1)
        self.assertEqual(engine.sent, [("KIT:watch a", 1, False)])

    def test_nothing_sent_on_default_channel(self):
        engine = FakeEngine(snap(DEFAULT0, PRIVATE1))
        self.assertEqual(mesh_hub.kit_transmit(engine, ["KIT:watch a"], 0, silenced=lambda: False), 0)
        self.assertEqual(engine.sent, [])

    def test_nothing_sent_during_radio_silence(self):
        engine = FakeEngine(snap(PRIVATE1))
        self.assertEqual(mesh_hub.kit_transmit(engine, ["KIT:watch a"], 1, silenced=lambda: True), 0)
        self.assertEqual(engine.sent, [])
        engine.mesh = "meshcore"
        self.assertEqual(mesh_hub.kit_transmit(engine, ["KIT:watch a"], 1, silenced=lambda: False), 0)

    def test_radio_silenced_reads_saved_state(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "radio-silence.json")
            self.assertFalse(txguard.radio_silenced(path))
            with open(path, "w") as f:
                json.dump({"before": {"mesh": True}, "since": 1}, f)
            self.assertTrue(txguard.radio_silenced(path))

    def test_pre_silence_hooks_run_and_failures_do_not_block(self):
        calls = []

        def good(timeout):
            calls.append(timeout)

        def bad(timeout):
            raise RuntimeError("radio gone")
        txguard.add_pre_silence_hook(bad)
        txguard.add_pre_silence_hook(good)
        try:
            self.assertGreaterEqual(txguard.before_silence(2.0), 1)
            self.assertEqual(len(calls), 1)
            self.assertLessEqual(calls[0], 2.0)
        finally:
            txguard.remove_pre_silence_hook(bad)
            txguard.remove_pre_silence_hook(good)

    def test_picker_lists_private_channels_only(self):
        s = snap(DEFAULT0, PRIVATE1, {"index": 2, "key": lora.KEY_PUBLIC_VARIANT})
        self.assertEqual([n for n, _ in lora_panel.kit_channel_choices(s, 1)], [1])
        self.assertEqual([n for n, _ in lora_panel.kit_channel_choices(s, 2)], [1, 2])


if __name__ == "__main__":
    unittest.main()


def test_ambiguous_or_missing_channel_metadata_fails_closed():
    assert kit_alerts.channel_refusal(snap(PRIVATE1, PRIVATE1), 1)
    assert kit_alerts.channel_refusal({"configured_channels": [PRIVATE1]}, 1)
    assert not on(channel_index=True)["enabled"]
    assert not on(channel_index=-1)["enabled"]
    assert not on(enabled=2)["enabled"]


def test_transition_to_silence_during_channel_check():
    engine = FakeEngine(snap(PRIVATE1))
    assert mesh_hub.kit_transmit(engine, ["KIT:watch test"], 1, mock.Mock(side_effect=[False, True])) == 0
    assert not engine.sent


def test_unreadable_silence_state_blocks_alerts(tmp_path):
    marker = tmp_path / "state"
    marker.write_text("broken")
    assert txguard.radio_silenced(marker)
    with mock.patch("os.lstat", side_effect=PermissionError):
        assert txguard.radio_silenced(marker)
