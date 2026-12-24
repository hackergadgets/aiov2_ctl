"""Shared pixel dialogs using the app's card skin, fonts and button sounds.

The specs can be inspected without Qt or a display. All kinds share the same modal shell.
"""
from collections import namedtuple

Button = namedtuple("Button", "label value")
MenuOption = namedtuple("MenuOption", "label value cur bad", defaults=(False, False))
DialogSpec = namedtuple("DialogSpec", "buttons default_index reject_value")


def confirm_spec(yes="Yes", no="Cancel", default="no"):
    """Cancel sits on the left and takes focus by default. Explicit Yes defaults remain supported."""
    buttons = [Button(no, False), Button(yes, True)]
    return DialogSpec(buttons, 1 if default == "yes" else 0, reject_value=False)


def alert_spec(ok="OK"):
    """A one-button notice. Enter or Escape both close it."""
    return DialogSpec([Button(ok, True)], 0, reject_value=True)


def menu_spec(options, cancel="Cancel"):
    """Options are MenuOption instances (or label/value pairs); closing returns None."""
    buttons = [MenuOption(*option) for option in options]
    default = next((i for i, option in enumerate(buttons) if option.cur), 0)
    buttons.append(Button(cancel, None))
    return DialogSpec(buttons, default, reject_value=None)


def prompt_spec(ok="OK", cancel="Cancel"):
    """The affirmative button returns the entered text, including an empty string."""
    return DialogSpec([Button(cancel, None), Button(ok, True)], 1, reject_value=None)


def opaque_panel(dialog):
    """Back translucent card skins with a solid, theme-matched dialog surface."""
    from PyQt6.QtCore import Qt
    from . import style

    colours = style.TOKENS[style.theme()]
    dialog.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
    dialog.setObjectName("opsModal")
    dialog.setStyleSheet(f"QDialog#opsModal {{ background-color: {colours['card']}; color: {colours['text']}; }}")


def _run(parent, text, title, spec, *, vertical=False, entry=None, masked=False, image=None, text_width=260, notes=False, scroll_text=False):
    """Build and run the dialog for a spec, returning its selected value or entered text."""
    from PyQt6.QtCore import Qt, QEvent, QObject, QPoint
    from PyQt6.QtGui import QImage, QPixmap
    from PyQt6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
                                 QPushButton, QScrollArea, QVBoxLayout, QWidget)
    from . import focusnav, style

    dlg = QDialog(parent)
    if title:
        dlg.setWindowTitle(title)
    dlg.setModal(True)
    dlg.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
    opaque_panel(dlg)

    outer = QVBoxLayout(dlg)
    outer.setContentsMargins(0, 0, 0, 0)
    card = QFrame(dlg)
    card.setObjectName("card")
    outer.addWidget(card)

    lay = QVBoxLayout(card)
    lay.setContentsMargins(20, 18, 20, 16)
    lay.setSpacing(14)
    if title:
        head = QLabel(title, card)
        head.setObjectName("title")
        head.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(head)
    if notes:
        from PyQt6.QtWidgets import QPlainTextEdit
        # Keep the action row visible even with long change titles on a short screen.
        area = dlg.screen().availableGeometry()
        body = QPlainTextEdit(card)
        body.setPlainText(text)
        body.setReadOnly(True)
        body.setMinimumWidth(min(600, max(240, area.width() - 100)))
        body.setFixedHeight(min(340, max(88, area.height() - 200)))
        lay.addWidget(body)
    elif text and scroll_text:
        from PyQt6.QtWidgets import QPlainTextEdit
        body = QPlainTextEdit(card)
        body.setReadOnly(True)
        body.setPlainText(text)
        screen = dlg.screen().availableGeometry()
        body.setFixedSize(min(540, max(180, screen.width() - 80)),
                          min(260, max(96, screen.height() - 180)))
        lay.addWidget(body)
    elif text:
        body = QLabel(text, card)
        body.setTextFormat(Qt.TextFormat.PlainText)
        body.setWordWrap(True)
        if text_width > 260:
            text_width = min(text_width, max(260, dlg.screen().availableGeometry().width() - 64))
        body.setMinimumWidth(text_width)
        lay.addWidget(body)

    field = None
    controls = []
    if entry is not None:
        field = QLineEdit(entry, card)
        if masked:
            field.setEchoMode(QLineEdit.EchoMode.Password)
        lay.addWidget(field)
        controls.append(field)

    if image is not None:
        pixmap = QPixmap.fromImage(image) if isinstance(image, QImage) else image
        available = dlg.screen().availableGeometry().size()
        # Leave room for the title, caption and close button. Keep QR edges crisp.
        limit = available * 0.7
        if pixmap.width() > limit.width() or pixmap.height() > limit.height():
            pixmap = pixmap.scaled(limit, Qt.AspectRatioMode.KeepAspectRatio,
                                   Qt.TransformationMode.FastTransformation)
        picture = QLabel(card)
        picture.setPixmap(pixmap)
        picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(picture)

    scroll = None
    if vertical:
        scroll = QScrollArea(card)
        scroll.setWidgetResizable(True)
        scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        panel = QWidget()
        scroll.setWidget(panel)
        row = QVBoxLayout(panel)
        lay.addWidget(scroll)
    else:
        row = QHBoxLayout()
        row.addStretch(1)
        lay.addLayout(row)
    row.setSpacing(10)
    chosen = {"value": spec.reject_value}
    default_btn = None
    colours = style.TOKENS[style.theme()]
    for i, b in enumerate(spec.buttons):
        btn = QPushButton(b.label, card)
        if isinstance(b, MenuOption):
            btn.setProperty("cur", b.cur)
            btn.setProperty("bad", b.bad)
            if b.bad or b.cur:
                colour = colours["toast_hot" if b.bad else "toast_good"]
                btn.setStyleSheet(f"QPushButton {{ color: {colour}; }}")

        def choose(_checked=False, value=b.value):
            chosen["value"] = field.text() if field is not None and value is True else value
            dlg.accept()

        btn.clicked.connect(choose)
        if i == spec.default_index:
            btn.setDefault(True)
            default_btn = btn
        row.addWidget(btn)
        controls.append(btn)

    class Navigation(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Type.FocusIn and scroll is not None:
                scroll.ensureWidgetVisible(obj)
            if event.type() != QEvent.Type.KeyPress:
                return False
            if event.modifiers() not in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier):
                return False
            direction = {Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down",
                         Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right"}.get(event.key())
            if direction:
                if obj is field and focusnav.passes_through("line", direction):
                    return False
                candidates = []
                for widget in controls:
                    if widget.isEnabled() and widget.isVisible():
                        at = widget.mapTo(dlg, QPoint())
                        candidates.append((widget, (at.x(), at.y(), widget.width(), widget.height())))
                target = focusnav.dialog_target(obj, candidates, direction)
                if target is not None:
                    target.setFocus()
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if not event.isAutoRepeat():
                    (default_btn if obj is field else obj).click()
                return True
            return False

    navigation = Navigation(dlg)
    for widget in controls:
        widget.installEventFilter(navigation)
    dlg.rejected.connect(lambda: chosen.update(value=spec.reject_value))
    try:
        style.crisp_fonts(dlg)
    except Exception:
        pass
    if field is not None:
        field.setFocus()
        field.selectAll()
    elif default_btn is not None:
        default_btn.setFocus()
    try:
        dlg.exec()
    finally:
        for widget in controls:
            widget.removeEventFilter(navigation)
        dlg.deleteLater()
    return chosen["value"]


def confirm_update(parent, text):
    """Review the pending changes before authorising the update."""
    return bool(_run(parent, text, "Review update", confirm_spec("Update now"), notes=True))


def confirm(parent, text, title=None, yes="Yes", no="Cancel", default="no", *, scroll_text=False,
            text_width=260):
    """Ask a yes/no question. Escape or closing returns False."""
    return bool(_run(parent, text, title, confirm_spec(yes, no, default), scroll_text=scroll_text,
                     text_width=text_width))


def which(parent, text, title, options, no="No", *, text_width=420):
    """A question with more than one yes, as label and value pairs. No, Escape and closing return None."""
    spec = DialogSpec([Button(no, None), *(Button(*option) for option in options)], 0, reject_value=None)
    return _run(parent, text, title, spec, text_width=text_width)


def info(parent, text, title=None, ok="OK", *, text_width=260):
    """Show a one-button notice and return once it is closed."""
    _run(parent, text, title, alert_spec(ok), text_width=text_width)


# Existing callers use alert for the same kind of notice.
alert = info


def menu(parent, options, title=None, text="", cancel="Cancel"):
    """Choose an option's value, or None on cancellation."""
    return _run(parent, text, title, menu_spec(options, cancel), vertical=True)


def prompt(parent, text, title=None, initial="", ok="OK", cancel="Cancel"):
    """Return the entered text, or None on cancellation."""
    return _run(parent, text, title, prompt_spec(ok, cancel), entry=initial)


def secret(parent, text, title=None, initial="", ok="OK", cancel="Cancel"):
    """Like prompt, with the entered characters masked."""
    return _run(parent, text, title, prompt_spec(ok, cancel), entry=initial, masked=True)


def picture(parent, image, title=None, text="", ok="Close"):
    """Show a QPixmap or QImage, including a ready-rendered QR code."""
    _run(parent, text, title, alert_spec(ok), image=image)


qr = picture
