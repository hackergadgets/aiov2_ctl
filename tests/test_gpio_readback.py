"""A successful process exit alone does not establish a GPIO level."""
import pytest

import aiov2_ctl as ctl


@pytest.mark.parametrize("text, expected", [
    ('"27"=active', (True, "gpiod")), ("27=inactive", (False, "gpiod")),
    ("1", (True, "gpiod")), ("0", (False, "gpiod")),
    ("27=0", (False, "gpiod")), ('"27"=1', (True, "gpiod")),
    ("27=active-low", (False, "unknown")), ("27=inactive?", (False, "unknown")),
    ("27=active\n27=inactive", (False, "unknown")),
    ("line 10", (False, "unknown")), ("11", (False, "unknown")),
    ('"28"=active', (False, "unknown")), ("27=inactive\n1", (False, "unknown")),
])
def test_readback_requires_one_complete_value_for_requested_line(monkeypatch, text, expected):
    driver = ctl.GpioController
    monkeypatch.setattr(driver, "gpio_backend", lambda: "gpiod")
    monkeypatch.setattr(driver, "gpiod_major", lambda: 2)
    monkeypatch.setattr(driver, "run", lambda cmd: text)
    assert driver.get_pin_state(27) == expected
