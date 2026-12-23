"""Four narrow gaps found by review: each test plays the sequence that hit it."""
import contextlib
import hashlib
import io
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import aiov2_ctl as ctl
from ops_agent import webaccess

ELF = b"\x7fELF" + b"\0" * 60


def test_web_access_ends_on_time_when_it_was_reopened_while_the_watcher_was_busy(tmp_path, monkeypatch):
    wa = webaccess.WebAccess(state_dir=str(tmp_path), port=0, adapters=["eth0"])
    busy, go_on, served = threading.Event(), threading.Event(), []

    class Quick(threading.Event):
        def wait(self, timeout=None):
            return super().wait(0.02)

    def reconcile(want=None):
        served.append(threading.current_thread())
        if threading.current_thread().name == "webaccess-watch" and not go_on.is_set():
            busy.set()
            go_on.wait(10)
    monkeypatch.setattr(webaccess.threading, "Event", Quick)
    monkeypatch.setattr(wa, "reconcile", reconcile)
    wa.open_for(60)
    assert busy.wait(10)
    old = wa._watch
    wa.close()
    wa.open_for(60)
    new = wa._watch
    go_on.set()
    old.join(10)
    assert new is not old and not old.is_alive() and new.is_alive()
    wa.window.close()
    new.join(10)
    assert not new.is_alive() and wa._stop.is_set()


def test_a_feed_whose_starter_died_while_it_loaded_starts_nothing(tmp_path):
    for name in ("rtl_sdr", "readsb"):
        (tmp_path / name).write_text(f"#!/bin/sh\ntouch {tmp_path}/started\nsleep 30\n")
        (tmp_path / name).chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "RECEIVER_OPTIONS": "--device-type rtlsdr",
           "DECODER_OPTIONS": "", "NET_OPTIONS": "", "JSON_OPTIONS": "", ctl.ADSB_PRIVATE_ENV: str(tmp_path),
           ctl.ADSB_STARTER_ENV: "999999999"}
    done = subprocess.run([sys.executable, "-B", str(Path(ctl.__file__)), "--adsb-feed"], env=env, timeout=30)
    assert done.returncode == 0
    time.sleep(0.2)
    assert not (tmp_path / "started").exists()


def test_a_flipper_app_changed_after_its_check_is_not_what_gets_sent(tmp_path, monkeypatch):
    app = tmp_path / "air.fap"
    app.write_bytes(ELF)
    rpc, cli = mock.MagicMock(), mock.MagicMock()
    rpc.__enter__.return_value, cli.__enter__.return_value = rpc, cli
    rpc.exists.side_effect = lambda path: path == "/ext/apps/Tools"
    rpc.md5.return_value = hashlib.md5(ELF).hexdigest()

    def info(_command):
        app.write_bytes(ELF + b"changed")
        return ""
    cli.run.side_effect = info
    monkeypatch.setattr(ctl, "FlipperCli", lambda port: cli)
    monkeypatch.setattr(ctl, "FlipperRpc", lambda _cli: rpc)
    monkeypatch.setattr(ctl, "_flipper_port", lambda port: "/dev/null")
    monkeypatch.setattr(ctl, "flipper_fap_built_for", lambda data: (87, 1, 7))
    monkeypatch.setattr(ctl, "flipper_firmware_api", lambda device: (87, 1, 7))
    with contextlib.redirect_stdout(io.StringIO()):
        ctl.flipper_install_checked(None, str(app), "Tools", hashlib.sha256(ELF).hexdigest(), False)
    assert rpc.write.call_args.args[1] == ELF
