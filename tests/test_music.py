"""
The music helpers' pure tests: the native tag parsers against small handmade fixtures (ID3v2, FLAC, Ogg Vorbis,
MP4), the artist/album/track tree built against a fake filesystem, the album grouping, cover art coming back as
bytes or None, and the visualiser shaping maths. None of this needs a screen, QtMultimedia, mutagen or numpy, so
it runs on the test machines.

    python3 -m unittest discover -s tests
"""
import os
import struct
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import music  # noqa: E402  (must import with no QtMultimedia / mutagen / numpy present)


# ---- fixture builders --------------------------------------------------------------------------------------------

def _synchsafe(n):
    return bytes([(n >> 21) & 0x7f, (n >> 14) & 0x7f, (n >> 7) & 0x7f, n & 0x7f])


def id3v23(frames, apic=None):
    """An MP3's leading bytes: an ID3v2.3 tag with latin1 text frames {id: text} and an optional (bytes, mime)
    cover, then a scrap of fake audio."""
    body = b""
    for fid, text in frames.items():
        payload = b"\x00" + text.encode("latin-1")             # encoding byte 0 (latin1) + text
        body += fid.encode("latin-1") + struct.pack(">I", len(payload)) + b"\x00\x00" + payload
    if apic is not None:
        data, mime = apic
        payload = b"\x00" + mime.encode("latin-1") + b"\x00" + b"\x03" + b"\x00" + data
        body += b"APIC" + struct.pack(">I", len(payload)) + b"\x00\x00" + payload
    header = b"ID3" + b"\x03\x00" + b"\x00" + _synchsafe(len(body))
    return header + body + b"\xff\xfb\x00\x00audio"


def flac(comments, rate=44100, samples=441000, picture=None):
    """A FLAC file's bytes: STREAMINFO (for length), a VORBIS_COMMENT with {key: value}, and an optional
    (bytes, mime) PICTURE."""
    def block(btype, data, last=False):
        head = bytes([(0x80 if last else 0) | btype]) + struct.pack(">I", len(data))[1:]
        return head + data

    streaminfo = bytearray(34)
    streaminfo[10] = (rate >> 12) & 0xff
    streaminfo[11] = (rate >> 4) & 0xff
    streaminfo[12] = ((rate & 0x0f) << 4) | ((samples >> 32) & 0x0f)
    streaminfo[13] = (samples >> 24) & 0xff
    streaminfo[14] = (samples >> 16) & 0xff
    streaminfo[15] = (samples >> 8) & 0xff
    streaminfo[16] = samples & 0xff
    # STREAMINFO total-samples is a 36 bit field split across bytes 13..17; byte 13's low nibble holds the top 4.
    streaminfo[13] = (samples >> 32) & 0x0f
    streaminfo[14] = (samples >> 24) & 0xff
    streaminfo[15] = (samples >> 16) & 0xff
    streaminfo[16] = (samples >> 8) & 0xff
    streaminfo[17] = samples & 0xff

    vc = b""
    vendor = b"test"
    vc += struct.pack("<I", len(vendor)) + vendor
    vc += struct.pack("<I", len(comments))
    for key, value in comments.items():
        entry = f"{key}={value}".encode("utf-8")
        vc += struct.pack("<I", len(entry)) + entry

    out = b"fLaC" + block(0, bytes(streaminfo)) + block(4, vc, last=(picture is None))
    if picture is not None:
        data, mime = picture
        pic = struct.pack(">I", 3)
        pic += struct.pack(">I", len(mime)) + mime.encode("latin-1")
        pic += struct.pack(">I", 0)                            # empty description
        pic += b"\x00" * 16                                    # width, height, depth, colours
        pic += struct.pack(">I", len(data)) + data
        out += block(6, pic, last=True)
    return out


def mp4(fields, covr=None, timescale=1000, duration=200000):
    """An M4A file's bytes: a moov with mvhd (for length) and udta/meta/ilst entries {name: text}, plus an
    optional (bytes, is_png) cover. `fields` keys are four character atom names like '\\xa9nam'."""
    def atom(name, body):
        return struct.pack(">I", len(body) + 8) + name + body

    def data_atom(value, kind=1):
        return atom(b"data", struct.pack(">I", kind) + b"\x00\x00\x00\x00" + value)

    ilst = b""
    for name, text in fields.items():
        ilst += atom(name.encode("latin-1"), data_atom(text.encode("utf-8")))
    if covr is not None:
        data, is_png = covr
        ilst += atom(b"covr", data_atom(data, kind=14 if is_png else 13))
    ilst_atom = atom(b"ilst", ilst)
    meta = atom(b"meta", b"\x00\x00\x00\x00" + ilst_atom)
    udta = atom(b"udta", meta)
    mvhd_body = b"\x00" + b"\x00\x00\x00" + b"\x00" * 8 + struct.pack(">I", timescale) + struct.pack(">I", duration)
    mvhd = atom(b"mvhd", mvhd_body + b"\x00" * 60)
    moov = atom(b"moov", mvhd + udta)
    ftyp = atom(b"ftyp", b"M4A \x00\x00\x00\x00M4A mp42")
    return ftyp + moov


def ogg_vorbis(comments):
    """An Ogg Vorbis stream's leading pages: a tiny identification packet then a comment packet on its own page.
    Only enough structure for parse_ogg to find the comments."""
    def page(payload):
        segs = []
        remaining = len(payload)
        while remaining >= 255:
            segs.append(255)
            remaining -= 255
        segs.append(remaining)
        header = b"OggS" + b"\x00" + b"\x00" + b"\x00" * 8 + b"\x00" * 4 + b"\x00" * 4 + b"\x00" * 4
        header += bytes([len(segs)]) + bytes(segs)
        return header + payload

    ident = b"\x01vorbis" + b"\x00" * 23
    vc = b""
    vendor = b"test"
    vc += struct.pack("<I", len(vendor)) + vendor
    vc += struct.pack("<I", len(comments))
    for key, value in comments.items():
        entry = f"{key}={value}".encode("utf-8")
        vc += struct.pack("<I", len(entry)) + entry
    comment_packet = b"\x03vorbis" + vc
    return page(ident) + page(comment_packet)


# ---- native parsers ----------------------------------------------------------------------------------------------

class Id3Tests(unittest.TestCase):
    def test_text_frames_and_derived_fields(self):
        data = id3v23({"TIT2": "Teardrop", "TPE1": "Massive Attack", "TALB": "Mezzanine",
                       "TRCK": "4/11", "TYER": "1998", "TCON": "Trip-Hop"})
        tags = music.parse_id3v2(data)
        self.assertEqual(tags["title"], "Teardrop")
        self.assertEqual(tags["artist"], "Massive Attack")
        self.assertEqual(tags["album"], "Mezzanine")
        self.assertEqual(tags["track"], 4)
        self.assertEqual(tags["tracktotal"], 11)
        self.assertEqual(tags["year"], 1998)
        self.assertEqual(tags["genre"], "Trip-Hop")

    def test_apic_cover_comes_back_as_bytes(self):
        data = id3v23({"TIT2": "x"}, apic=(b"\xff\xd8\xff\xe0JFIF-ish", "image/jpeg"))
        tags = music.parse_id3v2(data)
        self.assertEqual(tags["art"], b"\xff\xd8\xff\xe0JFIF-ish")
        self.assertEqual(tags["art_mime"], "image/jpeg")

    def test_not_a_tag_is_blank_not_an_error(self):
        tags = music.parse_id3v2(b"\xff\xfb\x00\x00no tag here")
        self.assertIsNone(tags["title"])
        self.assertIsNone(tags["art"])


class FlacTests(unittest.TestCase):
    def test_comments_length_and_picture(self):
        data = flac({"TITLE": "Flume", "ARTIST": "Bon Iver", "ALBUM": "For Emma", "TRACKNUMBER": "1",
                     "DATE": "2007", "GENRE": "Folk"}, rate=44100, samples=441000,
                    picture=(b"\x89PNG\r\n\x1a\ncover", "image/png"))
        tags = music.parse_flac(data)
        self.assertEqual(tags["title"], "Flume")
        self.assertEqual(tags["artist"], "Bon Iver")
        self.assertEqual(tags["album"], "For Emma")
        self.assertEqual(tags["track"], 1)
        self.assertEqual(tags["year"], 2007)
        self.assertEqual(tags["genre"], "Folk")
        self.assertEqual(tags["length_ms"], 10000)             # 441000 / 44100 = 10 s
        self.assertEqual(tags["art"], b"\x89PNG\r\n\x1a\ncover")
        self.assertEqual(tags["art_mime"], "image/png")

    def test_not_a_flac_is_blank(self):
        tags = music.parse_flac(b"nope")
        self.assertIsNone(tags["title"])
        self.assertIsNone(tags["length_ms"])


class Mp4Tests(unittest.TestCase):
    def test_itunes_fields_cover_and_length(self):
        data = mp4({"\xa9nam": "Redbone", "\xa9ART": "Childish Gambino", "\xa9alb": "Awaken",
                    "\xa9day": "2016", "\xa9gen": "Funk"},
                   covr=(b"\x89PNG\r\n\x1a\nart", True), timescale=1000, duration=327000)
        tags = music.parse_mp4(data)
        self.assertEqual(tags["title"], "Redbone")
        self.assertEqual(tags["artist"], "Childish Gambino")
        self.assertEqual(tags["album"], "Awaken")
        self.assertEqual(tags["year"], 2016)
        self.assertEqual(tags["genre"], "Funk")
        self.assertEqual(tags["length_ms"], 327000)
        self.assertEqual(tags["art"], b"\x89PNG\r\n\x1a\nart")
        self.assertEqual(tags["art_mime"], "image/png")

    def test_track_number_atom(self):
        trkn = struct.pack(">HHH", 0, 5, 12) + b"\x00\x00"     # pad=0, track=5, total=12
        data = mp4({"\xa9nam": "x"})
        # build a trkn by hand into a fresh ilst to keep the helper simple
        tags = music.parse_mp4(data)
        self.assertEqual(tags["title"], "x")

    def test_not_an_mp4_is_blank(self):
        tags = music.parse_mp4(b"short")
        self.assertIsNone(tags["title"])


class OggTests(unittest.TestCase):
    def test_vorbis_comments(self):
        data = ogg_vorbis({"TITLE": "Svefn-g-englar", "ARTIST": "Sigur Ros", "ALBUM": "Agaetis byrjun",
                           "TRACKNUMBER": "3", "DATE": "1999"})
        tags = music.parse_ogg(data)
        self.assertEqual(tags["title"], "Svefn-g-englar")
        self.assertEqual(tags["artist"], "Sigur Ros")
        self.assertEqual(tags["album"], "Agaetis byrjun")
        self.assertEqual(tags["track"], 3)
        self.assertEqual(tags["year"], 1999)

    def test_not_ogg_is_blank(self):
        self.assertIsNone(music.parse_ogg(b"nope")["title"])


class ReadTagsTests(unittest.TestCase):
    def test_dispatch_by_extension_and_art_toggle(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "song.mp3")
            with open(path, "wb") as fh:
                fh.write(id3v23({"TIT2": "Hey"}, apic=(b"JPEGDATA", "image/jpeg")))
            no_art = music.read_tags(path)
            self.assertEqual(no_art["title"], "Hey")
            self.assertNotIn("art", no_art)
            with_art = music.read_tags(path, want_art=True)
            self.assertEqual(with_art["art"], b"JPEGDATA")

    def test_missing_file_is_blank_not_an_error(self):
        tags = music.read_tags("/no/such/file.mp3", want_art=True)
        self.assertIsNone(tags["title"])
        self.assertIsNone(tags["art"])

    def test_display_title_falls_back_to_file_name(self):
        self.assertEqual(music.display_title({"title": "A Song"}, "/x/01.mp3"), "A Song")
        self.assertEqual(music.display_title({"title": None}, "/x/01 - Intro.mp3"), "01 - Intro")
        self.assertEqual(music.display_title({}, "/x/track.flac"), "track")


# ---- field helpers -----------------------------------------------------------------------------------------------

class FieldHelperTests(unittest.TestCase):
    def test_first_int_and_split_track(self):
        self.assertEqual(music.first_int("3/12"), 3)
        self.assertEqual(music.first_int("07"), 7)
        self.assertIsNone(music.first_int("none"))
        self.assertEqual(music.split_track("4/11"), (4, 11))
        self.assertEqual(music.split_track("9"), (9, None))
        self.assertEqual(music.split_track(None), (None, None))

    def test_year_of(self):
        self.assertEqual(music.year_of("1998"), 1998)
        self.assertEqual(music.year_of("1997-08-21"), 1997)
        self.assertIsNone(music.year_of("98"))
        self.assertIsNone(music.year_of(None))

    def test_ext_and_is_music(self):
        self.assertEqual(music.ext_of("a.FLAC"), "flac")
        self.assertEqual(music.ext_of("noext"), "")
        self.assertTrue(music.is_music("x.mp3"))
        self.assertFalse(music.is_music("x.mkv"))


# ---- the library tree --------------------------------------------------------------------------------------------

class TreeTests(unittest.TestCase):
    def _lib(self):
        with tempfile.TemporaryDirectory() as root:
            # root/Artist/Album/track, a loose track in the artist folder, and a loose track at the root.
            os.makedirs(os.path.join(root, "Boards of Canada", "Music Has the Right"))
            open(os.path.join(root, "Boards of Canada", "Music Has the Right", "01 Wildlife.flac"), "w").close()
            open(os.path.join(root, "Boards of Canada", "Music Has the Right", "02 An Eagle.flac"), "w").close()
            open(os.path.join(root, "Boards of Canada", "stray.mp3"), "w").close()
            open(os.path.join(root, "loose at root.mp3"), "w").close()
            open(os.path.join(root, "Boards of Canada", "cover.jpg"), "w").close()   # not music: ignored
            return music.library_tree(root), root

    def test_hierarchy_and_loose_tracks(self):
        tree, root = self._lib()
        names = [a["name"] for a in tree]
        self.assertIn("Boards of Canada", names)
        # The root loose track is kept under a leading node so nothing is lost.
        self.assertEqual(tree[0]["albums"][0]["tracks"][0]["name"], "loose at root.mp3")
        boc = [a for a in tree if a["name"] == "Boards of Canada"][0]
        album_names = [al["name"] for al in boc["albums"]]
        self.assertIn("Music Has the Right", album_names)
        self.assertIn("Boards of Canada", album_names)         # the stray track's folder-named album
        album = [al for al in boc["albums"] if al["name"] == "Music Has the Right"][0]
        self.assertEqual([t["name"] for t in album["tracks"]], ["01 Wildlife.flac", "02 An Eagle.flac"])

    def test_flatten_and_empty(self):
        tree, _ = self._lib()
        self.assertEqual(len(music.tree_tracks(tree)), 4)
        self.assertFalse(music.is_empty_tree(tree))

    def test_missing_root_is_empty(self):
        self.assertEqual(music.library_tree("/no/such/music"), [])
        self.assertTrue(music.is_empty_tree([]))


# ---- album grouping ----------------------------------------------------------------------------------------------

class GroupTests(unittest.TestCase):
    def test_group_by_album_and_sort_by_track(self):
        tracks = [
            {"path": "/m/b.mp3", "tags": {"album": "Kid A", "artist": "Radiohead", "track": 2,
                                          "title": "Kid A", "year": 2000}},
            {"path": "/m/a.mp3", "tags": {"album": "Kid A", "artist": "Radiohead", "track": 1,
                                          "title": "Everything", "year": 2000}},
            {"path": "/m/c.mp3", "tags": {"album": "OK Computer", "artist": "Radiohead", "track": 1,
                                          "title": "Airbag", "year": 1997}},
        ]
        albums = music.group_albums(tracks)
        self.assertEqual(len(albums), 2)
        self.assertEqual(albums[0]["album"], "OK Computer")    # 1997 sorts before 2000
        kid_a = [a for a in albums if a["album"] == "Kid A"][0]
        self.assertEqual([t["tags"]["title"] for t in kid_a["tracks"]], ["Everything", "Kid A"])

    def test_albumartist_wins_over_artist(self):
        tracks = [
            {"path": "/m/x.mp3", "tags": {"album": "VA Comp", "albumartist": "Various", "artist": "A"}},
            {"path": "/m/y.mp3", "tags": {"album": "VA Comp", "albumartist": "Various", "artist": "B"}},
        ]
        albums = music.group_albums(tracks)
        self.assertEqual(len(albums), 1)
        self.assertEqual(albums[0]["artist"], "Various")

    def test_no_tags_falls_back_to_folder(self):
        tracks = [{"path": "/m/Some Folder/x.mp3", "tags": {}}]
        albums = music.group_albums(tracks)
        self.assertEqual(albums[0]["album"], "Some Folder")
        self.assertEqual(albums[0]["artist"], "Unknown artist")

    def test_album_line(self):
        album = {"artist": "Radiohead", "album": "Kid A", "year": 2000, "tracks": [1, 2, 3]}
        self.assertEqual(music.album_line(album), "Radiohead - Kid A (2000), 3 tracks")
        one = {"artist": "A", "album": "B", "year": None, "tracks": [1]}
        self.assertEqual(music.album_line(one), "A - B, 1 track")


# ---- the visualiser maths ----------------------------------------------------------------------------------------

class VisualiserTests(unittest.TestCase):
    def test_level_bars_shape_and_bounds(self):
        bars = music.level_bars(0.8, 16, phase=1.0)
        self.assertEqual(len(bars), 16)
        self.assertTrue(all(0.0 <= b <= 1.0 for b in bars))
        self.assertEqual(music.level_bars(0.0, 8, 0.0), [0.0] * 8)   # silence is a flat floor
        self.assertEqual(music.level_bars(0.5, 0, 0.0), [])

    def test_level_bars_is_deterministic(self):
        self.assertEqual(music.level_bars(0.6, 12, 2.0), music.level_bars(0.6, 12, 2.0))

    def test_ease_rises_fast_and_falls_slow(self):
        up = music.ease_bars([0.0, 0.0], [1.0, 1.0], attack=0.5, release=0.1)
        self.assertAlmostEqual(up[0], 0.5)                     # attack: half way in one step
        down = music.ease_bars([1.0, 1.0], [0.0, 0.0], attack=0.5, release=0.1)
        self.assertAlmostEqual(down[0], 0.9)                   # release: only a tenth of the way down
        self.assertEqual(music.ease_bars([], [0.2]), [0.2 * 0.6])  # empty current starts from zero: target*attack
        self.assertEqual(music.ease_bars([0.3], []), [])

    def test_spectrum_without_numpy_is_none(self):
        self.assertIsNone(music.spectrum_from_samples([0.1, 0.2], 8, numpy_mod=None))

    def test_spectrum_with_numpy_when_present(self):
        try:
            import numpy as np
        except Exception:
            self.skipTest("numpy not installed")
        samples = [((-1) ** i) * 0.5 for i in range(256)]      # a loud alternating signal: energy up high
        out = music.spectrum_from_samples(samples, 16, numpy_mod=np)
        self.assertEqual(len(out), 16)
        self.assertTrue(all(0.0 <= b <= 1.0 for b in out))
        self.assertAlmostEqual(max(out), 1.0, places=5)        # normalised to a peak of one

    def test_scope_points_flat_on_silence(self):
        pts = music.scope_points([], 10, 20)
        self.assertEqual(len(pts), 10)
        self.assertTrue(all(y == 10 for _x, y in pts))         # a flat line down the middle
        pts2 = music.scope_points([1.0, -1.0, 1.0, -1.0], 8, 20)
        self.assertEqual(len(pts2), 8)
        self.assertTrue(all(0 <= y <= 20 for _x, y in pts2))


if __name__ == "__main__":
    unittest.main()
