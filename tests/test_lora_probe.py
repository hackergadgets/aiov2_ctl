"""Asking the SX1262 whether it is there (#556). No radio: the transfers are canned."""
import os

from ops_agent import lora_probe as lp


def run(answers):
    sent = []

    def transfer(fd, out):
        sent.append(bytes(out))
        return answers(out)
    found = lp.probe(os.devnull, sleep=lambda s: None, transfer=transfer)
    return found, sent


def test_a_real_answer_seen_on_the_board():
    found, sent = run(lambda out: bytes.fromhex("aa2a") if len(out) == 2 else bytes.fromhex("aaaaaaaa1424"))
    assert found[0] is True and "nothing was sent" in found[1]
    # only the two read commands ever go out: 0xC0 GetStatus and 0x1D ReadRegister
    assert set(sent) == {lp.GET_STATUS, lp.READ_SYNC_WORD} and lp.GET_STATUS[0] == 0xC0 and lp.READ_SYNC_WORD[0] == 0x1D


def test_an_empty_or_noisy_bus_is_not_a_radio():
    assert run(lambda out: bytes(len(out)))[0][0] is False
    assert run(lambda out: b"\xff" * len(out))[0][0] is False
    count = iter(range(1000))
    assert run(lambda out: bytes([0x22] * (len(out) - 1) + [next(count) % 250 + 1]))[0][0] is False


def test_a_missing_port():
    assert lp.probe("/no/such/spidev")[0] is False
