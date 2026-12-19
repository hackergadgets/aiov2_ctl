# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
import io
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from ops_agent import csi

ROUTER = bytes.fromhex('a0b1c2d3e4f5')
NEIGHBOUR = bytes.fromhex('112233445566')


def frame(src=ROUTER, n=64, amp=None, fc=0x80, rssi=-50):
    amp = np.full(n, 100.0) if amp is None else amp
    iq = np.zeros(2 * n, dtype='<i2')
    iq[0::2] = np.round(amp).astype('<i2')
    hdr = struct.pack('<HbB6sHHHH', 0x1111, rssi, fc, src, 1, 0, 0xe02a, 0x4345)
    return hdr + iq.tobytes()


class FakeRunner:
    def __init__(self, model=b'Raspberry Pi Compute Module 4 Rev 1.1\0', fail=()):
        self.prefix = []
        self.calls, self.paths = [], []
        self.model, self.fail = model, set(fail)
        self.fw = '7.45.241 normal'
        self.state = 'connected'
        self.ifaces = {'wlan0'}
        self.loaded = True

    def exists(self, path):
        if path.endswith('.bin'):
            return True
        return path.rsplit('/', 1)[-1] in self.ifaces

    def read(self, path):
        return self.model

    def set_fw_path(self, folder):
        self.paths.append(folder)
        return True

    def run(self, argv, timeout=30):
        argv = list(argv)
        self.calls.append(argv)
        head = ' '.join(argv[:3])
        for f in self.fail:
            if ' '.join(argv).startswith(f):
                return 1, ''
        if argv[0] == 'which':
            return 0, '/usr/bin/' + argv[1]
        if argv[0] == 'ethtool':
            return 0, 'driver: brcmfmac\nfirmware-version: %s\n' % self.fw
        if head == 'nmcli -t -f' and argv[3] == 'DEVICE,STATE':
            return 0, 'wlan0:%s\n' % self.state
        if argv[:2] == ['nmcli', '-t'] and 'NAME' in argv:
            return 0, 'home\n'
        if argv[:2] == ['nmcli', '-t'] and 'UUID,DEVICE' in argv:
            return 0, 'uuid-1:wlan0\n'
        if argv[:3] == ['iw', 'dev', 'wlan0'] and argv[3] == 'link':
            return 0, 'Connected to a0:b1:c2:d3:e4:f5 (on wlan0)\n'
        if argv[:3] == ['iw', 'dev', 'wlan0'] and argv[3] == 'info':
            return 0, '\tchannel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz\n'
        if argv[:3] == ['ip', '-4', 'route']:
            return 0, 'default via 10.0.0.1 dev eth0\n'
        if argv[:2] == ['nmcli', 'dev'] and argv[2] == 'set' and argv[-1] == 'no':
            self.state = 'unmanaged'
        if argv[:2] == ['nmcli', 'dev'] and argv[2] == 'set' and argv[-1] == 'yes':
            self.state = 'connected'
        if argv[:2] == ['modprobe', 'brcmfmac']:
            self.fw = 'nexmon_csi 7.45.189' if self.paths and self.paths[-1] else '7.45.241 normal'
        if 'interface' in argv and 'add' in argv:
            self.ifaces.add('mon0')
        if argv[:3] == ['iw', 'dev', 'mon0']:
            self.ifaces.discard('mon0')
        if argv[0] == 'makecsiparams':
            return 0, 'KuABEQAAAA==\n'
        return 0, ''


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_board_support_cm4_cm5():
    assert csi.board_support('Raspberry Pi Compute Module 4 Rev 1.1')[0]
    ok, why = csi.board_support('Raspberry Pi Compute Module 5 Rev 1.0')
    assert not ok and 'CM5' in why
    assert not csi.board_support('')[0]
    assert not csi.support(FakeRunner(model=b'Raspberry Pi 5 Model B\0'))[0]
    assert csi.support(FakeRunner()) == (True, '')


def test_parse_and_redact():
    rep = csi.parse(frame())
    assert rep['src'] == ROUTER and rep['n'] == 64 and rep['rssi'] == -50
    assert np.allclose(np.abs(rep['iq']), 100)
    assert csi.parse(b'\x00' * 300) is None
    assert csi.parse(frame()[:40]) is None
    assert csi.redact('router a0:b1:c2:d3:e4:f5 on 36') == 'router <addr> on 36'
    assert csi.link_channel(FakeRunner()) == '36/80'


def test_features_still_then_moving():
    f = csi.Features()
    rng = np.random.default_rng(1)
    base = 100 + 30 * np.sin(np.arange(64) / 3.0)
    out, t = [], 0.0
    for i in range(400):
        t += 0.05
        amp = base * (1 + 0.005 * rng.standard_normal(64))
        if i > 300:
            amp = amp * (1 + 0.3 * np.sin(np.arange(64) / 2.0 + i))   # someone walking
        r = f.add(csi.parse(frame(amp=amp)), t)
        out.append(r)
    still = [o['c'] for o in out[100:290] if o and o['c'] is not None]
    moving = [o['c'] for o in out[310:] if o and o['c'] is not None]
    assert still and moving and np.mean(moving) > 10 * np.mean(still)
    assert any(o and o['s'] is not None for o in out)
    assert list(f.groups) == ['beacon/64/F']


class FakeSock:
    def __init__(self, frames):
        self.frames = list(frames)
        self.closed = False

    def fileno(self):
        return self._r

    def recv(self, n):
        if not self.frames:
            raise BlockingIOError
        return self.frames.pop(0)

    def close(self):
        self.closed = True


def make_session(runner, frames, monkeypatch, stdin_text='stop\n'):
    clock = Clock()
    out = []
    sock = FakeSock(frames)
    stdin = io.StringIO(stdin_text)

    def fake_select(r, w, x, t):
        clock.t += 0.1
        if sock.frames:
            return [sock], [], []
        return [stdin], [], []
    monkeypatch.setattr(csi.select, 'select', fake_select)
    s = csi.Session(runner, emit=out.append, clock=clock, sleep=clock.sleep, lock=lambda: object(),
                    reports=lambda: sock, stdin=stdin, tool=['ops-csi'])
    return s, out, sock


def test_session_filters_router_and_restores(monkeypatch):
    r = FakeRunner()
    frames = [frame(NEIGHBOUR)] * 5 + [frame()] * 30
    s, out, sock = make_session(r, frames, monkeypatch)
    assert s.run(5) == 0
    assert sock.closed and s.restored == (True, True)
    assert r.fw == '7.45.241 normal' and r.paths[-1] is None and r.state == 'connected'
    assert 'mon0' not in r.ifaces
    mk = [c for c in r.calls if c[0] == 'makecsiparams'][0]
    assert mk[mk.index('-m') + 1] == 'a0:b1:c2:d3:e4:f5' and mk[mk.index('-c') + 1] == '36/80'
    watch = [c for c in r.calls if c[0] == 'systemd-run'][0]
    assert '--normal' in watch and 'uuid-1' in watch
    states = [o['s'] for o in out if o['k'] == 'state']
    assert states == ['starting', 'on', 'stopping', 'off']
    assert all(c[0] not in ('sh', 'bash') for c in r.calls)
    assert len([o for o in out if o['k'] == 'csi']) == 11           # 19 learn the mask; neighbour frames dropped


def test_restore_after_failure(monkeypatch):
    r = FakeRunner(fail=('nexutil',))
    s, out, _ = make_session(r, [], monkeypatch)
    assert s.run(5) == 0
    assert r.fw == '7.45.241 normal' and r.state == 'connected'
    assert any('did not take the router channel' in o.get('n', '') for o in out)


def test_refusals(monkeypatch):
    r = FakeRunner(model=b'Raspberry Pi Compute Module 5 Rev 1.0\0')
    s, out, _ = make_session(r, [], monkeypatch)
    assert s.run(5) == 1 and not any(c[0] == 'modprobe' for c in r.calls)
    r = FakeRunner(fail=('systemd-run',))
    s, out, _ = make_session(r, [], monkeypatch)
    assert s.run(5) == 1 and not any(c[0] == 'modprobe' for c in r.calls)
    r = FakeRunner()
    r.state = 'disconnected'
    s, out, _ = make_session(r, [], monkeypatch)
    assert s.run(5) == 1
    s = csi.Session(FakeRunner(), emit=out.append, lock=lambda: None)
    assert s.run(5) == 1


def test_watch_restores_dead_session():
    r = FakeRunner()
    r.fw, r.state = 'nexmon_csi x', 'unmanaged'
    clock = Clock()
    assert csi.watch(r, 4242, '7.45.241 normal', 'uuid-1', clock() + 60, alive=lambda p: False,
                     clock=clock, sleep=clock.sleep, locked=lambda: False) == 0
    assert r.fw == '7.45.241 normal' and r.state == 'connected'


def test_nothing_written_to_disk(tmp_path):
    src = Path(csi.__file__).read_text()
    assert "open(FWP, 'w')" in src            # sysfs only
    assert src.count("'w')") == 1 and "'a')" not in src


def test_helper_check_runs():
    tool = Path(__file__).resolve().parent.parent / 'tools' / 'ops-csi'
    r = subprocess.run([sys.executable, str(tool), '--help'], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0 and 'listen only' in r.stdout
