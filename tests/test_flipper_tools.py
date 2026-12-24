"""
Tests for the Flipper tab's tools row and the streamed live display, using a fake Flipper on a pty.

The fake answers the serial CLI, the receive command (`subghz rx`, ended by Ctrl+C) and the RPC screen
stream, and records every byte it is sent, so the tests can show that listening only ever sends the receive
command and Ctrl+C, and that a stream is always stopped again.
"""
import io
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import aiov2_ctl as a  # noqa: E402
from ops_gui import flipper_panel as f, flipper_session as s  # noqa: E402

RX_HEARD = ("Listening at frequency: 433920000 device: 0. Press CTRL+C to stop\r\n"
            "Princeton 24bit\r\nKey:0x00000000 00C5D5D4\r\nYek:0x00000000 2BABA300\r\nSn:0x0C5D5D  Btn:0x4\r\n")
CLI_STATUS = {"mode": "cli", "sd_card": "present", "wifi_board": "unchecked", "port": "/dev/ttyACM0",
              "battery": {"charge.level": "83"},
              "device": {"hardware_name": "Aceflip", "hardware_model": "Flipper Zero", "firmware_version": "1.4.3",
                         "firmware_origin_fork": "Official", "radio_stack_major": "1", "radio_stack_minor": "20",
                         "radio_alive": "true", "protobuf_version_major": "0", "protobuf_version_minor": "24"}}


def frame(seed, orientation=0):
    rng = random.Random(seed)
    return bytes(rng.getrandbits(8) for _ in range(a.FLIPPER_SCREEN_BYTES)), orientation


class FakeFlipper:
    """The CLI, `subghz rx` until Ctrl+C, and the RPC screen stream. Everything received is kept."""

    def __init__(self, frames=(), endless=False, rx_reply=None):
        self.master, self.slave = os.openpty()
        self.path = os.ttyname(self.slave)
        self.frames = list(frames)
        self.endless = endless
        self.rx_reply = rx_reply
        self.lines = []                 # CLI lines received, the empty wake-up line left out
        self.raw = b""                  # every byte received
        self.events = []
        self.streaming = False
        self._stop = False
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _write(self, data):
        try:
            os.write(self.master, data)
        except OSError:
            pass

    def _send(self, cid, field=4, content=b""):
        body = a.pb_varint_field(1, cid) + a.pb_varint_field(2, 0) + a.pb_varint_field(3, 0)
        body += a.pb_bytes_field(field, content)
        self._write(a.pb_varint(len(body)) + body)

    def _send_frame(self, cid, data, orientation):
        self._send(cid, a.FLIPPER_SCREEN_FRAME, a.pb_bytes_field(1, data) + a.pb_varint_field(2, orientation))

    def _animate(self, cid):
        n = 1000
        while self.streaming and not self._stop:
            n += 1
            self._send_frame(cid, *frame(n))
            time.sleep(0.02)

    def _serve(self):
        buf, mode = b"", "cli"
        while not self._stop:
            try:
                chunk = os.read(self.master, 4096)
            except OSError:
                return
            self.raw += chunk
            buf += chunk
            while True:
                if mode == "rx":
                    if b"\x03" not in buf:
                        break
                    buf = buf.partition(b"\x03")[2]
                    self.events.append("ctrl-c")
                    self._write(b"\r\nPackets received 1\r\n\r\n>: ")
                    mode = "cli"
                elif mode == "cli":
                    if b"\r" not in buf:
                        break
                    line, _, buf = buf.partition(b"\r")
                    cmd = line.decode("utf-8", "replace")
                    if cmd == "":
                        self._write(b"\r\n>: ")
                        continue
                    self.lines.append(cmd)
                    if cmd == "start_rpc_session":
                        self.events.append("start")
                        self._write(b"start_rpc_session\r\n")
                        mode = "rpc"
                    elif cmd.startswith("subghz rx") and self.rx_reply is None:
                        self._write(f"{cmd}\r\n{RX_HEARD}".encode())
                        mode = "rx"
                    elif cmd.startswith("subghz rx"):
                        self._write(f"{cmd}\r\n{self.rx_reply}\r\n>: ".encode())
                    else:
                        self._write(f"{cmd}\r\nUnknown command\r\n>: ".encode())
                else:
                    try:
                        length, pos = a.pb_read_varint(buf, 0)
                    except a.FlipperError:
                        break
                    if len(buf) < pos + length:
                        break
                    msg = a.pb_parse(buf[pos:pos + length])
                    buf = buf[pos + length:]
                    cid = msg.get(1, [0])[0]
                    self.events.append({a.FLIPPER_START_SCREEN: "screen-start", a.FLIPPER_STOP_SCREEN: "screen-stop",
                                        19: "stop"}.get(max(msg), f"field-{max(msg)}"))
                    if a.FLIPPER_START_SCREEN in msg:
                        self.streaming = True
                        for data, orientation in self.frames:
                            self._send_frame(cid, data, orientation)
                        if self.endless:
                            threading.Thread(target=self._animate, args=(cid,), daemon=True).start()
                    elif a.FLIPPER_STOP_SCREEN in msg:
                        self.streaming = False
                    elif 19 in msg:
                        mode = "cli"
                        self._write(b"\r\n>: ")

    def wait_for(self, event, seconds=5.0):
        end = time.monotonic() + seconds
        while event not in self.events and time.monotonic() < end:
            time.sleep(0.02)
        return event in self.events

    def close(self):
        self._stop = True
        self.streaming = False
        for fd in (self.master, self.slave):
            try:
                os.close(fd)
            except OSError:
                pass


class BytesOut(io.StringIO):
    """A stand-in standard output with the binary side the stream writes to."""

    def __init__(self):
        super().__init__()
        self.buffer = io.BytesIO()


def run_cmd(fake, *args):
    out = BytesOut()
    with redirect_stdout(out):
        rc = a.flipper_command([*args, "--port", fake.path])
    return rc, out.getvalue(), out.buffer.getvalue()


def records(blob):
    size = len(a.FLIPPER_STREAM_MAGIC) + a.FLIPPER_SCREEN_BYTES
    return [blob[i:i + size] for i in range(0, len(blob), size)]


# ---- the frame layout the stream uses ----------------------------------------------------------------------

class BitmapTests(unittest.TestCase):
    def rows_of(self, bitmap):
        return [[bool(bitmap[y * 16 + x // 8] & (0x80 >> (x % 8))) for x in range(128)] for y in range(64)]

    def test_same_picture_as_the_decoder_both_ways_up(self):
        for seed, orientation in ((1, 0), (2, 1), (3, 0)):
            data, _ = frame(seed)
            self.assertEqual(self.rows_of(a.flipper_frame_bitmap(data, orientation)),
                             a.decode_flipper_frame(data, orientation))

    def test_top_left_pixel_is_the_top_bit_of_the_first_byte(self):
        data = bytearray(a.FLIPPER_SCREEN_BYTES)
        data[0] = 0x01
        bitmap = a.flipper_frame_bitmap(bytes(data))
        self.assertEqual(bitmap[0], 0x80)
        self.assertEqual(sum(bitmap), 0x80)

    def test_wrong_size_is_refused(self):
        with self.assertRaises(a.FlipperError):
            a.flipper_frame_bitmap(b"\x00" * 9)

    def test_both_sides_agree_on_the_record(self):
        self.assertEqual(a.FLIPPER_STREAM_MAGIC, s.STREAM_MAGIC)
        self.assertEqual(a.FLIPPER_SCREEN_BYTES, s.STREAM_FRAME_BYTES)
        self.assertEqual((a.FLIPPER_SCREEN_W, a.FLIPPER_SCREEN_H), (s.STREAM_W, s.STREAM_H))


# ---- `screen --stream` against the fake ----------------------------------------------------------------------

@unittest.skipUnless(hasattr(os, "openpty"), "needs a Unix pty")
class StreamCommandTests(unittest.TestCase):
    def test_changed_frames_are_written_once_and_the_stream_is_stopped(self):
        one, two = frame(1), frame(2, 1)
        fake = FakeFlipper(frames=[one, one, two])
        self.addCleanup(fake.close)
        rc, text, blob = run_cmd(fake, "screen", "--stream", "--seconds", "1")
        self.assertEqual(rc, 0, text)
        self.assertEqual(text, "")                              # nothing but frames on standard output
        self.assertEqual(records(blob), [a.FLIPPER_STREAM_MAGIC + a.flipper_frame_bitmap(*one),
                                         a.FLIPPER_STREAM_MAGIC + a.flipper_frame_bitmap(*two)])
        self.assertTrue(fake.wait_for("stop"))
        self.assertEqual(fake.events, ["start", "screen-start", "screen-stop", "stop"])

    def test_no_frames_is_an_error_and_still_stops(self):
        fake = FakeFlipper(frames=[])
        self.addCleanup(fake.close)
        rc, text, blob = run_cmd(fake, "screen", "--stream", "--seconds", "1")
        self.assertEqual(rc, 1)
        self.assertIn("Error:", text)
        self.assertEqual(blob, b"")
        self.assertTrue(fake.wait_for("stop"))
        self.assertEqual(fake.events, ["start", "screen-start", "screen-stop", "stop"])

    def test_stream_does_not_mix_with_the_other_screen_modes(self):
        for extra in (("--live",), ("--png", "/tmp/x.png")):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(a.flipper_command(["screen", "--stream", *extra]), 1)
            self.assertIn("Usage", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(a.flipper_command(["ls", "--stream"]), 1)

    def test_the_stream_only_watches(self):
        import inspect
        src = inspect.getsource(a.flipper_screen_stream) + inspect.getsource(a.flipper_frame_bitmap)
        for word in ("input_event", "SendInput", "= 23", "subghz", "loader"):
            self.assertNotIn(word, src)


@unittest.skipUnless(hasattr(os, "openpty"), "needs a Unix pty")
class LiveStreamProcessTests(unittest.TestCase):
    """The window's feed, run for real: a child aiov2_ctl streaming from the fake, then stopped from here."""

    def popen_for(self, fake, seconds="20"):
        def popen(args, **kw):
            self.assertEqual(args, s.stream_args())
            real = [sys.executable, os.path.join(REPO, "aiov2_ctl.py"), "--flipper", "screen", "--stream",
                    "--seconds", seconds, "--port", fake.path]
            return subprocess.Popen(real, **kw)
        return popen

    def test_frames_arrive_and_stopping_gives_the_port_back(self):
        fake = FakeFlipper(endless=True)
        self.addCleanup(fake.close)
        stream = f.LiveStream(popen=self.popen_for(fake))
        got, result = [], []
        first = threading.Event()

        def on_frame(bits):
            got.append(bits)
            first.set()

        worker = threading.Thread(target=lambda: result.append(stream.run(on_frame)), daemon=True)
        worker.start()
        self.assertTrue(first.wait(20), "no frame from the child")
        while len(got) < 5 and worker.is_alive():
            time.sleep(0.02)
        started = time.monotonic()
        stream.stop()
        worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertLess(time.monotonic() - started, 5)
        self.assertGreaterEqual(result[0], 5)
        self.assertTrue(all(len(bits) == s.STREAM_FRAME_BYTES for bits in got))
        self.assertTrue(stream.stopped)
        self.assertFalse(stream.unsupported)
        self.assertTrue(fake.wait_for("stop"))
        self.assertEqual(fake.events, ["start", "screen-start", "screen-stop", "stop"])
        import termios
        time.sleep(0.2)
        termios.tcflush(fake.slave, termios.TCIFLUSH)          # frames the child never read; a real port drops them
        with a.FlipperCli(fake.path) as cli:                   # the command line answers again straight away
            self.assertIn("Unknown command", cli.run("anything"))


class LiveStreamTests(unittest.TestCase):
    def stream_of(self, blob):
        proc = mock.Mock()
        proc.stdout = io.BytesIO(blob)
        proc.poll.return_value = 0
        return f.LiveStream(popen=lambda *a_, **k: proc), proc

    def test_reads_frames_until_the_end(self):
        one, two = bytes(s.STREAM_FRAME_BYTES), b"\xff" * s.STREAM_FRAME_BYTES
        stream, proc = self.stream_of(s.STREAM_MAGIC + one + s.STREAM_MAGIC + two)
        got = []
        self.assertEqual(stream.run(got.append), 2)
        self.assertEqual(got, [one, two])
        self.assertFalse(stream.unsupported)
        proc.wait.assert_called()

    def test_usage_text_means_an_old_aiov2_ctl(self):
        stream, _ = self.stream_of(b"Usage: aiov2_ctl --flipper <command>\n")
        self.assertEqual(stream.run(lambda bits: None), 0)
        self.assertTrue(stream.unsupported)

    def test_an_error_line_is_not_taken_for_an_old_aiov2_ctl(self):
        stream, _ = self.stream_of(b"Error: No Flipper found.\n")
        self.assertEqual(stream.run(lambda bits: None), 0)
        self.assertFalse(stream.unsupported)

    def test_a_cut_off_frame_is_dropped(self):
        stream, _ = self.stream_of(s.STREAM_MAGIC + b"\x00" * 10)
        self.assertEqual(stream.run(lambda bits: None), 0)

    def test_missing_program_is_no_frames(self):
        def popen(*a_, **k):
            raise FileNotFoundError("aiov2_ctl")
        self.assertEqual(f.LiveStream(popen=popen).run(lambda bits: None), 0)

    def test_stop_only_ends_a_run_that_is_going(self):
        stream = f.LiveStream()
        stream.stop()
        self.assertFalse(stream.stopped)
        stream.proc = mock.Mock()
        stream.proc.poll.return_value = None
        stream.stop()
        stream.proc.terminate.assert_called_once()
        self.assertTrue(stream.stopped)

    def test_the_regular_status_read_gives_way_to_the_stream(self):
        self.assertTrue(f.probe_now(False, 100.0, 101.0))       # not streaming: every refresh, as before
        self.assertFalse(f.probe_now(True, 100.0, 101.0))
        self.assertTrue(f.probe_now(True, 100.0, 100.0 + f.STATUS_EVERY_S))
        self.assertTrue(f.probe_now(True, 0.0, 5000.0))         # the first one

    def test_a_skipped_status_read_still_notices_the_flipper_going(self):
        from ops_gui import data
        with mock.patch.object(data, "fetch_flipper_status") as fetch:
            plugged = {"devices": [{"kind": "flipper", "tty": "/dev/ttyACM0"}]}
            self.assertEqual(data.companion_status(plugged, probe=False), {})        # keep what is shown
            self.assertEqual(data.companion_status({"devices": []}, probe=False), data.FLIPPER_ABSENT)
            fetch.assert_not_called()
            data.companion_status(plugged)
            fetch.assert_called_once()

    def test_stream_command(self):
        self.assertEqual(s.stream_args(), ["aiov2_ctl", "--flipper", "screen", "--stream", "--seconds",
                                           str(s.STREAM_SECONDS)])
        self.assertLess(s.STREAM_SECONDS, 15)                   # other commands wait 15 s for the port


# ---- listening: receive only ---------------------------------------------------------------------------------

@unittest.skipUnless(hasattr(os, "openpty"), "needs a Unix pty")
class ListenTests(unittest.TestCase):
    def fake(self, **kw):
        fake = FakeFlipper(**kw)
        self.addCleanup(fake.close)
        return fake

    def test_sends_the_receive_command_then_ctrl_c_and_nothing_else(self):
        fake = self.fake()
        rc, text, _ = run_cmd(fake, "listen", "subghz", "433920000", "--seconds", "1")
        self.assertEqual(rc, 0, text)
        self.assertEqual(fake.lines, ["subghz rx 433920000 0"])
        self.assertEqual(fake.raw, b"\rsubghz rx 433920000 0\r\x03")
        self.assertEqual(fake.events, ["ctrl-c"])
        self.assertIn("Packets received 1", text)
        self.assertIn("Listened on 433920000 Hz for 1 s. Receive only", text)

    def test_frequencies_outside_the_bands_never_reach_the_flipper(self):
        fake = self.fake()
        for bad in ("100000000", "433.92", "433920000 0", "abc", "4339200000", "360000000", "-433920000",
                    "433920000;x"):
            rc, text, _ = run_cmd(fake, "listen", "subghz", bad)
            self.assertEqual(rc, 1, bad)
            self.assertIn("Error:", text)
        self.assertEqual(fake.lines, [])

    def test_only_subghz_receive_exists(self):
        fake = self.fake()
        for args in (("listen", "tx", "433920000"), ("listen", "subghz"), ("listen", "nfc", "433920000"),
                     ("listen", "subghz", "433920000", "extra")):
            rc, _text, _ = run_cmd(fake, *args)
            self.assertEqual(rc, 1, args)
        self.assertEqual(fake.lines, [])

    def test_an_open_app_on_the_flipper_is_explained(self):
        fake = self.fake(rx_reply="this command cannot be run while an application is open")
        rc, text, _ = run_cmd(fake, "listen", "subghz", "433920000", "--seconds", "2")
        self.assertEqual(rc, 1)
        self.assertIn("Close the app on the Flipper", text)

    def test_a_refusal_is_not_reported_as_a_listen(self):
        fake = self.fake(rx_reply="Usage:\r\nsubghz rx <Frequency: in Hz>")
        started = time.monotonic()
        rc, text, _ = run_cmd(fake, "listen", "subghz", "433920000", "--seconds", "5")
        self.assertEqual(rc, 1)
        self.assertLess(time.monotonic() - started, 4)          # it did not sit out the five seconds
        self.assertIn("did not start listening: Usage:", text)
        self.assertNotIn("Listened on", text)

    def test_nothing_that_transmits_can_be_built(self):
        import inspect
        src = (inspect.getsource(a.flipper_listen) + inspect.getsource(a.FlipperCli.run_for)
               + inspect.getsource(a.flipper_subghz_frequency))
        self.assertIn('cli.run_for(f"subghz rx {hz} 0", seconds)', src)
        self.assertEqual(src.count("cli.run"), 1)               # the one command above, and no other
        for word in (" tx", "tx_", "transmit", "chat", "loader", "ir tx", "emulate"):
            self.assertNotIn(word, src)
        panel = inspect.getsource(f) + inspect.getsource(s)
        for word in ("subghz tx", "tx_carrier", "ir tx", "emulate", "loader open"):
            self.assertNotIn(word, panel)

    def test_panel_command(self):
        self.assertEqual(s.listen_args(433920000), ["aiov2_ctl", "--flipper", "listen", "subghz", "433920000",
                                                    "--seconds", str(s.LISTEN_SECONDS)])
        for _label, hz in s.LISTEN_FREQUENCIES:
            self.assertEqual(a.flipper_subghz_frequency(str(hz)), hz)


class ListenSummaryTests(unittest.TestCase):
    HEARD = ("Listening at frequency: 433920000 device: 0. Press CTRL+C to stop\nPrinceton 24bit\n"
             "Key:0x00000000 00C5D5D4\nYek:0x00000000 2BABA300\nSn:0x0C5D5D  Btn:0x4\n\nPackets received 1\n"
             "Listened on 433920000 Hz for 10 s. Receive only: nothing was sent.\n")

    def test_says_what_was_heard_without_the_key(self):
        text = s.listen_summary(self.HEARD)
        self.assertIn("1 packet decoded on 433.92 MHz in 10 s (Princeton 24 bit)", text)
        self.assertIn("Receive only", text)
        for secret in ("C5D5D4", "2BABA3", "0C5D5D", "Btn", "Key:"):
            self.assertNotIn(secret, text)

    def test_nothing_heard(self):
        text = s.listen_summary("Listening at frequency: 868350000\n\nPackets received 0\n"
                                "Listened on 868350000 Hz for 10 s. Receive only: nothing was sent.\n")
        self.assertTrue(text.startswith("Nothing decoded on 868.35 MHz in 10 s."), text)
        self.assertNotIn("Key data", text)

    def test_no_count_from_the_flipper(self):
        text = s.listen_summary("Listened on 315000000 Hz for 10 s. Receive only: nothing was sent.\n")
        self.assertTrue(text.startswith("Nothing decoded on 315 MHz"), text)

    def test_unfinished(self):
        self.assertIn("did not report", s.listen_summary("garbage"))
        self.assertIn("did not report", s.listen_summary(None))


# ---- the device report and the Wi-Fi board check -------------------------------------------------------------

class ReportTests(unittest.TestCase):
    def test_status_is_found_in_the_command_output(self):
        import json
        self.assertEqual(s.parse_status("noise\n" + json.dumps(CLI_STATUS, indent=2) + "\n"), CLI_STATUS)
        for bad in ("", None, "Error: No Flipper found.", "{not json}", "[1, 2]"):
            self.assertEqual(s.parse_status(bad), {})
        self.assertEqual(s.status_args(), ["aiov2_ctl", "--flipper", "status", "--json"])

    def test_report_rows_state_only_what_was_reported(self):
        rows = dict(s.info_rows(s.parse_device_info(CLI_STATUS["device"]), CLI_STATUS))
        self.assertIn("Aceflip", rows["Hardware"])
        self.assertEqual(rows["Battery"], "83%")
        self.assertEqual(rows["SD card"], "present")
        self.assertEqual(rows["Bluetooth LE"], "1.20, core running")
        self.assertEqual(rows["Wi-Fi"], "none built in; dev board not checked")

    def test_report_without_radio_fields(self):
        rows = dict(s.info_rows({}, {"mode": "cli"}))
        self.assertEqual(rows["Bluetooth LE"], "not reported")
        self.assertNotIn("Battery", rows)
        self.assertNotIn("SD card", rows)

    def test_wifi_board_wording(self):
        self.assertIn("answering", s.wifi_board_text({"wifi_board": "present"}))
        self.assertIn("no answer", s.wifi_board_text({"wifi_board": "not-detected"}))
        for unknown in ({"wifi_board": "unchecked"}, {}, None):
            text = s.wifi_board_text(unknown)
            self.assertIn("GPIO > USB-UART Bridge", text)        # the step that makes the check possible
            self.assertIn("no Wi-Fi of its own", text)
        self.assertEqual(dict(s.info_rows({}, {"wifi_board": "present"}))["Wi-Fi"], "dev board answering")

    def test_listen_is_a_feature_that_bridge_mode_switches_off(self):
        self.assertIn("listen", s.FEATURES)
        self.assertFalse(s.capabilities({}, {"mode": "bridge"})["listen"][0])
        self.assertTrue(s.capabilities({}, {"mode": "cli", "sd_card": "missing"})["listen"][0])


# ---- sending: the picker and drag and drop -------------------------------------------------------------------

class SendHelperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def make(self, name):
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as fh:
            fh.write(b"x")
        return path

    def test_only_real_files_with_plain_names(self):
        good, odd = self.make("a.sub"), self.make("b;c.sub")
        folder = os.path.join(self.tmp.name, "dir")
        os.mkdir(folder)
        files, left_out = f.pick_sendable([good, odd, folder, os.path.join(self.tmp.name, "gone.txt"), good, ""])
        self.assertEqual(files, [good])
        self.assertEqual(left_out, ["b;c.sub", "dir", "gone.txt", "a.sub"])
        self.assertIn("Left out: b;c.sub, dir, gone.txt and 1 more", f.left_out_text(left_out))
        self.assertEqual(f.left_out_text([]), "")
        self.assertEqual(f.pick_sendable(None), ([], []))

    def test_at_most_twenty_at_once(self):
        paths = [self.make(f"f{i}.txt") for i in range(f.MAX_SEND_FILES + 2)]
        files, left_out = f.pick_sendable(paths)
        self.assertEqual(len(files), f.MAX_SEND_FILES)
        self.assertEqual(len(left_out), 2)

    def test_the_question_names_what_goes_where(self):
        self.assertIn("Send a.txt to /ext/nfc", f.sd_send_warning(["a.txt"], "/ext/nfc"))
        many = f.sd_send_warning(["a", "b", "c", "d", "e"], "/ext")
        self.assertIn("Send 5 files (a, b, c and 2 more) to /ext", many)
        self.assertIn("not replaced", many)

    def test_tools_that_cannot_work_are_left_out(self):
        ready = s.capabilities(s.parse_device_info(CLI_STATUS["device"]), CLI_STATUS)
        self.assertEqual(f.tools_shown(True, ready),
                         {"send": True, "browse": True, "report": True, "wifi": True, "listen": True})
        bridge = s.capabilities({}, {"mode": "bridge"})
        self.assertEqual(f.tools_shown(False, bridge),
                         {"send": False, "browse": False, "report": False, "wifi": True, "listen": False})
        no_card = s.capabilities(s.parse_device_info(CLI_STATUS["device"]), dict(CLI_STATUS, sd_card="missing"))
        shown = f.tools_shown(True, no_card)
        self.assertEqual((shown["send"], shown["browse"], shown["listen"]), (False, False, True))


# ---- the panel itself, offscreen -----------------------------------------------------------------------------

try:
    from PyQt6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
    from PyQt6.QtGui import QDragEnterEvent, QDropEvent
    from PyQt6.QtWidgets import QApplication, QPushButton
    HAVE_QT = True
except ImportError:                                             # pragma: no cover
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "needs PyQt6")
class PanelTests(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        self.app = QApplication.instance() or QApplication([])
        test = self

        class Switch(QPushButton):
            def show_state(self, on):
                self.on = on

        class Win:
            live = False
            flip_status = {}
            asked = []
            answer = True
            paused = 0

            def ask(self, text):
                self.asked.append(text)
                return self.answer

            def refresh(self):
                pass

            def toggle_live(self):
                pass

            def copy_text(self, *a_):
                pass

            def pause_stream(self):
                self.paused += 1

            def show_flipper(self, status):
                self.flip_status = status
                test.panel.update_status(status, [])

        self.win = Win()
        self.win.asked = []
        self.panel = f.build_panel(self.win, Switch)
        self.addCleanup(self.panel.deleteLater)
        self.runs = []
        self.panel.run = self.fake_run
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def fake_run(self, tag, args, timeout=60):
        self.runs.append((tag, list(args)))
        self.panel.busy = True
        self.panel.sync()

    def ready(self, **changes):
        self.win.show_flipper(dict(CLI_STATUS, **changes))
        while self.panel.busy:                                  # the listing and clock read a real tab starts
            self.panel.on_result(self.runs[-1][0], "")
        self.runs.clear()

    def make(self, name):
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as fh:
            fh.write(b"x")
        return path

    def tools(self):
        p = self.panel
        return {"send": p.send_tool_b, "browse": p.browse_tool_b, "report": p.report_tool_b,
                "wifi": p.wifi_tool_b, "listen": p.listen_b, "freq": p.freq, "drop": p.drop_l}

    def hidden(self):
        return sorted(k for k, w in self.tools().items() if w.isHidden())

    def test_buttons_say_what_they_do(self):
        self.ready()
        t = self.tools()
        self.assertEqual([t[k].text() for k in ("send", "browse", "report", "wifi")],
                         ["Send a file to the Flipper", "Browse its files", "Device report", "Wi-Fi board check"])
        self.assertEqual(t["listen"].text(), f"Listen for {s.LISTEN_SECONDS} s")
        self.assertIn("receive only", self.panel.listen_l.text())
        self.assertEqual([self.panel.freq.itemData(i) for i in range(self.panel.freq.count())],
                         [hz for _label, hz in s.LISTEN_FREQUENCIES])
        self.assertEqual(self.hidden(), [])
        self.assertTrue(all(w.isEnabled() for w in t.values()))

    def test_no_dead_buttons_in_bridge_mode(self):
        self.win.show_flipper({"mode": "bridge", "port": "/dev/ttyACM0", "wifi_board": "present"})
        self.assertEqual(self.hidden(), ["browse", "drop", "freq", "listen", "report", "send"])
        self.assertTrue(self.panel.wifi_tool_b.isEnabled())

    def test_no_send_or_browse_without_an_sd_card(self):
        self.ready(sd_card="missing")
        self.assertEqual(self.hidden(), ["browse", "drop", "send"])

    def test_tools_wait_while_a_command_runs(self):
        self.ready()
        self.panel.listen()
        self.assertEqual(self.runs, [("listen", s.listen_args(433920000))])
        self.assertFalse(any(w.isEnabled() for w in self.tools().values()))
        self.assertIn("Receive only", self.panel.tool_out.text())
        self.assertEqual(self.win.asked, [])                    # receiving needs no question
        self.panel.on_result("listen", ListenSummaryTests.HEARD)
        self.assertIn("1 packet decoded on 433.92 MHz", self.panel.tool_out.text())
        self.assertNotIn("C5D5D4", self.panel.tool_out.text())
        self.assertTrue(all(w.isEnabled() for w in self.tools().values()))

    def test_listen_error_is_shown(self):
        self.ready()
        self.panel.listen()
        self.panel.on_result("listen", "Error: Close the app on the Flipper (go to its home screen) before listening.")
        self.assertIn("Close the app on the Flipper", self.panel.tool_out.text())

    def test_browse_opens_the_files_tab_and_lists(self):
        self.ready()
        self.panel.subs.setCurrentIndex(2)
        self.panel.browse_files()
        self.assertEqual(self.panel.subs.currentIndex(), 0)
        self.assertEqual(self.runs, [("ls", f.ls_args("/ext"))])

    def test_device_report(self):
        import json
        self.ready()
        self.panel.device_report()
        self.assertEqual(self.runs, [("report", s.status_args())])
        self.panel.on_result("report", json.dumps(CLI_STATUS))
        text = self.panel.tool_out.text()
        for part in ("Aceflip", "Bluetooth LE", "1.20, core running", "none built in; dev board not checked"):
            self.assertIn(part, text)
        self.assertFalse(self.panel.tool_out.isHidden())

    def test_wifi_check_offers_the_enabling_step_then_reports(self):
        import json
        self.ready()
        self.panel.wifi_check()
        self.panel.on_result("wifi", json.dumps(CLI_STATUS))
        self.assertIn("GPIO &gt; USB-UART Bridge", self.panel.tool_out.text())
        self.panel.busy = False
        self.panel.wifi_check()
        self.panel.on_result("wifi", json.dumps({"mode": "bridge", "port": "/dev/ttyACM0", "wifi_board": "present"}))
        self.assertIn("answering", self.panel.tool_out.text())
        self.assertEqual(self.win.flip_status["mode"], "bridge")     # the rest of the tab followed the new status
        self.assertEqual(self.hidden(), ["browse", "drop", "freq", "listen", "report", "send"])

    def test_wifi_check_with_no_answer(self):
        self.ready()
        self.panel.wifi_check()
        self.panel.on_result("wifi", "Error: No Flipper found. Plug it in.")
        self.assertIn("No Flipper found", self.panel.tool_out.text())

    def test_files_are_sent_one_after_another_after_one_question(self):
        self.ready()
        self.panel.path = "/ext/subghz"
        one, two = self.make("a.sub"), self.make("b.sub")
        self.panel.send_paths([one, two, self.make("bad;name")])
        self.assertEqual(len(self.win.asked), 1)
        self.assertIn("Send 2 files (a.sub, b.sub) to /ext/subghz", self.win.asked[0])
        self.assertEqual(self.runs, [("put", f.put_args(one, "/ext/subghz"))])
        self.panel.on_result("put", "Sent 1 bytes. Checksum verified.")
        self.assertEqual(self.runs[1], ("put", f.put_args(two, "/ext/subghz")))
        self.panel.on_result("put", "Sent 1 bytes. Checksum verified.")
        self.assertEqual(self.runs[2], ("ls", f.ls_args("/ext/subghz")))
        self.assertIn("Sent 2 files. Checksums verified.", self.panel.note.text())
        self.assertIn("Left out: bad;name", self.panel.note.text())
        self.assertNotIn("--force", " ".join(" ".join(args) for _tag, args in self.runs))

    def test_a_failed_send_stops_the_rest(self):
        self.ready()
        self.panel.send_paths([self.make("a.sub"), self.make("b.sub"), self.make("c.sub")])
        self.panel.on_result("put", "ok")
        self.panel.on_result("put", "Error: /ext/b.sub exists. Add --force to replace it.")
        self.assertEqual(len(self.runs), 2)
        self.assertEqual(self.panel.send_queue, [])
        self.assertIn("1 sent before that", self.panel.note.text())

    def test_saying_no_sends_nothing(self):
        self.ready()
        self.win.answer = False
        self.panel.send_paths([self.make("a.sub")])
        self.assertEqual(self.runs, [])

    def test_nothing_sendable_is_explained_without_asking(self):
        self.ready()
        self.panel.send_paths([self.tmp.name])
        self.assertEqual((self.runs, self.win.asked), ([], []))
        self.assertIn("Left out:", self.panel.note.text())

    def drop_data(self, *paths):
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
        return mime

    def test_dropping_files_sends_them(self):
        self.ready()
        path = self.make("drop.ir")
        mime = self.drop_data(path)
        enter = QDragEnterEvent(QPoint(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                                Qt.KeyboardModifier.NoModifier)
        enter.ignore()
        self.panel.dragEnterEvent(enter)
        self.assertTrue(enter.isAccepted())
        drop = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                          Qt.KeyboardModifier.NoModifier)
        self.panel.dropEvent(drop)
        self.assertEqual(self.runs, [])                         # asked after the drop has finished
        for _ in range(20):
            self.app.processEvents()
            if self.runs:
                break
            time.sleep(0.01)
        self.assertEqual(self.runs, [("put", f.put_args(path, "/ext"))])
        self.assertIn("Send drop.ir to /ext", self.win.asked[0])

    def test_a_drop_is_refused_when_sending_is_not_possible(self):
        mime = self.drop_data(self.make("drop.ir"))

        def offered():
            enter = QDragEnterEvent(QPoint(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                                    Qt.KeyboardModifier.NoModifier)
            self.panel.dragEnterEvent(enter)
            return enter.isAccepted()

        self.win.show_flipper({"mode": "bridge", "port": "/dev/ttyACM0"})
        self.assertFalse(offered())
        self.panel.send_paths([self.make("x.ir")])              # and a drop that got through does nothing
        self.assertEqual(self.runs, [])
        self.ready(sd_card="missing")
        self.assertFalse(offered())
        self.ready()
        self.panel.busy = True
        self.assertFalse(offered())
        text = QMimeData()
        text.setText("not a file")
        self.panel.busy = False
        enter = QDragEnterEvent(QPoint(5, 5), Qt.DropAction.CopyAction, text, Qt.MouseButton.LeftButton,
                                Qt.KeyboardModifier.NoModifier)
        self.panel.dragEnterEvent(enter)
        self.assertFalse(enter.isAccepted())

    def test_a_command_takes_the_port_from_the_live_display(self):
        del self.panel.run                                      # the real one
        with mock.patch.object(f.threading, "Thread") as thread:
            self.panel.run("ls", f.ls_args("/ext"))
        thread.assert_called_once()
        self.assertEqual(self.win.paused, 1)
        self.assertTrue(self.panel.busy)

    def test_stream_frame_becomes_the_same_picture(self):
        bits = bytearray(s.STREAM_FRAME_BYTES)
        bits[0] = 0x80                                          # top left
        bits[-1] = 0x01                                         # bottom right
        image = f.frame_image(bytes(bits))
        self.assertEqual((image.width(), image.height()), (128, 64))
        black, white = 0xFF000000, 0xFFFFFFFF
        self.assertEqual(image.pixel(0, 0), black)
        self.assertEqual(image.pixel(127, 63), black)
        self.assertEqual(image.pixel(1, 0), white)
        self.assertEqual(image.pixel(64, 32), white)


# ---- the window: the stream feeds the screen, and gives way to the tab's commands ------------------------------

class FakeFeed:
    """Stands in for LiveStream: hands over its frames, then holds the run open until it is stopped, however long that takes."""
    unsupported = False
    stopped = False

    def __init__(self, frames=()):
        self.frames = list(frames)
        self.runs = self.stops = 0
        self.gate = threading.Event()

    def run(self, on_frame):
        self.runs += 1
        self.stopped = False
        for bits in self.frames:
            on_frame(bits)
        self.gate.wait()                                        # a time limit here would let the timer start a second run
        return len(self.frames)

    def stop(self):
        self.stops += 1
        self.stopped = True
        self.gate.set()


@pytest.fixture(scope="module")
def win(offline_layout):
    from ops_gui import app
    qt = QApplication.instance() or QApplication([])
    w = app.build_window()
    w.resize(1280, 480)
    w.show()
    qt.processEvents()
    try:
        yield w
    finally:
        offline_layout(w)


def _idle(win):
    from tests._settle import settle
    assert settle(until=lambda: not win.frame_busy, win=win)


def _shown(win):
    pix = win.flip_img.pixmap()
    return None if pix is None or pix.isNull() else pix.toImage()


def test_the_window_draws_the_newest_stream_frame_and_stops_the_feed(win, monkeypatch):
    from ops_gui import data
    from tests._settle import settle
    # The window's own refresh finds no Flipper here and would switch the live display off half way through. Let one
    # that is running finish, and have any later one leave the Flipper as it is.
    monkeypatch.setattr(data, "companion_status", lambda *_: None)
    assert settle(win=win)
    first, newest = bytearray(s.STREAM_FRAME_BYTES), bytearray(s.STREAM_FRAME_BYTES)
    first[0] = 0x80                                             # top left pixel
    newest[-1] = 0x01                                           # bottom right pixel
    feed = win.live_stream = FakeFeed([bytes(first), bytes(newest)])
    win.flip_shown = True
    win.toggle_live()
    try:
        assert win.live

        def newest_drawn():                                     # the first may be drawn on its way to the newest
            image = _shown(win)
            return image is not None and image.pixelColor(image.width() - 1, image.height() - 1).lightness() == 0
        assert settle(until=newest_drawn)
        image = _shown(win)
        assert (image.width(), image.height()) == (384, 192)    # the whole 128 x 64 screen, three times the size
        assert image.pixelColor(383, 191).lightness() == 0      # the newest frame, not the first
        assert image.pixelColor(0, 0).lightness() == 255
        win.grab_frame()                                        # a timer tick while the run is still going
        assert (feed.runs, feed.stops) == (1, 0) and win.live
    finally:
        win.toggle_live()
    assert not win.live
    assert feed.stops == 1                                      # switching off ends the run at once
    _idle(win)


def test_no_new_run_while_the_tab_is_running_a_command(win):
    feed = win.live_stream = FakeFeed()
    win.flip_panel.busy = True
    try:
        win.grab_frame()
        assert feed.runs == 0
    finally:
        win.flip_panel.busy = False
    win.pause_stream()
    assert feed.stops == 1


def test_an_old_aiov2_ctl_falls_back_to_one_png_a_tick(win, monkeypatch):
    from ops_gui import data
    feed = win.live_stream = FakeFeed()
    feed.unsupported = True
    asked = []
    monkeypatch.setattr(data, "fetch_flipper_png", lambda directory: asked.append(directory))
    win.grab_frame()
    _idle(win)
    assert asked == [win.tmpdir]
    assert feed.runs == 0


if __name__ == "__main__":
    unittest.main()
