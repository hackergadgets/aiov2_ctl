"""Decoder tool lookups are remembered for a short TTL against the current PATH, and can be forgotten."""
import shutil

import pytest

from ops_gui import decoders_panel as dp


@pytest.fixture
def counted(monkeypatch):
    calls = []

    def which(name, *a, **k):
        calls.append(name)
        return "/usr/bin/" + name if name == "rtl_fm" else None

    monkeypatch.setattr(shutil, "which", which)
    monkeypatch.setenv("PATH", "/usr/bin")
    dp.clear_tool_cache()
    yield calls
    dp.clear_tool_cache()


def _all():
    return [dp.decoder_status(s) for s in dp.DECODERS + dp.EXTRAS]


def test_second_refresh_does_no_lookups(counted):
    first = _all()
    assert counted
    counted.clear()
    assert _all() == first
    assert counted == []


def test_each_tool_resolved_once_per_refresh(counted):
    _all()
    assert len(counted) == len(set(counted))


def test_ttl_expiry_looks_again(counted, monkeypatch):
    _all()
    counted.clear()
    monkeypatch.setattr(dp, "TOOL_TTL", 0.0)
    _all()
    assert "rtl_fm" in counted


def test_path_change_looks_again(counted, monkeypatch):
    _all()
    counted.clear()
    monkeypatch.setenv("PATH", "/usr/bin:/opt/sdr/bin")
    _all()
    assert "rtl_fm" in counted


def test_clear_after_install(counted, monkeypatch):
    spec = next(s for s in dp.DECODERS if s.tools == ("dumphfdl",))
    assert dp.decoder_status(spec) == (False, ["dumphfdl"])
    monkeypatch.setattr(shutil, "which", lambda n, *a, **k: "/usr/bin/" + n)
    assert dp.decoder_status(spec) == (False, ["dumphfdl"])          # still remembered
    dp.clear_tool_cache()
    assert dp.decoder_status(spec) == (True, [])


def test_tetra_default_decoder_cached(counted, monkeypatch):
    from ops_agent import tetra
    n = []
    monkeypatch.setattr(tetra, "default_decoder", lambda: n.append(1))
    spec = next(s for s in dp.DECODERS if s.key == "tetra")
    dp.decoder_status(spec)
    dp.decoder_status(spec)
    assert len(n) == 1


def test_status_text_unchanged(counted):
    spec = next(s for s in dp.DECODERS if s.tools == ("dumphfdl",))
    assert dp.status_text(*dp.decoder_status(spec)) == "Not installed: dumphfdl"
    spec = next(s for s in dp.DECODERS if s.key == "p25dmr")
    assert dp.status_text(*dp.decoder_status(spec)) == "Not installed: OP25"
    spec = next(s for s in dp.DECODERS if s.tools == ("rtl_fm",))
    assert dp.status_text(*dp.decoder_status(spec)) == "Ready"


def test_panel_rescan_clears_cache(counted):
    from PyQt6.QtWidgets import QApplication, QWidget
    QApplication.instance() or QApplication([])
    win = QWidget()
    scroll, activate, deactivate = dp.build_panel(win)
    counted.clear()
    activate()
    deactivate()
    assert counted == []
    scroll.rescan()
    assert "rtl_fm" in counted
