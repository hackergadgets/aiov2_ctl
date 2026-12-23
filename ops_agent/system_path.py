"""Where Debian keeps rfkill, iw, hciconfig and the like. The controller has its own copy: it runs without this package."""
import os


def add_system_folders():
    """Let this program and what it starts find rfkill, iw and the like. A normal Debian user's PATH leaves out
    the sbin folders. They go last, so nothing already on the PATH changes."""
    places = [p for p in os.environ.get("PATH", os.defpath).split(os.pathsep) if p]
    places += [p for p in ("/usr/local/sbin", "/usr/sbin", "/sbin") if p not in places]
    os.environ["PATH"] = os.pathsep.join(places)
