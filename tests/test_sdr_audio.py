"""Whole-chain audio tests: these run the FULL _demod_block path (channel filter ->
detector -> audio band-limit -> loudness) and the playback stage (volume + soft limit),
which the earlier quality tests bypassed - that is how the muffled/quiet audio slipped
through. They check the audio response is flat across the speech/programme band, that a
normal signal reaches a healthy RMS at the default volume, that nothing hard-clips, and
that the chain stays continuous across irregular blocks."""
import unittest

try:
    import numpy as np
except ImportError:
    np = None

from ops_agent import sdr as sdrmod

if np is not None:
    sdrmod.np = np

try:
    from .sdr_helpers import make_sdr
except ImportError:
    from sdr_helpers import make_sdr

RATE = 2_400_000
AUDIO = 48_000
DEFAULT_GAIN = 10 ** (20 / 20.0)        # the engine's default audio_gain (20 dB)


def fm_multitone(n, rate, tones, dev_each):
    """FM carrier at 0 Hz whose instantaneous frequency is dev_each * sum(sin(2*pi*f*t)).
    An ideal FM detector recovers that sum flat vs frequency, so what is left to measure is
    the AUDIO filter chain's response."""
    t = np.arange(n) / rate
    inst = np.zeros(n)
    for f in tones:
        inst += np.sin(2 * np.pi * f * t)
    inst *= dev_each
    phase = 2 * np.pi * np.cumsum(inst) / rate
    return np.exp(1j * phase).astype(np.complex64)


def fm_single(n, rate, audio_freq, dev):
    t = np.arange(n) / rate
    phase = (dev / audio_freq) * np.sin(2 * np.pi * audio_freq * t)
    return np.exp(1j * phase).astype(np.complex64)


def tone_amp(audio, freq, rate):
    n = len(audio)
    spec = np.abs(np.fft.rfft(audio * np.hanning(n)))
    freqs = np.fft.rfftfreq(n, 1.0 / rate)
    bin_hz = rate / n
    sel = np.abs(freqs - freq) <= max(2 * bin_hz, 25.0)
    return float(np.max(spec[sel]))


def make_radio(mode, if_bw_khz):
    s = make_sdr()
    s.squelch_level = 0                 # squelch off -> always open
    s.squelch_open = True
    s.center_mhz = 98.0
    s.freq_mhz = 98.0
    s.audio_target_mhz = 98.0
    s.set_modulation(mode, if_bw_khz)
    s.audio_offset_hz = 0.0
    s._reset_audio_dsp()
    return s


def demod_chunks(s, iq, sizes):
    out = []
    i = 0
    k = 0
    while i < len(iq):
        n = sizes[k % len(sizes)]
        y = s._demod_block(iq[i:i + n].astype(np.complex64))
        if y is not None and len(y):
            out.append(y)
        i += n
        k += 1
    return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)


@unittest.skipIf(np is None, "numpy not installed")
class AudioResponse(unittest.TestCase):
    def test_nfm_is_flat_across_the_speech_band(self):
        s = make_radio("NFM", 12)
        tones = [300.0, 500.0, 1000.0, 2000.0, 3000.0]
        iq = fm_multitone(int(RATE * 0.2), RATE, tones + [150.0, 5000.0], 400.0)
        audio = s._demod_block(iq)
        audio = audio[len(audio) // 4:]                 # settle
        db = {f: 20 * np.log10(tone_amp(audio, f, AUDIO) + 1e-12) for f in tones}
        spread = max(db.values()) - min(db.values())
        print(f"\nNFM response 300-3000 Hz spread = {spread:.2f} dB; "
              + " ".join(f"{int(f)}:{db[f]-max(db.values()):+.1f}" for f in tones), flush=True)
        self.assertLess(spread, 3.0, f"NFM band not flat: {spread:.1f} dB")        # +-1.5 dB
        # out-of-band tones are rejected
        in_ref = min(db.values())
        for f in (150.0, 5000.0):
            out_db = 20 * np.log10(tone_amp(audio, f, AUDIO) + 1e-12)
            self.assertLess(out_db, in_ref - 10.0, f"{f} Hz not rejected ({out_db:.1f})")

    def test_wfm_is_flat_after_removing_de_emphasis(self):
        s = make_radio("WFM", 200)
        tones = [300.0, 1000.0, 3000.0, 8000.0, 12000.0]
        iq = fm_multitone(int(RATE * 0.2), RATE, tones, 6000.0)
        audio = s._demod_block(iq)
        audio = audio[len(audio) // 4:]
        tau = 50e-6
        corr = {}
        for f in tones:
            deemph = 1.0 / np.sqrt(1.0 + (2 * np.pi * f * tau) ** 2)      # expected roll-off
            corr[f] = 20 * np.log10(tone_amp(audio, f, AUDIO) + 1e-12) - 20 * np.log10(deemph)
        spread = max(corr.values()) - min(corr.values())
        print(f"WFM response 300-12k Hz (de-emphasis removed) spread = {spread:.2f} dB", flush=True)
        self.assertLess(spread, 3.5, f"WFM band not flat after de-emphasis: {spread:.1f} dB")


@unittest.skipIf(np is None, "numpy not installed")
class AudioLoudness(unittest.TestCase):
    def _play_rms(self, audio):
        audio = sdrmod.soft_limit(np, audio * DEFAULT_GAIN)
        return float(np.sqrt(np.mean(audio.astype(np.float64) ** 2)))

    def test_wfm_reaches_a_healthy_level_at_default_volume(self):
        s = make_radio("WFM", 200)
        iq = fm_single(int(RATE * 0.1), RATE, 1000.0, 30000.0)   # a normal-ish deviation
        rms = self._play_rms(s._demod_block(iq))
        print(f"\nWFM RMS at default volume = {rms:.3f}", flush=True)
        self.assertGreater(rms, 0.08, f"WFM too quiet: {rms:.3f}")
        self.assertLess(rms, 0.35, f"WFM too hot: {rms:.3f}")

    def test_nfm_agc_reaches_a_healthy_level(self):
        s = make_radio("NFM", 12)
        iq = fm_single(int(RATE * 0.4), RATE, 1000.0, 2500.0)    # let the slow AGC settle
        audio = s._demod_block(iq)
        rms = self._play_rms(audio[len(audio) // 2:])
        print(f"NFM RMS at default volume (AGC settled) = {rms:.3f}", flush=True)
        self.assertGreater(rms, 0.08, f"NFM too quiet: {rms:.3f}")
        self.assertLess(rms, 0.30, f"NFM too hot: {rms:.3f}")

    def test_over_deviated_fm_does_not_hard_clip(self):
        s = make_radio("WFM", 200)
        iq = fm_single(int(RATE * 0.1), RATE, 1000.0, 120000.0)  # over full deviation
        audio = sdrmod.soft_limit(np, s._demod_block(iq) * DEFAULT_GAIN)
        peak = float(np.max(np.abs(audio)))
        flat = int(np.sum(np.abs(audio) >= 0.999))               # samples pinned at full scale
        print(f"over-deviation peak = {peak:.3f}, hard-pinned samples = {flat}", flush=True)
        self.assertLessEqual(peak, 0.95 + 1e-6, f"soft limiter exceeded ceiling: {peak:.3f}")
        self.assertEqual(flat, 0, "audio is hard-clipping")


@unittest.skipIf(np is None, "numpy not installed")
class AudioContinuity(unittest.TestCase):
    def test_wfm_chain_is_continuous_across_irregular_blocks(self):
        iq = fm_single(int(RATE * 0.2), RATE, 1000.0, 40000.0)
        whole = make_radio("WFM", 200)._demod_block(iq)
        chunked = demod_chunks(make_radio("WFM", 200), iq, [23000, 51111, 9000, 32000])
        m = min(len(whole), len(chunked))
        self.assertGreater(m, 2000)
        # same LTI chain either way, so the two must agree closely (no clicks/discontinuity)
        err = float(np.max(np.abs(whole[:m] - chunked[:m])))
        self.assertLess(err, 2e-3, f"WFM chain not block-continuous: max diff {err:.4g}")


if __name__ == "__main__":
    unittest.main()
