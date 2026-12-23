"""The battery size and the gauge calibration (#545). Every file here is a temporary one."""
from types import SimpleNamespace

import pytest

import aiov2_ctl as a

BASE = b"# mine \x85\r\n[pi5]\r\ndtoverlay=clockworkpi-uconsole-cm5\r\ndtparam=ant2\r\n"
LINE = b"dtoverlay=clockworkpi-custom-battery,charge_full_design_uah=7000000,energy_full_design_uwh=25200000"


@pytest.fixture
def boot(tmp_path):
    path = tmp_path / "boot/config.txt"
    (path.parent / "overlays").mkdir(parents=True)
    path.write_bytes(BASE)
    overlay(path).write_bytes(b"..charge_full_design_uah..energy_full_design_uwh..")
    return path


def overlay(boot):
    return boot.parent / "overlays/clockworkpi-custom-battery.dtbo"


@pytest.fixture
def kit(tmp_path):
    supplies = tmp_path / "kit/sys/class/power_supply"
    battery, charger = supplies / "axp20x-battery", supplies / "axp22x-ac"
    battery.mkdir(parents=True)
    charger.mkdir()
    for name, value in {"type": "Battery", "present": 1, "voltage_now": 4180000, "current_now": 50000,
                        "status": "Full", "energy_full_design": 24790000, "calibrate": 0}.items():
        (battery / name).write_text(f"{value}\n")
    (charger / "type").write_text("Mains\n")
    (charger / "online").write_text("1\n")
    thermal = tmp_path / "kit/sys/class/thermal/thermal_zone0"
    thermal.mkdir(parents=True)
    (thermal / "temp").write_text("50000\n")
    return SimpleNamespace(root=tmp_path / "kit", battery=battery, charger=charger, heat=thermal / "temp")


@pytest.fixture
def as_root(monkeypatch):
    monkeypatch.setattr(a.os, "geteuid", lambda: 0)


def test_the_sums_match_the_worked_examples():
    # PeterCxy's 9040 mAh pack at 3.6 V, and the charges Wander_Menezes lists for his cells
    assert round(9_040_000 * a.CELL_VOLTS) == 32_544_000
    assert a.battery_size(3500, 2) == (7_000_000, 25_200_000)
    assert a.battery_size(3000, 2)[0] == 6_000_000 and a.battery_size(4000, 2)[0] == 8_000_000
    assert a.battery_size_line(a.battery_size(3500, 2)).encode() == LINE


@pytest.mark.parametrize("args", [["999", "x2"], ["4001", "x2"], ["9900", "x2"], ["3500", "x0"], ["3500", "x5"],
                                  ["0", "x2"]])
def test_sizes_out_of_range_are_refused(boot, kit, as_root, capsys, args):
    assert a.battery_size_command([*args, "--yes"], kit.root, boot) == 2
    assert boot.read_bytes() == BASE and "Refused" in capsys.readouterr().out


@pytest.mark.parametrize("args", [["3500"], ["-3500", "x2"], ["3500", "x2", "extra"], ["big"], ["3500.5", "x2"]])
def test_anything_unclear_is_refused(boot, kit, as_root, args):
    assert a.battery_size_command([*args, "--yes"], kit.root, boot) == 2 and boot.read_bytes() == BASE


def test_on_and_off_again_puts_the_file_back_byte_for_byte(boot):
    size = a.battery_size(3500, 2)
    assert a.set_battery_size(size, boot)
    text = boot.read_bytes()
    assert text.startswith(BASE) and b"[all]\r\n" + LINE + b"\r\ndtoverlay=\r\n" in text
    backup, = boot.parent.glob("config.txt.aio-battery-backup-*")
    assert backup.read_bytes() == BASE
    assert a.set_battery_size(a.battery_size(3000, 2), boot) and boot.read_bytes().count(b"custom-battery,") == 1
    assert a.set_battery_size(None, boot) and boot.read_bytes() == BASE


def test_only_the_two_size_settings_are_ever_written():
    added = a.battery_size_text(BASE.decode("latin-1"), a.battery_size(3500, 2))[len(BASE):]
    assert not any(word in added for word in ("volt", "current", "charge_v", "microamp"))


def test_it_lives_beside_the_fan_block_in_either_order():
    base, size = BASE.decode("latin-1"), a.battery_size(3500, 2)
    fan_last = a.fan_config_text(a.battery_size_text(base, size), "cool")
    fan_first = a.battery_size_text(a.fan_config_text(base, "cool"), size)
    for text in (fan_last, fan_first):
        assert a.fan_curve_name(text) == "cool" and LINE.decode() in text
        assert a.fan_curve_name(a.battery_size_text(text, None)) == "cool"
    assert a.battery_size_text(fan_last, None) == a.fan_config_text(base, "cool")


def test_settings_added_below_keep_the_resets_they_rely_on():
    text = a.battery_size_text(BASE.decode("latin-1"), a.battery_size(3500, 2)) + "dtparam=i2c_arm=on\r\n"
    assert a.battery_size_text(text, None).endswith("[all]\r\ndtoverlay=\r\ndtparam=i2c_arm=on\r\n")


def test_a_line_added_by_hand_is_left_alone(boot, kit, as_root, capsys):
    mine = BASE + b"dtoverlay=clockworkpi-custom-battery\r\ndtparam=charge_full_design_uah=6000000\r\n"
    boot.write_bytes(mine)
    for want in (["3500", "x2"], ["normal"]):
        assert a.battery_size_command([*want, "--yes"], kit.root, boot) == 1
    assert boot.read_bytes() == mine and "by hand" in capsys.readouterr().out
    assert not a.set_battery_size(a.battery_size(3500, 2), boot) and boot.read_bytes() == mine


@pytest.mark.parametrize("text", [a.BATTERY_BEGIN + "\n", a.BATTERY_END + "\n",
                                  a.BATTERY_BEGIN + "\n[all]\ndtparam=audio=on\ndtoverlay=\n" + a.BATTERY_END + "\n"])
def test_damaged_markers_are_refused(boot, kit, text):
    boot.write_text(text)
    assert not a.set_battery_size(None, boot) and boot.read_text() == text
    assert a.battery_size_command([], kit.root, boot) == 1


def test_a_missing_or_different_overlay_writes_nothing(boot, kit, as_root, capsys):
    overlay(boot).write_bytes(b"something else")
    assert a.battery_size_command(["3500", "x2", "--yes"], kit.root, boot) == 1
    overlay(boot).unlink()
    assert a.battery_size_command(["3500", "x2", "--yes"], kit.root, boot) == 1
    assert a.battery_size_command(["status"], kit.root, boot) == 0
    assert "has no" in capsys.readouterr().out
    assert boot.read_bytes() == BASE and not list(boot.parent.glob("*backup*"))


def test_it_needs_the_uconsole_overlay_above(boot, kit, as_root, capsys):
    boot.write_bytes(b"#dtoverlay=clockworkpi-uconsole-cm5\n")
    assert a.battery_size_command(["3500", "x2", "--yes"], kit.root, boot) == 1
    assert boot.read_bytes().count(b"\n") == 1 and "no clockworkpi-uconsole" in capsys.readouterr().out


def test_the_command_only_writes_with_yes_and_root(boot, kit, capsys, monkeypatch):
    monkeypatch.setattr(a.os, "geteuid", lambda: 1000)
    assert a.battery_size_command(["3500", "x2"], kit.root, boot) == 0
    said = capsys.readouterr().out
    assert LINE.decode() in said and "Nothing has been changed" in said and "sudo aiov2_ctl --battery-size 3500 x2" in said
    assert a.battery_size_command(["3500", "x2", "--yes"], kit.root, boot) == 1 and boot.read_bytes() == BASE
    monkeypatch.setattr(a.os, "geteuid", lambda: 0)
    assert a.battery_size_command(["3500mAh", "x2", "--yes"], kit.root, boot) == 0 and LINE in boot.read_bytes()
    assert "Restart" in capsys.readouterr().out
    a.battery_size_command([], kit.root, boot)
    assert "24.79 Wh, until you restart" in capsys.readouterr().out
    (kit.battery / "energy_full_design").write_text("25200000\n")
    a.battery_size_command([], kit.root, boot)
    assert "until you restart" not in capsys.readouterr().out
    assert a.battery_size_command(["normal", "--yes"], kit.root, boot) == 0 and boot.read_bytes() == BASE


@pytest.mark.parametrize("value,words", [(None, "no calibrate control"), (0, "off"), (32, "waiting"), (48, "running")])
def test_the_calibrate_states(value, words):
    assert words in a.calibrate_words(value)


def test_calibration_starts_only_on_a_yes_and_can_be_stopped(kit, as_root):
    control = kit.battery / "calibrate"
    assert a.battery_calibrate_command(["start"], kit.root) == 0 and control.read_text() == "0\n"
    # a plain file keeps what is written, where the kernel answers 48: any other answer is a failure
    assert a.battery_calibrate_command(["start", "--yes"], kit.root) == 1 and control.read_text() == "1\n"
    control.write_text("48\n")
    assert a.battery_calibrate_command(["start", "--yes"], kit.root) == 0 and control.read_text() == "48\n"
    assert a.battery_calibrate_command(["stop"], kit.root) == 0 and control.read_text() == "0\n"


@pytest.mark.parametrize("change", [{"voltage_now": 3900000}, {"current_now": 900000, "status": "Charging"},
                                    {"online": 0}])
def test_calibration_wants_a_full_battery_first(kit, as_root, capsys, change):
    for name, value in change.items():
        ((kit.charger if name == "online" else kit.battery) / name).write_text(f"{value}\n")
    assert a.battery_calibrate_command(["start", "--yes"], kit.root) == 1
    assert (kit.battery / "calibrate").read_text() == "0\n" and "Nothing has been changed" in capsys.readouterr().out


def test_a_kernel_without_the_control_is_refused(kit, as_root, capsys):
    (kit.battery / "calibrate").unlink()
    assert a.battery_calibrate_command([], kit.root) == 0
    assert a.battery_calibrate_command(["start", "--yes"], kit.root) == 1
    assert not (kit.battery / "calibrate").exists() and "no calibrate control" in capsys.readouterr().out


def test_calibration_needs_root(kit, monkeypatch):
    monkeypatch.setattr(a.os, "geteuid", lambda: 1000)
    assert a.battery_calibrate_command(["start", "--yes"], kit.root) == 1
    assert (kit.battery / "calibrate").read_text() == "0\n"


def test_the_load_wants_calibration_on_battery_and_a_yes(kit):
    ran = []
    def load(*_args):
        ran.append(1)
        return 0
    go = lambda *args: a.battery_calibrate_command(["load", *args], kit.root, load)      # noqa: E731
    assert go("--yes") == 1
    (kit.battery / "calibrate").write_text("48\n")
    assert go("--yes") == 1
    (kit.charger / "online").write_text("0\n")
    assert go() == 0 and not ran
    assert go("--yes") == 0 and ran


@pytest.mark.parametrize("ending", ["charger", "ctrl-c", "error"])
def test_the_load_rests_when_hot_and_always_leaves_nothing_running(kit, ending):
    (kit.charger / "online").write_text("0\n")
    live, seen = set(), []

    class Worker:
        def __init__(self, *_a, **_k):
            live.add(self)

        def kill(self):
            live.discard(self)

        def wait(self):
            pass

    def sleep(_seconds):
        seen.append(len(live))
        kit.heat.write_text({1: "81000", 2: "75000", 3: "69000"}.get(len(seen), "50000") + "\n")
        if len(seen) == 5:
            if ending == "ctrl-c":
                raise KeyboardInterrupt
            if ending == "error":
                raise OSError("gone")
            (kit.charger / "online").write_text("1\n")

    before = a.signal.getsignal(a.signal.SIGTERM)
    if ending == "error":
        with pytest.raises(OSError):
            a.calibrate_load(kit.root, Worker, sleep)
    else:
        assert a.calibrate_load(kit.root, Worker, sleep) == 0
    assert seen[0] and seen[1:3] == [0, 0] and seen[3] and not live
    assert a.signal.getsignal(a.signal.SIGTERM) is before


def test_a_real_worker_ends_when_its_parent_is_not_there():
    assert a.subprocess.run([a.sys.executable, "-c", a.CALIBRATE_LOAD, "1"], timeout=20).returncode == 0


def test_uninstalling_takes_the_line_out(monkeypatch):
    done = []
    for name in ("sync_firmware_gpio_config", "set_fan_curve", "set_battery_size"):
        monkeypatch.setattr(a, name, lambda *args, _n=name, **_k: done.append((_n, args)) or True)
    assert a._un_firmware_gpio({}, {}) == ("done", "") and ("set_battery_size", (None,)) in done


def test_the_settings_card_asks_with_the_exact_line():
    from PyQt6.QtWidgets import QApplication, QLabel, QPushButton, QSpinBox, QVBoxLayout, QWidget

    from ops_gui import settings_sections as ss
    _app = QApplication.instance() or QApplication([])
    holder, texts, made, ran, asked, answers = QWidget(), {}, {}, [], [], [False, True, True, True]
    layout = QVBoxLayout(holder)

    def button(text):
        made[text] = QPushButton(text)
        return made[text]

    def ask(question):
        asked.append(question)
        return answers.pop(0)

    ss.build_battery_size(SimpleNamespace(ask=ask), texts, layout, lambda lay, _n, _h, w: lay.addWidget(w),
                          lambda text="", *_: QLabel(text), button, lambda key, args, *_a, **_k: ran.append((key, args)))
    mah, count = holder.findChildren(QSpinBox)
    assert (mah.minimum(), mah.maximum()) == a.CELL_MAH and (count.minimum(), count.maximum()) == a.CELL_COUNT
    made["Add line"].click()
    assert LINE.decode() in asked[0] and not ran
    for name in ("Add line", "Take out", "Start", "Stop"):
        made[name].click()
    ctl = SimpleNamespace(elevation=lambda ok, _p: "sudo" if ok else "pkexec", INSTALLED_PATH="/usr/local/bin/aiov2_ctl",
                          _run_text=lambda *_a, **_k: (0, ""))
    assert ss.battery_root_args(ctl, "--battery-size", "normal") == ["sudo", "-n", "aiov2_ctl", "--battery-size", "normal"]
    ctl._run_text = lambda *_a, **_k: (1, "")
    assert ss.battery_root_args(ctl, "--battery-size", "normal")[:2] == ["pkexec", "/usr/local/bin/aiov2_ctl"]
    assert [key for key, _ in ran] == ["battery_size"] * 2 + ["battery_calibrate"] * 2
    assert "too old" in ss.battery_shown("Use --help") and "password" in ss.battery_shown("sudo: a password is required")
    assert ss.battery_calibrate_shown("Gauge calibration: off.\n\nsteps") == "Gauge calibration: off."
