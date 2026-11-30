"""Real-process handoff readiness and ownership without a desktop, gpsd, radio, service or power change."""
import ast
import io
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from ops_agent import handoff

ROOT = Path(__file__).resolve().parents[1]
CHILD = '''
import sys,time
from ops_agent import handoff
owner=handoff.enter_mode(sys.argv[1])
if sys.argv[2] == 'fail':
    handoff.destination_failed('The destination UI could not initialise')
    raise SystemExit(3)
if sys.argv[2] == 'wait':
    time.sleep(10)
else:
    handoff.destination_ready()
    time.sleep(.15)
owner.release()
'''


class Engine:
    def __init__(self, busy=False):
        self.busy = busy
        self.closed = 0

    def close(self):
        self.closed += 1

    def snapshot(self):
        return {'lifecycle_busy': self.busy}


def await_transfer(transfer, limit=3):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if transfer.poll() in ('done', 'failed'):
            return transfer.state
        time.sleep(.005)
    raise AssertionError(f'transfer stuck in {transfer.state}: {transfer.error}')


class OwnershipTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.owner = handoff.RadioOwner('app', self.temp.name)
        self.owner.acquire()
        self.addCleanup(self.owner.release)

    def test_both_radios_are_exclusive_and_partial_claim_rolls_back(self):
        other = handoff.RadioOwner('console', self.temp.name)
        with self.assertRaisesRegex(handoff.HandoffError, 'owned'):
            other.acquire()
        self.assertFalse(other.held)
        self.owner.release()
        self.assertTrue(other.acquire())
        other.release()
        self.assertTrue(self.owner.acquire())

    def test_default_directory_does_not_depend_on_gui_or_ssh_environment(self):
        with mock.patch.object(handoff, '_private_directory', side_effect=lambda path: path):
            with mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': '/one', 'TMPDIR': '/two'}):
                first = handoff.radio_directory()
            with mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': '/different', 'TMPDIR': '/other'}):
                second = handoff.radio_directory()
        self.assertEqual(first, second)
        self.assertEqual(first, f'/tmp/aiov2-radios-{os.getuid()}')

    def test_symlink_or_public_ownership_directory_is_refused(self):
        with TemporaryDirectory() as elsewhere:
            os.chmod(elsewhere, 0o755)
            with self.assertRaises(handoff.HandoffError):
                handoff.RadioOwner('console', elsewhere)
            link = Path(self.temp.name) / 'link'
            link.symlink_to(elsewhere, target_is_directory=True)
            with self.assertRaises(handoff.HandoffError):
                handoff.RadioOwner('console', str(link))

    def test_pending_lora_cleanup_never_releases_the_owner(self):
        engine = Engine(busy=True)
        self.owner.register('LORA', engine)
        drain = self.owner.drain(.05)
        self.assertTrue(drain.done.wait(1))
        self.assertFalse(drain.ok)
        self.assertTrue(self.owner.held)
        self.assertTrue(self.owner.paused)
        self.assertIn('still closing', drain.error)

    def test_gps_connect_finishes_before_drain_closes_its_late_socket(self):
        from ops_agent import gps
        entered, release = threading.Event(), threading.Event()
        sock = mock.Mock()
        made = []
        def connect(*args, **kwargs):
            entered.set()
            release.wait(1)
            return sock
        with mock.patch.object(handoff, '_owner', self.owner), \
             mock.patch.object(gps.socket, 'create_connection', side_effect=connect):
            worker = threading.Thread(target=lambda: made.append(gps.GPS()))
            worker.start()
            try:
                self.assertTrue(entered.wait(1))
                drain = self.owner.drain(1)
                self.assertFalse(drain.done.wait(.02))
                release.set()
                worker.join(1)
                self.assertTrue(drain.done.wait(1))
            finally:
                release.set()
                worker.join(1)
        self.assertTrue(drain.ok)
        self.assertIsNone(made[0].sock)
        sock.close.assert_called_once()

    def test_paused_mode_cannot_open_a_new_gps_or_lora_connection(self):
        from ops_agent import gps, lora
        self.owner.paused = True
        with mock.patch.object(handoff, '_owner', self.owner), \
             mock.patch.object(gps.socket, 'create_connection') as gps_open, \
             mock.patch.object(lora.bootstrap, 'MESHTASTIC_AVAILABLE', True), \
             mock.patch.object(lora.bootstrap, '_create_tcp_interface') as mesh_open:
            receiver, mesh = gps.GPS(), lora.LoRa()
            receiver.read()
            mesh.connect()
        gps_open.assert_not_called()
        mesh_open.assert_not_called()


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.owner = handoff.RadioOwner('app', self.temp.name)
        self.owner.acquire()
        self.addCleanup(self.owner.release)
        self.children = []
        self.addCleanup(self.reap)

    def reap(self):
        for proc in self.children:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1)

    def transfer(self, role='console', behaviour='ok', release=lambda: None, timeout=2):
        tx = handoff.SourceTransfer(role, lambda env: [sys.executable, '-c', CHILD, role, behaviour],
                                    release, owner=self.owner, timeout=timeout).start()
        if tx.process is not None:
            self.children.append(tx.process)
        return tx

    def test_ready_handshake_completes_both_directions_only_after_real_release(self):
        for role in ('console', 'app'):
            with self.subTest(role=role):
                retired = []
                def release():
                    self.assertTrue(self.owner.held)
                    retired.append(True)
                tx = self.transfer(role, release=release)
                self.assertEqual(await_transfer(tx), 'done')
                self.assertEqual(retired, [True])
                self.assertFalse(self.owner.held)
                other = handoff.RadioOwner('probe', self.temp.name)
                with self.assertRaises(handoff.HandoffError):
                    other.acquire()
                tx.process.wait(1)
                self.assertTrue(self.owner.acquire())
                self.owner.paused = False

    def test_missing_launcher_keeps_the_source_and_its_radios(self):
        release = mock.Mock()
        tx = handoff.SourceTransfer('console', lambda env: ['/does/not/exist'], release,
                                    owner=self.owner).start()
        self.assertEqual(tx.poll(), 'failed')
        release.assert_not_called()
        self.assertFalse(tx.retired)
        self.assertTrue(tx.recovered)
        self.assertTrue(self.owner.held)
        self.assertIn('Could not launch', tx.error)

    def test_started_launcher_that_never_connects_times_out_without_retiring_source(self):
        tx = handoff.SourceTransfer('console', lambda env: [sys.executable, '-c', 'pass'],
                                    mock.Mock(), owner=self.owner, timeout=.1).start()
        self.children.append(tx.process)
        self.assertEqual(await_transfer(tx), 'failed')
        self.assertFalse(tx.retired)
        self.assertTrue(self.owner.held)
        self.assertIn('Timed out', tx.error)

    def test_release_callback_failure_still_drains_registered_radios_before_recovery(self):
        engine = Engine()
        self.owner.register('LORA', engine)
        tx = self.transfer(release=mock.Mock(side_effect=OSError('release callback failed')))
        self.assertEqual(await_transfer(tx), 'failed')
        self.assertTrue(tx.recovered)
        self.assertEqual(engine.closed, 1)
        self.assertTrue(self.owner.held)
        self.assertFalse(self.owner.paused)

    def test_ui_failure_after_release_cancels_destination_and_recovers_source(self):
        tx = self.transfer(behaviour='fail')
        self.assertEqual(await_transfer(tx), 'failed')
        self.assertTrue(tx.retired)
        self.assertTrue(tx.recovered)
        self.assertTrue(self.owner.held)
        self.assertFalse(self.owner.paused)
        self.assertIn('could not initialise', tx.error)

    def test_slow_destination_is_cancelled_and_source_reclaims_ownership(self):
        tx = self.transfer(behaviour='wait')
        deadline = time.monotonic() + 3
        while tx.state != 'waiting' and time.monotonic() < deadline:
            tx.poll()
            time.sleep(.005)
        self.assertEqual(tx.state, 'waiting')
        tx.deadline = time.monotonic() - 1
        self.assertEqual(await_transfer(tx), 'failed')
        self.assertTrue(tx.retired)
        self.assertTrue(tx.recovered)
        self.assertTrue(self.owner.held)
        tx.process.wait(1)

    def test_stalled_source_cleanup_never_hands_ownership_to_destination(self):
        mesh = Engine(busy=True)
        self.owner.register('LORA', mesh)
        tx = self.transfer()
        deadline = time.monotonic() + 3
        while tx.state != 'releasing' and time.monotonic() < deadline:
            tx.poll()
            time.sleep(.005)
        self.assertEqual(tx.state, 'releasing')
        tx.deadline = time.monotonic() - 1
        self.assertEqual(await_transfer(tx, 4), 'failed')
        self.assertFalse(tx.recovered)
        self.assertTrue(self.owner.held)
        self.assertTrue(self.owner.paused)

    def test_terminal_server_command_carries_the_ticket_explicitly(self):
        env = {handoff.SOCKET_ENV: '/private/a b/ready.sock', handoff.TOKEN_ENV: 'nonce'}
        argv = handoff.terminal_argv('/repo', which=lambda p: '/bin/xterm' if p == 'xterm' else None,
                                     env={}, handoff_env=env)
        self.assertIn('AIOV2_HANDOFF_SOCKET=/private/a b/ready.sock', argv[-1])
        self.assertIn('AIOV2_HANDOFF_TOKEN=nonce', argv[-1])
        self.assertIn('--no-prompts', argv[-1])


class MainFailureTests(unittest.TestCase):
    def test_console_initialisation_failure_releases_owner_and_exits_nonzero(self):
        import importlib
        main = importlib.import_module('ops_agent.main')
        owner = mock.Mock()
        with mock.patch.object(main.handoff, 'enter_mode', return_value=owner), \
             mock.patch.object(main.power, 'get_aio_status', side_effect=OSError('unreadable')), \
             mock.patch.object(main.handoff, 'destination_failed') as failed, \
             mock.patch.object(sys, 'argv', ['ops.py', '--no-prompts']):
            with self.assertRaises(SystemExit) as stopped, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                main.main()
        self.assertEqual(stopped.exception.code, 1)
        owner.release.assert_called_once()
        failed.assert_called_once()


if __name__ == '__main__':
    unittest.main()
