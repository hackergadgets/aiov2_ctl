"""Squelch dances: a beat follower, the moves for all of him and for his face, and where the sound's level comes from.

`Follower` takes one loudness at a time and works out the beat. `Dancer` turns that into a place in a dance, and `body`
and `face` say how he stands at that place, as a `Groove` for the drawing. Nothing here draws or needs Qt."""
import cmath
import math
import random
from dataclasses import dataclass, replace

SETTING = "squelch_dance"
UNKNOWN = -1.0                                              # something plays, and nothing can say how loud it is
SLOWEST, FASTEST, TOP = 60, 180, 300                        # beats a minute, and how far up a doubled beat is looked for
TAU, TRUST = 3.0, 4.0                                       # seconds before a beat, and a right guess, count for a third as much
QUIET, QUIET_S = .03, .8                                    # quieter than this, for this long, is silence
LATE = .03                                                  # seconds after a sound begins that its level has been seen to rise
APART = .12                                                 # seconds: closer than this, two attacks are one
SURE, SURE_S, LOST, LOST_S = .56, .4, .35, .6               # how sure of a beat before dancing to it, and before giving up
STEADY, SWAY = 104, 66                                      # beats a minute with no level to follow, and with no beat to be found
AWAKE_S = 20                                                # music keeps him awake for this long after it was last heard


def share(value, low, high):
    """How far value is from low to high, 0 to 1."""
    return min(1.0, max(0.0, (value - low) / (high - low)))


def folded(bpm):
    return bpm / 2 if bpm > FASTEST else bpm


class Follower:
    """`feed(level, now)` with the loudness, 0 to 1. Then `beats` counts beats and is a whole number on each one,
    `strength` is 0 with nothing to dance to, about a quarter for talk, and up to 1 for a clear beat."""
    BANK = [SLOWEST * 1.01 ** k for k in range(int(math.log(TOP / SLOWEST) / math.log(1.01)) + 1)]
    LIKELY = [(.92 if bpm > FASTEST else 1) * math.exp(-.5 * (math.log2(folded(bpm) / 115) / .9) ** 2) for bpm in BANK]

    def __init__(self):
        self.beats = 0.0
        self.reset()

    def reset(self):
        """Forget the music, but not the count, so that he goes on from where he was."""
        self.last = self.began = self.heard = self.hit = None
        self.recent, self.lively, self.hits = [], 0.0, []
        self.sums = [0j] * len(self.BANK)
        self.at, self.turn, self.found, self.right, self.tried = None, 0.0, 0.0, 0.0, 0.0
        self.rival, self.since, self.locked, self.strength, self.near = None, None, False, 0.0, True

    @property
    def phase(self):
        return self.beats % 1

    @property
    def bpm(self):
        return self.found if self.locked else SWAY

    def feed(self, level, now):
        if self.last is not None and not 0 <= now - self.last < 1:
            self.reset()
        gone, self.last = now - self.last if self.last is not None else 0.0, now
        if level is None:
            self.reset()
            return
        if level == UNKNOWN:
            self.beats, self.strength = self.beats + gone * STEADY / 60, .5
            return
        if self.began is None:
            self.began = self.heard = now
        if level >= QUIET:
            self.heard = now
        if now - self.heard >= QUIET_S:
            self.reset()
            return
        self.listen(math.log2(max(.02, level)), now, gone)
        self.judge(now)
        self.run(now, gone)

    def listen(self, loud, now, gone):
        """Find the start of each sound that stands out."""
        if self.recent:
            self.lively += (abs(loud - self.recent[-1]) - self.lively) * min(1.0, gone / 1.0)
            rise = loud - min(self.recent)
            if rise > max(.08, 2.2 * self.lively) and (self.hit is None or now - self.hit >= APART):
                self.hit = now
                self.note(min(rise, 1.5), now)
        self.recent = [*self.recent[-2:], loud]

    def note(self, big, now):
        """Add an attack to how well each tempo fits what was heard, the newest counting most."""
        t = now - self.began
        if len(self.hits) > 1:                              # was it where the beat so far said it would be?
            old = math.exp(-(now - self.hits[-1]) / TRUST)
            off = self.BANK[self.at] / 60 * t + self.turn
            self.right, self.tried = self.right * old + big * math.cos(2 * math.pi * off), self.tried * old + big
        fade = math.exp(-(now - self.hits[-1]) / TAU) if self.hits else 1.0
        self.sums = [s * fade + cmath.rect(big, -2 * math.pi * bpm / 60 * t) for s, bpm in zip(self.sums, self.BANK, strict=True)]
        self.hits = [*self.hits[-11:], now]
        fits = [abs(s) * likely for s, likely in zip(self.sums, self.LIKELY, strict=True)]
        best = max(range(len(fits)), key=fits.__getitem__)
        if self.locked and abs(best - self.at) > 4:         # another tempo has to be clearly better, and for a while
            near = max(range(max(0, self.at - 4), min(len(fits), self.at + 5)), key=fits.__getitem__)
            self.rival = (self.rival or now) if fits[best] > 1.2 * fits[near] else None
            if self.rival is None or now - self.rival < 2:
                best = near
            else:
                self.rival = None
        else:
            self.rival = None
        self.at = best
        self.turn = cmath.phase(self.sums[best]) / (2 * math.pi)
        between = 0.0
        if 0 < best < len(fits) - 1:
            a, b, c = fits[best - 1:best + 2]
            between = .5 * (a - c) / (a - 2 * b + c) if a - 2 * b + c else 0.0
        self.found = folded(self.BANK[best] * 1.01 ** max(-.5, min(.5, between)))

    @property
    def sure(self):
        """How well the beat has foretold what came, 0 to 1. Talk may fit a tempo afterwards, but it never keeps to one."""
        return max(0.0, self.right / (self.tried + .8 * max(.1, self.tried / max(1, len(self.hits))))) if self.tried else 0.0

    def judge(self, now):
        """Whether there is a beat, and how strongly it moves him."""
        sure = self.sure * (1 - share(now - self.hits[-1], 2, 3)) if self.hits else 0.0
        enough = len(self.hits) >= 5 and now - self.hits[0] >= 180 / self.found
        turning = sure < LOST if self.locked else sure >= SURE and enough
        self.since = (self.since or now) if turning else None
        if turning and now - self.since >= (LOST_S if self.locked else SURE_S):
            self.since = None
            self.locked, self.near = not self.locked, False
        moving = .3 * share(self.lively, .06, .16)          # talk, or music whose beat is not found yet
        self.strength = max(moving, (.4 + .6 * share(sure, .5, .8)) * share(self.lively, .01, .03)) if self.locked else moving

    def measured(self, now, near):
        """The part of a beat that has gone, by what was heard."""
        part = (self.BANK[self.at] / 60 * (now - self.began + LATE) + self.turn) % 1
        if self.BANK[self.at] > FASTEST:                    # every other one of these is a beat: keep to the nearer
            part = min((part / 2, part / 2 + .5), key=lambda p: abs((p - near + .5) % 1 - .5))
        return part

    def run(self, now, gone):
        """The count goes on at the tempo, a little faster or slower to come into step with a beat just found or one that
        drifts. It never jumps and never goes back."""
        on = self.beats + gone * self.bpm / 60
        if self.locked:
            off, most = (self.measured(now, on) - on + .5) % 1 - .5, .1 if self.near else .5
            self.near = self.near or abs(off) < .05
            on += max(-most, min(most, off * 4)) * gone * self.bpm / 60
        self.beats = on


# ---- the dance

@dataclass(frozen=True)
class Groove:
    """How he stands at one moment of a dance, in squares of his grid."""
    dx: int = 0
    dy: int = 0                                             # down
    lean: int = 0                                           # how much further his top goes than his feet
    whip: int = 0                                           # and the aerial's tip after that
    tilt: int = 0                                           # one eye up and the other down
    feet: tuple = ((0, 0), (0, 0))                          # (outwards, up) of each
    arms: tuple = None                                      # ((elbow), (hand), what the hand does) of each, or as at rest
    eyes: str = ""                                          # "happy", "left" or "right" for a wink
    glance: int = 0
    brow: int = 0
    laugh: bool = False
    pulse: float = 0.0                                      # 1 on the beat
    squash: bool = False                                    # hands a little wider as they land
    lamp: int = -1


@dataclass(frozen=True)
class Place:
    """Where he is in a dance: which beat, which quarter of two beats, how big, and which move."""
    beat: int
    slot: int
    size: int                                               # 1 sways, 2 dances, 3 dances hard
    move: str
    fast: bool = False


MOVES = ("step", "pump", "point", "shimmy", "raise")
EACH = 8                                                    # beats of one move; the second half is the first in a mirror
# Down on the beat, held low, then up, for each quarter of a beat; and across, for each quarter of two.
DOWN = {1: (1, 1, 0, 0), 2: (2, 1, 0, -1), 3: (3, 2, -1, -2)}
ACROSS = {1: (-1, -1, -1, 0, 1, 1, 1, 0), 2: (-3, -3, -2, 1, 3, 3, 2, -1), 3: (-5, -5, -3, 1, 5, 5, 3, -1)}
LEAN = {1: (0,) * 8, 2: (-1, -1, -1, 0, 1, 1, 1, 0), 3: (-2, -2, -1, 1, 2, 2, 1, -1)}
HIP = ((13, 69), (5, 75), "fist")


class Dancer:
    """`step(level, now)` gives a Place, or None with nothing to dance to. The size of a dance changes every four beats."""

    def __init__(self):
        self.follower, self.music = Follower(), Music(Ear())
        self.size, self.set_at, self.heard_at = 0, None, None
        self.turn, self.doing = None, ""

    def step(self, level, now):
        self.follower.feed(level, now)
        strong = self.follower.strength
        if strong <= .02:
            self.size = 0
            return None
        self.heard_at = now
        beat, wanted = math.floor(self.follower.beats), 3 if strong >= .72 else 2 if strong >= .35 else 1
        if not self.size or beat // 4 != self.set_at or wanted == 1:
            self.size, self.set_at = wanted, beat // 4
        return Place(beat, math.floor(self.follower.beats * 4) % 8, self.size, self.move(beat // EACH), self.follower.bpm > 145)

    def move(self, turn):
        """Each move for its few bars, and never the same one twice running."""
        if turn != self.turn:
            self.turn, self.doing = turn, random.choice([move for move in MOVES if move != self.doing])
        return self.doing

    def awake(self, now):
        return self.heard_at is not None and now - self.heard_at < AWAKE_S


def mirrored(place):
    """Whether this part of the move goes the other way."""
    return place.beat % EACH >= EACH // 2


def flipped(groove):
    return replace(groove, dx=-groove.dx, lean=-groove.lean, whip=-groove.whip, tilt=-groove.tilt, glance=-groove.glance,
                   feet=groove.feet[::-1], arms=groove.arms and groove.arms[::-1])


def expression(place):
    """What both views do with his eyes, brows and mouth."""
    beat, held = place.beat % EACH, place.slot % 4 < 2
    eyes = ""
    if place.size > 1 and held:
        eyes = "happy" if beat == 3 and place.size == 3 else ("left" if place.beat // EACH % 2 else "right") if beat == EACH - 1 else ""
    # He looks where he goes next a moment before he goes there.
    glance = (-2, -2, -2, 2, 2, 2, 2, -2)[place.slot] if place.size > 1 else (-1, -1, -1, 0, 1, 1, 1, 0)[place.slot]
    brow = (0, 0, 1, 2)[place.slot % 4] if place.size > 1 else 0
    pulse = ((1.0, .5, 0, 0)[place.slot % 4]) * place.size / 3
    return Groove(eyes=eyes, glance=glance, brow=brow, laugh=place.size == 3 and beat in (3, 6, 7), pulse=pulse, lamp=place.beat % 3)


# Where a fist is for each quarter of two beats of a pump, and the elbow and hand of an arm that points: they slow at each end.
PUMP = ((12, 45), (12, 43), (12, 49), (13, 59), (12, 70), (12, 72), (13, 66), (13, 55))
POINT = (((12, 50), (18, 30)), ((12, 50), (18, 29)), ((12, 53), (17, 38)), ((10, 62), (14, 57)), ((8, 70), (8, 75)), ((8, 71), (7, 78)),
         ((9, 69), (10, 68)), ((11, 58), (15, 47)))


def arms(move, slot, fast=False):
    """((elbow, hand, what the hand does) of his left arm, and of his right), as (outwards from the case, row)."""
    if fast:                                                # hands cannot be read any faster than two a beat
        slot = (0, 0, 3, 3, 4, 4, 7, 7)[slot]
    second, part = slot // 4, slot % 4
    if move == "pump":
        return tuple(((11, 68), PUMP[(slot + other) % 8], "fist") for other in (0, 4))
    if move == "point":                                     # up and out on one beat, down across himself on the next
        elbow, hand = POINT[slot]
        return (elbow, hand, "point" if hand[1] < 40 else "fist"), HIP
    if move == "shimmy":
        lift = 4 if slot % 2 else -4
        return ((10, 68), (15, 60 + lift), "mitt"), ((10, 68), (15, 60 - lift), "mitt")
    if move == "raise":                                     # hands up beside his screen, swaying together
        way, dip = (-1 if second else 1) * (0 if part == 3 else 3), (3, 2, 0, -1)[part]
        return ((12, 46), (14 + way, 22 + dip), "mitt"), ((12, 46), (14 - way, 22 + dip), "mitt")
    low, high = ((7, 72), (6, 78), "mitt"), ((9, 66), (15, 59), "mitt")     # a step: they swing against the way he goes
    pair = (((8, 70), (10, 70), "mitt"),) * 2 if part == 3 else (low, high)
    return pair[::-1] if second else pair


def body(place):
    """How all of him stands."""
    slot, size, move = place.slot, place.size, place.move
    face = expression(place)
    lean = LEAN[size]
    groove = replace(face, dx=ACROSS[size][slot], dy=DOWN[size][slot % 4], lean=lean[slot], whip=max(-2, min(2, lean[slot - 1] - lean[slot])),
                     squash=size > 1 and slot % 4 == 0)
    if size > 1:
        groove = replace(groove, arms=arms(move, slot, place.fast))
        if move == "shimmy":                                # his feet stay, and his shoulders go twice as fast
            side = 1 if (slot // 2 if place.fast else slot) % 2 else -1
            groove = replace(groove, dx=side, lean=side * (size - 1), whip=-side)
        elif move != "raise" or size == 3:                  # the foot without his weight comes up, and is down before it is needed
            up = ((0, 0), (1, 1), (2, 3), (0, 0))[slot % 4]
            groove = replace(groove, feet=((0, 0), up) if slot < 4 else (up, (0, 0)))
    if mirrored(place):
        groove = replace(flipped(groove), eyes=groove.eyes)
    return groove


def face(place):
    """How his face hangs when it is all there is of him: side to side, a nod on the beat, and a tilt that changes sides
    every two beats, upright for a moment between."""
    slot, size = place.slot, place.size
    across = {1: (-1, -1, 0, 0, 1, 1, 0, 0), 2: (-2, -2, -1, 0, 2, 2, 1, 0), 3: (-3, -3, -2, 1, 3, 3, 2, -1)}[size][slot]
    nod = {1: (0, 0, 0, 0), 2: (1, 1, 0, 0), 3: (1, 1, 0, -1)}[size][slot % 4]
    tilt = 0 if size == 1 or slot == 7 else 1 if place.beat // 2 % 2 else -1
    groove = replace(expression(place), dx=across, dy=nod, tilt=tilt)
    return replace(flipped(groove), eyes=groove.eyes) if mirrored(place) else groove


def eased(groove):
    """Half way back to how he stands at rest, or None once he is there. His face and arms are at rest at once."""
    def half(value):
        return int(value / 2)
    back = Groove(dx=half(groove.dx), dy=half(groove.dy), lean=half(groove.lean))
    return back if back != Groove() else None


# ---- where the sound comes from

def loudness(rms):
    """The receiver's own scale, so a station is as loud whichever radio plays it."""
    return min(1.0, (max(0.0, rms) * 5) ** .6)


class Ear:
    """The level of what the Media player plays. It reads the sound the player already hands out for its visualiser."""
    PATIENCE = 1.5                                          # seconds without a level before he goes by himself

    def __init__(self):
        self.source, self.began, self.newest, self.level, self.fresh = None, None, None, 0.0, None

    def take(self, buffer):
        if self.source is None:                             # one that was still on its way when the player was let go
            return
        try:
            import numpy as np

            from .media import _buffer_mono
            mono = _buffer_mono(buffer, np)
            if mono is not None:
                self.newest = max(self.newest or 0.0, loudness(float(np.sqrt(np.mean(np.square(mono))))))
        except (ImportError, RuntimeError, TypeError, ValueError):
            pass

    def hear(self, player, now):
        """How loud it is, or UNKNOWN when this Qt does not say."""
        if self.began is None:
            self.began = now
            try:
                self.source = player.audioBufferOutput()
                if self.source is not None:
                    self.source.audioBufferReceived.connect(self.take)
            except (AttributeError, RuntimeError, TypeError):
                self.source = None
        if self.newest is not None:
            self.level, self.newest, self.fresh = self.newest, None, now
        if self.fresh is None:
            return UNKNOWN if self.source is None or now - self.began > self.PATIENCE else 0.0
        return self.level if now - self.fresh < .6 else 0.0        # a station that has stalled is silent

    def close(self):
        """Leave the player alone, which costs nothing."""
        if self.source is not None:
            try:
                self.source.audioBufferReceived.disconnect(self.take)
            except (RuntimeError, TypeError):
                pass
        self.__init__()


def wanted(win):
    return (getattr(win, "settings", None) or {}).get(SETTING) is not False


def player_of(win):
    """The Media player while it plays music or a station, else None. A film is not for dancing to."""
    page = win.pages.get("Media")
    state = getattr(page, "now_playing_state", lambda: None)()
    return getattr(page, "player", None) or page if state and state.get("playing") and state.get("kind") != "video" else None


class Music:
    """`level(win, now)`: how loud the music is now, UNKNOWN, or None with nothing playing or the setting off."""
    LOOK_S = .2                                             # how often it asks whether the player is playing

    def __init__(self, ear):
        self.ear, self.player, self.asked = ear, None, None

    def level(self, win, now):
        if win is None or not wanted(win) or not isinstance(getattr(win, "pages", None), dict):
            self.close()
            return None
        engine = getattr(win.pages.get("SDR"), "sdr", None)
        radio = bool(getattr(engine, "audio_enabled", False))
        heard = getattr(engine, "heard_level", lambda: 0.0)() if radio else 0.0
        if heard:
            self.close()
            return heard
        if self.asked is None or not 0 <= now - self.asked < self.LOOK_S:
            self.asked, player = now, player_of(win)
            if player is not self.player:
                self.close()
                self.player = player
        if self.player is not None:
            return self.ear.hear(self.player, now)
        return 0.0 if radio else None

    def close(self):
        if self.player is not None:
            self.ear.close()
        self.player = self.asked = None


def dancer_of(parent):
    """The one dancer for both views of him, so that a swap between them does not lose the beat."""
    if parent is None:
        return Dancer()
    if getattr(parent, "dancer", None) is None:
        parent.dancer = Dancer()
    return parent.dancer


def awake(parent, now):
    """Whether music keeps him from falling asleep."""
    dancer = getattr(parent, "dancer", None)
    return dancer is not None and dancer.awake(now)
