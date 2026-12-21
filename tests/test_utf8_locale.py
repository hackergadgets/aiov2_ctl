"""
Tests for the UTF-8 locale check that runs before Qt starts. A system set up with LANG such as "en_GB", with no
UTF-8, can make a Qt window fail to start. The check takes its environment and setlocale, so nothing here
changes the locale of the test run.
"""
import inspect
import locale
import unittest

import aiov2_ctl as a


class Locales:
    """A stand-in for locale.setlocale that knows only the locales it is given."""

    def __init__(self, *known):
        self.known, self.asked = set(known), []

    def __call__(self, category, name):
        self.asked.append(name)
        if category != locale.LC_CTYPE or name not in self.known:
            raise locale.Error("unsupported locale setting")
        return name


class Utf8LocaleTests(unittest.TestCase):
    def test_a_utf8_locale_is_applied_as_it_is(self):
        for key, value in (("LANG", "en_GB.UTF-8"), ("LC_ALL", "de_DE.utf8"), ("LC_CTYPE", "C.UTF-8")):
            env, setlocale = {key: value}, Locales("")
            self.assertTrue(a.ensure_utf8_locale(env, setlocale))
            self.assertEqual(env, {key: value})
            self.assertEqual(setlocale.asked, [""])

    def test_a_plain_language_gets_its_own_utf8_form_first(self):
        env, setlocale = {"LANG": "en_GB"}, Locales("en_GB.UTF-8", "C.UTF-8")
        self.assertTrue(a.ensure_utf8_locale(env, setlocale))
        self.assertEqual(env, {"LANG": "en_GB.UTF-8", "LC_CTYPE": "en_GB.UTF-8"})
        self.assertEqual(setlocale.asked, ["en_GB.UTF-8"])

    def test_an_encoding_or_modifier_is_dropped_to_find_the_language(self):
        env, setlocale = {"LANG": "de_DE.ISO-8859-15@euro"}, Locales("de_DE.utf8")
        self.assertTrue(a.ensure_utf8_locale(env, setlocale))
        self.assertEqual(env["LC_CTYPE"], "de_DE.utf8")
        self.assertEqual(setlocale.asked, ["de_DE.UTF-8", "de_DE.utf8"])

    def test_it_falls_back_through_the_common_ones(self):
        for known, expected in ((["C.UTF-8"], "C.UTF-8"), (["en_US.UTF-8"], "en_US.UTF-8")):
            env = {"LANG": "fr_FR"}
            self.assertTrue(a.ensure_utf8_locale(env, Locales(*known)))
            self.assertEqual((env["LANG"], env["LC_CTYPE"]), (expected, expected))

    def test_nothing_set_or_plain_c_goes_straight_to_the_common_ones(self):
        for env in ({}, {"LANG": "C"}, {"LANG": "POSIX"}):
            setlocale = Locales("C.UTF-8")
            self.assertTrue(a.ensure_utf8_locale(env, setlocale))
            self.assertEqual(setlocale.asked, ["C.UTF-8"])
            self.assertEqual(env["LANG"], "C.UTF-8")

    def test_a_non_utf8_lc_all_is_removed_as_it_would_outrank_the_fix(self):
        env = {"LC_ALL": "en_GB", "LANG": "en_GB.UTF-8"}
        self.assertTrue(a.ensure_utf8_locale(env, Locales("en_GB.UTF-8")))
        self.assertEqual(env, {"LANG": "en_GB.UTF-8", "LC_CTYPE": "en_GB.UTF-8"})

    def test_a_utf8_name_the_system_has_not_generated_still_finds_another(self):
        env, setlocale = {"LANG": "cy_GB.UTF-8"}, Locales("C.UTF-8")
        self.assertTrue(a.ensure_utf8_locale(env, setlocale))
        self.assertEqual(setlocale.asked[0], "")
        self.assertEqual(env["LC_CTYPE"], "C.UTF-8")
        self.assertEqual(env["LANG"], "cy_GB.UTF-8")        # already says UTF-8, so it is left as written

    def test_no_utf8_locale_at_all_is_reported_and_changes_nothing(self):
        env = {"LANG": "en_GB"}
        self.assertFalse(a.ensure_utf8_locale(env, Locales()))
        self.assertEqual(env, {"LANG": "en_GB"})

    def test_both_windows_check_before_qt_starts(self):
        for fn in (a.run_gui, a.run_installer_window if hasattr(a, "run_installer_window") else None):
            if fn is None:
                continue
            src = inspect.getsource(fn)
            self.assertLess(src.index("ensure_utf8_locale()"), src.index("QApplication("), fn.__name__)
        whole = inspect.getsource(a)
        self.assertEqual(whole.count("if not ensure_utf8_locale():"), 2)
        self.assertNotRegex(a.UTF8_LOCALE_WARNING, "[\u2013\u2014]")


if __name__ == "__main__":
    unittest.main()
