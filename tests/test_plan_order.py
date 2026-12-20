"""Stable first-ready ordering and isolation across repeated planner calls."""
import itertools
from pathlib import Path

import pytest

import aiov2_ctl
from aio_controller import install


@pytest.fixture(params=(aiov2_ctl, install))
def ctl(request):
    return request.param


def test_first_ready_including_forward_dependencies(ctl):
    # service-off steps carry only the explicit edges in this small graph.
    deps = {"a": ("c",), "b": (), "c": ("d",), "d": (), "e": ("a", "b")}
    for order in itertools.permutations(deps):
        steps = [dict(id=k, kind="service-off", feature="core", requires=deps[k]) for k in order]
        expected = []
        while len(expected) < len(order):
            expected.append(next(k for k in order if k not in expected and set(deps[k]) <= set(expected)))
        assert [s["id"] for s in ctl.install_prerequisites(steps)] == expected
        assert [s["id"] for s in steps] == list(order)


@pytest.mark.parametrize("missing", ["a", "other"])
def test_blocked_after_ready_steps(ctl, missing):
    steps = [dict(id="a", kind="service-off", feature="core", requires=(missing,)),
             dict(id="b", kind="service-off", feature="core")]
    with pytest.raises(ctl.InstallError, match="missing or circular"):
        ctl.install_prerequisites(steps)


def test_homes_and_features_do_not_mix(ctl):
    for user in range(80):
        home = Path(f"/home/test-{user}")
        for feature in ("wiki", "ghost", "media", "terminal", "iga", "wifi-active"):
            locate = getattr(ctl, feature.replace("-", "_") + "_home")
            expected = str(home / ".local/share/aiov2_ctl" / feature)
            assert locate(home) == locate(str(home)) == expected
