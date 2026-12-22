"""Choosing the GPS receiver's satellite systems (#541). gpsd is a stand-in: nothing here reaches a receiver."""
import json
import re

import pytest

import aiov2_ctl as a

GLONASS = b"$GNRMC,private*00\r\n$GPGSV,1,1,00*79\r\n$GLGSV,1,1,00*65\r\n"
BEIDOU = b"$GPGSV,1,1,00*79\r\n$BDGSV,1,1,00*68\r\n"


class Gpsd:
    """Sends GLONASS lines until it acts on a command, then BeiDou ones."""
    def __init__(self, obeys=1, silent=False):
        self.sent, self.obeys, self.silent, self.now = [], obeys, silent, 0.0        # obeys: the nth command, or 0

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
        return b'{"class":"ACK"}\r\n' + (BEIDOU if 0 < self.obeys <= len(self.commands()) else GLONASS)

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


def test_the_sentence_is_the_one_that_was_shared():
    assert a.nmea_sentence("PCAS04,3") == b"$PCAS04,3*1A\r\n"


def test_what_the_receiver_is_on_is_heard_from_its_reports():
    assert heard(GLONASS) == "glonass" and heard(BEIDOU) == "beidou"
    assert heard(b"$GPGSV,1,1,00*79\r\n") is None and a.gps_systems_heard([]) is None


def test_it_changes_over_and_checks_that_it_did():
    gpsd = Gpsd()
    assert gpsd.talk("beidou") == ("beidou", None)
    assert gpsd.commands() == [b"$PCAS04,3*1A\r\n"]       # and no restart, which would throw the fix away
    assert b'"json":true' in gpsd.sent[0]                  # found on the real one: without it nothing gets through
    assert all(json.loads(d.split(b"=", 1)[1].rstrip(b";\n"))["path"] == "/dev/ttyAMA0" for d in gpsd.sent[1:])


def test_it_asks_again_when_the_first_one_is_missed():
    gpsd = Gpsd(obeys=2)
    assert gpsd.talk("beidou") == ("beidou", None) and len(gpsd.commands()) == 2


def test_nothing_is_sent_without_a_choice_or_a_need():
    for choice in (None, "glonass"):
        gpsd = Gpsd()
        assert gpsd.talk(choice) == ("glonass", None) and gpsd.commands() == []


def test_a_receiver_that_is_silent_or_ignores_it():
    silent = Gpsd(silent=True)
    assert silent.talk("beidou")[0] is None and silent.commands() == []     # never sent into the dark
    assert Gpsd(obeys=0).talk("beidou") == ("glonass", "the receiver did not change over")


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


def test_the_command_warns_about_the_fix(config, monkeypatch, capsys):
    rail(monkeypatch, "on")
    monkeypatch.setattr(a, "gps_systems_talk", lambda choice, **kw: (choice, None))
    assert a.gps_systems_command("beidou") == 0
    assert "fix can drop out" in capsys.readouterr().out
    monkeypatch.setattr(a, "gps_systems_talk", lambda choice, **kw: (None, "the receiver was not heard"))
    assert a.gps_systems_command("glonass") == 1 and config == {"gps_systems": "glonass"}
    assert "off and on" in capsys.readouterr().err


def test_a_power_on_always_tries_the_choice_and_fits_the_apps_patience(monkeypatch):
    order, talked = [], []
    monkeypatch.setattr(a, "gps_help_gpsd", lambda: order.append("help"))
    monkeypatch.setattr(a, "rail_on_followup", lambda feature: order.append("look") and False)
    monkeypatch.setattr(a.GpioController, "set_feature", staticmethod(lambda *_: 0))
    monkeypatch.setattr(a, "gps_systems_choice", lambda *_: "beidou")
    monkeypatch.setattr(a, "gps_systems_talk", lambda choice, **kw: talked.append(kw) or (choice, None))
    monkeypatch.setattr(a.sys, "argv", ["aiov2_ctl", "GPS", "on"])
    a.main()
    assert order == ["help", "look"] and len(talked) == 1       # even though the receiver had not been heard yet
    assert 11 + 6 + sum(talked[0].values()) < 40                # data.set_rail gives the command 40 seconds


class Lost(Gpsd):
    """gpsd on the wrong speed: silent until it is told the right one."""
    def told(self):
        return [d for d in self.sent if b'"bps":9600' in d]

    def recv(self, _):
        self.now += 0.3
        if not self.told():
            raise TimeoutError
        return GLONASS


def test_gpsd_is_told_the_speed_only_when_it_is_lost():
    lost = Lost()
    assert a.gps_help_gpsd(connect=lost, clock=lambda: lost.now) is True and len(lost.told()) == 1
    fine = Gpsd()
    assert a.gps_help_gpsd(connect=fine, clock=lambda: fine.now) is True and len(fine.sent) == 1
    silent = Gpsd(silent=True)
    assert a.gps_help_gpsd(connect=silent, clock=lambda: silent.now) is False and silent.now < 12

    def refuse(*_, **__):
        raise ConnectionRefusedError
    assert a.gps_help_gpsd(connect=refuse) is None


def test_the_words_on_the_card():
    from ops_gui import gps_panel as g
    assert [key for key, _ in g.SYSTEMS] == [*a.GPS_SYSTEMS, "default"]
    assert "BeiDou" in g.systems_saved("beidou") and "own setting" in g.systems_saved(None)
    assert "fix can drop out" in g.systems_question("beidou") and "drop out" not in g.systems_question("default")
    assert g.systems_result(1, "Changing.\nSaved, but not changed yet: x.\n") == "Satellites: Saved, but not changed yet: x."
    assert "did not run" in g.systems_result(1, "")
