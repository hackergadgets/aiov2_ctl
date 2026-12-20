"""Broadcast pictures belong to one ensemble, even if the timestamp is reused."""
from ops_gui.decoders_panel import DabAdapter
from tests.test_dab import MUX, metadata_runner


def test_missed_ensemble_change_invalidates_a_cached_picture():
    runner, station = metadata_runner()
    adapter = DabAdapter(runner)
    runner.fetch = lambda _: b"earlier picture"
    assert adapter.poll_slide(fetch_now=True)
    assert adapter.slide == b"earlier picture"
    assert not adapter.poll_slide(fetch_now=True)
    old_stamp = station.slide_changed
    # Both changes occur between two screen refreshes.
    for identity in (0x1234, 0xCE15):
        runner.fetch = lambda _, eid=identity: dict(MUX, ensemble={"id": eid})
        runner._watch(runner.proc, station.key, "mock")
    assert station.slide_changed == old_stamp
    runner.fetch = lambda _: b""
    assert adapter.poll_slide(fetch_now=True)
    assert adapter.slide is None
    runner.fetch = lambda _: b"current picture"
    assert adapter.poll_slide(fetch_now=True)
    assert adapter.slide == b"current picture"


def test_picture_returning_after_a_rapid_retune_is_ignored():
    runner, station = metadata_runner()
    adapter = DabAdapter(runner)

    def delayed(_):
        for identity in (0x1234, 0xCE15):
            runner.fetch = lambda _, eid=identity: dict(MUX, ensemble={"id": eid})
            runner._watch(runner.proc, station.key, "mock")
        return b"picture ready just before retuning"

    runner.fetch_slide = delayed
    assert adapter.poll_slide(fetch_now=True)
    assert adapter.slide is None
