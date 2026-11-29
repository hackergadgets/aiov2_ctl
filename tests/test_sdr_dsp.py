"""Pure-numpy tests for the SDR channel DSP: filter response, staged decimation, the FM
discriminator and the big win - that the real channel filter recovers a weak narrowband FM
tone that the old full-rate path buried, and is not captured by a stronger adjacent signal.

No dongle and no PyQt: everything runs on synthetic signals."""
import unittest

try:
    import numpy as np
except ImportError:
    np = None

from ops_agent import sdr as sdrmod

if np is not None:
    sdrmod.np = np

RATE = 2_400_000
AUDIO = 48_000


def tone_audio_power(audio, freq, rate=AUDIO):
    """Power of a single audio frequency in a block (narrow bin around freq)."""
    n = len(audio)
    spec = np.abs(np.fft.rfft(audio * np.hanning(n))) ** 2
    freqs = np.fft.rfftfreq(n, 1.0 / rate)
    bin_hz = rate / n
    sel = np.abs(freqs - freq) <= max(2 * bin_hz, 40.0)
    return float(np.sum(spec[sel]))


def fm_signal(n, rate, carrier_offset, audio_freq, deviation, amp):
    """A tone-modulated FM carrier at a given offset from the tuned centre."""
    t = np.arange(n) / rate
    phase = 2 * np.pi * carrier_offset * t + (deviation / audio_freq) * np.sin(2 * np.pi * audio_freq * t)
    return amp * np.exp(1j * phase)


def old_nfm_demod(x, rate, if_bw_hz, audio_rate):
    """The pre-change path: FM-detect at the full rate, 101-tap FIR at cutoff if_bw/2 (<=12k),
    then decimate by rate/audio_rate. Reproduced here so the test can compare against it."""
    prod = x[1:] * np.conj(x[:-1])
    audio = np.angle(prod).astype(np.float64)
    cutoff = min(if_bw_hz / 2.0, 12000.0)
    fc = min(0.95, max(0.001, cutoff / (rate / 2.0)))
    m = np.arange(101) - 50
    taps = fc * np.sinc(fc * m) * np.hamming(101)
    taps = taps / np.sum(taps)
    audio = np.convolve(audio, taps, mode="same")
    decim = max(1, int(rate / audio_rate))
    return audio[::decim]


@unittest.skipIf(np is None, "numpy not installed")
class FilterTests(unittest.TestCase):
    def test_lowpass_passes_dc_and_kills_the_stopband(self):
        taps = sdrmod.lowpass_taps(np, cutoff_hz=4000.0, rate_hz=48000.0, trans_hz=2000.0)
        w = np.linspace(0, np.pi, 2048)
        h = np.abs(np.polyval(taps[::-1], np.exp(-1j * w)))  # |H(e^jw)|
        f = w / np.pi * 24000.0
        passband = h[f <= 3000.0]
        stopband = h[f >= 8000.0]
        self.assertGreater(passband.min(), 0.7)                 # ~0 dB in the passband
        self.assertLess(20 * np.log10(stopband.max() + 1e-12), -30.0)  # >30 dB down

    def test_decimation_stages_factor_cleanly(self):
        self.assertEqual(sdrmod.decimation_stages(50), [10, 5])
        self.assertEqual(sdrmod.decimation_stages(48), [4, 4, 3])
        self.assertEqual(np.prod(sdrmod.decimation_stages(50)), 50)
        self.assertEqual(sdrmod.decimation_stages(1), [1])

    def test_fir_decimator_is_block_continuous(self):
        taps = sdrmod.lowpass_taps(np, 4000.0, 48000.0, 2000.0).astype(np.complex128)
        x = (np.random.default_rng(0).standard_normal(5000)
             + 1j * np.random.default_rng(1).standard_normal(5000))
        whole = sdrmod._FirDecimator(np, taps, 5)
        a = whole.process(x)
        chunked = sdrmod._FirDecimator(np, taps, 5)
        b = np.concatenate([chunked.process(x[:1234]), chunked.process(x[1234:3000]),
                            chunked.process(x[3000:])])
        n = min(len(a), len(b))
        self.assertGreater(n, 800)
        self.assertLess(np.max(np.abs(a[:n] - b[:n])), 1e-9)


@unittest.skipIf(np is None, "numpy not installed")
class DiscriminatorTests(unittest.TestCase):
    def test_nfm_and_wfm_come_out_at_a_similar_level(self):
        # same modulation index, scaled detector output should be comparable, not ~30 dB apart
        nfm = fm_signal(48000, 48000, 0.0, 1000.0, 2500.0, 1.0)
        wfm = fm_signal(240000, 240000, 0.0, 1000.0, 75000.0, 1.0)
        a_nfm, _ = sdrmod.fm_discriminate(np, nfm, None, 48000, 2500.0)
        a_wfm, _ = sdrmod.fm_discriminate(np, wfm, None, 240000, 75000.0)
        rms_nfm = np.sqrt(np.mean(a_nfm ** 2))
        rms_wfm = np.sqrt(np.mean(a_wfm ** 2))
        self.assertLess(abs(20 * np.log10(rms_nfm / rms_wfm)), 6.0)


@unittest.skipIf(np is None, "numpy not installed")
class WeakNfmRecovery(unittest.TestCase):
    def _signal(self):
        n = 240000                              # 0.1 s at 2.4 MS/s
        rng = np.random.default_rng(7)
        wanted = fm_signal(n, RATE, 0.0, 1000.0, 2500.0, 0.09)          # weak, tuned channel
        adjacent = fm_signal(n, RATE, 10000.0, 2300.0, 2500.0, 0.7)     # stronger, +10 kHz
        noise = 0.15 * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
        return (wanted + adjacent + noise).astype(np.complex128)

    def _new_demod(self, x):
        dsp = sdrmod.ChannelDSP(np, RATE, AUDIO, passband_hz=4000.0, stop_hz=6000.0, offset_hz=0.0)
        chan = dsp.process(x)
        audio, _ = sdrmod.fm_discriminate(np, chan, None, AUDIO, 2500.0)
        return audio

    def test_new_path_recovers_the_weak_tone_the_old_path_buried(self):
        x = self._signal()
        new = self._new_demod(x)
        old = old_nfm_demod(x, RATE, 10000.0, AUDIO)

        # ratio of the wanted 1 kHz tone to everything else in the audio
        def snr(audio):
            want = tone_audio_power(audio, 1000.0)
            total = float(np.sum(np.abs(np.fft.rfft(audio * np.hanning(len(audio)))) ** 2))
            return 10 * np.log10(want / (total - want + 1e-12))

        new_snr, old_snr = snr(new), snr(old)
        self.assertGreater(new_snr - old_snr, 12.0, (new_snr, old_snr))
        self.assertGreater(new_snr, 0.0, new_snr)

    def test_a_stronger_adjacent_signal_does_not_capture_the_channel(self):
        x = self._signal()
        new = self._new_demod(x)
        wanted = tone_audio_power(new, 1000.0)      # our channel's 1 kHz message
        adjacent = tone_audio_power(new, 2300.0)    # the +10 kHz signal's 2.3 kHz message
        self.assertGreater(wanted / (adjacent + 1e-12), 10.0, (wanted, adjacent))


@unittest.skipIf(np is None, "numpy not installed")
class SsbSideband(unittest.TestCase):
    def test_usb_keeps_the_upper_sideband_and_rejects_the_lower(self):
        n = 96000
        t = np.arange(n) / RATE
        up = 0.5 * np.exp(1j * 2 * np.pi * 1500.0 * t)      # +1.5 kHz (upper sideband)
        lo = 0.5 * np.exp(-1j * 2 * np.pi * 1500.0 * t)     # -1.5 kHz (lower sideband)
        def audio(sig, sideband):
            dsp = sdrmod.ChannelDSP(np, RATE, AUDIO, 2700.0, 3500.0, offset_hz=0.0, sideband=sideband)
            return np.real(dsp.process(sig)).astype(np.float64)
        usb_up = tone_audio_power(audio(up, "usb"), 1500.0)
        usb_lo = tone_audio_power(audio(lo, "usb"), 1500.0)
        self.assertGreater(usb_up / (usb_lo + 1e-12), 20.0, (usb_up, usb_lo))


if __name__ == "__main__":
    unittest.main()
