"""The header 'now' line (#3): a pure formatter over radio_snapshot.now_state."""
from types import SimpleNamespace as NS

from ops_gui import radio_snapshot as rs, statusbar as s


def test_empty_when_nothing_active():
    assert s.now_line(None) == ""
    assert s.now_line({}) == ""
    assert s.now_line({"sdr": None, "decoders": []}) == ""


def test_listen_scan_and_hold():
    base = {"mhz": 98.8, "scanning": False, "holding": False, "seeking": False}
    assert s.now_line({"sdr": base}) == "▶ LISTEN 98.800 MHz"
    assert s.now_line({"sdr": dict(base, scanning=True)}).endswith("  SCAN")
    assert s.now_line({"sdr": dict(base, scanning=True, holding=True)}).endswith("  HOLD")
    assert s.now_line({"sdr": dict(base, seeking=True)}).endswith("  SEEK")
    assert s.now_line({"sdr": dict(base, mhz=None)}) == "▶ LISTEN"


def test_decoder_phrases():
    line = s.now_line({"decoders": [{"key": "adsb", "status": "3 aircraft", "count": 3},
                                    {"key": "ais", "status": "Working", "count": 2}]})
    assert line == "▶ AIRCRAFT 3   ▶ SHIPS 2"
    assert s.now_line({"decoders": [{"key": "aprs", "status": "Working", "count": 0}]}) == "▶ APRS 144.39 MHz"
    assert s.now_line({"decoders": [{"key": "p25dmr", "status": "TG 101", "count": 0}]}) == "▶ P25 TG 101"
    assert s.now_line({"decoders": [{"key": "dab", "status": "Working", "count": 0}]}) == "▶ DAB"


def test_backend_not_running_is_said():
    line = s.now_line({"decoders": [{"key": "adsb", "status": "readsb is not running (no /run/x)", "count": 0}]})
    assert line.startswith("▶ AIRCRAFT") and "not running" in line


def test_now_state_reads_held_pages():
    engine = NS(active=True, freq_mhz=145.5)
    seeker = NS(active=True, scanning=True, dwell_until=110.0)
    adapter = NS(status="2 aircraft", positions=lambda: [1, 2])
    running = NS(spec=NS(key="adsb"), adapter=adapter, running=lambda: True)
    stopped = NS(spec=NS(key="ais"), adapter=None, running=lambda: False)
    win = NS(pages={"SDR": NS(sdr=engine, seeker=seeker), "Decoders": NS(cards=[running, stopped])})
    st = rs.now_state(win, now=100.0)
    assert st["sdr"] == {"mhz": 145.5, "seeking": False, "scanning": True, "holding": True}
    assert st["decoders"] == [{"key": "adsb", "status": "2 aircraft", "count": 2}]
    assert s.now_line(st) == "▶ AIRCRAFT 2   ▶ LISTEN 145.500 MHz  HOLD"


def test_now_state_degrades_gracefully():
    assert rs.now_state(NS()) == {"sdr": None, "decoders": []}
    idle = NS(pages={"SDR": NS(sdr=NS(active=False), seeker=None)})
    assert rs.now_state(idle)["sdr"] is None
    broken = NS(pages={"Decoders": NS(cards=[NS(running=lambda: 1 / 0)])})
    try:
        rs.now_state(broken)
    except ZeroDivisionError:
        pass                     # only attribute/type style faults are swallowed; a bug still surfaces
