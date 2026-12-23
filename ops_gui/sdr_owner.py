"""Handing the SDR dongle from one program to another (#549).

The controller decides and does the work (`aiov2_ctl --sdr-owner`). This asks first, with everything that would
stop named in the question, and starts the app's own receivers itself when they are the ones chosen.
"""
import json
import subprocess

CHOICES = (("app", "The app"), ("adsb", "ADS-B"), ("ais", "AIS-catcher"), ("sdrpp", "SDR++"))
NAMES = {"app": "this app", "adsb": "ADS-B (readsb)", "ais": "AIS-catcher", "sdrpp": "SDR++"}
OLD = "Could not ask the controller about the dongle. Update aiov2_ctl and try again."


def is_busy(reason):
    """Whether the no-radio card is there because another program has the dongle."""
    return "busy" in (reason or "").lower()


def shown(text):
    """The controller's status without its closing line about the command."""
    return "\n".join(line for line in (text or "").splitlines() if not line.startswith("Change it with"))


def ask_controller(args, timeout=20, run=subprocess.run):
    """(ok, output) from aiov2_ctl --sdr-owner."""
    try:
        r = run(["aiov2_ctl", "--sdr-owner", *args], text=True, capture_output=True, timeout=timeout)
    except Exception as e:
        return False, str(e)
    return r.returncode == 0, ((r.stdout if r.returncode == 0 else r.stderr or r.stdout) or "").strip()


SOUND = ("SDR++ is silent on Debian 13 until it has its PulseAudio sink. Add that to your SDR++ settings first?\n\n"
         "One module is added and a copy of your settings is kept beside them. Afterwards, pick PulseAudio under Sinks in "
         "SDR++. No leaves your settings alone and still opens it.")


def add_sound(run=subprocess.run):
    """"" once SDR++ has its sink, or what went wrong."""
    try:
        r = run(["aiov2_ctl", "--sdrpp-sound", "--yes"], text=True, capture_output=True, timeout=30)
    except Exception as e:
        return f"SDR++ was not changed: {e}"
    words = (r.stderr or r.stdout or "").strip().splitlines()
    return "" if r.returncode == 0 else words[-1] if words else "SDR++ was not changed."


def read_plan(answer):
    """The controller's plan, or None when it is not one (an older controller)."""
    ok, text = answer
    try:
        plan = json.loads(text) if ok else None
    except ValueError:
        return None
    if not isinstance(plan, dict) or not {"stops", "app", "lines", "after", "problem"} <= set(plan):
        return None
    return plan


def question(owner, plan, ours):
    """What is asked before anything is touched, or "" when there is nothing to ask about."""
    lines = list(plan["lines"])
    if ours and owner != "app":
        lines.insert(0, "Stops the radio in this app.")
    if plan["after"] == "ais":
        lines.append("Starts the AIS decoder in this app.")
    if not lines:
        return ""
    note = "\n\n" + plan["note"] if plan.get("note") else ""
    return f"Give the SDR dongle to {NAMES[owner]}?\n\n" + "\n".join(lines) + note


def choose(win, owner, done=None, ask_with=ask_controller, background=None, sound_with=add_sound):
    """Hand the dongle to `owner`: read what is running, ask, then do it. done() runs at the end, whatever happened."""
    from . import controls
    if background is None:
        from .media import in_background as background
    if getattr(win, "sdr_owner_busy", False):
        win.say("Already changing who has the dongle.")
        return
    win.sdr_owner_busy = True

    def finish(text=""):
        win.sdr_owner_busy = False
        if getattr(win, "_closing", False) is True:
            return
        if text:
            win.say(text, 12)
        if done is not None:
            done()

    def planned(answer):
        if getattr(win, "_closing", False) is True:
            return finish()
        plan = read_plan(answer) if isinstance(answer, tuple) else None
        if plan is None:
            return finish(OLD)
        if plan["problem"]:
            return finish(plan["problem"])
        ours = plan["app"] or radio_on(win, owner)
        text = question(owner, dict(plan, note="") if plan.get("sound") is True else plan, ours)
        if text and not win.ask(text):
            return finish()
        if not text and owner != "app":
            return finish(f"{NAMES[owner]} already has the dongle.")
        sound = plan.get("sound") is True and bool(win.ask(SOUND))
        if ours and owner != "app":
            controls.stop_radio(win)
        if owner != "app" and getattr(win, "auto_rails", None):
            win.auto_rails.discard("SDR")          # leaving a tab must not cut the power under the new owner

        def change():
            # SDR++ reads its settings as it opens, so the sink goes in first.
            wrong.append(sound_with() if sound else "")
            return ask_with([owner, "--yes", "--expected", ",".join(plan["stops"])], 90)

        wrong = []

        def changed(result):
            ok, words = result if isinstance(result, tuple) else (False, str(result))
            if ok:
                more = wrong[0] or ("Pick PulseAudio under Sinks." if sound else "")
                finish("" if plan["after"] else f"{NAMES[owner]} has the dongle now. {more}".rstrip())
            else:
                finish(words.splitlines()[-1] if words else OLD)
            if ok:
                start_ours(win, plan["after"])

        # Only what the question named may be stopped, however long it was left open.
        background(change, changed)

    background(lambda: ask_with([owner, "--json"]), planned)


def radio_on(win, owner=""):
    """Whether this app has a receiver going, other than the decoder that was chosen."""
    from .decoders_panel import holds_receiver
    pages = getattr(win, "pages", None) or {}
    panel = pages.get("SDR")
    if panel is not None and (panel.sdr is not None or panel.starting):
        return True
    # The ADS-B card's own receiver is not the readsb service that "adsb" stands for.
    return any(holds_receiver(card) and (card.spec.key != owner or owner == "adsb")
               for card in getattr(pages.get("Decoders"), "cards", ()))


def start_ours(win, after, later=None, tries=20):
    """Start the app's own receiver, chosen a moment ago, once the app has seen its rail come on."""
    if not after or getattr(win, "_closing", False) is True:
        return
    if later is None:
        from PyQt6.QtCore import QTimer
        later = QTimer.singleShot
    if tries and ((win.snap or {}).get("rails") or {}).get("SDR") == "off":
        later(500, lambda: start_ours(win, after, later, tries - 1))
        return
    if after == "app":
        def radio():
            panel = win.pages.get("SDR")
            if panel is not None and panel.sdr is None:
                panel.retry()
        win.open_tab("SDR", radio)
    elif after == "ais":
        def decoder():
            for card in getattr(win.pages.get("Decoders"), "cards", ()):
                if card.spec.key == "ais" and not card.running():
                    card.toggle()
        win.open_tab("Decoders", decoder)


def pick(win, done=None):
    """The choice as a menu, for the button on the busy card."""
    from . import dialogs
    owner = dialogs.menu(win, CHOICES, "SDR dongle", "Who should have the dongle?")
    if owner:
        choose(win, owner, done)
