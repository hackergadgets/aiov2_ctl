"""A feature whose packages do not fit is left out by itself, and a system with no rail tool is given one."""
from unittest import mock

import pytest

import aiov2_ctl as ctl
from aio_controller import gpio, install

NO_FIT = "E: Packages need to be removed but remove is disabled."


def state(**more):
    base = {"user": "kali", "home": "/home/kali", "app_source": "/srv/aio", "installed": {"git", "python3-pyqt6"}, "unavailable": set(), "present": set()}
    return dict(base, **more)


def fit(keys, st, answers):
    """fitting_plan with apt answering from {package: simulation text, or None when it refuses}."""
    def simulate(argv, run=None):
        for pkg, text in answers.items():
            if pkg in argv:
                if text is None:
                    raise install.InstallError(NO_FIT)
                return install.parse_sim_upgrade(text)
        return install.parse_sim_upgrade("")
    with mock.patch.object(install, "feature_simulation", simulate), \
            mock.patch.object(install, "install_readiness", lambda *a, **k: ([], [])), \
            mock.patch.object(install, "package_space", lambda rows, run, each: (each.extend([0] * len(rows)), ([], []))[1]):
        return install.fitting_plan(install.install_plan(keys, {}, st), st, keys)


def test_one_feature_that_does_not_fit_does_not_stop_the_rest():
    plan, preview, held = fit(["core", "app", "media"], state(), {"python3-pyqt6.qtmultimedia": None, "python3-gi": None})
    assert held == {"media": ""} and not preview["errors"]
    assert [s["id"] for s in plan if s["feature"] == "media"] == ["media.packages-do-not-fit"]
    assert any("fonts-spleen" in t["argv"] for t in preview["transactions"])
    note = next(s for s in plan if s["feature"] == "media")
    assert note["skips"] and "--only media" in note["detail"]


def test_a_removal_leaves_the_feature_out_and_names_what_would_go():
    plan, preview, held = fit(["core", "app", "media"], state(), {"python3-pyqt6.qtmultimedia": "Remv libshiboken6 [6.10]\n", "python3-gi": None})
    assert held == {"media": "libshiboken6"} and not preview["risk"]
    assert any("They would remove libshiboken6." in s["detail"] for s in plan)


def test_media_plays_through_gstreamer_where_qts_player_does_not_fit():
    for st in (state(), state(unavailable={install.QT_PLAYER})):
        plan, preview, held = fit(["core", "app", "media"], st, {install.QT_PLAYER: None})
        assert not held and not preview["errors"] and not preview["unavailable"]
        step = next(s for s in plan if s["id"] == "media.apt")
        assert set(install.NATIVE_PLAYER) < set(step["packages"]) and install.QT_PLAYER not in step["packages"]
        assert any(s["id"] == "media.on" for s in plan) and not any("missing" in s["id"] for s in plan)


def test_gstreamer_is_kept_once_it_is_the_player_and_nothing_counts_as_missing():
    here = set(install.NATIVE_PLAYER) | {"python3-mutagen", "python3-numpy"}
    st = state(installed=here, present={"media-on"})
    assert install.native_player_in_use(st) and install.feature_installed("media", st) == "yes"
    assert install.QT_PLAYER not in next(s for s in install.install_plan(["media"], {}, st) if s["id"] == "media.apt")["packages"]
    # GStreamer being here is not a choice, and Qt's player is used wherever it is installed.
    assert not install.native_player_in_use(state(installed=here))
    assert not install.native_player_in_use(state(installed=here | {install.QT_PLAYER}, present={"media-on"}))


def test_asked_for_alone_it_is_shown_as_it_stands():
    _, preview, held = fit(["media"], state(), {"python3-pyqt6.qtmultimedia": None, "python3-gi": None})
    assert not held and preview["errors"] == [NO_FIT]


def test_what_needs_a_feature_left_out_goes_with_it():
    held = install.held_back({"misfits": {"app": ""}}, ["core", "app", "wiki", "console"])
    assert "wiki" in held and "core" not in held and "console" not in held


def test_when_everything_fits_nothing_changes():
    keys = ["core", "app", "media"]
    plan, _, held = fit(keys, state(), {})
    assert not held and plan == install.install_plan(keys, {}, state())


def test_a_feature_left_out_is_not_a_failure():
    step = install.without_misfits(install.install_plan(["media"], {}, state()), {"media": ""})
    row = next(s for s in step if s["feature"] == "media")
    assert install.feature_results(["media"], [(row, "skipped", row["detail"])])[0][1] == "not installed"


@pytest.mark.parametrize("tools,model,needed", [
    ((), "Raspberry Pi Compute Module 5 Lite Rev 1.0\0", True), (("pinctrl",), "Raspberry Pi 5", False),
    (("gpioset",), "Raspberry Pi 5", False), ((), "QEMU", False)])
def test_the_rail_tool_is_only_for_a_board_without_one(tools, model, needed):
    assert install.rail_package_needed(lambda name: name if name in tools else None, model) is needed


def test_the_rail_tool_goes_in_with_core_and_cannot_stop_it():
    st = state(rail_package=True)
    assert any(s["id"] == "core.rail-tool" and s["packages"] == ("gpiod",) for s in install.install_plan(["core"], {}, st))
    plan, preview, held = fit(["core"], st, {"gpiod": None})
    assert not preview["errors"] and not held
    assert next(s for s in plan if s["id"] == "core.rail-tool")["kind"] == "note"
    assert not any(s["id"] == "core.rail-tool" for s in install.install_plan(["core"], {}, state()))


@pytest.mark.parametrize("out,chip", [
    ("gpiochip0 [gpio-brcmstb@107d508500] (32 lines)\ngpiochip4 [pinctrl-rp1] (54 lines)", "gpiochip4"),
    ("gpiochip0 [pinctrl-rp1] (54 lines)\ngpiochip10 [gpio-brcmstb] (32 lines)", "gpiochip0"),
    ("gpiochip0 [pinctrl-bcm2711] (58 lines)", "gpiochip0"), ("", "gpiochip0")])
def test_the_rails_chip_is_found_by_name(monkeypatch, out, chip):
    monkeypatch.setattr(gpio, "_found_chip", [])
    assert gpio.GpioController.gpiod_chip(lambda argv: out) == chip


PYTHON_MOVES = "Inst python3-minimal [3.13.9-3+b1] (3.14.8-1 Kali:rolling [arm64])\nInst python3 [3.13.9-3+b1] (3.14.8-1 Kali:rolling [arm64])\n"


def test_a_feature_that_would_swap_the_systems_python_is_left_out():
    plan, preview, held = fit(["core", "app", "library"], state(), {"python3-libzim": PYTHON_MOVES})
    assert held == {"library": "Python 3.13 with 3.14"} and not preview["risk"] and not preview["errors"]
    assert any("They would replace Python 3.13 with 3.14." in s["detail"] for s in plan)


def test_an_ordinary_python_update_still_asks_and_leaves_nothing_out():
    moves = PYTHON_MOVES.replace("3.14.8-1", "3.13.9-4")
    _, preview, held = fit(["core", "app", "library"], state(), {"python3-libzim": moves})
    assert not held and preview["risk"]
