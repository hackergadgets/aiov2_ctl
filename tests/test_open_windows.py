"""Open windows: reading what each desktop's tool prints, choosing the tool, costs from /proc, and the page."""
import os

import pytest

from ops_agent import open_windows as core

# Not captured from a device: written to the format in wlrctl 0.2.2's own source, printf("%s: %s\n", app_id, title).
WLRCTL = ("foot: shane@uconsole: ~\n"
          "chromium: Weather: today - Chromium\n"
          "org.gnome.Nautilus: \n"
          "foot: htop\n"
          "foot: htop\n")
# Not captured either: wmctrl -l -p -x columns are number, desktop, process, class, computer, title.
WMCTRL = ("0x01200003 -1 901    xfce4-panel.Xfce4-panel  kali xfce4-panel\n"
          "0x02a00007  0 2342   Navigator.firefox-esr  kali Kali Docs - Mozilla Firefox\n"
          "0x03000001  1 0      my app.My App         kali A title with   gaps\n"
          "0x03200001  0 77     org.gnome.Nautilus.Org.gnome.Nautilus  kali Home\n")


class Runner:
    """Answers each command from a list and remembers what was run."""

    def __init__(self, *answers):
        self.answers, self.ran = list(answers), []

    def __call__(self, argv):
        assert isinstance(argv, list)
        self.ran.append(argv)
        return self.answers.pop(0)


def test_wlrctl_lines_keep_colons_in_titles_and_mark_twins():
    windows = core.parse_wlrctl(WLRCTL)
    assert [(w.app_id, w.title, w.twin) for w in windows] == [
        ("foot", "shane@uconsole: ~", False), ("chromium", "Weather: today - Chromium", False),
        ("org.gnome.Nautilus", "", False), ("foot", "htop", True), ("foot", "htop", True)]
    assert len({w.key for w in windows}) == 5
    assert core.parse_wlrctl("") == [] and core.parse_wlrctl("half a title\n") == []


def test_wmctrl_lines_leave_out_panels_and_read_awkward_classes():
    windows = core.parse_wmctrl(WMCTRL, "kali")
    assert [(w.key, w.app_id, w.title, w.pid) for w in windows] == [
        ("0x02a00007", "firefox-esr", "Kali Docs - Mozilla Firefox", 2342),
        ("0x03000001", "My App", "A title with   gaps", None),
        ("0x03200001", "Org.gnome.Nautilus", "Home", 77)]
    without_host = core.parse_wmctrl(WMCTRL.splitlines()[1], "")
    assert (without_host[0].app_id, without_host[0].title) == ("firefox-esr", "Kali Docs - Mozilla Firefox")


def test_the_backend_follows_the_session():
    def pick(env, *have):
        return core.choose_backend(env, lambda name: name if name in have else None)
    both = {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}
    assert isinstance(pick(both, "wlrctl", "wmctrl"), core.WlrctlBackend)
    # wmctrl would list only the older programs here and look as if that were everything
    assert pick(both, "wmctrl").list().reason == core.NO_WLRCTL
    assert isinstance(pick({"DISPLAY": ":0"}, "wmctrl"), core.WmctrlBackend)
    assert pick({"DISPLAY": ":0"}).list().reason == core.NO_WMCTRL
    assert pick({"DISPLAY": ":0", "XDG_SESSION_TYPE": "wayland"}, "wmctrl").list().reason == core.HALF_WAYLAND
    nowhere = pick({})
    assert nowhere.list().reason == core.NO_SESSION and nowhere.close(None) == (False, core.NO_SESSION)


def test_a_desktop_that_does_not_offer_it_says_so():
    run = Runner((1, "", "Foreign Toplevel Management interface not found!\n"))
    assert core.WlrctlBackend(run).list() == core.Listing(reason=core.NOT_OFFERED)
    run = Runner((1, "", "Cannot get client list properties. \n(_NET_CLIENT_LIST or _WIN_CLIENT_LIST)\n"))
    assert core.WmctrlBackend(run, "kali").list().reason == core.NO_MANAGER
    assert "stopped with code -6" in core.WlrctlBackend(Runner((-6, "", ""))).list().reason


def test_wayland_switch_and_close_name_the_window_exactly():
    window = core.parse_wlrctl(WLRCTL)[1]
    match = ["app_id:chromium", "title:Weather: today - Chromium"]
    run = Runner((0, WLRCTL, ""), (0, "", ""), (0, WLRCTL, ""), (0, "", ""))
    backend = core.WlrctlBackend(run)
    assert backend.switch(window) == (True, "") and backend.close(window) == (True, "")
    assert run.ran == [["wlrctl", "toplevel", "list"], ["wlrctl", "toplevel", "focus"] + match,
                       ["wlrctl", "toplevel", "list"], ["wlrctl", "toplevel", "close"] + match]


def test_wayland_never_closes_more_than_one_window():
    twin = core.parse_wlrctl(WLRCTL)[3]
    run = Runner((0, WLRCTL, ""))
    assert core.WlrctlBackend(run).close(twin) == (False, core.TWINS)
    # an untitled window can only be named by its program, so a second window of that program stops it
    listing = "org.gnome.Nautilus: \norg.gnome.Nautilus: Home\n"
    untitled = core.parse_wlrctl(listing)[0]
    assert core.WlrctlBackend(Runner((0, listing, ""))).close(untitled) == (False, core.UNTITLED_TWINS)
    assert core.WlrctlBackend(Runner((0, listing, ""))).switch(untitled) == (False, core.UNTITLED_TWINS)
    # and one that has changed its title since is not acted on
    assert core.WlrctlBackend(Runner((0, "foot: vim\n", ""))).close(twin) == (False, core.GONE)


def test_x11_acts_by_number_and_checks_it_is_still_that_program():
    window = core.parse_wmctrl(WMCTRL, "kali")[0]
    run = Runner((0, WMCTRL, ""), (0, "", ""), (0, WMCTRL, ""), (0, "", ""))
    backend = core.WmctrlBackend(run, "kali")
    assert backend.switch(window) == (True, "") and backend.close(window) == (True, "")
    assert [ran for ran in run.ran if "-i" in ran] == [["wmctrl", "-i", "-a", "0x02a00007"],
                                                      ["wmctrl", "-i", "-c", "0x02a00007"]]
    reused = "0x02a00007  0 9 foot.foot  kali foot\n"
    assert core.WmctrlBackend(Runner((0, reused, "")), "kali").close(window) == (False, core.GONE)


def test_running_a_missing_program_is_an_answer_not_a_crash():
    code, out, err = core.run(["/no/such/program"])
    assert code == 127 and out == "" and err


# ---- costs

def process(pid, parent, name, ticks=0, start=100, resident=0, shared=0):
    return core.Process(pid, parent, name, ticks, start, resident, shared, (name,))


def test_stat_with_brackets_and_spaces_in_the_name():
    fields = ["S", "7"] + ["0"] * 9 + ["30", "12", "0", "0", "20", "0", "1", "0", "5555", "0"]
    assert core.parse_stat("42 (a (b) c) " + " ".join(fields)) == ("a (b) c", 7, 42, 5555)


def test_program_names_see_through_a_script_runner():
    assert core.program_names("python3", ["/usr/bin/python3", "-B", "/opt/tool/viewer.py"]) == ("viewer",)
    assert core.program_names("foot", ["/usr/bin/foot"]) == ("foot",)


def test_the_process_is_only_named_when_certain():
    procs = {p.pid: p for p in (process(1, 0, "labwc"), process(10, 1, "chromium"), process(11, 10, "chromium"),
                                process(20, 1, "foot"), process(21, 1, "foot"), process(30, 1, "nautilus"))}
    assert core.process_for("chromium", procs) == 10        # its helpers are not candidates
    assert core.process_for("foot", procs) is None          # two of them, and no way to say which
    assert core.process_for("org.gnome.Nautilus", procs) == 30
    assert core.process_for("Something", procs) is None
    assert core.process_for("Files", procs, "/usr/bin/nautilus") == 30
    assert core.process_for("python3", procs, "/usr/bin/python3") is None


def test_measure_adds_up_the_program_and_what_it_started():
    mb = 1048576
    before = {10: process(10, 1, "app", 100, 1000, 50 * mb, 20 * mb), 11: process(11, 10, "helper", 0, 1000)}
    after = {10: process(10, 1, "app", 140, 1000, 50 * mb, 20 * mb),
             11: process(11, 10, "helper", 40, 1000, 30 * mb, 10 * mb)}
    meter = core.Meter(hertz=100, cores=4)
    windows = [core.Window("a", "app", "One"), core.Window("b", "app", "Two"), core.Window("c", "gone", "Three")]
    meter.feed(before, 10.0)
    first = core.measure(windows, before, meter, 70.0)
    assert first[0].cpu is None and first[0].age == 60.0
    meter.feed(after, 12.0)
    one, two, three = core.measure(windows, after, meter, 72.0)
    assert one.cpu == pytest.approx(10.0)                   # 0.8 s of work in 2 s, over 4 cores
    assert one.memory == 70 * mb and one.sharing == two.sharing == 2
    assert three.pid is None and three.age is None and core.cost_text(three) == "Processor and memory not known"


def test_a_reused_process_number_is_not_counted_as_work():
    meter = core.Meter(hertz=100, cores=1)
    meter.feed({5: process(5, 1, "old", 10, 100)}, 1.0)
    meter.feed({5: process(5, 1, "new", 90, 900)}, 2.0)
    assert meter.percent([5]) is None


def test_reading_this_very_process():
    procs = core.read_processes()
    assert procs[os.getpid()].resident > 0
    assert os.getpid() in core.tree(os.getpid(), procs)
    assert core.uptime() > 0


def test_the_apps_own_window_is_left_out():
    listing = "ops: uConsole AIO\nfoot: htop\n"
    seen = core.snapshot(core.WlrctlBackend(Runner((0, listing, ""))), core.Meter(), own_title="uConsole AIO",
                         processes={})
    assert [w.app_id for w in seen.windows] == ["foot"]


# ---- words and layout

def test_words():
    assert core.age_text(None) == "Running time not known"
    assert core.age_text(20) == "Running for under a minute"
    assert core.age_text(3 * 3600 + 125) == "Running for 3 h 2 min"
    assert core.age_text(2 * 86400 + 3600) == "Running for 2 d 1 h"
    window = core.Window("a", "a", "a", pid=1, cpu=2.34, memory=1610612736, sharing=2)
    assert core.cost_text(window) == "Processor 2.3%, memory about 1.5 GB, shared by 2 windows"
    assert core.clean("a\udcff\nb\x07 c") == "a b c"


def test_layout_follows_the_count():
    assert core.layout(0) == []
    assert core.layout(1) == [(0, 0, 1, 1)]
    assert core.layout(2) == [(0, 0, 1, 1), (0, 1, 1, 1)]
    assert core.layout(3)[2] == (1, 0, 1, 2)
    assert [p[:2] for p in core.layout(4)] == [(0, 0), (0, 1), (1, 0), (1, 1)]
    assert [p[:2] for p in core.layout(7)][-1] == (2, 0)


# ---- the page

@pytest.fixture
def panel():
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from ops_gui.windows_panel import WindowsPanel
    backend = core.UnavailableBackend("Not on this desktop.")
    page = WindowsPanel(backend=backend, entries={})
    page.refresh = lambda: None                             # the tests hand it listings themselves
    page.resize(1280, 600)
    page.show()
    yield page, app
    page.close()
    page.deleteLater()


def windows(*titles):
    return core.Listing([core.Window(t, "foot", t) for t in titles])


def test_the_page_gives_the_reason_instead_of_an_empty_grid(panel):
    page, _app = panel
    page.show_listing(page.look())
    assert page.message.isVisible() and page.message.text() == "Not on this desktop." and not page.scroll.isVisible()
    page.show_listing(core.Listing())
    assert page.message.text() == "No other windows are open."


def test_cards_fill_split_and_quarter_the_page(panel):
    page, app = panel
    for count in (1, 2, 4):
        page.show_listing(windows(*(str(i) for i in range(count))))
        app.processEvents()
        sizes = [c.geometry() for c in page.cards]
        across = page.scroll.viewport().width()
        assert len(sizes) == count and page.scroll.verticalScrollBar().maximum() == 0
        assert sizes[0].width() == across if count == 1 else abs(sizes[0].width() - across / 2) < 8
        assert len({g.top() for g in sizes}) == (2 if count == 4 else 1)


def test_figures_change_without_losing_the_highlight(panel):
    page, app = panel
    page.show_listing(windows("a", "b"))
    page.activateWindow()
    app.processEvents()
    page.cards[1].close_b.setFocus()
    held = page.cards[1]
    page.show_listing(core.Listing([core.Window("a", "foot", "a"), core.Window("b", "foot", "b", pid=3, age=120)]))
    assert page.cards[1] is held and held.age.text() == "Running for 2 min"
    page.show_listing(windows("new", "a", "b"))
    assert page.cards[2].close_b.hasFocus()
    page.show_listing(windows("a"))
    assert page.cards[0].close_b.hasFocus()


def test_close_asks_first(panel, monkeypatch):
    from ops_gui import dialogs
    page, _app = panel
    page.show_listing(windows("a"))
    asked, done = [], []
    page._in_background = lambda signal, work: done.append(work)
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: bool(asked.append(a[1])))
    page.cards[0].close_b.click()
    assert asked and not done
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: True)
    page.cards[0].close_b.click()
    assert len(done) == 1
    page.cards[0].switch_b.click()
    assert len(done) == 2


def test_the_tab_is_off_until_switched_on():
    from ops_gui import data, helpview, resources, settings_sections, windows_panel
    assert windows_panel.TAB not in data.tab_names({}, False)
    assert windows_panel.TAB in data.tab_names({}, False, open_windows=True)
    assert windows_panel.TAB in resources.CONSUMERS and windows_panel.TAB in helpview.TAB_PURPOSE
    assert any(key == windows_panel.SETTING for key, _t, _h in settings_sections.PLATFORM_TOGGLES)


def test_the_real_app_shows_the_tab_when_it_is_switched_on(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QApplication
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("WAYLAND_DISPLAY", "DISPLAY", "XDG_SESSION_TYPE"):
        monkeypatch.delenv(name, raising=False)
    from ops_gui import app, data
    monkeypatch.setattr(data, "fetch_snapshot", lambda **kw: data.SnapshotResult({}, None, "Offline"))
    data.save_settings({"theme": "dark", "seen_tour": True})
    win = app.build_window()
    try:
        assert "Windows" not in win.names
        win.set_flag("open_windows_on", True)
        assert "Windows" in win.names
        page = win.pages["Windows"]
        page.show_listing(page.look())
        assert page.message.text() == core.NO_SESSION
        win.set_flag("open_windows_on", False)
        assert "Windows" not in win.names
    finally:
        win.close()
        win.deleteLater()
        QApplication.processEvents()
