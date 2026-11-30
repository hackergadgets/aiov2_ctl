#!/usr/bin/env python3
"""Safe process-level handoff probe. No UI, radio, service or rail is opened or changed.

Uses an isolated private ownership directory so it cannot disturb the running GUI/console. Tests the real
readiness protocol and file leases in both directions, including a failed destination and source recovery.
A separate real desktop roundtrip is needed to accept the Qt/Textual wiring on the device.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ops_agent import handoff

CHILD = '''
import os,sys,time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from ops_agent import handoff
release=Path(os.environ[handoff.LOCK_ENV])/'probe-release'
owner=handoff.enter_mode(sys.argv[2])
if sys.argv[3]=='fail':
    handoff.destination_failed('simulated destination UI failure')
    raise SystemExit(2)
handoff.destination_ready()
deadline=time.monotonic()+5
while not release.exists() and time.monotonic()<deadline:
    time.sleep(.01)
owner.release()
'''


def run_case(source, target, fail=False):
    with tempfile.TemporaryDirectory(prefix='aiov2-handoff-probe-') as directory:
        owner = handoff.RadioOwner(source, directory)
        owner.acquire()
        retired = []
        tx = handoff.SourceTransfer(
            target, lambda env: [sys.executable, '-c', CHILD, str(ROOT), target, 'fail' if fail else 'ready'],
            lambda: retired.append(True), owner=owner, timeout=5).start()
        try:
            deadline = time.monotonic() + 8
            while tx.poll() not in ('done', 'failed') and time.monotonic() < deadline:
                time.sleep(.005)
            assert retired, 'source was not released through the protocol'
            if fail:
                assert tx.state == 'failed' and tx.recovered and owner.held, tx.error
            else:
                assert tx.state == 'done' and not owner.held, tx.error
                contender = handoff.RadioOwner('competing-mode', directory)
                try:
                    contender.acquire()
                except handoff.HandoffError:
                    pass
                else:
                    contender.release()
                    raise AssertionError('destination did not hold exclusive GPS/LoRa ownership')
            Path(directory, 'probe-release').touch()
            tx.process.wait(timeout=2)
            owner.acquire()
            assert owner.held
            return {'source': source, 'destination': target, 'case': 'failed UI recovery' if fail else 'ready',
                    'result': 'pass', 'no_radio_or_rail_operations': True}
        finally:
            if tx.process is not None and tx.process.poll() is None:
                tx.process.terminate()
                tx.process.wait(timeout=2)
            owner.release()


if __name__ == '__main__':
    results = [run_case('app', 'console'), run_case('console', 'app'), run_case('app', 'console', fail=True)]
    print(json.dumps({'handoff_protocol_probe': results, 'scope': 'isolated simulated UI, real IPC and locks'}))
