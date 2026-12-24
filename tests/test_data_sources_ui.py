"""The panel that says what each assistant can read, and the two places it opens from."""
import pytest
from PyQt6.QtCore import QPoint, QRect, Qt, QTimer
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

from ops_agent import data_sources as ds, squelch_agent
from ops_gui import data, data_sources_ui as ui, squelch_view as sv
from tests.test_squelch_view import press, settle, win  # noqa: F401 (win is a fixture)

PRIVATE = next(source for source in ds.SOURCES.values() if source.sensitive)
OPEN = next(source for source in ds.SOURCES.values() if not source.sensitive)


@pytest.fixture
def panel(win):  # noqa: F811
    made = ui.build(win)
    made.show()
    QApplication.processEvents()
    yield made
    made.close()
    made.deleteLater()


def test_every_source_has_two_named_switches_as_they_start(panel):
    assert set(panel.switches) == {(key, who) for key in ds.SOURCES for who in (ds.LOCAL, ds.OUTSIDE)} | {(ds.EXACT, ds.OUTSIDE)}
    for (key, who), switch in panel.switches.items():
        assert switch.isChecked() == (key != ds.EXACT and ds.default(ds.SOURCES[key], who))
    said = [label.text() for label in panel.findChildren(QLabel)]
    for source in ds.SOURCES.values():
        assert source.title in said and source.about in said and source.group.upper() in said
    assert said.count("Local AI") == said.count("Claude and Codex") == len(ds.SOURCES) and ui.EXACT_TITLE in said
    assert panel.switches[PRIVATE.key, ds.OUTSIDE].accessibleName() == f"{PRIVATE.title}: Claude and Codex"


def test_the_switches_are_saved_as_they_are_moved(win, panel):  # noqa: F811
    panel.switches[PRIVATE.key, ds.OUTSIDE].click()
    panel.switches[OPEN.key, ds.LOCAL].click()
    panel.switches[ds.EXACT, ds.OUTSIDE].click()
    for held in (win.settings, data.load_settings()):
        assert ds.allowed(held, PRIVATE.key, ds.OUTSIDE) and not ds.allowed(held, PRIVATE.key, ds.LOCAL)
        assert not ds.allowed(held, OPEN.key, ds.LOCAL) and held[ds.EXACT] is True
    again = ui.build(win)
    assert again.switches[PRIVATE.key, ds.OUTSIDE].isChecked() and not again.switches[OPEN.key, ds.LOCAL].isChecked()
    again.deleteLater()


def test_the_summary_counts_each_side():
    local = sum(not source.sensitive for source in ds.SOURCES.values())
    assert ui.summary({}) == ui.summary(None) == f"{local} for Local AI, 0 for Claude and Codex"
    held = {ds.SETTING: ds.switched({}, PRIVATE.key, ds.OUTSIDE, True)}
    assert ui.summary(held) == f"{local} for Local AI, 1 for Claude and Codex"
    assert ui.summary(dict(held, **{ds.EXACT: True})).endswith("with exact positions")


@pytest.mark.parametrize("height", [720, 480])
def test_the_dpad_reaches_every_switch_and_each_one_scrolls_into_sight(win, height):  # noqa: F811
    win.resize(1280, height)
    QApplication.processEvents()
    panel = ui.build(win)
    panel.show()
    QApplication.processEvents()
    try:
        assert panel.height() < height and panel.width() < 1280
        seen = set()
        for _ in range(len(panel.rows) + 2):
            for way in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                press(win, way)
                focus = QApplication.focusWidget()
                seen.add(focus)
                QApplication.processEvents()
                if focus is not panel.close_key:
                    at = QRect(focus.mapTo(panel.scroll.viewport(), QPoint(0, 0)), focus.size())
                    assert panel.scroll.viewport().rect().contains(at)
                    assert "transparent; border: 2px solid transparent" not in focus.parentWidget().styleSheet()
            press(win, Qt.Key.Key_Down)
        assert seen == {*panel.switches.values(), panel.close_key} and QApplication.focusWidget() is panel.close_key
        press(win, Qt.Key.Key_Up)
        switch = QApplication.focusWidget()
        before = switch.isChecked()
        press(win, Qt.Key.Key_Return)
        assert switch.isChecked() != before
        press(win, Qt.Key.Key_Escape)
        assert not panel.isVisible()
    finally:
        panel.deleteLater()


def test_the_data_key_opens_it_over_squelch_and_goes_with_the_other_keys(win, monkeypatch):  # noqa: F811
    view = sv.open(win)
    view.fill(True)
    assert view.data_key in view.big_keys() and view.data_key.text() == "Data"
    seen = []

    def look():
        panel = QApplication.activeModalWidget()
        seen.append((panel.windowTitle(), sv.opened(win) is view))
        panel.close_key.click()
    QTimer.singleShot(50, look)
    view.data_key.click()
    assert seen == [(ui.TITLE, True)] and sv.opened(win) is view and not view.faded()


@pytest.mark.parametrize("height", [720, 480])
@pytest.mark.parametrize("head", [True, False])
def test_the_row_of_keys_fits(win, height, head):  # noqa: F811
    win.settings[sv.HEAD] = head
    win.resize(1280, height)
    view = sv.open(win)
    view.fill(True)
    settle(seconds=.1)
    keys = sorted(view.big_keys(), key=lambda key: key.x())
    assert all(view.rect().contains(key.geometry()) and key.isVisible() for key in keys)
    assert all(a.geometry().right() < b.geometry().left() for a, b in zip(keys, keys[1:]))


def test_settings_opens_it_and_says_how_many(win, monkeypatch):  # noqa: F811
    from ops_gui import mcp_links_ui
    monkeypatch.setattr(mcp_links_ui, "manage", lambda *_args: pytest.fail("the wrong key"))
    opened = []

    def manage(where, refresh=lambda: None):
        opened.append(where)
        sv.save(where, ds.SETTING, ds.switched(where.settings, PRIVATE.key, ds.OUTSIDE, True))
        refresh()
    monkeypatch.setattr(ui, "manage", manage)
    settings = win.pages["Settings"]
    assert ui.summary(win.settings) in [label.text() for label in settings.findChildren(QLabel)]
    key = next(b for b in settings.findChildren(QPushButton) if b.accessibleName() == "What the assistants can read")
    key.click()
    assert opened == [win] and ui.summary(win.settings) in [label.text() for label in settings.findChildren(QLabel)]
    assert "1 for Claude and Codex" in ui.summary(win.settings)


def test_settings_shows_the_encyclopedia_and_clears_only_what_was_not_saved(win, monkeypatch, tmp_path):  # noqa: F811
    from ops_agent import encyclopedia
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "d"))
    encyclopedia.remember("Lima", "words")
    encyclopedia.save("Knots", "words", "note")
    settings = win.pages["Settings"]
    key = next(b for b in settings.findChildren(QPushButton) if b.accessibleName() == "Encyclopedia")
    assert key.text() == "Clear recent"
    key.click()
    assert [e["title"] for e in encyclopedia.entries()] == ["Knots"]
    assert encyclopedia.summary() == "1 saved, 0 recent, 1 KB" in [label.text() for label in settings.findChildren(QLabel)]


# ---- Local AI's readings, through the view

def test_readings_go_to_local_ai_and_no_other_is_told_of_its_answer(win, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(squelch_agent, "readings", lambda text, settings, window=None, given=None, also="":
                        ((OPEN.key, "A reading."),) if given is None else (*given, ("slow", "A book.")))

    def ask(text, choice, job, session, told, block, tabs, skip_local):
        asked.append((job.readings, job.earlier, job.own))
        return squelch_agent.Reply(True, "Because.", "local", private=bool(job.readings))
    monkeypatch.setattr(squelch_agent, "ask", ask)
    view = sv.open(win)
    monkeypatch.setattr(view, "power_block", lambda: "")
    view.submit("why is that")
    assert settle(lambda: asked and view.phase == "idle")
    assert asked[0] == (((OPEN.key, "A reading."), ("slow", "A book.")), (), ()) and view.lines[-1].text() == "Because."
    win.settings[sv.AGENT] = squelch_agent.CLAUDE
    view.submit("and this")
    assert settle(lambda: len(asked) == 2 and view.phase == "idle") and asked[1][:2] == ((), ())
    assert asked[1][2] == (("why is that", "Because."),)                                 # Local AI may still follow on from it
    view.submit("and then")
    assert settle(lambda: len(asked) == 3) and asked[2][1] == (("and this", "Because."),)
