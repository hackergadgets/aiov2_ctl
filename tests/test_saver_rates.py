"""How often each screensaver draws, and how Mandelbrot picks its own rate."""
import inspect

from ops_gui import screensaver as s


def test_mandelbrot_tops_out_at_thirty_frames_a_second():
    assert s.TICK_MS["mandelbrot"] == 33 == s.RATE_STEPS[0]
    assert list(s.RATE_STEPS) == sorted(s.RATE_STEPS)


def test_the_other_savers_keep_their_rates():
    assert {k: v for k, v in s.TICK_MS.items() if k != "mandelbrot"} == {
        "stars": 66, "rain": 100, "liquid": 83, "signals": 500, "reef": 50, "globe": 66}


def test_a_small_computer_starts_slow_and_a_big_one_at_the_top():
    assert s.starting_interval(4, 8000) == 33
    assert s.starting_interval(4, None) == 33
    assert s.starting_interval(2, 8000) == 50
    assert s.starting_interval(4, 1024) == 50          # four cores, little memory
    assert s.starting_interval(1, 512) == 100
    assert s.starting_interval(4, 512) == 100
    assert s.starting_interval(None, None) == 100      # cannot tell: be gentle


def test_memory_is_read_from_meminfo_and_none_when_it_cannot_be(tmp_path):
    path = tmp_path / "meminfo"
    path.write_text("MemTotal:        8048576 kB\nMemFree: 1 kB\n")
    assert s.memory_mb(str(path)) == 7859
    assert s.memory_mb(str(tmp_path / "absent")) is None
    path.write_text("MemTotal: lots\n")
    assert s.memory_mb(str(path)) is None


def test_late_frames_or_heavy_work_move_down_one_rung():
    assert s.next_interval(33, 48.0, 5.0) == 50        # frames arriving late
    assert s.next_interval(33, 33.0, 25.0) == 50       # on time, but the work fills the gap
    assert s.next_interval(100, 300.0, 90.0) == 100    # already on the bottom rung


def test_clear_headroom_moves_up_one_rung_and_no_further():
    assert s.next_interval(50, 50.0, 4.0) == 33
    assert s.next_interval(100, 100.0, 4.0) == 66
    assert s.next_interval(50, 50.0, 20.0) == 50       # not enough room at the faster rate
    assert s.next_interval(33, 33.0, 1.0) == 33        # already at the top


def test_a_steady_frame_rate_is_left_alone():
    assert s.next_interval(33, 33.5, 8.0) == 33
    pacer = s.Pacer(33)
    assert all(pacer.frame(33.0, 6.0) is None for _ in range(s.RATE_WINDOW * 5))
    assert pacer.interval == 33


def test_the_pacer_drops_when_it_cannot_keep_up_then_holds_before_rising():
    pacer = s.Pacer(33)
    out = [pacer.frame(60.0, 30.0) for _ in range(s.RATE_WINDOW)]
    assert out[:-1] == [None] * (s.RATE_WINDOW - 1) and out[-1] == 50
    easy = [pacer.frame(50.0, 3.0) for _ in range(s.RATE_WINDOW * s.RATE_HOLD_AFTER_DROP)]
    assert set(easy) == {None} and pacer.interval == 50          # held down: no hunting
    assert [pacer.frame(50.0, 3.0) for _ in range(s.RATE_WINDOW)][-1] == 33


def test_a_gap_from_being_hidden_is_not_counted_as_a_late_frame():
    pacer = s.Pacer(33)
    assert pacer.frame(5000.0, 2.0) is None and pacer.gaps == []


def test_an_unknown_start_falls_back_to_the_top_rung():
    assert s.Pacer(41).interval == 33 and s.Pacer().interval == 33


def test_a_kind_with_a_slower_top_rate_is_never_paced_past_it():
    pacer = s.Pacer(50, 50)
    assert all(pacer.frame(50.0, 1.0) is None for _ in range(s.RATE_WINDOW * 5))
    assert pacer.interval == 50 and s.Pacer(33, 50).interval == 50


def test_only_the_heavier_kinds_are_paced_and_the_timer_follows_them():
    source = inspect.getsource(s)
    assert s.PACED == ("mandelbrot", "reef", "globe") and "if self.kind in PACED:" in source
    assert "self.timer.start(pacer.interval if pacer else TICK_MS.get(self.kind, 1000))" in source
    assert "self.timer.setInterval(changed)" in source
