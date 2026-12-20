import pytest

from ops_agent import decoders
from ops_gui import decoders_panel as panel, files_panel


@pytest.mark.parametrize("key,arg,program", [
    ("acars", None, "acarsdec"), ("vdl2", None, "dumpvdl2"),
    ("sonde", 403, "rs41mod"), ("pager", 153.35, "multimon-ng"),
    ("wxsat", None, "satdump"),
])
def test_card_uses_shared_runner(monkeypatch, tmp_path, key, arg, program):
    monkeypatch.setattr(files_panel, "store_roots", lambda: {"satpass": (tmp_path, "", False)})
    calls = []
    monkeypatch.setattr(decoders.DecoderRunner, "start",
                        lambda self: (calls.append(self.decoder.pipeline) is None, "Listening"))
    adapter = panel.make_adapter(key)
    spec = next(s for s in panel.DECODERS if s.key == key)
    assert key in panel.RUNNABLE
    assert not panel.start_decoder(adapter, spec, arg, which=lambda _: None, request=pytest.fail)[0]
    assert not panel.start_decoder(adapter, spec, arg, which=lambda _: True, request=lambda: "Busy")[0]
    assert not calls and not list(tmp_path.iterdir())
    assert panel.start_decoder(adapter, spec, arg, which=lambda _: True)[0]
    assert program in calls[0][-1]
    if key == "wxsat":
        folder, = tmp_path.iterdir()
        assert str(folder) in calls[0][0]
        assert folder.name in adapter.lines()[0]
    elif key == "pager":
        adapter.runner.feed("POCSAG1200: Address: 12345  Function: 1  Alpha:   private")
        assert adapter.lines() == ["PAGER standard=POCSAG1200"]
    elif key == "acars":
        adapter.runner.feed('{"flight":"TEST","text":"private"}')
        assert adapter.lines() == ["ACARS flight=TEST"]
    adapter.stop()
    assert not adapter.running()


def test_busy_receiver_leaves_no_empty_pass(monkeypatch, tmp_path):
    monkeypatch.setattr(files_panel, "store_roots", lambda: {"satpass": (tmp_path, "", False)})
    monkeypatch.setattr(decoders.DecoderRunner, "start", lambda self: (False, "Busy"))
    assert panel.make_adapter("wxsat").start() == (False, "Busy")
    assert not list(tmp_path.iterdir())
