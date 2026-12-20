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
        methods = {'_show_context_menu', 'open_context_menu', 'eventFilter', '_trackball_event', '_tb_click', '_tb_send', 'in_typing_zone', 'set_flag'}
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

    def test_right_click_never_navigates_and_dispatches_once(self):
        self.win.tabs = type("Tabs", (), {"tabBar": lambda _: self.tabs})()
        self.tabs.setCurrentIndex(1)
        self.win.back = lambda: self.tabs.setCurrentIndex(0)
        shown = []
        self.win._show_context_menu = lambda w, pos, items: shown.append((w, items)) or True
        QTest.mouseClick(self.button, Qt.MouseButton.RightButton)
        self.assertEqual(self.tabs.currentIndex(), 1)
        self.assertEqual(shown, [])
        self.button.menu_target = lambda: ("rail", {"on": False})
        self.button.menu_do = lambda action: None
        with patch.object(QApplication, "widgetAt", return_value=None):
            QTest.mouseClick(self.button, Qt.MouseButton.RightButton)
        self.assertEqual(len(shown), 1)
        self.assertIs(shown[0][0], self.button)
        self.assertEqual(shown[0][1][0][0], "toggle")
        self.assertEqual(self.tabs.currentIndex(), 1)
        self.assertEqual(self.counts, [0, 0])

    def test_second_right_click_ignores_action_then_stock_ball_selects_once(self):
        from PyQt6.QtCore import QPoint, QTimer
        from PyQt6.QtWidgets import QMenu
        from ops_gui import style
        self.win.tabs = type("Tabs", (), {"tabBar": lambda _: self.tabs})()
        self.tabs.setCurrentIndex(1)
        self.button.menu_target = lambda: ("rail", {"on": False})
        selected, before_ball = [], []
        self.button.menu_do = selected.append

        def choose():
            menu = self.app.activePopupWidget()
            if isinstance(menu, QMenu):
                action = menu.actions()[0]
                pos = menu.actionGeometry(action).center()
                # Move from the popup origin onto the first row. Qt 6.8 discards
                # a release at the opening position until the pointer has moved.
                for x in range(2, pos.x(), 2):
                    QTest.mouseMove(menu, QPoint(x, pos.y()))
                menu.setActiveAction(action)
                QTest.mouseClick(menu, Qt.MouseButton.RightButton, pos=pos)
                before_ball.append(menu.isVisible())
                if menu.isVisible():
                    QTest.mouseClick(menu, Qt.MouseButton.MiddleButton, pos=pos)

        def cancel():
            menu = self.app.activePopupWidget()
            if isinstance(menu, QMenu):
                menu.close()

        timeout = QTimer(self.win)
        timeout.setSingleShot(True)
        timeout.timeout.connect(cancel)
        timeout.start(2000)
        QTimer.singleShot(0, choose)
        with patch.dict(self.win._show_context_menu.__globals__, style=style):
            QTest.mouseClick(self.button, Qt.MouseButton.RightButton)
        timeout.stop()
        self.assertEqual(before_ball, [True])
        self.assertEqual(selected, ["toggle"])
        self.assertEqual(self.tabs.currentIndex(), 1)
        self.assertEqual(self.counts, [0, 0])

    def test_native_menu_and_release_leave_the_current_tab_alone(self):
        from PyQt6.QtGui import QContextMenuEvent
        self.win.tabs = type("Tabs", (), {"tabBar": lambda _: self.tabs})()
        self.tabs.setCurrentIndex(1)
        self.win.back = lambda: self.tabs.setCurrentIndex(0)
        self.button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        seen = []
        self.button.customContextMenuRequested.connect(seen.append)
        point = self.button.rect().center()
        QTest.mousePress(self.button, Qt.MouseButton.RightButton, pos=point)
        # Offscreen Qt has no compositor to send the platform menu request.
        QApplication.sendEvent(self.button, QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse, point, self.button.mapToGlobal(point)))
        QTest.mouseRelease(self.button, Qt.MouseButton.RightButton, pos=point)
        self.assertEqual(seen, [point])
        self.assertEqual(self.tabs.currentIndex(), 1)
        self.assertEqual(self.counts, [0, 0])

    def test_hold_opens_native_context_menu_without_back(self):
        self.win.back = lambda: self.fail("A hold must not navigate")
        self.button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        shown = []
        self.button.customContextMenuRequested.connect(shown.append)
        QTest.mousePress(self.button, Qt.MouseButton.LeftButton)
        self.win._tb_press -= 1
        QTest.mouseRelease(self.button, Qt.MouseButton.LeftButton)
        self.assertEqual(len(shown), 1)
        self.assertEqual(self.counts, [0, 0])

    def test_hold_offers_right_click_menu_at_press_point(self):
        offered = []
        self.win.open_context_menu = lambda pos, receiver=None: offered.append(pos) or True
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
