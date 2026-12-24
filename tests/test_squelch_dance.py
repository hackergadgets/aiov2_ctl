"""Squelch dancing: the beat he follows, the moves he makes, and everything that keeps him still."""
import math
import random
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QRect
from PyQt6.QtGui import QHideEvent, QRegion
from PyQt6.QtWidgets import QWidget

from ops_gui import squelch_body as him, squelch_dance as dance, squelch_head as head, squelch_stage as stage, squelch_view as sv, style
from tests.test_squelch_view import win  # noqa: F401

STEP = .04


def pulses(bpm, low=.25, high=.8):
    long = 60 / bpm
    return lambda t: low + (high - low) * math.exp(-(t % long) / .12)


def talk(seed):
    """Syllables of many lengths in bursts, with a breath between two bursts."""
    rng, spoken, t = random.Random(seed), [], 0.0
    while t < 40:
        for _ in range(rng.randint(3, 14)):
            spoken.append((t, rng.uniform(.3, .9), rng.uniform(.05, .12)))
            t += rng.uniform(.11, .33)
        t += rng.uniform(.2, .7)
    return lambda t: max([.04] + [loud * math.exp(-((t - at - .05) / wide) ** 2) for at, loud, wide in spoken if abs(t - at) < .5])


def follow(level, seconds, follower=None, start=0.0):
    follower, rows = follower or dance.Follower(), []
    for i in range(round(seconds / STEP)):
        now = start + i * STEP
        follower.feed(level(now) if callable(level) else level, now)
        rows.append((now, follower.strength, follower.beats))
    return follower, rows


# ---- the beat

@pytest.mark.parametrize("bpm", [90, 100, 120, 128, 140, 174])
def test_a_clear_beat_is_found_within_a_few_seconds_and_kept(bpm):
    follower, rows = follow(pulses(bpm), 14)
    assert abs(follower.bpm / bpm - 1) < .05
    assert next(now for now, strength, _ in rows if strength > .72) < 4
    late = [(beats - now * bpm / 60 + .5) % 1 - .5 for now, _, beats in rows if now > 6]
    assert max(late) - min(late) < .12 and abs(sum(late) / len(late)) < .15          # in step, and on the beat itself
    counts = [beats for *_, beats in rows]
    assert counts == sorted(counts)                                                   # it never runs backwards, nor jumps as the beat is found
    assert max(b - a for a, b in zip(counts, counts[1:], strict=False)) < bpm / 60 * STEP * 1.6


def test_120_beats_settle_in_three_seconds_and_stop_within_one():
    follower, rows = follow(pulses(120), 8)
    assert next(now for now, strength, _ in rows if strength > .72) <= 3
    _, after = follow(0.0, 2, follower, 8)
    assert next(now for now, strength, _ in after if strength == 0) - 8 <= 1
    follow(pulses(120), 8, follower, 10)
    follower.feed(None, 18)                                                           # switched off: at once
    assert follower.strength == 0


def test_a_radio_that_squashes_its_sound_still_has_a_beat():
    follower, _ = follow(pulses(120, .6, .72), 14)
    assert abs(follower.bpm - 120) < 6 and follower.strength > .72


def test_talk_is_a_gentle_sway_and_next_to_never_a_dance():
    danced = [sum(strength >= .35 for _, strength, _ in follow(talk(seed), 35)[1]) * STEP for seed in range(12)]
    assert sum(danced) < .01 * 12 * 35 and danced[:6] == [0] * 6
    assert max(strength for _, strength, _ in follow(talk(1), 35)[1]) > 0


def test_silence_a_hum_and_hiss_are_not_danced_to():
    rng = random.Random(4)
    assert not any(strength for _, strength, _ in follow(0.0, 10)[1] + follow(.5, 10)[1])
    assert max(strength for _, strength, _ in follow(lambda _t: .4 * (1 + rng.gauss(0, .02)), 20)[1]) < .02


def test_with_no_level_to_be_had_he_keeps_a_steady_time():
    follower, rows = follow(dance.UNKNOWN, 10)
    assert follower.strength == .5 and abs(rows[-1][2] - 10 * dance.STEADY / 60) < .2


# ---- the moves

PLACES = [dance.Place(beat, (beat % 2) * 4 + part, size, move, fast) for move in dance.MOVES for size in (1, 2, 3)
          for beat in range(16) for part in range(4) for fast in (False, True)]


@pytest.mark.parametrize("size", [(1280, 720), (1280, 480)])
def test_every_pose_keeps_to_its_room_clear_of_his_words_and_the_edges(size):
    view = stage.Stage(None, lambda: him.Look())
    view.resize(*size)
    view.ink = view.inks()
    room = view.floor()
    assert view.rect().contains(room) and not room.intersects(view.caption_rect())
    for place in PLACES:
        groove = dance.body(place)
        for squares in view.poses(him.Look(groove=groove)).values():
            assert all(room.contains(QRect(*square[:4]).translated(groove.whip * view.unit(), 0)) for square in squares), place
        case = view.case().translated((groove.dx + groove.lean) * view.unit(), groove.dy * view.unit())
        assert room.contains(case.adjusted(0, -3 * view.unit(), 0, 0))


def test_he_comes_down_on_the_beat_and_a_stronger_one_moves_him_more():
    def moved(size, move="step"):
        return [dance.body(dance.Place(slot // 4, slot, size, move)) for slot in range(8)]
    for size in (1, 2, 3):
        downs = [groove.dy for groove in moved(size)]
        assert downs[0] == max(downs) == downs[4] > min(downs) and len(set(moved(size))) > 4
    far = [max(abs(groove.dx) + abs(groove.lean) for groove in moved(size)) for size in (1, 2, 3)]
    assert far[0] == 1 < far[1] < far[2]
    assert all(groove.arms is None and groove.feet == ((0, 0), (0, 0)) for groove in moved(1))
    looks = {tuple(groove.arms for groove in moved(3, move)) for move in dance.MOVES}
    assert len(looks) == len(dance.MOVES) >= 4
    for groove, slot in zip(moved(3), range(8), strict=True):               # the foot in the air is never the one he stands on
        up = [lift for _, lift in groove.feet]
        assert not up[0 if slot < 4 else 1] and (slot % 4 in (0, 3)) == (up == [0, 0])


def test_hands_change_twice_a_beat_when_the_music_is_fast():
    for move in dance.MOVES:
        poses = [dance.body(dance.Place(slot // 4, slot, 3, move, True)).arms for slot in range(8)]
        assert poses[::2] == poses[1::2] and all(a != b for a, b in zip(poses[::2], poses[2::2], strict=False)), move


def test_the_same_move_goes_both_ways_and_ends_with_a_wink():
    one, other = (dance.body(dance.Place(beat, 0, 3, "point")) for beat in (0, 4))
    assert one.dx == -other.dx and one.arms == other.arms[::-1]
    winks = [beat for beat in range(16) if dance.body(dance.Place(beat, beat % 2 * 4, 3, "step")).eyes in ("left", "right")]
    assert winks == [7, 15]


def test_moves_change_every_few_bars_and_the_size_only_with_the_bar():
    dancer, seen = dance.Dancer(), []
    for i in range(1500):
        place = dancer.step(pulses(120)(i * STEP), i * STEP)
        if place is not None:
            seen.append(place)
    turns = {}
    for place in seen:
        turns.setdefault(place.beat // dance.EACH, set()).add(place.move)
    names = [names for _, names in sorted(turns.items())]
    assert all(len(name) == 1 for name in names) and all(a != b for a, b in zip(names, names[1:], strict=False))
    changes = [b.beat for a, b in zip(seen, seen[1:], strict=False) if a.size != b.size and b.size > 1]
    assert changes and all(beat % 4 == 0 for beat in changes) and seen[-1].size == 3


# ---- in his two views

class Engine:
    """A receiver on a station with 120 beats a minute."""
    audio_enabled = True

    def __init__(self, clock):
        self.clock = clock

    def heard_level(self):
        return pulses(120)(self.clock[0])


@pytest.fixture
def floor():
    made = []

    def make(kind, look=None, size=(1280, 720), **settings):
        now, state = [0.0], [look or him.Look()]
        parent = QWidget()
        parent.win = SimpleNamespace(settings=settings, pages={"SDR": SimpleNamespace(sdr=Engine(now))})
        view = kind(parent, lambda: state[0], clock=lambda: now[0])
        view.resize(*size)
        view.build()
        made.append(parent)

        def go(seconds):
            looks = []
            for _ in range(round(seconds / STEP)):
                now[0] += STEP
                view.step()
                looks.append(view.look)
            return looks
        return SimpleNamespace(view=view, parent=parent, win=parent.win, state=state, go=go)
    yield make
    for parent in made:
        parent.deleteLater()


@pytest.mark.parametrize("kind", [stage.Stage, head.Head])
def test_he_dances_when_ready_and_stops_the_moment_he_is_needed(floor, kind):
    here = floor(kind)
    still = here.view.grab().toImage()
    looks = here.go(8)
    assert len({look.groove for look in looks[-25:]}) > 5 and here.view.grab().toImage() != still
    here.state[0] = him.Look(him.LISTENING)
    looks = here.go(1)
    assert looks[0].groove is None or looks[0].groove.arms is None and not looks[0].groove.eyes       # his face and arms at once
    assert all(look.groove is None for look in looks[4:])                                            # and the rest within four steps
    far = [abs(look.groove.dx) + abs(look.groove.lean) if look.groove else 0 for look in looks]
    assert far == sorted(far, reverse=True)
    here.state[0] = him.Look()
    here.win.pages = {}
    here.go(1)
    here.view.steps, here.view.key = 0, None                                                         # his resting smile ripples by itself
    assert here.view.grab().toImage() == still                                                       # just as he was before


@pytest.mark.parametrize("kind", [stage.Stage, head.Head])
def test_nothing_makes_him_dance_when_he_should_not(floor, kind):
    for state in him.WORDS:
        if state != him.READY:
            assert all(look.groove is None for look in floor(kind, him.Look(state)).go(5)), state
    assert all(look.groove is None for look in floor(kind, him.Look(still=True)).go(5))
    assert all(look.groove is None for look in floor(kind, squelch_dance=False).go(5))
    quiet = floor(kind)
    quiet.win.pages["SDR"].sdr.audio_enabled = False
    assert all(look.groove is None for look in quiet.go(5)) and quiet.view.dancer.follower.last is None      # and it costs nothing


@pytest.mark.parametrize("kind", [stage.Stage, head.Head])
def test_what_is_painted_again_is_all_that_changed(floor, kind):
    here = floor(kind)
    view, asked = here.view, []
    if kind is head.Head:
        view.signal, view.wave = lambda: "98.8 MHz WFM", lambda: (here.view.look.tick % 2 or .5,) * 12
    here.go(5)
    view.steps = 1                                                         # where it does not look for new wires for a while
    kept = view.grab()
    view.update = lambda *area: asked.append(QRegion(*area) if area else QRegion(view.rect()))
    for turn in range(40):
        if turn == 30:
            here.state[0] = him.Look(him.THINKING)
        asked.clear()
        here.go(STEP)
        for area in asked:
            view.render(kept, area.boundingRect().topLeft(), area)
        assert kept.toImage() == view.grab().toImage(), turn


def test_a_swap_between_his_views_keeps_the_beat(floor):
    here = floor(stage.Stage)
    here.go(6)
    face = head.Head(here.parent, lambda: him.Look(), clock=here.view.clock)
    count, before = here.view.dancer.follower.beats, here.view.dancer.follower.strength
    here.view.hideEvent(QHideEvent())
    face.resize(1280, 720)
    face.build()
    face.clock = lambda: here.view.clock() + STEP
    face.step()
    assert face.look.groove is not None and face.dancer.follower.beats > count and abs(face.dancer.follower.strength - before) < .1


def test_reduce_motion_stops_a_dance_at_once(floor):
    here = floor(stage.Stage)
    assert here.go(6)[-1].groove is not None
    here.state[0] = him.Look(still=True)
    assert here.go(STEP)[-1].groove is None


@pytest.mark.parametrize("size", [(1280, 720), (1280, 480)])
@pytest.mark.parametrize("sunk", [0.0, 1.0])
def test_his_whole_face_moves_as_one_and_stays_on_the_screen(floor, size, sunk):
    view = floor(head.Head, size=size).view
    view.sunk = view.sink_to = sunk
    u, words, plate = view.unit(), view.caption_rect(), view.plate_rect()

    def boxes(groove):
        out = {}
        for part, squares in view.parts(him.Look(groove=groove)).items():
            box = QRect()
            for square in squares:
                box = box.united(QRect(*square[:4]))
            out[part] = box
        return out
    rest, seen = boxes(None), set()
    for place in PLACES:
        groove = dance.face(place)
        flat = boxes(dance.Groove(dx=groove.dx, dy=groove.dy))
        for part in ("eyes", "mouth"):
            assert flat[part] == rest[part].translated(groove.dx * u, groove.dy * u)
        now = boxes(groove)
        areas = view.areas(True)
        assert all(areas[part].contains(now[part]) and view.rect().contains(now[part]) for part in now), place
        assert not now["eyes"].intersects(plate) and now["brain"] == rest["brain"]
        seen.add((groove.dx, groove.dy))
    assert len(seen) > 8 and view.caption_rect() == words


def test_his_feet_and_legs_are_as_ever_while_he_does_not_dance():
    feet = him.List(0, 0, 4, him.colours(style.TOKENS["dark"], style.MUTED["dark"]))
    him.feet(feet)
    assert len(feet.kept) == 2 * (2 + 3 + 2) and [square[:4] for square in feet.kept[:2]] == [(100, 356, 36, 20), (104, 356, 28, 20)]


# ---- where the sound comes from

class Signal:
    def __init__(self):
        self.to = []

    def connect(self, slot):
        self.to.append(slot)

    def disconnect(self, slot):
        self.to.remove(slot)


def media(kind="audio", source=None):
    player = SimpleNamespace(audioBufferOutput=lambda: source)
    page = SimpleNamespace(player=player, on=True)
    page.now_playing_state = lambda: {"playing": page.on, "kind": kind}
    return page


def test_the_players_own_sound_is_read_and_let_go_again():
    source = SimpleNamespace(audioBufferReceived=Signal())
    page = media(source=source)
    window, ear = SimpleNamespace(settings={}, pages={"Media": page}), dance.Ear()
    music = dance.Music(ear)
    assert music.level(window, 0.0) == 0.0 and len(source.audioBufferReceived.to) == 1
    ear.newest = .6
    assert music.level(window, .04) == .6 == music.level(window, .08) and music.level(window, .9) == 0.0       # held, then stalled
    page.on = False
    assert music.level(window, 1.2) is None and source.audioBufferReceived.to == []
    page.on, window.settings["squelch_dance"] = True, False
    assert music.level(window, 2) is None and source.audioBufferReceived.to == []


def test_the_radio_takes_over_from_the_player_and_a_late_buffer_is_dropped():
    source = SimpleNamespace(audioBufferReceived=Signal())
    engine = SimpleNamespace(audio_enabled=True, heard_level=lambda: 0.0)
    window, ear = SimpleNamespace(settings={}, pages={"Media": media(source=source), "SDR": SimpleNamespace(sdr=engine)}), dance.Ear()
    music = dance.Music(ear)
    music.level(window, 0.0)
    assert len(source.audioBufferReceived.to) == 1
    engine.heard_level = lambda: .4
    assert music.level(window, .04) == .4 and source.audioBufferReceived.to == []
    ear.take(None)
    assert ear.newest is None
    engine.heard_level = lambda: 0.0
    music.level(window, .08)                                               # and the player is heard again at once
    assert len(source.audioBufferReceived.to) == 1


def test_a_real_buffer_from_the_player_is_as_loud_as_it_sounds():
    np, sound = pytest.importorskip("numpy"), pytest.importorskip("PyQt6.QtMultimedia")
    form = sound.QAudioFormat()
    form.setSampleRate(48000)
    form.setChannelCount(2)
    form.setSampleFormat(sound.QAudioFormat.SampleFormat.Int16)
    wave = (np.sin(np.arange(4096) / 2) * 8000).astype("<i2").tobytes()
    ear = dance.Ear()
    ear.source = object()
    ear.take(sound.QAudioBuffer(wave, form))
    assert abs(ear.newest - dance.loudness(8000 / 32768 / 2 ** .5)) < .03


def test_a_player_that_says_nothing_gets_a_steady_time_and_a_film_gets_none():
    window = SimpleNamespace(settings={}, pages={"Media": media()})
    assert dance.Music(dance.Ear()).level(window, 0.0) == dance.UNKNOWN
    source = SimpleNamespace(audioBufferReceived=Signal())
    window.pages["Media"], music = media(source=source), dance.Music(dance.Ear())
    assert music.level(window, 0.0) == 0.0 and music.level(window, 2.0) == dance.UNKNOWN
    window.pages["Media"] = media("video")
    assert dance.Music(dance.Ear()).level(window, 0.0) is None


def test_music_keeps_him_awake_in_the_real_window_and_the_setting_is_kept(win):  # noqa: F811
    from ops_gui import data
    view = sv.open(win)
    view.stirred -= sv.SLEEP_S + 1
    assert view.state() == him.ASLEEP and view.whole.dancer is view.head.dancer
    view.dancer.heard_at = view.whole.clock()
    assert view.state() == him.READY
    view.dancer.heard_at -= dance.AWAKE_S + 1
    assert view.state() == him.ASLEEP
    assert data.SETTINGS_SCHEMA[dance.SETTING] == {"kind": "bool"} and dance.wanted(SimpleNamespace(settings={}))
    sv.close(win)
