"""Waterfall history and measurements follow new input, not control changes or cached-IQ FFTs.

The real frozen read_panadapter is compared with and without the GUI observer. Production GUI methods are
executed without Qt so CI can test row/stat mutations as well as the pure receipt gate.
"""
import ast
from collections import deque
from pathlib import Path
from types import SimpleNamespace
import threading
import time
import unittest
from unittest import mock

import numpy as np

from ops_agent import sdr as sdrmod
from ops_gui import sdr_panel as sp
from tests.sdr_helpers import FakeProc, make_sdr

_TREE = ast.parse(Path(sp.__file__).read_text())


def method(owner, name, **extra):
    path = Path(sp.__file__)
    tree = _TREE
    cls = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == owner)
    node = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name)
    namespace = dict(vars(sp), time=time)
    namespace.update(extra)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), namespace)
    return namespace[name]


class Reader:
    def __init__(self):
        self.queue = []
        self.calls = []
        self.closed = False

    def load(self, *items):
        self.queue = list(items)

    def read(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        value = self.queue.pop(0) if self.queue else BlockingIOError()
        if isinstance(value, BaseException):
            raise value
        return value

    def fileno(self):
        return 123

    def close(self):
        self.closed = True


def view():
    v = SimpleNamespace(spectrum=[], center=98.0, sample_rate=2_400_000, tuned=98.0,
                        modulation='WFM', if_bw_khz=120, _bw_drag=None, peaks=[], _frame=0,
                        range=(0.0, 60.0), range_locked=False, _wf_center=None, _wf_rate=None,
                        rows=np.zeros((8, 5, 3), dtype=np.uint8), seams=np.zeros(8, dtype=bool),
                        row_times=[None] * 8, _wf_head=0, filled=0, snr=None, snr_peak=None,
                        ant_on=False, ant_mhz=None, ant_length_cm=None, update=mock.Mock(),
                        snap_hz=None, named_keys=False, fixed_time=False, invalidate_readouts=mock.Mock())
    v.sync_controls = lambda e: method('SpectrumView', 'sync_controls')(v, e)
    v.overlay_geometry = lambda: method('SpectrumView', 'overlay_geometry')(v)
    v.push = lambda e, at=None: method('SpectrumView', 'push')(v, e, at)
    return v


class ReceiptGateTests(unittest.TestCase):
    def test_new_equal_valued_frames_count_but_repeated_delivery_does_not(self):
        frames, fd, old = sp.SpectrumFrames(), Reader(), []
        frames.bind(fd, old)
        first = [1, 2, 3]
        frames.received(10.0)
        self.assertTrue(frames.accept(fd, first))
        self.assertFalse(frames.accept(fd, first))
        second = [1, 2, 3]
        frames.received(11.0)
        self.assertTrue(frames.accept(fd, second))
        self.assertIs(frames.delivery, second)
        self.assertEqual(frames.last_frame_at, 11.0)

    def test_cached_iq_refft_is_not_input_and_does_not_refresh_age(self):
        frames, fd = sp.SpectrumFrames(), Reader()
        frames.bind(fd, [])
        frames.received(10.0)
        self.assertTrue(frames.accept(fd, [1, 2]))
        for _ in range(20):
            self.assertFalse(frames.accept(fd, [1, 2]))
        self.assertEqual(frames.last_frame_at, 10.0)
        self.assertEqual(frames.label(12.0), 'STALE: last frame 2s ago')
        self.assertEqual(frames.label(9.0), '')   # monotonic test input never creates a negative age

    def test_input_survives_throttle_until_a_new_fft_arrives(self):
        frames, fd, spectrum = sp.SpectrumFrames(), Reader(), []
        frames.bind(fd, spectrum)
        frames.received(10.0)
        self.assertFalse(frames.accept(fd, spectrum))
        self.assertTrue(frames.pending_input)
        self.assertTrue(frames.accept(fd, [7, 8]))
        self.assertEqual(frames.last_frame_at, 10.0)

    def test_empty_reset_and_replaced_capture_never_credit_old_input(self):
        frames, old, new = sp.SpectrumFrames(), Reader(), Reader()
        frames.bind(old, [])
        frames.received(10.0)
        self.assertTrue(frames.accept(old, [1, 2]))
        frames.received(11.0)
        self.assertFalse(frames.accept(old, []))
        self.assertEqual(frames.last_frame_at, 10.0)
        self.assertIn('WAITING', frames.label(11.0))
        self.assertFalse(frames.pending_input)
        self.assertFalse(frames.accept(old, [3, 4]), 'a cached FFT after reset cannot claim pre-reset bytes')
        self.assertFalse(frames.accept(new, [3, 4]))
        self.assertFalse(frames.pending_input)
        self.assertFalse(frames.accept(new, [3, 4]))
        frames.received(12.0)
        self.assertTrue(frames.accept(new, [3, 4]))
        self.assertEqual(frames.label(12.0), '')

    def test_initial_frame_is_not_claimed_before_its_input_was_observed(self):
        frames, fd = sp.SpectrumFrames(), Reader()
        primed = [1, 2]
        frames.bind(fd, primed)
        self.assertFalse(frames.accept(fd, primed))
        self.assertEqual(frames.label(100.0), 'WAITING FOR SPECTRUM')


class ObserverTests(unittest.TestCase):
    def test_forwards_the_exact_arguments_result_descriptor_close_and_exception(self):
        source = Reader()
        payload = bytes(range(32))
        source.load(payload, BlockingIOError('not ready'))
        observer = sp.PanadapterReadObserver(source)
        self.assertIs(observer.read(size=32), payload)
        self.assertEqual(source.calls, [((), {'size': 32})])
        self.assertTrue(observer.received)
        self.assertEqual(observer.fileno(), 123)
        with self.assertRaisesRegex(BlockingIOError, 'not ready'):
            observer.read(12)
        observer.close()
        self.assertTrue(source.closed)

    def test_finally_restores_original_descriptor_after_an_exception(self):
        source = Reader()
        error = RuntimeError('failed')
        engine = SimpleNamespace(panadapter_fd=source, spectrum=[])
        def read():
            self.assertIsInstance(engine.panadapter_fd, sp.PanadapterReadObserver)
            raise error
        engine.read_panadapter = read
        with self.assertRaises(RuntimeError) as raised:
            sp.read_spectrum_input(engine, sp.SpectrumFrames(), lambda: 10.0)
        self.assertIs(raised.exception, error)
        self.assertIs(engine.panadapter_fd, source)

    def test_replacement_or_closed_descriptor_is_never_restored(self):
        for replacement in (None, Reader()):
            with self.subTest(replacement=replacement):
                source, frames = Reader(), sp.SpectrumFrames()
                source.load(b'old capture input')
                engine = SimpleNamespace(panadapter_fd=source, spectrum=[])
                def read():
                    engine.panadapter_fd.read(20)
                    engine.panadapter_fd = replacement
                engine.read_panadapter = read
                sp.read_spectrum_input(engine, frames, lambda: 10.0)
                self.assertIs(engine.panadapter_fd, replacement)
                self.assertIs(frames.capture, replacement)
                self.assertFalse(frames.pending_input)


class FrozenReadParityTests(unittest.TestCase):
    def engine(self):
        e = make_sdr()
        e.panadapter_proc = FakeProc()
        e.panadapter_fd = Reader()
        e._check_audio_health = mock.Mock()
        e.panadapter_start_time = 100.0
        e.retune_watchdog_fired = True
        e.fft_size = 32
        e.audio_chunk_bytes = 48
        e.audio_enabled = True
        e.demod_running = False
        e.iq_ring = deque(maxlen=64)
        return e

    def test_observer_preserves_real_read_fft_iq_and_audio_queue_bytes(self):
        baseline, observed = self.engine(), self.engine()
        original = observed.panadapter_fd
        frames = sp.SpectrumFrames()
        block = bytes(range(128))
        steps = [(100.0, [block, block[:64]]), (100.05, [block[:64]]),
                 (100.25, []), (100.50, []), (100.75, [block])]
        accepted = []
        for wall, chunks in steps:
            baseline.panadapter_fd.load(*chunks)
            original.load(*chunks)
            with mock.patch.object(sdrmod.time, 'time', return_value=wall):
                expected = baseline.read_panadapter()
                actual = sp.read_spectrum_input(observed, frames, lambda: wall + 1000)
            self.assertEqual(actual, expected)
            self.assertIs(observed.panadapter_fd, original)
            self.assertEqual(baseline.panadapter_fd.calls, original.calls)
            self.assertEqual(baseline.spectrum, observed.spectrum)
            self.assertEqual(baseline.peaks, observed.peaks)
            self.assertEqual(baseline.last_fft_success_time, observed.last_fft_success_time)
            self.assertEqual(bytes(baseline._iq_buf), bytes(observed._iq_buf))
            self.assertEqual(bytes(baseline._audio_buf), bytes(observed._audio_buf))
            self.assertEqual(list(baseline.iq_ring), list(observed.iq_ring))
            accepted.append(frames.accept(observed.panadapter_fd, observed.spectrum))
        self.assertEqual(accepted, [True, False, True, False, True])
        self.assertGreater(len(observed.iq_ring), 0, 'the real engine audio-input queue was exercised')
        self.assertEqual(b''.join(observed.iq_ring) + bytes(observed._audio_buf),
                         block + block[:64] + block[:64] + block)


class ProductionPanelTests(unittest.TestCase):
    def page(self):
        source = Reader()
        e = SimpleNamespace(panadapter_fd=source, spectrum=[], freq_mhz=98.0,
                            spectrum_center_mhz=98.0, sample_rate=2_400_000, modulation='WFM',
                            if_bw_khz=120, dirty=False, pending_freq=None, changing_freq=False,
                            rf_gain_mode='manual', rf_gain_db=20, link_state='ok', last_error=None,
                            audio_error=None, audio_enabled=False, squelch_level=0, squelch_open=True,
                            bias_t_enabled=False, upconverter_mhz=0, audio_gain=20,
                            active_band_profile=lambda: None, fine_tune_step_mhz=lambda: .1,
                            peaks=[], apply_pending_tune=mock.Mock())
        # The stand-in delivers only when the test asks; it still reads through the production observer.
        self.deliver = False
        self.cached_refft = False
        def read():
            try:
                e.panadapter_fd.read(32)
            except BlockingIOError:
                pass
            if self.deliver or self.cached_refft:
                e.spectrum = [-20., -15., -2., -12., -18.]
                e.dirty = True
        e.read_panadapter = read
        page = SimpleNamespace(sdr=e, frames=sp.SpectrumFrames(), _frame_label='WAITING FOR SPECTRUM',
                               _measurement_context=None, _noise_rise_db=None, view=view(),
                               seeker=SimpleNamespace(active=False, scanning=False, describe=lambda: ''),
                               band_test=SimpleNamespace(active=False, ended=False), hunt=SimpleNamespace(active=False), note_text='', note_until=0,
                               say=mock.Mock(), update_decoder_suggestion=mock.Mock(), _aid_signature=lambda engine: (120, 'manual', 20, 0, 0),
                               noise_rise=mock.Mock(wraps=sp.NoiseRise()),
                               peak_hold=mock.Mock(wraps=sp.PeakHold()), ant_meter=mock.Mock(wraps=sp.AntennaMeter()),
                               ant_btn=mock.Mock(), ant_length_cm=None, sq_level=10, active_raster=lambda: None,
                               _cb_plan_shown='UK CB FM', fill_cb=mock.Mock(), show_switch=mock.Mock(),
                               mode_buttons={'WFM': mock.Mock(), 'USB': mock.Mock()})
        page.ant_btn.isChecked.return_value = True
        for name in ('band', 'scan_btn', 'listen', 'sq_switch', 'vol_value', 'gain_btn', 'bias'):
            setattr(page, name, mock.Mock())
        self.signal = mock.Mock(return_value=17.0)
        self.floor = mock.Mock(return_value=-25.0)
        for name in ('sync_measurement_context', 'feed_aid', 'refresh_labels', 'refresh_measurements'):
            fn = method('Panel', name, win=SimpleNamespace(pages={}), signal_db=self.signal, noise_floor=self.floor,
                        scan_strip_from=lambda *args: {'line': 'current scan overlay'})
            setattr(page, name, lambda *args, _fn=fn, **kwargs: _fn(page, *args, **kwargs))
        self.tick = method('Panel', 'tick', run_seek=lambda *args: None, run_band_test=lambda *args: None)
        return page, e, source

    def at(self, page, now):
        with mock.patch.object(time, 'monotonic', return_value=now):
            self.tick(page)

    def fresh(self, page, source, now):
        source.load(b'new IQ')
        self.deliver = True
        self.at(page, now)
        self.deliver = False

    def test_controls_scan_and_expiring_note_do_not_append_or_resample(self):
        page, e, source = self.page()
        self.fresh(page, source, 10.0)
        state = (page.view.filled, page.view._frame, page.view.range, page.view._wf_head)
        for now in (10.1, 10.2, 10.3):
            e.dirty = True
            e.freq_mhz = 98.1
            e.modulation = 'USB'
            page.note_text, page.note_until = 'Old note', now
            page.seeker.active = True
            self.at(page, now)
            self.assertEqual((page.view.filled, page.view._frame, page.view.range, page.view._wf_head), state)
        self.signal.assert_called_once()
        self.floor.assert_called_once()
        page.noise_rise.push.assert_called_once()
        page.peak_hold.push.assert_called_once()
        page.ant_meter.push.assert_called_once()
        self.assertEqual(page.view.tuned, 98.1)
        self.assertEqual(page.view.modulation, 'USB')
        self.assertEqual(page.view.scan, {'line': 'current scan overlay'})
        self.assertEqual(page.note_text, '')
        self.assertIsNone(page.view.snr, 'a control change must not pretend the old channel measurement is new')

    def test_repeated_cached_fft_becomes_stale_then_real_equal_frame_recovers(self):
        page, e, source = self.page()
        self.fresh(page, source, 10.0)
        self.cached_refft = True
        for now in (10.2, 11., 12., 13.):
            self.at(page, now)
        self.assertEqual(page.view.filled, 1)
        self.signal.assert_called_once()
        self.assertTrue(page.view.status.startswith('STALE: last frame 3s ago'))
        self.fresh(page, source, 13.1)
        self.assertEqual(page.view.filled, 2)
        self.assertEqual(self.signal.call_count, 2)
        self.assertNotIn('STALE', page.view.status)
        self.assertEqual(page.view.row_times[page.view._wf_head], 13.1)

    def test_stall_clears_live_readings_and_restarts_peak(self):
        page, e, source = self.page()
        self.fresh(page, source, 10.)
        self.assertEqual(page.view.snr_peak, 17.)
        self.at(page, 11.99)
        self.assertEqual(page.view.snr, 17.)
        self.at(page, 12.)
        self.assertIsNone(page.view.snr)
        self.assertIsNone(page.view.snr_peak)
        self.assertFalse(page.ant_meter.has_signal())
        self.assertEqual(page.view.filled, 1)
        self.signal.return_value = 4.
        self.fresh(page, source, 12.1)
        self.assertEqual(page.view.snr_peak, 4.)

    def test_gap_between_ticks_does_not_carry_old_peak(self):
        page, e, source = self.page()
        self.fresh(page, source, 10.)
        self.signal.return_value = 3.
        self.fresh(page, source, 14.)
        self.assertEqual(page.view.snr_peak, 3.)
        self.assertEqual(page.view.filled, 2)

    def test_seek_waits_for_new_input_and_times_out_on_cached_fft(self):
        page, e, source = self.page()
        self.fresh(page, source, 10.)
        page.seeker = sp.Seeker()
        page.seeker.begin(1, 98., 87.5, 108., e.sample_rate, 10.)
        e.request_tune = mock.Mock()
        self.cached_refft = True
        self.tick = method('Panel', 'tick', run_seek=sp.run_seek, run_band_test=lambda *args: None)
        with mock.patch.object(sp, 'next_signal', return_value=(98.6, 20.)) as find:
            self.at(page, 11.)
            self.assertTrue(page.seeker.active)
            self.at(page, 11. + page.seeker.STALL)
            find.assert_not_called()
        e.request_tune.assert_not_called()
        self.assertFalse(page.seeker.active)
        self.assertIn("no fresh spectrum", page.say.call_args.args[0])

    def test_retune_axis_and_seam_wait_for_first_fresh_capture(self):
        page, e, source = self.page()
        self.fresh(page, source, 10.)
        old_center = page.view.center
        replacement = Reader()
        e.panadapter_fd = replacement
        e.freq_mhz = e.spectrum_center_mhz = 101.0
        e.sample_rate = 1_800_000
        e.dirty = True
        self.cached_refft = True
        self.at(page, 10.5)
        self.assertEqual(page.view.center, old_center)
        self.assertEqual(page.view.sample_rate, 2_400_000)
        self.assertEqual(page.view.filled, 1)
        self.assertIn('WAITING', page.view.status)
        self.assertIsNone(page.view.snr)
        self.assertIsNone(page.view.snr_peak)
        self.fresh(page, replacement, 10.6)
        self.assertEqual(page.view.center, 101.0)
        self.assertEqual(page.view.sample_rate, 1_800_000)
        self.assertEqual(page.view.filled, 2)
        self.assertTrue(page.view.seams[page.view._wf_head])
        self.fresh(page, replacement, 10.8)
        self.assertFalse(page.view.seams[page.view._wf_head])
        self.assertEqual(np.count_nonzero(page.view.seams), 1)

    def test_in_window_tune_never_adds_a_retune_seam(self):
        page, e, source = self.page()
        self.fresh(page, source, 10.)
        e.freq_mhz = 98.1
        e.dirty = True
        self.at(page, 10.1)
        self.assertEqual(page.view.filled, 1)
        self.fresh(page, source, 10.2)
        self.assertEqual(page.view.filled, 2)
        self.assertFalse(np.any(page.view.seams))

    def test_empty_reset_preserves_history_without_claiming_a_new_reading(self):
        page, e, source = self.page()
        self.fresh(page, source, 10.)
        e.spectrum = []
        e.dirty = True
        self.at(page, 11.)
        self.assertEqual(page.view.filled, 1)
        self.assertEqual(page.frames.last_frame_at, 10.)
        self.signal.assert_called_once()
        self.assertIn('WAITING', page.view.status)
        self.assertIsNone(page.view.snr)
        self.assertIsNone(page.view.snr_peak)


if __name__ == '__main__':
    unittest.main()
