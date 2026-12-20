"""Exercise only the Ghost pointer handlers, with no panel, timers or hardware."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

Qt = pytest.importorskip("PyQt6.QtCore").Qt


@pytest.fixture(scope="module")
def presses():
    path = Path(__file__).resolve().parents[1] / "ops_gui" / "ghost.py"
    tree = ast.parse(path.read_text())
    return {cls.name: compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec")
            for cls in ast.walk(tree) if isinstance(cls, ast.ClassDef) and cls.name in {"Board", "Tools"}
            for method in cls.body if isinstance(method, ast.FunctionDef) and method.name == "mousePressEvent"}


@pytest.mark.parametrize("button", [Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton,
                                    Qt.MouseButton.LeftButton])
def test_only_primary_press_changes_tool_or_board(presses, button):
    toggle, focus = Mock(), Mock()
    gt = SimpleNamespace(TOOLS=[{"id": "example"}], layout_of=lambda _: "equal")
    space = dict(Qt=Qt, gt=gt, set_tool=toggle, make_main=focus, view=lambda: {})
    event = SimpleNamespace(button=lambda: button, position=lambda: SimpleNamespace(x=lambda: 5, y=lambda: 5))
    widget = SimpleNamespace(grid=lambda: {"cards": [(0, 0, 10, 10)]}, hovered=lambda _: "example")
    for name in ("Tools", "Board"):
        exec(presses[name], space)
        space["mousePressEvent"](widget, event)
    if button == Qt.MouseButton.LeftButton:
        toggle.assert_called_once_with("example", None)
        focus.assert_called_once_with("example")
    else:
        toggle.assert_not_called()
        focus.assert_not_called()
