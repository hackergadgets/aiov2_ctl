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


def test_deep_check_loads_filters_only_when_requested(monkeypatch, capsys):
    import importlib

    calls = []

    def broken(name):
        calls.append(name)
        raise OSError("incompatible module")

    monkeypatch.setattr(importlib, "import_module", broken)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(cd, "_find_tool", lambda name: True)
    monkeypatch.setattr(cd, "_acquire_dongle", lambda *args: pytest.fail("receiver claimed"))
    monkeypatch.setattr(cd.KINDS["rds"], "driver", lambda *args: pytest.fail("driver started"))
    args = ["--check-tools", "rds", "--json"]
    assert cd.main(args) == cd.EXIT_OK
    assert not calls
    quick = json.loads(capsys.readouterr().out)
    assert cd.main([*args, "--verify-imports"]) == cd.EXIT_MISSING_TOOL
    result = capsys.readouterr()
    quick[0]["missing"] = ["python3-numpy", "python3-scipy"]
    assert calls == ["numpy", "scipy.signal"]
    assert json.loads(result.out) == quick and not result.err
    assert cd.main(["--check-tools", "--verify-imports", "--verify-imports"]) == cd.EXIT_USAGE
    assert cd.main(["rds", "--verify-imports"]) == cd.EXIT_USAGE
    assert "--verify-imports" in cd.usage_text()


@pytest.mark.parametrize("missing", [("rtl_sdr",), ("python3-numpy",), ("rtl_sdr", "python3-numpy")])
def test_epirb_previews_only_the_missing_prerequisites(monkeypatch, capsys, missing):
    monkeypatch.setattr(cd.shutil, "which", lambda name: None if name in missing else "/fake/" + name)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None if "python3-" + name in missing else object())
    monkeypatch.setattr(cd, "_library_usable", lambda *_: True)
    monkeypatch.setattr(cd, "_acquire_dongle", lambda: pytest.fail("receiver claimed"))
    assert cd.main(["--check-tools", "epirb"]) == cd.EXIT_MISSING_TOOL
    text = capsys.readouterr().out
    for tool, feature in (("rtl_sdr", "sdr"), ("python3-numpy", "iqfiles")):
        assert (f"aiov2_ctl --features preview add {feature}" in text) == (tool in missing)
    assert cd.main(["--check-tools", "epirb", "--json"]) == cd.EXIT_MISSING_TOOL
    assert json.loads(capsys.readouterr().out) == [
        {"kind": "epirb", "tools": ["rtl_sdr", "python3-numpy"], "missing": list(missing)}]
    assert cd.main(["epirb", "--seconds", "1", "--json"]) == cd.EXIT_MISSING_TOOL
    result = capsys.readouterr()
    first = "iqfiles" if "python3-numpy" in missing else "sdr"
    assert not result.out and f"aiov2_ctl --features preview add {first}" in result.err
