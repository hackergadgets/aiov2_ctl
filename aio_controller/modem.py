"""--modem: get online over a 4G modem through ModemManager and NetworkManager, with Wi-Fi kept first (#548).

Nothing here switches a pin. The ClockworkPi 4G card is powered through pins the AIO v2 uses for its LoRa radio, so
its power-on steps are explained and always refused. ModemManager also reports the IMEI, SIM and phone number: only
the fields named in modem_facts are ever read out of its answer.
"""
from collections.abc import Callable, Sequence
from typing import Any
import json
import os
import re
import shutil
import subprocess
import sys
from .install import hardware_facts
from .status import RADIO_SILENCE_PATH

ModemRunner = Callable[[Sequence[str], float], tuple[int, str, str]]

MODEM_CONNECTION = "aiov2-modem"
MODEM_METRIC = 700                          # NetworkManager gives Ethernet 100 and Wi-Fi 600. Lower goes first
MODEM_PROGRAMS = (("mmcli", "modemmanager"), ("nmcli", "network-manager"))
MODEM_WIKI = "https://github.com/clockworkpi/uConsole/wiki/How-to-use-the-4G-extension"
MODEM_STATES = {"failed": "not working", "unknown": "not known", "initializing": "starting", "locked": "locked",
                "disabled": "off", "disabling": "switching off", "enabling": "switching on",
                "enabled": "on, no network yet", "searching": "looking for a network",
                "registered": "ready to connect", "disconnecting": "disconnecting", "connecting": "connecting",
                "connected": "connected"}
MODEM_FAILURES = {"sim-missing": "no SIM card found", "sim-error": "the SIM card has a fault",
                  "esim-without-profiles": "the eSIM has no plan on it"}
MODEM_PIN_HELP = (f"The SIM is locked. This program never asks for a PIN or keeps one. Unlock it yourself with: "
                  f"nmcli --ask connection up {MODEM_CONNECTION}")
MODEM_USAGE = """Usage: aiov2_ctl --modem [status] [--json]
       aiov2_ctl --modem setup APN [--auto] [--yes]   (your mobile provider gives you the APN)
       aiov2_ctl --modem up|down [--json]
       aiov2_ctl --modem forget
       aiov2_ctl --modem power-on                     (always refused for the ClockworkPi 4G card: says why)"""


class ModemError(Exception):
    pass


def modem_run(argv: Sequence[str], timeout: float) -> tuple[int, str, str]:
    try:
        done = subprocess.run(list(argv), capture_output=True, text=True, check=False, timeout=timeout,
                              stdin=subprocess.DEVNULL, env={**os.environ, "LC_ALL": "C"})
    except subprocess.TimeoutExpired:
        return 1, "", "it took too long"
    except OSError as exc:
        return 1, "", exc.strerror or "it could not be started"
    return done.returncode, done.stdout, done.stderr


def modem_text(value: object) -> str:
    """A short printable value. mmcli writes "--" for nothing, and a long run of digits may be someone's identity."""
    text = "".join(c for c in value if c.isprintable()).strip() if isinstance(value, str) else ""
    return "" if text == "--" else re.sub(r"\d{6,}", "[hidden]", text)[:80]


def modem_json(text: str) -> Any:
    try:
        return json.loads(text, strict=False)
    except (ValueError, RecursionError):
        return None


def modem_paths(text: str) -> list[str] | None:
    """The modems in `mmcli -L -J`, or None when it is not that."""
    data = modem_json(text)
    rows = data.get("modem-list") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None
    return [p for p in rows if isinstance(p, str) and re.fullmatch(r"/org/freedesktop/ModemManager1/Modem/\d+", p)]


def modem_facts(text: str) -> dict[str, Any] | None:
    """What may be shown of one modem from `mmcli -m PATH -J`. The rest of that answer is dropped here."""
    data = modem_json(text)
    modem = data.get("modem") if isinstance(data, dict) else None
    generic = modem.get("generic") if isinstance(modem, dict) else None
    if not isinstance(modem, dict) or not isinstance(generic, dict):
        return None
    cell = modem.get("3gpp") if isinstance(modem.get("3gpp"), dict) else {}
    signal = generic.get("signal-quality")
    percent = modem_text(signal.get("value")) if isinstance(signal, dict) else ""
    state = modem_text(generic.get("state")) or "unknown"
    awake = state in ("enabled", "searching", "registered", "disconnecting", "connecting", "connected")
    tech = generic.get("access-technologies")
    maker, model = modem_text(generic.get("manufacturer")), modem_text(generic.get("model"))
    return {"name": (model if maker and model.lower().startswith(maker.lower()) else f"{maker} {model}").strip()
            or "4G modem",
            "state": state, "lock": modem_text(generic.get("unlock-required")),
            "failure": modem_text(generic.get("state-failed-reason")),
            # mmcli reports 0 for a modem that is off, which is not a reading
            "signal": int(percent) if awake and re.fullmatch(r"\d{1,3}", percent) and int(percent) <= 100 else None,
            "network": modem_text(cell.get("operator-name")),
            "roaming": modem_text(cell.get("registration-state")).startswith("roaming"),
            "technology": [t for t in map(modem_text, tech) if t and t != "unknown"] if isinstance(tech, list) else []}


def modem_connection(text: str) -> dict[str, Any]:
    """Our NetworkManager connection from terse `nmcli connection show`."""
    fields = {}
    for line in text.splitlines():
        key, _, value = line.partition(":")
        fields[key] = value.strip()
    metric = fields.get("ipv4.route-metric", "")
    return {"set_up": True, "type": fields.get("connection.type", ""),
            "auto": fields.get("connection.autoconnect") == "yes",
            "active": fields.get("GENERAL.STATE") == "activated",
            "metric": int(metric) if metric.isdigit() else None, "device": fields.get("GENERAL.IP-IFACE", "")}


def modem_routes(text: str, family: int, device: str = "", root: str = "") -> list[dict[str, Any]]:
    """The ways out from `ip -j route show default`, the one in use first. Gateways are left out."""
    rows = modem_json(text)
    out = []
    for row in rows if isinstance(rows, list) else []:
        name, metric = (row.get("dev"), row.get("metric", 0)) if isinstance(row, dict) else (None, 0)
        if not isinstance(name, str) or not isinstance(metric, int):
            continue
        kind = ("modem" if name == device or name.startswith(("wwan", "wwp", "ppp")) else
                "wifi" if os.path.isdir(f"{root}/sys/class/net/{name}/wireless") else "other")
        out.append({"device": name, "kind": kind, "metric": metric, "family": family})
    return sorted(out, key=lambda r: r["metric"])


def modem_route_notes(routes: Sequence[dict[str, Any]]) -> list[str]:
    """What the order of the routes means for whoever pays for the data. IPv4 and IPv6 each have an order."""
    notes = []
    by_family = {f: [r["kind"] for r in routes if r["family"] == f] for f in (4, 6)}
    if not any("modem" in kinds for kinds in by_family.values()):
        return notes
    if any(kinds and kinds[0] == "modem" and len(kinds) > 1 for kinds in by_family.values()):
        notes.append("The modem is ahead of another connection that is up. Give that one a lower route metric than "
                     f"{MODEM_METRIC}, or disconnect the modem.")
    for family, other in ((4, 6), (6, 4)):
        if by_family[family] == ["modem"] and set(by_family[other]) - {"modem"}:
            notes.append(f"The other connection has no IPv{family}, so IPv{family} traffic uses the modem while both "
                         "are up. Disconnect the modem to stop that.")
    if not by_family[4]:
        notes.append("This network gives IPv6 only. Websites work through the network's own translation, but a "
                     "program that needs a plain IPv4 address may not.")
    return notes


def modem_status(run: ModemRunner = modem_run, which: Callable[[str], str | None] = shutil.which,
                 root: str = "") -> dict[str, Any]:
    """Read only, and never wakes a modem or dials."""
    out: dict[str, Any] = {"missing": [], "service": False, "modems": [], "routes": [], "notes": [],
                           "connection": {"set_up": False, "auto": False, "active": False, "metric": None,
                                          "device": ""}}
    out["missing"] = [package for program, package in MODEM_PROGRAMS if not which(program)]
    if which("mmcli"):
        code, text, _ = run(["mmcli", "-L", "-J"], 10)
        paths = modem_paths(text) if code == 0 else None
        out["service"] = paths is not None
        for path in paths or ():
            code, text, _ = run(["mmcli", "-m", path, "-J"], 10)
            facts = modem_facts(text) if code == 0 else None
            if facts:
                out["modems"].append({**facts, "summary": modem_line(facts)})
    if which("nmcli"):
        code, text, _ = run(["nmcli", "-t", "-f", "connection.type,connection.autoconnect,ipv4.route-metric,GENERAL",
                             "connection", "show", "id", MODEM_CONNECTION], 10)
        if code == 0:
            out["connection"] = modem_connection(text)
    for family in (4, 6):
        code, text, _ = run(["ip", "-j", f"-{family}", "route", "show", "default"], 5)
        if code == 0:
            out["routes"] += modem_routes(text, family, out["connection"]["device"], root)
    out["notes"] = [MODEM_PIN_HELP] * any(m["state"] == "locked" for m in out["modems"])
    out["notes"] += modem_route_notes(out["routes"])
    return out


def modem_line(modem: dict[str, Any]) -> str:
    """One modem as a sentence without a full stop."""
    words = [MODEM_STATES.get(modem["state"], modem["state"])]
    if modem["state"] == "failed":
        words = [MODEM_FAILURES.get(modem["failure"], words[0])]
    if modem["network"]:
        words.append(modem["network"] + (" (roaming)" if modem["roaming"] else ""))
    if modem["technology"]:
        words.append(", ".join(modem["technology"]).upper())
    if modem["signal"] is not None:
        words.append(f"signal {modem['signal']}%")
    return f"{modem['name']}: " + ", ".join(words)


def modem_card_note(aio: bool) -> str:
    """Why the ClockworkPi 4G card is never switched on from here."""
    why = ("The ClockworkPi 4G card is switched on through pins that the AIO v2 uses for its LoRa radio, and doing "
           "that with an AIO fitted could damage either one.")
    if aio:
        return f"{why} An AIO is fitted here, so do not run the card's power-on steps. Use a USB modem."
    return (f"{why} No AIO was found, but one can look absent while its radios are off, so this program never switches "
            f"the card on. If you are certain there is no AIO in this uConsole, ClockworkPi's steps are at {MODEM_WIKI}")


def modem_print(st: dict[str, Any], aio: bool) -> None:
    link = st["connection"]
    if st["missing"]:
        print(f"Missing:     {', '.join(st['missing'])}. Add with: sudo apt install {' '.join(st['missing'])}")
    elif not st["service"]:
        print("Modem:       ModemManager is not running. Start it with: sudo systemctl enable --now ModemManager")
    for modem in st["modems"]:
        print("Modem:       " + modem["summary"])
    if st["service"] and not st["modems"]:
        print("Modem:       none found. A USB modem can take half a minute to appear.")
    if link["set_up"]:
        print(f"Connection:  {'up' if link['active'] else 'down'}, " + (
            "connects by itself" if link["auto"] else "connects only when you ask"))
    else:
        print("Connection:  not set up. Set it up with: aiov2_ctl --modem setup APN")
    for family in (4, 6):
        order = [f"{r['device']} ({r['metric']})" for r in st["routes"] if r["family"] == family]
        print(f"IPv{family} order:  " + (", then ".join(order) or "no way out"))
    for note in st["notes"]:
        print(note)
    if not st["modems"]:
        print(modem_card_note(aio))


def modem_settings(apn: str, auto: bool) -> list[str]:
    """The NetworkManager properties. Both address families are asked for and either may be missing, which is what
    lets an IPv6-only network work. pin-flags 2 means a PIN typed for nmcli is never saved."""
    out = ["connection.autoconnect", "yes" if auto else "no", "gsm.apn", apn, "gsm.pin-flags", "2"]
    for family in ("ipv4", "ipv6"):
        out += [f"{family}.method", "auto", f"{family}.may-fail", "yes", f"{family}.route-metric", str(MODEM_METRIC)]
    return out


def modem_nmcli(run: ModemRunner, *args: str, timeout: float = 20) -> None:
    code, _, err = run(["nmcli", *args], timeout)
    if code:
        lines = [modem_text(line) for line in err.splitlines() if line.strip()]
        raise ModemError("NetworkManager said: " + (re.sub(r"^Error:\s*", "", lines[0]) if lines else "no reason given"))


def modem_setup(apn: str, auto: bool, yes: bool, st: dict[str, Any], run: ModemRunner,
                ask: Callable[[str], str] = input) -> None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}", apn):
        raise ModemError("that does not look like an APN. It is a short name such as internet or mobile.example")
    link = st["connection"]
    if link["set_up"] and link["type"] != "gsm":
        raise ModemError(f"a connection called {MODEM_CONNECTION} exists and is not a modem one. Rename it first")
    print(f"This {'changes' if link['set_up'] else 'adds'} the NetworkManager connection {MODEM_CONNECTION}:")
    print(f"  APN          {apn}")
    print("  Connects     " + ("by itself, whenever a modem is there. That starts now and uses your data"
                               if auto else "only when you ask"))
    print(f"  Order        after Ethernet and Wi-Fi (route metric {MODEM_METRIC})")
    print("  Addresses    IPv4 and IPv6, or whichever the network has")
    if not yes:
        try:
            answer = ask("Go ahead? [y/N] ")
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            raise ModemError("nothing was changed. Add --yes to agree without being asked")
    if link["set_up"]:
        modem_nmcli(run, "connection", "modify", "id", MODEM_CONNECTION, *modem_settings(apn, auto))
    else:
        modem_nmcli(run, "connection", "add", "type", "gsm", "con-name", MODEM_CONNECTION, "ifname", "*",
                    *modem_settings(apn, auto))
    print("Saved." + ("" if auto else " Connect with: aiov2_ctl --modem up"))


def modem_up(st: dict[str, Any], run: ModemRunner, silent: Callable[[str], bool] = os.path.exists) -> None:
    if not st["connection"]["set_up"]:
        raise ModemError("set it up first with: aiov2_ctl --modem setup APN")
    if silent(RADIO_SILENCE_PATH):
        raise ModemError("radio silence is on. Switch it off first")
    if not st["service"]:
        raise ModemError("ModemManager is not running")
    if not st["modems"]:
        raise ModemError("no modem was found")
    if all(m["state"] == "locked" for m in st["modems"]):
        raise ModemError(MODEM_PIN_HELP)
    if all(m["state"] == "failed" for m in st["modems"]):
        raise ModemError(st["modems"][0]["summary"])
    modem_nmcli(run, "--wait", "90", "connection", "up", "id", MODEM_CONNECTION, timeout=100)


def modem_command(args: Sequence[str], run: ModemRunner = modem_run,
                  which: Callable[[str], str | None] = shutil.which, ask: Callable[[str], str] = input,
                  root: str = "", aio: bool | None = None, silent: Callable[[str], bool] = os.path.exists) -> int:
    words = [a for a in args if a not in ("--json", "--yes", "--auto")]
    what = words[0] if words else "status"
    if (what not in ("status", "setup", "up", "down", "forget", "power-on") or len(words) > 1 + (what == "setup")
            or ("--auto" in args or "--yes" in args) and what != "setup"
            or "--json" in args and what not in ("status", "up", "down")):
        print(MODEM_USAGE, file=sys.stderr)
        return 2
    if what == "setup" and len(words) != 2:
        print("Error: say which APN. Your mobile provider gives it to you.\n" + MODEM_USAGE, file=sys.stderr)
        return 2
    if aio is None:
        aio = hardware_facts()["aio_board"]
    if what == "power-on":
        print("Refused. " + modem_card_note(aio), file=sys.stderr)
        return 1
    st = modem_status(run, which, root)
    try:
        if what != "status":
            if st["missing"]:
                raise ModemError(f"{', '.join(st['missing'])} is not installed. Add with: "
                                 f"sudo apt install {' '.join(st['missing'])}")
            if what == "setup":
                modem_setup(words[1], "--auto" in args, "--yes" in args, st, run, ask)
                return 0
            if what == "up":
                modem_up(st, run, silent)
            elif not st["connection"]["set_up"]:
                raise ModemError("there is no modem connection to change")
            elif st["connection"]["type"] != "gsm":
                raise ModemError(f"{MODEM_CONNECTION} is not a modem connection, so it was left alone")
            elif what == "forget":
                modem_nmcli(run, "connection", "delete", "id", MODEM_CONNECTION)
                print("The modem connection is gone.")
                return 0
            elif st["connection"]["active"]:
                modem_nmcli(run, "connection", "down", "id", MODEM_CONNECTION)
            st = modem_status(run, which, root)
    except ModemError as exc:
        print(f"Error: {str(exc).rstrip('.')}.", file=sys.stderr)
        return 1
    if "--json" in args:
        print(json.dumps({**st, "aio": aio}, indent=2))
    else:
        modem_print(st, aio)
    return 0
