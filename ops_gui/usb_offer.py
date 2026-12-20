"""The line a page shows when the part it needs is on the USB rail and the rail is off (#525).

A note that says plainly what needs the rail, and one button that asks the usual rail question (win.offer_rail,
which also says what switching the USB rail can drop). Nothing is asked when the page opens and nothing is switched
without a yes. After the button has been pressed once the page does not ask again; the note stays, and the offer
comes back only after the rail has been on and gone off again.
"""
from . import rail_links


def build(win, consumer, note, parent=None):
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QWidget

    class UsbOffer(QWidget):
        def __init__(self):
            super().__init__(parent)
            self.declined = False
            lay = QHBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(6)
            self.note = QLabel(note)
            self.note.setWordWrap(True)
            policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
            policy.setHeightForWidth(True)                # wraps to as many lines as a narrow card needs
            self.note.setSizePolicy(policy)
            self.note.setStyleSheet("font-size: 11pt; color: #f59f00;")
            self.button = QPushButton("Turn USB rail on")
            self.button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.button.clicked.connect(self.press)
            lay.addWidget(self.note, 1)
            lay.addWidget(self.button)
            self.timer = QTimer(self)                     # follows the rail while the page is showing
            self.timer.timeout.connect(self.refresh)
            self.timer.start(2000)
            self.refresh()

        def resizeEvent(self, event):
            # A narrow card (Sense's signal column at 1280x480) squeezes a wrapped line: ask for its full height.
            super().resizeEvent(event)
            self.fit_note()

        def fit_note(self):
            need = self.note.heightForWidth(self.note.width()) if self.note.isVisibleTo(self) else 0
            if need > 0 and need != self.note.minimumHeight():
                self.note.setMinimumHeight(need)

        def state(self):
            return rail_links.usb_offer_state(rail_links._rails(win), self.declined)

        def refresh(self):
            state = self.state()
            if not state:
                self.declined = False                     # on again: a later rail-off may offer once more
                self.note.setText(note)
            self.note.setVisible(bool(state))
            self.button.setVisible(state == "offer")
            self.fit_note()
            return state

        def press(self):
            if self.state() != "offer":
                return
            self.declined = True
            offer = getattr(win, "offer_rail", None)
            said = offer(consumer, "USB") if callable(offer) else ""
            if said:
                self.note.setText(said)
            self.refresh()

    return UsbOffer()
