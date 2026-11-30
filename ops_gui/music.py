"""
The music side of the Media tab: reading tags and cover art, building the artist/album/track tree the way the
music sits on disk, grouping tracks into albums, and the maths behind the pixel visualiser.

Everything in this module is pure and has no Qt or third-party import at module level, so it loads and its helpers
run on a machine with neither QtMultimedia, mutagen nor numpy present (the test runners, CI). The optional readers
are pulled in lazily and guarded:

- Tags are read with python3-mutagen when it is installed, since it is exact and handles the awkward files. When it
  is not there we fall back to the small native parsers below, which understand the common ID3v2, FLAC, Ogg Vorbis
  and MP4 frames well enough for a title, artist, album, track number, year, genre, length and the embedded cover.
- The visualiser prefers a real spectrum from the audio buffer (QAudioBufferOutput and a numpy FFT) where the Qt
  build offers it, and otherwise falls back to an honest level and position driven animation. The build() code in
  media.py chooses; the shaping maths here is the same either way and is tested headless.

The native parsers take raw bytes and return a plain dict, so they can be tested against small handmade fixtures
with nothing installed at all.
"""
import os
import struct

# The audio formats we read tags for. Video keeps the plain file list and player in media.py.
MUSIC_EXTS = ("mp3", "flac", "ogg", "oga", "m4a", "mp4", "aac")

# The tag fields we care about, in the order an album panel shows them. 'length_ms' is the track length in
# milliseconds (None when we could not work it out cheaply; the player fills it in on play).
TAG_FIELDS = ("title", "artist", "albumartist", "album", "track", "tracktotal", "year", "genre", "length_ms")


def _blank_tags():
    return {field: None for field in TAG_FIELDS}


# ---- small helpers (pure) ----------------------------------------------------------------------------------------

def ext_of(name):
    """A file's extension, lower case, without the dot; '' when it has none."""
    _, _, ext = (name or "").rpartition(".")
    return ext.lower() if _ else ""


def is_music(name):
    """True when a file's name ends in an audio format we read tags for."""
    return ext_of(name) in MUSIC_EXTS


def first_int(value):
    """The leading integer in a string like '3/12' or '03', or None when there is none. Tags keep track and year
    in all sorts of shapes, so we read only the number at the front."""
    if value is None:
        return None
    s = str(value).strip()
    digits = ""
    for ch in s:
        if ch.isdigit():
            digits += ch
        else:
            break
    return int(digits) if digits else None


def split_track(value):
    """A track tag as (number, total), each an int or None, from '3/12', '3' or 3."""
    if value is None:
        return (None, None)
    s = str(value).strip()
    num, _, total = s.partition("/")
    return (first_int(num), first_int(total))


def year_of(value):
    """A four digit year out of a date tag like '1997', '1997-08-21' or '1997/08', or None."""
    if value is None:
        return None
    digits = ""
    for ch in str(value).strip():
        if ch.isdigit():
            digits += ch
            if len(digits) == 4:
                return int(digits)
        elif digits:
            break
    return int(digits) if len(digits) == 4 else None


def display_title(tags, path):
    """The track title to show: the tag when there is one, else the file name without its extension."""
    title = (tags or {}).get("title")
    if title:
        return title
    base = os.path.basename(path or "")
    stem, _, _ = base.rpartition(".")
    return stem or base


# ---- native ID3v2 (MP3) ------------------------------------------------------------------------------------------

_ID3_TEXT = {"TIT2": "title", "TPE1": "artist", "TPE2": "albumartist", "TALB": "album", "TRCK": "track",
             "TCON": "genre", "TYER": "year", "TDRC": "year", "TDAT": None}
# 2.2 used three letter frame ids; map the few we want.
_ID3_TEXT_V2 = {"TT2": "title", "TP1": "artist", "TP2": "albumartist", "TAL": "album", "TRK": "track",
                "TCO": "genre", "TYE": "year"}


def _synchsafe(b):
    """A 28 bit synchsafe integer (four bytes, seven bits each), used by the ID3v2 tag size and v2.4 frame sizes."""
    return (b[0] << 21) | (b[1] << 14) | (b[2] << 7) | b[3]


def _decode_text(data):
    """An ID3 text value: the first byte is the encoding. 0 latin1, 1 UTF-16 with BOM, 2 UTF-16BE, 3 UTF-8. We
    stop at the first null so a frame with several values gives the first, which is what a flat panel wants."""
    if not data:
        return None
    enc, body = data[0], data[1:]
    try:
        if enc == 0:
            text = body.decode("latin-1")
        elif enc == 1:
            text = body.decode("utf-16")
        elif enc == 2:
            text = body.decode("utf-16-be")
        else:
            text = body.decode("utf-8", "replace")
    except (UnicodeDecodeError, LookupError):
        text = body.decode("latin-1", "replace")
    return text.split("\x00", 1)[0].strip() or None


def _apic(data):
    """The (bytes, mime) of an ID3v2.3/2.4 APIC frame, or None. Layout: encoding byte, mime (latin1, null
    terminated), picture type byte, description (encoding, null terminated), then the image bytes."""
    if len(data) < 4:
        return None
    enc = data[0]
    rest = data[1:]
    mime_end = rest.find(b"\x00")
    if mime_end < 0:
        return None
    mime = rest[:mime_end].decode("latin-1", "replace") or "image/"
    rest = rest[mime_end + 1:]
    if not rest:
        return None
    rest = rest[1:]                                             # the picture type byte
    # Skip the description, which is null terminated in the frame's text encoding (one byte, or two for UTF-16).
    if enc in (1, 2):
        i = 0
        while i + 1 < len(rest):
            if rest[i] == 0 and rest[i + 1] == 0:
                rest = rest[i + 2:]
                break
            i += 2
        else:
            return None
    else:
        end = rest.find(b"\x00")
        if end < 0:
            return None
        rest = rest[end + 1:]
    if not rest:
        return None
    if "/" not in mime and mime.lower() in ("jpg", "jpeg", "png"):
        mime = "image/" + ("jpeg" if mime.lower() in ("jpg", "jpeg") else "png")
    return (rest, mime)


def parse_id3v2(data):
    """Read an ID3v2 tag from the front of an MP3's bytes into a tag dict (plus 'art'/'art_mime'). Understands
    v2.2, v2.3 and v2.4 text frames and the APIC cover. A file with no tag, or a tag we cannot follow, gives the
    blank dict rather than an error."""
    tags = _blank_tags()
    tags["art"] = None
    tags["art_mime"] = None
    if len(data) < 10 or data[:3] != b"ID3":
        return tags
    major = data[3]
    size = _synchsafe(data[6:10])
    body = data[10:10 + size]
    pos = 0
    if major <= 2:                                             # v2.2: three byte ids, three byte sizes, no flags
        while pos + 6 <= len(body):
            fid = body[pos:pos + 3].decode("latin-1", "replace")
            fsize = (body[pos + 3] << 16) | (body[pos + 4] << 8) | body[pos + 5]
            pos += 6
            frame = body[pos:pos + fsize]
            pos += fsize
            if not fid.strip("\x00") or fsize <= 0:
                break
            if fid == "PIC":
                got = _apic(frame)
                if got:
                    tags["art"], tags["art_mime"] = got
            elif fid in _ID3_TEXT_V2:
                _store_id3(tags, _ID3_TEXT_V2[fid], _decode_text(frame))
        _finish_id3(tags)
        return tags
    while pos + 10 <= len(body):                               # v2.3 / v2.4
        fid = body[pos:pos + 4].decode("latin-1", "replace")
        raw = body[pos + 4:pos + 8]
        fsize = _synchsafe(raw) if major >= 4 else struct.unpack(">I", raw)[0]
        pos += 10                                              # id (4) + size (4) + flags (2)
        frame = body[pos:pos + fsize]
        pos += fsize
        if not fid.strip("\x00") or fsize <= 0:
            break
        if fid == "APIC":
            got = _apic(frame)
            if got:
                tags["art"], tags["art_mime"] = got
        elif fid in _ID3_TEXT and _ID3_TEXT[fid]:
            _store_id3(tags, _ID3_TEXT[fid], _decode_text(frame))
    _finish_id3(tags)
    return tags


def _store_id3(tags, field, value):
    if value is None:
        return
    if field == "year":
        tags["year"] = year_of(value)
    elif field == "track":
        tags["track"], tags["tracktotal"] = split_track(value)
    else:
        tags[field] = value


def _finish_id3(tags):
    pass


# ---- native FLAC -------------------------------------------------------------------------------------------------

def _vorbis_comments(block):
    """Parse a Vorbis comment block body (vendor string then count then KEY=value entries) into a case folded
    dict. Used by both FLAC and Ogg Vorbis."""
    out = {}
    try:
        pos = 0
        (vlen,) = struct.unpack("<I", block[pos:pos + 4]); pos += 4
        pos += vlen                                            # skip the vendor string
        (count,) = struct.unpack("<I", block[pos:pos + 4]); pos += 4
        for _ in range(count):
            (clen,) = struct.unpack("<I", block[pos:pos + 4]); pos += 4
            entry = block[pos:pos + clen].decode("utf-8", "replace"); pos += clen
            key, _, value = entry.partition("=")
            if _:
                out.setdefault(key.strip().lower(), value.strip())
    except (struct.error, IndexError):
        pass
    return out


def _vorbis_into(tags, comments):
    mapping = {"title": "title", "artist": "artist", "albumartist": "albumartist", "album": "album",
               "genre": "genre"}
    for key, field in mapping.items():
        if comments.get(key):
            tags[field] = comments[key]
    if comments.get("tracknumber"):
        tags["track"], total = split_track(comments["tracknumber"])
        tags["tracktotal"] = total or tags["tracktotal"]
    if comments.get("tracktotal"):
        tags["tracktotal"] = first_int(comments["tracktotal"])
    if comments.get("date") or comments.get("year"):
        tags["year"] = year_of(comments.get("date") or comments.get("year"))


def parse_flac(data):
    """Read a FLAC file's STREAMINFO (for length), Vorbis comments and the first embedded PICTURE into a tag
    dict. Not a FLAC stream, or a run we cannot follow, gives the blank dict."""
    tags = _blank_tags()
    tags["art"] = None
    tags["art_mime"] = None
    if len(data) < 8 or data[:4] != b"fLaC":
        return tags
    pos = 4
    while pos + 4 <= len(data):
        header = data[pos]
        last = header & 0x80
        btype = header & 0x7f
        length = (data[pos + 1] << 16) | (data[pos + 2] << 8) | data[pos + 3]
        pos += 4
        block = data[pos:pos + length]
        pos += length
        if btype == 0 and len(block) >= 18:                    # STREAMINFO
            rate = (block[10] << 12) | (block[11] << 4) | (block[12] >> 4)
            total = ((block[13] & 0x0f) << 32) | (block[14] << 24) | (block[15] << 16) | \
                    (block[16] << 8) | block[17]
            if rate:
                tags["length_ms"] = int(total * 1000 / rate)
        elif btype == 4:                                       # VORBIS_COMMENT
            _vorbis_into(tags, _vorbis_comments(block))
        elif btype == 6 and tags["art"] is None:               # PICTURE
            got = _flac_picture(block)
            if got:
                tags["art"], tags["art_mime"] = got
        if last:
            break
    return tags


def _flac_picture(block):
    """The (bytes, mime) of a FLAC METADATA_BLOCK_PICTURE: type (4), mime length (4) + mime, description length
    (4) + description, four 4 byte fields (width, height, depth, colours), then data length (4) + data."""
    try:
        pos = 4
        (mlen,) = struct.unpack(">I", block[pos:pos + 4]); pos += 4
        mime = block[pos:pos + mlen].decode("latin-1", "replace"); pos += mlen
        (dlen,) = struct.unpack(">I", block[pos:pos + 4]); pos += 4
        pos += dlen
        pos += 16                                              # width, height, depth, colours
        (plen,) = struct.unpack(">I", block[pos:pos + 4]); pos += 4
        picture = block[pos:pos + plen]
        return (picture, mime or "image/") if picture else None
    except (struct.error, IndexError):
        return None


# ---- native Ogg Vorbis -------------------------------------------------------------------------------------------

def _ogg_packets(data):
    """Rebuild the logical packets from Ogg pages. Each page is 'OggS', a header with a segment table, then the
    segments; a packet spans segments until one shorter than 255 ends it. We only need the first couple of
    packets (identification then comment), so this is light."""
    packets = []
    current = bytearray()
    pos = 0
    n = len(data)
    while pos + 27 <= n and data[pos:pos + 4] == b"OggS":
        nsegs = data[pos + 26]
        seg_table = data[pos + 27:pos + 27 + nsegs]
        body = pos + 27 + nsegs
        for seg in seg_table:
            current += data[body:body + seg]
            body += seg
            if seg < 255:
                packets.append(bytes(current))
                current = bytearray()
                if len(packets) >= 2:
                    return packets
        pos = body
    if current:
        packets.append(bytes(current))
    return packets


def parse_ogg(data):
    """Read Ogg Vorbis comments (title, artist and the rest) from the comment header packet. Length is not worked
    out natively (it needs the last page's granule position and the sample rate); the player fills it in on play.
    Not an Ogg stream gives the blank dict."""
    tags = _blank_tags()
    tags["art"] = None
    tags["art_mime"] = None
    if len(data) < 4 or data[:4] != b"OggS":
        return tags
    for packet in _ogg_packets(data):
        if packet[:7] == b"\x03vorbis":
            _vorbis_into(tags, _vorbis_comments(packet[7:]))
            break
        if packet[:8] == b"OpusTags":
            _vorbis_into(tags, _vorbis_comments(packet[8:]))
            break
    return tags


# ---- native MP4 / M4A --------------------------------------------------------------------------------------------

_MP4_TEXT = {b"\xa9nam": "title", b"\xa9ART": "artist", b"aART": "albumartist", b"\xa9alb": "album",
             b"\xa9day": "year", b"\xa9gen": "genre", b"gnre": "genre"}


def _mp4_atoms(data, start, end):
    """Yield (name, body_start, body_end) for the atoms directly between start and end. Each atom is a 4 byte big
    endian size then a 4 byte name then its body."""
    pos = start
    while pos + 8 <= end:
        size = struct.unpack(">I", data[pos:pos + 4])[0]
        name = data[pos + 4:pos + 8]
        if size == 0:
            body_end = end
        elif size == 1:                                        # 64 bit size follows the name
            if pos + 16 > end:
                break
            size = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
            yield (name, pos + 16, min(pos + size, end))
            pos += size
            continue
        else:
            body_end = min(pos + size, end)
        if size < 8:
            break
        yield (name, pos + 8, body_end)
        pos = body_end if size else end


def _mp4_find(data, path, start, end):
    """Walk a path of atom names (e.g. [b'moov', b'udta', b'meta', b'ilst']) and return (start, end) of the last
    one's body, or None. 'meta' carries a four byte version/flags before its children, which we step over."""
    s, e = start, end
    for i, want in enumerate(path):
        found = None
        for name, bs, be in _mp4_atoms(data, s, e):
            if name == want:
                found = (bs, be)
                break
        if found is None:
            return None
        s, e = found
        if want == b"meta":
            s += 4
    return (s, e)


def parse_mp4(data):
    """Read an MP4/M4A file's iTunes style metadata (title, artist, album, year, genre, track and the 'covr'
    cover) and its length from mvhd. A file we cannot follow gives the blank dict."""
    tags = _blank_tags()
    tags["art"] = None
    tags["art_mime"] = None
    n = len(data)
    if n < 8:
        return tags
    mvhd = _mp4_find(data, [b"moov", b"mvhd"], 0, n)
    if mvhd:
        s, e = mvhd
        try:
            version = data[s]
            if version == 1 and s + 28 <= e:
                timescale = struct.unpack(">I", data[s + 20:s + 24])[0]
                duration = struct.unpack(">Q", data[s + 24:s + 32])[0]
            elif s + 20 <= e:
                timescale = struct.unpack(">I", data[s + 12:s + 16])[0]
                duration = struct.unpack(">I", data[s + 16:s + 20])[0]
            else:
                timescale = 0; duration = 0
            if timescale:
                tags["length_ms"] = int(duration * 1000 / timescale)
        except (struct.error, IndexError):
            pass
    ilst = _mp4_find(data, [b"moov", b"udta", b"meta", b"ilst"], 0, n)
    if ilst:
        _mp4_ilst(data, ilst[0], ilst[1], tags)
    return tags


def _mp4_ilst(data, start, end, tags):
    """Read the entries of an iTunes 'ilst': each is an atom named for the field, containing a 'data' atom whose
    body is a 8 byte header then the value."""
    for name, bs, be in _mp4_atoms(data, start, end):
        payload = None
        kind = 0
        for dname, ds, de in _mp4_atoms(data, bs, be):
            if dname == b"data" and de - ds >= 8:
                kind = struct.unpack(">I", data[ds:ds + 4])[0] & 0xffffff
                payload = data[ds + 8:de]
                break
        if payload is None:
            continue
        if name == b"covr" and tags["art"] is None:
            mime = "image/png" if payload[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
            tags["art"], tags["art_mime"] = payload, mime
        elif name == b"trkn" and len(payload) >= 6:
            tags["track"] = struct.unpack(">H", payload[2:4])[0] or tags["track"]
            tot = struct.unpack(">H", payload[4:6])[0]
            tags["tracktotal"] = tot or tags["tracktotal"]
        elif name in _MP4_TEXT:
            field = _MP4_TEXT[name]
            if name == b"gnre" and kind == 0 and len(payload) >= 2:
                continue                                       # numeric genre index: skip, it needs a table
            try:
                text = payload.decode("utf-8", "replace").strip()
            except Exception:
                continue
            if not text:
                continue
            if field == "year":
                tags["year"] = year_of(text)
            else:
                tags[field] = text


# ---- the dispatcher ----------------------------------------------------------------------------------------------

def _native_read(path, data):
    ext = ext_of(path)
    if ext == "flac":
        return parse_flac(data)
    if ext in ("ogg", "oga"):
        return parse_ogg(data)
    if ext in ("m4a", "mp4", "aac"):
        return parse_mp4(data)
    return parse_id3v2(data)                                   # mp3 and the default


def read_tags(path, want_art=False, opener=open, reader=None):
    """The tags for one music file as a dict of TAG_FIELDS, with 'art'/'art_mime' when want_art is set (bytes and
    a mime type, or None). Prefers mutagen when it imports; otherwise the native parsers. Never raises: a file
    that cannot be read, or that we cannot follow, comes back as mostly blank with its name usable as a title.

    `reader` is only for tests, to stand in for the whole read with a canned dict."""
    if reader is not None:
        return reader(path, want_art)
    tags = _mutagen_read(path, want_art)
    if tags is not None:
        return tags
    try:
        with opener(path, "rb") as fh:
            data = fh.read()
    except OSError:
        blank = _blank_tags()
        blank["art"] = None
        blank["art_mime"] = None
        return blank
    tags = _native_read(path, data)
    if not want_art:
        tags.pop("art", None)
        tags.pop("art_mime", None)
    return tags


def _mutagen_read(path, want_art):
    """Read with python3-mutagen when it is installed, else None so the caller falls back to the native parsers.
    Kept here so the import is lazy and a missing mutagen is simply a fall back, never a crash."""
    try:
        import mutagen                                         # noqa: F401
        from mutagen import File as MutagenFile
    except Exception:
        return None
    try:
        audio = MutagenFile(path)
    except Exception:
        return None
    if audio is None:
        return None
    tags = _blank_tags()
    tags["art"] = None
    tags["art_mime"] = None
    try:
        info = getattr(audio, "info", None)
        if info is not None and getattr(info, "length", None):
            tags["length_ms"] = int(info.length * 1000)
    except Exception:
        pass
    _mutagen_fields(audio, tags)
    if want_art:
        got = _mutagen_art(audio)
        if got:
            tags["art"], tags["art_mime"] = got
    return tags


def _mutagen_fields(audio, tags):
    """Pull the common fields out of mutagen's Easy-ish mapping, which differs by format, so we try a few keys."""
    def grab(*keys):
        for key in keys:
            try:
                value = audio.get(key)
            except Exception:
                value = None
            if value:
                return value[0] if isinstance(value, (list, tuple)) else value
        return None
    text = {
        "title": grab("title", "TIT2", "\xa9nam"),
        "artist": grab("artist", "TPE1", "\xa9ART"),
        "albumartist": grab("albumartist", "TPE2", "aART"),
        "album": grab("album", "TALB", "\xa9alb"),
        "genre": grab("genre", "TCON", "\xa9gen"),
    }
    for field, value in text.items():
        if value is not None:
            tags[field] = str(value).split("\x00", 1)[0].strip() or None
    track = grab("tracknumber", "TRCK", "trkn")
    if track is not None:
        if isinstance(track, tuple) and track:
            tags["track"] = first_int(track[0])
            tags["tracktotal"] = track[1] if len(track) > 1 and track[1] else None
        else:
            tags["track"], tags["tracktotal"] = split_track(track)
    year = grab("date", "year", "originaldate", "TDRC", "TYER", "\xa9day")
    if year is not None:
        tags["year"] = year_of(str(year))


def _mutagen_art(audio):
    """The first embedded cover mutagen can find, as (bytes, mime), across ID3 APIC, FLAC pictures and MP4 covr."""
    try:
        tags = getattr(audio, "tags", None)
        if tags is not None and hasattr(tags, "getall"):       # ID3
            for frame in tags.getall("APIC"):
                return (bytes(frame.data), getattr(frame, "mime", "image/jpeg") or "image/jpeg")
        pics = getattr(audio, "pictures", None)                # FLAC
        if pics:
            return (bytes(pics[0].data), pics[0].mime or "image/")
        covr = None
        try:
            covr = audio.get("covr")                           # MP4
        except Exception:
            covr = None
        if covr:
            cover = covr[0]
            fmt = getattr(cover, "imageformat", None)
            mime = "image/png" if fmt == 14 else "image/jpeg"
            return (bytes(cover), mime)
    except Exception:
        return None
    return None


# ---- the artist / album / track tree, the way it sits on disk ----------------------------------------------------

def library_tree(root, listdir=os.listdir, isdir=os.path.isdir):
    """Walk a music folder into the hierarchy it sits in on disk and return a list of artist nodes:

        [{"name": artist folder, "path": ..., "albums": [
            {"name": album folder, "path": ..., "tracks": [{"name": file, "path": ...}, ...]}, ...]}, ...]

    The top level folders are artists; a folder inside one is an album; music files are tracks. Music files that
    sit loose (directly in the root, or directly in an artist folder with no album folder) are kept under a plain
    album named for where they are, so nothing is lost. Everything is sorted by name, case insensitively. A
    missing or unreadable folder gives an empty list, never an error, mirroring media.scan_folder."""
    artists = []
    loose_root = _music_files(root, listdir, isdir)
    for artist_name in _subdirs(root, listdir, isdir):
        artist_path = os.path.join(root, artist_name)
        albums = []
        loose = _music_files(artist_path, listdir, isdir)
        if loose:
            albums.append({"name": artist_name, "path": artist_path, "tracks": loose})
        for album_name in _subdirs(artist_path, listdir, isdir):
            album_path = os.path.join(artist_path, album_name)
            tracks = _music_files(album_path, listdir, isdir)
            # One level deeper (disc folders or artist/album/extra): fold their files in so none are lost.
            for sub in _subdirs(album_path, listdir, isdir):
                tracks = tracks + _music_files(os.path.join(album_path, sub), listdir, isdir)
            if tracks:
                albums.append({"name": album_name, "path": album_path, "tracks": tracks})
        if albums:
            artists.append({"name": artist_name, "path": artist_path, "albums": albums})
    if loose_root:
        artists.insert(0, {"name": os.path.basename(root.rstrip("/")) or "Music", "path": root,
                           "albums": [{"name": "(loose tracks)", "path": root, "tracks": loose_root}]})
    return artists


def _subdirs(path, listdir, isdir):
    try:
        names = listdir(path)
    except OSError:
        return []
    out = [n for n in names if not n.startswith(".") and isdir(os.path.join(path, n))]
    out.sort(key=str.lower)
    return out


def _music_files(path, listdir, isdir):
    try:
        names = listdir(path)
    except OSError:
        return []
    out = []
    for name in names:
        if name.startswith("."):
            continue
        full = os.path.join(path, name)
        if is_music(name) and not isdir(full):
            out.append({"name": name, "path": full})
    out.sort(key=lambda e: e["name"].lower())
    return out


def tree_tracks(artists):
    """Every track across the tree in one flat list, top to bottom, for stepping through as a playlist."""
    out = []
    for artist in artists:
        for album in artist["albums"]:
            out.extend(album["tracks"])
    return out


def is_empty_tree(artists):
    return not any(album["tracks"] for artist in artists for album in artist["albums"])


# ---- grouping tracks into albums by their tags -------------------------------------------------------------------

def group_albums(tracks):
    """Group a list of track dicts, each carrying a 'tags' dict and a 'path', into albums by their album artist
    (falling back to artist) and album name. Each album comes back as:

        {"artist": ..., "album": ..., "year": ..., "tracks": [track, ...]}

    with the tracks sorted by track number then title, and the albums sorted by artist then year then album. A
    track with no album tag is grouped under its folder-derived name so it still lands somewhere sensible."""
    buckets = {}
    order = []
    for track in tracks:
        tags = track.get("tags") or {}
        artist = tags.get("albumartist") or tags.get("artist") or "Unknown artist"
        album = tags.get("album") or _album_from_path(track.get("path")) or "Unknown album"
        key = (artist.lower(), album.lower())
        if key not in buckets:
            buckets[key] = {"artist": artist, "album": album, "year": tags.get("year"), "tracks": []}
            order.append(key)
        bucket = buckets[key]
        if bucket["year"] is None and tags.get("year") is not None:
            bucket["year"] = tags.get("year")
        bucket["tracks"].append(track)
    albums = [buckets[key] for key in order]
    for album in albums:
        album["tracks"].sort(key=_track_sort_key)
    albums.sort(key=lambda a: (a["artist"].lower(), a["year"] or 0, a["album"].lower()))
    return albums


def _album_from_path(path):
    """The album name implied by a file's folder, when its tags carry none: the name of the folder it sits in."""
    if not path:
        return None
    folder = os.path.dirname(path)
    return os.path.basename(folder) or None


def _track_sort_key(track):
    tags = track.get("tags") or {}
    num = tags.get("track")
    return (0 if num else 1, num or 0, (tags.get("title") or track.get("name") or "").lower())


def album_line(album):
    """A one line summary of an album for a heading: 'Artist - Album (Year), N tracks'."""
    bits = [album.get("artist") or "Unknown artist", "-", album.get("album") or "Unknown album"]
    head = " ".join(bits[:1]) + " - " + (album.get("album") or "Unknown album")
    if album.get("year"):
        head += f" ({album['year']})"
    count = len(album.get("tracks") or [])
    head += f", {count} track" + ("" if count == 1 else "s")
    return head


# ---- the visualiser maths (pure) ---------------------------------------------------------------------------------
#
# The bars are driven either by a real spectrum (a numpy FFT of the audio buffer, where the Qt build offers one) or,
# honestly, by the playback level and position. Either way the shaping is the same: a value per bar, smoothed so it
# rises fast and falls slowly like a real analyser, and kept in 0..1. All of this is tested headless.

def spectrum_from_samples(samples, bars, numpy_mod):
    """A `bars` long spectrum in 0..1 from mono audio samples in -1..1, using a real FFT. numpy_mod is passed in
    (never imported here) so this stays dependency free at import; media.py hands it numpy when it has it. Returns
    None when there is nothing usable, so the caller can fall back to the level driven bars."""
    if numpy_mod is None or samples is None or bars <= 0:
        return None
    np = numpy_mod
    arr = np.asarray(samples, dtype=np.float32)
    if arr.size < 2:
        return None
    arr = arr - float(arr.mean())
    window = np.hanning(arr.size)
    spectrum = np.abs(np.fft.rfft(arr * window))
    if spectrum.size < 2:
        return None
    spectrum = spectrum[1:]                                    # drop DC
    # Log spaced bins, so the low end is not one fat bar: split the magnitudes into `bars` groups on a log scale.
    n = spectrum.size
    edges = np.unique(np.geomspace(1, n, bars + 1).astype(int))
    out = []
    for i in range(bars):
        lo = edges[min(i, len(edges) - 1)] - 1
        hi = edges[min(i + 1, len(edges) - 1)]
        band = spectrum[lo:max(hi, lo + 1)]
        out.append(float(band.mean()) if band.size else 0.0)
    out = np.asarray(out, dtype=np.float32)
    out = np.log1p(out)
    peak = float(out.max())
    if peak <= 0:
        return [0.0] * bars
    return list(np.clip(out / peak, 0.0, 1.0))


def level_bars(level, bars, phase):
    """An honest stand in spectrum when we cannot read the samples: a bar profile shaped from the playback level
    (0..1) with a gentle tilt (more energy low, less high, like most music) and a slow wobble from `phase` (a
    radians value that the timer advances) so it moves rather than sitting still. Deterministic, so it is tested.
    Returns `bars` values in 0..1."""
    import math
    if bars <= 0:
        return []
    level = max(0.0, min(1.0, float(level)))
    out = []
    for i in range(bars):
        frac = i / max(1, bars - 1)
        tilt = 1.0 - 0.55 * frac                               # high bars a little lower, like a real tilt
        wobble = 0.5 + 0.5 * math.sin(phase * (1.0 + 0.7 * frac) + i * 0.9)
        value = level * tilt * (0.45 + 0.55 * wobble)
        out.append(max(0.0, min(1.0, value)))
    return out


def ease_bars(current, targets, attack=0.6, release=0.18):
    """Move each bar towards its target, rising fast (attack) and falling slowly (release), the way an analyser
    settles. `current` and `targets` are equal length lists in 0..1; returns the new list. A short or missing
    `current` starts from zero, so the first frame still works."""
    if not targets:
        return []
    out = []
    for i, target in enumerate(targets):
        now = current[i] if current and i < len(current) else 0.0
        rate = attack if target > now else release
        value = now + (target - now) * rate
        out.append(max(0.0, min(1.0, value)))
    return out


def scope_points(samples, width, height, numpy_mod=None):
    """A simple oscilloscope polyline: (x, y) points across `width` with y in 0..height, from mono samples in
    -1..1. With no samples it draws a flat line down the middle, honestly showing silence. numpy is used only to
    resample when it is handed in; without it we step through in plain Python."""
    if width <= 1 or height <= 1:
        return []
    mid = height // 2
    if not samples:
        return [(x, mid) for x in range(width)]
    n = len(samples)
    points = []
    for x in range(width):
        idx = int(x * (n - 1) / (width - 1)) if width > 1 else 0
        s = max(-1.0, min(1.0, float(samples[idx])))
        points.append((x, int(mid - s * (mid - 1))))
    return points
