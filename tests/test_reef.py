"""The ASCII reef screensaver (ops_gui/reef.py): the life in it, the scene in characters, and the widget off screen."""
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from ops_gui import reef, screensaver as ss  # noqa: E402

PAL = {"bg": "#000000", "text": "#ffffff", "dim": "#aaaaaa", "accent": "#ff8000", "accent2": "#4060ff",
       "label": "#ff5533", "data": "#30d0d0", "good": "#30d030", "warn": "#ffd030", "hot": "#ff3030"}


def run(scene, seconds, dt=0.05):
    for _ in range(round(seconds / dt)):
        reef.step(scene, dt)
    return scene


def test_the_same_seed_plays_the_same_way_and_another_does_not():
    one, two, other = (run(reef.new_reef(seed=s), 40) for s in (5, 5, 6))
    assert reef.render(one).cells == reef.render(two).cells
    assert reef.render(one).cells != reef.render(other).cells


def test_drawing_moves_nothing():
    scene = run(reef.new_reef(seed=2), 5)
    before = dict(scene.fish), dict(scene.crab), dict(scene.jelly), scene.rng.getstate()
    assert reef.render(scene).cells == reef.render(scene).cells
    assert before == (scene.fish, scene.crab, scene.jelly, scene.rng.getstate())


@pytest.mark.parametrize("cols,rows", [(160, 45), (100, 37), (240, 45), (20, 12)])
def test_everyone_stays_in_the_picture_for_a_long_time(cols, rows):
    scene = reef.new_reef(cols, rows, seed=11)
    for _ in range(4000):
        reef.step(scene, 0.1)
        assert 0 < scene.fish["x"] < cols and 0 < scene.fish["y"] < rows
        assert 0 < scene.crab["x"] < cols
        assert -1 <= scene.fish["facing"] <= 1
        assert len(scene.bubbles) <= 60
    assert len(reef.render(scene).cells) == cols * rows


def test_the_fish_goes_home_visits_the_crab_and_comes_up_to_the_glass():
    scene, moods, home = reef.new_reef(seed=4), set(), []
    for _ in range(9000):
        reef.step(scene, 0.1)
        moods.add(scene.fish["mood"])
        if scene.fish["mood"] == "home":
            home.append(reef.distance(scene.fish["x"], scene.fish["y"], scene.home[0], scene.home[1] - 14))
    assert moods == {"cruise", "home", "crab", "glass"}
    assert min(home) < 8, "it settles in among the arms"


def test_the_crab_raises_its_claws_when_the_fish_is_close_and_lowers_them_after():
    scene = reef.new_reef(seed=1)
    crab, fish = scene.crab, scene.fish
    fish["x"], fish["y"] = crab["x"], crab["y"] - 10
    for _ in range(20):
        reef.step_crab(scene, 0.05)
    assert crab["scared"] and crab["raise"] > 0.9
    held = crab["x"]
    fish["x"], fish["y"] = crab["x"] + 100, 5
    for _ in range(60):
        reef.step_crab(scene, 0.05)
    assert not crab["scared"] and crab["raise"] < 0.1
    assert abs(crab["x"] - held) < 60


def test_the_claws_do_not_flicker_on_the_edge_of_being_close():
    scene = reef.new_reef(seed=1)
    crab, fish = scene.crab, scene.fish
    fish["x"] = crab["x"]
    fish["y"] = crab["y"] - (reef.SCARE + 2) / 2
    reef.step_crab(scene, 0.05)
    assert not crab["scared"]
    fish["y"] = crab["y"] - (reef.SCARE - 2) / 2
    reef.step_crab(scene, 0.05)
    assert crab["scared"]
    fish["y"] = crab["y"] - (reef.SCARE + 2) / 2
    reef.step_crab(scene, 0.05)
    assert crab["scared"], "it waits until the fish is clearly away"


def test_the_arms_lean_away_from_the_fish():
    scene = reef.new_reef(seed=1)
    scene.fish["x"], scene.fish["y"] = scene.home[0], scene.home[1] - 14
    for _ in range(60):
        reef.step_arms(scene, 0.05)
    left = [a["push"] for a in scene.arms if a["u"] < -0.3]
    right = [a["push"] for a in scene.arms if a["u"] > 0.3]
    assert max(left) < 0 < min(right)


def test_bubbles_rise_and_leave():
    scene = reef.new_reef(seed=1)
    scene.vent_wait = [1e9] * len(scene.vents)
    reef.add_bubble(scene, 50, 20)
    reef.step_bubbles(scene, 1.0)
    assert scene.bubbles[0]["y"] < 20
    for _ in range(20):
        reef.step_bubbles(scene, 1.0)
    assert scene.bubbles == []


def test_the_jellyfish_drifts_off_and_comes_back_from_a_side():
    scene = reef.new_reef(seed=1)
    jelly = scene.jelly
    jelly["x"], jelly["way"] = scene.cols + 15.9, 1
    while not jelly["wait"]:
        reef.step_jelly(scene, 0.1)
    assert jelly["x"] in (-16, scene.cols + 16)
    gone = reef.Grid(scene.cols, scene.rows)
    reef.draw_jelly(scene, gone)
    assert not "".join(gone.text()).strip()


def test_the_scene_has_every_part_in_its_own_ink():
    scene = run(reef.new_reef(seed=3), 12)
    seen = {ink // reef.SHADES for char, ink in reef.render(scene).cells if char != " "}
    assert seen == set(range(len(reef.ROLES)))
    text = reef.render(scene).text()
    assert len(text) == reef.ROWS and {len(line) for line in text} == {reef.COLS}
    assert all(ord(c) < 127 for line in text for c in line)


def test_a_long_gap_is_simulated_in_short_steps_and_capped():
    scene = reef.new_reef(seed=1)
    reef.step(scene, 3600)
    assert scene.t == pytest.approx(1.0)
    reef.step(scene, -5)
    assert scene.t == pytest.approx(1.0)


def test_only_what_changed_is_drawn_again():
    old = [reef.EMPTY] * 200
    new = list(old)
    new[3] = new[150] = ("o", 4)
    assert reef.changed_cells(old, new) == [3, 150]
    assert reef.changed_cells(old, list(old)) == []
    assert list(reef.changed_cells(None, new)) == list(range(200))
    scene = run(reef.new_reef(seed=3), 5)
    before = reef.render(scene).cells
    reef.step(scene, 0.05)
    assert len(reef.changed_cells(before, reef.render(scene).cells)) < len(before) / 4


def test_shapes_and_strokes():
    assert reef.half_height(-1) == 0 and reef.half_height(0.42) == 0.248 and reef.half_height(2) == 0.070
    assert [reef.slope_char(*d) for d in ((5, 0), (0, 5), (2, 1), (2, -1))] == ["-", "|", "\\", "/"]
    assert reef.back_fin(0.1) == 0 and reef.back_fin(0.4) > reef.back_fin(0.53)


def test_the_characters_grow_with_the_screen_and_cover_it():
    assert reef.grid_size(1280, 720) == (160, 45, 16)
    assert reef.grid_size(1920, 1080) == (160, 45, 24)
    assert reef.grid_size(2560, 1440) == (160, 45, 32)
    cols, rows, px = reef.grid_size(1283, 701)
    assert cols * px // 2 >= 1283 and rows * px >= 701


def test_the_colours_come_from_the_theme():
    colours = reef.inks(PAL, ss.mix)
    assert len(colours) == len(reef.ROLES) * reef.SHADES
    assert colours[reef.BODY + 5] == PAL["accent"] and colours[reef.BAR + 5] == PAL["text"]
    assert reef.inks(dict(PAL, accent="#00ff00"), ss.mix)[reef.BODY + 5] == "#00ff00"


def test_it_is_a_kind_with_a_desktop_launcher(tmp_path, monkeypatch):
    from ops_gui import desktop_saver
    assert dict(ss.KINDS)["reef"] == "ASCII reef"
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    desktop_saver.register()
    entry = (tmp_path / "applications/aiov2-screensaver-reef.desktop").read_text(encoding="utf-8")
    assert "Name=AIO ASCII reef" in entry and "Categories=Screensaver;" in entry


def test_the_original_and_its_licence_are_credited():
    credits = (Path(reef.__file__).resolve().parent.parent / "CREDITS.md").read_text(encoding="utf-8")
    for words in ("github.com/a0s/ascii-reef", "Copyright (c) 2026 a0s", "Permission is hereby granted"):
        assert words in credits


def test_the_saver_draws_it_off_screen_and_paces_itself():
    from PyQt6.QtWidgets import QApplication, QWidget

    app = QApplication.instance() or QApplication([])
    win = QWidget()
    win.resize(1280, 720)
    win.sync_presentation = lambda: None
    win.show()
    saver = ss.build(win)
    saver.start("reef")
    try:
        assert saver.pacer is not None and saver.pacer.interval >= ss.TICK_MS["reef"]
        assert saver.timer.interval() == saver.pacer.interval
        first = saver.grab().toImage()
        saver.last -= 0.2
        saver.tick()
        second = saver.grab().toImage()
        assert (first.width(), first.height()) == (1280, 720)
        assert len({first.pixel(x, y) for x in range(0, 1280, 3) for y in range(0, 720, 3)}) > 10
        assert first != second
        win.resize(800, 480)
        saver.setGeometry(win.rect())
        assert not saver.grab().isNull()
        assert saver.state["reef"].cols == 100
    finally:
        saver.stop()
        app.processEvents()
    assert saver.state == {}
