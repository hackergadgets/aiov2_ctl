"""The CM5's fan curve in Settings > Power (#546).

The controller owns the curves and the config.txt edit (`aiov2_ctl --fan`). This shows what it says, asks with its
own words for the change, and runs it as root only on a yes. Nothing here is guessed when it cannot be read.
"""
import re
import subprocess

from .updates import PROGRAM

PKEXEC = "/usr/bin/pkexec"
CURVES = (("normal", "Normal"), ("cool", "Cool"))
NOT_YET = "Nothing has been changed."                 # the controller's line under a change it only showed
HINT = ("Cool starts the fan earlier and reaches full speed sooner. Normal is Raspberry Pi's own settings. Choosing one "
        "shows the exact change to config.txt and asks first.")


def curve(status):
    """'normal' or 'cool' from the controller's status, or '' when there is nothing here to choose."""
    found = re.search(r"^Curve:\s+(normal|cool)\s*$", status or "", re.M)
    return found[1] if found else ""


def shown(status):
    """The status for the card. An older controller answers an unknown command with its help."""
    status = re.sub(r" {2,}", " ", (status or "").strip())
    return "Update aiov2_ctl to set the fan here." if "Use --help" in status else status


def question(change):
    """What is asked: the controller's own account of the change, the settings two to a line so they fit."""
    lines, settings = [], []
    for line in change.split(NOT_YET)[0].strip().splitlines():
        if re.match(r"Curve:|Fan:", line):         # the card says both, and the question has to fit
            continue
        if line.startswith("  dtparam="):
            settings.append(line.strip())
            if len(settings) == 2:
                lines.append("  " + "  ".join(settings))
                settings = []
        else:
            lines.append(line)
    return "\n".join(lines + ["  " + "  ".join(settings)] * bool(settings)).strip() + (
        "\n\nconfig.txt is backed up first. Your system may ask for your password, and it takes effect after a restart. "
        "Make this change?")


def ask_controller(args, timeout=20, run=subprocess.run):
    """(ok, words) from aiov2_ctl --fan."""
    lead = [PKEXEC, PROGRAM] if "--yes" in args else ["aiov2_ctl"]
    try:
        r = run([*lead, "--fan", *args], text=True, capture_output=True, timeout=timeout)
    except Exception as e:
        return False, str(e)
    if lead[0] == PKEXEC and r.returncode in (126, 127):
        return False, "The fan was not changed: authorisation was cancelled or refused."
    return r.returncode == 0, ((r.stdout if r.returncode == 0 else r.stderr or r.stdout) or "").strip()


def confirmed(win, text):
    from . import dialogs
    return dialogs.confirm(win, text, "Fan curve", text_width=860)


def choose(win, want, done, ask_with=ask_controller, background=None):
    """Show the change, ask, and make it. done() runs at the end, whatever happened."""
    if background is None:
        from .media import in_background as background

    def finish(text=""):
        if getattr(win, "_closing", False) is True:
            return
        if text:
            win.say(text, 12)
        done()

    def planned(answer):
        ok, words = answer if isinstance(answer, tuple) else (False, str(answer))
        if getattr(win, "_closing", False) is True:
            return
        if not ok or NOT_YET not in words:             # refused, or already that curve: its last line says which
            finish(shown(words).splitlines()[-1] if words else "Could not ask the controller about the fan.")
        elif confirmed(win, question(words)):
            background(lambda: ask_with([want, "--yes"], 120), changed)
        else:
            finish()

    def changed(answer):
        ok, words = answer if isinstance(answer, tuple) else (False, str(answer))
        finish(words.splitlines()[-1] if words else "The fan was not changed.")
        if ok and hasattr(win, "activity"):
            win.activity.add(f"fan curve {want}")

    background(lambda: ask_with([want]), planned)


def build(win, layout, choices, setting, label, ask_with=ask_controller, background=None):
    """Fill a Settings card. Returns refresh(), which reads the fan off the GUI thread."""
    if background is None:
        from .media import in_background as background
    busy = []
    text = label("Checking...")
    layout.addWidget(text)

    def pressed(want):
        mark(None)                                     # the held button follows the controller, not the press
        if not busy:
            busy.append(True)
            choose(win, want, chosen, ask_with, background)

    def chosen():
        busy.clear()
        refresh()

    row, buttons = choices(CURVES, pressed)
    line = setting(layout, "Fan curve", HINT, row)
    line.setVisible(False)
    state = {"curve": ""}

    def mark(now):
        state["curve"] = state["curve"] if now is None else now
        for name, b in buttons.items():
            b.setChecked(name == state["curve"])

    def read(answer):
        busy.clear()
        if getattr(win, "_closing", False) is True:
            return
        words = shown(answer[1]) if isinstance(answer, tuple) else ""
        text.setText(words or "The fan could not be read.")
        mark(curve(words))
        line.setVisible(bool(state["curve"]))           # a CM4, a fan set by hand or no answer: the words say why

    def refresh():
        if not busy:
            busy.append(True)
            background(lambda: ask_with([]), read)

    return refresh
