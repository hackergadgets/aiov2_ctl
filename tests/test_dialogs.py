"""Shared dialog specs, focus, activation and cancellation using the offscreen Qt platform."""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import dialogs  # noqa: E402


class ConfirmSpecTests(unittest.TestCase):
    def test_cancel_sits_left_and_yes_right(self):
        spec = dialogs.confirm_spec()
        self.assertEqual([b.label for b in spec.buttons], ["Cancel", "Yes"])
        self.assertEqual([b.value for b in spec.buttons], [False, True])

    def test_default_is_no_to_match_win_ask(self):
        spec = dialogs.confirm_spec()
        self.assertEqual(spec.default_index, 0)
        self.assertEqual(spec.buttons[spec.default_index].label, "Cancel")

    def test_default_yes_matches_a_bare_question_box(self):
        spec = dialogs.confirm_spec(default="yes")
        self.assertEqual(spec.default_index, 1)
        self.assertEqual(spec.buttons[spec.default_index].label, "Yes")

    def test_closing_a_confirm_cancels_to_no(self):
        self.assertIs(dialogs.confirm_spec().reject_value, False)
        self.assertIs(dialogs.confirm_spec(default="yes").reject_value, False)

    def test_custom_wording_is_kept(self):
        spec = dialogs.confirm_spec(yes="Start", no="Cancel")
        self.assertEqual([b.label for b in spec.buttons], ["Cancel", "Start"])
        self.assertEqual([b.value for b in spec.buttons], [False, True])


class AlertSpecTests(unittest.TestCase):
    def test_one_ok_button_that_is_the_default(self):
        spec = dialogs.alert_spec()
        self.assertEqual([b.label for b in spec.buttons], ["OK"])
        self.assertEqual(spec.default_index, 0)

    def test_closing_an_alert_returns_its_only_value(self):
        spec = dialogs.alert_spec()
        self.assertIs(spec.reject_value, True)

    def test_custom_button_wording_is_kept(self):
        self.assertEqual(dialogs.alert_spec(ok="Got it").buttons[0].label, "Got it")


class SharedSpecTests(unittest.TestCase):
    def test_menu_preserves_values_and_states(self):
        options = [dialogs.MenuOption("First", 0, bad=True),
                   dialogs.MenuOption("Second", "second", cur=True)]
        spec = dialogs.menu_spec(options)
        self.assertEqual(spec.buttons[:-1], options)
        self.assertEqual(spec.default_index, 1)
        self.assertIsNone(spec.reject_value)
        self.assertIsNone(spec.buttons[-1].value)

    def test_empty_menu_defaults_to_cancel(self):
        spec = dialogs.menu_spec([])
        self.assertEqual(spec.buttons[spec.default_index].label, "Cancel")


class DialogWidgetTests(unittest.TestCase):
    def setUp(self):
        from PyQt6.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])

    def run_dialog(self, call, interact):
        from PyQt6.QtCore import QTimer

        errors = []

        def exercise():
            dlg = self.app.activeModalWidget()
            try:
                self.assertIsNotNone(dlg)
                interact(dlg)
                self.assertFalse(dlg.isVisible())
            except Exception as exc:
                errors.append(exc)
            finally:
                if dlg is not None and dlg.isVisible():
                    dlg.reject()

        QTimer.singleShot(0, exercise)
        result = call()
        if errors:
            raise errors[0]
        return result

    def test_update_notes_opaque_scrollable_and_cancel_by_default(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QPlainTextEdit

        def interact(dlg):
            self.assertFalse(dlg.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
            self.assertEqual(dlg.grab().toImage().pixelColor(1, 1).alpha(), 255)
            self.assertEqual(dlg.focusWidget().text(), "Cancel")
            body = dlg.findChild(QPlainTextEdit)
            self.assertTrue(body.isReadOnly())
            self.assertGreater(body.verticalScrollBar().maximum(), 0)
            self.assertLessEqual(dlg.height(), dlg.screen().availableGeometry().height())
            dlg.close()

        self.assertFalse(self.run_dialog(lambda: dialogs.confirm_update(None, "Change\n" * 100), interact))

    def test_ops_restart_requires_explicit_choice_and_respects_backend_cancellation(self):
        from unittest.mock import Mock
        from PyQt6.QtWidgets import QPushButton
        from ops_gui.settings_ui import offer_ops_restart

        for choice, allowed in (("Later", True), ("close", True), ("Restart Ops", False), ("Restart Ops", True)):
            restart = Mock(return_value=allowed)

            def interact(dlg):
                self.assertEqual(dlg.focusWidget().text(), "Later")
                if choice == "close":
                    dlg.close()
                else:
                    next(b for b in dlg.findChildren(QPushButton) if b.text() == choice).click()

            result = self.run_dialog(lambda: offer_ops_restart(None, restart), interact)
            self.assertEqual(result, choice == "Restart Ops" and allowed)
            self.assertEqual(restart.call_count, int(choice == "Restart Ops"))

    def test_confirm_focus_cancel_and_directional_selection(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest

        def interact(dlg):
            self.assertEqual(dlg.focusWidget().text(), "Cancel")
            QTest.keyClick(dlg.focusWidget(), Qt.Key.Key_Right)
            self.assertEqual(dlg.focusWidget().text(), "Yes")
            QTest.keyClick(dlg.focusWidget(), Qt.Key.Key_Return)

        self.assertTrue(self.run_dialog(lambda: dialogs.confirm(None, "Continue?"), interact))

    def test_menu_uses_current_state_and_moves_vertically(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest

        def interact(dlg):
            self.assertEqual(dlg.focusWidget().text(), "Current")
            self.assertTrue(dlg.focusWidget().property("cur"))
            QTest.keyClick(dlg.focusWidget(), Qt.Key.Key_Up)
            self.assertEqual(dlg.focusWidget().text(), "Danger")
            self.assertTrue(dlg.focusWidget().property("bad"))
            QTest.keyClick(dlg.focusWidget(), Qt.Key.Key_Return)

        options = [dialogs.MenuOption("Danger", 0, bad=True),
                   dialogs.MenuOption("Current", 1, cur=True)]
        self.assertEqual(self.run_dialog(lambda: dialogs.menu(None, options), interact), 0)

    def test_long_menu_scrolls_to_the_highlighted_option(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QScrollArea

        def interact(dlg):
            scroll = dlg.findChild(QScrollArea)
            self.assertEqual(dlg.focusWidget().text(), "Option 29")
            self.assertGreater(scroll.verticalScrollBar().value(), 0)
            QTest.keyClick(dlg.focusWidget(), Qt.Key.Key_Down)
            self.assertEqual(dlg.focusWidget().text(), "Cancel")
            QTest.keyClick(dlg.focusWidget(), Qt.Key.Key_Return)

        options = [dialogs.MenuOption(f"Option {i}", i, cur=i == 29) for i in range(30)]
        self.assertIsNone(self.run_dialog(lambda: dialogs.menu(None, options), interact))

    def test_empty_prompt_is_a_valid_answer(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest

        def accept(dlg):
            QTest.keyClick(dlg.focusWidget(), Qt.Key.Key_Return)

        self.assertEqual(self.run_dialog(lambda: dialogs.prompt(None, "Name"), accept), "")

    def test_prompt_returns_text_and_allows_cursor_navigation(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QLineEdit

        def interact(dlg):
            field = dlg.focusWidget()
            self.assertIsInstance(field, QLineEdit)
            QTest.keyClicks(field, "abc")
            QTest.keyClick(field, Qt.Key.Key_Left)
            self.assertIs(dlg.focusWidget(), field)
            QTest.keyClicks(field, "d")
            QTest.keyClick(field, Qt.Key.Key_Return)

        self.assertEqual(self.run_dialog(lambda: dialogs.prompt(None, "Name", initial="old"), interact), "abdc")

    def test_secret_is_masked_and_can_cancel_with_focus_navigation(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QLineEdit

        def interact(dlg):
            field = dlg.focusWidget()
            self.assertEqual(field.echoMode(), QLineEdit.EchoMode.Password)
            self.assertNotEqual(field.displayText(), field.text())
            QTest.keyClick(field, Qt.Key.Key_Down)
            if dlg.focusWidget().text() == "OK":
                QTest.keyClick(dlg.focusWidget(), Qt.Key.Key_Left)
            self.assertEqual(dlg.focusWidget().text(), "Cancel")
            QTest.keyClick(dlg.focusWidget(), Qt.Key.Key_Return)

        self.assertIsNone(self.run_dialog(lambda: dialogs.secret(None, "Password", initial="hidden"), interact))

    def test_escape_rejects_inputs_and_confirm(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest

        def escape(dlg):
            QTest.keyClick(dlg.focusWidget(), Qt.Key.Key_Escape)

        self.assertIsNone(self.run_dialog(lambda: dialogs.prompt(None, "Name"), escape))
        self.assertIsNone(self.run_dialog(lambda: dialogs.secret(None, "Password"), escape))
        self.assertIsNone(self.run_dialog(lambda: dialogs.menu(None, [("One", 1)]), escape))
        self.assertFalse(self.run_dialog(lambda: dialogs.confirm(None, "Continue?", default="yes"), escape))

    def test_long_review_keeps_cancel_visible_and_preserves_literal_text(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QPlainTextEdit

        text = "https://example.test/" + "a" * 1800 + "\n<b>question</b>" * 80

        def inspect(dlg):
            body = dlg.findChild(QPlainTextEdit)
            self.assertTrue(body.isReadOnly())
            self.assertEqual(body.toPlainText(), text)
            self.assertGreater(body.verticalScrollBar().maximum(), 0)
            self.assertEqual(dlg.focusWidget().text(), "Cancel")
            self.assertLessEqual(dlg.height(), dlg.screen().availableGeometry().height())
            QTest.keyClick(dlg.focusWidget(), Qt.Key.Key_Return)

        self.assertFalse(self.run_dialog(
            lambda: dialogs.confirm(None, text, yes="Send once", scroll_text=True), inspect))

    def test_info_alert_and_picture(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QImage
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QLabel

        def close(dlg):
            QTest.keyClick(dlg.focusWidget(), Qt.Key.Key_Return)

        self.assertIsNone(self.run_dialog(lambda: dialogs.info(None, "Notice"), close))
        self.assertIsNone(self.run_dialog(lambda: dialogs.alert(None, "Notice"), close))
        image = QImage(40, 40, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.white)

        def inspect(dlg):
            self.assertTrue(any(label.pixmap() is not None and label.pixmap().size() == image.size()
                                for label in dlg.findChildren(QLabel)))
            self.assertEqual(dlg.focusWidget().text(), "Close")
            close(dlg)

        self.run_dialog(lambda: dialogs.qr(None, image, "QR"), inspect)


if __name__ == "__main__":
    unittest.main()
