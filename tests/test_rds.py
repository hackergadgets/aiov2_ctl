"""RDS decoding, tested with a synthetic MPX signal built here: no dongle needed.

Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
The test station encoder (groups_for) is adapted from his rdslib; it lives in the tests only, never in the app.
"""
import numpy as np

from ops_agent import rds

RATE = 240000.0


def make_block(data, name):
    return (data << 10) | (rds.checkword(data) ^ rds.OFFSETS[name])


def group_bits(blocks):
    out = []
    for data, name in blocks:
        blk = make_block(data, name)
        out.extend((blk >> (25 - i)) & 1 for i in range(26))
    return out


def station_groups(pi=0xC201, pty=10, ps="ACE FM", text="Hello from the uConsole"):
    ps = ps.ljust(8)
    groups = []
    for seg in range(4):
        b = (0 << 12) | (pty << 5) | 0x8 | seg
        d = (ord(ps[2 * seg]) << 8) | ord(ps[2 * seg + 1])
        groups.append([(pi, "A"), (b, "B"), (pi, "C'"), (d, "D")])
    text = (text + "\r").ljust(4 * ((len(text) + 4) // 4))
    for seg in range(len(text) // 4):
        b = (2 << 12) | (pty << 5) | seg
        chunk = text[4 * seg:4 * seg + 4]
        c = (ord(chunk[0]) << 8) | ord(chunk[1])
        d = (ord(chunk[2]) << 8) | ord(chunk[3])
        groups.append([(pi, "A"), (b, "B"), (c, "C"), (d, "D")])
    return groups


def mpx_signal(bits, phase=0.7, freq_err=0.0, noise=0.05, seed=1, rate=RATE):
    """Differential coding, biphase symbols, 57 kHz DSB-SC plus pilot, mono audio and noise."""
    e, prev = [], 0
    for b in bits:
        prev ^= b
        e.append(prev)
    n_total = int(len(e) / rds.BIT_RATE * rate)
    t = np.arange(n_total) / rate
    bit_pos = t * rds.BIT_RATE
    k = np.minimum(bit_pos.astype(int), len(e) - 1)
    sign = np.where(np.array(e)[k] == 1, 1.0, -1.0)
    manchester = np.where((bit_pos - np.floor(bit_pos)) < 0.5, 1.0, -1.0) * sign
    rng = np.random.default_rng(seed)
    sub = 0.05 * manchester * np.cos(2 * np.pi * (rds.SUBCARRIER_HZ + freq_err) * t + phase)
    pilot = 0.09 * np.cos(2 * np.pi * 19000 * t)
    audio = 0.5 * np.sin(2 * np.pi * 1000 * t) + 0.2 * np.sin(2 * np.pi * 7300 * t)
    return audio + pilot + sub + noise * rng.standard_normal(n_total)


def test_checkword_and_syndrome():
    blk = make_block(0x1234, "B")
    assert rds.syndrome(blk) == rds.OFFSETS["B"]
    assert rds.correct_block(blk, "B") == (0x1234, False)
    assert rds.correct_block(blk ^ (1 << 17), "B") == (0x1234, True)
    assert rds.correct_block(blk ^ (3 << 4), "B") == (0x1234, True)


def test_decoder_from_bits_with_errors():
    groups = station_groups()
    bits = [1, 0, 1, 1, 0] + sum((group_bits(g) for g in groups * 3), [])
    bits[200] ^= 1
    dec = rds.RdsDecoder()
    dec.push_bits(bits)
    st = dec.state()
    assert st["synced"] and st["pi"] == "C201"
    assert st["ps"] == "ACE FM" and st["ps_complete"]
    assert st["radiotext"] == "Hello from the uConsole"
    assert st["pty_name"] == "Pop music"
    assert dec.blocks_corrected >= 1


def test_full_chain_from_mpx():
    groups = station_groups(ps="RADIO 4", pty=3, text="News at six")
    bits = sum((group_bits(g) for g in groups * 4), [])
    mpx = mpx_signal(bits, phase=2.1, freq_err=0.8)
    rx = rds.RdsReceiver(RATE)
    for i in range(0, len(mpx), 24000):                  # 100 ms blocks, as the audio loop would hand over
        st = rx.feed(mpx[i:i + 24000])
    assert st["synced"]
    assert st["pi"] == "C201"
    assert st["ps"] == "RADIO 4"
    assert st["radiotext"] == "News at six"
    assert st["pty_name"] == "Information"
    assert st["block_error_rate"] < 0.05


def test_noise_alone_finds_nothing():
    rng = np.random.default_rng(3)
    rx = rds.RdsReceiver(RATE)
    st = rx.feed(rng.standard_normal(int(RATE)))
    assert st["ps"] == "" and st["pi"] == ""


def groups_for(pi, ps, rt, pty=0, tp=False, ct=None, version_b=False, ab=0, af=None, di_stereo=True, ptyn=None):
    """A cycle of (A, B, C, D) words for a made-up station: name and text interleaved, then time and PTYN."""
    ps = [ord(c) for c in (ps + " " * 8)[:8]]
    rtb = [ord(c) for c in rt[:64]]
    if len(rtb) < 64:
        rtb.append(0x0D)
    per = 2 if version_b else 4
    while len(rtb) % per:
        rtb.append(0x20)
    nrt = len(rtb) // per
    head = lambda typ: (typ << 12) | (int(version_b) << 11) | (int(tp) << 10) | (pty << 5)
    afc = list(af or [])
    out = []
    for i in range(max(4, nrt)):
        seg = i % 4
        di = 0x4 if (di_stereo and seg == 3) else 0
        if version_b:
            c0 = pi
        else:
            pair = afc[2 * ((i // 2) % max(1, (len(afc) + 1) // 2)):][:2] if afc else []
            codes = [int(round(f * 10)) - 875 for f in pair] + [0xCD] * (2 - len(pair))
            c0 = (0xE0 + len(afc) if afc else 0xE0) << 8 | 0xCD
            if afc and i % 2:
                c0 = codes[0] << 8 | codes[1]
        out.append((pi, head(0) | 1 << 3 | di | seg, c0, ps[2 * seg] << 8 | ps[2 * seg + 1]))
        if i < nrt:
            ch = rtb[per * i:per * i + per]
            if version_b:
                out.append((pi, head(2) | ab << 4 | i, pi, ch[0] << 8 | ch[1]))
            else:
                out.append((pi, head(2) | ab << 4 | i, ch[0] << 8 | ch[1], ch[2] << 8 | ch[3]))
    if ct is not None and not version_b:
        mjd, hour, minute, off = ct
        out.append((pi, head(4) | mjd >> 15, (mjd & 0x7FFF) << 1 | hour >> 4,
                    (hour & 0xF) << 12 | minute << 6 | (0x20 if off < 0 else 0) | abs(off)))
    if ptyn is not None:
        nb = [ord(c) for c in (ptyn + " " * 8)[:8]]
        for seg in (0, 1):
            q = nb[4 * seg:4 * seg + 4]
            out.append((pi, head(10) | seg, q[0] << 8 | q[1], q[2] << 8 | q[3]))
    return out


def word_bits(groups):
    bits = []
    for g in groups:
        version_b = (g[1] >> 11) & 1
        names = ("A", "B", "C'" if version_b else "C", "D")
        bits += group_bits(list(zip(g, names)))
    return bits


def decode_words(groups, repeat=3, **kw):
    dec = rds.RdsDecoder(**kw)
    dec.push_bits([0, 1, 1] + word_bits(groups * repeat))
    return dec


def test_clock_ptyn_af_and_stereo():
    g = groups_for(0xC479, "DIGI FM", "Made-up station", pty=5, tp=True, ct=(60000, 14, 7, -12),
                   af=[88.1, 91.3, 97.7, 104.9], ptyn="BRITPOP")
    st = decode_words(g).state()
    assert st["ps"] == "DIGI FM" and st["ps_full"]
    assert st["radiotext"] == "Made-up station"
    assert st["clock_time"] == "2023-02-25 08:07"
    assert st["ptyn"] == "BRITPOP"
    assert st["pty_name"] == "Education"
    assert st["stereo"] is True and st["music"] is True and st["tp"] is True
    assert st["af"] == ["88.1", "91.3", "97.7", "104.9"]
    assert st["quality"] == 100 and st["fresh"]
    assert st["call"] is None


def test_radiotext_ends_at_carriage_return_in_version_b():
    st = decode_words(groups_for(0xC201, "B SIDE", "Short", version_b=True)).state()
    assert st["radiotext"] == "Short" and "\r" not in st["radiotext"]
    assert st["ps"] == "B SIDE"


def test_rbds_region_names_and_call_sign():
    st = decode_words(groups_for(0x54A8, "WAAA", "Hi", pty=5), region="rbds").state()
    assert st["pty_name"] == "Rock" and st["call"] == "WAAA"
    assert rds.call_sign(0x1000) == "KAAA"
    assert decode_words(groups_for(0x54A8, "WAAA", "Hi", pty=5)).state()["pty_name"] == "Education"


def test_station_change_forgets_the_old_one():
    dec = decode_words(groups_for(0xC201, "FIRST", "Old text"))
    assert dec.state()["ps"] == "FIRST"
    dec.push_bits(word_bits(groups_for(0xC202, "SECOND", "New") * 3))
    st = dec.state()
    assert st["pi"] == "C202" and st["ps"] == "SECOND" and st["radiotext"] == "New"


def test_single_stray_pi_is_not_believed_and_its_group_rejected():
    good = groups_for(0xC201, "STATION", "Steady")
    stray = [(0xBEEF, (0 << 12) | 1 << 3 | 0, 0xE0CD, ord("X") << 8 | ord("X"))]
    dec = decode_words(good)
    dec.push_bits(word_bits(stray + good[:1]))
    st = dec.state()
    assert st["pi"] == "C201" and st["ps"] == "STATION"


def test_no_correction_straight_after_a_bad_block():
    g = groups_for(0xC201, "STATION", "Steady")
    dec = decode_words(g)
    bits = word_bits(g[:1])
    bits[26 + 3] ^= 1                                 # block B: one wrong bit, would be corrected
    bits[26 + 10] ^= 1
    bits[26 + 20] ^= 1                                 # three scattered wrong bits: beyond repair
    bits[52 + 5] ^= 1                                  # block C: one wrong bit, right after the bad block
    before = dec.blocks_corrected
    dec.push_bits(bits)
    assert dec.blocks_corrected == before
    assert dec.blocks_bad >= 2


def test_sync_drops_on_a_bad_window_and_quality_is_reported():
    dec = decode_words(groups_for(0xC201, "STATION", "Steady"))
    assert dec.synced
    rng = np.random.default_rng(7)
    dec.push_bits(rng.integers(0, 2, 26 * 120).tolist())
    assert not dec.synced
    assert dec.state()["quality"] is None


def test_freshness_follows_the_clock():
    now = [100.0]
    dec = rds.RdsDecoder(clock=lambda: now[0])
    dec.push_bits([0, 1] + word_bits(groups_for(0xC201, "FRESH", "x") * 3))
    assert dec.state()["fresh"]
    now[0] += 11
    assert not dec.state()["fresh"]


def test_receiver_reset_clears_everything():
    rx = rds.RdsReceiver(RATE)
    rx.decoder.push_bits(word_bits(groups_for(0xC201, "FIRST", "Old") * 3))
    rx.reset()
    st = rx.state()
    assert st["ps"] == "" and st["pi"] == "" and not st["synced"]
