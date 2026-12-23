"""The windows open on the desktop: what they are, how long they have run, what they cost, and how to switch to
one or close it. No Qt here, so everything is tested without a screen.

How windows are listed depends on the desktop, so there is one small backend for each, all with the same three
calls (list, switch, close):

* Wayland (labwc and other wlroots desktops): `wlrctl`, which speaks wlr-foreign-toplevel-management. That
  protocol gives a program id and a title for each window and nothing else: no process number and no unique
  handle that outlives the command. So the process is worked out from the program id, and left unknown when that
  is not certain, and two windows with the same program id and title cannot be told apart.
* X11: `wmctrl`, which gives a real window number and usually the process number too.
* Neither: a backend that only says, in plain words, why there is nothing to show.

No picture of a window is taken anywhere in here. See docs/wiki/Open-Windows.md for why."""
from dataclasses import dataclass, field, replace
import os
import re
import shutil
import socket
import subprocess
import time

TIMEOUT = 4.0                       # seconds a listing or an action may take before it is given up
COMM_LENGTH = 15                    # the kernel cuts a process's short name to this many characters
# Programs that run other programs: their own name says nothing about whose window it is.
RUNNERS = ("env", "sh", "bash", "dash", "zsh", "python", "python3", "perl", "node", "flatpak", "snap", "sudo", "bwrap")

NO_SESSION = "There is no desktop session here, so there are no windows to show."
NO_WLRCTL = ("Listing windows on this Wayland desktop needs the small program wlrctl. "
             "Tick Open windows in the installer to add it (Debian 13 and later have it).")
NO_WMCTRL = "Listing windows on this X11 desktop needs the small program wmctrl: sudo apt install wmctrl"
HALF_WAYLAND = ("This is a Wayland desktop, but the app was not told which one (WAYLAND_DISPLAY is not set), "
                "so it cannot ask for the windows.")
NOT_OFFERED = ("This desktop does not let one program see another's windows "
               "(it does not offer wlr-foreign-toplevel-management).")
NO_MANAGER = "This X11 desktop's window manager does not publish a list of windows."
GONE = "That window has closed or changed its title. Look again."
TWINS = ("Two windows have the same program and title, and this desktop cannot tell them apart. "
         "Closing one would close both, so nothing was closed.")
UNTITLED_TWINS = "That window has no title, so it cannot be told apart from the program's other windows."


@dataclass(frozen=True)
class Window:
    """One open window. None means not known, never zero."""
    key: str                        # names the window to its own backend for as long as the listing holds
    app_id: str
    title: str
    pid: int | None = None
    age: float | None = None        # seconds its program has been running
    cpu: float | None = None        # per cent of the whole processor, for the program and everything it started
    memory: int | None = None       # bytes, for the same processes
    sharing: int = 1                # how many of the listed windows belong to the same process
    twin: bool = False              # another window has the same program and title, and they cannot be told apart


@dataclass(frozen=True)
class Listing:
    """What a backend found, or the plain reason it could not look."""
    windows: list = field(default_factory=list)
    reason: str = ""


def clean(text):
    """A title fit to draw: one line, with undecodable bytes and control characters shown as spaces."""
    return " ".join("".join(c if c.isprintable() and not 0xD800 <= ord(c) <= 0xDFFF else " " for c in text).split())


def run(argv):
    """Run a command given as a list, never through a shell: (exit code, output, errors)."""
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return 124, "", "it did not answer in time"
    except OSError as exc:
        return 127, "", str(exc)
    # surrogateescape, so a title that is not proper UTF-8 can be handed back exactly as it came
    return done.returncode, done.stdout.decode("utf-8", "surrogateescape"), done.stderr.decode("utf-8", "replace")


# ---- Wayland, through wlrctl

def parse_wlrctl(text):
    """Windows from `wlrctl toplevel list`, whose source (wlrctl 0.2.2, toplevel.c) prints "%s: %s\\n" with the
    program id and the title. A line of any other shape is the tail of a title with a line break in it."""
    pairs = []
    for line in text.split("\n"):
        app_id, colon, title = line.partition(": ")
        if colon and app_id:
            pairs.append((app_id, title))
    seen, windows = {}, []
    for pair in pairs:
        seen[pair] = seen.get(pair, 0) + 1
        windows.append(Window(key=f"{pair[0]}\x1f{pair[1]}\x1f{seen[pair]}", app_id=pair[0], title=pair[1],
                              twin=pairs.count(pair) > 1))
    return windows


def wlrctl_match(window):
    """The arguments that pick a window out. wlrctl compares the whole text, not a part of it, and splits only at
    the first colon, so a title may hold anything. An untitled window can only be named by its program."""
    return [f"app_id:{window.app_id}"] + ([f"title:{window.title}"] if window.title else [])


class WlrctlBackend:
    name = "Wayland"

    def __init__(self, run=run):
        self.run = run

    def list(self):
        code, out, err = self.run(["wlrctl", "toplevel", "list"])
        if code == 0:
            return Listing(parse_wlrctl(out))
        if "interface not found" in err:
            return Listing(reason=NOT_OFFERED)
        return Listing(reason=f"wlrctl could not list the windows: {clean(err) or f'it stopped with code {code}'}.")

    def _look(self, window):
        """(windows wlrctl would act on, whether it could be asked at all), read afresh just before acting."""
        now = self.list()
        if now.reason:
            return None, now.reason
        return [w for w in now.windows if w.app_id == window.app_id
                and (w.title == window.title or not window.title)], ""

    def switch(self, window):
        found, reason = self._look(window)
        if not found:
            return False, reason or GONE
        if not window.title and len(found) > 1:
            return False, UNTITLED_TWINS
        code, _out, err = self.run(["wlrctl", "toplevel", "focus"] + wlrctl_match(window))
        if code:
            return False, clean(err) or GONE
        return True, ("Asked for the first of the windows with this name." if len(found) > 1 else "")

    def close(self, window):
        """Ask one window to close. wlrctl sends the request to every match, so more than one is refused."""
        found, reason = self._look(window)
        if not found:
            return False, reason or GONE
        if len(found) > 1:
            return False, TWINS if window.title else UNTITLED_TWINS
        code, _out, err = self.run(["wlrctl", "toplevel", "close"] + wlrctl_match(window))
        return (False, clean(err) or GONE) if code else (True, "")


# ---- X11, through wmctrl

WMCTRL_LINE = re.compile(r"(0x[0-9a-fA-F]+)\s+(-?\d+)\s+(\d+)\s+(.*)")


def class_name(wm_class):
    """The program's class from wmctrl's "instance.Class". Either half may hold dots of its own, so equal halves
    are looked for first ("org.gnome.Nautilus.Org.gnome.Nautilus")."""
    middle = len(wm_class) // 2
    if wm_class[middle:middle + 1] == "." and wm_class[:middle].lower() == wm_class[middle + 1:].lower():
        return wm_class[middle + 1:]
    return wm_class.rpartition(".")[2] or wm_class


def parse_wmctrl(text, host=""):
    """Windows from `wmctrl -l -p -x`: number, desktop, process, class, computer name, title. Desktop -1 means on
    every desktop, which is how panels and the desktop itself are listed, so those are left out. `host` is this
    computer's name, which finds the end of a class that has a space in it."""
    windows = []
    for line in text.split("\n"):
        match = WMCTRL_LINE.match(line)
        if not match or int(match[2]) < 0:
            continue
        rest = match[4]
        split = re.match(r"(.+?)\s+" + re.escape(host) + r"(?:\s(.*))?$", rest) if host else None
        if split:
            wm_class, title = split[1], split[2] or ""
        else:
            parts = rest.split(None, 1)
            wm_class = parts[0] if parts else ""
            title = re.sub(r"^\S+\s?", "", parts[1]) if len(parts) > 1 else ""
        windows.append(Window(key=match[1].lower(), app_id=class_name(wm_class.strip()),
                              title="" if title == "N/A" else title, pid=int(match[3]) or None))
    return windows


class WmctrlBackend:
    name = "X11"

    def __init__(self, run=run, host=None):
        self.run = run
        self.host = socket.gethostname() if host is None else host

    def list(self):
        code, out, err = self.run(["wmctrl", "-u", "-l", "-p", "-x"])
        if code == 0:
            return Listing(parse_wmctrl(out, self.host))
        if "client list" in err:
            return Listing(reason=NO_MANAGER)
        return Listing(reason=f"wmctrl could not list the windows: {clean(err) or f'it stopped with code {code}'}.")

    def _act(self, window, flag):
        # X11 may give a closed window's number to a new one, so the program has to be the same as well
        now = self.list()
        if now.reason:
            return False, now.reason
        if not any((w.key, w.app_id) == (window.key, window.app_id) for w in now.windows):
            return False, GONE
        code, _out, err = self.run(["wmctrl", "-i", flag, window.key])
        return (False, clean(err) or GONE) if code else (True, "")

    def switch(self, window):
        return self._act(window, "-a")

    def close(self, window):
        return self._act(window, "-c")


class UnavailableBackend:
    """Stands in where windows cannot be listed, and says why."""
    name = "Not available"

    def __init__(self, reason):
        self.reason = reason

    def list(self):
        return Listing(reason=self.reason)

    def switch(self, window):
        return False, self.reason

    def close(self, window):
        return False, self.reason


def choose_backend(env=None, which=shutil.which, run=run):
    """The backend for this session. Wayland is asked about first: a Wayland desktop sets DISPLAY too, for older
    programs, and wmctrl there would list those few windows as if they were all of them."""
    env = os.environ if env is None else env
    if env.get("WAYLAND_DISPLAY"):
        return WlrctlBackend(run) if which("wlrctl") else UnavailableBackend(NO_WLRCTL)
    if env.get("XDG_SESSION_TYPE") == "wayland":
        return UnavailableBackend(HALF_WAYLAND)
    if env.get("DISPLAY"):
        return WmctrlBackend(run) if which("wmctrl") else UnavailableBackend(NO_WMCTRL)
    return UnavailableBackend(NO_SESSION)


# ---- what a program costs, from /proc

@dataclass(frozen=True)
class Process:
    pid: int
    parent: int
    comm: str
    ticks: int                      # processor time used, in clock ticks
    start: int                      # when it started, in clock ticks since the computer did
    resident: int = 0               # bytes in memory, of which
    shared: int = 0                 # bytes also in use by others
    names: tuple = ()               # what the program could be called, in lower case


def parse_stat(text):
    """(short name, parent, ticks used, start) from /proc/<pid>/stat. The name is in brackets and may itself hold
    spaces and brackets, so the fields are counted from the last one."""
    head, _, tail = text.rpartition(")")
    fields = tail.split()
    return head.partition("(")[2], int(fields[1]), int(fields[11]) + int(fields[12]), int(fields[19])


def program_names(comm, argv):
    """What a process may be known as: its short name, its command, and for a runner such as python3 the script
    it runs."""
    names = [comm]
    if argv and argv[0]:
        command = os.path.basename(argv[0].split(" ")[0])
        names.append(command)
        if re.sub(r"[\d.]+$", "", command) in RUNNERS:
            script = next((a for a in argv[1:] if a and not a.startswith("-")), "")
            names.append(re.sub(r"\.(py|sh|pl|js)$", "", os.path.basename(script)))
    return tuple(dict.fromkeys(n.lower() for n in names if n and re.sub(r"[\d.]+$", "", n.lower()) not in RUNNERS))


def read_processes(root="/proc", uid=None, page=None):
    """{pid: Process} for this user's processes. One that ends while it is being read is left out."""
    uid = os.getuid() if uid is None else uid
    page = os.sysconf("SC_PAGE_SIZE") if page is None else page
    found = {}
    try:
        entries = [name for name in os.listdir(root) if name.isdigit()]
    except OSError:
        return found
    for name in entries:
        folder = os.path.join(root, name)
        try:
            if os.stat(folder).st_uid != uid:
                continue
            with open(os.path.join(folder, "stat"), encoding="utf-8", errors="replace") as f:
                comm, parent, ticks, start = parse_stat(f.read())
            with open(os.path.join(folder, "statm")) as f:
                memory = f.read().split()
            with open(os.path.join(folder, "cmdline"), encoding="utf-8", errors="replace") as f:
                argv = f.read().rstrip("\0").split("\0")
            found[int(name)] = Process(int(name), parent, comm, ticks, start, int(memory[1]) * page,
                                       int(memory[2]) * page, program_names(comm, argv))
        except (OSError, ValueError, IndexError):
            continue
    return found


def tree(pid, processes):
    """A process and everything started from it."""
    children = {}
    for p in processes.values():
        children.setdefault(p.parent, []).append(p.pid)
    found, waiting = [], [pid] if pid in processes else []
    while waiting:
        now = waiting.pop()
        if now not in found:
            found.append(now)
            waiting.extend(children.get(now, ()))
    return found


def process_for(app_id, processes, command=""):
    """The process behind a program id, or None when none or several fit. An id is the program's own name
    ("foot") or a reversed address that ends in it ("org.gnome.Nautilus"); `command` is what its menu entry runs.
    A program's helpers share its name, so only a match with no matching ancestor counts."""
    wanted = {app_id.lower(), app_id.lower().rpartition(".")[2], os.path.basename(command).lower()}
    wanted -= {"", *RUNNERS}
    wanted |= {name[:COMM_LENGTH] for name in wanted if len(name) > COMM_LENGTH}
    matches = {p.pid for p in processes.values() if wanted & set(p.names)}

    def has_matching_ancestor(pid):
        seen, now = set(), processes[pid].parent
        while now in processes and now not in seen:
            if now in matches:
                return True
            seen.add(now)
            now = processes[now].parent
        return False

    roots = [pid for pid in matches if not has_matching_ancestor(pid)]
    return roots[0] if len(roots) == 1 else None


def tree_memory(pids, processes):
    """About how much memory a group of processes takes. Pages they share are counted once, at the size the
    largest sharer reports; adding up every process's own total would count them again for each."""
    group = [processes[pid] for pid in pids]
    return sum(max(0, p.resident - p.shared) for p in group) + max((p.shared for p in group), default=0)


class Meter:
    """Turns two readings of the processor time used into a percentage of the whole processor."""

    def __init__(self, hertz=None, cores=None):
        self.hertz = hertz or os.sysconf("SC_CLK_TCK")
        self.cores = cores or os.cpu_count() or 1
        self.before, self.when, self.now, self.at = {}, None, {}, None

    def feed(self, processes, at):
        self.before, self.when = self.now, self.at
        self.now, self.at = {pid: (p.start, p.ticks) for pid, p in processes.items()}, at

    def percent(self, pids):
        """None until there are two readings of at least one of these processes."""
        if self.when is None or self.at <= self.when:
            return None
        used = [self.now[pid][1] - self.before[pid][1] for pid in pids
                if pid in self.now and pid in self.before and self.now[pid][0] == self.before[pid][0]]
        if not used:
            return None
        share = 100.0 * sum(used) / self.hertz / (self.at - self.when) / self.cores
        return min(100.0, max(0.0, share))


def uptime(path="/proc/uptime"):
    try:
        with open(path) as f:
            return float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def measure(windows, processes, meter, up, commands=None):
    """The windows with what is known of each one's process filled in. `commands` is {program id in lower case:
    the command its menu entry runs}."""
    commands = commands or {}
    known = [w.pid if w.pid in processes else process_for(w.app_id, processes, commands.get(w.app_id.lower(), ""))
             for w in windows]
    out = []
    for window, pid in zip(windows, known):
        if pid is None:
            out.append(replace(window, pid=None))
            continue
        pids = tree(pid, processes)
        age = None if up is None else max(0.0, up - processes[pid].start / meter.hertz)
        out.append(replace(window, pid=pid, age=age, cpu=meter.percent(pids), sharing=known.count(pid),
                           memory=tree_memory(pids, processes)))
    return out


def snapshot(backend, meter, commands=None, own_title="", processes=None):
    """One full look at the desktop. The app's own window is left out: it is the one being looked at."""
    listing = backend.list()
    if listing.reason:
        return listing
    processes = read_processes() if processes is None else processes
    meter.feed(processes, time.monotonic())
    windows = [w for w in listing.windows if w.pid != os.getpid() and not (own_title and w.title == own_title)]
    return Listing(measure(windows, processes, meter, uptime(), commands))


# ---- words and layout

def age_text(seconds):
    """How long a program has been running, to the two largest units."""
    if seconds is None:
        return "Running time not known"
    minutes = int(seconds) // 60
    if minutes < 1:
        return "Running for under a minute"
    days, hours, minutes = minutes // 1440, minutes // 60 % 24, minutes % 60
    if days:
        return f"Running for {days} d {hours} h"
    return f"Running for {hours} h {minutes} min" if hours else f"Running for {minutes} min"


def cost_text(window):
    """Processor and memory on one line, saying so when a figure is not known or is not this window's alone."""
    if window.pid is None:
        return "Processor and memory not known"
    cpu = "measuring" if window.cpu is None else f"{window.cpu:.0f}%" if window.cpu >= 10 else f"{window.cpu:.1f}%"
    parts = [f"Processor {cpu}"]
    if window.memory is not None:
        mb = window.memory / 1048576
        parts.append(f"memory about {mb / 1024:.1f} GB" if mb >= 1024 else f"memory about {mb:.0f} MB")
    if window.sharing > 1:
        parts.append(f"shared by {window.sharing} windows")
    return ", ".join(parts)


def layout(count):
    """Where each card goes, as (row, column, rows, columns) in reading order. One fills the page, two sit side by
    side, three and four make quadrants (the third takes the whole lower half), and more go three across."""
    if count == 3:
        return [(0, 0, 1, 1), (0, 1, 1, 1), (1, 0, 1, 2)]
    columns = 1 if count <= 1 else 2 if count <= 4 else 3
    return [(i // columns, i % columns, 1, 1) for i in range(count)]
