"""Use only disposable files for controller recovery checks."""
import pytest

import aiov2_ctl as ctl


@pytest.fixture
def config(monkeypatch, tmp_path):
    path = tmp_path / "config.json"
    monkeypatch.setattr(ctl, "CONFIG_PATH", str(path))
    monkeypatch.setattr(ctl, "USER_CONFIG_PATH", str(tmp_path / "user.json"))
    return path


@pytest.mark.parametrize("raw", [
    b'{"rails_on_boot":{"GPS":false,"GPS":true}}',
    b'{"mesh_on_boot":false,"mesh_on_boot":true}',
    b'{"calibration":NaN}', b'{"calibration":-Infinity}', b'{"calibration":1e999}',
])
def test_ambiguous_config_never_becomes_a_recovery_copy(config, raw):
    assert ctl.save_config({"theme": "old"})
    config.write_bytes(raw)
    with pytest.raises(ValueError):
        ctl._read_system_boot_config()
    assert ctl.save_config({"theme": "new"})
    assert config.with_suffix(".json.corrupt").read_bytes() == raw
    backup = config.with_suffix(".json.prev")
    assert ctl.read_config_object(backup) == {"theme": "old"}
    backup.write_bytes(raw)
    assert not ctl.restore_previous(str(config))
    assert ctl.load_system_config() == {"theme": "new"}


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), {1: "a", "1": "b"}, object()])
def test_invalid_save_leaves_both_versions_intact(config, invalid):
    assert ctl.save_config({"theme": "old"})
    assert ctl.save_config({"theme": "current"})
    assert not ctl.save_config({"extension": invalid})
    assert ctl.load_system_config() == {"theme": "current"}
    assert ctl.restore_previous(str(config))
    assert ctl.load_system_config() == {"theme": "old"}
