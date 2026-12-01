"""A user-owned IGA window with no connection to the app's radio handoff."""
import os
import sys

from . import iga, single_instance

ADDRESS_PREFIX = b"url "
MAX_MESSAGE = 4102


def serve_addresses(server, window, open_address):
    def connect():
        while server.hasPendingConnections():
            client = server.nextPendingConnection()
            client.setReadBufferSize(MAX_MESSAGE)

            def read(socket=client):
                if not socket.canReadLine():
                    if socket.bytesAvailable() >= MAX_MESSAGE:
                        socket.abort()
                    return
                message = bytes(socket.readLine(MAX_MESSAGE))
                if message.startswith(ADDRESS_PREFIX):
                    address = iga.external_address(message[len(ADDRESS_PREFIX):-1].decode("utf-8", "replace"))
                    if address:
                        open_address(address)
                single_instance.raise_window(window)
                socket.disconnectFromServer()

            client.readyRead.connect(read)
            client.disconnected.connect(client.deleteLater)
            read()

    server.newConnection.connect(connect)


def main(args):
    from PyQt6.QtCore import QLockFile, Qt
    from PyQt6.QtWidgets import QApplication, QMessageBox, QStatusBar, QVBoxLayout, QWidget
    from . import data, style

    address = iga.external_address(args[0]) if len(args) == 1 else None
    if args and (len(args) != 1 or address is None):
        print("Give IGA one HTTP or HTTPS address.", file=sys.stderr)
        return 2
    if os.geteuid() == 0 or not iga.wanted():
        print("Run IGA as a desktop user with the Browser feature enabled.", file=sys.stderr)
        return 1

    iga.prepare_app()
    application = QApplication([sys.argv[0]])
    application.setApplicationName("IGA browser")
    application.setDesktopFileName("iga-browser")
    name = single_instance.server_name() + "_iga"
    message = ADDRESS_PREFIX + address.encode("utf-8") + b"\n" if address else single_instance.RAISE_MESSAGE
    if single_instance.signal_existing(name, message=message):
        return 0

    folder = iga.user_folder()
    # Serialise startup so two launchers cannot both use the same Chromium profile.
    lock = QLockFile(os.path.join(folder, "standalone.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if single_instance.signal_existing(name, message=message):
            return 0
        QMessageBox.information(None, "IGA browser", "IGA is starting. Try opening the address again in a moment.")
        return 1
    server = single_instance.start_server(name)
    if server is None:
        QMessageBox.warning(None, "IGA browser", "Could not start the browser's local launcher.")
        return 1

    class BrowserWindow(QWidget):
        def closeEvent(self, event):
            page.stop()
            super().closeEvent(event)

    window = BrowserWindow()
    window.setWindowTitle("IGA browser")
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    window.settings = data.load_settings()
    system_dark = application.palette().base().color().lightness() < 128
    window.theme = data.resolve_theme(window.settings.get("theme"), system_dark)
    application.setStyleSheet(style.stylesheet(window.theme))
    layout = QVBoxLayout(window)
    layout.setContentsMargins(0, 0, 0, 0)
    page = iga.build(window, standalone=True, initial_url=address)
    layout.addWidget(page)
    status = QStatusBar()
    window.say = lambda text: status.showMessage(text, 3500)
    layout.addWidget(status)
    window.destroyed.connect(lambda: server.close())
    serve_addresses(server, window, lambda url: page.open_external(url))
    window.resize(960, 580)
    window.show()
    return application.exec()
