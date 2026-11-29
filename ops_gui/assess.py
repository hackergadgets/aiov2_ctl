"""
Defensive Wi-Fi self-assessment: pure analysis of your OWN network.

Everything here is read-only reasoning over data the passive tools and the
owner-confirmed LAN checks already produce: an ordinary Wi-Fi scan, a
--wifi-survey snapshot, the BSSID registry, --net neighbors/sweep/ports, and a
short --wifi-listen RSSI run. It never sends a frame, never transmits and never
reaches the active Wi-Fi modes. It only turns what was already heard into plain
findings: what was found, why it matters, and how to fix it.

The three modes of the Wi-Fi tools, at a high level:
  passive    listen only (scan, survey, sense); the default
  defensive  this module: judge your own network from passive data plus the
             owner-confirmed LAN checks
  offensive  the opt-in active-testing path; NOT reachable from here

Pure, so it can be tested without a radio or a screen.
"""
import re

_MAC_RE = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
SEVERITY_ORDER = {"high": 0, "warn": 1, "info": 2, "ok": 3}

# Ports that tend to mean an exposed or insecure service on a home LAN. Each is
# (name, why it matters, how to fix).
RISKY_SERVICES = {
    21: ("FTP", "FTP sends its login and files in clear text, so anyone on the network can read them.",
         "Use SFTP or SCP (port 22) and turn FTP off."),
    23: ("Telnet", "Telnet sends everything, passwords included, in clear text.",
         "Disable telnet and use SSH (port 22) instead; change any default credentials."),
    2323: ("Telnet (alternate)", "An alternate telnet port, often left open on IoT gear, in clear text.",
           "Disable telnet on the device and change its default credentials."),
    139: ("NetBIOS / SMB", "Legacy Windows file sharing, often unauthenticated.",
          "Disable NetBIOS and SMB1 on the device."),
    445: ("SMB file sharing", "SMB exposed on the LAN is a common route for ransomware and data theft.",
          "Turn SMB off if it is unused, or restrict and patch the device."),
    1883: ("MQTT", "MQTT is often unauthenticated and leaks sensor and control data.",
           "Enable authentication and TLS on the broker, or firewall the port."),
    3389: ("RDP", "Remote Desktop exposed on the network is a frequent attack target.",
           "Disable RDP if unused, or require a VPN and strong credentials."),
    5900: ("VNC", "VNC often has no password, or a weak one, and shows the whole screen.",
           "Set a strong VNC password or disable it; tunnel it over SSH."),
    9100: ("Raw printing (JetDirect)", "An open raw-print port lets anyone print to, or probe, the device.",
           "Restrict the printer to your LAN and set an admin password."),
}


def finding(what, why, fix, severity="info", subject=""):
    """One assessment finding in plain words: what was found, why it matters, how to fix it."""
    return {"what": what, "why": why, "fix": fix, "severity": severity, "subject": subject}


def by_severity(findings):
    """Findings most serious first, keeping order within a severity."""
    return sorted(findings or [], key=lambda f: SEVERITY_ORDER.get(f.get("severity"), 2))


def norm_bssid(bssid):
    """A plain lower case 'aa:bb:cc:dd:ee:ff', or '' for anything not shaped like one."""
    if not isinstance(bssid, str):
        return ""
    text = bssid.strip().lower()
    return text if _MAC_RE.match(text) else ""


def ap_name(ap):
    """The friendly name of an access point row: its SSID if it has one, else its address."""
    ssid = (ap.get("ssid") or "").strip()
    if ssid and ssid != "<hidden>":
        return ssid
    return ap.get("bssid") or "an unnamed network"


def band_of_channel(channel):
    """'2.4 GHz', '5 GHz' or 'an unknown band' for a channel number."""
    try:
        ch = int(channel)
    except (TypeError, ValueError):
        return "an unknown band"
    if 1 <= ch <= 14:
        return "2.4 GHz"
    if ch >= 32:
        return "5 GHz"
    return "an unknown band"


def classify_encryption(security):
    """(class, grade) for a security word from a scan or a survey.

    class is one of open, wep, wpa, wpa2, wpa3, owe, enterprise, unknown.
    grade is one of insecure, weak, ok, strong, unknown. The words come worded
    many ways (nmcli's 'WPA1/WPA2', security_of's 'WPA2/WPA3', '802.1X'), so the
    match is by substring on a lower-cased copy.
    """
    text = (security or "").strip().lower()
    if text in ("", "unknown", "?", "--"):
        return "unknown", "unknown"
    if "owe" in text:
        return "owe", "ok"
    if "802.1x" in text or "eap" in text or "enterprise" in text:
        return "enterprise", "strong"
    if "wpa3" in text or "sae" in text:
        return "wpa3", "strong"
    if "wep" in text:
        return "wep", "insecure"
    if "wpa2" in text or "rsn" in text:
        return "wpa2", "ok"
    if "wpa" in text:
        return "wpa", "weak"
    if "open" in text or text == "none":
        return "open", "insecure"
    return "unknown", "unknown"


def encryption_finding(ap):
    """A finding when an access point's encryption is insecure or weak, else None."""
    name = ap_name(ap)
    bssid = ap.get("bssid", "")
    klass, grade = classify_encryption(ap.get("security"))
    if grade == "insecure":
        if klass == "open":
            return finding(f"{name} is an open network with no encryption.",
                           "Anyone in range can read its traffic and join it.",
                           "Turn on WPA2 or WPA3 with a strong passphrase in the router settings.",
                           "high", bssid)
        if klass == "wep":
            return finding(f"{name} uses WEP.",
                           "WEP is broken and can be cracked in minutes.",
                           "Change the router to WPA2 or WPA3.", "high", bssid)
    if grade == "weak":
        return finding(f"{name} uses the original WPA (TKIP).",
                       "WPA1 with TKIP is deprecated and weaker than WPA2.",
                       "Switch the router to WPA2 or WPA3 (AES/CCMP).", "warn", bssid)
    return None


def wps_finding(ap):
    """A finding when an access point has WPS enabled, else None."""
    if not ap.get("wps"):
        return None
    name = ap_name(ap)
    return finding(f"{name} has WPS enabled.",
                   "WPS push-button and PIN setup have known attacks that can recover the Wi-Fi password.",
                   "Turn WPS off in the router settings and set devices up by typing the passphrase.",
                   "warn", ap.get("bssid", ""))


def hidden_ssid_finding(ap):
    """A finding when an access point hides its SSID, else None."""
    ssid = (ap.get("ssid") or "").strip()
    if ssid and ssid != "<hidden>":
        return None
    return finding(f"A hidden network is broadcasting from {ap.get('bssid') or 'an unknown address'}.",
                   "Hiding the name is not a security control (the name still leaks when a device joins) and it "
                   "is also a way a rogue access point stays quiet.",
                   "If it is yours, this is informational. If not, note its address and channel.",
                   "info", ap.get("bssid", ""))


# Co-channel crowding and LAN make-up thresholds, both read straight from a passive scan.
CONGESTED_CHANNEL = 4     # this many OTHER networks sharing your channel reads as crowded
CROWDED_NETWORK = 25      # more owned-network hosts than this is worth a second look


def mfp_finding(ap):
    """A finding when a secured access point has management-frame protection off, else None.

    Management-frame protection (802.11w / PMF) signs the management frames that
    carry a disconnect, so a passive attacker cannot forge one to knock a device
    off the network. It is only meaningful on a WPA2/WPA3 network, and it is only
    raised when the scan actually carried the flag (ap['mfp'] is False): when the
    flag was never gathered this stays silent rather than guess.
    """
    if ap.get("mfp") is not False:
        return None
    grade = classify_encryption(ap.get("security"))[1]
    if grade not in ("ok", "strong"):
        return None
    name = ap_name(ap)
    return finding(f"{name} has management-frame protection off.",
                   "Without 802.11w a nearby attacker can forge a disconnect and knock your devices off the "
                   "network, even though the traffic itself stays encrypted.",
                   "Turn on management-frame protection (802.11w / PMF) in the router settings; WPA3 requires it.",
                   "warn", ap.get("bssid", ""))


def channel_congestion_findings(aps, my_bssids=None):
    """A finding for each channel one of the owner's own access points shares with many other networks.

    Co-channel crowding is counted straight from the scan: how many distinct
    networks sit on the same channel as one of your radios. Purely passive (a
    count of what was already heard) and only raised for a channel one of your
    own access points is on, so it is advice about your own network.
    """
    my = {norm_bssid(b) for b in (my_bssids or []) if norm_bssid(b)}
    if not my:
        return []
    by_channel = {}
    for ap in aps:
        ch, b = ap.get("channel"), norm_bssid(ap.get("bssid"))
        if isinstance(ch, int) and b:
            by_channel.setdefault(ch, set()).add(b)
    out, seen = [], set()
    for ap in aps:
        b, ch = norm_bssid(ap.get("bssid")), ap.get("channel")
        if b not in my or not isinstance(ch, int) or ch in seen:
            continue
        neighbours = len(by_channel.get(ch, set()) - my)
        if neighbours >= CONGESTED_CHANNEL:
            seen.add(ch)
            out.append(finding(
                f"{ap_name(ap)} shares channel {ch} ({band_of_channel(ch)}) with {neighbours} other networks.",
                "A crowded channel means your network and the neighbours take turns on the same airtime, which "
                "slows everything down and causes drop-outs.",
                "Move this access point to a quieter channel in the router settings (on 2.4 GHz, 1, 6 and 11 are "
                "the non-overlapping ones).",
                "info", b))
    return out


def network_population_findings(hosts):
    """Passive notes on the make-up of the owner's own LAN: an unusually large host count, and devices whose
    vendor could not be named. Both are read from the neighbour table already gathered; neither transmits."""
    out = []
    rows = [h for h in (hosts or []) if isinstance(h, dict)]
    count = len(rows)
    if count > CROWDED_NETWORK:
        out.append(finding(
            f"There are {count} devices on your network.",
            "A large number of devices widens what an attacker can reach and can hide one you did not add "
            "yourself.",
            "Walk the list and confirm you recognise each device; remove or isolate any you do not.",
            "info", ""))
    unknown = [h for h in rows if not (h.get("vendor") or "").strip()]
    if unknown and count:
        who = ", ".join(h.get("ip") or h.get("mac", "") for h in unknown[:6])
        more = "" if len(unknown) <= 6 else f" and {len(unknown) - 6} more"
        out.append(finding(
            f"{len(unknown)} device(s) could not be identified by vendor ({who}{more}).",
            "A device with no recognised hardware vendor is worth placing: it may be a guest, an IoT gadget, or "
            "something that should not be there.",
            "Match each address to something you own, and investigate any you cannot place.",
            "info", ""))
    return out


def detect_my_aps(aps, my_bssids=None, connected=None):
    """The set of BSSIDs treated as the owner's own: those explicitly marked, plus the connected one.

    `aps` is accepted for symmetry and future auto-marking; today ownership is
    decided only by what the owner's machine already knows (marked or connected).
    """
    out = {norm_bssid(b) for b in (my_bssids or []) if norm_bssid(b)}
    c = norm_bssid(connected)
    if c:
        out.add(c)
    return out


def _oui(bssid):
    """The vendor prefix (first three octets) of a BSSID, or '' if it cannot be read."""
    b = norm_bssid(bssid)
    return b[:8] if b and len(b) >= 8 else ""


def _mac_low(bssid):
    """The low 24 bits of a BSSID as an int, or None. Two radios in one router usually sit a few apart."""
    b = norm_bssid(bssid)
    hexd = b.replace(":", "")
    if len(hexd) != 12:
        return None
    try:
        return int(hexd[6:], 16)
    except ValueError:
        return None


def same_radio_group(b1, b2, ap1, ap2, span=16):
    """True when two same-SSID BSSIDs are obviously one physical device - a router showing the same name on
    its 2.4 and 5 GHz radios, or an adjacent mesh node: same vendor prefix, an address within `span` of the
    other, and the same security class. Stops a router's own second band reading as an evil twin."""
    if not _oui(b1) or _oui(b1) != _oui(b2):
        return False
    lo1, lo2 = _mac_low(b1), _mac_low(b2)
    if lo1 is None or lo2 is None or abs(lo1 - lo2) > span:
        return False
    return classify_encryption(ap1.get("security"))[0] == classify_encryption(ap2.get("security"))[0]


def evil_twin_findings(aps, registry_entries=None, my_bssids=None):
    """Duplicate-SSID and look-alike findings from the current view and the baseline registry."""
    out = []
    aps = [a for a in (aps or []) if isinstance(a, dict)]
    my = {norm_bssid(b) for b in (my_bssids or []) if norm_bssid(b)}

    by_ssid = {}
    for ap in aps:
        ssid = (ap.get("ssid") or "").strip()
        bssid = norm_bssid(ap.get("bssid"))
        if not ssid or ssid == "<hidden>" or not bssid:
            continue
        by_ssid.setdefault(ssid, {})[bssid] = ap
    for ssid, group in sorted(by_ssid.items()):
        if len(group) < 2:
            continue
        addrs = sorted(group)
        owned = [b for b in addrs if b in my]
        foreign = [b for b in addrs if b not in my]
        if my and owned and foreign:
            owned_aps = [group[b] for b in owned]
            same_router = [b for b in foreign
                           if any(same_radio_group(b, ob, group[b], group[ob]) for ob in owned)]
            other = [b for b in foreign if b not in same_router]
            if same_router:
                out.append(finding(
                    f'The name "{ssid}" is also on {", ".join(same_router)}, which looks like your own '
                    f'router on another band.',
                    "Same vendor, an address right next to yours and the same security: this is one router "
                    "putting the same name on its 2.4 and 5 GHz radios (or a mesh node of yours), not a "
                    "separate device.",
                    "Nothing to do. Mark this address as yours if you want it to stop being listed.",
                    "info", same_router[0]))
            if other:
                owned_secure = any(classify_encryption(a.get("security"))[1] in ("ok", "strong")
                                   for a in owned_aps)
                open_other = [b for b in other
                              if classify_encryption(group[b].get("security"))[0] == "open"]
                if owned_secure and open_other:
                    out.append(finding(
                        f'The name "{ssid}" is also being broadcast with no password by '
                        f'{", ".join(open_other)}, while yours is secured.',
                        "An open access point copying your secured network's name is the classic evil-twin "
                        "trap: a device that trusts the name can join it with no password, and whoever runs "
                        "it can then see that traffic.",
                        "Do not connect to it. If it is not your own kit, treat it as hostile and tell nearby "
                        "users to ignore it; consider reporting it.",
                        "high", open_other[0]))
                    other = [b for b in other if b not in open_other]
                if other:
                    out.append(finding(
                        f'The name "{ssid}" is also announced by an address you have not marked as yours '
                        f'({", ".join(other)}).',
                        "A look-alike access point using your network's name could be an evil twin, or simply "
                        "another of your own radios.",
                        "Check it is your own kit (a mesh node or extender). If it is not yours this is "
                        "informational only; do not act on another party's radio.",
                        "warn", other[0]))
        elif not my:
            out.append(finding(
                f'The name "{ssid}" is announced by {len(group)} access points ({", ".join(addrs)}).',
                "Several radios sharing one name is normal for a mesh or extender, but it is also what an evil "
                "twin looks like.",
                "Confirm these are all your own access points, and mark your APs so this check can tell yours "
                "apart.",
                "info", addrs[0]))
        classes = {classify_encryption(a.get("security"))[0] for a in group.values()}
        classes.discard("unknown")
        if len(classes) > 1:
            out.append(finding(
                f'The name "{ssid}" appears with more than one security setting ({", ".join(sorted(classes))}).',
                "A clone of your network often offers weaker or open security to lure devices onto it.",
                "Make sure every access point for this name uses the same WPA2 or WPA3 setting.",
                "warn", addrs[0]))

    if registry_entries:
        known_by_ssid = {}
        for b, entry in registry_entries.items():
            if not isinstance(entry, dict):
                continue
            s = (entry.get("ssid") or "").strip()
            if s:
                known_by_ssid.setdefault(s, set()).add(norm_bssid(b))
        for ap in aps:
            ssid = (ap.get("ssid") or "").strip()
            bssid = norm_bssid(ap.get("bssid"))
            if not ssid or not bssid:
                continue
            known = known_by_ssid.get(ssid)
            if known and bssid not in known and bssid not in my:
                out.append(finding(
                    f'"{ssid}" is being announced by a new address {bssid} not seen before.',
                    "A new radio using a known network name can be a new access point of yours, or an impostor.",
                    "If you did not just add an access point or extender, treat this as suspicious and "
                    "investigate.",
                    "warn", bssid))
    return out


def channel_findings(networks):
    """Channel congestion advice as findings, reusing the Wi-Fi panel's channel advice."""
    from . import wifi_panel
    out = []
    for line in wifi_panel.channel_advice(networks):
        if line.startswith("Scan first"):
            continue
        out.append(finding(
            line,
            "A congested or overlapping channel slows your network and causes drop-outs.",
            "Move your access point to the quieter channel noted here, in the router settings.",
            "info", ""))
    return out


def posture_report(aps, networks=None, registry_entries=None, my_bssids=None, connected=None):
    """The full posture assessment for the owner's own access points.

    Returns {'my_aps': [...], 'ownership_known': bool, 'findings': [...]}. A
    weak-encryption, WPS or hidden finding about an access point the owner has
    not marked as theirs is downgraded to informational, since this is a
    self-assessment and not a tool for acting on anyone else's radio.
    """
    aps = [a for a in (aps or []) if isinstance(a, dict)]
    my = detect_my_aps(aps, my_bssids, connected)
    ownership_known = bool(my)
    findings = []
    for ap in aps:
        owned = (not ownership_known) or norm_bssid(ap.get("bssid")) in my
        for f in (encryption_finding(ap), wps_finding(ap), mfp_finding(ap), hidden_ssid_finding(ap)):
            if not f:
                continue
            if ownership_known and not owned and f["severity"] in ("high", "warn"):
                f = dict(f, severity="info",
                         fix="This is not an access point you have marked as yours, so it is informational only.")
            findings.append(f)
    findings += evil_twin_findings(aps, registry_entries, sorted(my))
    findings += channel_congestion_findings(aps, sorted(my))
    if networks:
        findings += channel_findings(networks)
    return {"my_aps": sorted(my), "ownership_known": ownership_known, "findings": by_severity(findings)}


def exposed_service_findings(host, open_ports, vendor=""):
    """Findings for the risky services open on one host, each with how to fix it."""
    out = []
    who = f"{host}" + (f" ({vendor})" if vendor else "")
    for port in sorted(set(open_ports or [])):
        info = RISKY_SERVICES.get(port)
        if not info:
            continue
        name, why, fix = info
        out.append(finding(f"{who} has {name} open on port {port}.", why, fix, "warn", host))
    return out


def device_inventory(hosts):
    """A plain inventory of the owner's own hosts and the risky services found on each.

    `hosts` is a list of {'ip', 'mac', 'vendor', 'open_ports'} rows gathered from
    neighbours, the confirmed sweep and the confirmed port check. Returns
    {'hosts': [...], 'findings': [...]}.
    """
    rows, findings = [], []
    for h in hosts or []:
        if not isinstance(h, dict):
            continue
        ports = sorted(set(h.get("open_ports") or []))
        rows.append({"ip": h.get("ip", ""), "mac": h.get("mac", ""), "vendor": h.get("vendor", ""),
                     "open_ports": ports})
        findings += exposed_service_findings(h.get("ip") or h.get("mac", ""), ports, h.get("vendor", ""))
    findings += network_population_findings(rows)
    return {"hosts": rows, "findings": by_severity(findings)}


def captive_portal_verdict(status, body="", location=""):
    """A client-side captive-portal check: a generate_204 probe should return 204 with no body.

    This is a request the owner's own client makes to a well-known connectivity
    endpoint; anything other than an empty 204 means something is intercepting
    the traffic. It sends nothing to, and says nothing about, any other party.
    """
    if status == 204 and not (body or "").strip():
        return finding("No captive portal: the connectivity probe returned an empty 204 as expected.",
                       "Nothing is intercepting your traffic on the way out.",
                       "No action needed.", "ok", "")
    if status in (301, 302, 307, 308) or location:
        return finding(f"A captive portal is redirecting the probe (to {location or 'a login page'}).",
                       "You are behind a portal that must be accepted before the internet works; on your own "
                       "network that may be unexpected.",
                       "If this is not your own guest portal, check what on your network is intercepting "
                       "requests.",
                       "warn", "")
    return finding(f"The connectivity probe returned {status} rather than an empty 204.",
                   "Something answered other than the expected empty 204, which can mean a portal or a filter.",
                   "Check your gateway and DNS, and open a browser to see whether a login page appears.",
                   "info", "")


def link_findings(samples, channel=None):
    """Signal, roaming and drop-out findings for one device over a short listen window.

    `samples` is a list, one entry per second of the window, each the RSSI in dBm
    heard that second or None for a second with no sighting.
    """
    out = []
    samples = list(samples or [])
    seen = [s for s in samples if isinstance(s, (int, float))]
    total = len(samples)
    band = band_of_channel(channel)
    if not seen:
        out.append(finding("The device was not heard during the listen window.",
                           "No frames from it reached the radio, so it may be off, asleep, far away or on "
                           "another channel.",
                           "Check it is powered on and on this channel, then try a longer window closer to it.",
                           "warn", ""))
        return out
    avg = sum(seen) / len(seen)
    level = "strong" if avg >= -55 else "usable" if avg >= -70 else "weak"
    out.append(finding(f"Average signal {avg:.0f} dBm ({level}) on {band}.",
                       "This is how strongly the device is heard; weaker than about -70 dBm tends to drop.",
                       "Move closer to the access point or add an extender." if level == "weak"
                       else "No action needed.",
                       "warn" if level == "weak" else "ok", ""))
    dropouts = sum(1 for s in samples if not isinstance(s, (int, float)))
    if total and dropouts * 2 >= total:
        out.append(finding(f"The device dropped out in {dropouts} of {total} seconds.",
                           "Frequent gaps point to roaming between access points, interference, or a failing "
                           "link.",
                           "Check for another access point on the same channel and for sources of interference.",
                           "warn", ""))
    trend = seen[-1] - seen[0]
    if abs(trend) >= 8 and len(seen) >= 4:
        word = "strengthened" if trend > 0 else "weakened"
        out.append(finding(f"The signal {word} by {abs(trend):.0f} dB across the window.",
                           "A steady drift usually means the device (or you) is moving, or the link is "
                           "roaming.",
                           "Informational; watch for roaming between access points if it keeps dropping.",
                           "info", ""))
    return out


def format_findings(findings):
    """Plain multi-line text for a list of findings, most serious first."""
    marks = {"high": "[!]", "warn": "[*]", "info": "[ ]", "ok": "[ok]"}
    lines = []
    for f in by_severity(findings):
        lines.append(f"{marks.get(f.get('severity'), '[ ]')} {f.get('what', '')}")
        if f.get("why"):
            lines.append(f"      why: {f['why']}")
        if f.get("fix"):
            lines.append(f"      fix: {f['fix']}")
    return "\n".join(lines)

