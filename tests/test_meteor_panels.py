import aiov2_ctl as ctl
from ops_gui import decoders_panel, satpass_panel


def test_missing_pipeline_offers_setup_on_both_pages(monkeypatch, tmp_path):
    spec = next(s for s in decoders_panel.DECODERS if s.key == "wxsat")
    marker = tmp_path / "Meteor-M.json"
    monkeypatch.setattr(ctl, "METEOR_PIPELINE", marker)
    monkeypatch.setattr(satpass_panel.shutil, "which", lambda name: "/usr/bin/" + name)
    decoders_panel.clear_tool_cache()
    try:
        assert satpass_panel._missing_meteor_tools() == ["satdump-data"]
        assert decoders_panel.decoder_status(spec) == (False, ["satdump-data"])
        marker.write_text('{"meteor_m2-x_lrpt": {"live":true}}')
        decoders_panel.clear_tool_cache()
        assert not satpass_panel._missing_meteor_tools()
        assert decoders_panel.decoder_status(spec) == (True, [])
    finally:
        decoders_panel.clear_tool_cache()
