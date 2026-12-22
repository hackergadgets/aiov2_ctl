"""Choosing the GPS receiver's satellite systems (#541). gpsd is a stand-in: nothing here reaches a receiver."""
import json
import re

import pytest

import aiov2_ctl as a

GLONASS = b"$GNRMC,private*00\r\n$GPGSV,1,1,00*79\r\n$GLGSV,1,1,00*65\r\n"
BEIDOU = b"$GPGSV,1,1,00*79\r\n$BDGSV,1,1,00*68\r\n"


class Gpsd:
    """Sends GLONASS lines until it is given both commands, then BeiDou ones."""
    def __init__(self, obeys=True, silent=False):
        self.sent, self.obeys, self.silent, self.now = [], obeys, silent, 0.0

    def __call__(self, where, timeout):
        assert where == ("127.0.0.1", 2947)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def settimeout(self, _):
        pass

    def sendall(self, data):
        self.sent.append(data)

    def commands(self):
        return [bytes.fromhex(m[1].decode()) for m in (re.search(rb'"hexdata":"([0-9a-f]+)"', d) for d in self.sent) if m]

    def recv(self, _):
        self.now += 0.5
        if self.silent:
            raise TimeoutError
        return BEIDOU if self.obeys and len(self.commands()) == 2 else GLONASS

    def talk(self, choice, **kw):
        return a.gps_systems_talk(choice, connect=self, clock=lambda: self.now, **kw)


@pytest.fixture
def config(monkeypatch):
    store = {}
    monkeypatch.setattr(a, "load_config", lambda: dict(store))
    monkeypatch.setattr(a, "save_config", lambda new: (store.clear(), store.update(new), True)[-1])
    monkeypatch.setattr(a, "_sudo_user_config", lambda *_: {})
    return store


def rail(monkeypatch, state):
    monkeypatch.setattr(a.GpioController, "rail_state", staticmethod(lambda pin: state))


def heard(raw):
    return a.gps_systems_heard(raw.decode().split("\r\n"))


def test_the_sentences_are_the_ones_that_were_shared():
    assert a.nmea_sentence("PCAS04,3") == b"$PCAS04,3*1A\r\n"
    assert a.nmea_sentence(a.GPS_RESTART) == b"$PCAS10,2*1E\r\n"


def test_what_the_receiver_is_on_is_heard_from_its_reports():
    assert heard(GLONASS) == "glonass" and heard(BEIDOU) == "beidou"
    assert heard(b"$GPGSV,1,1,00*79\r\n") is None and a.gps_systems_heard([]) is None


def test_it_changes_over_and_checks_that_it_did():
    gpsd = Gpsd()
    assert gpsd.talk("beidou") == ("beidou", None)
    assert gpsd.commands() == [b"$PCAS04,3*1A\r\n", b"$PCAS10,2*1E\r\n"]
    assert all(json.loads(d.split(b"=", 1)[1].rstrip(b";\n"))["path"] == "/dev/ttyAMA0" for d in gpsd.sent[1:])


def test_nothing_is_sent_without_a_choice_or_a_need():
    for choice in (None, "glonass"):
        gpsd = Gpsd()
        assert gpsd.talk(choice) == ("glonass", None) and gpsd.commands() == []


def test_a_receiver_that_is_silent_or_ignores_it():
    silent = Gpsd(silent=True)
    assert silent.talk("beidou")[0] is None and silent.commands() == []     # never sent into the dark
    assert Gpsd(obeys=False).talk("beidou") == ("glonass", "the receiver did not change over")


def test_no_gpsd():
    def refuse(*_, **__):
        raise ConnectionRefusedError
    assert "gpsd is not running" in a.gps_systems_talk("beidou", connect=refuse)[1]


def test_power_on_sends_a_saved_choice_and_nothing_otherwise(config, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(a, "gps_systems_talk", lambda choice, **kw: asked.append(choice) or (choice, None))
    a.gps_systems_after_power_on()
    assert asked == [] and capsys.readouterr().out == ""
    config["gps_systems"] = "rm -rf"                    # not one of ours: ignored
    a.gps_systems_after_power_on()
    assert asked == []
    config["gps_systems"] = "beidou"
    a.gps_systems_after_power_on()
    assert asked == ["beidou"] and "BeiDou again" in capsys.readouterr().out


def test_the_command_saves_even_with_the_rail_off(config, monkeypatch, capsys):
    monkeypatch.setattr(a, "gps_systems_talk", lambda *_, **__: pytest.fail("spoke to the receiver"))
    rail(monkeypatch, "off")
    assert a.gps_systems_command("beidou") == 0 and config == {"gps_systems": "beidou"}
    assert a.gps_systems_command("status") == 0 and "BeiDou" in capsys.readouterr().out
    assert a.gps_systems_command("default") == 0 and config == {}


def test_the_command_warns_that_the_fix_is_lost(config, monkeypatch, capsys):
    rail(monkeypatch, "on")
    monkeypatch.setattr(a, "gps_systems_talk", lambda choice, **kw: (choice, None))
    assert a.gps_systems_command("beidou") == 0
    assert "fix is lost" in capsys.readouterr().out
    monkeypatch.setattr(a, "gps_systems_talk", lambda choice, **kw: (None, "the receiver was not heard"))
    assert a.gps_systems_command("glonass") == 1 and config == {"gps_systems": "glonass"}


def test_the_words_on_the_card():
    from ops_gui import gps_panel as g
    assert [key for key, _ in g.SYSTEMS] == [*a.GPS_SYSTEMS, "default"]
    assert "BeiDou" in g.systems_saved("beidou") and "own setting" in g.systems_saved(None)
    assert "fix is lost" in g.systems_question("beidou") and "fix is lost" not in g.systems_question("default")
    assert g.systems_result(1, "Changing.\nSaved, but not changed yet: x.\n") == "Satellites: Saved, but not changed yet: x."
    assert "did not run" in g.systems_result(1, "")
