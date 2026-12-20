"""Isolate the view handlers from the services that normally build the panels."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

core = pytest.importorskip("PyQt6.QtCore")
buttons = core.Qt.MouseButton


def handlers(module, owner, **deps):
    path = Path(__file__).resolve().parents[1] / "ops_gui" / (module + ".py")
    cls = next(n for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, ast.ClassDef) and n.name == owner)
    methods = [n for n in cls.body if isinstance(n, ast.FunctionDef)
               and (n.name.startswith("mouse") or n.name in ("wheelEvent", "menu_target_at"))]
    scope = dict(Qt=core.Qt, **deps)
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(path), "exec"), scope)
    return SimpleNamespace(**scope)


def pointer(button, x=8):
    return SimpleNamespace(button=lambda: button, buttons=lambda: button,
                           position=lambda: core.QPointF(x, 10), angleDelta=lambda: core.QPoint(0, 120))


def test_walk_context_hit_does_not_touch_or_open_a_cluster():
    view = handlers("walkmap", "MapView")
    widget = Mock(track=[1], heard=[1, 2])
    widget.cluster_at.return_value = [0, 1]
    right = pointer(buttons.RightButton)
    view.mousePressEvent(widget, right)
    view.mouseMoveEvent(widget, right)
    widget.touch.assert_not_called()
    assert view.menu_target_at(widget, right.position()) == ("walk_mark", {"count": 2})
    assert widget._menu_cluster == [0, 1]
    view.mousePressEvent(widget, pointer(buttons.LeftButton))
    view.mouseMoveEvent(widget, pointer(buttons.LeftButton, 12))
    assert widget.touch.call_count == 2


def test_timeline_secondary_click_does_not_scrub_or_go_live():
    chart = handlers("everything", "Chart")
    widget = Mock(scrub=42)
    for button in (buttons.RightButton, buttons.MiddleButton):
        chart.mousePressEvent(widget, pointer(button))
        chart.mouseMoveEvent(widget, pointer(button))
        chart.mouseDoubleClickEvent(widget, pointer(button))
    assert widget.scrub == 42
    widget.scrub_to.assert_not_called()
    widget.scrubbed.emit.assert_not_called()
    chart.mousePressEvent(widget, pointer(buttons.LeftButton))
    widget.scrub_to.assert_called_once_with(8)
    chart.mouseDoubleClickEvent(widget, pointer(buttons.LeftButton))
    assert widget.scrub is None


def test_map_drag_and_save_require_the_primary_button_but_wheel_still_zooms():
    pan = Mock(return_value="panned")
    canvas = handlers("mapview", "Canvas", pan=pan)
    widget = Mock(drag=None, view="start")
    right, left = pointer(buttons.RightButton), pointer(buttons.LeftButton)
    canvas.mousePressEvent(widget, right)
    assert widget.drag is None
    canvas.mousePressEvent(widget, left)
    canvas.mouseMoveEvent(widget, right)
    canvas.mouseReleaseEvent(widget, right)
    widget.remember.assert_not_called()
    pan.assert_not_called()
    canvas.mouseMoveEvent(widget, pointer(buttons.LeftButton, 18))
    canvas.mouseReleaseEvent(widget, left)
    pan.assert_called_once_with("start", 10, 0)
    widget.remember.assert_called_once()
    canvas.wheelEvent(widget, right)
    widget.step.assert_called_once_with(1)


def test_secondary_click_cannot_rotate_snap_or_reset_room():
    room = handlers("sense", "Room3D", room3d=SimpleNamespace(YAWS=[0], snap_yaw=lambda _: 2))
    widget = Mock(yaw=1, drag=None)
    right, left = pointer(buttons.RightButton), pointer(buttons.LeftButton)
    room.mousePressEvent(widget, right)
    assert widget.drag is None
    room.mousePressEvent(widget, left)
    room.mouseMoveEvent(widget, pointer(buttons.RightButton, 18))
    room.mouseReleaseEvent(widget, right)
    room.mouseDoubleClickEvent(widget, right)
    assert widget.yaw == 1 and widget.drag is not None
    room.mouseMoveEvent(widget, pointer(buttons.LeftButton, 18))
    assert widget.yaw > 1
    room.mouseReleaseEvent(widget, left)
    assert widget.yaw == 2 and widget.drag is None
    room.mouseDoubleClickEvent(widget, left)
    assert widget.yaw == 0
