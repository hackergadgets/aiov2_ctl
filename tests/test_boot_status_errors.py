"""Boot reports must agree with the boot service without touching a rail."""
import pytest

import aiov2_ctl as ctl


@pytest.fixture
def config(tmp_path, monkeypatch):
    path = tmp_path / "controller.json"
    monkeypatch.setattr(ctl, "CONFIG_PATH", str(path))
    monkeypatch.setattr(ctl, "BOARD_PROFILE", "v2")
    monkeypatch.setattr(ctl, "apply_configured_resistance", lambda: None)
    monkeypatch.setattr(ctl, "unfinished_notice_for", lambda *a: None)
    return path


@pytest.mark.parametrize("args", [["--boot-rail", "GPS", "status"], ["--boot-rails-status"]])
@pytest.mark.parametrize("document", ['{"rails_on_boot":{"GPS":"yes"}}', '{"rails_on_boot":{', '[]',
                                      '{"rails_on_boot":{"unknown":true}}', None])
def test_unverified_boot_state_is_not_off(config, args, document, capsys):
    if document is None:
        config.mkdir()
    else:
        config.write_text(document)
    with pytest.raises(SystemExit) as result:
        ctl.main(args)
    assert result.value.code == 1
    output = capsys.readouterr()
    assert "Cannot verify boot rails" in output.err
    assert "ON" not in output.out and "OFF" not in output.out


def test_default_and_valid_boot_state(config, capsys):
    args = ["--boot-rail", "GPS", "status"]
    ctl.main(args)
    assert "GPS boot state: OFF" in capsys.readouterr().out
    config.write_text('{"rails_on_boot":{"GPS":true}}')
    ctl.main(args)
    assert "GPS boot state: ON" in capsys.readouterr().out
    ctl.main(["--boot-rails-status"])
    assert "GPS  : ON" in capsys.readouterr().out


def test_tray_recovers_from_invalid_config_without_triggering_writes(config):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    menu = widgets.QMenu()
    action = menu.addAction("GPS")
    writes = []
    action.triggered.connect(writes.append)
    try:
        for document, valid, checked in (
            ('{"rails_on_boot":{"GPS":true}}', True, True),
            ('{"rails_on_boot":{"GPS":"false"}}', False, False),
            ('{"rails_on_boot":{"GPS":false}}', True, False),
        ):
            config.write_text(document)
            ctl.refresh_boot_menu(menu, {"GPS": action})
            assert ("unknown" in menu.title()) is not valid
            assert action.isEnabled() is valid
            assert action.isCheckable() is valid
            assert action.isChecked() is checked
            assert not writes
    finally:
        menu.close()
        menu.deleteLater()
        app.processEvents()
