"""Opt-in waterfall timing. Reads display counters and I/Q writer totals only."""
from dataclasses import dataclass

SECONDS = 30


@dataclass(frozen=True)
class Reading:
    seconds: float
    received: int
    painted: int
    pending: int
    written: int
    dropped: int

    @property
    def fps(self):
        return self.painted / self.seconds

    def describe(self):
        skipped = self.received - self.painted - self.pending
        return (f"{self.fps:.2f} FPS in {self.seconds:.2f} s, {self.received} fresh rows, "
                f"{self.painted} painted, {skipped} skipped, {self.pending} pending")


def report_header(settings):
    """Retain the controlled variables in a report copied after the test."""
    rate, width, height, listen = settings[:4]
    lines = [f"{rate} S/s, plot {width}x{height}, Listen {'on' if listen else 'off'}."]
    if len(settings) >= 8:
        frequency, modulation, signature, fixed = settings[4:8]
        bandwidth, mode, gain, ppm, converter = signature
        gain_text = mode if gain is None else f"{mode} {gain:g} dB"
        lines.append(f"{frequency:.6f} MHz {modulation}, IF {bandwidth:g} kHz, gain {gain_text}, "
                     f"{ppm:+d} ppm, converter {converter:g} MHz, fixed time {'on' if fixed else 'off'}.")
    return "\n".join(lines)


class Comparison:
    """Measure two separate windows. Never start or stop the writer or change the receiver."""
    def __init__(self):
        self.start_at = None
        self.baseline = None
        self.report = ""
        self.writer = None
        self.capture = None

    @property
    def running(self):
        return self.start_at is not None

    def cancel(self):
        self.start_at = self.writer = self.capture = None
        return "FPS measurement cancelled."

    def begin(self, now, frame, capture, settings, writer):
        if self.running:
            return self.cancel()
        if capture is None:
            return "Waiting for live samples."
        if writer is not None:
            if self.baseline is None or self.settings != settings:
                return "Measure FPS with REC IQ off at these settings first."
            if writer.stopped:
                return "I/Q writer stopped."
            if writer.meta.get("sample_rate", settings[0]) != settings[0]:
                return "I/Q writer rate differs from the display. Check recording and retry."
            self.written = writer.meta["bytes"]
            self.dropped = writer.meta["dropped_bytes"]
        else:
            self.baseline = None
        self.report = ""
        self.start_at, self.settings = now, settings
        self.capture, self.writer = capture, writer
        self.first = self.last = self.last_seen = frame
        if writer is not None:
            self.previous_bytes = self.written
            self.previous_drops = self.dropped
        self.painted = 0
        mode = "on" if writer is not None else "off"
        return f"Measuring FPS for {SECONDS} s with REC IQ {mode}. Right-click to cancel."

    def paint(self, frame):
        if self.running and frame > self.last:
            self.painted += 1
            self.last = frame

    def poll(self, now, frame, capture, settings, writer):
        if not self.running:
            return
        if (capture is not self.capture or settings != self.settings or writer is not self.writer
                or (writer is not None and writer.stopped)):
            self.cancel()
            return "FPS cancelled. Capture, display or recording changed."
        total = writer.meta["bytes"] if writer is not None else 0
        lost = writer.meta["dropped_bytes"] if writer is not None else 0
        reset = writer is not None and (total < self.previous_bytes or lost < self.previous_drops)
        if frame < max(self.last, self.last_seen) or reset:
            self.cancel()
            return "FPS cancelled. Display or writer counters reset."
        self.last_seen, self.previous_bytes, self.previous_drops = frame, total, lost
        elapsed = now - self.start_at
        if elapsed < SECONDS:
            return
        self.cancel()
        if not self.painted:
            return "No fresh waterfall paints. Check the receiver and retry."
        written = total - self.written if writer is not None else 0
        dropped = lost - self.dropped if writer is not None else 0
        result = Reading(elapsed, frame - self.first, self.painted, int(frame > self.last), written, dropped)
        header = report_header(settings)
        if writer is None:
            self.baseline = result
            self.report = f"{header}\nI/Q off: {result.describe()}"
            return f"Off {result.fps:.2f} FPS. Start REC IQ manually, then measure again."
        if written <= 0 or dropped < 0:
            return "No valid I/Q writer progress. Check recording and retry."
        change = result.fps - self.baseline.fps
        self.report = (f"{header}\nI/Q off: {self.baseline.describe()}\n"
                       f"I/Q on: {result.describe()} ({change:+.2f} FPS)\n"
                       f"Writer: {written} bytes, {60 * written / elapsed / 1e6:.2f} MB/min, "
                       f"{dropped} dropped bytes.")
        return f"On {result.fps:.2f} FPS ({change:+.2f}). Right-click for report. Still recording."
