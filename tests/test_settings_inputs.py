"""A redirected settings path cannot hang startup or seed a new recovery copy."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

from ops_agent import preferences
from ops_gui import data


@pytest.mark.parametrize("backup", [False, True])
def test_redirected_settings_are_not_promoted(tmp_path, monkeypatch, backup):
    primary = tmp_path / "settings.json"
    recovery = Path(str(primary) + ".last-good")
    external = tmp_path / "other"
    external.write_text('{"theme":"light"}')
    monkeypatch.setattr(preferences, "PREFERENCES_PATH", str(primary))
    if backup:
        recovery.symlink_to(external)
        expected = {}
    else:
        primary.symlink_to(external)
        recovery.write_text('{"theme":"dark"}')
        expected = {"theme": "dark"}
    assert data.load_settings(primary) == expected
    assert preferences.load_preferences() == expected
    assert not preferences.update_preferences({"changed": True})
    assert external.read_text() == '{"theme":"light"}'
    assert (recovery if backup else primary).is_symlink()


@pytest.mark.parametrize("backup", [False, True])
def test_pipe_never_waits_for_a_writer(tmp_path, backup):
    primary = tmp_path / "settings.json"
    pipe = str(primary) + (".last-good" if backup else "")
    os.mkfifo(pipe)
    subprocess.run([sys.executable, "-B", "-c", """
import sys
from ops_agent import preferences as prefs
from ops_gui import data
prefs.PREFERENCES_PATH = sys.argv[1]
assert data.load_settings(sys.argv[1]) == {}
assert prefs.load_preferences() == {}
assert not prefs.update_preferences({"theme": "dark"})
if not sys.argv[2]:
    assert not prefs.save_preferences({"theme": "dark"})
""", str(primary), "backup" if backup else ""], timeout=10, check=True)
    assert Path(pipe).is_fifo()
