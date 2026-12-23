"""The internal card appears over a second after its rail comes on, and its socket may also be empty."""
import pytest

import aiov2_ctl as ctl


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(ctl.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(ctl, "rail_reads_off", lambda feature: False)
    return now


def follow(clock, monkeypatch, appears_at):
    monkeypatch.setattr(ctl, "usb_ids_present",
                        lambda: {ctl.INTERNAL_CARD_USB_ID} if clock[0] >= appears_at else set())

    def sleep(seconds):
        clock[0] += seconds
    return ctl.rail_on_followup("USB", sleep=sleep)


def test_a_card_that_takes_a_moment_is_found(clock, monkeypatch, capsys):
    assert follow(clock, monkeypatch, 101.3)
    out = capsys.readouterr().out
    assert "card is on USB" in out and "not on USB" not in out and clock[0] < 102


def test_an_empty_socket_is_said_calmly_after_a_short_wait(clock, monkeypatch, capsys):
    assert follow(clock, monkeypatch, 1e9)
    out = capsys.readouterr().out
    assert "expected with nothing fitted" in out and "WARNING" not in out and 104 <= clock[0] < 105
