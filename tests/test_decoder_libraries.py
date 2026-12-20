"""Headless dependency checks must work even without the scientific libraries."""
import importlib.util
import json

import pytest

from ops_agent import cli_decode as cd


@pytest.mark.parametrize("module,kinds", [
    ("numpy", {"rds", "vor", "fox-hunt", "navtex", "tetra", "same", "epirb", "morse", "dmr"}),
    ("scipy", {"navtex", "rds", "morse"}),
])
def test_no_capture_if_library_missing(module, kinds, monkeypatch, capsys):
    monkeypatch.setattr(cd, "_find_tool", lambda name: True)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None if name == module else object())
    for item in cd.KINDS.values():
        monkeypatch.setattr(item, "driver", lambda *args: pytest.fail("receiver started"))
    assert cd.main(["--check-tools", "--json"]) == cd.EXIT_MISSING_TOOL
    rows = json.loads(capsys.readouterr().out)
    assert {r["kind"] for r in rows if r["missing"]} == kinds
    for kind in kinds:
        row = next(r for r in rows if r["kind"] == kind)
        assert row["missing"] == ["python3-" + module]
        assert row["missing"][0] in row["tools"]
        assert cd.main([kind, "--json"]) == cd.EXIT_MISSING_TOOL
        result = capsys.readouterr()
        assert not result.out and "python3-" + module in result.err


def test_broken_spec_reports_missing(monkeypatch, capsys):
    def broken(name):
        raise ValueError("missing __spec__")
    monkeypatch.setattr(importlib.util, "find_spec", broken)
    monkeypatch.setattr(cd, "_find_tool", lambda name: True)
    assert cd.main(["--check-tools", "rds"]) == cd.EXIT_MISSING_TOOL
    assert "python3-numpy, python3-scipy" in capsys.readouterr().out


@pytest.mark.parametrize("kind,module,problem", [
    ("same", "numpy", ValueError("ABI mismatch")),
    ("morse", "scipy.signal", OSError("missing shared library")),
    ("navtex", "scipy.signal", ImportError("incomplete scipy")),
    ("rds", "scipy.signal", None),
])
def test_broken_library_rejected_before_receiver(kind, module, problem, monkeypatch, capsys):
    import importlib
    from types import SimpleNamespace

    def load(name):
        if name == module:
            if problem:
                raise problem
            return SimpleNamespace(lfilter=lambda: None, firwin=lambda: None)
        return SimpleNamespace(asarray=lambda: None)

    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(importlib, "import_module", load)
    monkeypatch.setattr(cd.KINDS[kind], "driver", lambda *args: pytest.fail("driver started"))
    assert cd.main([kind, "--json"]) == cd.EXIT_MISSING_TOOL
    output = capsys.readouterr()
    assert not output.out and "python3-" + module.split(".")[0] in output.err
