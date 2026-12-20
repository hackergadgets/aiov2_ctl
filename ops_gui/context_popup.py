"""Explicit choices for Ops context menus. Other Qt menus keep their native behaviour."""
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtWidgets import QMenu


class ContextMenu(QMenu):
    """A second context click must never select the action under the pointer."""

    def event(self, event):
        kind = event.type()
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick,
                    QEvent.Type.MouseButtonRelease):
            # Qt can activate a highlighted action on release regardless of button.
            # Leave clicks outside the popup to Qt's normal dismissal handling.
            if event.button() != Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
                event.accept()
                return True
        return super().event(event)
