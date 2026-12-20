"""Scheduled captures (#480): time an I/Q recording, audio recording or Meteor-M weather decode.

A Schedule holds Jobs (a frequency, a start and a stop time, what to record) in a
small JSON file in the agent's state folder, readable only by you. tick(now) says what is due: which jobs to
start, which to stop and which were missed. The SDR tab acts on that list with the one shared receiver and
reports back through mark_running / mark_done / mark_failed. Runner uses the existing SDR for recordings
and an exclusively locked SatDump process for Meteor-M.

Rules: there is one receiver, so two live jobs may not overlap; a job refused for that says which job it clashes
with. A job whose start went by while nothing was running (the app was shut, the receiver never came up) is not
started late: once its start is more than MISSED_GRACE_S old, or its stop has passed, it is marked missed.
"""
from dataclasses import asdict, dataclass, fields, replace
import fcntl
import json
import math
from .persistence import atomic_write_text, ensure_directory
import os
import time
import uuid

from .preferences import PREFERENCES_DIR
from . import meteor_capture

DEFAULT_PATH = os.path.join(PREFERENCES_DIR, "capture_schedule.json")
KINDS = ("iq", "audio", "meteor")
LIVE = ("pending", "running")
FINISHED = ("done", "missed", "failed")
MISSED_GRACE_S = 120.0          # how late a start may still begin (the receiver can take a few seconds to come up)
PASS_PAD_S = 60.0               # default margin either side of a pass
KEEP_FINISHED_S = 7 * 86400.0   # finished jobs stay listed this long, then are dropped


class ScheduleError(ValueError):
    """A job that cannot be scheduled; the message is fit to show."""


@dataclass
class Job:
    id: str
    kind: str
    freq_mhz: float
    start_ts: float
    stop_ts: float
    label: str = ""
    pass_id: str = None
    state: str = "pending"
    path: str = None
    note: str = ""

    @property
    def live(self):
        return self.state in LIVE

    def overlaps(self, other):
        return self.start_ts < other.stop_ts and other.start_ts < self.stop_ts

    @classmethod
    def from_dict(cls, d):
        if not isinstance(d, dict):
            raise ScheduleError("Invalid schedule entry.")
        names = {f.name for f in fields(cls)}
        job = cls(**{k: v for k, v in d.items() if k in names})
        checked = make_job(job.kind, job.freq_mhz, job.start_ts, job.stop_ts)
        job.freq_mhz, job.start_ts, job.stop_ts = checked.freq_mhz, checked.start_ts, checked.stop_ts
        if (not isinstance(job.id, str) or not job.id or job.state not in LIVE + FINISHED
                or not isinstance(job.label, str) or not isinstance(job.note, str)
                or (job.path is not None and not isinstance(job.path, str))):
            raise ScheduleError("Invalid capture details.")
        return job


@dataclass
class Action:
    kind: str           # "start", "stop" or "missed"
    job: Job


def new_id():
    return uuid.uuid4().hex[:8]


def make_job(kind, freq_mhz, start_ts, stop_ts, label="", pass_id=None, job_id=None):
    """A validated pending Job. Raises ScheduleError with a readable reason."""
    if kind not in KINDS:
        raise ScheduleError("Unknown capture kind %r." % (kind,))
    if any(isinstance(value, bool) for value in (freq_mhz, start_ts, stop_ts)):
        raise ScheduleError("The frequency and times must be numbers.")
    try:
        freq_mhz, start_ts, stop_ts = float(freq_mhz), float(start_ts), float(stop_ts)
    except (TypeError, ValueError, OverflowError):
        raise ScheduleError("The frequency and times must be numbers.")
    if not all(math.isfinite(x) for x in (freq_mhz, start_ts, stop_ts)):
        raise ScheduleError("The frequency and times must be finite.")
    try:
        time.localtime(start_ts)
        time.localtime(stop_ts)
    except (OSError, OverflowError, ValueError):
        raise ScheduleError("The capture times are outside the supported date range.")
    if not freq_mhz > 0:
        raise ScheduleError("No frequency to capture.")
    if stop_ts <= start_ts:
        raise ScheduleError("A capture must stop after it starts.")
    if kind == "meteor":
        if freq_mhz != meteor_capture.FREQUENCY or stop_ts - start_ts > meteor_capture.MAX_SECONDS:
            raise ScheduleError("Meteor-M uses 137.9 MHz for up to 30 minutes including padding.")
    return Job(job_id or new_id(), kind, freq_mhz, start_ts, stop_ts, label or "%.3f MHz" % freq_mhz, pass_id)


def jobs_from_pass(p, freq_hz, kind="iq", pad_s=PASS_PAD_S):
    """A Job covering a satellite pass dict (sat, aos, los, id) with pad_s either side, on freq_hz."""
    if not freq_hz:
        raise ScheduleError("%s has no listed downlink to capture." % p.get("sat", "This satellite"))
    pad = max(0.0, float(pad_s))
    return make_job(kind, float(freq_hz) / 1e6, float(p["aos"]) - pad, float(p["los"]) + pad,
                    label=p.get("sat", ""), pass_id=p.get("id"))


def describe(job, now=None):
    """One line for the list: when, what, how long, and the state."""
    start = time.strftime("%a %H:%M", time.localtime(job.start_ts))
    mins = max(1, int(round((job.stop_ts - job.start_ts) / 60.0)))
    state = job.state.upper() if job.state != "pending" else "WAIT"
    return "%s  %s  %s %.3f  %d min  %s" % (start, state, job.kind.upper(), job.freq_mhz, mins, job.label)


class Schedule:
    """The jobs, persisted as JSON at `path` (mode 0600). Every change reloads first, so two panels sharing the
    file see each other's edits."""

    def __init__(self, path=DEFAULT_PATH):
        self.path = path
        self.jobs = []
        self.read_error = False
        self._sig = None
        self.reload_if_changed()

    # ---- persistence
    def _signature(self):
        try:
            st = os.stat(self.path)
        except OSError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def reload_if_changed(self):
        sig = self._signature()
        if sig == self._sig:
            return False
        self._sig = sig
        jobs = []
        self.read_error = False
        if sig is not None:
            try:
                with open(self.path, encoding="utf-8") as f:
                    raw = json.load(f)
                if not isinstance(raw, dict) or not isinstance(raw.get("jobs"), list):
                    raise ScheduleError("Invalid schedule.")
                seen = set()
                for d in raw["jobs"]:
                    try:
                        job = Job.from_dict(d)
                        if job.id in seen:
                            raise ScheduleError("Repeated capture ID.")
                        seen.add(job.id)
                        jobs.append(job)
                    except (TypeError, ValueError, OverflowError):
                        self.read_error = True
            except (OSError, ValueError, RecursionError):
                self.read_error = True
        self.jobs = jobs
        return True

    def save(self):
        try:
            if self.read_error:
                raise OSError("Repair the damaged capture schedule before editing it.")
            # Lock a stable sibling: atomic replacement changes the schedule inode.
            # Reject stale edits rather than dropping another panel's changes.
            ensure_directory(os.path.dirname(self.path) or ".")
            fd = os.open(os.fspath(self.path) + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if self._signature() != self._sig:
                    raise OSError("Capture schedule changed. Check the list and retry.")
                text = json.dumps({"jobs": [asdict(j) for j in self.jobs]}, indent=1, allow_nan=False)
                atomic_write_text(self.path, text, mode=0o600)
                self._sig = self._signature()
            finally:
                os.close(fd)
        except OSError:
            self._sig = object()
            self.reload_if_changed()
            raise

    # ---- editing
    def list(self):
        self.reload_if_changed()
        return sorted(self.jobs, key=lambda j: (j.start_ts, j.id))

    def get(self, job_id):
        return next((j for j in self.jobs if j.id == job_id), None)

    def clash(self, job):
        return next((j for j in self.jobs if j.live and j.id != job.id and j.overlaps(job)), None)

    def add(self, job, now):
        self.reload_if_changed()
        if self.get(job.id) is not None:
            raise ScheduleError("That capture ID already exists.")
        if job.stop_ts <= now:
            raise ScheduleError("That capture would already be over.")
        if job.pass_id and any(j.live and j.pass_id == job.pass_id for j in self.jobs):
            raise ScheduleError("That pass is already scheduled.")
        other = self.clash(job)
        if other is not None:
            raise ScheduleError("It overlaps %s (%s), and there is one receiver."
                                % (other.label, time.strftime("%H:%M", time.localtime(other.start_ts))))
        self.jobs.append(job)
        self.save()
        return job

    def remove(self, job_id, *, expected=None):
        self.reload_if_changed()
        if expected is not None and expected != self.get(job_id):
            return False
        before = len(self.jobs)
        self.jobs = [j for j in self.jobs if j.id != job_id]
        if len(self.jobs) != before:
            self.save()
            return True
        return False

    def _set(self, job_id, *, expected=None, **changes):
        self.reload_if_changed()
        job = self.get(job_id)
        if job is None or (expected is not None and expected != job):
            return None
        for k, v in changes.items():
            setattr(job, k, v)
        self.save()
        return job

    def mark_running(self, job_id, path, *, expected=None):
        return self._set(job_id, expected=expected, state="running", path=path)

    def mark_done(self, job_id, path=None, note="", *, expected=None):
        job = self.get(job_id)
        return self._set(job_id, expected=expected, state="done",
                         path=path or (job.path if job else None), note=note)

    def mark_failed(self, job_id, note, *, expected=None):
        return self._set(job_id, expected=expected, state="failed", note=note)

    def prune(self, now, keep_s=KEEP_FINISHED_S):
        self.reload_if_changed()
        kept = [j for j in self.jobs if j.live or now - j.stop_ts < keep_s]
        if len(kept) != len(self.jobs):
            self.jobs = kept
            self.save()

    # ---- the clock
    def tick(self, now, grace_s=MISSED_GRACE_S):
        """What is due at `now`: stops first (so a back to back job retunes after the last one closed), then
        missed jobs (marked here), then starts, each in time order. Start actions repeat on every tick until the
        caller marks the job running, failed or done, so a receiver still coming up is simply retried."""
        self.reload_if_changed()
        if self.read_error:
            raise OSError("Capture schedule damaged. Check the saved file.")
        stops, missed, starts = [], [], []
        for job in sorted(self.jobs, key=lambda j: (j.start_ts, j.id)):
            if job.state == "running" and now >= job.stop_ts:
                stops.append(Action("stop", job))
            elif job.state == "pending" and (now >= job.stop_ts or now - job.start_ts > grace_s):
                job.state, job.note = "missed", "Its start went by before it could begin."
                missed.append(Action("missed", job))
            elif job.state == "pending" and now >= job.start_ts:
                starts.append(Action("start", job))
        if missed:
            self.save()
        return stops + missed + starts


class Runner:
    """Carries out tick()'s actions on an SDR engine (ops_agent.sdr.SDR or anything with the same recording
    calls). The GUI hands it the engine each second plus a few callbacks, so the whole start, tune, record and
    stop sequence is tested here with a fake engine.

    wake(): ask for the receiver to be started (it is retried at most every wake_s seconds per job).
    notify(title, body, level): raise a notification. say(text): a passing message. before_tune(): stop
    anything that would fight a retune (the band hunt)."""

    def __init__(self, schedule, notify, wake=None, say=None, before_tune=None, wake_s=15.0, mono=time.monotonic):
        self.schedule, self.notify = schedule, notify
        self.wake, self.say, self.before_tune = wake, say, before_tune
        self.wake_s, self.mono = wake_s, mono
        self.woken = {}
        self.owned = {}
        self._results = {}  # closed captures waiting for a confirmed save
        self.deadlines = {}
        self.block_start = False
        self.meteor_ready = False
        self.meteor = None
        self.meteor_deadline = None

    @staticmethod
    def recorder_for(engine, job):
        if engine is None or job.kind == "meteor":
            return None
        rec = engine.iq_recorder if job.kind == "iq" else engine.audio_recorder
        return rec if rec is not None and getattr(rec, "path", None) == job.path else None

    def step(self, engine, now):
        if self.meteor:
            job, decoder = self.meteor
            self.schedule.reload_if_changed()
            saved = self.schedule.get(job.id)
            code = decoder.exited()
            if self.schedule.read_error or saved != job:
                self.stop_meteor("Schedule changed during the pass.")
            elif not self.meteor_ready:
                self.stop_meteor("Receiver no longer available.")
            elif code is not None and code != 124:
                self.stop_meteor("SatDump exited early (status %s)." % code)
            elif code == 124 or now >= job.stop_ts or self.mono() >= self.meteor_deadline:
                self.stop_meteor()
        # A cancellation or damaged schedule cannot leave the recorder running.
        # The elapsed-time limit also holds if the wall clock is set backwards.
        self.schedule.reload_if_changed()
        for job in list(self.owned.values()):
            if (self.schedule.read_error or self.schedule.get(job.id) != job
                    or now >= job.stop_ts or self.mono() >= self.deadlines[job.id]):
                self.finish(engine, job)
        # Retry after enforcing stop deadlines, before treating an absent recorder as interrupted.
        for job_id in list(self._results):
            self._publish(job_id)
        for act in self.schedule.tick(now):
            if act.kind == "stop":
                self.finish(engine, act.job)
            elif act.kind == "missed":
                self.notify("Capture missed", "%s %.3f MHz: %s" % (act.job.label, act.job.freq_mhz, act.job.note),
                            "warn")
            elif not self.block_start and not self.meteor:
                if act.job.kind == "meteor":
                    if self.meteor_ready and engine is None:
                        self.begin_meteor(act.job, now)
                else:
                    self.begin(engine, act.job, now)
        for job in self.schedule.list():
            if self.meteor and self.meteor[0].id == job.id:
                continue
            if job.state == "running" and self.recorder_for(engine, job) is None:
                self.finish(engine, job, "Ended early: the recording was stopped.")
        self.schedule.prune(now)

    def begin_meteor(self, job, now):
        # Bound receiver ownership even if the wall clock moves backwards
        # and the external timeout has not yet reported an exit.
        deadline = self.mono() + (job.stop_ts - now)
        try:
            decoder = meteor_capture.Meteor(job.stop_ts - now)
        except (OSError, ValueError, RuntimeError) as err:
            self.schedule.mark_failed(job.id, str(err), expected=job)
            self.notify("Meteor capture failed", str(err), "warn")
            return
        try:
            saved = self.schedule.mark_running(job.id, decoder.path, expected=job)
            if saved is None:
                raise OSError("The scheduled pass changed or disappeared.")
            self.meteor = (Job.from_dict(asdict(saved)), decoder)
            self.meteor_deadline = deadline
        except Exception:
            decoder.stop()
            raise
        if self.say:
            self.say("Scheduled Meteor-M decode started.")

    def stop_meteor(self, note=""):
        if not self.meteor:
            return
        job, decoder = self.meteor
        self.meteor = None
        self.meteor_deadline = None
        decoder.stop()
        if note:
            self._complete(job, replace(job, state="failed", note=note),
                           ("Meteor capture interrupted", note, "warn"))
            return
        output = meteor_capture.has_picture(decoder.path)
        if output:
            result = "Check Files / Satellite passes for pictures."
        elif os.path.isdir(decoder.path):
            result = "No pictures found in the saved pass."
        else:
            result = "No output."
        self._complete(job, replace(job, state="done", path=decoder.path, note=result),
                       ("Meteor capture finished", result, "good" if output else "warn"))

    def _complete(self, job, result, notice):
        # Schedule._set mutates its row before attempting the atomic write.
        self._results[job.id] = (replace(job), result, notice)
        self._publish(job.id)

    def _publish(self, job_id):
        """Keep the original outcome across write errors, never reopening or stopping a recorder."""
        original, result, notice = self._results[job_id]
        self.schedule.reload_if_changed()
        saved = None if self.schedule.read_error else self.schedule.get(job_id)
        if saved == original:
            if result.state == "done":
                saved = self.schedule.mark_done(job_id, result.path, result.note, expected=original)
            else:
                saved = self.schedule.mark_failed(job_id, result.note, expected=original)
        del self._results[job_id]
        if saved == result:
            self.notify(*notice)
        else:
            self.notify("Capture status uncertain", "Schedule changed. Check the saved capture at %s." %
                        result.path, "warn")

    def begin(self, e, job, now):
        """Bring the receiver up, tune, and start recording. A step that is not ready yet is retried on the next
        tick until the job's start grace runs out (then tick marks it missed)."""
        if e is None or not getattr(e, "active", False):
            if self.wake is not None and self.mono() - self.woken.get(job.id, -1e18) >= self.wake_s:
                self.woken[job.id] = self.mono()
                self.wake()
            return
        if e.iq_recorder is not None or e.audio_recorder is not None:
            self.schedule.mark_failed(job.id, "The receiver was already recording.", expected=job)
            self.notify("Capture not started", "%s: the receiver was already recording." % job.label, "warn")
            return
        pending = getattr(e, "pending_freq", None)
        if pending is not None or abs(float(e.freq_mhz) - job.freq_mhz) > 1e-6:
            if pending is None or abs(float(pending) - job.freq_mhz) > 1e-6:
                if self.before_tune is not None:
                    self.before_tune()
                e.request_tune(job.freq_mhz, recenter=True)
            return                          # the tune is not applied yet: a recording now would be cut off by it
        if job.kind == "audio" and not e.audio_enabled:
            e.start_audio()
            return
        deadline = self.mono() + (job.stop_ts - now)
        try:
            path = e.start_iq_recording() if job.kind == "iq" else e.start_audio_recording()
        except OSError as err:
            self.schedule.mark_failed(job.id, str(err), expected=job)
            self.notify("Capture failed", "%s: %s" % (job.label, err), "warn")
            return
        if not path:
            return
        self.woken.pop(job.id, None)
        try:
            saved = self.schedule.mark_running(job.id, path, expected=job)
            if saved is None:
                raise OSError("The scheduled job changed or disappeared.")
        except OSError:
            if job.kind == "iq":
                e.stop_iq_recording()
            else:
                e.stop_audio_recording()
            raise
        # mark_running may have reloaded after another panel saved a job. Keep the
        # published path and deadline independent of future edits to that schedule.
        self.owned[job.id] = replace(saved)
        self.deadlines[job.id] = deadline
        if self.say is not None:
            self.say("Scheduled capture: recording %s to %s" % (job.label, os.path.basename(path)))

    def finish(self, e, job, note=""):
        if job.kind == "meteor" and self.meteor and self.meteor[0].id == job.id:
            self.stop_meteor(note)
            return
        if job.id in self._results:
            self._publish(job.id)
            return
        self.owned.pop(job.id, None)
        self.deadlines.pop(job.id, None)
        path = job.path
        writer = self.recorder_for(e, job)
        warning = ""
        if writer is not None:
            closed = e.stop_iq_recording() if job.kind == "iq" else e.stop_audio_recording()
            if not closed:
                note = getattr(e, "recording_error", None) or "Could not confirm the saved recording."
            path = closed or path
            # Closing drains the I/Q queue and finishes the WAV header. Only
            # then are the counters final. A path alone can be an empty file.
            if closed and not note:
                if job.kind == "audio" and getattr(writer, "frames", None) == 0:
                    note = "No samples were recorded."
                elif job.kind == "iq":
                    meta = getattr(writer, "meta", None)
                    if isinstance(meta, dict):
                        size = meta.get("bytes")
                        dropped = meta.get("dropped_bytes", 0)
                        if type(size) is int and size < 2:
                            note = "No samples were recorded."
                        elif type(size) is int and size % 2:
                            note = "The I/Q recording ends with an incomplete sample."
                        elif type(dropped) is int and dropped > 0:
                            warning = "Recorder dropped %d bytes. The recording contains gaps." % dropped
        elif not note:
            note = "Recording was interrupted."
        if note:
            self._complete(job, replace(job, state="failed", note=note),
                           ("Capture interrupted", "%s: %s" % (job.label, note), "warn"))
        elif warning:
            self._complete(job, replace(job, state="done", path=path, note=warning),
                           ("Capture saved with gaps", "%s: %s %s" % (job.label, warning, path), "warn"))
        else:
            self._complete(job, replace(job, state="done", path=path, note=""),
                           ("Capture finished", "%s: %s" % (job.label, path), "good"))
