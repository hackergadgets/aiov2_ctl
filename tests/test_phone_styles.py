"""Check the served phone stylesheet without starting a web service."""
import re
from pathlib import Path

CSS = (Path(__file__).resolve().parents[1] / "ops_gui/web/phone.css").read_text(encoding="utf-8")


def property_value(selector, name):
    rules = re.findall(r"(?:^|})\s*" + re.escape(selector) + r"\s*{([^}]*)}", CSS, re.M)
    return re.findall(r"\b" + name + r":\s*([^;]+);", ";".join(rules))[-1]


def test_long_event_values_wrap_inside_the_phone_card():
    # An event is a text node in a span, and may have no word separators.
    assert property_value(".ev", "overflow-wrap") == "anywhere"


def luminance(colour):
    def linear(channel):
        value = channel / 255
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    rgb = bytes.fromhex(colour.removeprefix("#"))
    return sum(linear(channel) * weight for channel, weight in zip(rgb, (0.2126, 0.7152, 0.0722), strict=True))


def test_phone_instructions_have_normal_text_contrast():
    ink = luminance(property_value("small", "color"))
    paper = luminance(property_value("body", "background"))
    assert (ink + 0.05) / (paper + 0.05) >= 4.5
