"""The app's private socket: in the session's own folder, for this user only, and still found by older programs."""
import os
import socket
import stat
import threading
import time

import pytest
from PyQt6.QtWidgets import QApplication

from ops_gui import kit_test, single_instance as si


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def places(tmp_path, monkeypatch):
    run, shared = tmp_path / "run", tmp_path / "tmp"
    run.mkdir(mode=0o700)
    shared.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    monkeypatch.setenv("TMPDIR", str(shared))
    return run, shared


@pytest.fixture
def server(app, places, monkeypatch):
    monkeypatch.setattr(si, "raise_window", lambda _win: None)
    made = si.start_server("aio_t")
    made.heard = []
    si.serve_raise_requests(made, lambda: None, lambda text: made.heard.append(text) or "ok")
    yield made
    made.close()


def talk(app, call):
    held = []
    threading.Thread(target=lambda: held.append(call()), daemon=True).start()
    end = time.monotonic() + 5
    while not held and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)
    return held[0] if held else "no answer"


def test_it_lives_in_the_sessions_folder_and_is_private(server, places):
    path = places[0] / "aio_t"
    assert stat.S_ISSOCK(path.stat().st_mode) and path.stat().st_mode & 0o777 == 0o600


def test_it_answers_and_an_older_program_still_finds_it(app, server, places):
    assert talk(app, lambda: kit_test.send("hello", "aio_t", 3)) == "ok"

    def older():
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(3)
            sock.connect(str(places[1] / "aio_t"))
            sock.sendall(b"older\n")
            return sock.recv(100)
    assert talk(app, older) == b"ok\n" and server.heard == ["hello", "older"]


def test_another_user_is_refused(app, server, monkeypatch):
    real, here = si.peer_uid, threading.get_ident()
    monkeypatch.setattr(si, "peer_uid", lambda sock: real(sock) + 1 if threading.get_ident() == here else real(sock))
    assert talk(app, lambda: kit_test.send("hello", "aio_t", 3)) == "" and server.heard == []


def test_a_socket_someone_else_left_is_not_spoken_to(app, places, monkeypatch):
    monkeypatch.setattr(si, "raise_window", lambda _win: None)
    with socket.socket(socket.AF_UNIX) as trap:
        trap.bind(str(places[1] / "aio_t"))
        trap.listen()
        monkeypatch.setattr(si, "peer_uid", lambda _sock: os.getuid() + 1)
        assert kit_test.send("hello", "aio_t", 1) is None
        assert si.signal_existing("aio_t") is False


def test_a_new_program_still_finds_an_older_app(app, places):
    from PyQt6.QtNetwork import QLocalServer
    older = QLocalServer()
    assert older.listen("aio_t")
    try:
        if not (places[1] / "aio_t").exists():
            pytest.skip("Qt settled on its temporary folder before this test")
        assert si.signal_existing("aio_t")
    finally:
        older.close()


def test_a_crashed_copy_does_not_stop_the_next_one(app, places):
    for folder in places:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(folder / "aio_t"))
    server = si.start_server("aio_t")
    assert server is not None and (places[1] / "aio_t").is_symlink()
    server.close()


@pytest.mark.parametrize("mode", [None, 0o755])
def test_without_a_private_folder_it_stays_where_it_was(places, monkeypatch, mode):
    if mode is None:
        monkeypatch.delenv("XDG_RUNTIME_DIR")
    else:
        places[0].chmod(mode)
    assert si.server_path("aio_t") == str(places[1] / "aio_t") and si.places("aio_t") == [str(places[1] / "aio_t")]
