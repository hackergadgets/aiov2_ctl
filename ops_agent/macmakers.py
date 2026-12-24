# SPDX-License-Identifier: MIT
# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Who made a network card, from the whole IEEE block rather than only the 24-bit OUI.

The bundled data/macmakers.tsv.gz holds the IEEE Registration Authority's public registers (MA-L, MA-M, MA-S and
IAB, standards-oui.ieee.org; rebuild with data/build_macmakers.py). An address is matched most specific first:
9 hex digits (36-bit), then 7 (28-bit), then 6 (24-bit). A 24-bit block the IEEE has split into smaller ones is
registered to "IEEE Registration Authority"; that is not the maker, so it answers ''. When the bundled list is
missing, unreadable or has no match the system's 24-bit list (ieee-data oui.txt or oui.csv, else nmap's) is used instead.
Everything is read lazily, once, and cached."""
import csv
import gzip
import os
import re
import threading
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
MAKERS = os.path.join(HERE, "data", "macmakers.tsv.gz")
SYSTEM_FILES = ("/usr/share/ieee-data/oui.txt", "/usr/share/ieee-data/oui.csv",
                "/usr/share/nmap/nmap-mac-prefixes")
SPLIT = "IEEE Registration Authority"
_LOCK = threading.Lock()
_cache = {}


def _hex(mac):
    if not isinstance(mac, str):
        return ""
    value = mac.strip().upper()
    if not re.fullmatch(r"(?:[0-9A-F]{2}[:-]){5}[0-9A-F]{2}|(?:[0-9A-F]{4}\.){2}[0-9A-F]{4}|[0-9A-F]{12}", value):
        return ""
    h = re.sub(r"[:.-]", "", value)
    # Multicast, locally assigned and unspecified addresses do not identify a maker.
    return "" if int(h[:2], 16) & 3 or h == "000000000000" else h


def load(path=MAKERS):
    """{6: {...}, 7: {...}, 9: {...}, 'info': [header lines]}; empty tables when the file is missing."""
    with _LOCK:
        if path in _cache:
            return _cache[path]
        mk, info, again = {6: {}, 7: {}, 9: {}}, [], False
        try:
            with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("#"):
                        info.append(line[1:].strip())
                        continue
                    p, _, n = line.rstrip("\n").partition("\t")
                    p = p.strip().upper()
                    if len(p) in mk and n and re.fullmatch(r"[0-9A-F]+", p):
                        mk[len(p)].setdefault(p, n.strip())
        except (OSError, EOFError, ValueError, zlib.error) as exc:
            mk, info = {6: {}, 7: {}, 9: {}}, []
            # A file that could not be opened just now is tried again next time. One that is missing or damaged is not.
            again = isinstance(exc, OSError) and not isinstance(exc, (FileNotFoundError, gzip.BadGzipFile))
        mk["info"] = info
        if not again:
            _cache[path] = mk
        return mk


def load_system(paths=SYSTEM_FILES):
    """The system's 24-bit list as {'AABBCC': name}, from the first file that gives a full list."""
    key = ("system",) + tuple(paths)
    with _LOCK:
        if key in _cache:
            return _cache[key]
        table = {}
        for p in paths:
            try:
                with open(p, encoding="utf-8", errors="replace", newline="") as f:
                    if os.fspath(p).lower().endswith(".csv"):
                        for row in csv.reader(f):
                            if len(row) >= 3 and re.fullmatch(r"[0-9A-Fa-f]{6}", row[1]):
                                table.setdefault(row[1].upper(), row[2].strip())
                    else:
                        for line in f:
                            m = re.match(r"^([0-9A-F]{2})-([0-9A-F]{2})-([0-9A-F]{2})\s+\(hex\)\s+(.+)$", line)
                            if m:
                                table.setdefault("".join(m.groups()[:3]), m.group(4).strip())
                                continue
                            k, _, v = line.partition(" ")
                            if len(k) == 6 and re.fullmatch(r"[0-9A-Fa-f]{6}", k):
                                table.setdefault(k.upper(), v.strip())
            except (OSError, csv.Error):
                continue
            if len(table) > 1000:
                break
        _cache[key] = table
        return table


def lookup(mac, path=MAKERS, system=SYSTEM_FILES):
    """The registered maker of an address, or ''. Locally administered (randomised) addresses answer ''."""
    h = _hex(mac)
    if not h:
        return ""
    mk = load(path)
    for n in (9, 7, 6):
        name = mk[n].get(h[:n])
        if name:
            return "" if name == SPLIT else name
    name = load_system(system).get(h[:6], "")
    return "" if name == SPLIT else name


def block(mac, path=MAKERS):
    """(prefix, size in bits) of the block that matched, or ('', 0)."""
    h = _hex(mac)
    mk = load(path)
    for n, bits in ((9, 36), (7, 28), (6, 24)):
        if len(h) >= n and mk[n].get(h[:n]) and mk[n][h[:n]] != SPLIT:
            return h[:n], bits
    return "", 0


def date(path=MAKERS):
    """The bundled list's date ('2026-11-18'), or '' when it is missing; for doctor."""
    m = re.search(r"(\d{4}-\d\d-\d\d)", " ".join(load(path)["info"][:1]))
    return m.group(1) if m else ""


def summary(path=MAKERS):
    """One line for doctor: date and block counts, or a note that the list is missing."""
    mk = load(path)
    if not any(mk[n] for n in (6, 7, 9)):
        return "IEEE maker list missing, using the system 24-bit list"
    return "IEEE maker list %s: %d MA-L, %d MA-M, %d MA-S/IAB blocks" % (
        date(path) or "undated", len(mk[6]), len(mk[7]), len(mk[9]))


def clear_cache():
    with _LOCK:
        _cache.clear()
