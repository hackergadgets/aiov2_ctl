"""
Wi-Fi+ : the operator-only active Wi-Fi testing tab.  INTERNAL NOTES, NOT PUBLISHED.

================================================================================
OPERATOR NOTES  (this docstring is the whole of the written-up notes for this
module: there is deliberately no wiki page, no Installation-page entry and no
help text a normal user sees.  See DOCS below.)
================================================================================

What this is
------------
Authorised-penetration-testing tooling for the owner of this uConsole, a
professional security tester, for use ONLY on networks they own or are
explicitly authorised to test.  The shipped app is passive-only by default;
this module is invisible until it is deliberately opted into.

How it is gated (the chain, every link required before anything transmits)
--------------------------------------------------------------------------
  1. Feature installed          sudo aiov2_ctl --install --only wifi-active
                                 (not in the default set, not advertised)
  2. Per-user switch file        ~/.local/share/aiov2_ctl/wifi-active/enabled
                                 (written as the user by the installer step;
                                  remove it to hide the tab again)
  3. Per-run authorisation       the operator affirms ownership/authorisation
                                 and names one target (BSSID/ESSID/scope).
                                 Stored per session only; never a stored
                                 blanket consent (authorisation_ok()).
  4. A specific single target    every transmit argv is built for ONE named
                                 BSSID (and optionally ONE client).  The
                                 builders refuse if no specific target is given.
  5. Power gate                  heavy transmit modes refuse on battery below
                                 BATTERY_FLOOR and warn on battery otherwise
                                 (tx_allowed()).
  6. No SDR at the same time     refuses while the SDR rail is on
                                 (sdr_conflict()).

One-time privileged setup (enable-time password, not per-run)
-------------------------------------------------------------
Enabling the feature (the privileged install that writes the switch file) also
installs a scoped sudoers rule, /etc/sudoers.d/aiov2_ctl-wifi-active, for
exactly the `aiov2_ctl --wifi-active *` command path and nothing broader. That
is one password prompt at enable time; afterwards the app runs the gated
command through `sudo -n` like the rest of it. Disabling or removing the
feature removes the rule again (one-time on, cleanly off). This only grants the
privileged execution path: it does NOT replace the per-run authorisation above.
Every transmit still needs feature enabled + switch on + this rule present +
`--authorised --target <specific>` per run + the SDR and battery checks + the
log. `aiov2_ctl --wifi-active status` reports whether the rule is in place.

What is explicitly NOT built (out of scope, by design)
------------------------------------------------------
  * broadcast or indiscriminate deauthentication (a broadcast BSSID is refused);
  * background or mass targeting, "scan everything then attack" automation;
  * any transmit that is not single-target and operator-initiated.

The hard kill
-------------
The always-visible HARD KILL, and `aiov2_ctl --wifi-active stop`, send TERM then
KILL to every process a run started (each carries the run's mark in its
environment), and run the controller's monitor_restore so wlan1 goes back to
managed.  A hostapd, dnsmasq or kismet started by anything else is left alone.

Logging
-------
Every live action appends one JSON line to a per-run log under the user's
private captures dir (folder 0700, file 0600): target, mode, timestamps, packet
counts and the operator acknowledgement, for the operator's own records.

Testability
-----------
There is no monitor-mode Wi-Fi, no aircrack-ng/hcxdumptool/hostapd and no PyQt6
on the dev box, so nothing radio-active can run or be verified there.  Every
live action is therefore an argv (a list of strings) produced by a PURE
function below; the Qt/subprocess layer only runs those argvs.  Everything
above build() is plain Python and is unit-tested without a radio or a screen.

What MUST be verified on the real uConsole (with wlan1) before trusting any
transmit feature: see the controller's `--wifi-active status`, and the REPORT.

DOCS: these operator notes live here as a module docstring on purpose.  No wiki
page was added (docs/wiki/_WiFi-Active-Internal.md was deliberately NOT created)
so there is nothing for tools/wiki-check.py, _Sidebar.md or wiki-publish.sh to
pick up and nothing can leak into the published wiki.
"""
import atexit
import errno
import json
import os
import re
import stat
import time

TAB = "Wi-Fi+"
AIR_IFACE = "wlan1"                 # the internal MT7921, same interface the passive app already uses

# One combined package set, installed only on opt-in.  Kept in step with the feature row in aiov2_ctl.py.
PACKAGES = ("aircrack-ng", "hcxdumptool", "hcxtools", "reaver", "bully", "mdk4", "hostapd", "dnsmasq",
            "bettercap", "kismet")

# Hard caps for controlled deauth, as named constants.
DEAUTH_MAX_PACKETS = 64             # most frames a single controlled burst may send
DEAUTH_MAX_SECONDS = 30            # most seconds a timed transmit (mdk4) may run

# Power gate.
BATTERY_FLOOR = 40                  # percent: heavy transmit modes refuse below this when on battery
HEAVY_MODES = frozenset({"deauth", "evil-ap", "eap"})

AUTHORISED_USE_NOTICE = (
    "Authorised use only. These are active Wi-Fi testing tools for the owner of this device. "
    "Use them ONLY on networks you own or have explicit written authorisation to test. Every "
    "transmit is single-target and must be started by you, per run. There is no broadcast or "
    "mass option, and nothing runs in the background."
)

ACK_PROMPT = (
    "I own, or have explicit written authorisation to test, the single target named below, and I "
    "take responsibility for this run."
)

# ---- switched on or not (modelled exactly on ghost.py) -----------------------------------------------------

def user_folder(home=None):
    """Where this user's Wi-Fi+ switch and private captures live; only on the device, only for that user."""
    return os.path.join(home or os.path.expanduser("~"), ".local", "share", "aiov2_ctl", "wifi-active")


def switch_file(home=None):
    return os.path.join(user_folder(home), "enabled")


def captures_folder(home=None):
    """The operator's private captures and per-run logs (folder 0700, files 0600)."""
    return os.path.join(user_folder(home), "captures")


def enabled(user=None, isfile=os.path.isfile):
    """True when the per-user switch file is there."""
    from . import feature_switch

    return feature_switch.enabled(user or user_folder(), isfile)


def wanted(user=None, isfile=os.path.isfile):
    """Whether the app should add the tab at all. Only when the switch is on; never otherwise. The app also
    checks the feature's packages are installed before it trusts any transmit; the switch alone shows the tab."""
    return enabled(user, isfile)


# ---- the discreet GUI enable control (Settings > Debug; never on the normal Features list) -----------------
# These are plain functions so the control's state and wording are tested without Qt. The control's shown state
# follows the switch file (via wanted()/enabled() above), exactly as the tab and features.reconcile do, and it
# turns the feature on or off through the app's existing privileged install path, not a copy of it.
FEATURE_KEY = "wifi-active"
CONTROL_TITLE = "Wi-Fi+ (operator only)"
CONTROL_HINT = ("Authorised active Wi-Fi testing for the owner of this device. Off by default and kept out of "
                "the Features list. Turning it on runs the same privileged install the command line does, which "
                "writes the switch and shows the Wi-Fi+ tab; turning it off removes the switch and the tab.")


def control_label(present):
    """The enable/disable button's words, from whether the switch file is there."""
    return "Disable" if present else "Enable"


def control_action(present):
    """What the button does, in the installer's own words: 'remove' when on, 'add' when off."""
    return "remove" if present else "add"


def control_status(present):
    """The line beside the control. It follows the switch file, so a failed enable (which writes no switch)
    leaves it reading off and no tab appears."""
    return "On for this user: the Wi-Fi+ tab is shown." if present else "Off: not installed for this user."


# ---- target validation -------------------------------------------------------------------------------------
_MAC_RE = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
_IFACE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,15}$")
BROADCAST = "ff:ff:ff:ff:ff:ff"
MONITOR_CHANNELS = tuple(range(1, 14)) + (36, 40, 44, 48, 149, 153, 157, 161, 165)


def norm_mac(value):
    """A MAC address in canonical lower-case colon form, or None when it is not one. A broadcast/zero address
    is rejected here so it can never be a single target."""
    if not isinstance(value, str):
        return None
    mac = value.strip().lower().replace("-", ":")
    if not _MAC_RE.match(mac):
        return None
    if mac in (BROADCAST, "00:00:00:00:00:00"):
        return None
    return mac


def valid_iface(iface):
    return isinstance(iface, str) and bool(_IFACE_RE.match(iface))


def valid_channel(channel):
    try:
        return int(channel) in MONITOR_CHANNELS
    except (TypeError, ValueError):
        return False


def valid_essid(essid):
    """A fixed operator-named SSID: 1..32 characters, no control characters, no comma (keeps it out of configs
    and CSV cleanly)."""
    return (isinstance(essid, str) and 1 <= len(essid) <= 32
            and all(32 <= ord(c) < 127 for c in essid) and "," not in essid and '"' not in essid)


class Refused(ValueError):
    """A transmit the builders will not produce, with a reason fit to show the operator."""


# ---- per-run authorisation ---------------------------------------------------------------------------------

def authorisation_ok(state):
    """True when this run may build a transmit: the operator affirmed authorisation AND named a specific, valid
    single target. `state` is a per-session dict {"affirmed": bool, "target": str, "target_kind": "bssid"|"essid"}.
    There is deliberately no persisted or blanket form of this: it lives for one session only."""
    if not isinstance(state, dict):
        return False
    if state.get("affirmed") is not True:
        return False
    target = state.get("target")
    if not isinstance(target, str) or not target.strip():
        return False
    kind = state.get("target_kind")
    if kind == "bssid":
        return norm_mac(target) is not None
    if kind == "essid":
        return valid_essid(target)
    # Unknown or missing kind: refuse. The run must name an explicit, known target kind; there is no
    # permissive fallback that guesses the scope from the target text and lets an unlabelled run through.
    return False


def ack_text(target):
    """The acknowledgement the operator affirms, naming the one target, shown on first entry and again per run."""
    return f"{ACK_PROMPT}\n\nTarget for this run: {target}"


def require_target(state):
    """The canonical single target for this run, or raise Refused. Guards every transmit builder."""
    if not authorisation_ok(state):
        raise Refused("No per-run authorisation: affirm ownership/authorisation and name one specific target first.")
    target = state["target"].strip()
    return norm_mac(target) or target


# ---- Recon (passive mapping; no transmit) ------------------------------------------------------------------

def survey_passthrough_argv(band="all", seconds=120):
    """The existing passive survey, unchanged: it never transmits and always restores the radio. Recon reuses
    it through the password-free sudoers rule the app already has."""
    band = band if band in ("all", "2g", "5g") else "all"
    try:
        seconds = max(1, min(3600, int(seconds)))
    except (TypeError, ValueError):
        seconds = 120
    return ["sudo", "-n", "aiov2_ctl", "--wifi-survey", "--iface", AIR_IFACE, "--band", band,
            "--seconds", str(seconds), "--json"]


def airodump_recon_argv(iface, channel, out_prefix, bssid=None):
    """Targeted channel capture / AP+client mapping with airodump-ng, writing a CSV we can parse. Single
    channel; optionally pinned to one BSSID. Never a transmit."""
    if not valid_iface(iface):
        raise Refused(f"'{iface}' is not a valid interface name.")
    if not valid_channel(channel):
        raise Refused(f"channel {channel!r} is not one this radio uses.")
    argv = ["airodump-ng", "--channel", str(int(channel)), "--output-format", "csv",
            "--write-interval", "1", "--write", out_prefix]
    if bssid is not None:
        mac = norm_mac(bssid)
        if mac is None:
            raise Refused("recon pinned to a BSSID needs one specific, valid BSSID.")
        argv += ["--bssid", mac]
    argv.append(iface)
    return argv


def kismet_argv(iface, logdir=None):
    """A single-source kismet capture on the internal card. Kismet keeps its own database and web UI, so there
    is nothing to parse here; this just launches it pinned to one interface, never a second source."""
    if not valid_iface(iface):
        raise Refused(f"'{iface}' is not a valid interface name.")
    argv = ["kismet", "-c", iface, "--no-ncurses", "--silent"]
    if logdir is not None:
        argv += ["--log-prefix", logdir]
    return argv


def _csv_cells(line):
    return [c.strip() for c in line.rstrip("\n").split(",")]


def parse_airodump_csv(text):
    """AP and client rows from an airodump-ng CSV. Returns {"aps": [...], "clients": [...]}; tolerant of the
    half-written file airodump leaves between flushes."""
    aps, clients = [], []
    section = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        cells = _csv_cells(raw)
        head = cells[0].lower()
        if head == "bssid" and "essid" in line.lower():
            section = "ap"
            continue
        if head in ("station mac", "station"):
            section = "client"
            continue
        if section == "ap" and norm_mac(cells[0]):
            if len(cells) < 14:
                continue
            aps.append({"bssid": norm_mac(cells[0]), "channel": cells[3], "privacy": cells[5],
                        "cipher": cells[6], "auth": cells[7], "power": cells[8], "beacons": cells[9],
                        "essid": cells[13]})
        elif section == "client" and norm_mac(cells[0]):
            if len(cells) < 6:
                continue
            clients.append({"station": norm_mac(cells[0]), "power": cells[3], "packets": cells[4],
                            "bssid": norm_mac(cells[5]) or cells[5].strip()})
    return {"aps": aps, "clients": clients}


# ---- Handshake / PMKID capture (the defensible core) -------------------------------------------------------

def handshake_capture_argv(iface, bssid, channel, out_prefix):
    """Capture of a named target's 4-way handshake and PMKID with airodump-ng: one BSSID, one channel, written
    to the private captures dir. Refuses without a specific valid BSSID."""
    if not valid_iface(iface):
        raise Refused(f"'{iface}' is not a valid interface name.")
    mac = norm_mac(bssid)
    if mac is None:
        raise Refused("handshake/PMKID capture needs one specific, valid target BSSID.")
    if not valid_channel(channel):
        raise Refused(f"channel {channel!r} is not one this radio uses.")
    return ["airodump-ng", "--bssid", mac, "--channel", str(int(channel)),
            "--output-format", "pcapng", "--write", out_prefix, iface]


def hcxdumptool_pmkid_argv(iface, bssid, out_pcapng):
    """Client-less PMKID request from a single named AP with hcxdumptool, restricted to that one BSSID. The
    exact option spelling varies by hcxdumptool version, so this is marked wired-but-needs-device."""
    if not valid_iface(iface):
        raise Refused(f"'{iface}' is not a valid interface name.")
    mac = norm_mac(bssid)
    if mac is None:
        raise Refused("PMKID capture needs one specific, valid target BSSID.")
    return ["hcxdumptool", "-i", iface, "-o", out_pcapng, "--enable_status=1",
            f"--filterlist_ap={mac.replace(':', '')}", "--filtermode=2"]


def hcxpcapngtool_argv(pcapng_in, hash_out):
    """Convert a capture to the hashcat 22000 format for offline cracking on another machine. No radio."""
    if not isinstance(pcapng_in, str) or not pcapng_in:
        raise Refused("a capture file is needed to convert.")
    if not isinstance(hash_out, str) or not hash_out:
        raise Refused("an output file is needed to convert into.")
    return ["hcxpcapngtool", "-o", hash_out, pcapng_in]


# ---- Controlled deauth (single target only, hard caps, no broadcast) ---------------------------------------

def _check_count(count):
    try:
        count = int(count)
    except (TypeError, ValueError):
        raise Refused("the packet count must be a whole number.")
    if count < 1:
        raise Refused("the packet count must be at least 1.")
    if count > DEAUTH_MAX_PACKETS:
        raise Refused(f"the packet count is capped at {DEAUTH_MAX_PACKETS}; {count} is too many for one burst.")
    return count


def deauth_argv(iface, bssid, client=None, count=DEAUTH_MAX_PACKETS):
    """A controlled deauth with aireplay-ng against ONE named BSSID and optionally ONE named client. Refuses
    without a specific BSSID, refuses a broadcast/zero BSSID, and caps the packet count. There is no broadcast
    option and no way to target more than one AP."""
    if not valid_iface(iface):
        raise Refused(f"'{iface}' is not a valid interface name.")
    mac = norm_mac(bssid)
    if mac is None:
        raise Refused("controlled deauth needs one specific, valid target BSSID. Broadcast and mass deauth are "
                      "not available.")
    count = _check_count(count)
    argv = ["aireplay-ng", "--deauth", str(count), "-a", mac]
    if client is not None:
        c = norm_mac(client)
        if c is None:
            raise Refused("a client was given but is not one specific, valid address. Leave it out to target the "
                          "AP's associated clients, or give one valid client.")
        argv += ["-c", c]
    argv.append(iface)
    return argv


def mdk4_deauth_argv(iface, bssid, client=None, seconds=DEAUTH_MAX_SECONDS):
    """A timed single-BSSID deauth with mdk4, wrapped in `timeout` so it cannot run on. Single target only; no
    broadcast and no station-list file."""
    if not valid_iface(iface):
        raise Refused(f"'{iface}' is not a valid interface name.")
    mac = norm_mac(bssid)
    if mac is None:
        raise Refused("mdk4 deauth needs one specific, valid target BSSID. Broadcast and mass deauth are not "
                      "available.")
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        raise Refused("the time cap must be a whole number of seconds.")
    if not 1 <= seconds <= DEAUTH_MAX_SECONDS:
        raise Refused(f"the time cap is {DEAUTH_MAX_SECONDS} seconds at most.")
    argv = ["timeout", str(seconds), "mdk4", iface, "d", "-B", mac]
    if client is not None:
        c = norm_mac(client)
        if c is None:
            raise Refused("a client was given but is not one specific, valid address.")
        argv += ["-S", c]
    return argv


# ---- WPS test (single named BSSID) -------------------------------------------------------------------------

def reaver_argv(iface, bssid, channel=None):
    if not valid_iface(iface):
        raise Refused(f"'{iface}' is not a valid interface name.")
    mac = norm_mac(bssid)
    if mac is None:
        raise Refused("a WPS test needs one specific, valid target BSSID.")
    argv = ["reaver", "-i", iface, "-b", mac, "-vv"]
    if channel is not None:
        if not valid_channel(channel):
            raise Refused(f"channel {channel!r} is not one this radio uses.")
        argv += ["-c", str(int(channel))]
    return argv


def bully_argv(iface, bssid, channel=None):
    if not valid_iface(iface):
        raise Refused(f"'{iface}' is not a valid interface name.")
    mac = norm_mac(bssid)
    if mac is None:
        raise Refused("a WPS test needs one specific, valid target BSSID.")
    argv = ["bully", "-b", mac, iface]
    if channel is not None:
        if not valid_channel(channel):
            raise Refused(f"channel {channel!r} is not one this radio uses.")
        argv += ["-c", str(int(channel))]
    return argv


# ---- Rogue / evil-AP + captive portal (fixed operator-named SSID) ------------------------------------------

def hostapd_conf(ssid, channel, iface=AIR_IFACE, wpe=False):
    """A hostapd config for a FIXED operator-named SSID on one interface. With wpe=True it is written for
    hostapd-wpe (EAP testing against the operator's own RADIUS). Refuses an unsuitable SSID or channel."""
    if not valid_iface(iface):
        raise Refused(f"'{iface}' is not a valid interface name.")
    if not valid_essid(ssid):
        raise Refused("the evil-AP SSID must be a fixed operator-named SSID of 1 to 32 printable characters, no "
                      "comma or quote.")
    if not valid_channel(channel):
        raise Refused(f"channel {channel!r} is not one this radio uses.")
    lines = [
        "# aiov2_ctl wifi-active: operator-named rogue AP. Authorised testing only.",
        f"interface={iface}",
        "driver=nl80211",
        f"ssid={ssid}",
        "hw_mode=g" if int(channel) < 15 else "hw_mode=a",
        f"channel={int(channel)}",
    ]
    if wpe:
        lines += [
            "# EAP test against the operator's own RADIUS (hostapd-wpe).",
            "ieee8021x=1",
            "eapol_version=2",
            "eap_server=1",
            "eap_user_file=/etc/hostapd-wpe/hostapd-wpe.eap_user",
            "ca_cert=/etc/hostapd-wpe/certs/ca.pem",
            "server_cert=/etc/hostapd-wpe/certs/server.pem",
            "private_key=/etc/hostapd-wpe/certs/server.key",
        ]
    return "\n".join(lines) + "\n"


def dnsmasq_conf(iface=AIR_IFACE, gateway="10.0.0.1", first="10.0.0.10", last="10.0.0.250"):
    """A dnsmasq config for a captive-portal DHCP/DNS on the rogue AP's interface. Everything resolves to the
    gateway so a portal can be served. Operator-initiated only; torn down by the kill switch."""
    if not valid_iface(iface):
        raise Refused(f"'{iface}' is not a valid interface name.")
    return (
        "# aiov2_ctl wifi-active: captive portal DHCP/DNS. Authorised testing only.\n"
        f"interface={iface}\n"
        "bind-interfaces\n"
        f"dhcp-range={first},{last},12h\n"
        f"dhcp-option=3,{gateway}\n"
        f"dhcp-option=6,{gateway}\n"
        f"address=/#/{gateway}\n"
    )


def hostapd_argv(conf_path, wpe=False):
    if not isinstance(conf_path, str) or not conf_path:
        raise Refused("a hostapd config path is needed.")
    return ["hostapd-wpe" if wpe else "hostapd", conf_path]


def dnsmasq_argv(conf_path):
    if not isinstance(conf_path, str) or not conf_path:
        raise Refused("a dnsmasq config path is needed.")
    return ["dnsmasq", "--conf-file=" + conf_path, "--no-daemon"]


def bettercap_argv(iface, caplet=None):
    """bettercap on one interface; an optional operator-supplied caplet. No automatic attack is wired."""
    if not valid_iface(iface):
        raise Refused(f"'{iface}' is not a valid interface name.")
    argv = ["bettercap", "-iface", iface]
    if caplet is not None:
        if not isinstance(caplet, str) or not caplet:
            raise Refused("the caplet must be a path.")
        argv += ["-caplet", caplet]
    return argv


# ---- EAP test (operator's own RADIUS/EAP) ------------------------------------------------------------------

def eaphammer_argv(iface, essid, channel):
    """An eaphammer invocation for the operator's own EAP/RADIUS test, with a fixed operator-named SSID.
    Scaffold: eaphammer needs its own set-up (cert wizard, config) on the device first."""
    if not valid_iface(iface):
        raise Refused(f"'{iface}' is not a valid interface name.")
    if not valid_essid(essid):
        raise Refused("the EAP test SSID must be a fixed operator-named SSID.")
    if not valid_channel(channel):
        raise Refused(f"channel {channel!r} is not one this radio uses.")
    return ["eaphammer", "--interface", iface, "--essid", essid, "--channel", str(int(channel)),
            "--auth", "wpa-eap", "--creds"]


# ---- power gate --------------------------------------------------------------------------------------------

def on_battery(power_state):
    """True when the device is clearly running on battery; False when clearly on AC; None when it cannot be
    told (no believable gauge reading)."""
    if not isinstance(power_state, dict):
        return None
    source = power_state.get("source")
    if source == "AC":
        return False
    if source == "BAT":
        return True
    if power_state.get("direction") == "discharging":
        return True
    return None


def tx_allowed(power_state, mode):
    """Whether a transmit mode may start, on the power reading alone. Returns (ok, warning, reason).

    Heavy modes (deauth, evil-AP, EAP) refuse on battery below BATTERY_FLOOR and warn on battery otherwise;
    on AC they are allowed. Light modes are always allowed but warn on battery.

    SEAM: the shared power gate from the battery-guard branch is not merged here, so this reads the existing
    Telemetry/--power summary. When that branch lands, replace this body with a call to the shared gate and
    keep this signature; nothing else in this module needs to change."""
    heavy = mode in HEAVY_MODES
    bat = on_battery(power_state)
    cap = power_state.get("capacity") if isinstance(power_state, dict) else None
    if not heavy:
        if bat:
            return True, "On battery: this mode is light, but transmitting still uses power.", None
        return True, None, None
    if bat is None:
        return (False, None,
                "The power telemetry a heavy transmit mode needs could not be read, so the battery guard "
                "cannot vouch for it. Refusing rather than running blind on a radio that drains fast: "
                "check the charge and the power reading, then try again.")
    if not bat:
        return True, None, None
    if isinstance(cap, (int, float)) and not isinstance(cap, bool) and cap < BATTERY_FLOOR:
        return (False, None,
                f"On battery at {int(cap)}%, below the {BATTERY_FLOOR}% floor for heavy transmit modes "
                f"({', '.join(sorted(HEAVY_MODES))}). Plug in to run this.")
    shown = f" at {int(cap)}%" if isinstance(cap, (int, float)) and not isinstance(cap, bool) else ""
    return True, f"On battery{shown}: heavy transmit modes drain fast. Plug in for a long run.", None


def is_heavy(mode):
    return mode in HEAVY_MODES


# ---- SDR conflict ------------------------------------------------------------------------------------------

def sdr_conflict(sdr_rail_on):
    """A message when active Wi-Fi must not start because the SDR rail is on, or '' when it is clear. The two
    are never run together."""
    if sdr_rail_on:
        return ("The SDR rail is on. Active Wi-Fi and the software radio are not run at the same time. Switch "
                "the SDR rail off first, then try again.")
    return ""


# ---- per-run log (append-only, private) --------------------------------------------------------------------
LOG_FORMAT, LOG_VERSION = "aiov2-wifi-active-run", 1
LOG_NAME_RE = re.compile(r"^wifi-active-\d{8}-\d{6}\.jsonl$")


def log_name(started):
    return time.strftime("wifi-active-%Y%m%d-%H%M%S.jsonl", time.localtime(started))


def log_header_line(started, target, mode, ack):
    """The first line of a run log: when it started, the one target, the mode and the operator acknowledgement."""
    return json.dumps({"format": LOG_FORMAT, "version": LOG_VERSION, "started": round(float(started), 1),
                       "target": target, "mode": mode, "operator_ack": ack, "ack_prompt": ACK_PROMPT},
                      sort_keys=True)


def log_event_line(kind, when=None, **fields):
    """One event in a run log: a kind (start, argv, packets, stop, kill, error), a timestamp and any fields
    (for example packet counts). Pure: just builds the JSON string."""
    rec = {"kind": kind, "time": round(float(time.time() if when is None else when), 1)}
    rec.update(fields)
    return json.dumps(rec, sort_keys=True)


def open_folder(folder, owner=None):
    """Open the folder of the run logs, making what is missing, and return it as an open folder to create files in.

    Root does this inside the person's home, so no link of theirs is followed on the way: only one that root itself
    put in a folder of root's. `owner` is (uid, gid) when root works for someone else. The last folder must be theirs."""
    want = owner[0] if owner else os.geteuid()
    parts = [p for p in os.path.abspath(folder).split(os.sep) if p]
    here = os.open(os.sep, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for i, name in enumerate(parts):
            made = False
            try:
                there = os.stat(name, dir_fd=here, follow_symlinks=False)
            except FileNotFoundError:
                os.mkdir(name, 0o700, dir_fd=here)
                there, made = os.stat(name, dir_fd=here, follow_symlinks=False), True
            above = os.fstat(here)
            roots = there.st_uid == 0 and above.st_uid == 0 and not above.st_mode & 0o022
            follow = 0 if stat.S_ISLNK(there.st_mode) and roots else os.O_NOFOLLOW
            new = os.open(name, os.O_RDONLY | os.O_DIRECTORY | follow, dir_fd=here)
            os.close(here)
            here = new
            if made and owner and os.fstat(here).st_uid == os.geteuid():
                os.fchown(here, *owner)
            if i == len(parts) - 1 or (i == len(parts) - 2 and name == "wifi-active"):
                if os.fstat(here).st_uid != want:
                    raise PermissionError(errno.EPERM, "this folder is not the user's own", folder)
                os.fchmod(here, 0o700)
        return here
    except BaseException:
        os.close(here)
        raise


def open_private(folder, name, owner=None):
    """A new file in an open folder, 0600 and the person's. Never one that is there already, nor a link."""
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    os.fchmod(fd, 0o600)
    if owner:
        os.fchown(fd, *owner)
    return os.fdopen(fd, "a", encoding="utf-8")


def open_log(folder, started, owner=None):
    """A new run-log file, private to this user: folders 0700, file 0600. Returns (path, file)."""
    here = open_folder(folder, owner)
    try:
        return os.path.join(folder, log_name(started)), open_private(here, log_name(started), owner)
    finally:
        os.close(here)


# ---- kill switch -------------------------------------------------------------------------------------------
# The controller finds what a run started by the mark it put in that tool's environment (network.py), so a stop never
# touches a hostapd, dnsmasq or kismet that something else on this system runs.

def stop_note(iface=AIR_IFACE, left=(), managed=True):
    """What the stop really did. `left` is every tool still running, `managed` is None when there is no such radio."""
    wrong = ([f"still running: {', '.join(left)}"] if left else []) + (
        [f"{iface} is not back in managed mode"] if managed is False else [])
    if wrong:
        return ("STOP NOT CONFIRMED: " + "; ".join(wrong) + ". Press HARD KILL again. If it stays like this, switch the USB "
                "rail off to cut the radio's power.")
    radio = f"{iface} is back in managed mode" if managed else f"there is no {iface} to restore"
    return f"Stopped and checked: no tool started here is running and {radio}. Nothing is transmitting from here."


# ---- the controller command the GUI runs (pure, so it is tested too) ---------------------------------------
# The tab itself never touches a radio: it asks the controller, which re-checks the whole gating chain as root,
# writes the run log and runs the argv the pure builders above produce. Every transmit therefore goes through
# the per-run --authorised/--target acknowledgement on the command line as well.
GUI_MODES = ("recon", "handshake", "pmkid", "deauth", "wps", "evil-ap", "eap")


def controller_cmd(sub, target=None, authorised=False, extra=None, target_kind=None):
    """The `aiov2_ctl --wifi-active ...` command the GUI launches, run as the user through the app's password-free
    sudo. A transmit sub-command always carries --authorised, --target and --target-kind; `status` and `stop`
    do not. The kind is carried explicitly rather than guessed, so the controller re-checks the same labelled
    authorisation the operator saw and never falls back to a permissive read of the target text."""
    cmd = ["sudo", "-n", "aiov2_ctl", "--wifi-active", sub]
    if sub in GUI_MODES:
        if not authorised:
            raise Refused("this action needs the per-run authorisation before it can run.")
        if target_kind not in ("bssid", "essid"):
            raise Refused("this action needs an explicit target kind (BSSID or ESSID).")
        t = (target or "").strip()
        if not authorisation_ok({"affirmed": True, "target": t, "target_kind": target_kind}):
            raise Refused("this action needs one specific, valid target of the named kind.")
        cmd += ["--authorised", "--target", norm_mac(t) or t, "--target-kind", target_kind]
    cmd += list(extra or [])
    return cmd


STOP_CMD = ["sudo", "-n", "aiov2_ctl", "--wifi-active", "stop"]
STOP_SECONDS = 25                   # the controller's own looks take a few seconds, more on a busy uConsole
OUTPUT_LINES = 2000


def mode_label(mode):
    """The button text for a capability, marking the heavy ones."""
    names = {"recon": "Recon (passive)", "handshake": "Handshake capture", "pmkid": "PMKID capture",
             "deauth": "Controlled deauth", "wps": "WPS test", "evil-ap": "Rogue AP + portal",
             "eap": "EAP test"}
    text = names.get(mode, mode)
    return text + "  [HEAVY]" if is_heavy(mode) else text


def start_blockers(installed, switched_on, air_ready, sdr_rail_on, power_state):
    """The reasons, in words, why no transmit may start right now (empty list when all clear). Pure, so the tab
    can show exactly what the controller would also enforce."""
    out = []
    if not installed:
        out.append("The wifi-active feature is not installed. Install it with: sudo aiov2_ctl --install --only "
                   "wifi-active")
    if not switched_on:
        out.append("The Wi-Fi+ switch is off for this user.")
    if not air_ready:
        out.append(f"{AIR_IFACE} is not present or not in monitor mode. Switch the USB rail on and put the "
                   f"radio into monitor mode the way the app already does, first.")
    conflict = sdr_conflict(sdr_rail_on)
    if conflict:
        out.append(conflict)
    return out


LIVE = set()            # commands still running. They do not belong to the page: Qt kills a child with its page and then
                        # calls back into a page that is half gone, which crashed.


def _let_go():
    """At exit: end what is left without calling back into anything."""
    for proc in list(LIVE):
        proc.blockSignals(True)
        proc.kill()
        proc.waitForFinished(500)
    LIVE.clear()


atexit.register(_let_go)


def build(win):
    """The Wi-Fi+ page. Qt is imported here; what to show and what to run is decided by the plain functions
    above. The tab never drives a radio itself: it asks the controller (aiov2_ctl --wifi-active ...), which
    re-checks the whole gating chain as root. The HARD KILL is always visible."""
    from PyQt6 import sip
    from PyQt6.QtCore import Qt, QProcess, QTimer
    from PyQt6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                                 QPlainTextEdit, QVBoxLayout, QWidget)
    from . import style

    st = {"auth": {"affirmed": False, "target": "", "target_kind": "bssid"}, "proc": None,
          "stop": "", "stopper": None}              # stop: "" ready, "stopping", or "failed" until a stop is confirmed

    page = QWidget()
    root = QVBoxLayout(page)
    root.setContentsMargins(8, 6, 8, 6)
    root.setSpacing(6)

    notice = QLabel(AUTHORISED_USE_NOTICE)
    notice.setWordWrap(True)
    notice.setFont(style.pixel_font(16))
    root.addWidget(notice)

    kill = QPushButton("HARD KILL  (stop everything, restore radio)")
    kill.setMinimumHeight(48)
    root.addWidget(kill)

    status = QLabel("")
    status.setWordWrap(True)
    status.setFont(style.pixel_font(16))
    root.addWidget(status)

    # --- per-run authorisation panel ---
    auth_row = QHBoxLayout()
    kind = QComboBox()
    kind.addItem("BSSID", "bssid")
    kind.addItem("ESSID/scope", "essid")
    target = QLineEdit()
    target.setPlaceholderText("one target: a single BSSID, or an ESSID/scope you own")
    auth_row.addWidget(QLabel("Target"))
    auth_row.addWidget(kind)
    auth_row.addWidget(target, 1)
    root.addLayout(auth_row)

    affirm = QCheckBox(ACK_PROMPT)      # the full text also appears again in the per-run dialog before any start
    root.addWidget(affirm)

    out = QPlainTextEdit()
    out.setReadOnly(True)
    out.setMaximumBlockCount(OUTPUT_LINES)
    out.setFont(style.pixel_font(16))
    root.addWidget(out, 1)

    buttons = {}
    grid = QVBoxLayout()
    for mode in GUI_MODES:
        b = QPushButton(mode_label(mode))
        b.setMinimumHeight(40)
        grid.addWidget(b)
        buttons[mode] = b
    root.addLayout(grid)

    def say(text):
        out.appendPlainText(text)

    def sync_auth():
        st["auth"] = {"affirmed": affirm.isChecked(), "target": target.text(),
                      "target_kind": kind.currentData()}
        ready = authorisation_ok(st["auth"]) and not st["stop"]
        for mode, b in buttons.items():
            b.setEnabled(ready)
        if st["stop"]:
            status.setText("Stopping everything and checking..." if st["stop"] == "stopping" else
                           "STOP NOT CONFIRMED. Something may still be transmitting. Press HARD KILL again.")
            return
        status.setText(("Authorised for this run. Target: " + st["auth"]["target"].strip()) if ready
                       else "Not authorised yet: name one specific target and affirm the acknowledgement.")

    def launch(cmd, finished):
        """Start a command. finished(words, code) comes exactly once, however it ends: `code` is None when it never
        started or crashed."""
        proc = QProcess()
        LIVE.add(proc)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        over = []

        def read():
            if sip.isdeleted(page):
                return
            text = bytes(proc.readAll()).decode("utf-8", "replace").rstrip()
            if text:
                say(text)

        def end(words, code):
            if over:
                return
            over.append(True)
            if not sip.isdeleted(page):
                read()
                finished(words, code)
            LIVE.discard(proc)
            proc.deleteLater()

        def ended(code, how):
            fell = how == QProcess.ExitStatus.CrashExit
            end("stopped before it finished" if fell else f"finished, exit code {code}", None if fell else code)

        page.destroyed.connect(proc.kill)           # still ends with its page, but calls back once Qt is done with it
        proc.readyRead.connect(read)
        proc.finished.connect(ended)
        proc.errorOccurred.connect(lambda error: end("could not be started", None)
                                   if error == QProcess.ProcessError.FailedToStart else None)
        say("$ " + " ".join(cmd))
        proc.start(cmd[0], cmd[1:])
        return proc, lambda: bool(over)

    def run_cmd(cmd, note=""):
        if st["proc"] is not None:
            from . import dialogs
            dialogs.alert(page, "Something is already running. Use HARD KILL to stop it first.", TAB)
            return

        def done(words, _code):
            say(f"[{note or 'command'} {words}]")
            st["proc"] = None
        proc, over = launch(cmd, done)
        if not over():
            st["proc"] = proc

    def start_mode(mode):
        sync_auth()
        try:
            cmd = controller_cmd(mode, st["auth"]["target"], authorised=st["auth"]["affirmed"],
                                 target_kind=st["auth"].get("target_kind"))
        except Refused as exc:
            from . import dialogs
            dialogs.alert(page, str(exc), TAB)
            return
        prompt = ack_text(st["auth"]["target"].strip())
        extra = ("\n\nThis is a HEAVY transmit mode. On battery it may refuse or warn." if is_heavy(mode) else "")
        from . import dialogs
        if not dialogs.confirm(page, f"{prompt}{extra}\n\nStart now?",
                               f"{mode_label(mode)} - authorise this run", default="yes"):
            return
        run_cmd(cmd, note=mode)

    def hard_kill():
        # Does not go through run_cmd's busy check: the whole point is to stop whatever is running. The controller
        # stops the tools as root. The run then ends by itself and is let go of in done().
        if st["stop"] == "stopping":
            return
        st["stop"] = "stopping"
        turn = st["turn"] = st.get("turn", 0) + 1
        sync_auth()

        def settled(words, code):
            if st["turn"] != turn or st["stop"] != "stopping":
                return
            deadline.stop()
            st["stopper"] = None
            st["stop"] = "" if code == 0 else "failed"
            if code != 0:
                say(f"[stop {words}] STOP NOT CONFIRMED.")
            sync_auth()

        deadline.start(STOP_SECONDS * 1000)
        proc, over = launch(STOP_CMD, settled)
        if not over():
            st["stopper"] = proc

    def too_long():
        if st["stop"] == "stopping":
            st["stop"], st["stopper"] = "failed", None
            say(f"[stop gave no answer in {STOP_SECONDS} seconds] STOP NOT CONFIRMED.")
            sync_auth()

    deadline = QTimer(page)
    deadline.setSingleShot(True)
    deadline.timeout.connect(too_long)

    kind.currentIndexChanged.connect(lambda _=0: sync_auth())
    target.textChanged.connect(lambda _="": sync_auth())
    affirm.stateChanged.connect(lambda _=0: sync_auth())
    for mode, b in buttons.items():
        b.clicked.connect(lambda _=False, m=mode: start_mode(m))
    kill.clicked.connect(hard_kill)

    def stop():
        # Called by the window's closeEvent (app.closing_listeners): always leave the radio silent. It runs on its own,
        # because a child of this page would be killed halfway when the page goes.
        QProcess.startDetached(STOP_CMD[0], STOP_CMD[1:])

    page.stop = stop
    sync_auth()
    say("Wi-Fi+ ready. Status, and every live action, run through: aiov2_ctl --wifi-active ...")
    return page

