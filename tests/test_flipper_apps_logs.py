"""Saved files, Marauder logs, checked installs, the app catalogue and Marauder JSON, on fake serial ports."""
import hashlib
import json
import os
import re
import select
import stat
import struct
import threading

import pytest

import aiov2_ctl as a
from ops_gui import device_check, flipper_panel, flipper_session as fs

DEVICE = ("firmware_api_major : 88\r\nfirmware_api_minor : 26\r\nfirmware_target : 7\r\n"
          "firmware_origin_fork : Unleashed\r\nhardware_name : Rosebud\r\n")


def fap(major=88, minor=2, target=7, meta=b".fapmeta"):
    names = b"\0" + meta + b"\0"
    body = struct.pack("<IIHHH", a.FAP_MAGIC, 1, minor, major, target) + b"\0" * 71
    head = b"\x7fELF\x01\x01" + b"\0" * 10 + b"\0" * 16 + struct.pack("<I", 52 + len(names) + len(body)) + b"\0" * 10
    head += struct.pack("<HHH", 40, 3, 1)
    table = b"\0" * 40 + struct.pack("<10I", 0, 3, 0, 0, 52, len(names), 0, 0, 1, 0)
    table += struct.pack("<10I", 1, 1, 0, 0, 52 + len(names), len(body), 0, 0, 1, 0)
    assert len(head) == 52
    return head + names + body + table


class FakeFlipper:
    """The command line and the storage RPC over a pty. Writes land in `files`."""

    def __init__(self, files=(), replies=()):
        self.master, self.slave = os.openpty()
        self.path = os.ttyname(self.slave)
        self.files = dict(files)
        self.replies = {"device_info": DEVICE, **dict(replies)}
        self.commands, self.requests, self.bad_md5 = [], set(), set()
        self.stop = False
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def close(self):
        self.stop = True
        self.thread.join(2)
        os.close(self.master)
        os.close(self.slave)

    def listing(self, folder):
        rows = {}
        for path, data in self.files.items():
            if path.startswith(folder + "/"):
                name, _, more = path[len(folder) + 1:].partition("/")
                rows[name] = f"\t[D] {name}" if more else f"\t[F] {name} {len(data)}b"
        return "\r\n".join(rows.values()) if rows else "Storage error: file/dir not exist"

    def command(self, line):
        self.commands.append(line)
        if line.startswith("storage list "):
            return self.listing(line[13:])
        return self.replies.get(line, "")

    def reply(self, cid, status=0, more=False, field=4, content=b""):
        body = (a.pb_varint_field(1, cid) + a.pb_varint_field(2, status) + a.pb_varint_field(3, int(more))
                + a.pb_bytes_field(field, content))
        os.write(self.master, a.pb_varint(len(body)) + body)

    def rpc(self, msg):
        cid = msg[1][0]
        field = next(n for n in msg if n not in (1, 2, 3))
        self.requests.add(field)
        inner = a.pb_parse(msg[field][0])
        path = inner.get(1, [b""])[0].decode()
        if field == 24:
            held = path in self.files or any(p.startswith(path + "/") for p in self.files)
            self.reply(cid, 0 if held else 7)
        elif field == 14:
            data = self.files.get(path, b"") + (b"x" if path in self.bad_md5 else b"")
            self.reply(cid, field=15, content=a.pb_bytes_field(1, hashlib.md5(data).hexdigest()))
        elif field == 9:
            data = self.files[path]
            parts = [data[i:i + 512] for i in range(0, len(data), 512)] or [b""]
            for i, part in enumerate(parts):
                self.reply(cid, more=i < len(parts) - 1, field=10, content=a.pb_bytes_field(1, a.pb_bytes_field(4, part)))
        elif field == 11:
            self.files[path] = self.files.get(path, b"") + a.pb_parse(inner[2][0]).get(4, [b""])[0]
            if not msg.get(3, [0])[0]:
                self.reply(cid)
        elif field == 13:
            self.reply(cid)

    def serve(self):
        buf, rpc = b"", False
        while not self.stop:
            if not select.select([self.master], [], [], 0.02)[0]:
                continue
            buf += os.read(self.master, 65536)
            while buf:
                if not rpc:
                    line, found, rest = buf.partition(b"\r")
                    if not found:
                        break
                    buf = rest
                    if line == b"start_rpc_session":
                        os.write(self.master, b"start_rpc_session\r\n")
                        rpc = True
                    else:
                        text = line.decode()
                        os.write(self.master, f"{text}\r\n{self.command(text) if text else ''}\r\n>: ".encode())
                    continue
                try:
                    size, at = a.pb_read_varint(buf, 0)
                except a.FlipperError:
                    break
                if len(buf) < at + size:
                    break
                msg, buf = a.pb_parse(buf[at:at + size]), buf[at + size:]
                if 19 in msg:
                    rpc = False
                    os.write(self.master, b"\r\n>: ")
                else:
                    self.rpc(msg)


@pytest.fixture
def flipper():
    made = []

    def make(files=(), replies=()):
        made.append(FakeFlipper(files, replies))
        return made[-1]
    yield make
    for fake in made:
        fake.close()


def cmd(capsys, fake, *args):
    code = a.flipper_tools_command([*args, "--port", fake.path])
    return code, capsys.readouterr().out


SAVED = {"/ext/nfc/Home.nfc": b"UID: 04 AA BB", "/ext/nfc/work/Door.nfc": b"UID: 1", "/ext/nfc/Home.shd": b"",
         "/ext/nfc/assets/mf_classic_dict.nfc": b"FFFFFFFFFFFF", "/ext/infrared/TV.ir": b"name: Power"}


def test_saved_counts_without_names_and_never_opens_a_file(flipper, capsys):
    fake = flipper(SAVED)
    code, out = cmd(capsys, fake, "saved", "--json")
    found = json.loads(out)
    assert code == 0 and {k: v["count"] for k, v in found.items()} == {"nfc": 2, "rfid": 0, "infrared": 1, "subghz": 0}
    assert "Home" not in out and not fake.requests
    assert all(c == "" or c.startswith("storage list ") for c in fake.commands)
    code, out = cmd(capsys, fake, "saved", "nfc")
    assert "NFC cards: 2" in out and "work/Door.nfc" in out and "UID" not in out and "TV" not in out


def test_saved_says_when_it_could_not_look_everywhere(flipper, capsys):
    code, out = cmd(capsys, flipper({"/ext/nfc/a;b/x.nfc": b"", "/ext/nfc/y.nfc": b""}), "saved", "nfc")
    assert code == 0 and "1 or more" in out


def test_saved_reports_a_card_that_is_not_ready(flipper, capsys, monkeypatch):
    fake = flipper()
    monkeypatch.setattr(fake, "listing", lambda folder: "Storage error: filesystem not ready")
    code, out = cmd(capsys, fake, "saved")
    assert code == 1 and "not ready" in out


LOGS = {"/ext/apps_data/marauder/logs/ap_0.log": b"one" * 400, "/ext/apps_data/marauder/pcaps/raw_0.pcap": b"",
        "/ext/apps_data/marauder/scripts/mine.json": b"{}"}


def test_logs_are_copied_privately_once_and_the_flipper_is_only_read(flipper, capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(a, "CAPTURES_DIR", str(tmp_path / "caps"))
    fake = flipper(LOGS)
    assert json.loads(cmd(capsys, fake, "logs", "--json")[1]) == {"logs": 1, "pcaps": 1, "dumps": 0}
    code, out = cmd(capsys, fake, "logs", "pull", "--json")
    root = tmp_path / "caps/flipper/marauder"
    copied = root / "logs/ap_0.log"
    assert code == 0 and json.loads(out)["copied"] == 2 and copied.read_bytes() == b"one" * 400
    assert stat.S_IMODE(copied.stat().st_mode) == 0o600 and stat.S_IMODE((root / "logs").stat().st_mode) == 0o700
    assert json.loads(cmd(capsys, fake, "logs", "pull", "--json")[1])["already_here"] == 2
    fake.files["/ext/apps_data/marauder/logs/ap_0.log"] = b"another card"
    cmd(capsys, fake, "logs", "pull")
    assert copied.read_bytes() == b"one" * 400 and (root / "logs/ap_0-2.log").read_bytes() == b"another card"
    assert fake.requests == {14, 9}                                    # checksum and read, never a write


def test_a_log_that_does_not_match_is_not_kept(flipper, capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(a, "CAPTURES_DIR", str(tmp_path))
    fake = flipper(LOGS)
    fake.bad_md5.add("/ext/apps_data/marauder/logs/ap_0.log")
    code, out = cmd(capsys, fake, "logs", "pull")
    assert code == 1 and "failed 1" in out and not (tmp_path / "flipper/marauder/logs/ap_0.log").exists()


def test_no_logs(flipper, capsys):
    assert cmd(capsys, flipper(), "logs", "pull") == (0, "No Marauder logs are on the Flipper.\n")


def test_what_a_fap_was_built_for():
    assert a.flipper_fap_built_for(fap()) == (88, 2, 7)
    for bad in (b"", b"\x7fELF" + b"\0" * 60, fap(meta=b".fapnope"), fap()[:80], b"MZ" + fap()[2:]):
        with pytest.raises(a.FlipperError):
            a.flipper_fap_built_for(bad)


def test_api_rules():
    here = (88, 26, 7)
    assert a.flipper_check_api((88, 2, 7), here) == ""
    assert "newer" in a.flipper_check_api((88, 27, 7), here)
    for other in ((87, 26, 7), (89, 0, 7), (88, 2, 18)):
        with pytest.raises(a.FlipperError):
            a.flipper_check_api(other, here)


@pytest.mark.parametrize("body, extra, words", [
    (fap(), ["--sha256", "0" * 64], "does not match"),
    (fap(major=87), [], "firmware API 87.2"),
    (fap(target=18), [], "hardware target"),
    (b"\x7fELF" + b"\0" * 60, [], "does not say"),
])
def test_a_wrong_app_is_never_written(flipper, capsys, tmp_path, body, extra, words):
    fake = flipper()
    local = tmp_path / "app.fap"
    local.write_bytes(body)
    code, out = cmd(capsys, fake, "install", str(local), *extra)
    assert code == 1 and words in out and not fake.requests and not fake.files


def test_an_unknown_firmware_api_is_refused(flipper, capsys, tmp_path):
    fake = flipper(replies={"device_info": "firmware_version : 1\r\n"})
    (tmp_path / "app.fap").write_bytes(fap())
    code, out = cmd(capsys, fake, "install", str(tmp_path / "app.fap"))
    assert code == 1 and "did not report its firmware API" in out and not fake.files


def test_a_good_local_app_installs(flipper, capsys, tmp_path):
    fake, body = flipper(), fap()
    (tmp_path / "app.fap").write_bytes(body)
    code, out = cmd(capsys, fake, "install", str(tmp_path / "app.fap"), "--category", "GPIO", "--sha256",
                    hashlib.sha256(body).hexdigest())
    assert code == 0 and fake.files == {"/ext/apps/GPIO/app.fap": body} and "(matches)" in out


def catalogue(monkeypatch, body, **changes):
    entry = {"status": "READY", "name": "[NMEA] GPS", "version": "1.5", "_id": "a" * 24, "current_build": {
        "sdk": {"api": "88.2", "target": "f7"}, "fap_hash": hashlib.sha256(body).hexdigest()}}
    entry.update(changes)
    asked = []

    def get(path, limit):
        asked.append(path)
        return json.dumps({"current_version": entry}).encode() if path.startswith("/application/gps") else body
    monkeypatch.setattr(a, "flipper_catalogue_get", get)
    return entry, asked


def test_catalogue_shows_first_and_installs_only_the_pinned_build(flipper, capsys, monkeypatch):
    body, fake = fap(), flipper()
    _, asked = catalogue(monkeypatch, body)
    code, out = cmd(capsys, fake, "catalogue", "gps_nmea", "--json")
    pin = json.loads(out)["sha256"]
    assert code == 0 and asked == ["/application/gps_nmea?target=f7&api=88.26"] and not fake.files
    assert cmd(capsys, fake, "catalogue", "gps_nmea", "--sha256", "0" * 64)[0] == 1 and not fake.files
    code, out = cmd(capsys, fake, "catalogue", "gps_nmea", "--sha256", pin)
    assert code == 0 and fake.files == {"/ext/apps/GPIO/gps_nmea.fap": body}
    assert "Rosebud" not in " ".join(asked)


def test_a_tampered_download_is_not_installed(flipper, capsys, monkeypatch):
    fake = flipper()
    entry, _ = catalogue(monkeypatch, fap())
    entry["current_build"]["fap_hash"] = "1" * 64
    code, out = cmd(capsys, fake, "catalogue", "gps_nmea", "--sha256", "1" * 64)
    assert code == 1 and "does not match" in out and not fake.files


@pytest.mark.parametrize("changes", [{"status": "BUILD_RUNNING"}, {"current_build": None}, {"_id": "../../x"}])
def test_a_build_that_is_not_ready_is_refused(flipper, capsys, monkeypatch, changes):
    catalogue(monkeypatch, fap(), **changes)
    code, out = cmd(capsys, flipper(), "catalogue", "gps_nmea")
    assert code == 1 and "no ready build" in out


def test_only_the_short_list_and_no_answer(flipper, capsys, monkeypatch):
    import urllib.error
    import urllib.request
    fake = flipper()
    assert cmd(capsys, fake, "catalogue", "other_app")[0] == 1 and not fake.commands

    def down(*args, **kwargs):
        raise urllib.error.URLError("no network")
    monkeypatch.setattr(urllib.request, "urlopen", down)
    code, out = cmd(capsys, fake, "catalogue", "gps_nmea")
    assert code == 1 and "did not answer" in out
    assert set(flipper_panel.CATALOG_APPS.values()) == set(a.FLIPPER_CATALOGUE)


class FakeBoard:
    """Marauder on a pty, with the list formats of CommandLine.cpp."""
    answers = {"scanall": ["-50 Ch: 6 aa:bb:cc:dd:ee:ff ESSID: HomeNet 11 15"],
               "list -a": ["[0][CH:6] HomeNet -50", "[1][CH:11] Cafe -70 (selected)"],
               "list -c": ["[0] HomeNet -50:", "  [0] 11:22:33:44:55:66"], "list -s": ["[0] Mine"]}

    def __init__(self):
        self.master, self.slave = os.openpty()
        self.path = os.ttyname(self.slave)
        self.received, self.stop = [], False
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        buf = b""
        while not self.stop:
            if select.select([self.master], [], [], 0.02)[0]:
                buf += os.read(self.master, 1024)
                while b"\n" in buf:
                    line, _, buf = buf.partition(b"\n")
                    self.received.append(line.decode())
                    for reply in self.answers.get(line.decode(), ()):
                        os.write(self.master, (reply + "\r\n").encode())

    def close(self):
        self.stop = True
        self.thread.join(2)
        os.close(self.master)
        os.close(self.slave)


@pytest.fixture
def board(monkeypatch, tmp_path):
    monkeypatch.setattr(a, "MARAUDER_LOG_DIR", str(tmp_path))
    fake = FakeBoard()
    yield fake
    fake.close()


def test_marauder_scan_as_json(board, capsys):
    assert a.marauder_tools_command(["--port", board.path, "scan", "--seconds", "1", "--json"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["networks"] == [{"ssid": "HomeNet", "channel": 6, "freq_mhz": 2437, "signal_dbm": -50},
                                 {"ssid": "Cafe", "channel": 11, "freq_mhz": 2462, "signal_dbm": -70}]
    assert found["stations"] == ["11:22:33:44:55:66"] and found["ssids"] == ["Mine"] and len(found["lines"]) == 1
    assert board.received == ["scanall", "stopscan", "list -a", "list -c", "list -s"]
    assert stat.S_IMODE(os.stat(found["saved"]).st_mode) == 0o600


def test_marauder_json_failures_and_refusals(board, capsys):
    assert a.marauder_tools_command(["scan", "--json", "--port", "/dev/not-there"]) == 1
    assert "error" in json.loads(capsys.readouterr().out)
    for bad in ("deauth", "sniffpmkid", "x;reboot"):
        assert a.marauder_tools_command(["scan", bad, "--json", "--port", board.path]) == 1
    assert a.marauder_tools_command(["scan", "--json", "--seconds", "0", "--port", board.path]) == 1
    assert not board.received


def test_the_older_commands_still_go_through(flipper, capsys):
    code, out = cmd(capsys, flipper(SAVED), "ls", "/ext/nfc")
    assert code == 0 and "Home.nfc" in out
    assert a.flipper_tools_command([]) == 1 and "saved [nfc" in capsys.readouterr().out


# ---- the Ops app

def test_names_show_only_when_opened():
    html = fs.saved_html({"nfc": {"label": "NFC cards", "count": 2, "complete": True}})
    assert 'href="nfc"' in html and "2" in html
    html = fs.saved_html({"nfc": {"label": "NFC cards", "count": 1, "complete": True, "names": ["<b>x.nfc"]}})
    assert "&lt;b&gt;x.nfc" in html and "href" not in html
    assert fs.saved_html({}) == ""


def test_words_and_commands():
    assert "3 copied" in fs.logs_text({"copied": 3, "already_here": 1, "failed": 0, "folder": "/x"})
    assert "could not" in fs.logs_text({"copied": 0, "already_here": 0, "failed": 2, "folder": "/x"})
    assert "No answer" in fs.logs_text({}) and "No Marauder" in fs.logs_text({"copied": 0})
    assert fs.catalogue_args("gps_nmea", "ab")[-2:] == ["--sha256", "ab"] and fs.saved_args("nfc")[-2:] == ["nfc", "--json"]


def test_the_kit_test_keeps_names_out(monkeypatch):
    found = {"nfc": {"label": "NFC cards", "count": 2, "complete": True}}
    monkeypatch.setattr(device_check, "run", lambda argv, timeout=20: (0, json.dumps(found)))
    assert device_check.flipper_saved() == ("pass", "NFC cards: 2")
    monkeypatch.setattr(device_check, "run", lambda argv, timeout=20: (0, '{"logs": 2, "pcaps": 1}'))
    assert device_check.flipper_logs() == ("pass", "3 Marauder files are there to copy")
    monkeypatch.setattr(device_check, "run", lambda argv, timeout=20: (127, ""))
    assert device_check.flipper_saved()[0] == "fail" and device_check.flipper_logs()[0] == "fail"


@pytest.fixture
def panel():
    pytest.importorskip("PyQt6")
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QApplication, QPushButton
    app = QApplication.instance() or QApplication([])

    class Switch(QPushButton):
        def show_state(self, on):
            pass
    asked = []
    win = SimpleNamespace(live=False, ask=lambda q: asked.append(q) or win.answer, answer=True, refresh=lambda: None,
                          show_flipper=lambda status: None, flip_status={}, toggle_live=lambda: None)
    page = flipper_panel.build_panel(win, Switch)
    ran = []
    page.run = lambda tag, args, timeout=60: ran.append((tag, args))
    page.ok, page.want_clock = True, False
    page.sync()
    yield page, win, ran, asked, app
    page.deleteLater()


def test_looking_an_app_up_asks_with_its_checksum_before_installing(panel):
    page, win, ran, asked, _ = panel
    assert not page.look_b.isEnabled()
    page.catalog.setCurrentRow([c[0] for c in flipper_panel.CATALOG].index("GPS NMEA viewer"))
    assert page.look_b.isEnabled()
    page.look_up()
    entry = {"app": "gps_nmea", "name": "GPS", "version": "1.5", "about": "x", "source": "y", "api": "88.2", "sha256": "ab"}
    page.on_result("look", json.dumps(entry))
    assert "ab" in asked[0] and ran[-1] == ("install", fs.catalogue_args("gps_nmea", "ab"))
    win.answer, count = False, len(ran)
    page.on_result("look", json.dumps(entry))
    page.on_result("look", "Error: did not answer")
    assert len(ran) == count and "did not answer" in page.note.text()


def test_the_saved_link_asks_for_one_kind(panel):
    page, _, ran, _, _ = panel
    page.on_result("saved", '{"nfc": {"label": "NFC cards", "count": 2, "complete": true}}')
    page.tool_out.linkActivated.emit("nfc")
    assert ran[-1] == ("saved", fs.saved_args("nfc"))


def test_nothing_here_sends_an_emulate_or_transmit_command():
    import inspect
    import aio_controller.flipper_tools as module
    sent = re.findall(r'cli\.run\(f?"([^"]+)"', inspect.getsource(module))
    assert sent and all(s.startswith(("storage list ", "device_info", "info power", "loader info", "loader open GPIO"))
                        for s in sent)
