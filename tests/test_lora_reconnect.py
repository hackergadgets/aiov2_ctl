"""The LoRa connection lifecycle: reconnecting cleanly after a drop. No radio and no Meshtastic library are
needed; a stand-in bus and stand-in interfaces take their place. These tests cover the drop handling, the
connection generation that ignores late callbacks, cleanup done off the lock, the backoff, and the rule that a
reconnect never replays an old message."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops_agent import lora  # noqa: E402


class Bus:
    def __init__(self):
        self.listeners = {}

    def subscribe(self, listener, topic):
        if listener not in self.listeners.setdefault(topic, []):
            self.listeners[topic].append(listener)

    def unsubscribe(self, listener, topic):
        self.listeners[topic].remove(listener)

    def send(self, topic, **data):
        for listener in list(self.listeners.get(topic, [])):
            listener(**data)


class Link:
    def __init__(self):
        self.closed = 0

    def close(self):
        self.closed += 1


class LockAwareLink(Link):
    """A link whose close() records whether the engine lock was free at the time, so a test can prove that
    cleanup happens OUTSIDE the state lock."""

    def __init__(self, engine):
        super().__init__()
        self.engine = engine
        self.lock_free_on_close = None

    def close(self):
        got = self.engine.lock.acquire(blocking=False)
        if got:
            self.engine.lock.release()
        self.lock_free_on_close = got
        super().close()


def text_packet(number, text="hello"):
    return {"from": 0xBEEF, "fromId": "!0000beef", "id": number, "channel": 0,
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": text}}


def engine(bus, link=None):
    e = lora.LoRa()
    e.interface = link if link is not None else Link()
    e.active = True
    e.connection_status = "Connected (TCP)"
    with mock.patch.object(lora, "_pubsub", return_value=bus):
        e._listen()
    return e


class BackoffTests(unittest.TestCase):
    def test_the_wait_grows_and_is_capped(self):
        delays = [lora.reconnect_delay(n) for n in range(1, 8)]
        self.assertEqual(delays[0], lora.RECONNECT_BASE_SECONDS)
        self.assertTrue(all(b >= a for a, b in zip(delays, delays[1:])), "never shrinks")
        self.assertLessEqual(max(delays), lora.RECONNECT_CAP_SECONDS)
        self.assertEqual(lora.reconnect_delay(0), 0.0)


class DropTests(unittest.TestCase):
    def test_a_drop_tears_the_connection_down_not_just_a_flag(self):
        bus = Bus()
        link = Link()
        e = engine(bus, link)
        e.device = "/dev/ttyACM0"
        bus.send("meshtastic.connection.lost", interface=link)
        self.assertFalse(e.active)
        self.assertIsNone(e.interface)                       # the interface is let go, not left in place
        self.assertEqual(link.closed, 1)                     # and closed
        self.assertEqual(bus.listeners["meshtastic.receive"], [])        # subscriptions removed
        self.assertEqual(bus.listeners["meshtastic.connection.lost"], [])
        self.assertEqual(e.connection_status, "Connection lost")
        self.assertEqual(e.device, "/dev/ttyACM0")           # the chosen device is kept for the reconnect
        self.assertGreater(e.next_connect_time, lora.time.time())        # a backed-off retry is scheduled

    def test_cleanup_happens_off_the_lock(self):
        bus = Bus()
        e = lora.LoRa()
        link = LockAwareLink(e)
        e.interface = link
        e.active = True
        e.connection_status = "Connected (TCP)"
        with mock.patch.object(lora, "_pubsub", return_value=bus):
            e._listen()
        bus.send("meshtastic.connection.lost", interface=link)
        self.assertTrue(link.lock_free_on_close, "the interface was closed without holding the state lock")

    def test_another_connections_loss_is_not_ours(self):
        bus = Bus()
        e = engine(bus)
        bus.send("meshtastic.connection.lost", interface=Link())
        self.assertTrue(e.active)

    def test_a_second_loss_notice_for_the_same_connection_is_ignored(self):
        bus = Bus()
        link = Link()
        e = engine(bus, link)
        e._on_lost(interface=link)
        e._on_lost(interface=link)                           # a late, repeated notice
        self.assertEqual(link.closed, 1, "the interface is closed once, not again")


class GenerationTests(unittest.TestCase):
    def test_a_late_packet_after_teardown_is_ignored(self):
        bus = Bus()
        e = engine(bus)
        link = e.interface
        bus.send("meshtastic.receive", packet=text_packet(1), interface=link)
        self.assertEqual(len(e.snapshot()["messages"]), 1)
        e._on_lost(interface=link)                           # connection torn down, generation bumped
        # a stale callback still fired by the library for the old connection must change nothing
        e._on_receive(text_packet(2, "late"), interface=link)
        self.assertEqual(len(e.snapshot()["messages"]), 1)

    def test_a_connect_result_from_an_attempt_torn_down_midway_is_discarded(self):
        e = lora.LoRa()
        built = []

        def factory(host, port):
            e._generation += 1                               # simulate a teardown while we were connecting
            link = Link()
            built.append(link)
            return link

        with mock.patch.object(lora.bootstrap, "MESHTASTIC_AVAILABLE", True), \
             mock.patch.object(lora.bootstrap, "MESHTASTIC_HOST", "127.0.0.1"), \
             mock.patch.object(lora.bootstrap, "MESHTASTIC_PORT", 4403), \
             mock.patch.object(lora.bootstrap, "_create_tcp_interface", side_effect=factory):
            e.connect()
        self.assertFalse(e.active, "the stale connection is not made live")
        self.assertIsNone(e.interface)
        self.assertEqual(built[0].closed, 1, "the orphaned interface is closed")


class ConnectTests(unittest.TestCase):
    def tcp(self, e, factory):
        with mock.patch.object(lora.bootstrap, "MESHTASTIC_AVAILABLE", True), \
             mock.patch.object(lora.bootstrap, "MESHTASTIC_HOST", "127.0.0.1"), \
             mock.patch.object(lora.bootstrap, "MESHTASTIC_PORT", 4403), \
             mock.patch.object(lora.bootstrap, "_create_tcp_interface", side_effect=factory), \
             mock.patch.object(lora, "_pubsub", return_value=Bus()):
            e.connect()

    def test_the_radio_io_runs_off_the_lock(self):
        e = lora.LoRa()
        seen = {}

        def factory(host, port):
            got = e.lock.acquire(blocking=False)
            if got:
                e.lock.release()
            seen["lock_free"] = got
            return Link()

        self.tcp(e, factory)
        self.assertTrue(seen["lock_free"], "the connection was built without holding the state lock")
        self.assertTrue(e.active)

    def test_a_failed_connect_schedules_a_backed_off_retry(self):
        e = lora.LoRa()
        self.tcp(e, lambda host, port: (_ for _ in ()).throw(ConnectionRefusedError(111, "refused")))
        self.assertFalse(e.active)
        self.assertEqual(e.reconnect_attempt, 1)
        self.assertGreater(e.next_connect_time, lora.time.time())

    def test_the_backoff_is_respected(self):
        e = lora.LoRa()
        e.next_connect_time = lora.time.time() + 999
        calls = []
        self.tcp(e, lambda host, port: calls.append(1) or Link())
        self.assertEqual(calls, [], "no attempt while still backing off")
        self.assertFalse(e.active)

    def test_a_successful_connect_clears_the_backoff(self):
        e = lora.LoRa()
        e.reconnect_attempt = 3
        e.next_connect_time = 0.0
        self.tcp(e, lambda host, port: Link())
        self.assertTrue(e.active)
        self.assertEqual(e.reconnect_attempt, 0)
        self.assertEqual(e.next_connect_time, 0.0)


class NoReplayTests(unittest.TestCase):
    def test_a_reconnect_does_not_replay_a_message_already_seen(self):
        bus = Bus()
        e = engine(bus)
        bus.send("meshtastic.receive", packet=text_packet(7), interface=e.interface)
        self.assertEqual(len(e.snapshot()["messages"]), 1)
        # the connection drops and a new one comes up (re-subscribes on the same bus)
        e._on_lost(interface=e.interface)
        e.interface = Link()
        e.active = True
        with mock.patch.object(lora, "_pubsub", return_value=bus):
            e._listen()
        # the radio re-announces the same packet after the reconnect: it must not be delivered a second time
        bus.send("meshtastic.receive", packet=text_packet(7), interface=e.interface)
        self.assertEqual(len(e.snapshot()["messages"]), 1, "the old message is not replayed")
        # a genuinely new packet still gets through
        bus.send("meshtastic.receive", packet=text_packet(8, "new"), interface=e.interface)
        self.assertEqual(len(e.snapshot()["messages"]), 2)


if __name__ == "__main__":
    unittest.main()
