"""MCP servers the owner adds for Claude and Codex to use when Squelch asks them something.

They are kept in one private file that belongs to this device: it is in no release, report or recovery bundle. Nothing
is added by itself. An assistant never reaches a server directly. It talks to tools/aio-mcp-link.py, which passes on
what only reads and asks on the uConsole's screen before anything else. Needs no Qt."""
from dataclasses import dataclass, replace
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import stat
import tempfile
from urllib.parse import urlsplit

NAME = re.compile(r"[a-z][a-z0-9]{1,23}")
TAKEN = {"aio"}                                             # the kit's own controls
MOST, MOST_WORDS, MOST_READS = 6, 12, 40
LONGEST_FILE = 64 * 1024
GATE = Path(__file__).resolve().parent.parent / "tools/aio-mcp-link.py"


class LinkError(ValueError):
    """A sentence that can be shown."""


@dataclass(frozen=True)
class Link:
    name: str
    title: str = ""
    command: tuple = ()                                     # a program that speaks MCP on its input and output
    url: str = ""                                           # or a web address that does
    token: str = ""
    words: tuple = ()                                       # words in a question that mean it is about this server
    reads: tuple = ()                                       # tools the owner says only read, "site_get_*" style
    on: bool = True
    ask: bool = False                                       # ask on the screen every time, even for what only reads

    @property
    def shown(self):
        return self.title or self.name

    def where(self):
        """What it reaches, without the token or a command's arguments."""
        return urlsplit(self.url).netloc.rpartition("@")[2] if self.url else os.path.basename(self.command[0])


def path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return Path(base) / "aiov2_ctl" / "mcp-links.json"


def _words(value, most, longest, what):
    if not isinstance(value, (list, tuple)) or len(value) > most or \
            any(not isinstance(v, str) or not v.strip() or not v.isprintable() or len(v) > longest for v in value):
        raise LinkError(f"{what} could not be read.")
    return tuple(value)


def checked(row):
    """A Link from one entry of the file or from the form, or LinkError."""
    if not isinstance(row, dict) or set(row) - {"name", "title", "command", "url", "token", "words", "reads", "on", "ask"}:
        raise LinkError("An entry has something in it that is not understood.")
    name = row.get("name")
    if not isinstance(name, str) or not NAME.fullmatch(name) or name in TAKEN:
        raise LinkError("A name is 2 to 24 small letters and numbers, starts with a letter, and is not aio.")
    title, url, token = (row.get(key, "") for key in ("title", "url", "token"))
    if any(not isinstance(v, str) or not v.isprintable() for v in (title, url, token)) or len(title) > 40 or \
            len(url) > 500 or len(token) > 4000:
        raise LinkError(f"{name}: its title, address or key could not be read.")
    command = _words(row.get("command", ()), 40, 500, f"{name}: its command")
    if bool(command) == bool(url):
        raise LinkError(f"{name} needs either a web address or a command.")
    if command and token:
        raise LinkError(f"{name}: a key only goes with a web address.")
    if url:
        check_url(url)
    if not isinstance(row.get("on", True), bool):
        raise LinkError(f"{name}: on must be true or false.")
    if not isinstance(row.get("ask", False), bool):
        raise LinkError(f"{name}: ask must be true or false.")
    return Link(name, title.strip(), command, url, token,
                tuple(w.lower() for w in _words(row.get("words", ()), MOST_WORDS, 40, f"{name}: its words")),
                _words(row.get("reads", ()), MOST_READS, 80, f"{name}: its list of reading tools"), row.get("on", True),
                row.get("ask", False))


def check_url(url):
    """https, or plain http only to this device, so a key is never sent in the clear."""
    try:
        parts = urlsplit(url)
        host, _port = parts.hostname or "", parts.port
    except ValueError:
        raise LinkError("That web address could not be read.") from None
    if parts.username or parts.password:
        raise LinkError("Put the key in its own box, not in the address.")
    try:
        here = ipaddress.ip_address(host).is_loopback
    except ValueError:
        here = host == "localhost"
    if not host or not (parts.scheme == "https" or (parts.scheme == "http" and here)):
        raise LinkError("The address must start with https://. Plain http:// is only for this uConsole itself.")


def load(at=None):
    """(links, what is wrong). A file others can read or change is not used at all, as it can hold a key."""
    at = Path(at or path())
    try:
        fd = os.open(at, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return (), ""
    except OSError:
        return (), "The list of your own MCP servers could not be opened."
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return (), f"Other people could read or change {at.name}, so it is not used. Put it right with: chmod 600 {at}"
        raw = file.read(LONGEST_FILE + 1)
    try:
        data = json.loads(raw) if len(raw) <= LONGEST_FILE else None
        if not isinstance(data, dict) or not isinstance(data.get("servers"), list) or len(data["servers"]) > MOST:
            raise LinkError("The list of your own MCP servers could not be read.")
        links = tuple(checked(row) for row in data["servers"])
        if len({link.name for link in links}) != len(links):
            raise LinkError("Two of your MCP servers have the same name.")
    except LinkError as exc:
        return (), str(exc)
    except (ValueError, RecursionError):
        return (), "The list of your own MCP servers could not be read."
    return links, ""


def save(links, at=None):
    at = Path(at or path())
    if len(links) > MOST or len({link.name for link in links}) != len(links):
        raise LinkError(f"There can be up to {MOST} servers, each with its own name.")
    rows = []
    for link in links:
        row = {"name": link.name, "title": link.title, "command": list(link.command), "url": link.url, "token": link.token,
               "words": list(link.words), "reads": list(link.reads), "on": link.on}
        if link.ask:                                        # only when set: an older version refuses a word it does not know
            row["ask"] = True
        checked(row)
        rows.append({key: value for key, value in row.items() if value not in ("", [])})
    at.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=at.parent, prefix=".mcp-links-")          # made for its owner only
    try:
        with os.fdopen(fd, "w") as file:
            json.dump({"version": 1, "servers": rows}, file, indent=1)
            file.flush()
            os.fsync(fd)
        os.replace(temporary, at)
    except BaseException:
        os.unlink(temporary)
        raise


def active(at=None):
    """The links in use. A list with a fault in it gives none."""
    return tuple(link for link in load(at)[0] if link.on)


def find(name, at=None):
    return next((link for link in active(at) if link.name == name), None)


def changed(name, at=None, **fields):
    links, why = load(at)
    if why:
        raise LinkError(why)
    save(tuple(replace(link, **fields) if link.name == name else link for link in links), at)


def switched(name, on, at=None):
    changed(name, at, on=on)


def added(link, at=None):
    links, why = load(at)
    if why:
        raise LinkError(why)
    save((*links, link), at)


def removed(name, at=None):
    links, why = load(at)
    if why:
        raise LinkError(why)
    save(tuple(link for link in links if link.name != name), at)


def from_form(name, target, token=""):
    """A Link from what was typed: a web address, or a command as it would be typed in a terminal."""
    name, target = name.strip(), target.strip()
    row = {"name": re.sub(r"[^a-z0-9]", "", name.lower()), "title": name}
    if re.match(r"[a-z]+://", target, re.I):
        return checked(dict(row, url=target, token=token.strip()))
    try:
        command = shlex.split(target)
    except ValueError:
        raise LinkError("That command has a quote that is not closed.") from None
    return checked(dict(row, command=command))


def meant(question, links):
    """Whether the question is about one of these servers, going by its name and its words."""
    said = f" {re.sub(r'[^a-z0-9]+', ' ', str(question).lower())} "
    return any(f" {re.sub(r'[^a-z0-9]+', ' ', word.lower()).strip()} " in said
               for link in links for word in (link.name, link.title, *link.words) if word)
