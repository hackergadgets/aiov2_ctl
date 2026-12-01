"""Settings > Features package notes and Settings > Updates: a feature's packages and the system's own updates.

Plain data in, plain data out. The counts come from `aiov2_ctl --features --json`, the system updates from
`aiov2_ctl --system-updates --json`, and every change is the command line's own command run as root, so nothing
here decides anything the command line does not. Nothing runs unless a button is pressed; the only network
contact is apt itself, for refresh, update and install."""
import json
import re

PROGRAM = "/usr/local/bin/aiov2_ctl"
SYSTEM_ARGS = ["aiov2_ctl", "--system-updates", "--json"]
SYSTEM_WAIT = "Looking at the package lists..."
SYSTEM_OLD = "System updates need a newer aiov2_ctl. Update it first."
NOT_AVAILABLE = "System updates are not available here: no apt, or the package lists cannot be read."
ON_BATTERY = ("On battery, so updates are not installed: a system upgrade that stops half way on a flat battery is "
              "worse than waiting. Plug in the charger.")
REFRESH_HELP = ("Fetches fresh package lists. This is the one step that contacts the package servers; nothing "
                "is installed.")
UPDATES_HELP = ("Read from the package lists already on this uConsole: nothing is fetched until you refresh, and "
                "nothing is installed until you press Install. No rail is switched. Nothing updates by itself.")
NO_ROOT = "This app cannot get root here. Run in a terminal: "


def _lead(root):
    return {"sudo": ["sudo", "-n"], "pkexec": ["pkexec"]}.get(root)


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


# ---- one feature's packages ----------------------------------------------------------------------------------

def counts(row):
    """(missing, upgradable) from a features report row: (0, 0) when the report did not count them."""
    def n(key):
        v = row.get(key)
        return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0
    return n("packages_missing"), n("packages_upgradable")


def package_note(row):
    """'2 updates', '1 missing', '2 updates, 1 missing' or '' for an installed feature."""
    if not row.get("installed"):
        return ""
    missing, upgradable = counts(row)
    words = []
    if upgradable:
        words.append(_plural(upgradable, "update"))
    if missing:
        words.append(f"{missing} missing")
    return ", ".join(words)


def can_update(row):
    return bool(package_note(row))


def feature_update_words(key):
    return ["--features", "update", key, "--yes"]


def feature_update_argv(root, key, program=PROGRAM):
    lead = _lead(root)
    return None if lead is None else [*lead, program, *feature_update_words(key)]


def feature_update_command(key):
    return f"sudo aiov2_ctl --features update {key}"


def feature_update_confirm(row):
    return (f"Update the packages of {row['title']} ({package_note(row)})?\n\n"
            "apt downloads the listed packages and dependencies from the package servers. No rail "
            "is switched.")


def feature_update_result(title, code):
    if code == 0:
        return f"{title}: packages updated."
    if code in (126, 127):
        return f"Updating {title} was not allowed, so nothing was changed."
    if code is None:
        return f"Updating {title} could not be started."
    return f"Updating {title} did not finish (exit {code}). What apt said is below."


REFRESH_WORDS = ["--features", "refresh", "--yes"]
REFRESH_COMMAND = "sudo aiov2_ctl --features refresh"
REFRESH_CONFIRM = "Refresh the package lists?\n\nThis contacts the package servers. Nothing is installed."


def refresh_argv(root, program=PROGRAM):
    lead = _lead(root)
    return None if lead is None else [*lead, program, *REFRESH_WORDS]


def refresh_result(code):
    if code == 0:
        return "Package lists refreshed."
    if code in (126, 127):
        return "Refreshing was not allowed, so nothing was changed."
    if code is None:
        return "Refreshing could not be started."
    return f"Refreshing did not finish (exit {code}). What apt said is below."


# ---- system updates ------------------------------------------------------------------------------------------

def parse_system(text):
    """What `aiov2_ctl --system-updates --json` said, or None when the text is not that (an older aiov2_ctl)."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("available"), bool):
        return None
    pkgs = []
    for p in data.get("packages") or []:
        if not isinstance(p, dict) or not isinstance(p.get("name"), str):
            return None
        pkgs.append({"name": p["name"], "from": str(p.get("from", "")), "to": str(p.get("to", "")),
                     "restart": p.get("restart") is True})
    full = data.get("full") if isinstance(data.get("full"), dict) else None
    if full:
        full = {k: [x for x in full.get(k) or [] if isinstance(x, str)]
                for k in ("kept_back", "install", "remove", "restart")}
    lists = data.get("lists") if isinstance(data.get("lists"), dict) else {}
    age = lists.get("age")
    return {"available": data["available"], "packages": pkgs, "count": len(pkgs),
            "restart": [p["name"] for p in pkgs if p["restart"]], "full": full,
            "reboot_required": data.get("reboot_required") is True, "on_battery": data.get("on_battery"),
            "lists_present": lists.get("present") is True,
            "lists_age": age if isinstance(age, int) and not isinstance(age, bool) else None}


def age_text(seconds):
    if seconds is None:
        return "never fetched"
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            return f"{_plural(seconds // size, word)} old"
    return "just fetched"


def lists_text(rep):
    if not rep or not rep["lists_present"]:
        return "The package lists have never been fetched. Refresh them first."
    text = f"Package lists: {age_text(rep['lists_age'])}."
    if rep["lists_age"] is not None and rep["lists_age"] >= 7 * 86400:
        text += " Refresh them to see what is new."
    return text


def summary_text(rep):
    """The bold line of the System updates card."""
    if rep is None:
        return SYSTEM_OLD
    if not rep["available"]:
        return NOT_AVAILABLE
    if not rep["count"]:
        return "No system updates waiting."
    return f"{_plural(rep['count'], 'system update')} waiting."


def list_text(rep, limit=12):
    """The waiting packages, one a line, with the ones that need a restart marked."""
    if not rep or not rep["available"]:
        return ""
    lines = [f"{p['name']}  {p['from']} -> {p['to']}" + ("  (needs a restart)" if p["restart"] else "")
             for p in rep["packages"][:limit]]
    if rep["count"] > limit:
        lines.append(f"and {rep['count'] - limit} more")
    return "\n".join(lines)


def restart_warning(rep):
    """What says a restart will be needed, or ''."""
    if not rep or not rep["available"]:
        return ""
    words = []
    if rep["restart"]:
        words.append("Needs a restart afterwards: " + ", ".join(rep["restart"]) + " (kernel, firmware or bootloader).")
    if rep["reboot_required"]:
        words.append("A restart is already needed for updates installed earlier.")
    return " ".join(words)


def held_back_text(rep):
    """What a full upgrade would do on top, shown so nothing happens silently. The button does a plain upgrade."""
    full = rep and rep["available"] and rep["full"]
    if not full or not (full["kept_back"] or full["install"] or full["remove"]):
        return ""
    parts = []
    if full["kept_back"]:
        parts.append(f"{_plural(len(full['kept_back']), 'package')} held back")
    if full["install"]:
        parts.append(f"{len(full['install'])} new")
    if full["remove"]:
        parts.append("would remove " + ", ".join(full["remove"]))
    return ("A full upgrade would do more (" + "; ".join(parts) + "). It is not done from here: run "
            "sudo aiov2_ctl --system-updates apply --full in a terminal to see and choose it.")


def battery_note(rep):
    return ON_BATTERY if rep and rep["on_battery"] is True else ""


def install_block_reason(rep, busy=False, checked=False):
    if busy:
        return "Another update or package task is running."
    if rep is None:
        return "Update report unavailable." if checked else "Checking for updates…"
    if not rep["available"]:
        return "Package information unavailable."
    if not rep["count"]:
        return "No updates to install."
    if rep["on_battery"] is True:
        return "Connect the charger to install."
    return ""


def can_install(rep, busy=False):
    return not install_block_reason(rep, busy)


INSTALL_WORDS = ["--system-updates", "apply", "--yes"]
INSTALL_COMMAND = "sudo aiov2_ctl --system-updates apply"


def install_argv(root, program=PROGRAM):
    """A plain upgrade as root. Never --full and never --on-battery from here."""
    lead = _lead(root)
    return None if lead is None else [*lead, program, *INSTALL_WORDS]


def install_confirm(rep):
    text = f"Install {_plural(rep['count'], 'system update')}?\n\napt downloads them from the package servers."
    warn = restart_warning(rep)
    if warn:
        text += "\n\n" + warn
    return text + "\n\nKeep the charger plugged in until it ends."


def restart_after(output):
    """True or False from the 'Restart needed:' line the command ends with, None when it has none."""
    found = re.findall(r"(?m)^Restart needed: (yes|no)\b", output or "")
    return None if not found else found[-1] == "yes"


def install_result(code, output=""):
    """The result line at the end of the job."""
    restart = restart_after(output)
    if code == 0:
        return "Updates installed." + (" Restart the uConsole to finish." if restart else
                                       " No restart needed." if restart is False else "")
    if code in (126, 127):
        return "Installing updates was not allowed, so nothing was changed."
    if code is None:
        return "Installing updates could not be started."
    if "Refused: this uConsole is on battery" in (output or ""):
        return ON_BATTERY
    return f"Installing updates did not finish (exit {code}). What apt said is above." + (
        " Restart the uConsole before using it." if restart else "")

