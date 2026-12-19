# SPDX-License-Identifier: MIT
# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
# Names data: bluetooth-numbers 1.1.2, MIT, copyright (c) 2022 Koen Vervloesem (see data/THIRD_PARTY.md).
"""Bluetooth SIG company-ID and service UUID names from the bundled data/radar-names.json, read lazily once.

Our own short display names (the overrides argument, normally aiov2_ctl's BT_COMPANIES and BT_SERVICES) win over
the full SIG tables, which then fill in everything else."""
import json
import os
import re
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
NAMES = os.path.join(HERE, "data", "radar-names.json")
SUFFIX = {"inc", "inc.", "ltd", "ltd.", "co", "co.", "corp", "corp.", "corporation", "gmbh", "ab", "ag", "llc",
          "limited", "electronics", "technologies", "technology", "innovations", "group", "company", "oy", "sa",
          "s.a.", "bv", "b.v.", "a/s", "d.o.o.", "plc", "pty", "kg", "srl", "s.r.l.", "international", "holdings",
          "co.,", "ltd.,", "asa", "as", "nv", "spa", "s.p.a.", "kk"}
_LOCK = threading.Lock()
_cache = {}


def load(path=NAMES):
    """{'co': {'004C': ...}, 'svc': {'180F': ...}, 'svc128': {...}, 'about': str}; empty tables on error."""
    with _LOCK:
        if path not in _cache:
            try:
                with open(path, encoding="utf-8") as f:
                    d = json.load(f)
                if not isinstance(d, dict):
                    d = {}
            except (OSError, ValueError):
                d = {}
            out = {"about": str(d.get("about", ""))}
            for k in ("co", "svc", "svc128"):
                v = d.get(k)
                out[k] = {str(a).upper(): str(b) for a, b in v.items()} if isinstance(v, dict) else {}
            _cache[path] = out
        return _cache[path]


def company(cid, overrides=None, path=NAMES, tables=None):
    """A company name for a 16-bit company ID, or 'company 0x004c'. `tables` supplies an already loaded
    name table (as load() returns) so a caller with one in hand need not read from disk again."""
    if overrides and cid in overrides:
        return overrides[cid]
    co = (tables if tables is not None else load(path)).get("co", {})
    return co.get("%04X" % cid) or "company 0x%04x" % cid


def short_company(cid, overrides=None, path=NAMES, tables=None):
    """The company name without legal suffixes, at most 18 characters, or ''."""
    if overrides and cid in overrides:
        return overrides[cid]
    n = (tables if tables is not None else load(path)).get("co", {}).get("%04X" % cid)
    if not n:
        return ""
    words = n.split(" (")[0].replace(",", " ").split()
    while len(words) > 1 and words[-1].lower() in SUFFIX:
        words.pop()
    return " ".join(words)[:18]


def service(uuid, overrides=None, path=NAMES, tables=None):
    """A name for a 16-bit service number or a 128-bit UUID string, falling back to its hex."""
    t = tables if tables is not None else load(path)
    if isinstance(uuid, str):
        u = uuid.strip().upper()
        m = re.fullmatch(r"0000([0-9A-F]{4})-0000-1000-8000-00805F9B34FB", u)
        if not m:
            return t.get("svc128", {}).get(u) or u.lower()
        uuid = int(m.group(1), 16)
    if overrides and uuid in overrides:
        return overrides[uuid]
    n = t.get("svc", {}).get("%04X" % uuid)
    if n:
        return n
    return ("member service 0x%04x" if uuid >= 0xFC00 else "0x%04x") % uuid


def counts(path=NAMES):
    d = load(path)
    return {"companies": len(d["co"]), "services": len(d["svc"]), "services128": len(d["svc128"])}


def clear_cache():
    with _LOCK:
        _cache.clear()
