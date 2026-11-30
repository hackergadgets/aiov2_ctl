"""The LoRa connection lifecycle: reconnecting cleanly after a drop. No radio and no Meshtastic library are
needed; a stand-in bus and stand-in interfaces take their place. These tests cover the drop handling, the
connection generation that ignores late callbacks, cleanup done off the lock, the backoff, and the rule that a
reconnect never replays an old message."""
import os
import sys
import threading
from contextlib import ExitStack
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops_agent import delivery, lora  # noqa: E402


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
        self.assertEqual(lora.reconnect_delay(10 ** 9), lora.RECONNECT_CAP_SECONDS)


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


class BoundedLifecycleTests(unittest.TestCase):
    def tcp_context(self, factory, bus=None):
        stack = ExitStack()
        stack.enter_context(mock.patch.object(lora.bootstrap, "MESHTASTIC_AVAILABLE", True))
        stack.enter_context(mock.patch.object(lora.bootstrap, "MESHTASTIC_HOST", "127.0.0.1"))
        stack.enter_context(mock.patch.object(lora.bootstrap, "MESHTASTIC_PORT", 4403))
        stack.enter_context(mock.patch.object(lora.bootstrap, "_create_tcp_interface", side_effect=factory))
        stack.enter_context(mock.patch.object(lora, "_pubsub", return_value=bus or Bus()))
        stack.enter_context(mock.patch.object(lora, "CONNECT_WAIT_SECONDS", 0.1))
        stack.enter_context(mock.patch.object(lora, "CLEANUP_WAIT_SECONDS", 0.01))
        return stack

    def test_hung_constructor_times_out_without_accumulating_attempts(self):
        e = lora.LoRa()
        entered, release = threading.Event(), threading.Event()
        link, calls = Link(), []
        def factory(host, port):
            calls.append((host, port))
            entered.set()
            release.wait(2)
            return link
        with self.tcp_context(factory):
            try:
                e.connect()
                self.assertTrue(entered.is_set())
                worker = e._attempt_thread
                self.assertIsNotNone(worker)
                self.assertFalse(e.connecting)
                self.assertFalse(e.active)
                self.assertIn("timed out", e.connection_status)
                self.assertTrue(e.snapshot()["lifecycle_busy"])
                for _ in range(10):
                    e.next_connect_time = 0
                    e.connect()
                self.assertEqual(len(calls), 1)
            finally:
                release.set()
                worker.join(1)
            self.assertFalse(worker.is_alive())
            self.assertEqual(link.closed, 1)
            self.assertIsNone(e.interface)

    def test_late_failure_cannot_overwrite_closed_state_or_schedule_a_retry(self):
        e = lora.LoRa()
        release = threading.Event()
        def factory(host, port):
            release.wait(2)
            raise OSError("late failure")
        with self.tcp_context(factory):
            e.connect()
            worker = e._attempt_thread
            e.close()
            attempt = e.reconnect_attempt
            release.set()
            worker.join(1)
            self.assertEqual(e.connection_status, "Closed")
            self.assertEqual(e.reconnect_attempt, attempt)
            e.next_connect_time = 0
            e.connect()
            self.assertIsNone(e._attempt_thread)

    def test_blocked_cleanup_does_not_block_snapshots_close_or_start_another_attempt(self):
        e, bus = lora.LoRa(), Bus()
        release, entered = threading.Event(), threading.Event()
        class SlowLink(Link):
            def close(self):
                entered.set()
                release.wait(2)
                super().close()
        link = SlowLink()
        e.interface, e.active = link, True
        with self.tcp_context(lambda host, port: self.fail("must wait for cleanup"), bus):
            e._listen()
            try:
                e._on_lost(interface=link)
                self.assertTrue(entered.is_set())
                worker = e._cleanup_thread
                self.assertTrue(e.snapshot()["lifecycle_busy"])
                self.assertFalse(e.snapshot()["active"])
                e.next_connect_time = 0
                e.connect()
                self.assertIsNone(e._attempt_thread)
                e.close()
                self.assertEqual(e.connection_status, "Closed")
            finally:
                release.set()
                worker.join(1)
            self.assertEqual(link.closed, 1)

    def test_callbacks_capture_the_old_generation_even_without_interface_argument(self):
        bus, old = Bus(), Link()
        e = engine(bus, old)
        callbacks = {topic: listeners[0] for topic, listeners in bus.listeners.items()}
        e._on_lost(interface=old)
        new = Link()
        e.interface, e.active = new, True
        with mock.patch.object(lora, "_pubsub", return_value=bus):
            e._listen()
        callbacks["meshtastic.receive"](packet=text_packet(51, "late old packet"))
        callbacks["meshtastic.receive.routing"](packet={"decoded": {"requestId": 7, "routing": {"errorReason": "NONE"}}})
        callbacks["meshtastic.connection.lost"]()
        self.assertTrue(e.active)
        self.assertIs(e.interface, new)
        self.assertEqual(e.snapshot()["messages"], [])
        self.assertEqual(e._early_answers, {})
        bus.send("meshtastic.receive", packet=text_packet(52, "new packet"))
        self.assertEqual(len(e.snapshot()["messages"]), 1)
        e.close()

    def test_subscription_finishing_after_timeout_removes_its_late_listener(self):
        release, entered = threading.Event(), threading.Event()
        class SlowBus(Bus):
            def subscribe(self, listener, topic):
                entered.set()
                release.wait(2)
                super().subscribe(listener, topic)
        bus, link, e = SlowBus(), Link(), lora.LoRa()
        with self.tcp_context(lambda host, port: link, bus):
            try:
                e.connect()
                self.assertTrue(entered.is_set())
                worker = e._attempt_thread
                self.assertFalse(e.active)
                self.assertEqual(link.closed, 1)
            finally:
                release.set()
                worker.join(1)
            self.assertTrue(all(not listeners for listeners in bus.listeners.values()))
            self.assertFalse(e.active)

    def test_transport_endpoint_survives_environment_changes_on_retry(self):
        e, calls = lora.LoRa(), []
        def factory(host, port):
            calls.append((host, port))
            return Link()
        with self.tcp_context(factory):
            e.connect()
            e._on_lost(interface=e.interface)
            e.next_connect_time = 0
            with mock.patch.object(lora.bootstrap, "MESHTASTIC_HOST", "elsewhere"), \
                 mock.patch.object(lora.bootstrap, "MESHTASTIC_PORT", 9999):
                e.connect()
            self.assertEqual(calls, [("127.0.0.1", 4403), ("127.0.0.1", 4403)])
            e.close()

    def test_missing_chosen_serial_device_does_not_select_another_radio(self):
        e = lora.LoRa()
        e.device = "/dev/ttyUSB1"
        with mock.patch.object(lora.os.path, "exists", return_value=False), \
             mock.patch.object(lora, "choose_serial_port") as choose:
            port, reason = e._choose_device()
        self.assertIsNone(port)
        self.assertIn("/dev/ttyUSB1", reason)
        choose.assert_not_called()

    def test_selected_serial_device_is_kept_after_first_open_failure(self):
        e = lora.LoRa()
        e._choose_device = mock.Mock(return_value=("/dev/ttyUSB1", "chosen"))
        conflicts_off_lock = []
        def conflicts(paths):
            acquired = e.lock.acquire(blocking=False)
            conflicts_off_lock.append(acquired)
            if acquired:
                e.lock.release()
            return []
        fake = SimpleNamespace(serial_interface=SimpleNamespace(SerialInterface=mock.Mock(side_effect=OSError("gone"))))
        with self.tcp_context(lambda host, port: self.fail("serial chosen")), \
             mock.patch.object(lora.bootstrap, "MESHTASTIC_HOST", None), \
             mock.patch.object(lora.bootstrap, "meshtastic", fake), \
             mock.patch.object(e, "_detect_serial_conflicts", side_effect=conflicts):
            e.connect()
        self.assertEqual(e.device, "/dev/ttyUSB1")
        self.assertEqual(e.reconnect_attempt, 1)
        self.assertEqual(conflicts_off_lock, [True])
        self.assertEqual(fake.serial_interface.SerialInterface.call_args.kwargs, {"devPath": "/dev/ttyUSB1"})


class SubscriptionReadinessTests(unittest.TestCase):
    tcp_context = BoundedLifecycleTests.tcp_context

    def test_repeated_subscribe_failures_keep_increasing_the_backoff(self):
        class BrokenBus(Bus):
            def subscribe(self, listener, topic):
                raise RuntimeError("subscription failed")
        e = lora.LoRa()
        with self.tcp_context(lambda host, port: Link(), BrokenBus()), \
             mock.patch.object(lora.time, "time", return_value=100.0):
            for attempt in range(1, 4):
                e.next_connect_time = 0
                e.connect()
                cleanup = e._cleanup_thread
                if cleanup is not None:
                    cleanup.join(1)
                self.assertFalse(e.active)
                self.assertEqual(e.reconnect_attempt, attempt)
                self.assertEqual(e.next_connect_time, 100.0 + lora.reconnect_delay(attempt))
                self.assertIn("Listening failed", e.connection_status)

    def test_subscribing_interface_is_not_advertised_as_usable(self):
        release, entered = threading.Event(), threading.Event()
        class SlowBus(Bus):
            def subscribe(self, listener, topic):
                entered.set()
                release.wait(2)
                super().subscribe(listener, topic)
        e, link = lora.LoRa(), Link()
        link.sendText = mock.Mock()
        with self.tcp_context(lambda host, port: link, SlowBus()):
            caller = threading.Thread(target=e.connect, daemon=True)
            caller.start()
            try:
                self.assertTrue(entered.wait(1))
                self.assertFalse(e.snapshot()["active"])
                self.assertIsNone(e.connection_token())
                self.assertFalse(e.send_message("not ready"))
                link.sendText.assert_not_called()
            finally:
                release.set()
                caller.join(1)
            self.assertTrue(e.active)
            self.assertEqual(e.reconnect_attempt, 0)
            e.close()

    def test_loss_during_subscription_cancels_the_provisional_interface(self):
        class LosingBus(Bus):
            def subscribe(self, listener, topic):
                super().subscribe(listener, topic)
                if topic == "meshtastic.connection.lost":
                    listener()
        e, link = lora.LoRa(), Link()
        with self.tcp_context(lambda host, port: link, LosingBus()):
            e.connect()
        self.assertFalse(e.active)
        self.assertFalse(e.connecting)
        self.assertEqual(link.closed, 1)
        self.assertEqual(e.reconnect_attempt, 1)


class InFlightSendGenerationTests(unittest.TestCase):
    def test_old_send_return_or_exception_cannot_change_replacement_delivery_and_status(self):
        for raises in (False, True):
            with self.subTest(raises=raises):
                entered, release = threading.Event(), threading.Event()
                bus, old = Bus(), Link()
                def finish(text, **kwargs):
                    entered.set()
                    release.wait(2)
                    if raises:
                        raise OSError("old link returned late")
                    return {"id": 42}
                old.sendText = mock.Mock(side_effect=finish)
                e = engine(bus, old)
                results = []
                caller = threading.Thread(target=lambda: results.append(e.send_message("old", want_ack=True)), daemon=True)
                caller.start()
                try:
                    self.assertTrue(entered.wait(1))
                    e._on_lost(interface=old)
                    new = Link()
                    new.sendText = mock.Mock(return_value={"id": 42})
                    e.interface, e.active = new, True
                    with mock.patch.object(lora, "_pubsub", return_value=bus):
                        e._listen()
                    self.assertTrue(e.send_message("replacement", want_ack=True))
                    record = e.deliveries[42]
                    status = e.last_tx_status
                finally:
                    release.set()
                    caller.join(1)
                self.assertEqual(results, [False])
                self.assertIs(e.deliveries[42], record)
                self.assertEqual(e.last_tx_status, status)
                self.assertEqual([message["text"] for message in e.messages], ["replacement"])
                self.assertIn("outcome unknown", e.activities[-1]["summary"])
                self.assertIn("not retried", e.activities[-1]["summary"])
                bus.send("meshtastic.receive.routing", packet={"decoded": {"requestId": 42, "routing": {}}})
                self.assertEqual(record["state"], delivery.ACKED)
                old.sendText.assert_called_once()
                new.sendText.assert_called_once()
                e.close()

    def test_worker_marks_an_in_flight_changed_connection_as_uncertain(self):
        entered, release, landed = threading.Event(), threading.Event(), threading.Event()
        bus, old = Bus(), Link()
        def finish(text, **kwargs):
            entered.set()
            release.wait(2)
            return {"id": 42}
        old.sendText = mock.Mock(side_effect=finish)
        e = engine(bus, old)
        results = []
        worker = lora.LoRaWorker(e, lambda result: (results.append(result), landed.set())).start()
        try:
            worker.submit_send("in flight", want_ack=True)
            self.assertTrue(entered.wait(1))
            e._on_lost(interface=old)
            release.set()
            self.assertTrue(landed.wait(1))
            self.assertFalse(results[0]["ok"])
            self.assertTrue(results[0]["connection_changed"])
            self.assertEqual(e.deliveries, {})
            self.assertEqual(e.messages, [])
        finally:
            release.set()
            worker.stop()
            e.close()


class RefreshLifecycleTests(unittest.TestCase):
    def slow_link(self, data):
        entered, release = threading.Event(), threading.Event()
        class SlowLink(Link):
            @property
            def nodes(self):
                entered.set()
                release.wait(2)
                return data
        return SlowLink(), entered, release

    def test_stalled_library_getter_leaves_snapshot_and_close_available(self):
        link, entered, release = self.slow_link({"old": {"user": {"name": "old radio"}}})
        e = engine(Bus(), link)
        worker = threading.Thread(target=e.refresh_nodes, daemon=True)
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            self.assertTrue(e.snapshot()["active"])
            e.close()
            self.assertEqual(e.snapshot()["connection_status"], "Closed")
        finally:
            release.set()
            worker.join(1)
        self.assertEqual(e.node_info, {})
        self.assertFalse(worker.is_alive())

    def test_refresh_from_replaced_connection_cannot_merge_nodes_or_settings(self):
        bus = Bus()
        link, entered, release = self.slow_link({"same": {"user": {"name": "old radio"}}})
        e = engine(bus, link)
        e.node_info = {"same": {"user": {"name": "new radio"}}}
        worker = threading.Thread(target=e.refresh_nodes, daemon=True)
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            e._on_lost(interface=link)
            e.interface, e.active = Link(), True
            with mock.patch.object(lora, "_pubsub", return_value=bus):
                e._listen()
            e.modem_preset = "new preset"
        finally:
            release.set()
            worker.join(1)
        self.assertEqual(e.node_info["same"]["user"]["name"], "new radio")
        self.assertEqual(e.modem_preset, "new preset")
        e.close()


class QueuedSendGenerationTests(unittest.TestCase):
    def test_a_send_queued_before_drop_never_reaches_the_replacement_radio(self):
        bus = Bus()
        old = Link()
        old.sendText = mock.Mock()
        e = engine(bus, old)
        landed = threading.Event()
        results = []
        worker = lora.LoRaWorker(e, lambda result: (results.append(result), landed.set()))
        self.assertTrue(worker.submit_send("queued before drop"))
        e._on_lost(interface=old)
        new = Link()
        new.sendText = mock.Mock()
        e.interface, e.active = new, True
        with mock.patch.object(lora, "_pubsub", return_value=bus):
            e._listen()
        worker.start()
        try:
            self.assertTrue(landed.wait(1))
            self.assertFalse(results[0]["ok"])
            self.assertTrue(results[0]["connection_changed"])
            old.sendText.assert_not_called()
            new.sendText.assert_not_called()
        finally:
            worker.stop()
            e.close()

    def test_stop_discards_send_already_queued_before_the_stop_sentinel(self):
        bus, link = Bus(), Link()
        link.sendText = mock.Mock()
        e = engine(bus, link)
        worker = lora.LoRaWorker(e, lambda result: self.fail("stopped work must be discarded"))
        self.assertTrue(worker.submit_send("must not be sent"))
        worker.stop()
        worker.start()
        worker._thread.join(1)
        self.assertFalse(worker._thread.is_alive())
        link.sendText.assert_not_called()
        e.close()


if __name__ == "__main__":
    unittest.main()
