"""Look up a tagged album's front cover when the user opts in."""
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

MAX_BYTES = 1 << 20
AGENT = "uConsole-AIO/2 (https://github.com/hackergadgets/aiov2_ctl)"


def album_key(tags):
    artist = (tags.get("albumartist") or tags.get("artist") or "").strip()
    album = (tags.get("album") or "").strip()
    if artist and album and max(len(artist), len(album)) <= 200:
        return artist, album
    return None


def cache_file(key):
    digest = hashlib.sha256(json.dumps([v.casefold() for v in key]).encode()).hexdigest()
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "aiov2_ctl" / "covers" / digest


def download(url, limit):
    with urlopen(Request(url, headers={"User-Agent": AGENT}), timeout=6) as reply:
        data = reply.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Response too large")
    return data


def front_cover(key, enabled, fetch=download):
    if not enabled():
        return None
    def quote(value):
        return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'
    artist, album = key
    query = f'artist:{quote(artist)} AND release:{quote(album)} AND status:official'
    url = "https://musicbrainz.org/ws/2/release/?" + urlencode({"query": query, "limit": 10, "fmt": "json"})
    for row in json.loads(fetch(url, 256 * 1024)).get("releases", []):
        credited = "".join((c.get("name") or c.get("artist", {}).get("name", "")) + c.get("joinphrase", "")
                           for c in row.get("artist-credit", []))
        if credited.casefold() != artist.casefold() or row.get("title", "").casefold() != album.casefold():
            continue
        mbid = row.get("id", "")
        if re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", mbid) and enabled():
            from urllib.error import HTTPError
            try:
                return fetch(f"https://coverartarchive.org/release/{mbid}/front-250", MAX_BYTES)
            except HTTPError as exc:
                if exc.code != 404:
                    raise
    return None
