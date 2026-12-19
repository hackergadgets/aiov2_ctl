"""Tests for the DMR Tier II burst classifier (ops_agent/dmrgate.py).

Clean-room: the bursts here are built synthetically from the ETSI TS 102 361 frame facts, not
captured off air. No radio is needed. The one encrypted case checks that the voice payload is
dropped rather than exposed.
"""
import pytest

from ops_agent import dmrgate


def int_to_bits(value, width):
    return [(value >> (width - 1 - i)) & 1 for i in range(width)]


def hex_to_bits(hexstr):
    return int_to_bits(int(hexstr, 16), len(hexstr) * 4)


def make_sync_burst(sync_hex, first=None, last=None):
    """A 264 bit burst whose 48 bit middle is the given SYNC pattern."""
    first = first if first is not None else [0] * dmrgate.MIDDLE_START
    last = last if last is not None else [0] * (dmrgate.BURST_BITS - dmrgate.MIDDLE_END)
    return first + hex_to_bits(sync_hex) + last


def make_data_burst(sync_hex, cc, data_type_code):
    """A data SYNC burst with the Slot Type (colour code + data type) placed around the SYNC."""
    bits = make_sync_burst(sync_hex)
    slot_type_info = int_to_bits(cc, 4) + int_to_bits(data_type_code, 4)  # 8 info bits
    # First 8 bits of the 20 bit Slot Type live in the 10 bits just before the SYNC.
    for i, b in enumerate(slot_type_info):
        bits[dmrgate.SLOT_TYPE_PRE[0] + i] = b
    return bits


def make_embedded_burst(cc, pi, lcss, voice_fill=1):
    """A voice burst B to F: EMB (split 8 + 8) around a 32 bit fragment, voice bits either side."""
    emb = int_to_bits(cc, 4) + [pi] + int_to_bits(lcss, 2) + [0] * 9  # 16 EMB bits
    fragment = [1, 0] * 16  # 32 bits, arbitrary
    middle = emb[0:8] + fragment + emb[8:16]
    assert len(middle) == dmrgate.MIDDLE_BITS
    first = [voice_fill] * dmrgate.MIDDLE_START
    last = [voice_fill] * (dmrgate.BURST_BITS - dmrgate.MIDDLE_END)
    return first + middle + last


def make_full_lc(flco, fid, service_options, dst, src, pf=0):
    return (
        [pf, 0]
        + int_to_bits(flco, 6)
        + int_to_bits(fid, 8)
        + int_to_bits(service_options, 8)
        + int_to_bits(dst, 24)
        + int_to_bits(src, 24)
    )


def test_as_bits_forms():
    assert dmrgate.as_bits("1010") == [1, 0, 1, 0]
    assert dmrgate.as_bits("10 10") == [1, 0, 1, 0]
    assert dmrgate.as_bits([1, 0, 1]) == [1, 0, 1]
    assert dmrgate.as_bits(bytearray([1, 0, 1])) == [1, 0, 1]
    with pytest.raises(ValueError):
        dmrgate.as_bits([0, 2])


def test_bits_to_hex_round_trip():
    assert dmrgate.bits_to_hex(hex_to_bits("755FD7DF75F7")) == "755FD7DF75F7"
    with pytest.raises(ValueError):
        dmrgate.bits_to_hex([1, 0, 1])  # not a multiple of four


def test_classify_sync_all_patterns():
    assert dmrgate.classify_sync(hex_to_bits("755FD7DF75F7")) == ("bs", "voice", None)
    assert dmrgate.classify_sync(hex_to_bits("DFF57D75DF5D")) == ("bs", "data", None)
    assert dmrgate.classify_sync(hex_to_bits("5D577F7757FF")) == ("dm", "voice", 1)
    assert dmrgate.classify_sync(hex_to_bits("7DFFD5F55D5F")) == ("dm", "voice", 2)
    assert dmrgate.classify_sync(hex_to_bits("000000000000")) is None
    with pytest.raises(ValueError):
        dmrgate.classify_sync([0] * 10)


def test_voice_sync_burst_exposes_payload():
    burst = make_sync_burst("755FD7DF75F7", first=[1] * 108, last=[1] * 108)
    info = dmrgate.classify_burst(burst)
    assert info.is_voice and not info.is_data
    assert info.sync == ("bs", "voice", None)
    assert info.encrypted is False
    assert info.voice_payload == [1] * 216


def test_direct_mode_sync_gives_slot():
    info = dmrgate.classify_burst(make_sync_burst("7DFFD5F55D5F"))
    assert info.slot == 2
    assert info.is_voice


def test_data_burst_slot_type():
    burst = make_data_burst("DFF57D75DF5D", cc=13, data_type_code=0b0011)  # CSBK
    info = dmrgate.classify_burst(burst)
    assert info.is_data and not info.is_voice
    assert info.colour_code == 13
    assert info.data_type == "csbk"
    assert info.voice_payload is None


def test_pi_header_marks_encrypted():
    burst = make_data_burst("DFF57D75DF5D", cc=1, data_type_code=0b0000)  # PI header
    info = dmrgate.classify_burst(burst)
    assert info.data_type == "pi_header"
    assert info.encrypted is True
    assert info.voice_payload is None


def test_embedded_voice_colour_code_and_lcss():
    burst = make_embedded_burst(cc=7, pi=0, lcss=dmrgate.LCSS_FIRST, voice_fill=1)
    info = dmrgate.classify_burst(burst)
    assert info.is_voice
    assert info.colour_code == 7
    assert info.lcss == dmrgate.LCSS_FIRST
    assert info.encrypted is False
    assert info.voice_payload == [1] * 216


def test_embedded_privacy_indicator_drops_voice():
    burst = make_embedded_burst(cc=7, pi=1, lcss=dmrgate.LCSS_SINGLE, voice_fill=1)
    info = dmrgate.classify_burst(burst)
    assert info.encrypted is True
    assert info.voice_payload is None  # never exposed when encrypted


def test_cach_sets_slot():
    burst = make_sync_burst("755FD7DF75F7")
    cach = [0, 1, 0, 0, 0, 0, 0]  # AT=0, TC=1 -> slot 2
    info = dmrgate.classify_burst(burst, cach_bits=cach)
    assert info.slot == 2
    assert dmrgate.read_cach([0, 0, 1, 0, 0, 0, 0])["slot"] == 1


def test_full_lc_group_call():
    lc = make_full_lc(dmrgate.FLCO_GROUP, fid=0, service_options=0x00, dst=9, src=2001)
    parsed = dmrgate.parse_full_lc(lc)
    assert parsed["call_type"] == "group"
    assert parsed["dst"] == 9 and parsed["src"] == 2001
    assert parsed["emergency"] is False
    assert parsed["protected"] is False


def test_full_lc_private_and_emergency():
    lc = make_full_lc(dmrgate.FLCO_PRIVATE, fid=0, service_options=0x80, dst=3101, src=2001)
    parsed = dmrgate.parse_full_lc(lc)
    assert parsed["call_type"] == "private"
    assert parsed["emergency"] is True


def test_full_lc_protect_flag_marks_encrypted():
    lc = make_full_lc(dmrgate.FLCO_GROUP, fid=0, service_options=0x00, dst=9, src=2001, pf=1)
    burst = make_sync_burst("755FD7DF75F7", first=[1] * 108, last=[1] * 108)
    info = dmrgate.classify_burst(burst, lc_bits=lc)
    assert info.call_type == "group"
    assert info.encrypted is True
    assert info.voice_payload is None  # protected LC drops the voice too


def test_classify_burst_with_lc_sets_call_parties():
    lc = make_full_lc(dmrgate.FLCO_PRIVATE, fid=0, service_options=0x00, dst=3101, src=2001)
    burst = make_embedded_burst(cc=1, pi=0, lcss=dmrgate.LCSS_CONTINUATION)
    info = dmrgate.classify_burst(burst, lc_bits=lc)
    assert info.call_type == "private"
    assert info.dst == 3101 and info.src == 2001
    assert info.voice_payload == [1] * 216  # not encrypted, so payload is kept


def test_bad_lengths_raise():
    with pytest.raises(ValueError):
        dmrgate.classify_burst([0] * 100)
    with pytest.raises(ValueError):
        dmrgate.parse_full_lc([0] * 70)
    with pytest.raises(ValueError):
        dmrgate.read_slot_type([0] * 100)
