"""One scheduled decoder run (#480): `--decode KIND --json` as a child process, its readings in the recordings folder.

The child is ops_agent.cli_decode, so the receivers, the shared dongle lock and the busy and missing tool checks are
the ones that command already has. It ends by itself after its seconds are up, even if the app has gone."""
import os
import signal
import subprocess
import sys
import tempfile
import time

from . import cli_decode
from .files_store import default_roots

NAMES = {"sensors": "433 MHz sensors", "ais": "AIS ships", "aprs": "APRS", "adsb": "ADS-B aircraft",
         "rds": "RDS (FM)", "vor": "VOR bearing", "fox-hunt": "Fox hunt level", "navtex": "NAVTEX",
         "hfdl": "HFDL aircraft", "dab": "DAB station scan", "tetra": "TETRA metadata", "same": "SAME alerts",
         "epirb": "406 MHz beacons", "morse": "Morse (CW)", "p25": "P25 site check", "dmr": "DMR sync count",
         "subghz-survey": "Sub-GHz survey"}
# These record I/Q to a scratch file first (about 29 MB a minute), or have a limit of their own in seconds.
LIMITS = {"tetra": 180, "epirb": 180, "rds": 300, "fox-hunt": 300, "subghz-survey": 300}
FINISH_S = 60.0         # after the stop time, for closing the receiver and working through a recording


def limit_seconds(kind):
    return LIMITS.get(kind, cli_decode.MAX_SECONDS)


def tunable(kind):
    return kind in cli_decode._DEFAULT_FREQ_HZ


def default_mhz(kind):
    """The frequency it would use on its own, or 0.0 for a decoder with fixed channels."""
    return cli_decode._DEFAULT_FREQ_HZ.get(kind, 0) / 1e6


def check(kind, freq_mhz, seconds):
    """The frequency to save for the job. Raises ValueError with a reason fit to show."""
    if kind not in cli_decode.KINDS:
        raise ValueError("Unknown decoder %r." % (kind,))
    if seconds > limit_seconds(kind):
        raise ValueError("%s can run for up to %d minutes." % (NAMES.get(kind, kind), limit_seconds(kind) // 60))
    if not tunable(kind):
        return 0.0
    if not 0.01 <= freq_mhz <= 1766:
        raise ValueError("The frequency is out of range.")
    return freq_mhz


class Decode:
    def __init__(self, kind, freq_mhz, seconds):
        self.kind = kind
        self.proc = None
        folder = default_roots()["recordings"][0]
        if os.path.islink(folder):
            raise OSError("The recordings folder is a link.")
        os.makedirs(folder, mode=0o700, exist_ok=True)
        self.path = os.path.join(folder, "decode-%s-%s.json" % (kind, time.strftime("%Y%m%d-%H%M%S")))
        seconds = max(1, min(int(seconds), limit_seconds(kind)))
        argv = [sys.executable, "-B", "-m", "ops_agent.cli_decode", kind, "--seconds", str(seconds), "--json"]
        if tunable(kind):
            argv += ["--mhz", "%.6f" % freq_mhz]
        self.errors = tempfile.TemporaryFile()
        try:
            with open(self.path, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as out:
                self.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=self.errors,
                                             cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                             start_new_session=True)
        except Exception:
            self.stop()
            raise

    def exited(self):
        return self.proc.poll()

    def reason(self):
        """The command's own last word on why it failed."""
        try:
            self.errors.seek(0)
            lines = self.errors.read(4096).decode("utf-8", "replace").strip().splitlines()
        except (OSError, ValueError):
            lines = []
        return lines[0][:200] if lines else "The decoder stopped early."

    def heard(self):
        """Whether it wrote any readings. A valid quiet run writes an empty list."""
        try:
            with open(self.path, "rb") as f:
                return f.read(16).strip() not in (b"", b"[]")
        except OSError:
            return False

    def stop(self):
        """Interrupt it as Ctrl+C would, so it closes its receiver and drops the lock; then insist."""
        for sig, wait_s in ((signal.SIGINT, 1.5), (signal.SIGTERM, 0.5), (signal.SIGKILL, 1.0)):
            if self.proc is None or self.proc.poll() is not None:
                break
            try:
                (os.kill if sig == signal.SIGINT else os.killpg)(self.proc.pid, sig)
                self.proc.wait(timeout=wait_s)
            except (OSError, subprocess.TimeoutExpired):
                pass
        self.errors.close()
        try:
            if os.path.getsize(self.path) == 0:
                os.unlink(self.path)               # discard an empty file only
        except OSError:
            pass
