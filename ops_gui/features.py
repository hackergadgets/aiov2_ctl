"""Settings > Features: what the installer has put on this uConsole, and adding or removing one feature.

Everything here is plain data in, plain data out. The list comes from `aiov2_ctl --features --json`, and a change
is made by the same installer the command line uses (`aiov2_ctl --install --only KEY` or `--uninstall --only KEY`),
so this page cannot disagree with it about what a feature is."""
import json
import math
import re
import time
from pathlib import Path
from typing import Literal, TypedDict, cast

# The installer writes how its last privileged run ended here (see aiov2_ctl INSTALL_RESULT_PATH). Reading it
# lets this page report a result from fact rather than from matching the words the installer printed (#266).
RESULT_PATH = "/usr/local/share/aiov2_ctl/install-result.json"
RESULT_VERSION = 1

REPORT_ARGS = ["aiov2_ctl", "--features", "--json"]
OLD_CLI = ("This needs a newer aiov2_ctl: the installed one cannot list its features for the app. "
           "Update it with: aiov2_ctl --update")
UPDATE_ARGV = ["x-terminal-emulator", "-e", "aiov2_ctl --update"]
UNFINISHED = ("The last update was not finished: the new version is in place but its installer has not finished, so "
              "some of it is not set up. Update finishes it.")
PULLED = ("A newer version is in the checkout than the one installed: it was fetched there but never put in "
          "place, so this computer is still running the old one. Update puts it in place.")


def update_note(pending):
    """What Settings says about an update that has something left to do: '' when nothing has."""
    return {"program": PULLED, "installer": UNFINISHED}.get(pending, "")
UPDATE_HELP = ("An update brings the controller, the tray and this app up to date together. It keeps to the "
               "features you have and never switches a rail. Stable is the tested version; beta gets changes "
               "first. Restart this app afterwards to use the new version.")
CHANNEL_ARGS = ["aiov2_ctl", "--channel", "--json"]
CHANNEL_WAIT = "Checking for updates..."
CHANNEL_OLD = "Channels need a newer aiov2_ctl. Update first."
# Features this page will not remove, and why. Removing the app from inside the app would pull the folder it is
# running from out from under it.
KEPT = {
    "app": "This is the app you are looking at. To remove it, close it and run: sudo aiov2_ctl --uninstall --only app",
}
FIELDS = ("key", "title", "summary", "required", "installed", "missing", "adds", "removes", "hardware",
          "hardware_found")

# The three tiers, in the order they are shown. aiov2_ctl reports a `tier` per feature from report version 2
# on; `tier` is not one of the FIELDS a row must carry, so an older aiov2_ctl (no `tier`) still parses, and we
# fall back to the installer's own rule. That rule needs the `default` flag to tell recommended from optional,
# and an old report does not carry it, so a feature with neither `tier` nor `default` lands under Optional.
TIER_ORDER = ("required", "recommended", "optional")
TIER_TITLES = {"required": "Required", "recommended": "Recommended", "optional": "Optional"}
TIER_NOTES = {
    "required": "Always installed. Everything else needs these, so they have no Remove.",
    "recommended": "The usual set, installed by default.",
    "optional": "Installed only if you add them.",
}


def row_tier(row):
    """'required', 'recommended' or 'optional' for a feature report row, falling back to the installer's own
    rule when the row predates the `tier` field."""
    tier = row.get("tier")
    if tier in TIER_ORDER:
        return tier
    if row.get("required"):
        return "required"
    return "recommended" if row.get("default") else "optional"


def by_tier(rows):
    """Feature rows grouped required, then recommended, then optional; order kept within each tier."""
    rank = {t: i for i, t in enumerate(TIER_ORDER)}
    return sorted(rows, key=lambda r: rank[row_tier(r)])


def parse_report(text):
    """The report as {'root': 'sudo' | 'pkexec' | None, 'features': [row]}, or None when the text is not one
    (an older aiov2_ctl prints its usage instead)."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("features"), list):
        return None
    rows = []
    for row in data["features"]:
        if not isinstance(row, dict) or not all(k in row for k in FIELDS) or not isinstance(row["key"], str):
            return None
        rows.append(row)
    root = data.get("root")
    unfinished = data.get("unfinished") is True
    pending = data.get("pending")
    if pending not in ("program", "installer"):         # an aiov2_ctl from before `pending` says only yes or no
        pending = "installer" if unfinished else ""
    return {"root": root if root in ("sudo", "pkexec") else None, "features": rows,
            "unfinished": unfinished or bool(pending), "pending": pending}


def titles(report):
    return {row["key"]: row["title"] for row in report["features"]}


def reconcile(rows, switches):
    """Feature rows with `installed` made to agree with the per-user switch files the app reads for itself (the
    Ghost hunt, IGA and Wi-Fi+ tabs). The features report and the app's own tab both key off the same switch
    file, so when the report is a moment stale, or a switch was written since it was read, the two can disagree
    and a tab show with no matching 'installed' on this list. The switch file is what the tab follows, so it
    wins here: the list, the switch file and the live tab then all say the same thing. `switches` is {feature
    key: switch present}; a key that is not a switch-backed feature is left exactly as the report had it."""
    switches = switches or {}
    out = []
    for row in rows:
        if row.get("key") in switches:
            row = dict(row, installed=bool(switches[row["key"]]))
        out.append(row)
    return out


QUIET_KEYS = ("wifi-active",)       # opt-in, deliberately unadvertised features: never on the normal Features
                                    # list. They are turned on or off by their own discreet control, not here.


def visible(rows):
    """The feature rows the normal Features list shows: the quiet, opt-in ones (QUIET_KEYS) are left off it and
    managed by their own control, so the list never advertises them whether they are on or off."""
    return [row for row in rows if row.get("key") not in QUIET_KEYS]


def state_text(row):
    """A few words on where a feature stands."""
    if row.get("installation") == "partly":
        words = "Partly installed"
    elif row.get("wanted") and row.get("installation") == "yes" and row.get("usable") is False:
        words = "Installed, prerequisites incomplete"
    elif row.get("wanted") and row.get("installation") == "no":
        words = "Requested, not installed"
    else:
        words = "Installed" if row["installed"] else "Not installed"
    if row.get("missing"):
        words += ", missing: " + ", ".join(row["missing"])
    if row.get("prerequisites_missing"):
        words += ". Needs: " + ", ".join(row["prerequisites_missing"])
    if row["hardware"] and row["hardware_found"] is False:
        words += f". {row['hardware'][:1].upper()}{row['hardware'][1:]} not found now"
    return words + "."


def action(row):
    """'add', 'remove' or None: what this page offers for a feature."""
    if not row["installed"] or (row.get("wanted") and row.get("usable") is False):
        return "add"
    if row["required"] or row["key"] in KEPT:
        return None
    return "remove"


def kept_reason(row):
    """Why an installed feature has no Remove button, or ''."""
    if not row["installed"]:
        return ""
    if row["required"]:
        return "Always installed: everything else needs it."
    return KEPT.get(row["key"], "")


def _names(keys, names):
    return ", ".join(names.get(k, k) for k in keys)


def confirm_text(row, names, what):
    """What the person is asked before a change, saying everything it brings or takes with it."""
    if what == "add":
        text = f"Add {row['title']}?"
        if row["adds"]:
            text += f"\n\nThis also adds what it needs: {_names(row['adds'], names)}."
        if row["hardware"] and row["hardware_found"] is False:
            text += f"\n\n{row['hardware'][:1].upper()}{row['hardware'][1:]} was not found just now, so it may not work yet."
        return text
    text = f"Remove {row['title']}?"
    if row["removes"]:
        text += f"\n\nThis also removes what cannot work without it: {_names(row['removes'], names)}."
    return text + "\n\nPackages, rails and your saved settings are left as they are."


def change_arguments(what, key, downloads=()):
    """`downloads` are the big ones already agreed to, each by its own question."""
    allow = ["--allow-download", ",".join(downloads)] if downloads and what == "add" else []
    return ["--install" if what == "add" else "--uninstall", "--only", key, *allow, "--yes"]


def change_argv(root, what, key, program="/usr/local/bin/aiov2_ctl", downloads=()):
    """The command that makes the change as root, or None when this page has no way to get root."""
    if what not in ("add", "remove") or root not in ("sudo", "pkexec"):
        return None
    lead = ["sudo", "-n"] if root == "sudo" else ["pkexec"]
    return [*lead, program, *change_arguments(what, key, downloads)]


def command_text(what, key):
    """The same change as a person would type it."""
    return "sudo aiov2_ctl " + " ".join(change_arguments(what, key)[:-1])


def left_out(output):
    """True when the installer's result list says a feature was not installed (its package is not in this
    system's package sources, or there is no checkout to run the app from). The installer still ends well."""
    return bool(re.search(r"(?m)^\s+\S+\s+not installed: ", output or ""))


class InstallResult(TypedDict):
    version: int
    phase: Literal["install", "update", "remove"]
    outcome: Literal["ok", "partial", "failed"]
    changed: list[str]
    failed: list[str]
    left: list[str]
    features: list[str]
    restart: bool
    started: float
    finished: float


class InvalidResult(TypedDict):
    outcome: Literal["invalid"]


def read_result_record(path: str | Path = RESULT_PATH, started: float | None = None, *,
                       feature: str | None = None) -> InstallResult | InvalidResult | None:
    """Only missing or earlier records allow the legacy exit-code fallback for a running job.

    Keep an invalid result distinct from a recordless run. Otherwise even a torn
    failure report can be presented as success when the wrapper exits zero.
    """
    invalid: InvalidResult | None = {"outcome": "invalid"} if started is not None or feature is not None else None

    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("duplicate result field")
        return fields

    from ops_agent.persistence import regular_file_opener

    limit = 1024 * 1024
    try:
        with open(path, "rb", opener=regular_file_opener) as f:
            raw = f.read(limit + 1)
        if len(raw) > limit:
            return invalid
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        return invalid
    if not isinstance(data, dict):
        return invalid
    began, finished = data.get("started"), data.get("finished")
    if not all(type(t) is int or (isinstance(t, float) and math.isfinite(t)) for t in (began, finished)):
        return invalid
    if started is not None and began < started:
        return None
    if (not 0 <= began <= finished <= time.time()
            or type(data.get("version")) is not int or data["version"] != RESULT_VERSION
            or data.get("phase") not in ("install", "update", "remove") or type(data.get("restart")) is not bool):
        return invalid
    for field in ("changed", "failed", "left", "features"):
        if not isinstance(data.get(field), list) or not all(isinstance(key, str) and key for key in data[field]):
            return invalid
    expected = "failed" if data["failed"] else "partial" if data["left"] else "ok"
    # Another job can replace the shared result between process exit and this read.
    if feature is not None and feature not in data["features"]:
        return invalid
    return cast(InstallResult, data) if data.get("outcome") == expected else invalid


def result_text(what, title, code, left=False, record=None):
    """One line on how a change ended. 126 and 127 are what pkexec gives when the password box is dismissed or
    refused. With a `record` the outcome comes from fact; without one `left` is left_out() of what the installer
    said, kept for older controllers that write no record."""
    verb = "Adding" if what == "add" else "Removing"
    done = "added" if what == "add" else "removed"
    if record is not None and (record.get("outcome") == "invalid" or code in (None, 126, 127)):
        return f"{verb} {title}: could not confirm the result. It is not certain what changed. Check the feature list."
    if code in (126, 127):
        return f"{verb} {title} was not allowed, so nothing was changed."
    if code is None:
        return f"{verb} {title} could not be started."
    phase = "install" if what == "add" else "remove"
    if record is not None and record.get("phase", phase) != phase:
        return f"{verb} {title}: the record was for a different operation. Check the feature list."
    if record is not None and (code == 0 or record.get("outcome") == "failed"):
        outcome = record.get("outcome")
        if outcome == "ok":
            return f"{title} {done}."
        if outcome == "partial":
            return f"{title}: not everything could be installed. What the installer said is below."
        return f"{verb} {title} did not finish. What it said is below."
    if code == 0 and what == "add" and left:
        return f"{title}: not everything could be installed. What the installer said is below."
    if code == 0:
        return f"{title} {done}."
    if what == "add":
        # No record from this controller and a non-zero exit: whether anything was changed cannot be read off
        # the exit code, so say so rather than guess (#266).
        return f"Adding {title} did not finish (exit {code}), so it is not certain what changed. What it said is below."
    return f"{verb} {title} did not finish (exit {code}). What it said is below."


def parse_channel(text):
    """What `aiov2_ctl --channel --json` said, or None when the text is not that (an older aiov2_ctl, or it
    could not say where it was installed from)."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("channels"), list) or not isinstance(data.get("branch"), str):
        return None
    channels = []
    for ch in data["channels"]:
        if not isinstance(ch, dict) or not isinstance(ch.get("name"), str):
            return None
        channels.append({"name": ch["name"], "available": ch.get("available") is True,
                         "current": ch.get("current") is True})
    incoming = data.get("incoming")
    if not isinstance(incoming, list) or not all(isinstance(x, str) for x in incoming):
        incoming = None
    channel = data.get("channel")
    root = data.get("root")
    link = data.get("link")
    target = data.get("target")
    return {"target": target if isinstance(target, str) and re.fullmatch("[0-9a-f]{40}", target) else None,
            "channel": channel if isinstance(channel, str) else None, "branch": data["branch"],
            "channels": channels, "incoming": incoming, "root": root if root in ("sudo", "pkexec") else None,
            "latest": data.get("latest") if isinstance(data.get("latest"), str) else "",
            "link": link if isinstance(link, str) else None,
            "error": data.get("error") if isinstance(data.get("error"), str) else ""}


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def channel_text(ch):
    """One line: the channel, and whether anything is waiting."""
    where = f"Channel: {ch['channel']}." if ch["channel"] else f"On its own branch, {ch['branch']}, not a channel."
    if ch["error"]:
        return f"{where} {ch['error']}"
    if ch["incoming"] is None:
        return where
    n = len(ch["incoming"])
    return f"{where} " + ("Up to date." if n == 0 else waiting_text(n) + ".")


def waiting_text(n):
    """How much is waiting, without the full stop. Past 50 a count says nothing."""
    return "An update is ready" if n > 50 else f"{_plural(n, 'change')} waiting"


def incoming_text(ch, limit=6):
    """The waiting changes, newest first, or ''."""
    lines = ch["incoming"] or []
    shown = [line.split(" ", 1)[-1] for line in lines[:limit]]     # without the commit's short name
    if len(lines) > limit:
        shown.append(f"and {len(lines) - limit} more")
    return "\n".join(shown)


def newest_text(ch):
    """When the newest waiting change was, or '' when it is not known or nothing waits."""
    if ch and ch.get("latest") and ch.get("incoming"):
        return f"Newest change: {ch['latest']}."
    return ""


def repo_link(ch):
    """The web address to view the incoming changes, or '' when origin is not a GitHub remote."""
    return (ch.get("link") if ch else None) or ""


def link_html(ch, text="View the changes in the repository"):
    """An HTML link to the changes on the web for a QLabel, or '' when there is nothing to link to."""
    url = repo_link(ch)
    return f'<a href="{url}">{text}</a>' if url else ""


def can_update(ch, unfinished, seen=False):
    """True when the Update button has something to do. With no channel report it is usable only once aiov2_ctl
    has answered (`seen`) and turned out too old to give one, since updating is how it gets channels. While the
    answer is still on its way the button stays off: pressed then, the page would not yet know how to get root."""
    if unfinished:
        return True
    if ch is None:
        return bool(seen)
    return bool(ch["incoming"])


def update_notice(ch, dismissed="", busy=False):
    """The pop-up that offers an update: {'id', 'title', 'body'}, or None when there is nothing to offer. `id`
    is the newest change waiting, so a notice dismissed once stays away until something newer arrives."""
    if busy or not ch or not ch["incoming"]:
        return None
    words = ch["incoming"][0].split()
    if not words or words[0] == (dismissed or ""):
        return None
    where = f" on the {ch['channel']} channel" if ch["channel"] else ""
    return {"id": words[0], "title": "Update available",
            "body": f"{waiting_text(len(ch['incoming']))}{where}."}


def other_channel(ch):
    """The channel the switch button offers, as {'name', 'available'}, or None (not on a channel, so there is
    nothing to switch from)."""
    if not ch or not ch["channel"]:
        return None
    for c in ch["channels"]:
        if not c["current"]:
            return {"name": c["name"], "available": c["available"]}
    return None


def switch_note(ch):
    """Why the switch button is off, or ''."""
    other = other_channel(ch)
    if other and not other["available"] and not ch["error"]:
        return f"There is no {other['name']} channel yet."
    return ""


def job_confirm_text(what, ch=None, name=""):
    """What the person is asked before an update or a switch."""
    if what == "switch":
        text = f"Switch to the {name} channel?\n\n"
        text += ("Beta gets changes first, before they are well tested. It also turns on saving a crash report "
                 "on this uConsole if the app crashes: nothing is sent, and you can turn it off in Settings, "
                 "Debug. " if name == "beta"
                 else "This goes back to the tested version, which is older. What beta set up is not removed. ")
        return text + "The controller, the tray and this app change together, and the features you have are kept."
    text = ("Save your work first. After installation, choose Restart Ops to load the changes "
            "or Later to keep working. Your uConsole stays on.")
    if ch and ch.get("incoming"):
        text += "\n\nChanges in this update"
    if ch:
        parts = []
        if ch.get("target"):
            parts.append("Reviewed commit " + ch["target"][:12])
        newest = newest_text(ch)
        if newest:
            parts.append(newest)
        waiting = incoming_text(ch)
        if waiting:
            parts.append(waiting)
        link = repo_link(ch)
        if link:
            parts.append(f"View the changes in the repository:\n{link}")
        if parts:
            text += "\n\n" + "\n\n".join(parts)
    return text + "\n\nThe controller, the tray and this app update together. The features you have are kept."


def job_root(ch, report):
    """How an update or a switch gets root: 'sudo', 'pkexec' or None. Either report says; the channel report is
    asked first because its buttons can be pressed before the features report has arrived."""
    for source in (ch, report):
        if source and source.get("root"):
            return source["root"]
    return None


def job_argv(what, name="", terminal=False):
    """The command for an update or a switch. Run as the user: aiov2_ctl asks for root itself, once. In a
    terminal it shows what is coming and asks there; run by this app the question was asked here, so --yes."""
    words = ["aiov2_ctl", "--update"] if what == "update" else ["aiov2_ctl", "--channel", name]
    if terminal:
        return ["x-terminal-emulator", "-e", " ".join(words)]
    return [*words, "--yes"]


def reviewed_job_argv(what, name, ch, report):
    """Return the command and whether the terminal must handle confirmation."""
    target = (ch or {}).get("target")
    terminal = job_root(ch, report) is None
    if what == "update":
        # Older controllers cannot bind an unattended update to this preview.
        if not isinstance(target, str) or not re.fullmatch("[0-9a-f]{40}", target):
            terminal = True
        if not terminal:
            return [*job_argv(what), "--expected-target", target], False
    return job_argv(what, name, terminal=terminal), terminal


def job_start_text(what, name=""):
    return "Updating... this can take a few minutes." if what == "update" else f"Switching to {name}... this can take a few minutes."


def restart_required(code, record):
    """Only a completed update with a fresh installer record may offer a relaunch."""
    return (code == 0 and isinstance(record, dict) and record.get("phase") in ("update", "install")
            and record.get("outcome") == "ok" and record.get("restart") is True
            and record.get("failed") == [] and record.get("left") == [])


def job_result_text(what, name, code, record=None, output=""):
    """Describe the recorded result, or the limits of an older recordless update."""
    if what == "update" and code == 0 and record is None:
        # A no-op writes no result. Accept only the controller's complete status lines,
        # allowing its optional local migration notice after the final line.
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        if lines and lines[-1].startswith("Meshtastic: "):
            lines.pop()
        if lines == ["Already up to date."] or lines[-2:] == ["Nothing new to fetch.", "Already up to date."]:
            return "Already up to date. No restart needed."
    doing = "The update" if what == "update" else f"The switch to {name}"
    done = "Updated." if what == "update" else f"Now on the {name} channel."
    if record is not None and record.get("outcome") == "invalid":
        return f"{doing} produced an unreadable or inconsistent result. It is not certain what changed. Check the log."
    # Older updaters wrote a success record after copying core, before the second
    # install. That record cannot overrule a failed or interrupted supervisor.
    if record is not None and record.get("phase", "update") in ("update", "install") and (
            code == 0 or record.get("outcome") == "failed"):
        outcome = record.get("outcome")
        if outcome == "ok":
            if restart_required(code, record):
                return done + " Restart the app to load the new version. Choose Restart Ops when you are ready."
            if record.get("restart") is False and not record.get("failed") and not record.get("left"):
                return done + " No restart needed."
            return done + " Check the install details before restarting Ops."
        if outcome == "partial":
            return "Not everything could be installed. Review the details below before trying again."
        if record.get("failed") == ["wikipics"] and what == "update":
            return ("The update did not finish setting up Wiki pictures. Check the details below, then retry "
                    "Update. Pictures that pass verification will be reused.")
        return f"{doing} did not finish. What it said is below."
    if code is None:
        return f"{doing} could not be started or ended without an exit status. Check the log."
    missing = " No final install record was available, so it is not certain what changed."
    if code in (126, 127):
        return f"{doing} hit a permissions error." + missing
    if code == 0:
        return f"{doing} reported success." + missing
    return f"{doing} did not finish (exit {code})." + missing + " What it said is below."


def restart_argv(python):
    """Start this app again, a moment after this one has gone."""
    return ["sh", "-c", 'sleep 1; exec "$0" -m ops_gui', python]


def tail(text, lines=40):
    """The end of a long output, which is where the result is."""
    rows = (text or "").strip().splitlines()
    return "\n".join(rows[-lines:])

