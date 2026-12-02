"""Small Qt factories shared by the Ops panels."""


def no_focus_button(text, slot):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QPushButton

    button = QPushButton(text)
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    button.clicked.connect(slot)
    return button


def compact_card():
    from PyQt6.QtWidgets import QFrame, QVBoxLayout

    box = QFrame()
    box.setObjectName("card")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(10, 4, 10, 4)
    layout.setSpacing(3)
    return box, layout
