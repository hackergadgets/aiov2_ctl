import ipaddress
import json
import os
import pwd
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any
from .common import call_command, rerun_with_sudo
from .config import GPIO_MAP
from .devices import (
    MONITOR_CHANNELS, MONITOR_IFACE, NET_COMMON_PORTS, SYS_NET, MonitorRecord, _MAC_RE,
    _net_iface_addrs, _pick_iface, collect_wifi_scan, ethernet_interfaces, host_in_our_subnets, monitor_restore,
    monitor_run, net_neighbors, net_ports, net_sweep
)
from .gpio import GpioController
from .install import (
    _wifi_active_sudoers_present, feature_installed, install_state, invoking_user, wifi_active_home
)
from .status import _ops_gui_module, _ops_missing
from .telemetry import Telemetry


# ---- active Wi-Fi testing: the --wifi-active command (opt-in, operator only) --------------------------------
# Every decision lives in ops_gui/wifi_active.py as pure, unit-tested argv-builders; this block only locates
# that module, enforces the gating chain as root, writes the per-run log, and runs the argv it returns. It is
# reachable only once the hidden wifi-active feature is installed and the per-user switch is on.

WIFI_ACTIVE_USAGE = (
    "Usage: aiov2_ctl --wifi-active status [--json]\n"
    "       aiov2_ctl --wifi-active stop\n"
    "       sudo aiov2_ctl --wifi-active <mode> --authorised --target <BSSID|ESSID> --target-kind <bssid|essid>\n"
    "                      [--client MAC] [--channel N] [--count N] [--seconds N] [--ssid NAME]\n"
    "Each <mode> needs --authorised, exactly one --target and an explicit --target-kind. There is no\n"
    "broadcast or mass option, and the kind is never guessed from the target.\n"
    "This feature is installed only with: sudo aiov2_ctl --install --only wifi-active"
)

_WIFI_ACTIVE_MODES = ("recon", "handshake", "pmkid", "deauth", "wps", "evil-ap", "eap")


def _wifi_active_import() -> ModuleType | None:
    """The pure ops_gui.wifi_active module. Root gets it only from the root-owned copy (see rootcode.py)."""
    return _ops_gui_module("wifi_active")


def _wifi_active_installed(state: Mapping[str, Any] | None = None) -> bool:
    state = install_state() if state is None else state
    return feature_installed("wifi-active", state) != "no"


def _wifi_active_switch_on(who: pwd.struct_passwd | None = None) -> bool:
    who = who or invoking_user(os.environ, os.geteuid())
    return bool(who and os.path.isfile(os.path.join(wifi_active_home(who.pw_dir), "enabled")))


def _wifi_active_status(as_json: bool = False) -> int:
    iface = MONITOR_IFACE
    state = install_state()
    installed = _wifi_active_installed(state)
    switched = _wifi_active_switch_on()
    air_present = os.path.isdir(os.path.join(SYS_NET, iface, "wireless"))
    sdr_on = bool(GpioController.get_gpio(GPIO_MAP["SDR"]))
    usb_on = bool(GpioController.get_gpio(GPIO_MAP["USB"]))
    priv = _wifi_active_sudoers_present()
    power = Telemetry.power_summary()
    on_bat = (power.get("source") == "BAT") if power else None
    cap = power.get("capacity") if power else None
    info = {"installed": installed, "switched_on": switched, "privileged_setup": priv, "iface": iface,
            "iface_present": air_present, "sdr_rail_on": sdr_on, "usb_rail_on": usb_on,
            "on_battery": on_bat, "capacity": cap}
    if as_json:
        print(json.dumps(info, indent=1))
        return 0
    print("Wi-Fi active testing (operator only)")
    print("  feature installed : " + ("yes" if installed else "no"))
    print("  switch on         : " + ("yes" if switched else "no"))
    print("  privileged setup  : " + ("installed" if priv
                                      else "not installed, enable the feature to set it up"))
    print(f"  {iface} present      : " + ("yes" if air_present else "no")
          + "   (needs the USB rail on, then monitor mode as the app sets it)")
    print("  USB rail          : " + ("on" if usb_on else "off"))
    print("  SDR rail          : " + ("on" if sdr_on else "off") + "   (active Wi-Fi refuses while this is on)")
    if power:
        print("  power             : " + ("battery" if on_bat else "AC")
              + (f", {cap}%" if cap is not None else ""))
    else:
        print("  power             : not readable")
    if not installed:
        print("  install with      : sudo aiov2_ctl --install --only wifi-active")
    return 0


# Every tool a run starts carries this in its environment, and so does whatever that tool starts, even one that puts
# itself in the background. It is how a stop finds what this feature started and nothing else.
WIFI_ACTIVE_MARK = "AIOV2_WIFI_ACTIVE_RUN"


def _wifi_active_ours(run: str | None = None, proc: str = "/proc") -> dict[int, str]:
    """{pid: name} of the processes started by a run (every run, or the one named) that have not ended."""
    found = {}
    for entry in Path(proc).iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            marks = [e for e in (entry / "environ").read_bytes().split(b"\0") if e.startswith(WIFI_ACTIVE_MARK.encode() + b"=")]
            if not marks or (run is not None and marks[0].partition(b"=")[2] != run.encode()):
                continue
            name, _, rest = (entry / "stat").read_text(errors="replace").partition("(")[2].rpartition(")")
            if rest.split()[0] not in ("Z", "X"):
                found[int(entry.name)] = name
        except (FileNotFoundError, ProcessLookupError):
            continue                                    # it ended while being looked at
    return found


def _wifi_active_end(run: str | None = None, wait: float = 1.5) -> None:
    """Ask what a run started to end, then make it. A tool can start another program just as it is looked for, so
    each look also tells whatever is new."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        told: set[int] = set()
        end = time.monotonic() + wait
        while left := _wifi_active_ours(run):
            for pid in left.keys() - told:
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    pass
            told |= left.keys()
            if time.monotonic() >= end:
                break
            time.sleep(0.1)


def _wifi_active_left(wait: float = 3.0) -> list[str]:
    """The names of what is still running after the kill, looked for until it is gone or `wait` is up. When the
    look itself fails something counts as running: a stop is only a stop when it was seen."""
    end = time.monotonic() + wait
    while True:
        try:
            left = sorted(set(_wifi_active_ours().values()))
        except OSError:
            left = ["a tool that could not be looked for"]
        if not left or time.monotonic() >= end:
            return left
        time.sleep(0.2)


def _wifi_active_managed(iface: str) -> bool | None:
    """True when the radio is back in managed mode, None when there is no such radio, False when it is not or the
    question got no answer."""
    if not os.path.isdir(os.path.join("/sys/class/net", iface)):
        return None
    try:
        out = subprocess.run([shutil.which("iw") or "iw", "dev", iface, "info"], capture_output=True, text=True, check=False,
                             timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(re.search(r"^\s*type managed\s*$", out, re.M))


def _wifi_active_stop(wa: ModuleType | None) -> int:
    if os.geteuid() != 0:
        rerun_with_sudo(["--wifi-active", "stop"])
        return 1
    iface = MONITOR_IFACE
    try:
        _wifi_active_end()
    except OSError:
        pass                                            # said below, by the look afterwards
    monitor_restore(iface)
    left, managed = _wifi_active_left(), _wifi_active_managed(iface)
    if wa is not None:
        print(wa.stop_note(iface, left, managed))
    elif left or managed is False:
        print("STOP NOT CONFIRMED. Switch the USB rail off to cut the radio's power.")
    else:
        print("Stopped and checked: nothing started here is running.")
    return 1 if left or managed is False else 0


def _wifi_active_owner(who: pwd.struct_passwd) -> tuple[int, int] | None:
    """Who the run log and the captures belong to when root writes them, or None when this is not root."""
    return (who.pw_uid, who.pw_gid) if os.geteuid() == 0 else None


def _wifi_active_keep(wa: ModuleType, spool: str, folder: str, owner: tuple[int, int] | None) -> list[str]:
    """Hand the captures a tool wrote over to the person. The tool runs as root and opens its files by name, so it
    writes in a folder of root's, and the copy goes through the opened captures folder, following no link."""
    kept = []
    into = wa.open_folder(folder, owner)
    try:
        for name in sorted(os.listdir(spool)):
            source = os.open(os.path.join(spool, name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(source, "rb") as f:
                if not stat.S_ISREG(os.fstat(source).st_mode):
                    continue
                with wa.open_private(into, name, owner) as out:
                    shutil.copyfileobj(f, out.buffer)
            kept.append(name)
    finally:
        os.close(into)
    return kept


def _wifi_active_refusal(wa: ModuleType, who: pwd.struct_passwd, sub: str, target: str | None, reason: str) -> None:
    """Keep a private line for a run that was refused, beside the runs that were not."""
    started = time.time()
    try:
        _path, log = wa.open_log(str(Path(wifi_active_home(who.pw_dir)) / "captures"), started, _wifi_active_owner(who))
        with log:
            log.write(wa.log_header_line(started, target or "", sub, "") + "\n")
            log.write(wa.log_event_line("refused", reason=reason) + "\n")
    except OSError as exc:
        print(f"The refusal could not be written to the run log ({exc.strerror or exc}).")


def _wifi_active_build(wa: ModuleType, mode: str, opts: Mapping[str, str | bool | None], folder: str) -> list[str]:
    iface = MONITOR_IFACE
    target = opts["target"]
    channel = opts.get("channel")
    client = opts.get("client")
    prefix = str(Path(folder) / f"{mode}-{time.strftime('%Y%m%d-%H%M%S')}")
    if mode == "recon":
        return wa.airodump_recon_argv(iface, channel or 6, prefix,
                                      bssid=target if wa.norm_mac(target) else None)
    if mode == "handshake":
        return wa.handshake_capture_argv(iface, target, channel or 6, prefix)
    if mode == "pmkid":
        return wa.hcxdumptool_pmkid_argv(iface, target, prefix + ".pcapng")
    if mode == "deauth":
        return wa.deauth_argv(iface, target, client=client,
                              count=int(opts.get("count") or wa.DEAUTH_MAX_PACKETS))
    if mode == "wps":
        return wa.reaver_argv(iface, target, channel=channel)
    if mode == "evil-ap":
        # The hostapd/dnsmasq config builders exist in the module; the live portal is operator-driven, so the
        # command launches bettercap on the one interface. Marked wired-but-needs-device.
        return wa.bettercap_argv(iface)
    if mode == "eap":
        return wa.eaphammer_argv(iface, target, channel or 6)
    raise wa.Refused(f"unknown mode '{mode}'")


def wifi_active_command(args: Iterable[str] | None) -> int:
    args = list(args or ())
    if not args:
        print(WIFI_ACTIVE_USAGE)
        return 2
    sub, rest = args[0], args[1:]
    wa = _wifi_active_import()
    if sub == "status":
        return _wifi_active_status(as_json="--json" in rest)
    if sub == "stop":
        return _wifi_active_stop(wa)
    if sub not in _WIFI_ACTIVE_MODES:
        print(WIFI_ACTIVE_USAGE)
        return 2
    if wa is None:
        print(_ops_missing("The wifi-active tools are not available here (ops_gui.wifi_active could not be found)."))
        return 1
    opts = {"authorised": False, "target": None, "target-kind": None, "client": None, "channel": None,
            "count": None, "seconds": None, "ssid": None}
    i = 0
    while i < len(rest):
        a = rest[i]
        if a == "--authorised":
            opts["authorised"] = True
            i += 1
        elif a in ("--target", "--target-kind", "--client", "--channel", "--count", "--seconds",
                   "--ssid") and i + 1 < len(rest):
            opts[a[2:]] = rest[i + 1]
            i += 2
        else:
            print(f"Unknown or incomplete option: {a}\n" + WIFI_ACTIVE_USAGE)
            return 2
    state = install_state()
    if not _wifi_active_installed(state):
        print("The wifi-active feature is not installed. Install it with: sudo aiov2_ctl --install --only "
              "wifi-active")
        return 1
    who = invoking_user(os.environ, os.geteuid())
    if not _wifi_active_switch_on(who):
        print("The Wi-Fi+ switch is off for this user.")
        return 1
    if os.geteuid() != 0:
        print("Active Wi-Fi testing needs root. Run it with sudo.")
        return 1
    auth_state = {"affirmed": bool(opts["authorised"]), "target": opts["target"] or "",
                  "target_kind": opts["target-kind"]}
    if not wa.authorisation_ok(auth_state):
        print("Refused: this needs --authorised, one specific, valid --target (a single BSSID, or an "
              "ESSID/scope you own) and an explicit --target-kind (bssid or essid). There is no broadcast "
              "or mass option, and the kind is never guessed from the target.")
        return 1
    conflict = wa.sdr_conflict(bool(GpioController.get_gpio(GPIO_MAP["SDR"])))
    if conflict:
        print("Refused: " + conflict)
        _wifi_active_refusal(wa, who, sub, opts["target"], conflict)
        return 1
    power = Telemetry.power_summary()
    ok, warning, reason = wa.tx_allowed(power, mode=sub)
    if warning:
        print("Warning: " + warning)
    if not ok:
        print("Refused: " + reason)
        _wifi_active_refusal(wa, who, sub, opts["target"], reason)
        return 1
    spool = tempfile.mkdtemp(prefix="aiov2-wifi-active-", dir="/var/tmp")      # root's alone (mode 0700)
    try:
        argv = _wifi_active_build(wa, sub, opts, spool)
    except wa.Refused as exc:
        os.rmdir(spool)
        print("Refused: " + str(exc))
        _wifi_active_refusal(wa, who, sub, opts["target"], str(exc))
        return 1
    started = time.time()
    caps = str(Path(wifi_active_home(who.pw_dir)) / "captures")
    try:
        _path, log = wa.open_log(caps, started, _wifi_active_owner(who))
        log.write(wa.log_header_line(started, wa.require_target(auth_state), sub, wa.ACK_PROMPT) + "\n")
        log.write(wa.log_event_line("argv", argv=argv) + "\n")
        log.flush()
    except OSError as exc:
        os.rmdir(spool)
        print(f"Could not open the run log ({exc}); refusing so nothing runs unlogged.")
        return 1

    def note(kind: str, **fields: object) -> None:
        """A line in the run log. One that cannot be written is said out loud and never stops the clean-up."""
        try:
            log.write(wa.log_event_line(kind, **fields) + "\n")
            log.flush()
        except (OSError, ValueError) as exc:
            print(f"The run log could not be written ({exc}).")

    print("Authorised run. " + wa.AUTHORISED_USE_NOTICE)
    print("$ " + " ".join(argv))
    rc, run = 1, os.path.basename(spool)
    try:
        rc = call_command(argv, env=dict(os.environ, **{WIFI_ACTIVE_MARK: run}))
    except OSError as exc:
        print(f"Could not run the tool: {exc}")
        note("error", message=str(exc))
    finally:
        try:
            note("stop", exit=rc)
            try:
                _wifi_active_end(run)                   # what the tool left in the background goes with it
            except OSError as exc:
                print(f"What the tool left running could not be looked for ({exc.strerror or exc}).")
        finally:
            monitor_restore(MONITOR_IFACE)      # a transmit mode always leaves the radio managed and silent
            restored = _wifi_active_managed(MONITOR_IFACE)
            note("cleanup", restored=restored)
            if restored is False:
                print(f"{MONITOR_IFACE} did not go back to managed mode. Run: sudo aiov2_ctl --wifi-active stop")
                rc = rc or 1
            try:
                kept = _wifi_active_keep(wa, spool, caps, _wifi_active_owner(who))
                note("captures", files=kept)
                if kept:
                    print(f"Saved in {caps}: {', '.join(kept)}")
                shutil.rmtree(spool)
            except OSError as exc:
                print(f"The captures could not be moved ({exc.strerror or exc}). They are still in {spool}.")
                rc = rc or 1
            try:
                log.close()
            except OSError as exc:
                print(f"The run log could not be finished ({exc.strerror or exc}).")
    return rc


# ================================================================================================================
# ---- assess (defensive Wi-Fi self-assessment) BEGIN ---------------------------------------------------------
# Read-only reasoning over your OWN network, built on the passive backends above (collect_wifi_scan, the saved
# BSSID registry, monitor_run) and the owner-confirmed LAN checks (net_neighbors, and with --yes net_sweep and
# net_ports). All classification lives in the pure ops_gui.assess module; this block only gathers data and prints
# the findings. It never transmits: there is no call here to the active Wi-Fi modes (--wifi-active), the Marauder
# attack verbs or any deauthentication path, and the sweep and port-check owner-confirmation (--yes) is left
# intact. This is defence of your own network, never an attack on anyone else's.

def _assess_module() -> ModuleType:
    """The pure findings module, importable even from an installed copy of this script (a lone file in
    /usr/local/bin): use the same checkout-finding path the other ops_gui commands use, which also looks at
    the recorded install source, not only beside this file."""
    mod = _ops_gui_module("assess")
    if mod is None:
        raise ImportError("ops_gui.assess not found")
    return mod


def _assess_registry() -> dict[str, dict[str, Any]]:
    """The saved BSSID registry as a baseline (newest facts per address), or {} when it cannot be read."""
    try:
        reg = _ops_gui_module("registry").Registry()
        reg.load()
        return reg.entries
    except Exception:
        return {}


def _assess_my_bssids() -> set[str]:
    """BSSIDs this machine already treats as its own: the access points it is connected to now.

    "My APs" default to auto-detection from what the owner's own machine is joined to; --mine adds any the
    owner names by hand. A finding about an access point that is not one of these is informational only.
    """
    out = set()
    nmcli = shutil.which("nmcli")
    if not nmcli:
        return out
    try:
        res = subprocess.run([nmcli, "-t", "-f", "ACTIVE,BSSID", "dev", "wifi"],
                             capture_output=True, text=True, check=False, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return out
    for line in res.stdout.splitlines():
        if line.startswith("yes:"):
            b = line[4:].strip().replace("\\:", ":").lower()
            if _MAC_RE.match(b):
                out.add(b)
    return out


def assess_command(args: Iterable[str]) -> int:
    usage = (
        "Usage: aiov2_ctl --assess posture [--mine aa:bb:cc:dd:ee:ff,...] [--json]\n"
        "       aiov2_ctl --assess devices [--iface eth0] [--yes] [--json]   (--yes adds the confirmed ARP sweep and port check)\n"
        "       aiov2_ctl --assess link --bssid AA:BB:CC:DD:EE:FF [--channel 6] [--seconds 20] [--iface wlan1] [--json]\n"
        "       aiov2_ctl --assess explain --subject AA:BB:CC:DD:EE:FF [--mine aa:bb:cc:dd:ee:ff,...] [--json]   (drill into one look-alike)\n"
        "Defensive self-assessment of YOUR OWN network, read-only. It reuses the passive Wi-Fi scan, the saved\n"
        "BSSID registry and the owner-confirmed LAN checks, and turns what they find into plain advice (what,\n"
        "why, how to fix). It never transmits and never touches the active Wi-Fi modes."
    )
    args = list(args)
    as_json = "--json" in args
    yes = "--yes" in args
    args = [a for a in args if a not in ("--json", "--yes")]

    def take(flag: str, default: str | None = None) -> str | None:
        if flag in args:
            i = args.index(flag)
            if i + 1 >= len(args):
                raise ValueError(flag)
            val = args[i + 1]
            del args[i:i + 2]
            return val
        return default
    try:
        mine = take("--mine")
        iface = take("--iface")
        subject = take("--subject")
        bssid = take("--bssid")
        channel = take("--channel")
        seconds = take("--seconds", "20")
    except ValueError:
        print(usage)
        return 1
    if len(args) != 1 or args[0] not in ("posture", "devices", "link", "explain"):
        print(usage)
        return 1
    sub = args[0]
    try:
        assess = _assess_module()
    except ImportError:
        print("The ops_gui.assess module could not be found next to this program.", file=sys.stderr)
        return 1

    if sub == "posture":
        data = collect_wifi_scan(say=lambda m: print(m, file=sys.stderr))
        networks = data.get("networks", [])
        my = _assess_my_bssids()
        for m in (mine or "").replace(",", " ").split():
            mm = m.strip().lower()
            if _MAC_RE.match(mm):
                my.add(mm)
        report = assess.posture_report(networks, networks=networks,
                                       registry_entries=_assess_registry(), my_bssids=sorted(my))
        if as_json:
            print(json.dumps(report, indent=2))
            return 0
        if report["my_aps"]:
            print("Your access points: " + ", ".join(report["my_aps"]))
        else:
            print("No access points marked as yours yet (pass --mine, or connect to your own network first).")
        print()
        print(assess.format_findings(report["findings"]) or "No posture findings.")
        return 0

    if sub == "explain":
        subj = (subject or "").strip().lower()
        if not _MAC_RE.match(subj):
            print("--subject must be an address like aa:bb:cc:dd:ee:ff.")
            return 1
        drill = _ops_gui_module("assess_drilldown")
        if drill is None:
            print("The ops_gui.assess_drilldown module could not be found next to this program.", file=sys.stderr)
            return 1
        data = collect_wifi_scan(say=lambda m: print(m, file=sys.stderr))
        networks = data.get("networks", [])
        my = _assess_my_bssids()
        for m in (mine or "").replace(",", " ").split():
            mm = m.strip().lower()
            if _MAC_RE.match(mm):
                my.add(mm)
        dossier = drill.explain(subj, networks, networks=networks,
                                registry=_assess_registry(), my_bssids=sorted(my))
        if as_json:
            print(json.dumps(dossier, indent=2))
            return 0
        print("Drill-down for " + dossier["subject"]
              + ((' on "' + dossier["ssid"] + '"') if dossier["ssid"] else ""))
        print("Verdict: " + dossier["verdict"] + " (confidence: " + dossier["confidence"] + ")")
        print()
        print(dossier["summary"])
        print()
        if dossier["evidence"]:
            print("Access points sharing this name:")
            for r in dossier["evidence"]:
                tags = []
                if r["is_subject"]:
                    tags.append("subject")
                if r["mine"]:
                    tags.append("yours")
                elif r["same_device_as_mine"]:
                    tags.append("same device as yours")
                sig = (str(r["signal"]) + " dBm") if isinstance(r["signal"], (int, float)) else "signal ?"
                print("  %s  %-8s %-11s ch %s  %-11s %s/%s%s" % (
                    r["bssid"], r["vendor"] or "??", r["band"], r["channel"], sig,
                    r["security_class"], r["security_grade"],
                    ("  [" + ", ".join(tags) + "]") if tags else ""))
            print()
        if dossier["reasons"]:
            print("Why:")
            for line in dossier["reasons"]:
                print("  - " + line)
            print()
        if dossier["actions"]:
            print("What you can do:")
            for line in dossier["actions"]:
                print("  - " + line)
        return 0

    if sub == "devices":
        hosts = {}
        for r in net_neighbors():
            ip = r.get("ip")
            if ip:
                hosts[ip] = {"ip": ip, "mac": r.get("mac", ""), "vendor": r.get("vendor", ""), "open_ports": []}
        if yes:
            try:
                name = _pick_iface(iface)
                for r in net_sweep(name):
                    ip = (r.get("ip") or "").split(", ")[0]
                    if ip:
                        hosts.setdefault(ip, {"ip": ip, "mac": r.get("mac", ""),
                                              "vendor": r.get("vendor", ""), "open_ports": []})
            except OSError as exc:
                print(f"Sweep skipped: {exc}", file=sys.stderr)
            subnets = [ipaddress.ip_network(f"{a}/{p}", strict=False)
                       for n in ethernet_interfaces() for a, p in _net_iface_addrs(n)]
            for ip, h in hosts.items():
                if host_in_our_subnets(ip, subnets):
                    h["open_ports"] = net_ports(ip, list(NET_COMMON_PORTS))
        inv = assess.device_inventory(list(hosts.values()))
        if as_json:
            print(json.dumps(inv, indent=2))
            return 0
        print(f"Devices on your network: {len(inv['hosts'])}"
              + ("" if yes else "  (pass --yes to sweep and check ports)"))
        for h in inv["hosts"]:
            ports = ", ".join(map(str, h["open_ports"])) if h["open_ports"] else "-"
            print(f"  {h['ip'] or '?':<15} {h['mac'] or '':<17} {h['vendor'] or ''}  ports: {ports}")
        print()
        print(assess.format_findings(inv["findings"]) or "No exposed-service findings.")
        return 0

    if sub == "link":
        b = (bssid or "").strip().lower()
        if not _MAC_RE.match(b):
            print("--bssid must be an address like aa:bb:cc:dd:ee:ff.")
            return 1
        try:
            ch = int(channel) if channel else 6
            secs = float(seconds)
        except ValueError:
            print(usage)
            return 1
        if ch not in MONITOR_CHANNELS or not 1 <= secs <= 300:
            print("--channel must be a monitor channel, and --seconds between 1 and 300.")
            return 1
        name = iface or MONITOR_IFACE
        samples = []

        def emit(rec: MonitorRecord) -> None:
            link = (rec.get("links") or {}).get(b)
            samples.append(link[1] if link and len(link) > 1 else None)
        try:
            print(f"Listening for {b} on channel {ch} for {secs:g}s. Nothing is sent.",
                  file=sys.stderr if as_json else sys.stdout)
            monitor_run(name, ch, secs, emit, only=b)
        except OSError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        findings = assess.link_findings(samples, channel=ch)
        if as_json:
            print(json.dumps({"bssid": b, "channel": ch, "samples": samples, "findings": findings}, indent=2))
            return 0
        print(assess.format_findings(findings))
        return 0
    print(usage)
    return 1
# ---- assess (defensive Wi-Fi self-assessment) END -----------------------------------------------------------
