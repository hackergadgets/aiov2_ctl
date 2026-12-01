"""
A small pixel confirm and alert, in place of the native QMessageBox.

The native box draws Qt's own look: rounded corners, the system font, none of the chamfer or Spleen the rest of
the app wears. These two carry the same look as every other card: a #card frame with the cut corners from skin.py,
the shared stylesheet, and the unsmoothed pixel font on the buttons (see docs/DESIGN.md).

The shape of a dialog (its buttons, which one Enter presses, and what a close returns) is pure, so it can be tested
without a screen. Qt is only touched inside confirm() and alert(), so the module imports cleanly headless.
"""
from collections import namedtuple

Button = namedtuple("Button", "label value")
# buttons: left to right. default_index: the one Enter presses and that takes focus, as QMessageBox highlights its
# default. reject_value: what a close or Escape returns, matching the native box (a confirm cancels to No).
DialogSpec = namedtuple("DialogSpec", "buttons default_index reject_value")


def confirm_spec(yes="Yes", no="No", default="no"):
    """A yes/no confirm. No sits left and Yes right, as the native Yes|No box orders them. `default` names the
    button Enter presses: "no" to match win.ask, "yes" to match a bare QMessageBox.question."""
    buttons = [Button(no, False), Button(yes, True)]
    return DialogSpec(buttons, 1 if default == "yes" else 0, reject_value=False)


def alert_spec(ok="OK"):
    """A one-button notice. Enter or Escape both close it and it returns nothing of note."""
    return DialogSpec([Button(ok, True)], 0, reject_value=True)


def _run(parent, text, title, spec):
    """Build and run the dialog for a spec, returning the chosen button's value."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout
    from . import style

    dlg = QDialog(parent)
    if title:
        dlg.setWindowTitle(title)
    dlg.setModal(True)
    dlg.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
    dlg.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)       # the cut corners show the window behind

    outer = QVBoxLayout(dlg)
    outer.setContentsMargins(0, 0, 0, 0)
    card = QFrame(dlg)
    card.setObjectName("card")                                          # picks up the chamfered skin and glass
    outer.addWidget(card)

    lay = QVBoxLayout(card)
    lay.setContentsMargins(20, 18, 20, 16)
    lay.setSpacing(14)
    if title:
        head = QLabel(title, card)
        head.setObjectName("title")                                     # Spleen, as card headlines are
        lay.addWidget(head)
    body = QLabel(text, card)                                           # plain body text stays the normal font
    body.setTextFormat(Qt.TextFormat.PlainText)
    body.setWordWrap(True)
    body.setMinimumWidth(260)
    lay.addWidget(body)

    row = QHBoxLayout()
    row.setSpacing(10)
    row.addStretch(1)
    chosen = {"value": spec.reject_value}
    default_btn = None
    for i, b in enumerate(spec.buttons):
        btn = QPushButton(b.label, card)

        def choose(_checked=False, value=b.value):
            chosen["value"] = value
            dlg.accept()

        btn.clicked.connect(choose)
        if i == spec.default_index:
            btn.setDefault(True)
            default_btn = btn
        row.addWidget(btn)
    lay.addLayout(row)

    dlg.rejected.connect(lambda: chosen.update(value=spec.reject_value))
    try:
        style.crisp_fonts(dlg)                                          # Spleen without smoothing, as elsewhere
    except Exception:
        pass
    if default_btn is not None:
        default_btn.setFocus()
    dlg.exec()
    return chosen["value"]


def confirm(parent, text, title=None, yes="Yes", no="No", default="no"):
    """Ask a yes/no question and return True for yes. `default` is the button Enter presses ("no" or "yes");
    a close or Escape cancels to False, as the native box does."""
    return bool(_run(parent, text, title, confirm_spec(yes, no, default)))


def alert(parent, text, title=None, ok="OK"):
    """Show a one-button notice and return once it is closed."""
    _run(parent, text, title, alert_spec(ok))
