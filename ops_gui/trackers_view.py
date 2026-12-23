"""The Trackers list on the Bluetooth page (#474): item trackers heard by the scan that is already running."""
from ops_agent import trackers

COLUMNS = ("What it says it is", "Its owner", "Near you", "Signal", "Address")


def cells(row):
    signal = f"{row['rssi']:.0f} dBm" if row["rssi"] is not None else "-"
    return row["label"], trackers.STATE_TEXT[row["state"]], trackers.near_text(row), signal, row["addr"]


def build_view():
    from PyQt6.QtWidgets import QAbstractItemView, QHeaderView, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

    class View(QWidget):
        def __init__(self):
            super().__init__()
            lay = QVBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(4)
            self.head = QLabel("Start the scan to look for trackers near you.")
            self.head.setWordWrap(True)
            self.head.setStyleSheet("font-size: 13pt; font-weight: bold;")
            self.table = QTableWidget(0, len(COLUMNS))
            self.table.setMinimumHeight(90)
            self.table.setAccessibleName("Trackers near you")
            self.table.setHorizontalHeaderLabels(COLUMNS)
            self.table.verticalHeader().setVisible(False)
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            for c in range(len(COLUMNS)):
                self.table.horizontalHeader().setSectionResizeMode(
                    c, QHeaderView.ResizeMode.ResizeToContents if c else QHeaderView.ResizeMode.Stretch)
            self.help = QLabel(trackers.CAUTION + "\n" + trackers.WHAT_TO_DO)
            self.help.setWordWrap(True)
            self.help.setStyleSheet("font-size: 11pt;")
            lay.addWidget(self.head)
            lay.addWidget(self.table, 1)
            lay.addWidget(self.help)

        def show_rows(self, rows):
            self.head.setText(trackers.summary(rows))
            self.table.setRowCount(len(rows))
            for r, row in enumerate(rows):
                for c, text in enumerate(cells(row)):
                    item = self.table.item(r, c)
                    if item is None:
                        item = QTableWidgetItem()
                        self.table.setItem(r, c, item)
                    item.setText(text)
                    item.setToolTip("Read from: " + row["basis"])

    return View()
