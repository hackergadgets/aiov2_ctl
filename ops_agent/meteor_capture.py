"""One time-limited Meteor-M LRPT pass. No command or path comes from a saved job."""
import math
import os
from pathlib import Path
import signal
import stat
import shutil
import subprocess
import tempfile

from . import decoders, satlib
from .files_store import default_roots

FREQUENCY = 137.9
MAX_SECONDS = 30 * 60


def has_picture(folder):
    """Match the Satellites browser's formats and depth without loading images on the GUI thread."""
    root = Path(folder)
    if root.is_symlink():
        return False
    for here, dirs, files in os.walk(root):
        parent = Path(here)
        if len(parent.relative_to(root).parts) >= 3:
            dirs.clear()
        else:
            dirs[:] = [name for name in dirs if not name.startswith(".")]
        for name in files:
            if name.startswith(".") or Path(name).suffix.lower() not in (".png", ".jpg", ".jpeg", ".bmp", ".webp"):
                continue
            try:
                info = (parent / name).lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_size > 0:
                return True
    return False


class Meteor:
    """Use the decoder lock and a second deadline independent of the GUI and its clock."""

    def __init__(self, seconds):
        if not 0 < seconds <= MAX_SECONDS:
            raise ValueError("A Meteor pass must have time remaining and last at most 30 minutes.")
        for tool in ("timeout", "nice", "satdump"):
            if not shutil.which(tool):
                raise OSError("Meteor-M needs " + tool + ".")
        root = Path(default_roots()["satpass"][0])
        if root.is_symlink():
            raise OSError("The satellite folder is a link.")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = tempfile.mkdtemp(prefix="Meteor-", dir=root)
        self.proc = None
        self.runner = None
        try:
            # Round UP to milliseconds so timeout can never receive zero (unlimited).
            limit = "%d.%03ds" % divmod(math.ceil(seconds * 1000), 1000)
            argv = ["timeout", "--signal=INT", "--kill-after=1s", limit]
            argv += satlib.satdump_command("meteor_m2-x_lrpt", self.path)
            decoder = decoders.Decoder("Meteor-M LRPT", [argv], lambda line: None)
            self.runner = decoders.DecoderRunner(decoder, popen=self._launch, which=shutil.which)
            ok, reason = self.runner.start()
            if not ok:
                raise OSError(reason)
        except Exception:
            self.stop()
            raise

    def _launch(self, argv, **kwargs):
        # Keep the receiver locked through child shutdown, even if the GUI exits abruptly.
        kwargs["stdout"] = subprocess.DEVNULL
        self.proc = subprocess.Popen(argv, pass_fds=(self.runner.lock_fd,), start_new_session=True, **kwargs)
        return self.proc

    def exited(self):
        return self.proc.poll()

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.send_signal(signal.SIGINT)
                self.proc.wait(timeout=1.5)
            except (OSError, subprocess.TimeoutExpired):
                pass  # the standard runner escalates and reaps below
        if self.runner is not None:
            self.runner.stop()
        try:
            Path(self.path).rmdir()  # discard empty directories only
        except OSError:
            pass
