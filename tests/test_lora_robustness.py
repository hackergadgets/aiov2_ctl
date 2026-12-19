"""Hardening the LoRa messaging engine (epic #245): a send is decided up front and never repeated (#255),
acknowledgement deadlines run on the monotonic clock (#256), the node collections stay bounded (#257), and radio
work runs off the Qt thread through a worker queue (#254). No radio and no Qt are needed: a stand-in bus and
stand-in connections take their place, and the worker is driven with a plain fake engine."""
import os
import queue
import sys
import threading
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops_agent import bootstrap, delivery, lora  # noqa: E402
from tests.test_mesh_connection import Bus, Link, engine, text_packet  # noqa: E402
from tests.test_mesh_delivery import Radio  # noqa: E402


class TypeErrorRadio(Link):
    """A connection whose sendText always raises, to prove a failure never triggers a second send."""

    def __init__(self):
        super().__init__()
        self.calls = 0

    def sendText(self, text, channelIndex=0, wantAck=False):
        self.calls += 1
        raise TypeError("the old reason a retry was attempted")


class OldApiRadio(Link):
    """A library old enough that sendText takes only the text: no channel, no acknowledgement."""

    def __init__(self):
        super().__init__()
        self.calls = []

    def sendText(self, text):
        self.calls.append(text)
        return {"id": 500}


# ---- issue #255: no ambiguous retries, never send twice
class SendAdapterTests(unittest.TestCase):
    def test_the_one_call_is_worked_out_from_the_signature(self):
        self.assertEqual(lora.sendtext_call((set(), True), 2, True),
                         ({"channelIndex": 2, "wantAck": True}, True, None))
        self.assertEqual(lora.sendtext_call(({"text", "channelIndex", "wantAck"}, False), 0, True),
                         ({"channelIndex": 0, "wantAck": True}, True, None))
        self.assertEqual(lora.sendtext_call(None, 0, False), ({"channelIndex": 0}, False, None),
                         "an unreadable signature is treated as the modern keyword API")

    def test_a_channel_the_library_cannot_select_is_reported_not_sent_on_zero(self):
        kwargs, ack, error = lora.sendtext_call(({"text"}, False), 3, False)
        self.assertIsNone(kwargs)
        self.assertFalse(ack)
        self.assertIn("channel 3", error)

    def test_an_acknowledgement_the_library_cannot_ask_for_is_dropped_the_text_still_goes(self):
        self.assertEqual(lora.sendtext_call(({"text"}, False), 0, True), ({}, False, None))

    def test_a_send_that_raises_is_never_retried(self):
        radio = TypeErrorRadio()
        e = engine(Bus(), radio)
        self.assertFalse(e.send_message("hello"))
        self.assertEqual(radio.calls, 1, "a TypeError must not trigger a second send")
        self.assertFalse(e.snapshot()["last_tx_ok"])

    def test_an_unsupported_channel_sends_nothing_and_channel_zero_still_works(self):
        radio = OldApiRadio()
        e = engine(Bus(), radio)
        self.assertFalse(e.send_message("hello", channel_index=3))
        self.assertEqual(radio.calls, [], "nothing goes on the air for a channel the library cannot select")
        self.assertTrue(e.send_message("hello", channel_index=0, want_ack=True))
        self.assertIn("cannot request an acknowledgement", e.snapshot()["last_tx_status"])
        self.assertEqual(radio.calls, ["hello"], "channel zero sends once, with the acknowledgement dropped")
        self.assertEqual(e.snapshot()["messages"][-1]["delivery"]["state"], delivery.HANDED)


class TcpEndpointTests(unittest.TestCase):
    def test_host_and_port_go_under_the_keywords_the_library_takes(self):
        self.assertEqual(bootstrap.tcp_interface_call(["self", "hostname", "portNumber"], "h", 4404),
                         ([], {"hostname": "h", "portNumber": 4404}, None))

    def test_a_library_without_a_port_keyword_keeps_the_default_but_refuses_another_port(self):
        self.assertEqual(bootstrap.tcp_interface_call(["self", "hostname"], "h", 4403),
                         ([], {"hostname": "h"}, None))
        args, kwargs, error = bootstrap.tcp_interface_call(["self", "hostname"], "h", 9000)
        self.assertEqual((args, kwargs), ([], {}))
        self.assertIn("9000", error, "the configured port is never silently dropped")

    def test_an_unrecognised_signature_passes_host_and_port_together_never_host_alone(self):
        self.assertEqual(bootstrap.tcp_interface_call(["self", "cfg"], "h", 4403), (["h", 4403], {}, None))


# ---- issue #256: monotonic deadlines for acknowledgements
class MonotonicDeadlineTests(unittest.TestCase):
    def test_the_record_keeps_wall_time_for_display_and_monotonic_for_the_deadline(self):
        d = delivery.new_delivery(10, True, now=1000.0, mono=5.0)
        self.assertEqual(d["sent_at"], 1000.0)
        self.assertEqual(d["sent_mono"], 5.0)
        self.assertEqual(delivery.after_time(d, 64.0)["state"], delivery.WAITING)
        self.assertEqual(delivery.after_time(d, 70.0)["state"], delivery.NO_ACK)

    def test_a_wall_clock_jump_does_not_move_the_deadline(self):
        d = delivery.new_delivery(10, True, now=1000.0, mono=5.0)
        d["sent_at"] = -1_000_000.0                 # the handheld synced its clock and it leapt
        self.assertEqual(delivery.after_time(d, 64.0)["state"], delivery.WAITING,
                         "the deadline reads the monotonic clock, not the wall clock")

    def test_a_dropped_connection_forgets_the_deliveries_it_owned(self):
        bus, radio = Bus(), Radio()
        e = engine(bus, radio)
        e.send_message("hi", want_ack=True)
        self.assertTrue(e.deliveries)
        e._on_lost(interface=radio)
        self.assertEqual(e.deliveries, {}, "a packet id is only unique within one connection")
        self.assertEqual(e._early_answers, {})

    def test_an_early_answer_no_message_claims_is_expired(self):
        e = lora.LoRa()
        now = time.monotonic()
        e._early_answers[42] = ("NONE", now - (delivery.EARLY_ANSWER_TTL_SECONDS + 1))
        e._early_answers[43] = ("NONE", now)
        with e.lock:
            e._prune_early_answers_locked(now)
        self.assertNotIn(42, e._early_answers)
        self.assertIn(43, e._early_answers)


# ---- issue #257: bound and check what comes off the radio
class NodeBoundsTests(unittest.TestCase):
    def test_the_node_list_is_held_under_the_cap_and_the_eviction_is_counted(self):
        e = lora.LoRa()
        e.active = True
        nodes = {"!%08x" % i: {"user": {"shortName": str(i)}} for i in range(lora.MAX_NODES + 12)}
        e.interface = types.SimpleNamespace(nodes=nodes)
        e.refresh_nodes()
        snap = e.snapshot()
        self.assertLessEqual(snap["limits"]["nodes"], lora.MAX_NODES)
        self.assertGreaterEqual(snap["limits"]["evicted"], 12)

    def test_a_node_not_heard_here_for_too_long_is_dropped_with_its_history_and_series(self):
        e = lora.LoRa()
        old = time.monotonic() - (lora.NODE_TTL_SECONDS + 10)
        e.node_info = {"!a": {"user": {}}, "!b": {"user": {}}}
        e._node_seen = {"!a": old, "!b": time.monotonic()}
        e.node_history["!a"] = [{"lat": 1.0, "lon": 2.0, "time": 1.0}]
        e.node_series["!a"] = {"snr": [(1.0, 2.0)]}
        with e.lock:
            e._prune_nodes_locked()
        self.assertNotIn("!a", e.node_info)
        self.assertNotIn("!a", e.node_history)
        self.assertNotIn("!a", e.node_series)
        self.assertIn("!b", e.node_info)
        self.assertEqual(e.nodes_evicted, 1)

    def test_state_put_in_without_a_heard_here_time_is_never_aged_out(self):
        e = lora.LoRa()
        e.node_info = {"!a": {"position": {"latitude": 51.0, "longitude": 0.0}}}
        with e.lock:
            e._prune_nodes_locked()
        self.assertIn("!a", e.node_info, "a node heard here leaves a timestamp; injected state has none")

    def test_a_packet_that_is_not_a_dict_is_rejected_and_counted(self):
        bus, radio = Bus(), Radio()
        e = engine(bus, radio)
        bus.send("meshtastic.receive", packet="not a packet", interface=radio)
        self.assertEqual(e.snapshot()["limits"]["rejected"], 1)

    def test_an_oversized_message_is_bounded_in_what_is_kept(self):
        bus, radio = Bus(), Radio()
        e = engine(bus, radio)
        bus.send("meshtastic.receive", interface=radio, packet=text_packet(55, "x" * 4000))
        kept = [m for m in e.snapshot()["messages"] if m.get("text")]
        self.assertTrue(kept)
        self.assertTrue(all(len(m["text"]) <= lora.MAX_TEXT_LENGTH for m in kept))
        e.send_message("y" * 4000, channel_index=0)
        self.assertEqual(len(e.snapshot()["messages"][-1]["text"]), lora.MAX_TEXT_LENGTH)


# ---- issue #254: LoRa work off the Qt thread
class FakeEngine:
    """Stands in for the LoRa engine so the worker can be driven without a radio. A send can be made to block on
    a gate, so a second send can be offered while the first is still running."""

    def __init__(self):
        self.sends = []
        self.snapshots = 0
        self.gate = threading.Event()
        self.block_sends = False

    def refresh_nodes(self):
        pass

    def snapshot(self):
        self.snapshots += 1
        return {"n": self.snapshots}

    def send_message(self, text, channel_index=None, want_ack=False):
        self.sends.append(text)
        if self.block_sends:
            self.gate.wait(timeout=2.0)
        return True


class WorkerTests(unittest.TestCase):
    def test_an_unexpected_send_exception_completes_without_replaying(self):
        from unittest.mock import Mock

        eng = FakeEngine()
        eng.send_message = Mock(side_effect=[RuntimeError("radio result failed"), True])
        results = queue.Queue()
        worker = lora.LoRaWorker(eng, results.put).start()
        try:
            self.assertTrue(worker.submit_send("first"))
            failed = results.get(timeout=2)
            self.assertEqual(failed["kind"], lora.LoRaWorker.SEND)
            self.assertFalse(failed["ok"])
            self.assertTrue(failed["outcome_unknown"])
            self.assertEqual(eng.send_message.call_count, 1)
            self.assertTrue(worker.submit_send("second"))
            self.assertTrue(results.get(timeout=2)["ok"])
            self.assertEqual(eng.send_message.call_count, 2)
        finally:
            worker.stop()

    def test_final_connection_check_can_fail_without_losing_the_result(self):
        from unittest.mock import Mock, patch

        eng = FakeEngine()
        eng.connection_token = Mock(side_effect=OSError("offline"))
        eng.send_message = Mock(side_effect=RuntimeError("private draft"))
        results = []
        worker = lora.LoRaWorker(eng, results.append)
        with patch.object(lora, "debug") as log:
            worker._do_send(("private draft", 0, True, (1, object()), None))
            self.assertNotIn("private draft", str(log.call_args_list))
        self.assertEqual(eng.send_message.call_count, 1)
        self.assertTrue(results[0]["connection_changed"])
        self.assertTrue(results[0]["outcome_unknown"])

    def test_refresh_requests_coalesce(self):
        worker = lora.LoRaWorker(FakeEngine(), lambda result: None)   # not started: the flag stays set
        self.assertTrue(worker.submit_refresh())
        self.assertFalse(worker.submit_refresh(), "a refresh already waiting is not queued again")

    def test_a_second_send_is_refused_while_one_is_in_flight(self):
        eng = FakeEngine()
        eng.block_sends = True
        results = []
        landed = threading.Event()

        def deliver(result):
            results.append(result)
            if result["kind"] == lora.LoRaWorker.SEND:
                landed.set()

        worker = lora.LoRaWorker(eng, deliver).start()
        try:
            self.assertTrue(worker.submit_send("a"))
            deadline = time.time() + 2.0
            while not eng.sends and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(eng.sends, ["a"], "the worker has picked the first send up")
            self.assertFalse(worker.submit_send("b"), "no second send while the first is in flight")
            eng.gate.set()
            self.assertTrue(landed.wait(2.0), "the send result came back")
            self.assertTrue(worker.submit_send("c"), "a send is accepted again once the first has landed")
            deadline = time.time() + 2.0
            while eng.sends != ["a", "c"] and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(eng.sends, ["a", "c"], "the refused send 'b' never reached the radio")
        finally:
            worker.stop()

    def test_every_operation_hands_back_a_snapshot(self):
        eng = FakeEngine()
        results = []
        got = threading.Event()

        def deliver(result):
            results.append(result)
            got.set()

        worker = lora.LoRaWorker(eng, deliver).start()
        try:
            worker.submit_refresh()
            self.assertTrue(got.wait(2.0))
            self.assertEqual(results[0]["kind"], lora.LoRaWorker.REFRESH)
            self.assertIsNotNone(results[0]["snapshot"])
        finally:
            worker.stop()


if __name__ == "__main__":
    unittest.main()


class CheckinDeadlineTests(unittest.TestCase):
    def test_expired_worker_entry_never_calls_the_radio(self):
        from unittest.mock import Mock
        output = []
        radio = Mock()
        radio.snapshot.return_value = {}
        worker = lora.LoRaWorker(radio, output.append)
        worker._do_send(("CHECKIN lat=52.00000 lon=-1.00000", 1, False, None, 0))
        radio.send_message.assert_not_called()
        self.assertTrue(output[-1]["expired"])
        self.assertFalse(output[-1]["ok"])
