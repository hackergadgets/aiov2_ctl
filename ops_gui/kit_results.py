"""The end of a kit test: what happened, and one plain next step, in the middle of the window.

One button is filled, the one to press: Close when nothing failed, Prepare report when something did. The focus ring is
separate, and neither needs the depth look."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from . import ace_controls, style

WIDTH, KEY_W, KEY_H = 880, 240, 52
ORDER = {"fail": 0, "skip": 1, "pass": 2}
MARK = {"fail": ("FAIL", "toast_hot"), "skip": ("SKIP", "muted"), "pass": ("PASS", "toast_good")}


def heading(results, early=False):
    failed = sum(r["state"] == "fail" for r in results)
    if failed:
        return f"{failed} check{'' if failed == 1 else 's'} failed"
    if early:
        return "Test ended early"
    return "All checks passed" if all(r["state"] == "pass" for r in results) else "No checks failed"


def advice(results):
    if any(r["state"] == "fail" for r in results):
        return "Press Prepare report to see what went wrong and share it."
    return "There is nothing else to do. Press Close."


class Short(QLabel):
    """One line that ends in dots when it does not fit, rather than widening the window."""

    def __init__(self, text, parent):
        super().__init__(parent)
        self.whole = text
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(self.whole, Qt.TextElideMode.ElideRight, self.width()))


class Results(QWidget):
    def __init__(self, parent, results, summary, early, saved, close, report, works):
        super().__init__(parent)
        self.results = sorted(results, key=lambda r: ORDER[r["state"]])
        self.failed = any(r["state"] == "fail" for r in results)
        column = QVBoxLayout(self)
        column.setContentsMargins(12, 8, 12, 8)
        column.setSpacing(8)
        self.lines = []
        for text, size in ((heading(results, early), 32), (summary, 16)):
            self.lines.append((self.words(text), size))
            column.addWidget(self.lines[-1][0])
        self.rows = QWidget(self)
        column.addWidget(self.rows)
        self.lines.append((self.words(advice(results) + ("" if saved else " The results could not be saved.")), 16))
        column.addWidget(self.lines[-1][0])
        self.close_key, self.report_key, self.works_key = (
            ace_controls.DepthButton(t, self) for t in ("Close", "Prepare report", "What works"))
        self.works_key.setAccessibleName("What works on my kit")
        self.works_key.setToolTip("What works on my kit")
        self.works_key.clicked.connect(works)
        self.close_key.clicked.connect(close)
        self.report_key.clicked.connect(report)
        self.primary, self.other = ((self.report_key, self.close_key) if self.failed else (self.close_key, self.report_key))
        self.buttons = (self.other, self.primary, self.works_key)
        keys = QHBoxLayout()
        keys.setProperty("aceCassette", False)                  # two separate keys, never one joined strip
        keys.setSpacing(16)
        keys.addStretch(1)
        for key in (self.works_key, self.other, self.primary):  # what to press is always on the right
            key.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            key.setProperty("aceFixed", True)
            key.setFixedSize(KEY_W, KEY_H)
            keys.addWidget(key)
        keys.addStretch(1)
        column.addLayout(keys)

    def words(self, text):
        label = QLabel(text, self)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        return label

    def font_of(self, size):
        font = QApplication.font() if style.spectral_on() else style.pixel_font(size)
        font.setPixelSize(size)
        return font

    def dress(self, label, size, colour):
        label.setFont(self.font_of(size))
        label.setStyleSheet(f"font-size: {size}px; color: {colour};")

    def lay_out(self, wide, high):
        """Fit the window: big rows with whole reasons when there is room, then smaller, then one short line each."""
        t = style.TOKENS[style.theme()]
        for label, size in self.lines:
            self.dress(label, size, t["text"])
        for key in self.buttons:
            main = key is self.primary
            key.setProperty(ace_controls.TONE_PROPERTY, None if main else "plain")
            key.setFont(self.font_of(24))
            fill, ink = (t["accent"], style.readable_text(t["accent"])) if main else (t["card"], t["text"])
            tall = KEY_H if style.DEPTH_CONTROLS else KEY_H - 4        # the flat border is outside this height
            sheet = f"font-size: 24px; min-height: {tall}px; max-height: {tall}px; padding: 0px 6px;"
            if not style.DEPTH_CONTROLS:
                sheet = (f"QPushButton {{ {sheet} background: {fill}; color: {ink}; border-image: none; "
                         f"border: 2px solid {fill if main else t['muted']}; }}"
                         f"QPushButton:focus {{ border: 4px solid {t['text']}; min-height: {tall - 4}px; max-height: {tall - 4}px; }}")
            key.setStyleSheet(sheet)
            key.setFixedHeight(KEY_H)
            key.setFixedWidth(min(KEY_W, (wide - 24 - 2 * 16) // len(self.buttons)))
        self.setFixedWidth(wide)
        for size, whole in ((24, True), (16, True), (16, False)):
            self.fill(size, whole, t)
            self.setFixedHeight(self.layout().heightForWidth(wide))
            if self.height() <= high:
                break

    def fill(self, size, whole, t):
        old, self.rows = self.rows, QWidget(self)
        grid = QGridLayout(self.rows)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4 if whole else 2)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        full = [r for r in self.results if r["state"] != "pass"] if whole else []
        half = self.results[len(full):]
        for row, r in enumerate(full):
            self.mark(grid, r, row, 0, size, t)
            label = QLabel(f"{r['title']}: {r['detail']}", self.rows)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            self.dress(label, size, t["text"])
            grid.addWidget(label, row, 1, 1, 3)
        down = (len(half) + 1) // 2
        for i, r in enumerate(half):
            row, side = len(full) + i % down, i // down * 2
            self.mark(grid, r, row, side, size, t)
            label = Short(r["title"] + (f": {r['detail']}" if r["state"] != "pass" else ""), self.rows)
            self.dress(label, size, t["text"])
            label.setFixedHeight(label.fontMetrics().height())
            grid.addWidget(label, row, side + 1)
        self.layout().replaceWidget(old, self.rows)
        old.hide()
        old.deleteLater()
        self.rows.show()

    def mark(self, grid, r, row, column, size, t):
        word, colour = MARK[r["state"]]
        label = QLabel(word, self.rows)
        self.dress(label, size, t[colour])
        grid.addWidget(label, row, column, Qt.AlignmentFlag.AlignTop)
