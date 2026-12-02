"""A Qt surface for tools explicitly registered with the app."""
from . import plugins, radio_snapshot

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


def build(win, registry):
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtGui import QColor, QPainter
    from PyQt6.QtWidgets import QCheckBox, QLabel, QVBoxLayout, QWidget

    class Plot(QWidget):
        points = ()

        def paintEvent(self, event):
            painter = QPainter(self)
            painter.setPen(QColor(win.feature_colour()))
            for x, y in self.points:
                painter.drawLine(x, self.height() - 1, x, self.height() - 1 - y)
            painter.end()

    class Panel(QWidget):
        def hideEvent(self, event):
            for check, *_ in rows.values():
                check.setChecked(False)
            super().hideEvent(event)

    panel = Panel()
    layout = QVBoxLayout(panel)
    rows, sessions = {}, {}
    manifests = {manifest.id: manifest for manifest in registry.manifests()}
    note = QLabel("Registered tools receive the readings listed below. The supported API offers no radio controls. "
                  "Only load Python code you trust.")
    note.setWordWrap(True)
    layout.addWidget(note)
    timer = QTimer(panel)
    timer.setInterval(1000)

    def toggle(identifier, enabled):
        check, status, plot = rows[identifier]
        try:
            if enabled:
                sessions[identifier] = registry.open(identifier)
                refresh()
                timer.start()
            else:
                session = sessions.pop(identifier, None)
                if session is not None:
                    session.close()
                status.setText("Off")
                plot.hide()
        except plugins.PluginError as error:
            check.setChecked(False)
            status.setText(str(error))
        if not sessions:
            timer.stop()

    def refresh():
        reads = {name for identifier in sessions for name in manifests[identifier].reads}
        values = collect(win, reads)
        for identifier, session in tuple(sessions.items()):
            check, status, plot = rows[identifier]
            try:
                frame = session.render(values, win.theme)
            except plugins.PluginError as error:
                check.setChecked(False)
                status.setText(str(error))
                continue
            status.setText(frame.panel.readout + "\n" + frame.really)
            plot.points = frame.panel.columns
            plot.setVisible(bool(plot.points))
            plot.update()

    timer.timeout.connect(refresh)
    for identifier, manifest in manifests.items():
        check = QCheckBox(manifest.name)
        check.setAccessibleDescription(", ".join(plugins.READINGS[name] for name in manifest.reads))
        status = QLabel("Off")
        status.setTextFormat(Qt.TextFormat.PlainText)
        status.setWordWrap(True)
        plot = Plot()
        plot.setFixedHeight(48)
        plot.hide()
        rows[identifier] = check, status, plot
        check.toggled.connect(lambda enabled, key=identifier: toggle(key, enabled))
        layout.addWidget(check)
        if manifest.reads:
            reads = QLabel(", ".join(plugins.READINGS[name] for name in manifest.reads))
            reads.setWordWrap(True)
            layout.addWidget(reads)
        layout.addWidget(status)
        layout.addWidget(plot)
    return panel
