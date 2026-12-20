import pytest

import aiov2_ctl as ctl
from aio_controller import install


@pytest.mark.parametrize("mod", [ctl, install])
def test_distro_pipeline_repair(mod, monkeypatch, tmp_path):
    marker = tmp_path / "Meteor-M.json"
    monkeypatch.setattr(mod, "METEOR_PIPELINE", marker)
    monkeypatch.setattr(mod.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(mod, "_decoder_library_ready", lambda name: True)
    policy = {p: {"installed": "1", "candidate": "1"} for p in mod.feature_row("wxsat")["apt"]}
    plan = mod.feature_update_plan("wxsat", policy)
    assert plan["repair"] == ["satdump-data"]
    argv = mod._decoder_repair_argv(plan["repair"])
    assert "--no-remove" in argv and "--no-install-recommends" in argv
    assert mod._apt_ready({"feature": "wxsat"}, "done", "")[0] == "failed"
    marker.write_text("")
    assert mod._missing_decoder_tools("wxsat") == ["satdump-data"]
    marker.write_text('{"meteor_m2-x_lrpt": {"live":true}}')
    assert not mod._missing_decoder_tools("wxsat")
    marker.unlink()
    monkeypatch.setattr(mod.shutil, "which", lambda name: "/opt/bin/" + name)
    assert not mod._missing_decoder_tools("wxsat")
