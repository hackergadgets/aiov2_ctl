"""The Net and Power labels must not treat a stopped keeper's files as a live link."""
import os
from types import SimpleNamespace

import pytest

from ops_agent import phone_link
from ops_gui import net_panel, power_tools


@pytest.fixture
def status_files(tmp_path, monkeypatch):
    paths = SimpleNamespace(state=tmp_path / "state", why=tmp_path / "why", off=tmp_path / "off")
    monkeypatch.setattr(phone_link, "Paths", lambda: paths)
    monkeypatch.setattr(power_tools, "time", SimpleNamespace(time=lambda: 10000))
    return paths


@pytest.mark.parametrize("state", ["linked", "connecting", "yielding", "paused"])
@pytest.mark.parametrize("age", [-60, 300])
def test_old_or_future_transient_state_is_unconfirmed(status_files, state, age):
    paths = status_files
    paths.state.write_text(state)
    paths.why.write_text("old reason")
    os.utime(paths.state, (10000 - age,) * 2)
    win = SimpleNamespace(settings={"tether_keeper": True})
    for label in (net_panel.tether_status(win), power_tools.tether_text(True, *power_tools.read_tether())):
        assert "unknown" in label and state not in label and "old reason" not in label
    paths.off.touch()
    assert "paused" in net_panel.tether_status(win)


def test_current_link_and_long_idle_backoff_remain_visible(status_files):
    paths = status_files
    win = SimpleNamespace(settings={"tether_keeper": True})
    paths.state.write_text("linked")
    os.utime(paths.state, (10000 - phone_link.KEEPALIVE,) * 2)
    assert net_panel.tether_status(win) == "iPhone tether: linked"
    paths.state.write_text("idle")
    paths.why.write_text("service stopped")
    os.utime(paths.state, (9000,) * 2)
    assert net_panel.tether_status(win) == "iPhone tether: idle. Service stopped"


def test_bad_state_file_does_not_repeat_an_old_reason(status_files):
    status_files.state.write_bytes(b"linked\xff")
    status_files.why.write_text("old reason")
    assert power_tools.read_tether() == ("unknown", "Keeper state unreadable.", False)
