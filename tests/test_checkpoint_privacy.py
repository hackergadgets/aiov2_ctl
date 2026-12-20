"""Only private, disposable files. Never run a survey."""
from unittest.mock import Mock

from ops_gui import survey


def test_cleanup_syncs_directory_after_unlink(tmp_path, monkeypatch):
    path = tmp_path / "private.json"
    path.write_text("{}")

    def after_unlink(directory):
        assert not path.exists()

    sync = Mock(side_effect=after_unlink)
    monkeypatch.setattr(survey, "sync_directory", sync)
    assert survey.WigleLog.clear_recovery(path=path)
    sync.assert_called_once_with(str(tmp_path))
    assert survey.WigleLog.clear_recovery(path=path)


def test_cleanup_does_not_claim_success_if_unlink_or_sync_fails(tmp_path, monkeypatch):
    path = tmp_path / "private.json"
    path.write_text("{}")
    assert survey.WigleLog.clear_recovery(path=tmp_path) is False
    monkeypatch.setattr(survey, "sync_directory", Mock(side_effect=OSError("sync failed")))
    assert survey.WigleLog.clear_recovery(path=path) is False
    assert not path.exists()


def test_cleanup_never_deletes_link_target(tmp_path):
    source = tmp_path / "unrelated"
    source.write_text("unchanged")
    link = tmp_path / "private.json"
    link.symlink_to(source)
    assert survey.WigleLog.clear_recovery(path=link)
    assert not link.is_symlink()
    assert source.read_text() == "unchanged"
