# SPDX-License-Identifier: MIT
# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""406 MHz beacon reader against the C/S T.001 Annex B worked examples, plus synthesised bursts.

THE SYNTHESISER LIVES HERE ONLY, as a signal source for the decoder. It is never shipped in ops_agent:
a beacon synthesiser on the kit is a false distress alert waiting to happen.
"""
import json
import wave

import numpy as np
import pytest

from ops_agent import epirb as ep

B1_BITS = ('0101 0110 1110 0110 1000 0000 0100'
           '0000 0000 0010 0010 0000 0010 0000'
           '0000 1001 0110 0101 0101 0010 0101'
           '0000').replace(' ', '')
B1_PDF1 = B1_BITS[:61]
B1_WANT = '001011001010101001001'
B2_PDF2 = '10010101110000000000010111'
B2_WANT = '000101010001'
SYNC24 = ep.SYNC_BITS + ep.FRAME_NORMAL


def _flip(s, *pos):
    out = list(s)
    for p in pos:
        out[p] = '1' if out[p] == '0' else '0'
    return ''.join(out)


def burst(frame, rate=48000, self_test=False, snr_db=None, offset_hz=0.0, seed=1):
    """TEST ONLY: a beacon burst as I/Q, biphase-L at +/-1.1 rad after 160 ms of carrier."""
    if self_test:
        frame = frame[:15] + ep.FRAME_TEST + frame[24:]
    chips = []
    for b in frame:
        chips += [1, 0] if b == '1' else [0, 1]
    spc = rate / (ep.BAUD * ep.CHIPS)
    lead = int(ep.CARRIER_MS / 1000.0 * rate)
    n = lead + int(len(chips) * spc)
    ph = np.zeros(n)
    for i, c in enumerate(chips):
        ph[lead + int(i * spc):lead + int((i + 1) * spc)] = 1.1 if c else -1.1
    t = np.arange(n) / float(rate)
    iq = np.exp(1j * (ph + 2 * np.pi * offset_hz * t)).astype(np.complex64)
    if snr_db is not None:
        rng = np.random.default_rng(seed)
        p = 10 ** (-snr_db / 20.0)
        iq = iq + (rng.normal(0, p, n) + 1j * rng.normal(0, p, n)).astype(np.complex64)
    return iq


def uk_frame(mid=232, lat=50.5, lon=1.0):
    """A long standard-location EPIRB (MMSI) frame registered to `mid`, with both BCH fields valid."""
    b = ['0'] * 144
    b[:24] = list(SYNC24)

    def put(a, z, v, w):
        b[a - 1:z] = list(format(int(v), '0%db' % w))
    put(25, 25, 1, 1)
    put(26, 26, 0, 1)
    put(27, 36, mid, 10)
    put(37, 40, 0b0010, 4)
    put(65, 65, 0, 1)
    put(66, 74, int(lat / 0.25), 9)            # 50.5 N by default
    put(75, 75, 1, 1)
    put(76, 85, int(lon / 0.25), 10)           # 1.0 W by default
    put(113, 113, 1, 1)
    put(114, 118, 6, 5)
    s = ''.join(b)
    s = s[:85] + ep.bch(s[24:85], ep.BCH1_G, 21) + s[106:]
    s = s[:132] + ep.bch(s[106:132], ep.BCH2_G, 12)
    return s


def silence(rate, secs, seed=0):
    rng = np.random.default_rng(seed)
    n = int(rate * secs)
    return (rng.normal(0, 0.01, n) + 1j * rng.normal(0, 0.01, n)).astype(np.complex64)


def write_wav(path, iq, rate):
    a = np.empty(len(iq) * 2, dtype='<i2')
    a[0::2] = np.clip(iq.real * 16000, -32767, 32767)
    a[1::2] = np.clip(iq.imag * 16000, -32767, 32767)
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(a.tobytes())


def write_cu8(path, iq, rate, freq_hz):
    u = np.empty(len(iq) * 2, dtype=np.uint8)
    u[0::2] = np.clip(iq.real * 100 + 127.5, 0, 255)
    u[1::2] = np.clip(iq.imag * 100 + 127.5, 0, 255)
    path.write_bytes(u.tobytes())
    path.with_suffix('.json').write_text(json.dumps({'sample_rate': rate, 'freq_hz': freq_hz}))


def test_annex_b_worked_examples():
    assert ep.bch(B1_PDF1, ep.BCH1_G, 21) == B1_WANT == B1_BITS[61:82]
    assert ep.bch(B2_PDF2, ep.BCH2_G, 12) == B2_WANT
    assert ep.syndrome(B1_PDF1 + B1_WANT, ep.BCH1_G, 21) == 0
    assert ep.syndrome(_flip(B1_PDF1 + B1_WANT, 60), ep.BCH1_G, 21) != 0


@pytest.mark.parametrize('pos', [0, 7, 40, 60, 81])
def test_single_error_corrected(pos):
    field = B1_PDF1 + B1_WANT
    fixed, where, good = ep.correct(_flip(field, pos), ep.BCH1_G, 21)
    assert good and where == [pos] and fixed == field


def test_double_and_triple_errors():
    field = B1_PDF1 + B1_WANT
    fixed, where, good = ep.correct(_flip(field, 3, 55), ep.BCH1_G, 21)
    assert good and where == [3, 55] and fixed == field
    _, _, good = ep.correct(_flip(field, 2, 30, 70), ep.BCH1_G, 21)
    assert not good


def test_sample_message_decodes():
    m = ep.decode(SYNC24 + B1_BITS)
    assert m['format'] == 'short'
    assert m['hex_id'] == 'ADCD00800440401'
    assert m['country'] == 366 and ep.country(366)['name'] == 'United States'
    assert m['kind'] == 'user' and 'serial' in m['protocol']
    assert 'error correction clean' in ep.words(m)


def test_decode_refuses_wrong_length():
    with pytest.raises(ep.Refused):
        ep.decode('1' * 100)


def test_user_location_from_worked_example():
    bits = '0' * 24 + '1' + '0' * 81 + B2_PDF2 + B2_WANT
    p = ep.position_user(bits)
    assert abs(p['lat'] - (43 + 32 / 60.0)) < 1e-4
    assert abs(p['lon'] - (1 + 28 / 60.0)) < 1e-4
    assert p['source'] == 'internal'


@pytest.mark.parametrize('mid', [232, 233, 234, 235])
def test_uk_country_codes(mid):
    m = ep.decode(uk_frame(mid))
    c = ep.country(m['country'])
    assert c['uk'] and c['name'] == 'United Kingdom'
    assert 'United Kingdom' in ep.words(m)
    level, text = ep.banner(m)
    assert level == 'alert' and 'Coastguard' in text and '999' in text
    assert abs(m['position']['lat'] - (50.5 + 6 / 60.0)) < 1e-4
    assert m['position']['lon'] < 0


def test_non_uk_and_unknown_country():
    assert not ep.country(227)['uk']
    assert ep.country(999)['name'] == 'MID 999'
    assert ep.country(None)['name'] == 'unknown'


def test_banner_self_test_and_unreliable():
    m = ep.decode(uk_frame(), self_test=True)
    assert ep.banner(m)[0] == 'test'
    bad = ep.decode(_flip(uk_frame(), 30, 40, 50, 60))
    assert ep.banner(bad)[0] == 'unreliable'
    assert 'FAILED' in ep.words(bad)
    assert ep.banner(None)[0] == 'none'


def test_burst_read_back_with_corrected_bit():
    frame = _flip(uk_frame(234), 50)
    m = ep.read_burst(burst(frame, offset_hz=300.0, snr_db=20), 48000)
    assert m['country'] == 234 and m['bch1']['ok'] and m['bch1']['corrected']
    assert m['hex_id'] == ep.decode(uk_frame(234))['hex_id']


def test_self_test_pattern_seen():
    m = ep.read_burst(burst(uk_frame(), self_test=True), 48000)
    assert m['self_test']


def test_beacons_in_wav(tmp_path):
    rate = 48000
    iq = np.concatenate([silence(rate, 0.5), burst(uk_frame(232), snr_db=25), silence(rate, 0.5, 1),
                         burst(SYNC24 + B1_BITS, snr_db=25, seed=2), silence(rate, 0.5, 2)])
    p = tmp_path / 'baseband_406025000Hz.wav'
    write_wav(p, iq, rate)
    r = ep.beacons_in(p)
    assert r['file']['mhz'] == pytest.approx(406.025)
    assert len(r['beacons']) == 2
    uk = r['beacons'][0]
    assert uk['uk'] and uk['banner'][0] == 'alert'
    assert r['beacons'][1]['hex_id'] == 'ADCD00800440401'
    assert '2 beacon bursts' in r['summary']


def test_beacons_in_wideband_cu8(tmp_path):
    rate = 480000
    iq = np.concatenate([silence(rate, 0.3), burst(uk_frame(235), rate=rate, offset_hz=25000.0),
                         silence(rate, 0.3, 1)])
    p = tmp_path / 'iq-20261218-120000-406.000MHz.cu8'
    write_cu8(p, iq, rate, 406.0e6)
    r = ep.beacons_in(p)
    assert r['file']['mhz'] == pytest.approx(406.0)
    assert len(r['beacons']) == 1 and r['beacons'][0]['country'] == 235


def test_off_band_and_refusals(tmp_path):
    p = tmp_path / 'iq-20261218-120000-145.500MHz.wav'
    write_wav(p, silence(48000, 0.5), 48000)
    r = ep.beacons_in(p)
    assert r['beacons'] == [] and 'NOT in the 406.0 to 406.1 MHz' in r['summary']
    with pytest.raises(ep.Refused):
        ep.beacons_in(tmp_path / 'missing.wav')
    raw = tmp_path / 'x.cu8'
    raw.write_bytes(b'\x80' * 100)
    with pytest.raises(ep.Refused):
        ep.beacons_in(raw)


def test_no_transmit_or_synth_in_module():
    import inspect
    src = inspect.getsource(ep)
    for word in ('def burst', 'def synth', 'def encode', 'transmit(', 'hackrf_transfer', 'subprocess'):
        assert word not in src


def test_notification_and_watch_event_for_uk_beacon():
    m = ep.decode(uk_frame(232))
    note = ep.notification(m)
    assert note and note["level"] == "hot" and "(UK)" in note["title"]
    assert "Coastguard" in note["body"] and m["hex_id"] in note["title"]
    ev = ep.event(m)
    assert ev["kind"] == "beacon" and ev["fields"]["hex_id"] == m["hex_id"]
    assert abs(ev["fields"]["lat"] - 50.5) < 0.2


def test_no_notification_for_self_test_or_unreliable():
    assert ep.notification(ep.decode(uk_frame(232), self_test=True)) is None
    bad = ep.decode(_flip(uk_frame(232), 30, 40, 50, 60))
    assert ep.notification(bad) is None


def test_watchlist_beacon_rule_hits_and_adapter_notifies():
    from ops_gui import watchlist as wl
    from ops_gui import decoders_panel as dp
    m = ep.decode(uk_frame(233))
    m["banner"] = ep.banner(m)
    m["words"] = ep.words(m)
    rule = wl.make_rule("beacon", m["hex_id"].lower())
    assert rule and wl.make_rule("beacon", "XYZ") is None
    events = []
    a = dp.RecordingAdapter("epirb")
    a.on_event = events.append
    lines = a.epirb_lines({"summary": "1 beacon burst", "beacons": [m]})
    assert lines[0] == "1 beacon burst" and lines[1].startswith("!! Recorded 406 MHz")
    assert events[0]["notify"]["source"] == "epirb"
    assert wl.match([rule], dict(events[0], source="epirb"))


def test_hex_id_stable_as_beacon_moves_and_position_bits_defaulted():
    """C/S T.001: the 15 Hex ID of a standard location beacon has bits 65-85 at their defaults."""
    a, b = ep.decode(uk_frame(232)), ep.decode(uk_frame(232, lat=55.25, lon=3.5))
    assert a["position"] != b["position"]
    assert a["hex_id"] == b["hex_id"]
    v = format(int(a["hex_id"], 16), "060b")
    assert v[65 - 26:] == "0111111111" + "01111111111"


def test_country_read_after_bch_correction():
    m = ep.decode(_flip(uk_frame(232), 30))                  # bit 31 is inside the country field
    assert m["bch1"]["ok"] and m["country"] == 232
    assert m["hex_id"] == ep.decode(uk_frame(232))["hex_id"]


def test_self_test_and_unreliable_never_reach_watch_list():
    from ops_gui import decoders_panel as dp
    test = ep.decode(uk_frame(232), self_test=True)
    bad = ep.decode(_flip(uk_frame(232), 30, 40, 50, 60))
    assert ep.event(test) is None and ep.event(bad) is None
    events = []
    a = dp.RecordingAdapter("epirb")
    a.on_event = events.append
    lines = a.epirb_lines({"summary": "2 beacon bursts", "beacons": [test, bad]})
    assert events == [] and len(lines) > 1


def test_coastguard_instruction_shown_in_full():
    from ops_gui import notify
    note = ep.notification(ep.decode(uk_frame(232)))
    assert len(note["body"]) > 160
    e = notify.Center().add(**note)
    assert e["body"].endswith(ep.UK_COASTGUARD)


def _with_code(code, mid=232, lat=50.5, lon=1.0):
    s = uk_frame(mid, lat, lon)
    s = s[:36] + format(code, "04b") + s[40:]
    s = s[:85] + ep.bch(s[24:85], ep.BCH1_G, 21) + s[106:]
    return s


def test_national_test_protocol_is_a_test_not_an_alert():
    m = ep.decode(_with_code(0b1111))
    assert ep.reliable(m) and ep.banner(m)[0] == "test"
    assert ep.notification(m) is None and ep.event(m) is None


def test_default_position_bits_mean_no_fix():
    s = uk_frame(232)
    s = s[:64] + "0111111111" + "01111111111" + s[85:]
    s = s[:85] + ep.bch(s[24:85], ep.BCH1_G, 21) + s[106:]
    m = ep.decode(s)
    assert ep.reliable(m) and m["position"] is None


def test_long_flag_on_short_capture_is_unreliable():
    s = uk_frame(232)[:112]
    m = ep.decode(s)
    assert m["format"] == "long" and not ep.reliable(m) and ep.notification(m) is None


def test_rls_hex_id_stable_as_beacon_moves():
    a, b = ep.decode(_with_code(0b1101)), ep.decode(_with_code(0b1101, lat=55.25, lon=3.5))
    assert a["hex_id"] == b["hex_id"]


def test_recording_lines_for_self_test_raise_no_decoder_event():
    from ops_gui import decoders_panel as dp
    test = ep.decode(uk_frame(232), self_test=True)
    import time
    a = dp.RecordingAdapter("epirb", read=lambda p: a.epirb_lines({"summary": "1 beacon burst", "beacons": [test]}))
    events = []
    a.on_event = events.append
    a.heard = lambda *args, **kw: events.append(args)
    a.start("x")
    for _ in range(200):
        if not a.busy:
            break
        time.sleep(0.01)
    assert not a.busy and a.lines() and events == []


def _user_frame(code, pos_bits=None):
    s = uk_frame(232)
    s = s[:25] + "1" + s[26:36] + format(code, "03b") + s[39:]
    if pos_bits is not None:
        s = s[:107] + pos_bits + s[132:]
    s = s[:85] + ep.bch(s[24:85], ep.BCH1_G, 21) + s[106:]
    s = s[:132] + ep.bch(s[106:132], ep.BCH2_G, 12)
    return s


def test_orbitography_is_not_an_alert():
    m = ep.decode(_user_frame(0b000))
    assert ep.reliable(m) and ep.notification(m) is None and ep.event(m) is None


def test_user_location_no_fix_defaults_mean_no_position():
    m = ep.decode(_user_frame(0b010, ep.USER_LOC_DEFAULT))
    assert ep.reliable(m) and m["position"] is None


@pytest.mark.parametrize("code,start,field", [
    (0b1101, 41, "11"), (0b1001, 43, "0"*24), (0b1001, 43, "1"*24),
    (0b1001, 67, "1111110101111111010"),
])
def test_special_protocols_do_not_trigger_live_alerts(code, start, field):
    raw = _with_code(code)
    offset = start - 1
    raw = raw[:offset] + field + raw[offset + len(field):]
    raw = raw[:85] + ep.bch(raw[24:85], ep.BCH1_G, 21) + raw[106:]
    decoded = ep.decode(raw)
    assert ep.reliable(decoded)
    assert ep.banner(decoded)[0] in ("test", "cancellation")
    assert ep.event(decoded) is None and ep.notification(decoded) is None


def test_recorder_sidecar_and_burst_across_blocks(tmp_path, monkeypatch):
    from ops_agent import recorder
    rate = 480000
    monkeypatch.setattr(ep, "CHUNK", 32768)
    iq = np.concatenate([silence(rate, 0.6), burst(uk_frame(235), rate=rate, offset_hz=25000.0),
                         silence(rate, 0.6, 1)])
    raw = np.clip(iq.view(np.float32) * 100 + 127.5, 0, 255).astype(np.uint8)
    with recorder.IQWriter(406000000, rate, folder=tmp_path, min_free_bytes=0) as writer:
        writer.write(raw.tobytes())
    result = ep.beacons_in(writer.path)
    assert result["file"]["sample_rate"] == rate
    assert result["file"]["mhz"] == 406
    message, = result["beacons"]
    assert message["country"] == 235
    assert message["at"] == pytest.approx(0.6, abs=0.02)
    assert ep.event(message)["fields"]["hex_id"] == message["hex_id"]


def test_envelope_never_reads_a_whole_long_recording(monkeypatch):
    monkeypatch.setattr(ep, "CHUNK", 8192)
    requests = []

    def read(start, stop):
        assert stop - start <= ep.CHUNK
        requests.append((start, stop))
        return np.zeros(stop - start, dtype=np.complex64)

    assert list(ep._burst_windows(read, 48000 * 180, 48000)) == []
    assert requests[0][0] == 0 and requests[-1][1] == 48000 * 180
    assert all(left[1] == right[0] for left, right in zip(requests, requests[1:]))


@pytest.mark.parametrize("data,rate", [(b"", 48000), (b"abc", 48000), (b"ab", -1), (b"ab", float("inf"))])
def test_bad_recordings_refused_before_processing(tmp_path, data, rate):
    path = tmp_path / "invalid.cu8"
    path.write_bytes(data)
    with pytest.raises(ep.Refused):
        ep.beacons_in(path, sample_rate=rate)
