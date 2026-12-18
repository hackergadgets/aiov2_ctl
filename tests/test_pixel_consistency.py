"""The pixel look must stay consistent across ops_gui.

A future change that reaches for a rounded corner, a Spleen size off the ladder, or a runtime effect should
fail here rather than quietly drift from docs/DESIGN.md. The rules checked are the clear mechanical ones
(style.lint_pixel_look); the subtler ones (raw colours in place of tokens, antialiasing in painted views) are
left to review. style.py is the one place the rounded box lives, as the documented no-skin fallback, so it is
left out of the scan."""
import glob
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import style  # noqa: E402

OPS_GUI = os.path.join(REPO, "ops_gui")


def _sources():
    # style.py is the design system itself; the ace_* files implement the optional Depth controls
    # (vector, soft and wireframe button and input looks for the non-pixel themes), which use rounded
    # geometry on purpose, so they are exempt from the pixel-look scan the way style.py is.
    skin_impl = {"style.py", "ace_controls.py", "ace_inputs.py"}
    for path in sorted(glob.glob(os.path.join(OPS_GUI, "*.py"))):
        if os.path.basename(path) in skin_impl:
            continue
        with open(path, encoding="utf-8") as f:
            yield os.path.relpath(path, REPO), f.read()


class PixelConsistencyTests(unittest.TestCase):
    def test_no_pixel_look_drift_in_ops_gui(self):
        problems = []
        for name, text in _sources():
            problems.extend(style.lint_pixel_look(name, text))
        self.assertEqual(problems, [], "pixel look drift:\n" + "\n".join(problems))


class LintHelperTests(unittest.TestCase):
    """The helper catches what it is meant to and leaves the approved forms alone."""

    def test_catches_a_non_zero_border_radius(self):
        self.assertTrue(style.lint_pixel_look("x.py", "border-radius: 8px;"))
        self.assertEqual(style.lint_pixel_look("x.py", "border-radius: 0px;"), [])

    def test_catches_a_rounded_shape_painted_at_runtime(self):
        self.assertTrue(style.lint_pixel_look("x.py", "p.drawRoundedRect(0, 0, 8, 8, 4, 4)"))

    def test_catches_a_spleen_size_off_the_ladder(self):
        off = 'font-family: "Spleen 8x16"; font-size: 20px;'
        self.assertTrue(style.lint_pixel_look("x.py", off))
        for px in style.SPLEEN_SIZES:
            on = f'font-family: "Spleen 8x16"; font-size: {px}px;'
            self.assertEqual(style.lint_pixel_look("x.py", on), [], px)

    def test_leaves_a_non_spleen_pixel_size_alone(self):
        self.assertEqual(style.lint_pixel_look("x.py", "font-size: 20px;"), [])

    def test_catches_a_runtime_effect(self):
        self.assertTrue(style.lint_pixel_look("x.py", "w.setGraphicsEffect(QGraphicsDropShadowEffect())"))


if __name__ == "__main__":
    unittest.main()
