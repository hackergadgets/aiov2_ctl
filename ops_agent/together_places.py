"""The nearest town to a position, and a town by name, with no signal (#557).

Two lists, both from GeoNames (geonames.org, CC BY 4.0) as built for to.gether.earth. The cities of 100,000 people
and more ship with the program. The much longer list of towns below that size, which adds to it, does not:
`install_towns` takes a copy that is already on this computer, checks its size and SHA-256, and keeps it in a compact
form in the user's data folder. Nothing here uses the network, and no position is kept.

Both lists are used in the same packed form: a k-d tree over points on a globe, laid out in plain arrays. Working on
the globe itself means the date line and the poles need no special case, and a lookup reads about a hundred places.
"""
import bisect
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import unicodedata
from array import array
from pathlib import Path

from .foxhunt import bearing_deg, distance_m

CITIES_FILE = Path(__file__).resolve().parent / "data" / "places-v1.json"
CREDIT = "Place data from GeoNames (geonames.org), CC BY 4.0"
# The towns file this version was written for. Another file is refused: its shape has not been checked.
TOWNS_NAME = "settlements-v1.json"
TOWNS_SIZE = 12311465
TOWNS_SHA256 = "054c2989237b0bfd708f689bc0998adc69d3abd7f492cc1c03a6ad922990c14d"
TOWNS_FIELDS = ["id", "name", "country", "lat", "lon", "population", "timezone"]
CITIES_FIELDS = ["id", "name", "country", "region", "lat", "lon", "tz"]

MAGIC = b"AIOTOWN1"
HEAD = len(MAGIC) + 32 + 4           # the magic, the SHA-256 of all after it, and the length of the description
MOST_BYTES = 64 * 1024 * 1024
MOST_ROWS = 1_000_000
LEAF = 12                            # places left unsorted at the bottom of the tree
SAME_PLACE_M = 1.0
SEARCH_LEAST = 2                     # letters
# In the lists but not among the countries they name.
MORE_COUNTRIES = {"EH": "Western Sahara", "IL": "Israel", "IO": "British Indian Ocean Territory",
                  "PS": "Occupied Palestinian Territory", "TK": "Tokelau"}         # as Together names them
LETTERS = str.maketrans({"\u00f8": "o", "\u0142": "l", "\u0111": "d", "\u00e6": "ae", "\u0153": "oe", "\u00f0": "d",
                         "\u00fe": "th", "\u0131": "i", "\u0127": "h", "'": "", "\u2019": "", "\u2018": "",
                         "\u02bb": "", "\u02bc": "", "`": ""})


def data_folder():
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"
    return Path(base) / "aiov2_ctl" / "together"


def towns_file(folder=None):
    return Path(folder or data_folder()) / "towns.bin"


def fold(text):
    """A name as it is searched for: no accents, capitals or punctuation."""
    text = unicodedata.normalize("NFKD", str(text)).casefold().translate(LETTERS)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.sub(r"[\W_]+", " ", text).split())


def on_globe(lat, lon):
    p, k = math.radians(lat), math.radians(lon)
    c = math.cos(p)
    return c * math.cos(k), c * math.sin(k), math.sin(p)


def good_position(lat, lon):
    return (all(type(v) in (int, float) and math.isfinite(v) for v in (lat, lon))
            and -90 <= lat <= 90 and -180 <= lon <= 180)


# ---- the packed form ---------------------------------------------------------------------------------------------
def tree_order(points):
    """The order that makes a list of (x, y, z) a balanced k-d tree: the middle of each stretch splits it."""
    axes, order = list(zip(*points)), list(range(len(points)))
    todo = [(0, len(order), 0)]
    while todo:
        lo, hi, axis = todo.pop()
        if hi - lo <= LEAF:
            continue
        order[lo:hi] = sorted(order[lo:hi], key=axes[axis].__getitem__)
        mid, axis = (lo + hi) // 2, (axis + 1) % 3
        todo += [(lo, mid, axis), (mid + 1, hi, axis)]
    return order


def pack(rows, about):
    """The packed bytes for rows of (name, region, country code, lat, lon, rank). A higher rank is listed first."""
    rows = [(n, g, c, round(lat * 1000), round(lon * 1000), rank) for n, g, c, lat, lon, rank in rows]
    order = tree_order([on_globe(r[3] / 1000, r[4] / 1000) for r in rows])
    rows = [rows[i] for i in order]
    codes = sorted({r[2] for r in rows})
    number = {code: i for i, code in enumerate(codes)}
    names, folds, name_at, fold_at = bytearray(), bytearray(), array("I", [0]), array("I")
    for name, region, *_ in rows:
        names += (name + "\t" + region if region else name).encode()
        name_at.append(len(names))
        fold_at.append(len(folds))
        folds += b"\n" + fold(name).encode()
    folds += b"\n"
    parts = [array("i", [r[3] for r in rows]), array("i", [r[4] for r in rows]), array("I", [r[5] for r in rows]),
             name_at, fold_at, array("H", [number[r[2]] for r in rows]), names, folds]
    meta = json.dumps(dict(about, rows=len(rows), codes=codes, names=len(names), folds=len(folds),
                           order=sys.byteorder)).encode()
    body = len(meta).to_bytes(4, "little") + meta + b"".join(bytes(part) for part in parts)
    return MAGIC + hashlib.sha256(body).digest() + body


class Table:
    """One packed list. Raises ValueError when the bytes are damaged."""

    def __init__(self, data):
        view = memoryview(data)
        kept, found = view[len(MAGIC):HEAD - 4], hashlib.sha256(view[HEAD - 4:]).digest()
        if bytes(view[:len(MAGIC)]) != MAGIC or found != kept:
            raise ValueError("The list of places is damaged.")
        at = HEAD + int.from_bytes(view[HEAD - 4:HEAD], "little")
        self.about = json.loads(bytes(view[HEAD:at]))
        if self.about["order"] != sys.byteorder:
            raise ValueError("The list of places was made on another kind of computer.")
        n = self.rows = self.about["rows"]
        parts = []
        for kind, count, width in (("i", n, 4), ("i", n, 4), ("I", n, 4), ("I", n + 1, 4), ("I", n, 4), ("H", n, 2)):
            parts.append(view[at:at + count * width].cast(kind))
            at += count * width
        self.lat, self.lon, self.rank, self.name_at, self.fold_at, self.country = parts
        self.names = view[at:at + self.about["names"]]
        self.folds = bytes(view[at + self.about["names"]:])
        if len(self.folds) != self.about["folds"]:
            raise ValueError("The list of places is damaged.")

    def nearest(self, lat, lon):
        """The number of the nearest row, or None when there are no rows."""
        target = on_globe(lat, lon)
        tx, ty, tz = target
        lats, lons = self.lat, self.lon
        best, found = math.inf, None
        todo = [(0, self.rows, 0, 0.0)]
        while todo:
            lo, hi, axis, gap = todo.pop()
            if gap >= best or lo >= hi:
                continue
            leaf = hi - lo <= LEAF
            mid = (lo + hi) // 2
            for i in range(lo, hi) if leaf else (mid,):
                here = on_globe(lats[i] / 1000, lons[i] / 1000)
                d = (here[0] - tx) ** 2 + (here[1] - ty) ** 2 + (here[2] - tz) ** 2
                if d < best:
                    best, found = d, i
            if not leaf:
                side = target[axis] - here[axis]
                low, high = (lo, mid), (mid + 1, hi)
                near, far = (low, high) if side < 0 else (high, low)
                axis = (axis + 1) % 3
                todo += [(*far, axis, side * side), (*near, axis, gap)]      # the near half is looked at first
        return found

    def find(self, pattern):
        """The numbers of the rows with `pattern` in their folded names, the biggest place first."""
        hits, at = set(), self.folds.find(pattern)
        while at >= 0:
            hits.add(bisect.bisect_right(self.fold_at, at) - 1)
            at = self.folds.find(pattern, at + 1)
        return sorted(hits, key=lambda i: (-self.rank[i], i))

    def row(self, i):
        name, _, region = bytes(self.names[self.name_at[i]:self.name_at[i + 1]]).decode().partition("\t")
        return {"name": name, "region": region, "code": self.about["codes"][self.country[i]],
                "lat": self.lat[i] / 1000, "lon": self.lon[i] / 1000,
                "population": self.rank[i] if self.about["list"] == "towns" else None}


# ---- reading the lists -------------------------------------------------------------------------------------------
def _checked(name, region, code, lat, lon):
    if not (isinstance(name, str) and 0 < len(name) <= 200 and isinstance(region, str) and len(region) <= 200
            and (name + region).isprintable() and isinstance(code, str) and re.fullmatch("[A-Z]{2}", code)
            and good_position(lat, lon)):
        raise ValueError("The list of places has a row that makes no sense.")


def read_cities(path=CITIES_FILE):
    """(table, {country code: name}, credit) from the shipped file. Raises OSError or ValueError."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        if doc["version"] != 1 or doc["fields"] != CITIES_FIELDS or not doc["cities"]:
            raise ValueError("The list of cities is not in the form expected.")
        rows, count = [], len(doc["cities"])
        for i, (_id, name, code, region, lat, lon, _tz) in enumerate(doc["cities"]):
            _checked(name, region or "", code, lat, lon)
            rows.append((name, region or "", code, lat, lon, count - i))     # listed roughly biggest first
        countries = {code: str(row[0]) for code, row in doc["countries"].items()}
        return Table(pack(rows, {"list": "cities"})), dict(MORE_COUNTRIES, **countries), str(doc["attribution"])
    except (KeyError, TypeError, AttributeError, IndexError) as err:
        raise ValueError("The list of cities is damaged.") from err


def _town_rows(text):
    """The rows of the towns file. It is read a square of the map at a time, never all of it as Python objects."""
    head, mark, _ = text.partition('"cells":')
    space = re.compile(r"[ \t\r\n]*")
    if not mark:
        raise ValueError("The towns file is not in the form expected.")
    about = json.loads(head.rstrip().rstrip(",") + "}")
    if about.get("version") != 2 or about.get("fields") != TOWNS_FIELDS:
        raise ValueError("The towns file is not in the form expected.")
    decoder, rows = json.JSONDecoder(), []

    def step(at, allowed):
        at = space.match(text, at).end()
        if text[at:at + 1] not in allowed or at >= len(text):
            raise ValueError("The towns file is damaged.")
        return text[at], space.match(text, at + 1).end()

    _, at = step(len(head) + len(mark), "{")
    while True:
        _key, at = decoder.raw_decode(text, at)
        _, at = step(at, ":")
        cell, at = decoder.raw_decode(text, at)
        if type(cell) is not list or any(type(row) is not list or len(row) != len(TOWNS_FIELDS) for row in cell):
            raise ValueError("The towns file is damaged.")
        for _id, name, code, lat, lon, people, _zone in cell:
            _checked(name, "", code, lat, lon)
            if type(people) is not int or not 0 <= people < 2 ** 32:
                raise ValueError("The towns file has a row that makes no sense.")
            rows.append((name, "", code, lat, lon, people))
        if len(rows) > MOST_ROWS:
            raise ValueError("The towns file has too many places in it.")
        mark, at = step(at, ",}")
        if mark == "}":
            break
    if text[at:].strip() != "}" or not rows:
        raise ValueError("The towns file is damaged.")
    return rows, str(about.get("attribution") or CREDIT)


def convert_towns(source, target, sha256=TOWNS_SHA256, size=TOWNS_SIZE):
    """Check the downloaded towns file and write the packed form to `target`. Slow: see install_towns."""
    source, target = Path(source), Path(target)
    if not source.is_file():
        raise ValueError("The towns file is not there.")
    with source.open("rb") as f:
        raw = f.read(min(size, MOST_BYTES) + 1)
    if len(raw) != size:
        raise ValueError("The towns file is the wrong size. Download it again.")
    if hashlib.sha256(raw).hexdigest() != sha256.lower():
        raise ValueError("The towns file does not match its checksum. Download it again.")
    try:
        rows, credit_text = _town_rows(raw.decode("utf-8"))
    except (TypeError, AttributeError, RecursionError, UnicodeError, json.JSONDecodeError) as err:
        raise ValueError("The towns file is damaged.") from err
    packed = pack(rows, {"list": "towns", "credit": credit_text, "source_sha256": sha256.lower()})
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=target.parent, prefix=".towns-")
    try:
        with os.fdopen(handle, "wb") as f:
            f.write(packed)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, target)
    finally:
        Path(name).unlink(missing_ok=True)
    return target


def install_towns(source, folder=None, sha256=TOWNS_SHA256, size=TOWNS_SIZE):
    """Install the towns from a file already downloaded. Returns the path written; raises ValueError in plain words.

    It takes some seconds, so call it off the UI thread. The work is done by a second Python at a low priority: in
    this one it would hold up the app's drawing, and the memory it needs would stay with the app."""
    target = towns_file(folder)
    try:
        done = subprocess.run([sys.executable, "-m", "ops_agent.together_places", os.path.abspath(source),
                               os.path.abspath(target), sha256, str(size)],
                              cwd=Path(__file__).resolve().parent.parent, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as err:
        raise ValueError("The towns file could not be installed.") from err
    if done.returncode:
        words = done.stderr.strip().splitlines()
        raise ValueError(words[-1] if done.returncode == 2 and words else "The towns file could not be installed.")
    return target


def remove_towns(folder=None):
    """Take the installed towns away. Returns True when there were some."""
    try:
        towns_file(folder).unlink()
        return True
    except FileNotFoundError:
        return False


def credit():
    """The credit to show wherever a place from either list is shown."""
    return CREDIT


class Places:
    """The lists, ready to ask. Call load_in_background() once; until it is done nearest() is None and search() []."""

    def __init__(self, folder=None, cities_file=CITIES_FILE):
        self.folder, self.cities_file = folder, cities_file
        self.cities = self.towns = None
        self.countries = dict(MORE_COUNTRIES)
        self.error = self.towns_error = ""

    @property
    def ready(self):
        return self.cities is not None or self.towns is not None

    def load(self):
        """Read both lists. Never raises: what went wrong is in `error` (cities) and `towns_error`."""
        cities, towns, self.error, self.towns_error = None, None, "", ""
        try:
            cities, self.countries, _ = read_cities(self.cities_file)
        except (OSError, ValueError):
            self.error = "The list of cities could not be read."
        path = towns_file(self.folder)
        try:
            if path.stat().st_size > MOST_BYTES:
                raise ValueError("too big")
            towns = Table(path.read_bytes())
        except FileNotFoundError:
            pass                                          # optional
        except (OSError, ValueError, KeyError, TypeError):
            self.towns_error = "The list of towns is damaged. Install it again."
        self.cities, self.towns = cities, towns
        return self.ready

    def load_in_background(self, done=None):
        """Load on a thread. `done` is called on that thread, so a page should pass a Qt signal's emit."""
        def work():
            self.load()
            if done is not None:
                done()

        thread = threading.Thread(target=work, name="together-places", daemon=True)
        thread.start()
        return thread

    def _result(self, table, i):
        row = table.row(i)
        row["country"] = self.countries.get(row["code"], row["code"])
        row["list"] = table.about["list"]
        return row

    def nearest(self, lat, lon, cities_only=False):
        """The nearest place, as search() gives it, with "distance" in metres and "bearing" in degrees from true
        north (None when we are standing on it). None when nothing is loaded or the position is not usable."""
        if not good_position(lat, lon):
            return None
        found = []
        for table in (self.cities, None if cities_only else self.towns):
            i = table.nearest(lat, lon) if table is not None else None
            if i is not None:
                row = self._result(table, i)
                row["distance"] = distance_m(lat, lon, row["lat"], row["lon"])
                found.append(row)
        if not found:
            return None
        row = min(found, key=lambda place: place["distance"])
        row["bearing"] = bearing_deg(lat, lon, row["lat"], row["lon"]) if row["distance"] >= SAME_PLACE_M else None
        return row

    def search(self, text, limit=20):
        """Places by name, best first: dicts with name, region, code, country, lat, lon, population and list.
        Accents and capitals do not matter. The region is only known for cities and the population for towns."""
        words, out, seen = fold(text), [], set()
        if len(words) < SEARCH_LEAST:
            return []
        words = words.encode()
        # The whole name first, then names that start with it, then names with a later word that does. In each, the
        # cities come before the towns, as they are all bigger.
        for pattern in (b"\n" + words + b"\n", b"\n" + words, b" " + words):
            for table in (self.cities, self.towns):
                for i in table.find(pattern) if table is not None and len(out) < limit else ():
                    if len(out) < limit and (id(table), i) not in seen:
                        seen.add((id(table), i))
                        out.append(self._result(table, i))
        return out


def main(argv):
    """The child process of install_towns."""
    try:
        os.nice(10)
    except (AttributeError, OSError):
        pass
    source, target, sha256, size = argv
    try:
        convert_towns(source, target, sha256, int(size))
    except ValueError as err:
        print(err, file=sys.stderr)
        return 2
    except OSError:
        print("The towns file could not be read, or there is no room for it.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
