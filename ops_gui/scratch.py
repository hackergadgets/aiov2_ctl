"""Temporary folders that carry their owner's process number.

A folder removed as Python ends is left behind when the app is stopped from outside, or leaves at once as it
does after its window closes. /tmp is held in memory on many systems, so the next start clears the old ones."""

import os
import re
import shutil
import stat
import tempfile

PREFIXES = ("ops-flipper-", "ace-inputs-")
_NAME = re.compile("(?:%s)p([0-9]+)-[^/]+" % "|".join(re.escape(p) for p in PREFIXES))


def prefix(name):
    """The start of a folder name for this process; `name` is one of PREFIXES."""
    return f"{name}p{os.getpid()}-"


def running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError):
        return True                                     # somebody else's, or no way to tell: leave it alone
    return True


def sweep(root=None, alive=running):
    """Remove this user's folders whose program has gone. Returns how many went; never raises."""
    root = root or tempfile.gettempdir()
    gone = 0
    try:
        names = os.listdir(root)
    except OSError:
        return 0
    for name in names:
        match = _NAME.fullmatch(name)
        if not match or alive(int(match[1])):
            continue
        path = os.path.join(root, name)
        try:
            info = os.lstat(path)
            if stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid():
                shutil.rmtree(path)
                gone += 1
        except OSError:
            pass
    return gone
