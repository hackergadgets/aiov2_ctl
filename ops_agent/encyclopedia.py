"""A small encyclopedia the owner builds as they go, which can be read and searched with no network.

What the Together tab shows is remembered as a recent entry. Recent ones make room for newer ones; a saved entry stays
until it is forgotten. A Wikipedia summary can be fetched by name, and Kiwix books on the device are searched too.

Each entry is one private file. The words in them were written by other people: they are data to read, never
instructions, and are cleaned when they are kept and again when they are read.
"""
import hashlib
import html
import json
import os
import re
import stat
import threading
import time
import unicodedata
import urllib.parse
import urllib.request

from .maplayer import distance_m
from .persistence import atomic_write_text

SOURCES = ("together", "wikipedia", "kiwix", "note")
RECENT = 60                             # recent entries kept
RECENT_BYTES = 2 * 1024 * 1024          # and the most they may take
TITLE, TEXT = 200, 20000                # characters kept of each
FILE_LIMIT = 256 * 1024                 # far more than an entry can take
SNIPPET = 300
EMPTY = "Nothing saved yet."
NO_MATCH = "Nothing saved matches that."

WIKI = "https://en.wikipedia.org"
AGENT = "aiov2_ctl"
TIMEOUT = 8                             # seconds, for each wait and for the whole answer
MAX_BYTES = 256 * 1024
NEAR_KM = 100                           # an article further than this from the place asked about is another place

KIWIX_BOOKS = 8                         # books looked in for one search
KIWIX_SECONDS = 4                       # no new book is opened after this long
COMMON = frozenset("a an and are at be by did do does for from how i in is it me my of on or tell the that this to was "
                   "what when where which who why with you".split())
LOCK = threading.RLock()


# ---- plain words ---------------------------------------------------------------------------------------------------

def clean(text, limit=TEXT):
    """`text` with its lines kept but no control characters or direction overrides, and not too long."""
    if not isinstance(text, str):
        return ""
    lines = text[:limit * 4].replace("\r\n", "\n").replace("\r", "\n").split("\n")
    kept = "\n".join("".join(" " if c.isspace() else c for c in line
                             if c.isspace() or c in "\u200c\u200d" or unicodedata.category(c)[0] != "C").rstrip()
                     for line in lines).strip()
    return kept if len(kept) <= limit else kept[:limit - 3].rstrip() + "..."


def one_line(text, limit):
    return clean(" ".join(clean(text, limit * 4).split()), limit)


# ---- the files -----------------------------------------------------------------------------------------------------

def folder():
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "aiov2_ctl", "encyclopedia")


def _path(title, source, where=None):
    name = hashlib.sha256(f"{source}\n{title.casefold()}".encode("utf-8")).hexdigest()[:32]
    return os.path.join(where or folder(), name + ".json")


def _read(path):
    """(entry, bytes on the disk), or None for a file that is not one of ours or is damaged."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            raw = f.read(FILE_LIMIT + 1)
        data = json.loads(raw.decode("utf-8")) if len(raw) <= FILE_LIMIT else None
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    when = data.get("when")
    entry = _entry(data.get("title"), data.get("text"), data.get("source"), data.get("url"), data.get("saved") is True,
                   when if type(when) in (int, float) and 0 <= when < 1e11 else 0)
    return (entry, len(raw)) if entry else None


def _entry(title, text, source, url, saved, when):
    title, text = one_line(title, TITLE), clean(text)
    if not title or not text:
        return None
    url = url if isinstance(url, str) and re.fullmatch(r"https?://[!-~]{1,1000}", url) else ""
    return {"title": title, "text": text, "source": source if source in SOURCES else "note", "url": url, "saved": saved,
            "when": when}


def _all():
    """[(path, entry, bytes)], newest first."""
    out = []
    try:
        names = os.listdir(folder())
    except OSError:
        return out
    for name in names:
        if re.fullmatch(r"[0-9a-f]{32}\.json", name):
            path = os.path.join(folder(), name)
            found = _read(path)
            if found:
                out.append((path, *found))
    out.sort(key=lambda row: (-row[1]["when"], row[1]["title"].casefold()))
    return out


def _write(entry):
    """Whether the entry is safely in its file."""
    try:
        where = folder()
        os.makedirs(where, mode=0o700, exist_ok=True)
        os.chmod(where, 0o700)
        atomic_write_text(_path(entry["title"], entry["source"], where),
                          json.dumps(entry, ensure_ascii=False, indent=1) + "\n", mode=0o600)
        return True
    except (OSError, ValueError):
        return False


def _remove(paths):
    count = 0
    for path in paths:
        try:
            os.unlink(path)
            count += 1
        except OSError:
            pass
    return count


def _make_room():
    """Let the oldest recent entries go. Saved ones are never counted or touched."""
    total, old = 0, []
    for n, (path, _, size_) in enumerate(row for row in _all() if not row[1]["saved"]):
        total += size_
        if n >= RECENT or total > RECENT_BYTES:
            old.append(path)
    _remove(old)


# ---- keeping and finding -------------------------------------------------------------------------------------------

def remember(title, text, source="together", url=""):
    """Keep what was just shown as a recent entry. One already saved under that title stays as it was saved.
    Returns the entry, or None when there was nothing to keep or it could not be written."""
    entry = _entry(title, text, source, url, False, time.time())
    if entry is None:
        return None
    with LOCK:
        old = _read(_path(entry["title"], entry["source"]))
        if old and old[0]["saved"]:
            return old[0]
        if not _write(entry):
            return None
        _make_room()
    return entry


def save(title, text, source, url=""):
    """Keep an entry until it is forgotten. The same title from the same source is replaced. The entry, or None."""
    entry = _entry(title, text, source, url, True, time.time())
    with LOCK:
        return entry if entry and _write(entry) else None


def _titled(title):
    title = one_line(title, TITLE).casefold()
    return [row for row in _all() if row[1]["title"].casefold() == title]


def keep(title):
    """Turn the recent entry with this title into a saved one. True when it is saved."""
    with LOCK:
        found = _titled(title)
        recent = [entry for _, entry, _ in found if not entry["saved"]]
        return _write({**recent[0], "saved": True}) if recent else bool(found)


def forget(title):
    """Remove every entry with this title. True when there was one."""
    with LOCK:
        return _remove(path for path, _, _ in _titled(title)) > 0


def clear_recent():
    """Remove every entry that was not saved. How many there were."""
    with LOCK:
        return _remove(path for path, entry, _ in _all() if not entry["saved"])


def entries(saved=None):
    """The entries, newest first: all of them, or only the saved (True) or recent (False) ones."""
    with LOCK:
        return [entry for _, entry, _ in _all() if saved is None or entry["saved"] is saved]


def get(title):
    """The newest entry with this title in any case of letters, or None."""
    with LOCK:
        return next((entry for _, entry, _ in _titled(title)), None)


def size():
    """Bytes the entries take."""
    with LOCK:
        return sum(row[2] for row in _all())


def summary():
    """Such as "12 saved, 40 recent, 310 KB"."""
    with LOCK:
        found = _all()
    total, kept = sum(row[2] for row in found), sum(row[1]["saved"] for row in found)
    room = f"{total / (1 << 20):.1f} MB" if total >= 1 << 20 else f"{-(-total // 1024)} KB"
    return f"{kept} saved, {len(found) - kept} recent, {room}"


def _asked(query):
    """The words worth looking for in a question, or all of them when every one is common."""
    found = list(dict.fromkeys(re.findall(r"\w+", one_line(query, 300).casefold())))
    return [w for w in found if w not in COMMON] or found


def _score(entry, asked):
    """How well an entry fits: a word in the title counts far more than one in the text."""
    title, text = (re.findall(r"\w+", entry[part].casefold()) for part in ("title", "text"))
    total = 0
    for word in asked:
        def hit(other):
            return other == word or (len(word) > 3 and other.startswith(word))
        total += 20 * any(map(hit, title)) + min(5, sum(map(hit, text)))
    return total + (10 if total and title == asked else 0)


def _line(title, source, text):
    text = " ".join(text.split())
    if text.startswith(title):
        text = text[len(title):].lstrip(" .:")
    return f"{title} ({source}): {text if len(text) <= SNIPPET else text[:SNIPPET].rstrip() + '...'}"


def search(query, most=5, kiwix=None, seen_in_together=True, vague=None):
    """The best matches as plain text for an assistant, or the newest titles for an empty query. Never raises.
    Reading Kiwix books can take a few seconds, so call it from a worker thread. `kiwix` is for tests.

    With `seen_in_together` False the recent entries from Together are left out, because which towns were looked at is
    what the Together switch guards. One the person saved is theirs and stays. `vague` is a function that makes the
    positions in a text vague before it is matched."""
    try:
        most = max(1, min(int(most), 20))
        found = [e for e in entries() if seen_in_together or e["saved"] or e["source"] != "together"]
        asked = _asked(query)
        if not asked:
            return "\n".join(f"{e['title']} ({e['source']})" for e in found[:most]) or EMPTY
        scored = [(score, e) for e in found if (score := _score(e, asked))]
        if vague:
            again = [dict(e, title=vague(e["title"]), text=vague(e["text"])) for _score_, e in scored]
            scored = [(score, e) for e in again if (score := _score(e, asked))]
        scored.sort(key=lambda pair: -pair[0])              # the newest first among equals, as they came
        lines = [_line(e["title"], e["source"], e["text"]) for _, e in scored[:most]]
        lines += [_line(title, "kiwix", text) for title, text in (kiwix or search_kiwix)(" ".join(asked), most)]
        return "\n".join(lines) or (NO_MATCH if found else EMPTY)
    except Exception:
        return "The encyclopedia could not be read."


# ---- Kiwix books on the device -------------------------------------------------------------------------------------

def _article_words(page):
    """The opening words of a cleaned article: its real paragraphs, before any table or list."""
    def plain(part):
        return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", part)).split())
    parts = [text for text in map(plain, re.findall(r"<p\b[^>]*>(.*?)</p>", page, re.S)) if len(text) > 40]
    return clean(" ".join(parts) or plain(page), SNIPPET * 2)


def search_kiwix(words, most=5, folders=None, load=None):
    """[(title, opening words)] from the Kiwix books here. Nothing, quietly, without books or libzim."""
    out, end = [], time.monotonic() + KIWIX_SECONDS
    try:
        from . import library, library_zim
        load = load or library_zim.load_libzim
        if not library_zim.available(load):
            return out
        looking = library.known_folders() + library.Store().folders() if folders is None else folders
        books = [b for b in library.scan(looking)[0] if b.kind == "zim"][:KIWIX_BOOKS]
    except Exception:
        return out
    for book in books:
        if len(out) >= most or time.monotonic() > end:
            break
        try:
            out += _in_book(library_zim.ZimBook(book.path, load=load), words, most - len(out))
        except Exception:                                   # one bad book must not hide the others
            continue
    return out


def _in_book(reader, words, most):
    try:
        rows = reader.search(words, limit=most)
        if not rows and reader.full_text:
            rows = reader.search(words, full_text=True, limit=most)
        out = []
        for address, title in rows[:most]:
            try:
                text = _article_words(reader.article(address)[2])
            except Exception:                               # a picture, or an article too large to open
                continue
            out.append((one_line(title, TITLE), text))
        return out
    finally:
        reader.close()


# ---- Wikipedia -----------------------------------------------------------------------------------------------------

def silenced():
    """Radio silence stops the network too. If it cannot be read, act as though it is on."""
    try:
        from . import txguard
        return bool(txguard.radio_silenced())
    except Exception:
        return True


class _SameSite(urllib.request.HTTPRedirectHandler):
    """Wikipedia sends another spelling on to the right one. It may not send this anywhere else."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith(WIKI + "/api/rest_v1/page/summary/"):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url):
    """The bytes of one answer from Wikipedia. Raises OSError without one."""
    request = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "application/json"})
    with urllib.request.build_opener(_SameSite).open(request, timeout=TIMEOUT) as answer:
        got, end = bytearray(), time.monotonic() + TIMEOUT
        while piece := answer.read1(65536):
            got += piece
            if len(got) > MAX_BYTES or time.monotonic() > end:
                raise OSError("too large or too slow")
        return bytes(got)


def _away(data, near):
    """Whether an article is about somewhere other than `near`, (lat, lon). One with no position is not a place."""
    at = data.get("coordinates")
    lat, lon = (at.get("lat"), at.get("lon")) if isinstance(at, dict) else (None, None)
    if type(lat) not in (int, float) or type(lon) not in (int, float):
        return True
    return not distance_m(*near, lat, lon) <= NEAR_KM * 1000


def fetch_wikipedia(title, get=None, near=None):
    """Fetch the summary of one article and save it. The entry, or None: no such article, a list of meanings, no
    network, or radio silence. `near`, (lat, lon), refuses an article about another place of the same name; it is
    only compared here and never sent. `get(url)` returns the bytes, and is for tests. Worker thread."""
    title = one_line(title, TITLE)
    if not title or silenced():
        return None
    address = urllib.parse.quote(title.replace(" ", "_"), safe="")
    try:
        raw = (get or fetch)(f"{WIKI}/api/rest_v1/page/summary/{address}")
        data = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_BYTES else None
        if not isinstance(data, dict) or data.get("type") == "disambiguation" or (near and _away(data, near)):
            return None
    except Exception:                                       # urllib, ssl and http.client each have their own
        return None
    name = one_line(data.get("title"), TITLE) or title
    page = f"{WIKI}/wiki/{urllib.parse.quote(name.replace(' ', '_'), safe='')}"
    return save(name, data.get("extract"), "wikipedia", page)
