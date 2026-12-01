"""The stock uConsole ball sends middle. Check the actual app filter and ordinary Qt controls."""
import ast
import os
from pathlib import Path
import tempfile
import time
from unittest.mock import patch
import unittest

from ops_gui import clicks, data

try:
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import (QApplication, QComboBox, QLineEdit, QPlainTextEdit, QPushButton,
                                 QTabBar, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
except ImportError:
    QApplication = None


@unittest.skipUnless(QApplication is not None and (os.environ.get("QT_QPA_PLATFORM") or os.environ.get("DISPLAY")
                                                  or os.environ.get("WAYLAND_DISPLAY")), "requires Qt display")
class ClickTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        path = Path(__file__).resolve().parents[1] / 'ops_gui/app.py'
        owner = next(n for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, ast.ClassDef)
                     and n.name == 'Window')
        cls.window_type = type('ClickWindow', (QWidget,), {})
        methods = {'eventFilter', '_trackball_event', '_tb_click', '_tb_send', 'in_typing_zone', 'set_flag'}
        for node in owner.body:
            if isinstance(node, ast.FunctionDef) and node.name in methods:
                scope = dict(globals())
                exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
                setattr(cls.window_type, node.name, scope[node.name])

    def setUp(self):
        self.win = self.window_type()
        self.win.saver_showing = lambda: False
        self.win.nav_on = False
        self.win.trackball_left_click = True
        self.win.settings = {"trackball_longpress": True, "trackball_longpress_ms": 500}
        self.counts = [0, 0]
        def count(i):
            self.counts[i] += 1
        self.win.refresh = lambda: count(1)
        layout = QVBoxLayout(self.win)
        self.button = QPushButton("Play")
        self.button.clicked.connect(lambda: count(0))
        layout.addWidget(self.button)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        QTreeWidgetItem(self.tree, ['Song'])
        layout.addWidget(self.tree)
        self.tabs = QTabBar()
        for label in ('Home', 'Help'):
            self.tabs.addTab(label)
        layout.addWidget(self.tabs)
        self.win.show()
        self.app.processEvents()
        self.app.installEventFilter(self.win)

    def tearDown(self):
        self.app.removeEventFilter(self.win)
        self.win.close()

    def test_one_ball_press_activates_once_with_either_accessibility_setting(self):
        for i, setting in enumerate((True, False), 1):
            self.win.settings['trackball_longpress'] = setting
            QTest.mouseClick(self.button, Qt.MouseButton.MiddleButton)
            self.assertEqual(self.counts, [i, 0])
        self.win.trackball_left_click = False
        QTest.mouseClick(self.button, Qt.MouseButton.MiddleButton)
        self.assertEqual(self.counts, [2, 1])

    def test_hold_offers_right_click_menu_at_press_point(self):
        offered = []
        self.win.open_context_menu = lambda pos: offered.append(pos) or True
        self.win.back = lambda: self.fail("Back fired despite an available menu")
        QTest.mousePress(self.button, Qt.MouseButton.MiddleButton)
        QTest.qWait(550)
        QTest.mouseRelease(self.button, Qt.MouseButton.MiddleButton)
        self.assertEqual(len(offered), 1)
        self.assertEqual(self.counts, [0, 0])

    def test_switch_changes_click_immediately_and_retains_hold_preferences(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(data, "settings_path", return_value=Path(tmp) / "prefs.json"):
            data.save_settings(self.win.settings.copy())
            for enabled, counts in ((False, [0, 1]), (True, [1, 1])):
                self.win.set_flag("trackball_left_click", enabled)
                QTest.mouseClick(self.button, Qt.MouseButton.MiddleButton)
                self.assertEqual(self.counts, counts)
                saved = data.load_settings()
                self.assertIs(saved["trackball_left_click"], enabled)
                self.assertTrue(saved["trackball_longpress"])
                self.assertEqual(saved["trackball_longpress_ms"], 500)

    def test_ball_selects_tab_and_delivers_one_native_file_row_click(self):
        QTest.mouseClick(self.tabs, Qt.MouseButton.MiddleButton, pos=self.tabs.tabRect(1).center())
        self.assertEqual(self.tabs.currentIndex(), 1)
        rows = []
        self.tree.itemClicked.connect(lambda item, _: rows.append(item.text(0)))
        item = self.tree.topLevelItem(0)
        QTest.mouseClick(self.tree.viewport(), Qt.MouseButton.MiddleButton,
                         pos=self.tree.visualItemRect(item).center())
        self.assertIs(self.tree.currentItem(), item)
        self.assertEqual(rows, ['Song'])
        self.assertEqual(self.counts, [0, 0])
