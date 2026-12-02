"""A Qt surface for tools explicitly registered with the app."""
from . import data, plugins, radio_snapshot

_SOURCE_FOR = {
    "sdr_noise_floor_db": "sdr", "gps_satellites": "gps", "wifi_networks": "wifi",
    "bluetooth_devices": "bt", "mesh_nodes": "mesh",
}


def collect(win, reads):
    """Translate held snapshots into the scalar names supported by the plugin API."""
    keys = tuple(dict.fromkeys(_SOURCE_FOR[name] for name in reads))
    snapshot = radio_snapshot.capture(win, include=keys)
    values = {}
    for name in reads:
        data = snapshot[_SOURCE_FOR[name]]["data"]
        if name == "sdr_noise_floor_db":
            values[name] = data.get("floor")
        elif name == "gps_satellites":
            values[name] = len(data.get("sats", ())) if data.get("present") else None
        elif name == "wifi_networks":
            heard = radio_snapshot.wifi_heard(data.get("survey_aps"), data.get("networks"))
            values[name] = len(heard) if data.get("present") else None
        elif name == "bluetooth_devices":
            values[name] = len(data.get("devices", ())) if data.get("present") else None
        else:
            nodes = data.get("node_info")
            values[name] = len(nodes) if nodes is not None else None
    return values


_SETTINGS_KEY = "registered_tools"


def preferences(raw, known):
    """Return display order and enabled IDs, tolerating old or malformed settings."""
    raw = raw if isinstance(raw, dict) else {}
    order = raw.get("order")
    enabled = raw.get("enabled")
    order = order if isinstance(order, list) else []
    enabled = enabled if isinstance(enabled, list) else []
    order = list(dict.fromkeys(identifier for identifier in order if isinstance(identifier, str) and identifier in known))
    order.extend(identifier for identifier in known if identifier not in order)
    return order, {identifier for identifier in enabled if isinstance(identifier, str) and identifier in known}


def build(win, registry):
    from PyQt6.QtCore import QSignalBlocker, Qt, QTimer
    from PyQt6.QtGui import QColor, QPainter
    from PyQt6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

    class Plot(QWidget):
        points = ()

        def paintEvent(self, event):
            painter = QPainter(self)
            painter.setPen(QColor(win.feature_colour()))
            for x, y in self.points:
                painter.drawLine(x, self.height() - 1, x, self.height() - 1 - y)
            painter.end()

    class Panel(QWidget):
        def showEvent(self, event):
            super().showEvent(event)
            for identifier in order:
                if identifier in enabled:
                    start(identifier)
            refresh()

        def hideEvent(self, event):
            for identifier in tuple(sessions):
                stop(identifier)
            timer.stop()
            super().hideEvent(event)

    panel = Panel()
    layout = QVBoxLayout(panel)
    rows, sessions = {}, {}
    manifests = {manifest.id: manifest for manifest in registry.manifests()}
    order, enabled = preferences(data.load_settings().get(_SETTINGS_KEY), manifests)
    note = QLabel("Registered tools receive the readings listed below. The supported API cannot switch radios, "
                  "tune or send anything. It is not a security boundary. Only load Python code you trust.")
    note.setWordWrap(True)
    layout.addWidget(note)
    notice = QLabel()
    notice.setWordWrap(True)
    notice.setAccessibleName("Registered tool settings status")
    layout.addWidget(notice)
    timer = QTimer(panel)
    timer.setInterval(1000)

    def save(new_order, new_enabled):
        current = data.load_settings()
        old = current.get(_SETTINGS_KEY)
        old = old if isinstance(old, dict) else {}

        def absent(key):
            values = old.get(key)
            if not isinstance(values, list):
                return []
            return list(dict.fromkeys(value for value in values if isinstance(value, str) and value not in manifests))

        current[_SETTINGS_KEY] = {
            "order": new_order + absent("order"),
            "enabled": [identifier for identifier in new_order if identifier in new_enabled] + absent("enabled"),
        }
        saved = data.save_settings(current)
        notice.setText("" if saved else "Could not confirm that the registered tool settings were saved.")
        return saved

    def start(identifier):
        if identifier in sessions:
            return
        try:
            sessions[identifier] = registry.open(identifier)
        except plugins.PluginError as error:
            rows[identifier][2].setText(str(error))
        if sessions:
            timer.start()

    def stop(identifier):
        _row, _check, status, plot, _up, _down = rows[identifier]
        session = sessions.pop(identifier, None)
        status.setText("Enabled when this page is open" if identifier in enabled else "Off")
        plot.hide()
        if session is not None:
            try:
                session.close()
            except plugins.PluginError as error:
                status.setText(str(error))
        if not sessions:
            timer.stop()

    def toggle(identifier, checked):
        check = rows[identifier][1]
        updated = set(enabled)
        (updated.add if checked else updated.discard)(identifier)
        if not save(order, updated):
            with QSignalBlocker(check):
                check.setChecked(identifier in enabled)
            return
        enabled.clear()
        enabled.update(updated)
        if checked and panel.isVisible():
            start(identifier)
            refresh()
        else:
            stop(identifier)

    def arrange():
        for index, identifier in enumerate(order):
            row, _check, _status, _plot, up, down = rows[identifier]
            layout.removeWidget(row)
            layout.addWidget(row)
            up.setEnabled(index > 0)
            down.setEnabled(index + 1 < len(order))

    def move(identifier, direction):
        index = order.index(identifier)
        target = index + direction
        if 0 <= target < len(order):
            updated = list(order)
            updated[index], updated[target] = updated[target], updated[index]
            if save(updated, enabled):
                order[:] = updated
                arrange()

    def refresh():
        if not sessions:
            return
        reads = {name for identifier in sessions for name in manifests[identifier].reads}
        values = collect(win, reads)
        for identifier, session in tuple(sessions.items()):
            _row, _check, status, plot, _up, _down = rows[identifier]
            try:
                frame = session.render(values, win.theme)
            except plugins.PluginError as error:
                stop(identifier)
                status.setText(str(error))
                continue
            status.setText(frame.panel.readout + "\n" + frame.really)
            plot.points = frame.panel.columns
            plot.setVisible(bool(plot.points))
            plot.update()

    timer.timeout.connect(refresh)
    for identifier, manifest in manifests.items():
        row = QWidget()
        row_layout = QVBoxLayout(row)
        title = QHBoxLayout()
        row_layout.addLayout(title)
        check = QCheckBox(manifest.name)
        readings = ", ".join(plugins.READINGS[name] for name in manifest.reads) or "No readings"
        check.setAccessibleDescription(readings)
        check.setChecked(identifier in enabled)
        title.addWidget(check, 1)
        up, down = QPushButton("↑"), QPushButton("↓")
        for control, direction, label in ((up, -1, "up"), (down, 1, "down")):
            control.setAccessibleName(f"Move {manifest.name} {label}")
            control.setToolTip(f"Move {label}")
            control.clicked.connect(lambda _checked=False, key=identifier, step=direction: move(key, step))
            title.addWidget(control)
        declared = QLabel(readings)
        declared.setWordWrap(True)
        row_layout.addWidget(declared)
        status = QLabel("Enabled when this page is open" if identifier in enabled else "Off")
        status.setTextFormat(Qt.TextFormat.PlainText)
        status.setWordWrap(True)
        plot = Plot()
        plot.setFixedHeight(48)
        plot.hide()
        rows[identifier] = row, check, status, plot, up, down
        check.toggled.connect(lambda checked, key=identifier: toggle(key, checked))
        row_layout.addWidget(status)
        row_layout.addWidget(plot)
    arrange()
    return panel
