"""No downloads or package changes. Exercise the common decoder preview."""
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent import hfdl_setup as setup


@pytest.fixture
def preview(monkeypatch):
    def review(**updates):
        report = dict(version=1, token="a"*64, notes=[], errors=[], transactions=[], unavailable=[])
        report.update(updates)
        result = SimpleNamespace(stdout=json.dumps(report), returncode=0)
        monkeypatch.setattr(setup.subprocess, "run", Mock(return_value=result))
        return setup.review_packages("hfdl-build", "HFDL")
    return review


@pytest.mark.parametrize("bad", [
    {"transactions": None}, {"transactions": {}}, {"notes": "missing"},
    {"errors": None}, {"version": True}, {"unavailable": "bad"},
    {"notes": [23]}, {"errors": [None]}, {"transactions": [None], "root": "sudo"},
    {"transactions": [{}], "root": "sudo"},
])
def test_invalid_preview_is_not_an_empty_or_approvable_plan(preview, bad):
    with pytest.raises(RuntimeError, match="controller"):
        preview(**bad)


def test_missing_package_cannot_be_reported_as_ready(preview):
    with pytest.raises(RuntimeError, match="libliquid-dev"):
        preview(unavailable=["libliquid-dev"])


def test_preview_errors_are_not_buried_under_package_lists(preview):
    with pytest.raises(RuntimeError, match="^Free more space") as caught:
        preview(errors=["Free more space"], notes=["Package details"]*200)
    assert len(str(caught.value)) < 300


def test_timeout_gives_retry_advice(monkeypatch):
    monkeypatch.setattr(setup.subprocess, "run", Mock(side_effect=subprocess.TimeoutExpired("test", 180)))
    with pytest.raises(RuntimeError, match="timed out.*try again"):
        setup.review_packages("hfdl-build", "HFDL")


def test_empty_notes_cannot_hide_package_change(preview):
    change = {"argv": ["apt-get", "install", "sox"], "changes": {"install": [{"name": "sox"}]}}
    with pytest.raises(RuntimeError, match="controller"):
        preview(notes=["  "], transactions=[change], root="sudo")


def test_missing_controller_gives_recovery_advice(monkeypatch):
    monkeypatch.setattr(setup.subprocess, "run", Mock(side_effect=FileNotFoundError()))
    with pytest.raises(RuntimeError, match="installed controller"):
        setup.review_packages("hfdl-build", "HFDL")
