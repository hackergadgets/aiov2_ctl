"""Keyboard firmware detection (#550), against USB listings written out as files the way /sys lays them out."""
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ops_gui import keyboard_fw as kb

HUB = ("1-1", "05e3", "0608", "USB2.0 Hub")
STOCK = ("1-1.1", "1eaf", "0024", "uConsole")
QMK = ("1-1.1", "feed", "0000", "uConsole Keyboard")
UPDATE = ("1-1.1", "1eaf", "0003", "Maple 003")


def listing(root, *devices):
    for name, vendor, product_id, product in devices:
        folder = Path(root) / name
        folder.mkdir()
        (folder / "idVendor").write_text(vendor + "\n")
        (folder / "idProduct").write_text(product_id + "\n")
        if product is not None:
            (folder / "product").write_text(product + "\n")
    (Path(root) / "1-1:1.0").mkdir()             # an interface: no ids of its own


class DetectTests(unittest.TestCase):
    def kind(self, *devices):
        with tempfile.TemporaryDirectory() as root:
            listing(root, *devices)
            return kb.detect(root)

    def test_the_three_sample_listings(self):
        self.assertEqual(self.kind(HUB, STOCK), "stock")
        self.assertEqual(self.kind(HUB, QMK), "qmk")
        self.assertEqual(self.kind(HUB, UPDATE), "update")

    def test_anything_else_is_unknown(self):
        self.assertEqual(self.kind(HUB), "unknown")
        self.assertEqual(self.kind(HUB, ("1-1.1", "1eaf", "0024", "DevTerm")), "unknown")
        self.assertEqual(self.kind(HUB, ("1-1.1", "1eaf", "0024", None)), "unknown")
        self.assertEqual(self.kind(HUB, ("1-1.2", "feed", "0000", "Some Other Keyboard")), "unknown")
        self.assertEqual(self.kind(STOCK, ("1-1.2", "feed", "0000", "uConsole Keyboard")), "unknown")
        self.assertEqual(kb.detect("/nowhere/at/all"), "unknown")

    def test_a_working_keyboard_beside_another_maple_board_is_not_stuck(self):
        spare = ("1-1.2", "1eaf", "0003", "Maple 003")
        self.assertEqual(self.kind(STOCK, spare), "stock")
        self.assertEqual(self.kind(QMK, spare), "qmk")

    def test_a_keyboard_that_is_only_restarting_is_not_called_stuck(self):
        with tempfile.TemporaryDirectory() as root:
            listing(root, UPDATE)

            def comes_back(_seconds):
                (Path(root) / "1-1.1" / "idProduct").write_text("0024\n")
                (Path(root) / "1-1.1" / "product").write_text("uConsole\n")

            self.assertEqual(kb.detect_settled(root, comes_back), "stock")
        with tempfile.TemporaryDirectory() as root:
            listing(root, UPDATE)
            waits = []
            self.assertEqual(kb.detect_settled(root, waits.append), "update")
            self.assertEqual(waits, [kb.SETTLE_S])


class WordsTests(unittest.TestCase):
    def test_doctor_lines(self):
        for kind, level in (("stock", "ok"), ("qmk", "ok"), ("unknown", "info"), ("update", "warn")):
            (got, text), = kb.doctor(kind)
            self.assertEqual(got, level)
            self.assertTrue(text.startswith("Keyboard: "))
        self.assertIn(kb.RECOVERY_URL, text)
        for step in kb.RECOVERY:
            self.assertIn(step, text)

    def test_no_long_dashes(self):
        words = [*kb.TITLES.values(), *kb.RECOVERY, kb.QMK_NOTE, kb.UPDATE_NOTE]
        words += [word for rows in kb.GUIDES.values() for row in rows for word in row]
        self.assertNotRegex(" ".join(words), "[\u2013\u2014]")

    def test_doctor_command_prints_the_line(self):
        import aiov2_ctl as controller
        out = io.StringIO()
        with mock.patch.object(kb, "detect_settled", return_value="qmk"), \
                mock.patch.object(controller, "_doctor_cmd", return_value=None), \
                mock.patch.object(controller, "_ops_gui_module",
                                  side_effect=lambda name: kb if name == "keyboard_fw" else None), \
                redirect_stdout(out):
            self.assertEqual(controller._doctor_keyboard(), kb.doctor("qmk"))
            controller.doctor_command()
        self.assertIn("OK    Keyboard: The built-in keyboard has QMK firmware.", out.getvalue())

    def test_a_lone_file_install_says_nothing(self):
        import aiov2_ctl as controller
        with mock.patch.object(controller, "_ops_gui_module", return_value=None):
            self.assertEqual(controller._doctor_keyboard(), [])


class PageTests(unittest.TestCase):
    def test_the_page_follows_the_keyboard(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout,
                                     QWidget)
        app = QApplication.instance() or QApplication([])

        def page():
            scroll, inner = QScrollArea(), QWidget()
            scroll.setWidgetResizable(True)
            scroll.setWidget(inner)
            return scroll, QVBoxLayout(inner)

        def columns(lay):
            row, left, right = QHBoxLayout(), QVBoxLayout(), QVBoxLayout()
            row.addLayout(left)
            row.addLayout(right)
            lay.addLayout(row)
            return left, right

        def card(_title, lay):
            inner = QVBoxLayout()
            lay.addLayout(inner)
            return inner

        def label(text="", _muted=False):
            made = QLabel(text)
            made.setWordWrap(True)
            return made

        now, opened = {"kind": "stock"}, []
        scroll, refresh = kb.build_settings(None, page, columns, card, label, QPushButton, opened.append,
                                            detector=lambda: now["kind"])
        scroll.resize(1240, 380)
        scroll.show()

        def shown():
            app.processEvents()
            return " ".join(lab.text() for lab in scroll.findChildren(QLabel) if lab.isVisible())

        refresh()
        self.assertIn(kb.TITLES["stock"], shown())
        self.assertNotIn("Fn + G", shown())
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        buttons = {b.text(): b for b in scroll.findChildren(QPushButton)}
        for b in buttons.values():
            self.assertEqual(b.focusPolicy(), Qt.FocusPolicy.StrongFocus)
        now["kind"] = "qmk"
        buttons["Check again"].click()
        self.assertIn("Fn + G", shown())
        self.assertFalse(buttons["Recovery guide"].isVisible())
        scroll.resize(1240, 150)
        app.processEvents()
        bar = scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        for _ in range(20):
            self.assertTrue(buttons["Check again"].nav_move("down"))
        self.assertEqual(bar.value(), bar.maximum())
        while buttons["Check again"].nav_move("up"):
            pass
        self.assertEqual(bar.value(), 0)
        self.assertFalse(buttons["Check again"].nav_move("right"))
        now["kind"] = "update"
        refresh()
        self.assertIn(kb.RECOVERY[0], shown())
        self.assertNotIn("Fn + G", shown())
        for name in ("QMK firmware page", "Recovery guide", "Lockranore's steps"):
            buttons[name].click()
        self.assertEqual(opened, [kb.PROJECT_URL, kb.RECOVERY_URL, kb.FORUM_URL])
        now["kind"] = "unknown"
        refresh()
        self.assertNotIn(kb.RECOVERY[0], shown())
        scroll.close()


if __name__ == "__main__":
    unittest.main()
