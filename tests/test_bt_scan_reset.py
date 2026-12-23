"""The internal card can reset itself on the first command after a long rest. The scan waits and starts again."""
import errno

import pytest

import aiov2_ctl as a


@pytest.fixture
def waits(monkeypatch, tmp_path):
    slept = []
    monkeypatch.setattr(a.time, "sleep", slept.append)
    monkeypatch.setattr(a.os.path, "isdir", lambda path: True)
    return slept


def scan(monkeypatch, *steps):
    left, seen = list(steps), []

    def run(adapter, seconds, emit):
        step = left.pop(0)
        if step == "late":                      # it was reporting, then broke
            emit({"devices": []})
            raise OSError(errno.EPIPE, "Broken pipe")
        if isinstance(step, int):
            raise OSError(step, "x")
        emit({"devices": [step]})
        return "done"
    monkeypatch.setattr(a, "_bt_scan_run", run)
    return left, seen, (lambda: a._bt_scan_patient("hci1", 5, seen.append))


def test_a_reset_before_anything_was_heard_is_waited_out(monkeypatch, waits):
    left, seen, go = scan(monkeypatch, errno.EPIPE, errno.ENODEV, "tag")
    assert go() == "done" and seen == [{"devices": ["tag"]}] and waits == [4, 3] and not left


def test_it_gives_up_in_the_end_and_says_why(monkeypatch, waits):
    _left, _seen, go = scan(monkeypatch, *[errno.EPIPE] * 4)
    with pytest.raises(OSError, match="Broken pipe|x"):
        go()
    assert waits == list(a.BT_RESET_WAITS)


@pytest.mark.parametrize("step", ["late", errno.EACCES])
def test_other_faults_are_not_hidden(monkeypatch, waits, step):
    left, _seen, go = scan(monkeypatch, step, "tag")
    with pytest.raises(OSError):
        go()
    assert waits == [] and left == ["tag"]
