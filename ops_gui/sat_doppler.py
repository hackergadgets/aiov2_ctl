"""Doppler following for the Satellites tab: keeps the shared SDR on a satellite's downlink as it passes.

A low orbit satellite comes over the horizon fast, so its downlink is heard several kHz high on the way in
and several kHz low on the way out (about 3.5 kHz either side on 2 m, about 10 kHz on 70 cm). A narrow FM
receiver left on the published frequency loses the signal for much of the pass. DopplerFollow works out,
once a second, the frequency the downlink is heard on right now (ops_agent.satpass.doppler_at, SGP4 and the
range rate), adds the manual offset you have dialled in, and says when the SDR should be moved. It only asks
for a retune when the frequency has drifted further than RETUNE_HZ, so the receiver is not nudged every
tick. Nothing here talks to a radio or Qt: the panel hands the answer to win.sdr.request_tune.
"""
from ops_agent import satpass

RETUNE_HZ = 250.0          # move the receiver once it is this far off the predicted frequency
OFFSET_STEP_HZ = 500.0     # one press of the offset keys
OFFSET_LIMIT_HZ = 20000.0  # a hand offset beyond this is a typo, not a correction


def clamp_offset(hz):
    return max(-OFFSET_LIMIT_HZ, min(OFFSET_LIMIT_HZ, float(hz)))


def offset_words(hz):
    """The manual offset as shown on screen, e.g. '+1.5 kHz' or 'no offset'."""
    if abs(hz) < 1:
        return "no offset"
    return "%+.1f kHz" % (hz / 1000.0)


class DopplerFollow:
    """Follow one pass. sat is an ops_agent.satpass.Satellite, downlink_hz the published frequency."""

    def __init__(self, sat, downlink_hz, lat, lon, alt_m=0.0, aos=None, los=None, offset_hz=0.0):
        self.sat = sat
        self.downlink_hz = float(downlink_hz)
        self.lat, self.lon, self.alt_m = lat, lon, alt_m or 0.0
        self.aos, self.los = aos, los
        self.offset_hz = clamp_offset(offset_hz)
        self.tuned_hz = None       # the last frequency handed to the SDR
        self.shift_hz = 0.0        # the Doppler shift at the last step
        self.el = None

    def nudge(self, steps):
        """Move the manual offset by whole OFFSET_STEP_HZ steps; returns the new offset."""
        self.offset_hz = clamp_offset(self.offset_hz + steps * OFFSET_STEP_HZ)
        return self.offset_hz

    def reset_offset(self):
        self.offset_hz = 0.0

    def finished(self, now):
        return self.los is not None and now >= self.los

    def target_hz(self, now):
        """(frequency to listen on in Hz, Doppler shift in Hz, elevation in degrees) at `now`. Before the
        pass starts it gives the frequency expected at AOS, so the receiver is waiting in the right place."""
        when = now if self.aos is None or now >= self.aos else self.aos
        look = satpass.look(self.sat, self.lat, self.lon, when, self.alt_m)
        heard = satpass.doppler(self.downlink_hz, look["range_rate_kms"])
        return heard + self.offset_hz, heard - self.downlink_hz, look["el"]

    def step(self, now):
        """Work out the frequency now. Returns the frequency in Hz to hand to the SDR, or None when the
        receiver is already close enough (or the pass has finished)."""
        if self.finished(now):
            return None
        hz, self.shift_hz, self.el = self.target_hz(now)
        if self.tuned_hz is None or abs(hz - self.tuned_hz) >= RETUNE_HZ:
            self.tuned_hz = hz
            return hz
        return None

    def words(self, name=""):
        """One status line: what is being followed, the shift and the offset."""
        if self.tuned_hz is None:
            return "Following %s" % name
        el = "" if self.el is None else ", %.0f deg up" % self.el
        return ("Following %s on %.4f MHz (Doppler %+.1f kHz, %s%s)"
                % (name, self.tuned_hz / 1e6, self.shift_hz / 1000.0, offset_words(self.offset_hz), el))
