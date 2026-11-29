"""Audio-quality guards for the SDR channel DSP. A clean synthetic FM tone must come out of
the path with low total harmonic distortion and low alias energy (the boxcar decimator that
regressed the audio folded aliases in and dulled the sound). Also checks that a strong FM
station does not clip at the default volume, and that the scipy polyphase decimator and the
numpy fallback agree and stay block-continuous."""
import unittest

try:
    import numpy as np
except ImportError:
    np = None

from ops_agent import sdr as sdrmod

if np is not None:
    sdrmod.np = np

RATE = 2_400_000


def fm_tone(n, rate, carrier_offset, audio_freq, deviation, amp=1.0):
    t = np.arange(n) / rate
    phase = 2 * np.pi * carrier_offset * t + (deviation / audio_freq) * np.sin(2 * np.pi * audio_freq * t)
    return (amp * np.exp(1j * phase)).astype(np.complex64)


def band_power(audio, freq, rate, half_bins=3):
    n = len(audio)
    spec = np.abs(np.fft.rfft(audio * np.hanning(n))) ** 2
    freqs = np.fft.rfftfreq(n, 1.0 / rate)
    bin_hz = rate / n
    sel = np.abs(freqs - freq) <= max(half_bins * bin_hz, 30.0)
    return float(np.sum(spec[sel]))


def thd_percent(audio, f0, rate, nharm=6):
    fund = band_power(audio, f0, rate)
    harm = sum(band_power(audio, k * f0, rate) for k in range(2, nharm + 1)
               if k * f0 < rate / 2.0)
    return 100.0 * np.sqrt(harm / (fund + 1e-20))


@unittest.skipIf(np is None, "numpy not installed")
class ToneQuality(unittest.TestCase):
    def _demod_fm(self, out_rate, passband, stop, dev, audio_freq):
        n = int(RATE * 0.1)                     # 100 ms
        sig = fm_tone(n, RATE, 0.0, audio_freq, dev)
        dsp = sdrmod.ChannelDSP(np, RATE, out_rate, passband, stop, offset_hz=0.0)
        chan = dsp.process(sig)
        audio, _ = sdrmod.fm_discriminate(np, chan, None, dsp.out_rate, dev)
        return audio[len(audio) // 5:]          # drop the filter warm-up

    def test_nfm_tone_is_clean(self):
        # modest-index NFM that fits comfortably in a 10 kHz channel (+-5 kHz), so this
        # measures the decimation/alias quality of the path, not channel-edge clipping
        audio = self._demod_fm(48_000.0, 5000.0, 7000.0, 2000.0, 1000.0)
        thd = thd_percent(audio, 1000.0, 48_000.0)
        print(f"\nNFM 1 kHz tone THD = {thd:.3f} %", flush=True)
        self.assertLess(thd, 3.0, f"NFM THD too high: {thd:.2f}%")

    def test_wfm_tone_is_clean(self):
        # broadcast-style: large deviation, the case the boxcar dulled/distorted
        audio = self._demod_fm(240_000.0, 100_000.0, 120_000.0, 75_000.0, 1000.0)
        thd = thd_percent(audio, 1000.0, 240_000.0)
        print(f"WFM 1 kHz tone THD = {thd:.3f} %", flush=True)
        self.assertLess(thd, 3.0, f"WFM THD too high: {thd:.2f}%")

    def test_no_alias_energy_from_an_out_of_channel_tone(self):
        # a strong tone well outside the channel must not fold into the audio band
        n = int(RATE * 0.1)
        wanted = fm_tone(n, RATE, 0.0, 1000.0, 2500.0, amp=0.3)
        t = np.arange(n) / RATE
        interferer = (0.9 * np.exp(1j * 2 * np.pi * 300_000.0 * t)).astype(np.complex64)
        dsp = sdrmod.ChannelDSP(np, RATE, 48_000.0, 4000.0, 6000.0, offset_hz=0.0)
        chan = dsp.process(wanted + interferer)
        audio, _ = sdrmod.fm_discriminate(np, chan, None, dsp.out_rate, 2500.0)
        audio = audio[len(audio) // 5:]
        fund = band_power(audio, 1000.0, 48_000.0)
        total = float(np.sum(np.abs(np.fft.rfft(audio * np.hanning(len(audio)))) ** 2))
        # the 300 kHz interferer (attenuated ~0 in-channel) must not dominate the audio
        self.assertGreater(fund / (total - fund + 1e-20), 3.0, (fund, total))


@unittest.skipIf(np is None, "numpy not installed")
class Loudness(unittest.TestCase):
    def test_strong_fm_does_not_clip_at_default_volume(self):
        # full-deviation WFM at the default 20 dB volume must stay below full scale
        n = int(RATE * 0.05)
        sig = fm_tone(n, RATE, 0.0, 1000.0, 75_000.0)
        dsp = sdrmod.ChannelDSP(np, RATE, 240_000.0, 100_000.0, 120_000.0, offset_hz=0.0)
        chan = dsp.process(sig)
        audio, _ = sdrmod.fm_discriminate(np, chan, None, dsp.out_rate, 75_000.0)
        audio = audio[len(audio) // 5:] * sdrmod.AUDIO_NOMINAL_LEVEL
        gain = 10 ** (20 / 20.0)                # the default audio_gain
        peak = float(np.max(np.abs(audio * gain)))
        print(f"strong WFM peak at default volume = {peak:.3f} (clip at 1.0)", flush=True)
        self.assertLess(peak, 0.95, f"strong FM clips at default volume: peak {peak:.2f}")


@unittest.skipIf(np is None, "numpy not installed")
class DecimatorEquivalence(unittest.TestCase):
    def _taps(self, factor):
        return sdrmod._aa_taps(np, 90_000.0, RATE, 24_000.0, factor)

    def test_scipy_and_numpy_fallback_agree(self):
        rng = np.random.default_rng(5)
        x = (rng.standard_normal(60_000) + 1j * rng.standard_normal(60_000)).astype(np.complex64)
        taps = self._taps(10)
        sci = sdrmod._Decimator(np, taps, 10)
        if sci._upfirdn is None:
            self.skipTest("scipy not installed; only one path available")
        a = sci.process(x)
        fb = sdrmod._Decimator(np, taps, 10)
        fb._upfirdn = None                      # force the numpy fallback
        b = fb.process(x)
        m = min(len(a), len(b))
        self.assertGreater(m, 1000)
        self.assertLess(float(np.max(np.abs(a[:m] - b[:m]))), 1e-4, "scipy vs numpy differ")

    def test_decimator_is_block_continuous(self):
        rng = np.random.default_rng(6)
        x = (rng.standard_normal(60_000) + 1j * rng.standard_normal(60_000)).astype(np.complex64)
        taps = self._taps(10)
        whole = sdrmod._Decimator(np, taps, 10).process(x)
        chunked_dec = sdrmod._Decimator(np, taps, 10)
        parts = [chunked_dec.process(x[:7000]), chunked_dec.process(x[7000:31000]),
                 chunked_dec.process(x[31000:])]
        chunked = np.concatenate(parts)
        m = min(len(whole), len(chunked))
        self.assertGreater(m, 1000)
        self.assertLess(float(np.max(np.abs(whole[:m] - chunked[:m]))), 1e-4, "not continuous")


if __name__ == "__main__":
    unittest.main()
