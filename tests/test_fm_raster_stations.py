"""Broadcast FM stations are read channel by channel, so a found station lands on its own frequency.

A station's strongest FFT bin wanders across its channel with the programme. Rounding that one bin to the
100 kHz raster put Radio seek and the Ghost hunt station list one channel off; these pin the channel
measurement that replaced it. Pure arithmetic on made-up spectra: no dongle, no screen.
"""
import random

from ops_agent import fmradio
from ops_agent.sdr import SDR, raster_stations
from ops_gui import ghost_tools as gt

RATE = 2_400_000
BINS = 2048
NOISE_DB = 40.0                 # about where an RTL-SDR's bare noise sits in the engine's spectrum


def make_spectrum(center_mhz, stations, seed=7, bins=BINS):
    """Noise with the scatter of a single FFT, plus stations as (mhz, dB over noise, MHz the tallest bin sits
    off the carrier). Each station is a ragged hump 150 kHz wide with one bin standing 9 dB over the rest."""
    rng = random.Random(seed)
    bin_mhz = RATE / 1e6 / bins
    spectrum = []
    for i in range(bins):
        f = center_mhz + (i - bins // 2) * bin_mhz
        level = NOISE_DB + rng.uniform(-6.0, 3.0)
        for mhz, rise, _ in stations:
            if abs(f - mhz) <= 0.075:
                level = max(level, NOISE_DB + rise + rng.uniform(-4.0, 0.0))
        spectrum.append(level)
    for mhz, rise, tallest in stations:
        spectrum[int(round((mhz + tallest - center_mhz) / bin_mhz)) + bins // 2] = NOISE_DB + rise + 9.0
    return spectrum


def engine_with(spectrum, center_mhz):
    engine = SDR()
    engine.sample_rate = RATE
    engine.center_mhz = engine.spectrum_center_mhz = engine.freq_mhz = center_mhz
    engine.spectrum = spectrum
    return engine


def mark_tallest_bins(engine, stations):
    """What the engine's peak detector reports for these stations: the one tallest bin of each."""
    bin_mhz = RATE / 1e6 / len(engine.spectrum)
    engine.peaks = [int(round((mhz + tallest - engine.spectrum_center_mhz) / bin_mhz)) + len(engine.spectrum) // 2
                    for mhz, _, tallest in stations]


def found(spectrum, center_mhz, **kw):
    return [s["freq_mhz"] for s in raster_stations(spectrum, center_mhz, RATE, 87.5, 108.0, **kw)]


# ---- the pure channel measurement ---------------------------------------------------------------

def test_a_station_is_put_on_its_channel_wherever_its_tallest_bin_sits():
    for tallest in (-0.066, -0.03, 0.0, 0.03, 0.066):
        assert found(make_spectrum(97.0, [(97.4, 30.0, tallest)]), 97.0) == [97.4]


def test_the_tallest_bin_alone_rounds_to_the_wrong_channel():
    # The cause of the field report: the same station, read the old way, lands 100 kHz high.
    stations = [(97.4, 30.0, 0.066)]
    engine = engine_with(make_spectrum(97.0, stations), 97.0)
    mark_tallest_bins(engine, stations)
    tallest = engine.strongest_peaks(limit=1)[0]["freq_mhz"]
    assert fmradio.snap_step(tallest) == 97.5
    assert [c["freq_mhz"] for c in engine.station_scan_candidates(limit=5, profile=fm_profile(engine))] == [97.4]


def test_the_skirts_of_a_strong_station_are_not_stations():
    spectrum = make_spectrum(97.0, [(97.4, 45.0, 0.05)])
    bin_mhz = RATE / 1e6 / BINS
    for i in range(BINS):                               # skirts falling away either side of the hump
        away = abs(97.0 + (i - BINS // 2) * bin_mhz - 97.4) - 0.075
        if 0 < away < 0.3:
            spectrum[i] = max(spectrum[i], NOISE_DB + 20.0 - 60.0 * away)
    assert found(spectrum, 97.0) == [97.4]


def test_neighbouring_stations_are_each_found():
    spectrum = make_spectrum(97.0, [(96.3, 25.0, -0.06), (97.2, 30.0, 0.06), (97.4, 30.0, -0.06)])
    assert found(spectrum, 97.0) == [96.3, 97.2, 97.4]


def test_bare_noise_and_the_centre_spike_find_nothing():
    spectrum = make_spectrum(97.05, [])
    assert found(spectrum, 97.05) == []
    spectrum[BINS // 2] = NOISE_DB + 45.0
    assert found(spectrum, 97.05) == []


def test_a_station_cut_off_by_the_edge_of_the_capture_is_left_for_the_next_one():
    # 98.0 is the last whole channel in this capture, so nothing shows whether the power is its own or the
    # skirt of a station just out of sight.
    assert found(make_spectrum(97.0, [(98.0, 30.0, 0.0)]), 97.0) == []
    assert found(make_spectrum(97.0, [(97.9, 30.0, 0.0)]), 97.0) == [97.9]


def test_only_the_asked_band_is_searched_and_its_end_channels_count():
    spectrum = make_spectrum(88.0, [(87.5, 30.0, 0.0), (87.3, 30.0, 0.0)])
    assert found(spectrum, 88.0) == [87.5]


def test_level_is_the_strongest_bin_of_the_newest_spectrum():
    steady = make_spectrum(97.0, [(97.4, 30.0, 0.02)])
    newest = [NOISE_DB] * BINS
    newest[BINS // 2 + 350] = 77.5                      # 97.41 MHz, inside the 97.4 channel
    got = raster_stations(steady, 97.0, RATE, 87.5, 108.0, levels=newest)
    assert got == [{"freq_mhz": 97.4, "db": 77.5}]


def test_a_spectrum_too_coarse_for_a_channel_is_not_measured():
    assert raster_stations([NOISE_DB] * 32, 97.0, RATE, 87.5, 108.0) is None
    assert raster_stations([], 97.0, RATE, 87.5, 108.0) is None


# ---- the engine's station scan ------------------------------------------------------------------

def fm_profile(engine):
    return next(p for p in engine.BAND_PROFILES if p["name"] == "FM BC")


def test_the_fm_scan_reports_raster_frequencies_and_leaves_other_bands_alone():
    stations = [(97.4, 30.0, 0.066), (96.8, 24.0, -0.066)]
    engine = engine_with(make_spectrum(97.0, stations), 97.0)
    mark_tallest_bins(engine, stations)
    engine.station_candidates = ["keep"]
    got = engine.station_scan_candidates(limit=16, profile=fm_profile(engine), remember=False)
    assert [c["freq_mhz"] for c in got] == [97.4, 96.8]          # strongest first, as before
    assert all(c["band"] == "FM BC" and c["freq_digits"] == 2 for c in got)
    assert engine.station_candidates == ["keep"]
    airband = next(p for p in engine.BAND_PROFILES if p["name"] == "Airband")
    assert "raster_mhz" not in airband


def test_the_scan_reads_the_running_average_when_there_is_one():
    import numpy

    from ops_agent import sdr as sdr_module
    sdr_module._require_numpy()
    engine = engine_with(None, 97.0)
    # One capture with all of the programme's power swung to the top of the channel, then a run of ordinary ones.
    frames = [make_spectrum(97.0, [(97.4, 30.0, 0.03)], seed=s) for s in range(1, 9)]
    lopsided = [NOISE_DB] * BINS
    lopsided[BINS // 2 + 395] = NOISE_DB + 50.0                  # 97.463 MHz: the 97.5 channel
    for frame in frames + [lopsided]:
        engine.spectrum = frame
        engine._fold_steady(numpy.asarray(frame))
    assert found(lopsided, 97.0) == [97.5]
    got = engine.station_scan_candidates(limit=16, profile=fm_profile(engine), remember=False)
    assert [c["freq_mhz"] for c in got] == [97.4]
    engine.spectrum = list(lopsided)                             # a spectrum the average was not built from
    assert engine.steady_spectrum() is engine.spectrum


def test_the_average_starts_afresh_when_the_dongle_moves():
    import numpy

    from ops_agent import sdr as sdr_module
    sdr_module._require_numpy()
    engine = engine_with(None, 97.0)
    engine.spectrum = make_spectrum(97.0, [(97.4, 30.0, 0.0)])
    engine._fold_steady(numpy.asarray(engine.spectrum))
    engine.spectrum_center_mhz = 99.0
    engine.spectrum = make_spectrum(99.0, [(99.3, 30.0, 0.0)])
    engine._fold_steady(numpy.asarray(engine.spectrum))
    got = engine.station_scan_candidates(limit=16, profile=fm_profile(engine), remember=False)
    assert [c["freq_mhz"] for c in got] == [99.3]


# ---- what the user sees: Radio seek and the Ghost hunt station list -----------------------------

def test_radio_seek_lands_on_the_station_not_the_channel_beside_it(tmp_path):
    stations = [(97.4, 30.0, 0.066), (96.6, 30.0, -0.066)]
    engine = engine_with(make_spectrum(97.0, stations), 97.0)
    mark_tallest_bins(engine, stations)
    radio = fmradio.FmRadio(engine, favourites=fmradio.FavouritesStore(path=str(tmp_path / "fav.json"), defaults=[]))
    assert radio.seek_up() == 97.4
    assert engine.pending_freq == 97.4
    engine.pending_freq = None
    assert radio.seek_down() == 96.6


def test_ghost_station_list_keeps_one_row_per_station_on_its_channel():
    stations = [(97.4, 30.0, 0.066)]
    engine = engine_with(make_spectrum(97.0, stations), 97.0)
    mark_tallest_bins(engine, stations)
    seen = {}
    for number, tallest in enumerate((0.066, -0.066, 0.01), start=1):
        engine.spectrum = make_spectrum(97.0, [(97.4, 30.0, tallest)], seed=number)
        engine.last_fft_success_time = 100 + number
        gt.capture_stations(engine, gt.new_sweep(97.0, 97.0), seen, number, 0, 100 + number)
    rows = gt.station_rows(seen)
    assert [row[0] for row in rows] == [97.4]
    assert rows[0][2] == 3
