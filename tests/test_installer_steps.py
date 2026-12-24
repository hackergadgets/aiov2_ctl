"""The installer window's steps, progress bar and folded-away detail."""
import inspect
import os
import subprocess
import sys
from pathlib import Path

import aiov2_ctl as a


def test_steps_are_done_now_and_still_to_come():
    assert a.INSTALLER_STEPS == ("Choose", "Review", "Install", "Done", "Extras")
    assert a.installer_step_states(0) == ["now", "todo", "todo", "todo", "todo"]
    assert a.installer_step_states(2) == ["done", "done", "now", "todo", "todo"]
    assert a.installer_step_states(3) == ["done", "done", "done", "now", "todo"]
    assert a.installer_step_states(4) == ["done", "done", "done", "done", "now"]


def test_progress_follows_the_landmarks_in_the_output():
    assert a.install_progress("") == (5, "Asking for root.")
    assert a.install_progress("Hit:1 http://deb.debian.org/debian trixie InRelease\n")[0] == 12
    text = "Hit:1 x\nReading package lists...\n"
    assert a.install_progress(text) == (25, "Working out what to change.")
    text += "This will install: core, tray\n"
    assert a.install_progress(text) == (35, "Installing packages and files.")
    text += "No package changes.\n"
    assert a.install_progress(text) == (78, "Writing settings.")
    text += "Installed /etc/sudoers.d/aiov2_ctl for user 'x'.\n"
    assert a.install_progress(text)[0] == 88
    text += "Result\nInstall complete.\n"
    assert a.install_progress(text) == (95, "Checking what went in.")


def test_progress_names_the_package_being_installed_and_stops_short_of_the_next_landmark():
    text = "Reading package lists...\nThis will install: nettools\nUnpacking nmap (7.95) ...\nSetting up iperf3:arm64 (3.18) ...\n"
    assert a.install_progress(text) == (39, "Installing packages: iperf3.")
    many = text + "Setting up thing (1) ...\n" * 200
    assert a.install_progress(many)[0] == 78


def test_progress_never_reaches_the_end_from_output_alone():
    everything = "Reading package lists...\nThis will install: x\nNo package changes.\nInstalled /etc/sudoers.d/a\nResult\n"
    assert a.install_progress(everything)[0] < 100
    assert a.install_progress(everything, finished=True) == (100, "Finished.")


def test_progress_only_grows_as_more_is_printed():
    text = ("Hit:1 x\nReading package lists...\nThis will install: core\nUnpacking a (1) ...\nSetting up a (1) ...\n"
            "No package changes.\nInstalled /etc/sudoers.d/aiov2_ctl\nResult\nInstall complete.\n")
    seen = [a.install_progress(text[:n])[0] for n in range(0, len(text) + 1, 7)]
    assert seen == sorted(seen)


def test_the_word_result_inside_a_line_is_not_the_result_landmark():
    assert a.install_progress("Reading package lists...\nThe Result was fine\n")[0] == 25


def test_plan_summary_is_short_and_says_nothing_has_changed():
    assert a.installer_plan_summary(3, False) == "3 features ticked. Checking packages..."
    assert a.installer_plan_summary(1, False).startswith("1 feature ticked.")
    out = a.installer_plan_summary(26, False, ["Unavailable in local package lists: kismet", "No package changes.",
                                               "Approval token: --approve-plan=abc", ""], [])
    assert out.splitlines() == ["26 features ticked.", "Unavailable in local package lists: kismet",
                                "No package changes.", "Nothing has been changed yet."]
    assert "Some are being removed." in a.installer_plan_summary(2, True, [], [])


def test_plan_summary_leads_with_what_stops_it():
    out = a.installer_plan_summary(2, False, ["No package changes."], ["apt is locked by another program."])
    assert out.splitlines() == ["2 features ticked.", "This cannot go ahead yet:", "apt is locked by another program."]
    assert "Nothing has been changed yet." not in out


def test_window_has_steps_a_bar_folded_detail_and_a_done_key():
    source = inspect.getsource(a.build_installer_window)
    for part in ("QProgressBar()", 'QPushButton("Done")', 'QPushButton("Next: see the plan")', "self.show_step(3)",
                 '"the full plan"', '"details"', "self.bar.setValue(max(self.bar.value(), percent))"):
        assert part in source, part
    # A failure opens the details by itself, and only a clean finish fills the bar.
    failed = source[source.index("def finished("):source.index("def back_to_list")]
    assert "self.bar.setValue(100)" in failed and "self.set_details(self.log, self.log_fill, self.log_toggle, True" in failed
    assert failed.index("if ok:") < failed.index("self.bar.setValue(100)")


def test_the_figure_on_a_filled_bar_can_be_read_in_every_look(monkeypatch):
    from ops_gui import look, spectral_style, style
    before = style.SPECTRAL
    try:
        for name in (None, *spectral_style.look_ids()):
            style.set_spectral(name)
            for mode in ("dark", "light"):
                monkeypatch.setattr(style, "theme", lambda mode=mode: mode)
                accent = style.TOKENS[mode]["accent"]
                assert f'QProgressBar[past="true"] {{ color: {style.readable_text(accent)}; }}' in look.installer_sheet()
    finally:
        style.set_spectral(before)


def test_the_bar_says_when_it_has_passed_its_figure(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    window = a.build_installer_window(how=None)
    try:
        window.bar.setValue(49)
        assert not window.bar.property("past")
        window.bar.setValue(50)
        assert window.bar.property("past") is True
        window.bar.setValue(0)                              # a second run starts again from nothing
        assert window.bar.property("past") is False
    finally:
        window.close()
        app.processEvents()


def test_window_walks_the_steps_offscreen(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    window = a.build_installer_window(how=None)
    try:
        assert [lab.property("state") for lab in window.step_labels] == ["now", "todo", "todo", "todo", "todo"]
        assert window.plan_text.isHidden() and window.log.isHidden()
        window.plan_toggle.click()
        assert not window.plan_text.isHidden() and window.plan_toggle.text() == "Hide the full plan"
        window.plan_toggle.click()
        assert window.plan_text.isHidden() and window.plan_toggle.text() == "Show the full plan"
        window.show_step(2)
        window.show_progress("Reading package lists...\nThis will install: core\nNo package changes.\n")
        assert window.bar.value() == 78
        window.show_progress("")
        assert window.bar.value() == 78                       # never backwards
        window.mode = "install"
        window.finished(1)
        assert window.run_head.text() == "Finished, with problems" and not window.log.isHidden()
        assert window.bar.value() == 78 and window.step == 3
        window.finished(0)
        assert window.run_head.text() == "All done" and window.bar.value() == 100
        assert window.close_button.isEnabled() and window.close_button.text() == "Done"
        window.extras_button.click()
        assert window.step == 4 and window.stack.currentWidget() is window.extras_page
        assert not any(box.isChecked() for box in window.extras_page.boxes.values())
        window.extras_page.back_button.click()
        assert window.step == 3
    finally:
        window.close()
        app.processEvents()


def test_keys_say_what_they_do_in_colour_and_have_room_for_their_words(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication, QPushButton
    app = QApplication.instance() or QApplication([])
    window = a.build_installer_window(how=None)
    try:
        window.show()
        app.processEvents()
        tone = {b.text(): b.property("aceTone") for b in window.findChildren(QPushButton)}
        assert tone["Back"] == "back" and tone["Back to the list"] == "back"
        assert tone["Next: see the plan"] == "go" and tone["Install"] == "go" and tone["Done"] == "go"
        assert tone["Everything"] == "plain" and tone["Show details"] == "plain"
        assert window.log_toggle.property("aceCompact") is True and window.plan_toggle.property("aceCompact") is True
        for button in window.findChildren(QPushButton):
            words = button.fontMetrics().horizontalAdvance(button.text().replace("&&", "&"))
            assert button.minimumWidth() >= words + a.INSTALLER_SMALL_KEY_PADDING, button.text()
        window.mode = "install"
        window.finished(0)
        assert window.close_button.property("aceTone") == "done"
        window.finished(1)
        assert window.close_button.property("aceTone") == "go"
        window.removing = False
    finally:
        window.close()
        app.processEvents()


def test_focus_starts_on_next_and_never_on_install(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    window = a.build_installer_window(how=None)
    try:
        window.offer_font_switch(False, lambda on: None)
        window.show()
        app.processEvents()
        assert window.focusWidget() is window.next_button
        window.stack.setCurrentIndex(1)
        window.place_focus()
        assert window.focusWidget() is window.back_button       # a stray press goes back, it does not install
        window.back_button.click()
        assert window.stack.currentIndex() == 0 and window.focusWidget() is window.next_button
        # Only placed when the window first opens. Which control has it after a hide is up to Qt, and that differs.
        placed = []
        monkeypatch.setattr(window, "place_focus", lambda: placed.append(1))
        window.hide()
        window.show()
        app.processEvents()
        assert placed == []
    finally:
        window.close()
        app.processEvents()


def test_tones_give_a_quiet_back_key_and_a_green_finish():
    from ops_gui import ace_controls
    assert ace_controls.tone_colour("go") is None and ace_controls.tone_colour(None) is None
    assert ace_controls.tone_colour("nonsense") is None
    back, done, caution = (ace_controls.tone_colour(t) for t in ("back", "done", "caution"))
    assert back.saturation() < 60                      # quiet, not an accent
    assert done.green() > done.red() and done.green() > done.blue()
    assert caution != done and caution != back
    assert ace_controls.tone_colour("plain") == back


def test_system_font_switch_is_only_offered_on_the_apps_own_font():
    from ops_gui import look
    assert look.font_choice_offered({}) is True
    assert look.font_choice_offered({"font": ""}) is True
    assert look.font_choice_offered({"font": "DejaVu Sans"}) is False       # already chosen in Settings
    assert look.font_choice_offered({"spectral_look": "ace_controls"}) is True   # a retired look is the pixel skin


def test_installer_font_choice_goes_on_top_of_the_saved_look(tmp_path):
    """In a process of its own: it restyles a whole application, which must not be shared with other tests."""
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "HOME": str(tmp_path),
           "XDG_CONFIG_HOME": str(tmp_path / "config"),
           "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}             # the window looks for many programs: not on slow shared folders
    done = subprocess.run([sys.executable, "-X", "faulthandler", "-c", FONT_PROBE], env=env, timeout=600,
                          cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout[-1500:] + done.stderr[-3000:]


FONT_PROBE = """
from PyQt6.QtWidgets import QApplication
import subprocess
import aiov2_ctl as a
from ops_gui import data, look, style

def no_commands(*args, **kwargs):
    raise FileNotFoundError('External commands are disabled here')
subprocess.Popen = no_commands          # or the window asks about nearly two hundred packages, minutes on a busy machine
app = QApplication([])
_, offered, used = look.apply_installer(app, {}, system_font=False)
assert offered and not used and style.FONT_OVERRIDE is None
assert 'Spleen' in look.installer_sheet()
# flipping it under a window that is showing, many times over
window = a.build_installer_window(how=None)
window.setStyleSheet(a.installer_themed_style())
window.show()
for n in range(12):
    on = n % 2 == 0
    assert a.apply_installer_look(app, on, remember=True) == (True, True, on)
    window.setStyleSheet(a.installer_themed_style())
    window.pad_all()
    app.processEvents()
    assert ('Spleen' in look.installer_sheet()) != on
    assert data.load_settings()[look.INSTALLER_FONT_KEY] is on
# remembered from last time when not told
assert look.apply_installer(app, {look.INSTALLER_FONT_KEY: True})[2] is True
assert style.FONT_OVERRIDE == look.system_font_family()
# a font chosen in Settings wins and there is nothing to offer
_, offered, used = look.apply_installer(app, {"font": "DejaVu Sans", look.INSTALLER_FONT_KEY: True})
assert not offered and not used and style.FONT_OVERRIDE == "DejaVu Sans"
window.close()
"""


def test_font_switch_is_hidden_until_offered_and_reports_a_flip(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    window = a.build_installer_window(how=None)
    try:
        assert window.font_switch.isHidden()
        seen = []
        window.offer_font_switch(True, seen.append)
        assert not window.font_switch.isHidden() and window.font_switch.isChecked() and seen == []
        window.font_switch.setChecked(False)
        assert seen == [False]
    finally:
        window.close()
        app.processEvents()


def test_installer_look_without_the_app_is_plain_and_offers_nothing():
    assert a.apply_installer_look(object(), module=lambda name: None) == (False, False, False)


def test_keys_are_coloured_in_looks_without_the_ace_keys(monkeypatch):
    from ops_gui import look, style
    monkeypatch.setattr(style, "DEPTH_CONTROLS", False)
    flat = look.installer_sheet()
    for tone in ("go", "done", "caution"):
        assert f'[aceTone="{tone}"]:enabled' in flat
    assert 'aceTone="back"' not in flat                # going back stays quiet
    monkeypatch.setattr(style, "DEPTH_CONTROLS", True)
    assert "aceTone" not in look.installer_sheet()     # the painted keys colour themselves


def test_long_text_scrolls_in_its_own_panel_and_never_hides_the_keys(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtCore import QPoint
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(a, "plan_package_preview", lambda *_a: {"errors": [], "notes": [], "token": "t"})
    window = a.build_installer_window(how="sudo")

    def settle():
        for _ in range(12):
            app.processEvents()

    def in_view(*keys):
        settle()
        assert window.height() == 440, window.height()          # nothing on the page made the window grow
        for key in keys:
            top = key.mapTo(window, QPoint(0, 0)).y()
            assert key.isVisible() and top >= 0 and top + key.height() <= window.height(), (key.text(), top)
    try:
        window.resize(1280, 440)                                # the uConsole's screen, less a title bar
        window.show()
        window.add_group("full")
        window.message.setText("A long message.\n" * 60)
        in_view(window.next_button)
        window.show_plan("install")
        settle()
        window.preview_generation += 1                          # the real answer is not wanted here
        names = "\n".join(f"Unavailable in local package lists: package-number-{i}" for i in range(60))
        window.show_preview(window.preview_generation, {"errors": [], "notes": names.split("\n"), "token": "t"})
        in_view(window.back_button, window.go_button)
        bar = window.summary_panel.verticalScrollBar()
        assert bar.maximum() > 0 and names in window.plan_summary.text()
        bar.setValue(bar.maximum())
        assert window.plan_summary.mapTo(window.summary_panel.viewport(), QPoint(0, window.plan_summary.height())).y() <= \
            window.summary_panel.viewport().height() + 1        # the last line can be reached
        window.plan_toggle.click()
        in_view(window.back_button, window.go_button)
        window.show_preview(window.preview_generation, {"errors": ["No room for " + names], "notes": []})
        in_view(window.back_button, window.go_button)
        window.stack.setCurrentIndex(2)
        window.done_label.setText("Something failed.\n" * 60)
        in_view(window.again_button, window.close_button)
        window.done_label.setText("Install complete.")
        settle()
        assert window.done_panel.height() >= window.done_label.heightForWidth(window.done_panel.viewport().width())
    finally:
        window.preview_generation += 1
        window.close()
        app.processEvents()
