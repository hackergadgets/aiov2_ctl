"""Store controller checks are local, read-only and separate from package searches."""
from types import SimpleNamespace

from PyQt6.QtTest import QTest
import pytest

from ops_gui import apps, dialogs, gamepad_mapping as pad, steam_check


def test_review_is_read_only_and_scoped_to_the_launcher(monkeypatch):
    native = {"argv": ["/usr/bin/steamlink"]}
    monkeypatch.setattr(apps.shutil, "which", lambda cmd: cmd)
    monkeypatch.setattr(pad, "pad_identity", lambda _: (None, None))
    monkeypatch.setattr(apps, "_spawn", lambda *a: pytest.fail("must not launch"))
    assert "gamepad mode" in apps.steam_pad_review(native, {})
    guid = "03000000af1e00002400000010010000"
    monkeypatch.setattr(pad, "pad_identity", lambda _: (guid, b"ClockworkPI uConsole"))
    calls = []
    monkeypatch.setattr(steam_check, "native_link_status", lambda *a: calls.append(a) or ["Missing D-pad directions: up."])
    monkeypatch.delenv(pad.SDL_CONFIG, raising=False)
    monkeypatch.delenv(pad.SDL_CONFIG + "_FILE", raising=False)
    assert "cannot supply" in apps.steam_pad_review({"argv": ["other"]}, {})
    assert "native Raspberry Pi" in apps.steam_pad_review({"argv": ["flatpak", "run", "com.valvesoftware.SteamLink"]}, {})
    assert not calls
    text = apps.steam_pad_review(native, {})
    assert "mapping is off" in text and "Missing D-pad" in text
    assert calls[-1][2:] == (guid, b"ClockworkPI uConsole")
    settings = {pad.SETTING: True}
    assert "Prefer uConsole" in apps.steam_pad_review(native, settings)
    monkeypatch.setenv(pad.SDL_CONFIG + "_FILE", "/private/layout")
    preferred = {**settings, pad.PREFER_LINK: True}
    text = apps.steam_pad_review(native, preferred)
    assert "existing SDL mapping file" in text and "cannot override" in text
    assert "/private/layout" not in text
    assert "cannot override" not in apps.steam_pad_review(native, settings)
    assert "cannot override" not in apps.steam_pad_review({"argv": ["flatpak", "run", "com.valvesoftware.SteamLink"]}, preferred)
    monkeypatch.setenv(pad.SDL_CONFIG, pad.mapping(guid))
    text = apps.steam_pad_review(native, settings)
    assert "takes priority" in text and "Prefer uConsole" not in text
    assert settings == {pad.SETTING: True}


@pytest.mark.parametrize("failed", [False, True])
def test_store_review_and_recovery(monkeypatch, failed):
    installed = [{"id": "steamlink", "name": "Steam Link", "argv": ["/usr/bin/steamlink"], "terminal": False,
                  "icon": "", "categories": ["Game"], "about": "", "folder": ""}]
    monkeypatch.setattr(apps, "find_apps", lambda *a: list(installed))
    monkeypatch.setattr(apps, "store_results", lambda *a, **kw: ([], {}, "Suggested apps"))
    seen = []

    def review(entry, settings):
        if failed:
            raise OSError("private path")
        return "Layout checked"

    monkeypatch.setattr(apps, "steam_pad_review", review)
    monkeypatch.setattr(dialogs, "info", lambda parent, text, *a, **kw: seen.append(text))
    page = apps.build(SimpleNamespace(settings={}))
    try:
        page.show()
        page.subs.setCurrentIndex(page.titles().index("Store"))
        button = page.store.steamlink_check
        assert button.isVisible()
        button.click()
        for _ in range(100):
            if seen:
                break
            QTest.qWait(10)
        assert len(seen) == 1 and button.isEnabled()
        assert ("Could not check" if failed else "Layout checked") in seen[0]
        assert "private path" not in seen[0]
        installed.clear()
        page.refresh()
        assert button.isHidden()
    finally:
        page.close()
        page.deleteLater()
        QTest.qWait(10)
