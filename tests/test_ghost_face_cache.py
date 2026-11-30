"""The Ghost tab caches each instrument's fixed face artwork by size, layout and theme, draws the moving marks
over it, and on a hover change repaints only the two tiles that gained and lost the cursor. The cache key and
its pruning are plain; build()'s wiring is read from source (it is Qt, drawn on no screen here)."""
import inspect
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops_gui import ghost, ghost_draw as gd, pixel  # noqa: E402


def a_theme(**over):
    c = gd.colours(pixel.PALETTES["dark"], False)
    c.update(over)
    return c


class ThemeTokenTests(unittest.TestCase):
    def test_the_same_theme_gives_the_same_token(self):
        self.assertEqual(gd.theme_token(a_theme()), gd.theme_token(a_theme()))

    def test_contrast_feature_colour_and_mode_each_change_the_token(self):
        base = gd.theme_token(gd.colours(pixel.PALETTES["dark"], False))
        light = gd.theme_token(gd.colours(pixel.PALETTES["light"], False))
        hard = gd.theme_token(gd.colours(pixel.CONTRAST_PALETTES["dark"], True))
        feature = gd.theme_token(gd.colours(dict(pixel.PALETTES["dark"], accent="#3366ff"), False))
        self.assertEqual(len({base, light, hard, feature}), 4, "each is its own cached face")

    def test_the_token_is_hashable(self):
        self.assertIsInstance(hash(gd.theme_token(a_theme())), int)


class FaceCacheKeyTests(unittest.TestCase):
    def test_the_same_face_shares_a_key(self):
        tok = gd.theme_token(a_theme())
        self.assertEqual(gd.face_cache_key("radar", 200, 180, False, tok),
                         gd.face_cache_key("radar", 200.0, 180.0, False, tok))

    def test_kind_size_small_and_theme_each_give_their_own_key(self):
        tok, tok2 = gd.theme_token(a_theme()), gd.theme_token(a_theme(well="#010203"))
        base = gd.face_cache_key("radar", 200, 180, False, tok)
        others = [gd.face_cache_key("wobble", 200, 180, False, tok),
                  gd.face_cache_key("radar", 201, 180, False, tok),
                  gd.face_cache_key("radar", 200, 181, False, tok),
                  gd.face_cache_key("radar", 200, 180, True, tok),
                  gd.face_cache_key("radar", 200, 180, False, tok2)]
        for other in others:
            self.assertNotEqual(base, other)

    def test_the_key_is_hashable_so_it_files_a_picture(self):
        store = {gd.face_cache_key("radar", 200, 180, False, gd.theme_token(a_theme())): "pic"}
        self.assertEqual(len(store), 1)


class PruneCacheTests(unittest.TestCase):
    def test_it_keeps_the_most_recent_and_drops_the_oldest(self):
        cache = {i: i for i in range(gd.FACE_CACHE_MOST + 8)}      # inserted oldest-first
        gd.prune_cache(cache)
        self.assertEqual(len(cache), gd.FACE_CACHE_MOST)
        self.assertNotIn(0, cache, "the oldest went first")
        self.assertIn(gd.FACE_CACHE_MOST + 7, cache, "the newest stayed")

    def test_a_small_cache_is_left_alone(self):
        cache = {1: 1, 2: 2}
        gd.prune_cache(cache)
        self.assertEqual(cache, {1: 1, 2: 2})


class BuildWiringTests(unittest.TestCase):
    def setUp(self):
        self.src = inspect.getsource(ghost.build)

    def test_the_fixed_faces_are_cached_and_the_marks_drawn_over_them(self):
        self.assertIn('st["face_cache"]', self.src)
        self.assertIn("def face_static", self.src)
        self.assertIn("gd.face_cache_key(", self.src)
        self.assertIn("gd.theme_token(", self.src)
        self.assertIn("gd.prune_cache(", self.src)
        self.assertIn('face_static("radar"', self.src)
        self.assertIn('face_static("wobble"', self.src)
        self.assertIn('statics = {"radar": radar_static, "wobble": wobble_static}', self.src)

    def test_a_hover_change_repaints_only_the_two_tiles(self):
        self.assertIn("def repaint_tile", self.src)
        self.assertIn("self.repaint_tile(was)", self.src)
        self.assertIn("self.repaint_tile(where)", self.src)

    def test_the_paint_skips_tiles_outside_the_region_asked_for(self):
        self.assertIn("if not QRect(*rect).intersects(ur):", self.src)


if __name__ == "__main__":
    unittest.main()
