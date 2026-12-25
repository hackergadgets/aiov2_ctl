"""Boot rail results exercised without touching GPIO or services."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, call, patch

import pytest

import aiov2_ctl as ctl


class BootRailResultTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.config = Path(directory) / "config.json"
        self.enterContext(patch.object(ctl, "CONFIG_PATH", self.config))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.hardware = self.enterContext(patch.object(ctl, "GpioController"))
        self.hardware.set_gpio.return_value = 0
        self.hardware.get_pin_state.return_value = (False, "pinctrl")

    def test_missing_config_keeps_default_order_and_logs_each_readback(self):
        self.assertEqual(ctl.apply_rails_on_boot(), 0)
        self.assertEqual(self.hardware.set_gpio.call_args_list,
                         [call(pin, False) for pin in ctl.GPIO_MAP.values()])
        self.hardware.sync_lora_service.assert_not_called()
        self.assertIn("requested off, write exit 0, readback off", self.output.getvalue())
        self.assertIn("AIO boot rails: succeeded", self.output.getvalue())

    def test_lora_on_at_boot_only_writes_and_reads_pins(self):
        self.config.write_text(json.dumps({"rails_on_boot": {"LORA": True}}))
        self.hardware.get_pin_state.side_effect = [
            (name == "LORA", "pinctrl") for name in ctl.GPIO_MAP
        ]
        self.assertEqual(ctl.apply_rails_on_boot(), 0)
        self.assertEqual(self.hardware.mock_calls, [
            action for name, pin in ctl.GPIO_MAP.items()
            for action in (call.set_gpio(pin, name == "LORA"), call.get_pin_state(pin))
        ])

    def test_malformed_configs_refuse_all_writes(self):
        for value in ("{", "[]", '{"rails_on_boot":null}', '{"rails_on_boot":{"GPS":"false"}}',
                      '{"rails_on_boot":{"invalid":true}}'):
            with self.subTest(value=value):
                self.config.write_text(value)
                self.assertEqual(ctl.apply_rails_on_boot(), 1)
        self.hardware.set_gpio.assert_not_called()
        self.hardware.get_pin_state.assert_not_called()

    def test_failed_write_and_unconfirmed_readbacks_are_reported_without_retry(self):
        self.config.write_text(json.dumps({"rails_on_boot": {"GPS": True}}))
        names = list(ctl.GPIO_MAP)
        self.hardware.set_gpio.side_effect = [5 if name == "GPS" else 0 for name in names]
        self.hardware.get_pin_state.side_effect = [
            (False, "boot_default") if name == "SDR" else (False, "pinctrl") for name in names
        ]
        self.assertEqual(ctl.apply_rails_on_boot(), 1)
        self.assertEqual(self.hardware.set_gpio.call_count, len(names))
        self.hardware.sync_lora_service.assert_not_called()
        output = self.output.getvalue()
        self.assertIn("requested on, write exit 5, readback off", output)
        self.assertIn("write exit 0, readback unknown", output)
        self.assertIn("AIO boot rails: failed:", output)

    def test_doctor_reports_incomplete_failed_and_missing_results(self):
        for line, level in (("AIO boot rails: started", "warn"),
                            ("AIO boot rails: failed: GPS", "warn"),
                            ("AIO boot rails: succeeded: 5 rails confirmed", "ok"),
                            (None, "info")):
            with self.subTest(line=line), patch.object(ctl, "_doctor_cmd", return_value=line) as cmd:
                self.assertEqual(ctl.boot_rail_journal_check()[0], level)
                self.assertIn(ctl.RAILS_BOOT_SERVICE, cmd.call_args.args[0])
                self.assertIn("--boot", cmd.call_args.args[0])

    def test_gpiod_readback_confirms_rails_without_service_actions(self):
        self.hardware.get_pin_state.return_value = (False, "gpiod")
        self.assertEqual(ctl.apply_rails_on_boot(), 0)
        self.hardware.sync_lora_service.assert_not_called()

    def test_boot_unit_orders_radios_after_pin_setup(self):
        self.assertIn("Before=readsb.service", ctl.RAILS_BOOT_SERVICE_UNIT)
        self.assertIn("After=systemd-udevd.service", ctl.RAILS_BOOT_SERVICE_UNIT)

def test_boot_unit_orders_rails_before_mesh_with_bounded_coldplug_wait():
    unit = ctl.RAILS_BOOT_SERVICE_UNIT.splitlines()
    assert "After=local-fs.target systemd-udev-trigger.service" in unit
    assert "Wants=local-fs.target systemd-udev-trigger.service" in unit
    assert "Before=meshtasticd.service" in unit
    assert "ExecStartPre=-/usr/bin/udevadm settle --timeout=10" in unit
    assert not any(line.startswith(("Wants=", "Requires=")) and "meshtasticd" in line for line in unit)


def test_manual_lora_switch_still_manages_the_service():
    with patch.object(ctl.GpioController, "set_gpio", return_value=0) as gpio, \
            patch.object(ctl.GpioController, "sync_lora_service") as sync:
        ctl.GpioController.set_feature("LORA", True)
        ctl.GpioController.set_feature("LORA", False)
    assert gpio.call_args_list == [call(ctl.GPIO_MAP["LORA"], True), call(ctl.GPIO_MAP["LORA"], False)]
    assert sync.call_args_list == [call(True), call(False)]


@pytest.mark.parametrize("lora_on", [True, False])
def test_boot_cli_only_uses_gpio_commands_with_gpiod(tmp_path, monkeypatch, lora_on):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"rails_on_boot": {"LORA": lora_on}, "mesh_on_boot": True}))
    monkeypatch.setattr(ctl, "CONFIG_PATH", config)
    monkeypatch.setattr(ctl.sys, "argv", ["aiov2_ctl", "--apply-boot-rails"])
    monkeypatch.setattr(ctl.GpioController, "gpio_backend", lambda: "gpiod")
    monkeypatch.setattr(ctl.GpioController, "gpiod_major", lambda: 2)
    monkeypatch.setattr(ctl.GpioController, "gpiod_chip", lambda: "gpiochip0")
    monkeypatch.setattr(ctl, "mark_rails_changed", lambda: None)

    expected = []
    pipe = ctl.subprocess.PIPE
    readings = []
    for name, pin in ctl.GPIO_MAP.items():
        on = name == "LORA" and lora_on
        expected.append(call.run(["gpioset", "-t0", "-c", ctl.GPIOD_CHIP, f"{pin}={int(on)}"], check=False, timeout=5))
        expected.append(call.run(["gpioget", "--as-is", "-c", ctl.GPIOD_CHIP, str(pin)],
                                 text=True, stdout=pipe, check=True, timeout=5))
        readings.append(f"{pin}=active" if on else f"{pin}=inactive")

    with patch.object(ctl, "subprocess") as commands, patch.object(ctl.time, "sleep") as sleep:
        commands.PIPE = pipe
        commands.run.side_effect = [response for value in readings for response in (Mock(returncode=0), Mock(stdout=value))]
        with pytest.raises(SystemExit) as result:
            ctl.main()
    assert result.value.code == 0
    assert commands.mock_calls == expected
    sleep.assert_not_called()


@pytest.mark.parametrize("enabled", [False, True])
def test_failed_manual_lora_write_leaves_service_alone(enabled):
    with patch.object(ctl.GpioController, "set_gpio", return_value=1), \
            patch.object(ctl.GpioController, "sync_lora_service") as sync:
        assert ctl.GpioController.set_feature("LORA", enabled) == 1
    sync.assert_not_called()
