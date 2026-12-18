# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Channel State Information (CSI) sensing with the nexmon_csi firmware (issue #499).

Ported from Spectral's share/csisense.py and bin/digi-csi, reworked for the Ops app:

  * every privileged step (driver reload, nmcli, iw, nexutil, the firmware search path in sysfs) goes through a
    Runner object, so the GUI can hand it a sudo prefix, the helper script can run it as root, and tests mock it;
  * the board is checked first: nexmon_csi supports the CYW43455 on a CM4 (and Pi 4 / 3B+), not the CM5 or Pi 5,
    and support() returns a reason the GUI can show on a greyed out button;
  * CSI is filtered to the router the kit is already connected to, and to nothing else;
  * the normal firmware is always restored (try/finally, signals, and a systemd-run watcher that carries what it
    needs on its command line);
  * nothing is written to disk: no session file, no log file, the single-session lock is an abstract socket, and
    log lines go to stderr (the journal) with every MAC address removed;
  * the per-group feature maths is vectorised with numpy.

Listen only: nothing is sent on the air. CSI is a measurement of the channel, not frame content. It can only say
something is moving near the kit: no direction, distance or count.

The nexmon_csi firmware and its patched driver are GPLv3-based builds containing Broadcom firmware: they are not
shipped here, the user builds and installs them under FW_ROOT.
"""
import argparse
import json
import os
import re
import select
import signal
import socket
import struct
import subprocess
import sys
import time
from collections import deque

import numpy as np

FW_ROOT = os.environ.get('OPS_CSI_DIR') or '/opt/ops/csi'
FWP = '/sys/module/firmware_class/parameters/path'
SYSNET = '/sys/class/net'
DT_MODEL = '/proc/device-tree/model'
IFACE = 'wlan0'
MON = 'mon0'
CSI_PORT = 5500
LOCK_NAME = b'\0ops-csi-session'          # abstract socket: a lock that never touches the disk
DEFAULT_MINUTES = 60
MAX_MINUTES = 240

_MAC = re.compile(r'(?i)\b[0-9a-f]{2}(?::[0-9a-f]{2}){5}\b')


class Stop(Exception):
    pass


def redact(text):
    """Log lines keep no addresses."""
    return _MAC.sub('<addr>', str(text))


def log(msg):
    try:
        sys.stderr.write('ops-csi: %s\n' % redact(msg))
        sys.stderr.flush()
    except (OSError, ValueError):
        pass


# -- privileged steps ---------------------------------------------------------------------------------------------
class Runner:
    """Runs argv lists (never a shell) and writes the one sysfs value sensing needs. `prefix` is e.g.
    ['sudo', '-n'] when the caller is not root."""

    def __init__(self, prefix=None):
        self.prefix = list(prefix or [])

    def run(self, argv, timeout=30):
        try:
            r = subprocess.run(self.prefix + list(argv), capture_output=True, text=True, timeout=timeout)
            return r.returncode, r.stdout
        except (OSError, subprocess.SubprocessError):
            return 1, ''

    def set_fw_path(self, folder):
        """The kernel's extra firmware search path (sysfs, not disk). Empty clears it."""
        data = folder or ''
        if self.prefix:
            try:
                r = subprocess.run(self.prefix + ['tee', FWP], input=data or '\n', capture_output=True,
                                   text=True, timeout=10)
                return r.returncode == 0
            except (OSError, subprocess.SubprocessError):
                return False
        try:
            with open(FWP, 'w') as f:
                f.write(data or '\n')
            return True
        except OSError:
            return False

    def exists(self, path):
        return os.path.exists(path)

    def read(self, path):
        try:
            with open(path, 'rb') as f:
                return f.read()
        except OSError:
            return b''


# -- board check --------------------------------------------------------------------------------------------------
def board_model(runner):
    return runner.read(DT_MODEL).split(b'\0')[0].decode('utf-8', 'replace').strip()


def board_support(model):
    """(ok, reason) for a device-tree model string."""
    m = model.lower()
    if not m:
        return False, 'could not read the board model'
    if 'compute module 5' in m or 'raspberry pi 5' in m or 'raspberry pi 500' in m:
        return False, 'nexmon_csi does not support the Wi-Fi chip on a CM5 / Pi 5 (it needs the CM4 CYW43455)'
    if 'compute module 4' in m or 'raspberry pi 4' in m or 'raspberry pi 400' in m or '3 model b plus' in m:
        return True, ''
    return False, 'nexmon_csi has only been built for the CYW43455 (CM4, Pi 4, Pi 3B+); this board is %s' % model


def fw_file(model):
    return os.path.join(FW_ROOT, 'fw', 'brcm', 'brcmfmac43455-sdio.bin')


def support(runner=None):
    """What the GUI calls to grey out the button: (ok, reason). Read-only, no root needed."""
    runner = runner or Runner()
    ok, why = board_support(board_model(runner))
    if not ok:
        return ok, why
    if not runner.exists(fw_file('')):
        return False, 'the nexmon_csi firmware is not installed under %s (build it yourself; it is not ours to ship)' \
            % FW_ROOT
    rc, _ = runner.run(['which', 'nexutil'], 5)
    if rc != 0:
        return False, 'nexutil is not installed'
    rc, _ = runner.run(['which', 'makecsiparams'], 5)
    if rc != 0:
        return False, 'makecsiparams is not installed'
    return True, ''


# -- reading the system -------------------------------------------------------------------------------------------
def fwid(runner):
    rc, out = runner.run(['ethtool', '-i', IFACE], 10)
    for line in out.splitlines():
        if line.startswith('firmware-version:'):
            return line.split(':', 1)[1].strip()
    return ''


def is_csi_firmware(fw):
    return 'nexmon' in fw.lower()


def nmstate(runner):
    rc, out = runner.run(['nmcli', '-t', '-f', 'DEVICE,STATE', 'dev'], 10)
    for line in out.splitlines():
        if line.startswith(IFACE + ':'):
            return line.split(':', 1)[1]
    return 'absent'


def job_network(runner):
    rc, out = runner.run(['nmcli', '-t', '-f', 'NAME', 'con', 'show', '--active'], 10)
    return any(line.startswith('job-') for line in out.splitlines())


def conn_uuid(runner):
    rc, out = runner.run(['nmcli', '-t', '-f', 'UUID,DEVICE', 'con', 'show', '--active'], 10)
    for line in out.splitlines():
        u, _, d = line.partition(':')
        if d == IFACE:
            return u
    return ''


def other_links(runner):
    rc, out = runner.run(['ip', '-4', 'route', 'show', 'default'], 10)
    devs = []
    for line in out.splitlines():
        p = line.split()
        if 'dev' in p and p.index('dev') + 1 < len(p):
            d = p[p.index('dev') + 1]
            if d != IFACE and d not in devs:
                devs.append(d)
    return devs


def mac_bytes(text):
    try:
        b = bytes(int(x, 16) for x in text.split(':'))
    except ValueError:
        return None
    return b if len(b) == 6 else None


def router(runner):
    """The BSSID wlan0 is connected to: the only source CSI is collected from."""
    rc, out = runner.run(['iw', 'dev', IFACE, 'link'], 10)
    for line in out.splitlines():
        if line.startswith('Connected to '):
            return mac_bytes(line.split()[2])
    return None


def link_channel(runner):
    """'channel/width' for makecsiparams, from `iw dev wlan0 info`, e.g. '36/80'."""
    rc, out = runner.run(['iw', 'dev', IFACE, 'info'], 10)
    m = re.search(r'channel (\d+) \(\d+ MHz\), width: (\d+) MHz', out)
    if not m:
        return None
    width = int(m.group(2))
    if width not in (20, 40, 80):
        return None
    return '%s/%d' % (m.group(1), width)


def iface(runner, name):
    return runner.exists(os.path.join(SYSNET, name))


# -- nexmon_csi reports -------------------------------------------------------------------------------------------
_HDR = struct.Struct('<HbB6sHHHH')       # magic, rssi, frame control, source, seq, core/stream, chanspec, chip
MAGIC = 0x1111

FC_NAMES = {0x80: 'beacon', 0x08: 'data', 0x88: 'qos', 0x50: 'probe-resp', 0xd4: 'ack'}


def fc_name(fc):
    return FC_NAMES.get(fc, 'fc%02x' % fc)


def parse(payload):
    """One nexmon_csi UDP payload (BCM43455c0 layout: int16 I/Q pairs after an 18-byte header) or None."""
    if len(payload) < _HDR.size + 4 * 64:
        return None
    magic, rssi, fc, src, seq, core, chanspec, chip = _HDR.unpack_from(payload)
    if magic != MAGIC:
        return None
    body = payload[_HDR.size:]
    n = len(body) // 4
    if n not in (64, 128, 256):
        return None
    raw = np.frombuffer(body[:n * 4], dtype='<i2').astype(np.float64)
    iq = raw[0::2] + 1j * raw[1::2]
    return {'rssi': rssi, 'fc': fc, 'src': bytes(src), 'seq': seq, 'core': core & 7,
            'stream': (core >> 3) & 7, 'chanspec': chanspec, 'chip': chip, 'n': n, 'iq': iq}


def amplitude(iq):
    return np.abs(np.asarray(iq))


def candidates(n):
    """Sub-carrier indices (FFT order) that can carry signal: not DC, not the guard band around n/2."""
    guard = max(1, (n * 11) // 128)
    idx = np.arange(n)
    keep = (idx != 0) & (np.abs(idx - n // 2) > guard)
    return idx[keep]


def active_mask(recent):
    """Sub-carriers whose median amplitude is a fair share of the typical one."""
    a = np.asarray(recent, dtype=np.float64)
    n = a.shape[1]
    med = np.median(a, axis=0)
    mask = np.zeros(n, dtype=bool)
    cand = candidates(n)
    typical = np.median(med[cand]) if len(cand) else 0.0
    if typical <= 0:
        return mask
    mask[cand] = med[cand] > 0.2 * typical
    return mask


class Group:
    def __init__(self):
        self.recent = deque(maxlen=30)
        self.idx, self.t_mask, self.prev = None, 0.0, None
        self.reset()

    def reset(self):
        self.win = deque()                        # [t, pattern, still in the fast window]
        self.fast = self.ref = None
        self.n_fast = self.n_ref = 0
        self.cs = deque(maxlen=900)
        self.calm, self.t_calm = None, 0.0


class Features:
    """Per frame group (kind / sub-carriers / occupied half): c, the mean absolute change of the median-normalised
    pattern since the group's last report (within 1 s), and s, the distance of the last second's mean pattern from
    the 10 s before it, using only calm reports (c no more than 4 x the group's 25th percentile) so a walk leaves no
    tail. Running sums keep it O(sub-carriers) a report."""
    MASK_EVERY = 300.0
    FAST, REF = 1.0, 10.0
    MAX_GROUPS = 16

    def __init__(self):
        self.groups = {}

    @staticmethod
    def key(rep, amp):
        n = rep['n']
        cand = candidates(n)
        up = amp[cand[cand < n // 2]].sum()
        lo = amp[cand[cand > n // 2]].sum()
        occ = 'F' if n == 64 else 'U' if up > 4 * lo else 'L' if lo > 4 * up else 'F'
        return '%s/%d/%s' % (fc_name(rep['fc']), n, occ)

    def add(self, rep, t):
        amp = amplitude(rep['iq'])
        key = self.key(rep, amp)
        g = self.groups.get(key)
        if g is None:
            if len(self.groups) >= self.MAX_GROUPS:
                return None
            g = self.groups[key] = Group()
        g.recent.append(amp)
        if (g.idx is None and len(g.recent) >= 20) or (g.idx is not None and t - g.t_mask > self.MASK_EVERY):
            idx = np.flatnonzero(active_mask(list(g.recent)))
            if g.idx is None or not np.array_equal(idx, g.idx):
                g.prev = None
                g.reset()
            g.idx, g.t_mask = idx, t
        if g.idx is None or len(g.idx) == 0:
            return None
        vals = amp[g.idx]
        m = float(np.median(vals))
        if m <= 0:
            return None
        norm = vals / m
        c = None
        if g.prev is not None and t - g.prev[0] <= 1.0:
            c = float(np.mean(np.abs(norm - g.prev[1])))
        g.prev = (t, norm)
        if g.fast is None:
            g.fast, g.ref = np.zeros_like(norm), np.zeros_like(norm)
        if c is not None:
            g.cs.append(c)
            if t - g.t_calm >= 2 and len(g.cs) >= 30:
                g.calm, g.t_calm = 4 * float(np.percentile(np.fromiter(g.cs, float), 25)), t
        if c is not None and (g.calm is None or c <= g.calm):
            g.win.append([t, norm, True])
            g.fast += norm
            g.n_fast += 1
        for e in g.win:                           # move what left the last second into the reference
            if not e[2]:
                continue
            if t - e[0] <= self.FAST:
                break
            e[2] = False
            g.fast -= e[1]
            g.ref += e[1]
            g.n_fast -= 1
            g.n_ref += 1
        while g.win and t - g.win[0][0] > self.FAST + self.REF:
            e = g.win.popleft()
            if e[2]:
                g.fast -= e[1]
                g.n_fast -= 1
            else:
                g.ref -= e[1]
                g.n_ref -= 1
        s = None
        if g.n_fast >= 3 and g.n_ref >= 10 and g.win and t - g.win[0][0] >= 0.5 * (self.FAST + self.REF):
            s = float(np.mean(np.abs(g.fast / g.n_fast - g.ref / g.n_ref)))
        return {'k': 'csi', 't': round(t, 3), 'g': key, 'c': None if c is None else round(c, 4),
                's': None if s is None else round(s, 4), 'r': rep['rssi']}


def open_reports(ifname=IFACE, port=CSI_PORT):
    """The firmware broadcasts reports as UDP to port 5500 on wlan0; listen only."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, ifname.encode())
    except OSError:
        pass
    sock.bind(('', port))
    sock.setblocking(False)
    return sock


# -- firmware swap ------------------------------------------------------------------------------------------------
def wait(cond, secs, step, clock, sleep):
    end = clock() + secs
    while clock() < end:
        if cond():
            return True
        sleep(step)
    return cond()


def drop_monitor(runner):
    if iface(runner, MON):
        runner.run(['ip', 'link', 'set', MON, 'down'])
        runner.run(['iw', 'dev', MON, 'del'])


def load_fw(runner, folder, clock=time.time, sleep=time.sleep):
    """Reload brcmfmac; with a folder the kernel looks there first for the firmware. The search path is always
    cleared again, even when the reload fails."""
    drop_monitor(runner)
    runner.run(['ip', 'link', 'set', IFACE, 'down'])
    runner.set_fw_path(folder)
    try:
        runner.run(['modprobe', '-r', 'brcmfmac_cyw'])
        runner.run(['modprobe', '-r', 'brcmfmac'])
        rc, out = runner.run(['lsmod'])
        if any(line.split()[:1] == ['brcmfmac'] for line in out.splitlines()):
            return False
        runner.run(['modprobe', 'brcmfmac'], 60)
        ok = wait(lambda: iface(runner, IFACE) and fwid(runner) != '', 30, 0.5, clock, sleep)
        sleep(3)                                  # clm_blob and nvram are fetched after the main image
        return ok
    finally:
        runner.set_fw_path(None)


def restore(runner, normal, uuid, say=log, clock=time.time, sleep=time.sleep):
    """Normal firmware, wlan0 managed and connected. Safe to run more than once. Returns (connected, fw_ok)."""
    drop_monitor(runner)
    runner.set_fw_path(None)
    fw = fwid(runner) if iface(runner, IFACE) else ''
    need = (not fw) or (fw != normal if normal else is_csi_firmware(fw))
    if need:
        say('loading the normal firmware')
        if not load_fw(runner, None, clock, sleep):
            say('the normal firmware did not come up by itself')
    runner.run(['nmcli', 'dev', 'set', IFACE, 'managed', 'yes'])
    up = lambda: nmstate(runner) == 'connected'  # noqa: E731
    if not wait(up, 25, 1, clock, sleep):
        if not uuid or runner.run(['nmcli', 'con', 'up', 'uuid', uuid], 60)[0] != 0:
            runner.run(['nmcli', 'dev', 'connect', IFACE], 60)
        wait(up, 30, 1, clock, sleep)
    fw = fwid(runner)
    return up(), (fw == normal) if normal else (not is_csi_firmware(fw))


def csi_enable(runner, channel, mac):
    """Collect CSI on the router's channel from the router's address only."""
    macs = ':'.join('%02x' % b for b in mac)
    rc, params = runner.run(['makecsiparams', '-c', channel, '-C', '1', '-N', '1', '-m', macs], 10)
    params = params.strip()
    if rc != 0 or not params:
        return False
    return runner.run(['nexutil', '-I' + IFACE, '-s500', '-b', '-l34', '-v' + params], 10)[0] == 0


def take_lock():
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.bind(LOCK_NAME)
    except OSError:
        s.close()
        return None
    return s


# -- a session ----------------------------------------------------------------------------------------------------
class Session:
    def __init__(self, runner=None, emit=None, clock=time.time, sleep=time.sleep, lock=take_lock,
                 reports=open_reports, stdin=None, tool=None):
        self.runner = runner or Runner()
        self._emit = emit or self._stdout
        self.clock, self.sleep, self.lock, self.reports = clock, sleep, lock, reports
        self.stdin = stdin if stdin is not None else sys.stdin
        self.tool = tool or [sys.executable, os.path.realpath(__file__)]
        self.gone = False
        self.restored = None

    @staticmethod
    def _stdout(o):
        sys.stdout.write(json.dumps(o, separators=(',', ':')) + '\n')
        sys.stdout.flush()

    def emit(self, o):
        if self.gone:
            return
        try:
            self._emit(o)
        except (BrokenPipeError, OSError, ValueError):
            self.gone = True

    def say(self, text, state=None, **kw):
        o = {'k': 'state', 's': state, 'n': text} if state else {'k': 'info', 'n': text}
        o.update(kw)
        self.emit(o)
        log(text)

    def precheck(self):
        r = self.runner
        ok, why = support(r)
        if not ok:
            return why
        if iface(r, 'wlan0mon') or iface(r, MON):
            return 'monitor mode is on: give the Wi-Fi back first'
        if job_network(r):
            return 'not on a job- customer network'
        if nmstate(r) != 'connected':
            return "connect the kit's Wi-Fi to your own network first: sensing listens to that router"
        if is_csi_firmware(fwid(r)):
            return 'the sensing firmware is already loaded: run the restore step'
        return None

    def run(self, minutes=DEFAULT_MINUTES):
        minutes = max(1, min(MAX_MINUTES, int(minutes)))
        lock = self.lock()
        if lock is None:
            self.say('Wi-Fi sensing is already on, or still giving the Wi-Fi back', 'off')
            return 1
        try:
            return self._run(minutes)
        finally:
            if hasattr(lock, 'close'):
                lock.close()

    def _run(self, minutes):
        r = self.runner
        problem = self.precheck()
        mac = channel = None
        if not problem:
            mac, channel = router(r), link_channel(r)
            if mac is None or channel is None:
                problem = 'could not read the router the Wi-Fi is connected to'
        if problem:
            self.say(problem, 'off')
            return 1
        normal, uuid, other = fwid(r), conn_uuid(r), other_links(r)
        t0 = self.clock()
        # The watcher carries everything it needs on its command line: nothing is saved to disk.
        rc, _ = r.run(['systemd-run', '--unit=ops-csi-watch-%d' % os.getpid(), '--collect', '--quiet'] + self.tool +
                      ['watch', str(os.getpid()), '--normal', normal, '--uuid', uuid,
                       '--deadline', str(int(t0 + minutes * 60 + 300))], 30)
        if rc != 0:
            self.say('the safety watcher did not start; nothing was changed', 'off')
            return 1
        self.say('loading the sensing firmware; the Wi-Fi leaves its network', 'starting', ch=channel,
                 other=','.join(other))

        def stop(signum, frame):
            raise Stop('stopped by a signal')
        old = {}
        for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            try:
                old[s] = signal.signal(s, stop)
            except ValueError:                    # not the main thread (tests)
                pass
        why = 'stopped'
        try:
            r.run(['nmcli', 'dev', 'set', IFACE, 'managed', 'no'])
            self.sleep(1)
            if not load_fw(r, os.path.join(FW_ROOT, 'fw'), self.clock, self.sleep):
                raise Stop('the sensing firmware did not come up')
            if not is_csi_firmware(fwid(r)):
                raise Stop('the sensing firmware is not running after the reload')
            r.run(['nmcli', 'dev', 'set', IFACE, 'managed', 'no'])
            r.run(['ip', 'link', 'set', IFACE, 'up'])
            r.run(['iw', 'dev', IFACE, 'set', 'power_save', 'off'])
            if r.run(['iw', 'dev', IFACE, 'interface', 'add', MON, 'type', 'monitor'])[0] != 0 or \
                    r.run(['ip', 'link', 'set', MON, 'up'])[0] != 0:
                raise Stop('the monitor interface did not come up')
            if not csi_enable(r, channel, mac):
                raise Stop('the firmware did not take the router channel')
            self.say('listening to the router on %s' % channel, 'on', ch=channel, other=','.join(other))
            why = self.listen(mac, channel, t0 + minutes * 60, minutes)
        except Stop as e:
            why = str(e)
        except Exception as e:                    # whatever happens, the Wi-Fi goes back
            why = 'error: %s' % e
        finally:
            for s in old:
                signal.signal(s, signal.SIG_IGN)
            self.say('%s; giving the Wi-Fi back' % why, 'stopping')
            ok, fw_ok = restore(r, normal, uuid, clock=self.clock, sleep=self.sleep)
            self.restored = (ok, fw_ok)
            back = 'the Wi-Fi is back on its network' if ok else \
                'the Wi-Fi is NOT back on its network yet (%s)' % nmstate(r)
            if fw_ok is False:
                back += '; the normal firmware did not come back (restart the kit if the Wi-Fi stays off)'
            self.say(back, 'off', restored=bool(ok), firmware=fw_ok)
            for s, h in old.items():
                signal.signal(s, h)
        return 0

    def listen(self, mac, channel, deadline, minutes):
        sock = self.reports()
        feats = Features()
        now = self.clock()
        last, count, t_rate, resent = now, 0, now, False
        try:
            while True:
                now = self.clock()
                if now >= deadline:
                    return 'sensing stopped after %d minutes' % minutes
                if self.gone:
                    return 'the app went away'
                rl, _, _ = select.select([sock, self.stdin], [], [], 0.5)
                if self.stdin in rl:
                    line = self.stdin.readline()
                    if not line or line.strip() == 'stop':
                        return 'stopped'
                if sock in rl:
                    for _ in range(64):
                        try:
                            fr = sock.recv(4096)
                        except (BlockingIOError, InterruptedError):
                            break
                        if not fr:
                            break
                        rep = parse(fr)
                        if rep is None or rep['src'] != mac:      # our own router only
                            continue
                        t = self.clock()
                        out = feats.add(rep, t)
                        last, count = t, count + 1
                        if out:
                            self.emit(out)
                now = self.clock()
                if now - t_rate >= 2:
                    self.emit({'k': 'rate', 'n': round(count / (now - t_rate), 1)})
                    count, t_rate = 0, now
                if now - last > 15 and not resent:
                    resent = True
                    self.say('no reports for 15 s: asking the firmware again')
                    csi_enable(self.runner, channel, mac)
                if now - last > 40:
                    return 'no reports from the router for 40 s'
                if not iface(self.runner, IFACE) or not iface(self.runner, MON):
                    return 'the Wi-Fi interface went away'
        finally:
            sock.close()


def pid_alive(pid):
    try:
        with open('/proc/%d/cmdline' % pid, 'rb') as f:
            return b'csi' in f.read()
    except OSError:
        return False


def watch(runner, pid, normal, uuid, deadline, alive=pid_alive, clock=time.time, sleep=time.sleep,
          locked=None):
    """Outside the app (systemd-run): when the session dies, or runs past its deadline, give the Wi-Fi back. The
    session's lock being free means it finished its own restore."""
    locked = locked or _session_locked
    log('watcher: on for session %d' % pid)
    while True:
        sleep(3)
        if alive(pid) and clock() < deadline:
            continue
        if alive(pid):
            log('watcher: the session is past its limit; stopping it')
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
            wait(lambda: not alive(pid), 90, 1, clock, sleep)
            if alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        if not locked() and not is_csi_firmware(fwid(runner)) and nmstate(runner) == 'connected':
            log('watcher: the session gave the Wi-Fi back; done')
            return 0
        log('watcher: the session ended without giving the Wi-Fi back; doing it now')
        ok, fw_ok = restore(runner, normal, uuid, lambda m: log('watcher: ' + m), clock, sleep)
        log('watcher: Wi-Fi %s; normal firmware %s' % ('back' if ok else 'NOT back', fw_ok))
        return 0


def _session_locked():
    s = take_lock()
    if s is None:
        return True
    s.close()
    return False


def main(argv=None, runner=None):
    p = argparse.ArgumentParser(prog='ops-csi', description='Wi-Fi CSI sensing (listen only).')
    sub = p.add_subparsers(dest='cmd')
    sub.add_parser('check')
    sub.add_parser('status')
    rp = sub.add_parser('run')
    rp.add_argument('--minutes', type=int, default=DEFAULT_MINUTES)
    sub.add_parser('restore').add_argument('--uuid', default='')
    wp = sub.add_parser('watch')
    wp.add_argument('pid', type=int)
    wp.add_argument('--normal', default='')
    wp.add_argument('--uuid', default='')
    wp.add_argument('--deadline', type=float, default=0)
    a = p.parse_args(argv)
    runner = runner or Runner()
    if a.cmd == 'check':
        ok, why = support(runner)
        print(json.dumps({'ok': ok, 'reason': why}))
        return 0 if ok else 1
    if a.cmd == 'status':
        fw = fwid(runner)
        print(json.dumps({'sensing': _session_locked(), 'csi_firmware': is_csi_firmware(fw), 'wlan0': nmstate(runner)}))
        return 0
    if a.cmd is None:
        p.print_help()
        return 2
    if os.geteuid() != 0 and not runner.prefix:
        print('run it as root (through the sudoers rule)')
        return 1
    if a.cmd == 'run':
        return Session(runner).run(a.minutes)
    if a.cmd == 'watch':
        return watch(runner, a.pid, a.normal, a.uuid, a.deadline or time.time() + MAX_MINUTES * 60)
    if a.cmd == 'restore':
        ok, fw_ok = restore(runner, '', a.uuid, print)
        print('Wi-Fi %s; normal firmware %s' % ('connected' if ok else 'NOT connected', fw_ok))
        return 0 if ok else 1
    return 2


if __name__ == '__main__':
    sys.exit(main())
