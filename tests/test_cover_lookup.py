"""Check what is disclosed and which releases may supply a local track's cover."""
import json
import unittest
from ops_gui import cover_lookup as covers


class CoverTests(unittest.TestCase):
    def test_off_or_incomplete_tags_make_no_request(self):
        self.assertIsNone(covers.album_key({"title": "private filename", "artist": "A"}))
        self.assertIsNone(covers.front_cover(("artist", "album"), lambda: False, self.fail))

    def test_exact_album_and_artist_required(self):
        key = ("Artist", "Album")
        rows = [{"id": "12345678-1234-1234-1234-123456789012", "title": "Album",
                 "artist-credit": [{"name": "Another Artist"}]}]
        requested = []
        def fetch(url, limit):
            requested.append(url)
            return json.dumps({"releases": rows}).encode() if len(requested) == 1 else b"picture"
        self.assertIsNone(covers.front_cover(key, lambda: True, fetch))
        self.assertEqual(len(requested), 1)
        requested.clear()
        rows[0]["artist-credit"] = [{"name": "ARTIST"}]
        self.assertEqual(covers.front_cover(key, lambda: True, fetch), b"picture")
        self.assertTrue(requested[1].endswith("/front-250"))

    def test_disabling_after_search_prevents_cover_request(self):
        checks = iter((True, False))
        rows = [{"id": "12345678-1234-1234-1234-123456789012", "title": "B", "artist-credit": [{"name":"A"}]}]
        self.assertIsNone(covers.front_cover(("A", "B"), lambda: next(checks),
                                             lambda url, limit: json.dumps({"releases": rows}).encode()))
