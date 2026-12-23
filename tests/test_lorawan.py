"""LoRaWAN listening (#478): the open header, the receive-only radio, and giving the mesh back. No radio is used."""
import json
import os
import signal
import time
from types import SimpleNamespace
from unittest import mock

import pytest

from ops_agent import cli_lorawan as cl, lora_probe as lp, lorawan as lw

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# The example in the lora-packet project's README, with the fields it lists: address 49BE7DF1, count 2, port 1.
UPLINK = bytes.fromhex("40F17DBE4900020001954378762B11FF0D")
TTN = bytes.fromhex("80" "11223326" "A2" "0500" "0307" "0A" "DEADBEEF" "01020304")        # confirmed, ADR and ACK, 2 options
JOIN = bytes.fromhex("00" "0807060504030201" "1817161514131211" "3412" "AABBCCDD")
DOWN = bytes.fromhex("60" "11223326" "30" "0700" "AABBCCDD")


# ---- the header

def test_a_published_uplink():
    got = lw.decode(UPLINK)
    assert (got["kind"], got["dev_addr"], got["counter"], got["port"], got["payload"]) == ("uplink", "49BE7DF1", 2, 1, 4)
    assert got["flags"] == [] and got["size"] == 17
    assert not any("954378" in str(v).lower() for v in got.values())           # the payload itself is never handed on


def test_flags_options_and_the_network():
    got = lw.decode(TTN)
    assert got["kind"] == "uplink, confirmed" and got["dev_addr"] == "26332211" and got["port"] == 10
    assert got["flags"] == ["ADR", "ACK"] and got["payload"] == 4 and got["counter"] == 5
    assert (got["net_id"], got["operator"]) == ("000013", "The Things Network")


def test_downlink_flags_no_port_and_no_crc():
    got = lw.decode(DOWN, crc=False)
    assert got["kind"] == "downlink" and got["port"] is None and got["flags"] == ["ACK", "more waiting"]
    assert got["checked"] is False and "no CRC" in lw.frame_line({**got, "mhz": 868.1, "sf": 9, "rssi": -90.0, "snr": 1.0})


def test_joins():
    got = lw.decode(JOIN)
    assert got["kind"] == "join request" and got["dev_eui"] == "1112131415161718"
    assert lw.decode(b"\x20" + bytes(16), crc=False) == {"kind": "join accept", "size": 17, "checked": False}


@pytest.mark.parametrize("raw,crc", [
    (b"", True), (UPLINK[:4], True), (UPLINK[:11], True), (JOIN[:-1], True), (b"\x20" + bytes(20), True),
    (b"\x41" + UPLINK[1:], True),               # another version
    (b"\x44" + UPLINK[1:], True),               # a reserved bit
    (UPLINK, False),                            # a device always sends a CRC
    (bytes.fromhex("40" "11223326" "0F" "0500" "0307" "01020304"), True)])     # more options than there are bytes
def test_what_is_not_lorawan(raw, crc):
    assert lw.decode(raw, crc) is None


@pytest.mark.parametrize("addr,net", [
    (0x26000000, 0x000013), (0x27FFFFFF, 0x000013), (0x72000000, 0x000039), (0xE0020000, 0x600001),
    (0xE05DFFFF, 0x60002E), (0xFC016000, 0xC00058), (0xFE001000, 0xE00020), (0xFFFFFFFF, None)])
def test_net_ids_match_the_published_ranges(addr, net):
    assert lw.net_id(addr) == net


def test_plans_and_their_limits():
    assert lw.plan("eu868", channel="all", sf="7") == [(868.1, 7, 125), (868.3, 7, 125), (868.5, 7, 125)]
    assert {s[1] for s in lw.plan("us915")} == {7, 8, 9, 10}
    assert lw.plan("us915", down=True, sf=12) == [(923.3, 12, 500)]
    for bad in ({"region": "mars"}, {"region": "us915", "sf": 12}, {"region": "eu868", "channel": "900"},
                {"region": "eu868", "channel": "x"}):
        with pytest.raises(ValueError):
            lw.plan(**bad)
    assert "1 part in 18" in lw.coverage(lw.plan("eu868", channel="all"))
    assert "Everything else is missed" in lw.coverage(lw.plan("eu868", sf=7))


# ---- the radio

class Chip:
    """Enough of an SX1262 to answer: registers, a mode, and one frame at a time."""

    def __init__(self, dead=False):
        self.sent, self.regs, self.mode, self.frame, self.irq, self.dead = [], {0x0736: 0x0D}, 2, b"", 0, dead

    def hear(self, raw, crc=True, irq=lp.RX_DONE | lp.HEADER_VALID):
        self.frame, self.irq = raw, irq
        self.regs[0x076B] = 0x10 if crc else 0

    def __call__(self, fd, out):
        self.sent.append(bytes(out))
        if self.dead:
            return bytes(len(out))
        op, back = out[0], bytearray(len(out))
        if op == 0x80:
            self.mode = 2
        elif op == 0x82:
            self.mode = 5
        elif op == 0x0D:
            for i, value in enumerate(out[3:]):
                self.regs[(out[1] << 8 | out[2]) + i] = value
        elif op == 0x1D:
            back[4:] = bytes(self.regs.get((out[1] << 8 | out[2]) + i, 0) for i in range(len(out) - 4))
        elif op == 0xC0:
            back[1] = self.mode << 4
        elif op == 0x12:
            back[2:4] = self.irq.to_bytes(2, "big")
        elif op == 0x02:
            self.irq = 0
        elif op == 0x13:
            back[2:4] = len(self.frame), 7
        elif op == 0x1E:
            assert out[1] == 7
            back[3:] = self.frame
        elif op == 0x14:
            back[2:5] = 180, 256 - 10, 180
        return bytes(back)


def radio(chip):
    got = lp.Receiver(os.devnull, transfer=chip, sleep=lambda s: None)
    got.start()
    return got


def test_tuning_sends_the_right_bytes():
    chip = Chip()
    got = radio(chip)
    got.tune(868.0, 7)
    assert bytes((0x86, 0x36, 0x40, 0, 0)) in chip.sent                       # 868 MHz is 0x36400000 steps
    assert bytes((0x8B, 7, 4, 1, 0)) in chip.sent and bytes((0x8C, 0, 8, 0, 255, 1, 0)) in chip.sent
    assert (chip.regs[0x0740], chip.regs[0x0741]) == (0x34, 0x44) and chip.regs[0x0736] & 4
    got.tune(869.525, 12, down=True)
    assert bytes((0x8B, 12, 4, 1, 1)) in chip.sent and bytes((0x8C, 0, 8, 0, 255, 0, 1)) in chip.sent
    assert not chip.regs[0x0736] & 4
    got.tune(923.3, 12, 500, down=True)
    assert bytes((0x8B, 12, 6, 1, 0)) in chip.sent and bytes((0x98, 0xE1, 0xE9)) in chip.sent
    got.close()


def test_there_is_no_way_to_transmit():
    # set tx, tx power, amplifier, continuous wave, endless preamble, channel activity (which can lead to sending),
    # and writing the send buffer
    assert not {0x83, 0x8E, 0x95, 0xD1, 0xD2, 0xC5, 0x0E} & set(lp.COMMANDS.values())
    chip = Chip()
    got = radio(chip)
    before = len(chip.sent)
    with pytest.raises(lp.RadioError):
        got.send("transmit")
    with pytest.raises(lp.RadioError):
        got.write(0x08E7, (0x38,))
    assert len(chip.sent) == before
    got.close()


def test_frames_damage_and_silence():
    chip = Chip()
    got = radio(chip)
    got.tune(868.1, 7)
    assert got.poll() is None
    chip.hear(UPLINK)
    assert got.poll() == {"raw": UPLINK, "crc": True, "rssi": -90.0, "snr": -2.5}
    chip.hear(UPLINK, irq=lp.RX_DONE | lp.CRC_ERROR)
    assert got.poll() == "bad"
    chip.hear(UPLINK, irq=lp.HEADER_VALID)
    assert got.poll() is None and got.pending                                  # one is on its way in
    got.close()


def test_a_radio_that_does_not_answer():
    got = radio(Chip(dead=True))
    with pytest.raises(lp.RadioError, match="did not start listening"):
        got.tune(868.1, 7)
    got.close()
    with pytest.raises(lp.RadioError, match="could not be opened"):
        lp.Receiver("/no/such/spidev")


# ---- borrowing the radio from the mesh

class Kit:
    """A stand in for the controller."""
    GPIO_MAP = {"LORA": 16}
    LORA_OWNER_TITLES = {"meshcore": "MeshCore", "reticulum": "Reticulum"}

    def __init__(self, mesh=True, rail="on", others=(), stops=True, starts=True):
        self.mesh, self.rail, self.others, self.stops, self.starts = mesh, rail, others, stops, starts
        self.silent, self.owner, self.did, self.GpioController = False, "meshtastic", [], self

    def radio_silence_status(self):
        return {"engaged": self.silent}

    def lora_stacks(self):
        return {"meshtastic": {"running": self.mesh}, **{n: {"running": n in self.others} for n in ("meshcore", "reticulum")}}

    def lora_owner(self):
        return self.owner

    def rail_state(self, pin):
        return self.rail

    def set_gpio(self, pin, on):
        self.did.append(("rail", on))
        self.rail = "on" if on else "off"
        return 0

    def _service_active(self, name):
        return self.mesh

    def _run_service(self, action, name):
        self.did.append(action)
        if action == "stop" and self.stops:
            self.mesh = False
        if action == "start" and self.starts:
            self.mesh = True
        return 0


@pytest.fixture(autouse=True)
def watcher(monkeypatch):
    """No real systemd unit. `starts` False is a system without a user manager."""
    class Fake:
        starts, did = True, []

        def start(self, owner):
            self.did.append(("start", owner))
            return self.starts

        def stop(self):
            self.did.append("stop")
    Fake.did.clear()
    monkeypatch.setattr(cl, "Watcher", Fake)
    cl.asked.clear()                        # one process listens once; a test run is one process
    return Fake


def go(kit, chip=None, args=("--yes",), during=None, lock=None):
    """Run a short listen. Returns (what was said, events, reset line commands, the lock)."""
    said, events, pins, t = [], [], [], [0.0]
    chip = chip or Chip()
    lock = lock or mock.Mock(take=mock.Mock(return_value=True))

    def sleep(seconds):
        t[0] += seconds
        if during:
            during(t[0], chip)

    def output(argv, timeout=5):
        pins.append(argv[3:])
        return "25: no    pd | -- // GPIO25 = none"
    opts = cl.parse(["--seconds", "20", "--sf", "7", *args])
    try:
        cl.run(opts, lambda event, **facts: events.append((event, facts)), said.append, ctl=kit, lock=lock, output=output,
               receiver=lambda sleep: lp.Receiver(os.devnull, transfer=chip, sleep=sleep), sleep=sleep, clock=lambda: t[0])
    finally:
        go.said, go.pins, go.lock, go.events, go.chip = said, pins, lock, events, chip
    return events


def test_the_mesh_is_paused_and_given_back():
    kit = Kit()
    heard = []

    def during(at, chip):
        if at > 5 and not heard:
            heard.append(1)
            chip.hear(TTN)
    events = go(kit, during=during)
    assert kit.did == ["stop", "start"] and kit.mesh and "Meshtastic is running again." in go.said
    frame = next(f["frame"] for e, f in events if e == "frame")
    assert frame["dev_addr"] == "26332211" and frame["mhz"] == 868.1 and frame["rssi"] == -90.0
    assert go.pins[-1] == ["no", "pd"] and go.chip.sent[-1][0] == 0x80         # reset given back, radio in standby
    go.lock.drop.assert_called_once()


def test_the_mesh_is_not_touched_without_a_yes():
    kit = Kit()
    with pytest.raises(cl.ListenError, match="--yes") as err:
        go(kit, args=())
    assert err.value.event == "mesh" and kit.did == [] and kit.mesh and go.pins == [] and go.chip.sent == []


def test_a_rail_that_was_off_is_powered_without_the_mesh_and_switched_off_again():
    kit = Kit(mesh=False, rail="off")
    go(kit, args=())
    assert kit.did == [("rail", True), ("rail", False)] and not kit.mesh


@pytest.mark.parametrize("kit", [Kit(mesh=False, others=("reticulum",)), Kit(mesh=False, rail="unknown"), Kit(stops=False)])
def test_a_radio_that_cannot_be_had_is_left_alone(kit):
    with pytest.raises(cl.ListenError):
        go(kit)
    assert go.chip.sent == [] and go.pins == [] and "start" not in kit.did
    go.lock.drop.assert_called_once()


def test_silence_and_a_taken_lock_stop_it_before_anything():
    kit = Kit()
    kit.silent = True
    with pytest.raises(cl.ListenError, match="silence"):
        go(kit)
    held = mock.Mock(take=mock.Mock(return_value=False))
    with pytest.raises(cl.ListenError, match="Another part"):
        go(Kit(), lock=held)
    assert kit.did == [] and not held.drop.called


@pytest.mark.parametrize("stopper", [KeyboardInterrupt, BrokenPipeError])
def test_stopping_or_a_reader_that_goes_still_gives_it_back(stopper):
    kit = Kit()

    def during(at, chip):
        if at > 5:
            during.done = True
            raise stopper
    with pytest.raises(stopper):
        go(kit, during=during)
    assert kit.did == ["stop", "start"]


def test_a_dead_radio_still_gives_the_mesh_back():
    kit = Kit()
    with pytest.raises(lp.RadioError):
        go(kit, Chip(dead=True))
    assert kit.did == ["stop", "start"] and kit.mesh


def test_what_changed_meanwhile_wins():
    def change(**facts):
        kit = Kit()

        def during(at, chip):
            if at > 5:
                for name, value in facts.items():
                    setattr(kit, name, value)
        try:
            go(kit, during=during)
        except cl.ListenError as exc:
            return kit, str(exc)
        return kit, ""
    for facts in ({"silent": True}, {"owner": "meshcore"}, {"rail": "off"}):
        kit, _ = change(**facts)
        assert kit.did == ["stop"] and "left stopped" in go.said[-1]
    kit, words = change(mesh=True)                              # someone started the mesh: the radio is theirs now
    assert "started again" in words and kit.did == ["stop"] and go.pins[-1] != ["no", "pd"]
    assert go.chip.sent[-1][0] != 0x80


def test_a_mesh_that_will_not_come_back_is_said():
    go(Kit(starts=False))
    assert "sudo systemctl start meshtasticd" in go.said[-1]


def test_signals_are_as_they_were_after():
    before = signal.getsignal(signal.SIGTERM)
    go(Kit())
    assert signal.getsignal(signal.SIGTERM) is before


def test_it_takes_turns_and_lets_a_frame_finish():
    slots = lw.plan("eu868")[:2]
    tuned, t = [], [0.0]
    fake = SimpleNamespace(pending=False, poll=lambda: None, listening=lambda: True,
                           tune=lambda mhz, sf, khz, down: tuned.append((t[0], sf)))

    def sleep(seconds):
        t[0] += 0.5
        fake.pending = 29 < t[0] < 33
    cl.listen({"slots": slots, "seconds": 70, "dwell": 30, "down": False}, fake, lambda *a, **k: None, clock=lambda: t[0],
              sleep=sleep)
    assert [sf for _, sf in tuned] == [7, 8, 7] and tuned[1][0] == 33


# ---- the command

@pytest.mark.parametrize("bad", [["--sf", "6"], ["--region"], ["--dwell", "2"], ["--seconds", "0"], ["--key", "00"],
                                 ["--channel", "433"], ["extra"]])
def test_bad_arguments(bad, capsys):
    assert cl.main(["--lorawan", *bad]) == 2 and "Error" in capsys.readouterr().err


def command(monkeypatch, capsys, *args, raises=None):
    def run(opts, tell, say, **_):
        for raw in (JOIN, TTN):
            tell("frame", frame={"time": "10:00:00", "mhz": 868.1, "sf": 7, "rssi": -90.0, "snr": 1.5, **lw.decode(raw)})
        tell("bad")
        if raises:
            raise raises
    monkeypatch.setattr(cl, "run", run)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    old = [signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGHUP)]
    try:
        return cl.main(["--lorawan", *args]), capsys.readouterr()
    finally:
        for number, handler in zip((signal.SIGTERM, signal.SIGHUP), old):
            signal.signal(number, handler)


def test_device_identities_stay_out_unless_asked(monkeypatch, capsys):
    for args in ((), ("--json",), ("--live",)):                                # output here is not a screen
        code, out = command(monkeypatch, capsys, *args)
        assert code == 0 and "1112131415161718" not in out.out + out.err and "26332211" in out.out
        assert "1112131415161718" in command(monkeypatch, capsys, *args, "--with-deveui")[1].out
    held = json.loads(command(monkeypatch, capsys, "--json")[1].out)
    assert held["joining_devices"] == 1 and held["damaged"] == 1 and held["devices"][0]["frames"] == 1 and held["complete"]


def test_a_failure_is_one_line_and_not_a_clean_exit(monkeypatch, capsys):
    code, out = command(monkeypatch, capsys, "--json", raises=lp.RadioError("the radio's port gave an error"))
    assert code == 5 and out.err == "The radio's port gave an error.\n" and json.loads(out.out)["complete"] is False
    code, out = command(monkeypatch, capsys, "--live", raises=cl.ListenError("Busy", 4, "mesh"))
    assert code == 4 and json.loads(out.out.splitlines()[-1]) == {"event": "mesh", "text": "Busy"}


def test_not_as_root(monkeypatch, capsys):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert cl.main(["--lorawan"]) == 2 and "without sudo" in capsys.readouterr().err


# ---- the page

class Run:
    made = []

    def __init__(self, argv, tell):
        self.argv, self.tell, self.stops = argv, tell, 0
        Run.made.append(self)

    def stop(self):
        self.stops += 1


@pytest.fixture
def page():
    from PyQt6.QtWidgets import QApplication, QTabWidget, QWidget
    from ops_gui import lorawan_page
    app = QApplication.instance() or QApplication([])
    Run.made = []
    win = mock.Mock()
    tabs = QTabWidget()
    tabs.setObjectName("subtabs")
    made = lorawan_page.build_page(win, Run)
    tabs.addTab(made, "LoRaWAN")
    tabs.addTab(QWidget(), "Mesh")
    tabs.resize(1280, 600)
    tabs.show()
    app.processEvents()
    made.win, made.tabs, made.app = win, tabs, app
    yield made
    tabs.close()
    app.processEvents()


def frame(raw):
    return {"event": "frame", "frame": {"time": "10:00:00", "mhz": 868.1, "sf": 7, "rssi": -90.0, "snr": 1.5, **lw.decode(raw)}}


def test_the_page_asks_before_pausing_the_mesh(page):
    page.go.click()
    assert "--yes" not in Run.made[0].argv and page.go.text() == "Stop" and not page.region.isEnabled()
    Run.made[0].tell({"event": "mesh", "text": "Meshtastic is running"})
    page.win.ask.return_value = True
    Run.made[0].tell({"event": "ended", "code": 4})
    assert len(Run.made) == 2 and "--yes" in Run.made[1].argv
    Run.made[1].tell({"event": "mesh", "text": "x"})
    page.win.ask.return_value = False
    Run.made[1].tell({"event": "ended", "code": 4})
    assert len(Run.made) == 2 and "keeps the radio" in page.status.text() and page.go.text() == "Listen"


def test_the_page_lists_devices_and_saves_without_identities(page, tmp_path, monkeypatch):
    from ops_agent import preferences
    monkeypatch.setattr(preferences, "EXPORTS_DIR", str(tmp_path / "out"))
    page.go.click()
    run = Run.made[0]
    for raw in (TTN, TTN, UPLINK, JOIN):
        run.tell(frame(raw))
    page.refresh()
    assert page.table.rowCount() == 2 and page.table.item(0, 0).text() == "26332211"
    assert page.table.item(0, 1).text() == "The Things Network" and page.table.item(0, 2).text() == "2"
    assert "1112131415161718" in page.feed.toPlainText() and "2 device addresses" in page.count.text()
    page.save.click()
    saved, = (tmp_path / "out").iterdir()
    assert "1112131415161718" not in saved.read_text() and "26332211" in saved.read_text()
    assert saved.stat().st_mode & 0o777 == 0o600


def test_it_stops_when_the_lora_tab_is_left_and_not_before(page):
    page.go.click()
    page.tabs.setCurrentIndex(1)
    page.tick()
    assert Run.made[0].stops == 0
    page.tabs.hide()
    page.tick()
    assert Run.made[0].stops == 1 and page.go.text() == "Stopping" and not page.go.isEnabled()
    Run.made[0].tell({"event": "note", "text": "Meshtastic did not start again. Start it with: x"})
    Run.made[0].tell({"event": "ended", "code": 0})
    assert "did not start again" in page.status.text() and page.go.isEnabled()


def test_a_late_event_from_an_old_run_is_ignored(page):
    page.go.click()
    Run.made[0].tell({"event": "ended", "code": 0})
    Run.made[0].tell(frame(TTN))
    assert page.log.heard == 0


def test_every_choice_the_page_offers_is_a_valid_command(page):
    for region in range(page.region.count()):
        for way in range(2):
            page.region.setCurrentIndex(region)
            page.way.setCurrentIndex(way)
            page.fill()
            from ops_gui import lorawan_page
            assert cl.parse(lorawan_page.command(*page.picked())[2:])["slots"]


def test_the_listener_reads_a_real_process_and_ends_once(tmp_path):
    from ops_gui import lorawan_page
    got = []
    lorawan_page.Listener(["sh", "-c", "echo rubbish; echo '{\"event\": \"beat\"}'"], got.append)
    end = time.time() + 5
    while len(got) < 2 and time.time() < end:
        time.sleep(0.02)
    assert got == [{"event": "beat"}, {"event": "ended", "code": 0}]
    got.clear()
    lorawan_page.Listener(["/no/such/program"], got.append)
    while len(got) < 2 and time.time() < end:
        time.sleep(0.02)
    assert [e["event"] for e in got] == ["error", "ended"]


# ---- a listener that is killed outright

def test_the_watcher_is_there_while_the_mesh_is_paused_and_goes_after(watcher):
    kit, order = Kit(), watcher.did
    kit.did = order
    go(kit)
    assert order == [("start", "meshtastic"), "stop", "start", "stop"]         # before the pause, and after the return
    order.clear()
    go(Kit(mesh=False))
    go(Kit(rail="off"))
    assert ("start", "meshtastic") not in order                 # nothing was paused, or it is not to be started


def test_no_watcher_is_said_and_does_not_stop_the_listening(watcher, monkeypatch):
    monkeypatch.setattr(watcher, "starts", False)
    kit = Kit()
    go(kit)
    assert kit.did == ["stop", "start"] and "sudo systemctl start meshtasticd" in go.said[0]
    assert watcher.did == [("start", "meshtastic")]


@pytest.mark.parametrize("facts, owner, did", [
    ({}, "meshtastic", ["start"]), ({}, "none", []), ({"owner": "none"}, "none", ["start"]),
    ({"silent": True}, "meshtastic", []), ({"rail": "off"}, "meshtastic", []), ({"rail": "unknown"}, "meshtastic", []),
    ({"others": ("meshcore",)}, "meshtastic", []), ({"others": ("reticulum",)}, "meshtastic", []),
    ({"owner": "meshcore"}, "meshtastic", []), ({"owner": "meshcore"}, "meshcore", []),
    ({"mesh": True}, "meshtastic", []), ({"mesh": None}, "meshtastic", [])])
def test_what_the_watcher_does_once_the_listener_has_gone(facts, owner, did):
    kit = Kit(mesh=False)
    for name, value in facts.items():
        setattr(kit, name, value)
    lock, seen = mock.Mock(take=mock.Mock(return_value=True)), ["7", "7", None]
    assert cl.watch(5, "7", owner, kit, lock, lambda s: None, lambda pid: seen.pop(0)) == 0
    assert kit.did == did and seen == []


def test_the_watcher_waits_for_a_listener_started_since(capsys):
    """The second one found no mesh running, so it starts none after. Only the first one's watcher knows."""
    kit, free, naps = Kit(mesh=False), [False, False, True], []
    lock = mock.Mock(take=lambda: free.pop(0))
    assert cl.watch(5, "7", "meshtastic", kit, lock, naps.append, lambda pid: None) == 0
    assert kit.did == ["start"] and naps == [2, 5, 5]
    kit, free = Kit(mesh=False), [False, True]
    kit.silent = True                                           # what is so by then still counts
    assert cl.watch(5, "7", "meshtastic", kit, mock.Mock(take=lambda: free.pop(0)), naps.append, lambda pid: None) == 0
    assert kit.did == []


def test_the_watcher_says_a_failed_start(capsys):
    monkey = Kit(mesh=False)
    monkey._run_service = lambda *_: 1
    lock = mock.Mock(take=mock.Mock(return_value=True))
    assert cl.watch(5, "7", "meshtastic", monkey, lock, lambda s: None, lambda pid: None) == 1
    assert "sudo systemctl start" in capsys.readouterr().out and lock.drop.called


def test_a_process_is_known_by_when_it_began():
    import subprocess
    child = subprocess.Popen(["sleep", "60"])
    began = cl.started_at(child.pid)
    assert began and began == cl.started_at(child.pid)
    child.kill()
    child.wait()
    assert cl.started_at(child.pid) is None


def test_the_unit_runs_the_watch_command():
    calls = []
    real = REAL_WATCHER(lambda argv, **_: calls.append(argv) or SimpleNamespace(returncode=0))
    assert real.start("meshtastic") and real.stop()
    made, ended = calls
    assert made[:2] == ("systemd-run", "--user") and made[-4:] == ("watch", str(os.getpid()), cl.started_at(os.getpid()),
                                                                   "meshtastic")
    assert ended == ("systemctl", "--user", "stop", f"aiov2-lorawan-watch-{os.getpid()}.service")

    def none(*_, **__):
        raise FileNotFoundError
    assert not REAL_WATCHER(none).start("meshtastic")


REAL_WATCHER = cl.Watcher
