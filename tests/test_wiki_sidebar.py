"""A secondary click should not read an article or replace forward history."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from ops_gui import clicks, wiki


@pytest.fixture
def reader(tmp_path, monkeypatch):
    monkeypatch.setattr(wiki, "pages_folder", lambda: str(tmp_path))
    monkeypatch.setattr(wiki, "user_folder", lambda: str(tmp_path))
    (tmp_path / wiki.SIDEBAR).write_text("- [Home](Home)\n- [First page](First)\n- [Second page](Second)\n")
    for name in ("Home", "First", "Second"):
        (tmp_path / f"{name}.md").write_text(f"# {name}\n")
    win = SimpleNamespace(theme="dark", copy_text=Mock())
    box = wiki.build(win)
    box.resize(1000, 480)
    box.show()
    box.side.setFocus()
    QApplication.processEvents()
    yield box, win
    box.close()
    box.deleteLater()


def test_secondary_click_preserves_forward_history(reader):
    box, win = reader
    side = box.side
    box.go("Second")
    box.previous()
    assert box.current() == "Home.md" and box.history.can_forward()
    target = side.visualItemRect(side.topLevelItem(1)).center()
    QTest.mousePress(side.viewport(), Qt.MouseButton.RightButton, pos=target)
    assert box.current() == "Home.md"
    QTest.mouseMove(side.viewport(), side.visualItemRect(side.topLevelItem(2)).center())
    QTest.mouseRelease(side.viewport(), Qt.MouseButton.RightButton, pos=target)
    QApplication.processEvents()
    assert box.current_row() == 0 and not box.history.can_back()
    assert box.history.can_forward()
    box.next()
    assert box.current() == "Second.md"
    win.copy_text.assert_not_called()


def test_sidebar_menu_acts_only_on_the_pointed_article(reader):
    box, win = reader
    side = box.side
    target = side.visualItemRect(side.topLevelItem(1)).center()
    view = side.viewport()
    assert clicks.context_menu_items(*view.menu_target_at(target)) == [
        ("open", "Open article"), ("copy", "Copy title")]
    view.menu_do("copy")
    win.copy_text.assert_called_once_with("First page", "Title copied.")
    assert box.current_row() == 0 and not box.history.can_back()
    assert view.menu_target_at(view.rect().bottomRight()) is None
    view.menu_target_at(target)
    view.menu_do("open")
    assert box.current() == "First.md" and box.current_row() == 1
    box.previous()
    assert box.current() == "Home.md"


def test_left_click_arrows_and_enter_still_read_articles(reader):
    box, _ = reader
    side = box.side
    target = side.visualItemRect(side.topLevelItem(1)).center()
    QTest.mouseClick(side.viewport(), Qt.MouseButton.LeftButton, pos=target)
    assert box.current() == "First.md"
    QTest.keyClick(side, Qt.Key.Key_Down)
    assert box.current() == "Second.md"
    QTest.keyClick(side, Qt.Key.Key_Return)
    assert box.page.hasFocus()
