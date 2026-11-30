"""The GUI keeps one recoverable mesh engine without doing radio I/O on its event thread."""
import sys
import types
import unittest
from unittest import mock

from ops_gui import mesh_hub


class Signal:
    def __init__(self, *_):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def emit(self, value):
        for callback in self.callbacks:
            callback(value)


class Timer:
    singles = []

    def __init__(self):
        self.timeout = Signal()
        self.active = False
        self.starts = 0

    def start(self, *_):
        self.active = True
        self.starts += 1

    def stop(self):
        self.active = False

    def isActive(self):
        return self.active

    @staticmethod
    def singleShot(_delay, callback):
        Timer.singles.append(callback)


class Jobs:
    def __init__(self):
        self.queue = []
        self.running = False

    def thread(self, target, daemon):
        return types.SimpleNamespace(start=lambda: self.queue.append(target))

    def run(self):
        target = self.queue.pop(0)
        self.running = True
        try:
            target()
        finally:
            self.running = False


class Engine:
    def __init__(self, jobs, active=True):
        self.jobs = jobs
        self.active = active
        self.device = '/dev/ttyUSB1'
        self.next_connect_time = 102.0
        self.connection_status = 'Connected (TCP)' if active else 'Connection lost'
        self.connects = self.closes = self.refreshes = self.snapshots = self.drops = 0
        self.fail_snapshot = False

    def connect(self):
        assert self.jobs.running, 'connect reached the Qt event thread'
        self.connects += 1
        self.active = True
        self.connection_status = 'Connected (TCP)'

    def close(self):
        assert self.jobs.running, 'close reached the Qt event thread'
        self.closes += 1
        self.active = False

    def snapshot(self):
        assert self.jobs.running, 'snapshot reached the Qt event thread'
        self.snapshots += 1
        if self.fail_snapshot:
            raise OSError('stalled poll')
        return {'node_info': {}, 'activities': []}

    def refresh_nodes(self):
        assert self.jobs.running, 'refresh reached the Qt event thread'
        self.refreshes += 1

    def _on_lost(self):
        assert self.jobs.running, 'connection teardown reached the Qt event thread'
        self.active = False
        self.drops += 1


class HubTests(unittest.TestCase):
    def setUp(self):
        self.jobs = Jobs()
        self.clock = mock.Mock(return_value=100.0)
        self.qt = types.SimpleNamespace(QObject=object, QTimer=Timer, pyqtSignal=Signal)
        Timer.singles = []
        self.patches = [mock.patch.dict(sys.modules, {'PyQt6.QtCore': self.qt}),
                        mock.patch.object(mesh_hub.threading, 'Thread', side_effect=self.jobs.thread),
                        mock.patch.object(mesh_hub.time, 'time', self.clock)]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.win = types.SimpleNamespace(snap={'rails': {'LORA': 'on'}},
                                         notifier=types.SimpleNamespace(cfg={'mesh': True}, add=mock.Mock()))
        self.hub = mesh_hub.build_hub(self.win)
        self.callback = mock.Mock()
        self.hub.users['tab'] = self.callback
        self.engine = Engine(self.jobs)

    def initial(self, active=True):
        self.engine.active = active
        result = {'lora': self.engine if active else None, '_engine': self.engine, 'hint': ''}
        with mock.patch.object(mesh_hub, 'start_engine', return_value=result):
            self.hub.sync()
            self.jobs.run()
        self.callback.reset_mock()

    def test_failed_engine_is_not_closed_or_exposed_to_tabs(self):
        self.engine.active = False
        self.engine.connect = mock.Mock()
        result = mesh_hub.start_engine('on', self.engine)
        self.assertIs(result['_engine'], self.engine)
        self.assertIsNone(result['lora'])
        self.assertEqual(self.engine.closes, 0)

    def test_reconnect_does_not_repeat_initial_transport_selection(self):
        from ops_agent import bootstrap
        self.engine.connect = mock.Mock()
        with mock.patch.object(bootstrap, '_apply_default_meshtastic_tcp') as choose:
            mesh_hub.start_engine('on', self.engine)
        choose.assert_not_called()

    def test_loss_keeps_the_engine_device_and_backoff_then_notifies_recovery(self):
        self.initial()
        self.engine.active = False
        self.hub.poll()
        self.assertIs(self.hub.engine, self.engine)
        self.assertEqual(self.callback.call_args.args[0]['lora'], None)
        self.assertEqual(self.engine.closes, 0)
        self.assertEqual(len(self.jobs.queue), 0)
        self.clock.return_value = 102.0
        with mock.patch.object(mesh_hub, 'start_engine', wraps=mesh_hub.start_engine) as start:
            self.hub.poll()
            self.jobs.run()
            start.assert_called_once_with('on', self.engine)
        self.assertEqual(self.engine.connects, 1)
        self.assertEqual(self.engine.device, '/dev/ttyUSB1')
        self.assertIs(self.callback.call_args.args[0]['lora'], self.engine)

    def test_first_failed_connection_retains_engine_and_timer_without_app_sync(self):
        self.initial(active=False)
        self.assertTrue(self.hub.timer.isActive())
        self.assertIs(self.hub.engine, self.engine)
        self.clock.return_value = self.engine.next_connect_time
        self.hub.poll()
        self.assertEqual(len(self.jobs.queue), 1)

    def test_preflight_failures_back_off_and_retry_even_without_an_engine(self):
        with mock.patch.object(mesh_hub, 'start_engine', return_value={'hint': 'service unavailable', 'lora': None}):
            self.hub.sync()
            self.jobs.run()
            self.assertTrue(self.hub.timer.isActive())
            self.assertEqual(self.hub.next_try, 102.0)
            self.hub.poll()
            self.assertEqual(len(self.jobs.queue), 0)
            self.clock.return_value = 102.0
            self.hub.poll()
            self.jobs.run()
            self.assertEqual(self.hub.next_try, 106.0)

    def test_only_one_start_or_poll_job_can_be_pending(self):
        self.hub.sync()
        for _ in range(20):
            self.hub.sync()
            self.hub.poll()
        self.assertEqual(len(self.jobs.queue), 1)
        self.assertEqual(self.hub.timer.starts, 1, 'sync must not keep postponing the poll timer')

    def test_late_start_result_after_stop_cannot_resurrect_or_notify_a_connection(self):
        with mock.patch.object(mesh_hub, 'start_engine', return_value={'hint': '', 'lora': self.engine, '_engine': self.engine}):
            self.hub.sync()
            self.win.snap['rails']['LORA'] = 'off'
            self.hub.sync()
            self.callback.reset_mock()
            self.jobs.run()
        self.assertIsNone(self.hub.engine)
        self.callback.assert_not_called()
        self.assertFalse(self.hub.timer.isActive())
        self.jobs.run()             # stale interface cleanup is a worker too
        self.assertEqual(self.engine.closes, 1)

    def test_explicit_stop_does_not_restart_when_an_old_result_arrives(self):
        with mock.patch.object(mesh_hub, 'start_engine', return_value={'hint': '', 'lora': self.engine, '_engine': self.engine}):
            self.hub.sync()
            self.hub.stop()
            self.jobs.run()
        self.assertFalse(self.hub.starting)
        self.assertEqual(len(self.jobs.queue), 1)   # cleanup only, despite notification demand still being true
        self.jobs.run()
        self.assertEqual(len(self.jobs.queue), 0)

    def test_off_then_on_waits_for_old_job_before_starting_a_new_engine(self):
        with mock.patch.object(mesh_hub, 'start_engine', return_value={'hint': '', 'lora': self.engine, '_engine': self.engine}):
            self.hub.sync()
            self.win.snap['rails']['LORA'] = 'off'
            self.hub.sync()
            self.win.snap['rails']['LORA'] = 'on'
            self.hub.sync()
            self.assertEqual(len(self.jobs.queue), 1)
            self.jobs.run()
        self.assertIsNone(self.hub.engine)
        self.assertEqual(len(self.jobs.queue), 2)  # old cleanup and a fresh engine start
        self.assertTrue(self.hub.starting)

    def test_acquire_never_hands_out_an_inactive_engine(self):
        self.initial(active=False)
        callback = mock.Mock()
        self.hub.acquire('new', callback)
        self.assertIsNone(callback.call_args.args[0]['lora'])
        self.assertEqual(Timer.singles, [])

    def test_queued_acquire_callback_is_ignored_after_release(self):
        self.initial()
        callback = mock.Mock()
        self.hub.acquire('new', callback)
        self.hub.release('new')
        Timer.singles.pop()()
        callback.assert_not_called()

    def test_notifications_poll_and_node_refresh_are_background_work(self):
        self.initial()
        self.hub.users.clear()
        self.hub.poll()
        self.assertEqual(self.engine.refreshes, 0)
        self.jobs.run()
        self.assertEqual(self.engine.refreshes, 1)
        self.assertEqual(self.engine.snapshots, 2)

    def test_three_failed_polls_drop_connection_in_background_without_disabling_engine(self):
        self.initial()
        self.engine.fail_snapshot = True
        for _ in range(3):
            self.hub.poll()
            self.jobs.run()
        self.assertEqual(self.engine.drops, 0)
        self.assertIsNone(self.callback.call_args.args[0]['lora'])
        self.jobs.run()
        self.assertEqual(self.engine.drops, 1)
        self.assertEqual(self.engine.closes, 0)
        self.assertIs(self.hub.engine, self.engine)

    def test_stop_detaches_immediately_and_closes_outside_event_thread(self):
        self.initial()
        self.hub.stop()
        self.assertIsNone(self.hub.engine)
        self.assertEqual(self.engine.closes, 0)
        self.assertFalse(self.hub.timer.isActive())
        self.jobs.run()
        self.assertEqual(self.engine.closes, 1)


if __name__ == '__main__':
    unittest.main()
