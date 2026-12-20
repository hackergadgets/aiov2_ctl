"""Do not lose an unreadable primary when a later GUI action saves settings."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from ops_gui import data


@pytest.mark.parametrize("damaged", [
    b'{"theme":',
    b'{"theme":"light","theme":"dark"}',
    b'{"theme":null,"custom":2}',
    b'{"custom":"\xff"}',
    b'{"custom":1e400}',
])
def test_save_without_prior_read_retains_original_bytes(tmp_path, damaged):
    path = tmp_path / "settings.json"
    path.write_bytes(damaged)
    assert data.save_settings({"theme": "light"}, path)
    assert Path(str(path) + ".corrupt").read_bytes() == damaged
    assert json.loads(path.read_bytes()) == {"theme": "light"}
    assert data.save_settings({"theme": "dark"}, path)
    assert Path(str(path) + ".corrupt").read_bytes() == damaged


def test_cannot_discard_unrecoverable_settings_when_storage_fails(tmp_path):
    path = tmp_path / "settings.json"
    assert data.save_settings({"theme": "dark"}, path)
    good = Path(str(path) + ".last-good")
    backup = good.read_bytes()
    path.write_bytes(b'{"unfinished":')
    with patch.object(data, "atomic_write_bytes", side_effect=OSError("no space")):
        assert data.load_settings(path) == {"theme": "dark"}
        assert not data.save_settings({"theme": "light"}, path)
    assert path.read_bytes() == b'{"unfinished":'
    assert good.read_bytes() == backup
