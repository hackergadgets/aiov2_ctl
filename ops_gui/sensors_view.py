"""The rtl_433 Sensors screen: every device heard, its last values and a short history.

Shown inside the 'sensors' decoder card in place of the plain text log. The data lives in an
ops_agent.sensors433.SensorTracker (grouped by model, id and channel; names and pins persisted by its
SensorStore); this module only draws it. Driven with the trackball and keys on the uConsole: arrows move
through the device table, R renames the selected device, P pins or unpins it. No tap targets.

Credit: the idea of a Sensors screen built on rtl_433 comes from Spectral's radio hub by Stephen Paul
(https://github.com/stephenbuildsstuff/spectral, MIT licence).
"""

from copy import copy

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QPolygonF
from PyQt6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QListWidget,
                             QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ops_agent import sensors433

from . import style

COLUMNS = ("Device", "Ch", "Last values", "Heard", "Count")
REFRESH_MS = 2000
HISTORY_ROWS = 12                 # newest readings listed in the detail pane


def device_label(row):
    """'* Garden' for a pinned device, the plain name otherwise."""
    return ("* " if row["pinned"] else "") + row["name"]


def numeric_fields(device):
    """Fields of a device that have at least one numeric reading, in name order."""
    if device is None:
        return []
    return sorted(f for f in device.last if device.series(f))


def history_lines(device, limit=HISTORY_ROWS, now=None):
    """Newest first: '12s ago  Temperature 21.4 °C, Humidity 55 %'."""
    if device is None:
        return []
    now = device.last_seen if now is None else now
    out = []
    for t, values in list(device.history)[-limit:][::-1]:
        text = ", ".join(sensors433.format_value(f, v) for f, v in sorted(values.items())) or "heard"
        out.append("%s  %s" % (sensors433.age_text(max(0.0, now - t)), text))
    return out


def spark_points(series, width, height, pad=2):
    """Scale [(t, v)] into widget points, oldest on the left. A flat series sits on the middle line."""
    if len(series) < 2 or width <= 2 * pad or height <= 2 * pad:
        return []
    values = [v for _, v in series]
    lo, hi = min(values), max(values)
    span = hi - lo
    step = (width - 2 * pad) / (len(series) - 1)
    pts = []
    for i, v in enumerate(values):
        frac = 0.5 if span == 0 else (v - lo) / span
        pts.append((pad + i * step, height - pad - frac * (height - 2 * pad)))
    return pts


class Sparkline(QWidget):
    """One small line chart for one numeric field, with its label, range and newest value."""

    def __init__(self, theme, parent=None):
        super().__init__(parent)
        self.theme = theme
        self.label = ""
        self.series = []
        self.setMinimumHeight(30)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def set_series(self, field, series):
        self.label = sensors433.format_value(field, series[-1][1]) if series else field
        self.series = series
        if series:
            lo, hi = min(v for _, v in series), max(v for _, v in series)
            self.setToolTip("%s: %.1f to %.1f over %d readings" % (field, lo, hi, len(series)))
        self.update()

    def paintEvent(self, _):
        t = style.TOKENS[self.theme()]
        p = QPainter(self)
        p.setPen(QColor(t["muted"]))
        label_w = min(170, self.width() // 2)
        p.drawText(QRectF(0, 0, label_w, self.height()), int(Qt.AlignmentFlag.AlignVCenter), self.label)
        pts = spark_points(self.series, self.width() - label_w - 4, self.height())
        if pts:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setPen(QColor(t["accent"]))
            p.drawPolyline(QPolygonF([QPointF(label_w + 4 + x, y) for x, y in pts]))
        p.end()


class SensorsView(QWidget):
    """Device table on the left, detail (sparklines and history) for the selected device on the right."""

    def __init__(self, tracker, theme=lambda: "dark", ask_name=None, parent=None):
        super().__init__(parent)
        self.tracker = tracker
        self.theme = theme
        self.ask_name = ask_name or self._ask_name
        self.first_selection = True
        self.keys = []                       # device key for each table row
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setDefaultSectionSize(24)
        head = self.table.horizontalHeader()
        for col, mode in enumerate((QHeaderView.ResizeMode.Interactive, QHeaderView.ResizeMode.ResizeToContents,
                                    QHeaderView.ResizeMode.Stretch, QHeaderView.ResizeMode.ResizeToContents,
                                    QHeaderView.ResizeMode.ResizeToContents)):
            head.setSectionResizeMode(col, mode)
        self.table.setColumnWidth(0, 200)
        self.table.itemSelectionChanged.connect(self.show_detail)
        self.table.installEventFilter(self)
        lay.addWidget(self.table, 3)

        side = QWidget()
        side.setMinimumWidth(280)
        side.setMaximumWidth(420)
        col = QVBoxLayout(side)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        self.title = QLabel("No sensors heard yet")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setWordWrap(True)
        col.addWidget(self.title)
        self.hint = QLabel("R rename  P pin")
        self.hint.setWordWrap(True)
        col.addWidget(self.hint)
        self.sparks_box = QVBoxLayout()
        self.sparks_box.setSpacing(0)
        col.addLayout(self.sparks_box)
        self.sparks = []
        self.history = QListWidget()
        self.history.setWordWrap(True)
        self.history.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.history.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.history.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.history.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.detail_key = None
        self.history_samples = ()
        col.addWidget(self.history, 1)
        lay.addWidget(side, 2)

        self.timer = QTimer(self)
        self.timer.setInterval(REFRESH_MS)
        self.timer.timeout.connect(self.tick)
        self.recolour()
        self.refresh()

    # data ------------------------------------------------------------------------------------------
    def selected_key(self):
        row = self.table.currentRow()
        return self.keys[row] if 0 <= row < len(self.keys) else None

    def tick(self):
        self.tracker.age_out()
        self.refresh()

    def refresh(self):
        keep = self.selected_key()
        rows = self.tracker.rows()
        t = style.TOKENS[self.theme()]
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        self.keys = [r["key"] for r in rows]
        for i, r in enumerate(rows):
            channel = r["key"].split("|")[2]
            cells = (device_label(r), channel, ", ".join(r["values"]), r["age"], str(r["count"]))
            for c, text in enumerate(cells):
                item = self.table.item(i, c)
                if item is None:
                    item = QTableWidgetItem()
                    self.table.setItem(i, c, item)
                if item.text() != text:
                    item.setText(text)
                if c in (0, 2):
                    item.setToolTip(text)
                item.setForeground(QColor(t["muted"] if r["stale"] else t["text"]))
        if keep in self.keys:
            self.table.selectRow(self.keys.index(keep))
        elif self.keys and self.first_selection:
            self.table.selectRow(0)
            self.first_selection = False
        else:
            # An expired station's row can now belong to another device.
            # Keep R and P inactive until the user chooses a replacement.
            self.table.clearSelection()
            self.table.setCurrentCell(-1, -1)
        self.table.blockSignals(False)
        self.show_detail()

    def show_detail(self):
        key = self.selected_key()
        # The decoder thread can append to history while Qt is computing a series.
        with self.tracker.lock:
            device = self.tracker.devices.get(key)
            if device is not None:
                device = copy(device)
                device.history = tuple(device.history)
                device.last = device.last.copy()
                name = self.tracker.name(key)
        fields = numeric_fields(device)[:4]
        while len(self.sparks) > len(fields):
            spark = self.sparks.pop()
            self.sparks_box.removeWidget(spark)
            spark.hide()
            spark.deleteLater()
        if key != self.detail_key or device is None:
            self.history.clear()
            self.history_samples = ()
            self.detail_key = key
        if device is None:
            self.title.setText("No sensors heard yet" if not self.keys else "Pick a device")
            return
        bits = [name, device.model]
        if device.rssi is not None:
            bits.append("%.1f dB" % device.rssi)
        self.title.setText("  |  ".join(dict.fromkeys(bits)))
        for i, field in enumerate(fields):
            if i == len(self.sparks):
                spark = Sparkline(self.theme)
                self.sparks_box.addWidget(spark)
                self.sparks.append(spark)
            self.sparks[i].set_series(field, device.series(field))
        # Follow the selected packet, not its row number. Several packets can
        # have the same timestamp or values. The snapshot retains the original tuples.
        samples = device.history[-HISTORY_ROWS:][::-1]
        current = self.history.currentItem()
        selected = self.history.currentRow()
        moved = None
        if current is not None and current.isSelected() and 0 <= selected < len(self.history_samples):
            previous = self.history_samples[selected]
            moved = next((i for i, sample in enumerate(samples) if sample is previous), -1)
            top = self.history.visualItemRect(current).top()
        self.history_samples = samples
        lines = history_lines(device, now=self.tracker.clock())
        while self.history.count() > len(lines):
            self.history.takeItem(self.history.count() - 1)
        for index, text in enumerate(lines):
            item = self.history.item(index)
            if item is None:
                self.history.addItem(text)
            elif item.text() != text:
                item.setText(text)
        if moved is not None and moved != selected:
            self.history.setCurrentRow(moved)
            if moved >= 0:
                self.history.doItemsLayout()
                bar = self.history.verticalScrollBar()
                bar.setValue(bar.value() + self.history.visualItemRect(self.history.currentItem()).top() - top)

    # actions ---------------------------------------------------------------------------------------
    def _ask_name(self, current):
        text, ok = QInputDialog.getText(self, "Name this sensor", "Name (blank resets):", text=current)
        return text if ok else None

    def _save_hint(self, saved):
        if not saved:
            self.hint.setText("Save unconfirmed. Next edit retries.")
        elif self.tracker.store.save_conflict:
            self.hint.setText("Kept newer changes. Edit again to replace.")
        else:
            self.hint.setText("R rename  P pin")

    def rename(self):
        key = self.selected_key()
        if key is None:
            return False
        name = self.ask_name(self.tracker.name(key))
        if name is None:
            return False
        saved = self.tracker.store.set_name(key, name)
        self._save_hint(saved)
        self.refresh()
        return True

    def toggle_pin(self):
        key = self.selected_key()
        if key is None:
            return False
        saved = self.tracker.store.set_pinned(key, key not in self.tracker.store.pinned)
        self._save_hint(saved)
        self.refresh()
        return True

    def eventFilter(self, obj, event):
        if (obj is self.table and event.type() in (event.Type.ShortcutOverride, event.Type.KeyPress)
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and event.key() in (Qt.Key.Key_R, Qt.Key.Key_P) and self.selected_key() is not None):
            # Claim R before the main window's Refresh shortcut takes it.
            if event.type() == event.Type.ShortcutOverride:
                event.accept()
            elif not event.isAutoRepeat():
                if event.key() == Qt.Key.Key_R:
                    self.rename()
                else:
                    self.toggle_pin()
            return True
        return super().eventFilter(obj, event)

    # lifecycle -------------------------------------------------------------------------------------
    def start(self):
        self.refresh()
        self.timer.start()

    def stop(self):
        self.timer.stop()
        self.refresh()

    def recolour(self):
        t = style.TOKENS[self.theme()]
        sheet = ("QTableWidget,QListWidget{background:%s;color:%s;border:1px solid %s;gridline-color:%s;}"
                 "QTableWidget::item:selected{background:%s;color:%s;}"
                 "QHeaderView::section{background:%s;color:%s;border:0;padding:2px 4px;}"
                 % (t["field"], t["text"], t["border"], t["border"], t["accent"],
                    style.readable_text(t["accent"]), t["row"], t["muted"]))
        self.table.setStyleSheet(sheet)
        self.history.setStyleSheet(sheet)
        self.title.setStyleSheet("color:%s;font-weight:bold;" % t["text"])
        self.hint.setStyleSheet("color:%s;" % t["muted"])
        for spark in self.sparks:
            spark.update()
