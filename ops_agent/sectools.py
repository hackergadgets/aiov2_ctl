"""The security tool catalogue and its presets, as plain data and functions with no Qt.

A preset is a command to read, not a command to run. Nothing in this module starts a program: it fills in a
command line and hands back text for the terminal prompt. The rule that a preset is typed and never run comes
from Stephen Paul's Openseason (github.com/stephenbuildsstuff/openseason); the code here is written fresh.

typed_text() is the only way from a preset to text. It refuses anything that is not plain printable characters,
so there is never a newline (or any other control character) in it that could press Enter for the person.

The groups match the installer's features, and the catalogue is the same on every distribution: what is there is
found by looking for the program, never by asking which system this is.
"""
import ipaddress
import json
import os
import re
import shlex
import shutil
from collections import namedtuple
from urllib.parse import urlsplit

NOTICE = "Use these only on systems you own or have written permission to test."
TYPED_NOTE = "A preset is typed at the prompt for you to read. Nothing runs until you press Enter."

# Group key, title, the installer feature that brings its tools in.
GROUPS = (
    ("network", "Network discovery", "nettools"),
    ("web", "Web and DNS", "webtools"),
    ("passwords", "Passwords and hashes", "passtools"),
    ("wireless", "Wireless and capture", "wirelesstools"),
)
FEATURE_OF = {key: feature for key, _title, feature in GROUPS}
GROUP_TITLES = {key: title for key, title, _feature in GROUPS}

# programs: the names the tool goes by, first match wins. help: the arguments that print its help, or None to
# open its manual page instead, for tools that want root, a radio or a target before they will say anything.
# base: part of the system itself, so no installer group is offered. note: why there are no presets.
Tool = namedtuple("Tool", "key group programs help summary aliases base note")
# command: the words of the command, the first being the tool's program unless it is "sudo". {names} are fields.
Preset = namedtuple("Preset", "tool title command")

HELP_ONLY = "Help only: it can knock devices off the air, so there are no presets for it here."
GUESSING = "Help only: it guesses logins on a live service, which can lock accounts."


def _t(key, group, help_args, summary, aliases="", programs=(), base=False, note=""):
    return Tool(key, group, tuple(programs) or (key,), help_args, summary, aliases, base, note)


TOOLS = (
    _t("ip", "network", ("help",), "Shows this kit's own addresses, routes and the neighbours it has talked to.",
       "address route neighbour arp", base=True),
    _t("nmap", "network", ("--help",), "Finds devices on a network and the ports they have open.",
       "port scan ping sweep"),
    _t("arp-scan", "network", ("--help",), "Finds devices on the local network by asking for each address.",
       "arp sweep"),
    _t("netdiscover", "network", None, "Finds devices on the local network, or just listens for them.", "arp passive"),
    _t("masscan", "network", ("--help",), "Checks a few ports across a large network.", "port scan"),
    _t("nbtscan", "network", None, "Lists Windows and Samba names on a network.", "netbios windows"),
    _t("smbclient", "network", ("--help",), "Lists and opens shared folders.", "samba windows shares"),
    _t("snmpwalk", "network", ("--help",), "Reads what a device says about itself over SNMP.", "snmp printer router"),
    _t("onesixtyone", "network", None, "Checks which SNMP community name a device answers to.", "snmp"),
    _t("sslscan", "network", ("--help",), "Lists the encryption a secure service offers.", "tls ssl certificate"),
    _t("testssl", "network", ("--help",), "Checks a secure service for known encryption faults.", "tls ssl certificate",
       programs=("testssl", "testssl.sh")),

    _t("nikto", "web", None, "Checks a web server for known problems and forgotten files.", "website scanner"),
    _t("whatweb", "web", ("--help",), "Says what a website is built with.", "website fingerprint"),
    _t("dirb", "web", None, "Looks for pages and folders from a word list.", "directories content"),
    _t("gobuster", "web", ("--help",), "Looks for pages, folders or names from a word list.",
       "directories content dns"),
    _t("ffuf", "web", ("-h",), "Tries a word list in any part of a web request.", "fuzz directories"),
    _t("wfuzz", "web", ("--help",), "Tries a word list in any part of a web request.", "fuzz"),
    _t("sqlmap", "web", ("-h",), "Tests a web address for database injection.", "sql injection"),
    _t("dnsrecon", "web", ("-h",), "Lists the DNS records a domain publishes.", "dns records"),
    _t("dnsenum", "web", ("--help",), "Lists a domain's name servers, mail servers and hosts.", "dns records"),
    _t("whois", "web", ("--help",), "Shows who a domain or address is registered to.", "domain owner registration"),

    _t("john", "passwords", ("--help",), "Tests how strong the passwords behind a file of hashes are.",
       "john the ripper crack"),
    _t("hashcat", "passwords", ("--help",), "Tests password hashes using the processor or graphics chip.",
       "crack benchmark"),
    _t("hydra", "passwords", ("-h",), "Tests logins on a network service.", "login", note=GUESSING),
    _t("medusa", "passwords", None, "Tests logins on a network service.", "login", note=GUESSING),
    _t("ncrack", "passwords", ("--help",), "Tests logins on a network service.", "login", note=GUESSING),
    _t("cewl", "passwords", ("--help",), "Makes a word list from the words on a website.", "wordlist"),
    _t("crunch", "passwords", None, "Makes a word list from a pattern.", "wordlist"),

    _t("iw", "wireless", ("help",), "Shows the wireless interfaces and what they are joined to.",
       "wifi interface", base=True),
    _t("aircrack-ng", "wireless", ("--help",), "Looks inside a wireless capture for a handshake to test.",
       "wifi wpa handshake"),
    _t("airodump-ng", "wireless", ("--help",), "Lists wireless networks from an interface in monitor mode.",
       "wifi capture"),
    _t("airmon-ng", "wireless", None, "Puts a wireless interface in and out of monitor mode.", "wifi monitor"),
    _t("aireplay-ng", "wireless", ("--help",), "Sends made-up wireless frames.", "wifi deauth inject", note=HELP_ONLY),
    _t("hcxpcapngtool", "wireless", ("--help",), "Turns a wireless capture into hashes for hashcat.",
       "hcxtools wifi convert"),
    _t("hcxdumptool", "wireless", ("--help",), "Records wireless handshakes, prompting devices for them.",
       "wifi capture",
       note=HELP_ONLY),
    _t("reaver", "wireless", None, "Tests the WPS PIN on an access point.", "wifi wps", note=HELP_ONLY),
    _t("bully", "wireless", None, "Tests the WPS PIN on an access point.", "wifi wps", note=HELP_ONLY),
    _t("wifite", "wireless", None, "Runs several wireless tests one after another.", "wifi automatic", note=HELP_ONLY),
    _t("bettercap", "wireless", ("-h",), "Watches and tests wired, wireless and Bluetooth networks.", "wifi mitm",
       note=HELP_ONLY),
    _t("macchanger", "wireless", ("--help",), "Shows or changes an interface's hardware address.", "mac address"),
    _t("wireshark", "wireless", ("--help",), "Opens captures and live traffic in a window.", "packets pcap sniff"),
    _t("tshark", "wireless", ("--help",), "Wireshark for the terminal.", "packets pcap sniff"),
)
BY_KEY = {tool.key: tool for tool in TOOLS}

PRESETS = (
    Preset("ip", "Devices this kit has already talked to", ("ip", "neigh")),
    Preset("ip", "This kit's own addresses", ("ip", "-brief", "address")),
    Preset("nmap", "Who is on my network", ("nmap", "-sn", "{network}")),
    Preset("nmap", "Open ports on one device", ("nmap", "{address}")),
    Preset("nmap", "Services and versions on one device", ("nmap", "-sV", "{address}")),
    Preset("arp-scan", "Who is on this interface's network",
           ("sudo", "arp-scan", "--interface={interface}", "--localnet")),
    Preset("netdiscover", "Listen for devices without asking", ("sudo", "netdiscover", "-p", "-i", "{interface}")),
    Preset("masscan", "Web servers across a network, slowly",
           ("sudo", "masscan", "{network}", "-p80,443", "--rate", "100")),
    Preset("nbtscan", "Windows names on a network", ("nbtscan", "{network}")),
    Preset("smbclient", "Shared folders on one device", ("smbclient", "-N", "-L", "{address}")),
    Preset("snmpwalk", "Ask a device to describe itself",
           ("snmpwalk", "-v2c", "-c", "public", "{address}", "1.3.6.1.2.1.1")),
    Preset("onesixtyone", "Does a device answer to 'public'", ("onesixtyone", "{address}", "public")),
    Preset("sslscan", "Encryption offered by a site", ("sslscan", "{domain}")),
    Preset("testssl", "Full encryption check of a site", ("testssl", "{domain}")),

    Preset("nikto", "Check a web server for known problems", ("nikto", "-h", "{url}")),
    Preset("whatweb", "What a website is built with", ("whatweb", "{url}")),
    Preset("dirb", "Look for pages and folders", ("dirb", "{url}", "{wordlist}")),
    Preset("gobuster", "Look for pages and folders", ("gobuster", "dir", "-u", "{url}", "-w", "{wordlist}")),
    Preset("ffuf", "Look for pages, 20 a second", ("ffuf", "-rate", "20", "-w", "{wordlist}", "-u", "{url}/FUZZ")),
    Preset("wfuzz", "Look for pages, hiding those not found",
           ("wfuzz", "--hc", "404", "-w", "{wordlist}", "{url}/FUZZ")),
    Preset("sqlmap", "Test one web address", ("sqlmap", "-u", "{url}")),
    Preset("dnsrecon", "Records for a domain", ("dnsrecon", "-d", "{domain}")),
    Preset("dnsenum", "Servers and hosts for a domain", ("dnsenum", "--noreverse", "{domain}")),
    Preset("whois", "Who a domain is registered to", ("whois", "{domain}")),

    Preset("john", "Test a file of hashes", ("john", "{hashes}")),
    Preset("john", "Show what has been found so far", ("john", "--show", "{hashes}")),
    Preset("hashcat", "Which sort of hash is this", ("hashcat", "--identify", "{hashes}")),
    Preset("hashcat", "How fast this kit tests MD5", ("hashcat", "-b", "-m", "0")),
    Preset("cewl", "Word list from one website", ("cewl", "-d", "1", "{url}")),
    Preset("crunch", "Every four digit PIN", ("crunch", "4", "4", "0123456789")),

    Preset("iw", "Wireless interfaces on this kit", ("iw", "dev")),
    Preset("iw", "What an interface is joined to", ("iw", "dev", "{wireless}", "link")),
    Preset("aircrack-ng", "Is there a handshake in a capture", ("aircrack-ng", "{capture}")),
    Preset("airodump-ng", "List networks (needs monitor mode)", ("sudo", "airodump-ng", "{wireless}")),
    Preset("airmon-ng", "What would get in the way of monitor mode", ("sudo", "airmon-ng", "check")),
    Preset("hcxpcapngtool", "Turn a capture into hashes", ("hcxpcapngtool", "-o", "hashes.22000", "{capture}")),
    Preset("macchanger", "Show an interface's hardware address", ("macchanger", "-s", "{interface}")),
    Preset("wireshark", "Open a saved capture", ("wireshark", "-r", "{capture}")),
    Preset("tshark", "Watch traffic on one interface", ("sudo", "tshark", "-i", "{interface}")),
    Preset("tshark", "Read a saved capture", ("tshark", "-r", "{capture}")),
)


def presets_for(key):
    return [preset for preset in PRESETS if preset.tool == key]


# ---- what is installed -------------------------------------------------------------------------------------------

# A Debian user's own PATH leaves these out, though several of the tools live there.
SBIN = ("/usr/local/sbin", "/usr/sbin", "/sbin")


def find_program(tool, path=None, which=shutil.which):
    """(name, full path) of the first of a tool's programs that is here, or None. Looks in the sbin folders too,
    so a tool that needs root is not reported missing just because the person's PATH leaves them out."""
    path = os.environ.get("PATH", os.defpath) if path is None else path
    wide = os.pathsep.join([path, *SBIN])
    for name in tool.programs:
        found = which(name, path=wide)
        if found:
            return name, found
    return None


def installed_tools(path=None, which=shutil.which):
    """{tool key: (name, full path)} for every tool that is here."""
    found = {tool.key: find_program(tool, path, which) for tool in TOOLS}
    return {key: value for key, value in found.items() if value}


def _matches(tool, terms):
    text = " ".join((tool.key, *tool.programs, tool.summary, tool.aliases, GROUP_TITLES[tool.group],
                     *(preset.title for preset in presets_for(tool.key)))).casefold()
    return all(term in text for term in terms)


def grouped(query=""):
    """[(group key, title, [Tool])] matching every word of `query`, without the empty groups. Preset titles count,
    so "who is on my network" finds nmap."""
    terms = query.casefold().split()
    out = []
    for key, title, _feature in GROUPS:
        tools = [tool for tool in TOOLS if tool.group == key and _matches(tool, terms)]
        if tools:
            out.append((key, title, tools))
    return out


def missing_feature(tool, installed):
    """The installer feature to offer for a tool that is not here, or ''."""
    return "" if tool.key in installed or tool.base else FEATURE_OF[tool.group]


# ---- the fields of a preset --------------------------------------------------------------------------------------

FIELDS = {
    "network": ("Network", "The network, such as 192.168.1.0/24"),
    "address": ("Address", "The device's IPv4 address or name"),
    "interface": ("Interface", "The network interface, such as eth0"),
    "wireless": ("Wireless interface", "The wireless interface, such as wlan0"),
    "url": ("Web address", "The web address, starting http:// or https://"),
    "domain": ("Domain", "The domain or site name, such as example.org"),
    "wordlist": ("Word list", "The word list file"),
    "hashes": ("Hash file", "The file of hashes"),
    "capture": ("Capture file", "The saved capture file"),
}
FILE_FIELDS = ("wordlist", "hashes", "capture")
WIDEST_NETWORK = 16                         # a slip such as /1 must not become a sweep of half the internet
_FIELD = re.compile(r"\{(\w+)\}")
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOST = re.compile(rf"{_LABEL}(?:\.{_LABEL})*\.?")
_INTERFACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}")


def fields_of(preset):
    """The fields a preset needs, in the order they appear in the command."""
    out = []
    for word in preset.command:
        out += [name for name in _FIELD.findall(word) if name not in out]
    return out


def _host(text):
    """True for an IPv4 address or a host name. A name whose last part is all digits is a mistyped address."""
    try:
        ipaddress.IPv4Address(text)
        return True
    except ValueError:
        last = text.rstrip(".").rpartition(".")[2]
        return len(text) <= 253 and bool(_HOST.fullmatch(text)) and not last.isdigit()


def check_field(field, value, isfile=os.path.isfile, home=None):
    """(the value to use, '') or ('', what is wrong with it, in plain words)."""
    text = (value or "").strip()
    if not text:
        return "", "Nothing was entered."
    if not text.isprintable():
        return "", "That has a line break or a hidden character in it."
    if field == "network":
        try:
            net = ipaddress.IPv4Network(text, strict=False)
        except ValueError:
            return "", "That is not a network. It should look like 192.168.1.0/24."
        if net.prefixlen < WIDEST_NETWORK:
            return "", f"That is too wide. The widest network accepted here is /{WIDEST_NETWORK}."
        return str(net), ""
    if field == "address":
        return (text, "") if _host(text) else ("", "That is not an IPv4 address or a device name.")
    if field in ("interface", "wireless"):
        return (text, "") if _INTERFACE.fullmatch(text) else ("", "That is not an interface name.")
    if field == "domain":
        if _host(text) and "." in text.strip("."):
            return text, ""
        return "", "That is not a domain. It should look like example.org."
    if field == "url":
        try:
            parts = urlsplit(text)
            _ = parts.port                      # a bad port is only noticed when it is read
            good = parts.scheme in ("http", "https") and _host(parts.hostname or "") and " " not in text
        except ValueError:
            good = False
        if good:
            return text.rstrip("/"), ""
        return "", "That is not a web address. It should start http:// or https://."
    if field in FILE_FIELDS:
        home = home or os.path.expanduser("~")
        path = os.path.normpath(os.path.join(home, text[2:] if text.startswith("~/") else text))
        return (path, "") if isfile(path) else ("", f"There is no file at {path}.")
    return "", "This field is not known."


# ---- suggestions, from command output handed in ------------------------------------------------------------------

ADDRESS_COMMAND = ("ip", "-json", "address")
ROUTE_COMMAND = ("ip", "-json", "route")
WORDLISTS = ("/usr/share/dirb/wordlists/common.txt", "/usr/share/wordlists/dirb/common.txt",
             "/usr/share/john/password.lst", "/usr/share/wordlists/rockyou.txt")


def _rows(text):
    try:
        rows = json.loads(text or "[]")
    except (TypeError, ValueError):
        return []
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _unique(values):
    return list(dict.fromkeys(value for value in values if value))


def interfaces(address_text, route_text=""):
    """Interface names, the one with the default route first, without loopback."""
    names = [row.get("ifname") for row in _rows(address_text) if row.get("ifname") != "lo"]
    names = [name for name in names if isinstance(name, str) and _INTERFACE.fullmatch(name)]
    default = [row.get("dev") for row in _rows(route_text) if row.get("dst") == "default"]
    return _unique([name for name in default if name in names] + names)


def wireless_interfaces(address_text):
    """Interfaces that are wireless by name. Both systems call them wl-something, or mon when listening."""
    return [name for name in interfaces(address_text) if name.startswith(("wl", "mon")) or name.endswith("mon")]


def gateways(route_text):
    """The default gateways, in the order the system would use them."""
    found = [row.get("gateway") for row in _rows(route_text) if row.get("dst") == "default"]
    return _unique([gateway for gateway in found if isinstance(gateway, str) and _host(gateway)])


def networks(address_text, route_text=""):
    """This kit's own IPv4 networks, the default route's first. Only private ranges are offered, and none wider
    than a preset would accept: a public range is not this kit's to suggest."""
    by_name = {}
    for row in _rows(address_text):
        for info in row.get("addr_info") or ():
            if not isinstance(info, dict) or info.get("family") != "inet":
                continue
            try:
                net = ipaddress.IPv4Network(f"{info.get('local')}/{info.get('prefixlen')}", strict=False)
            except ValueError:
                continue
            if not net.is_private or net.is_loopback or net.is_link_local:
                continue
            if WIDEST_NETWORK <= net.prefixlen <= 30:
                by_name.setdefault(row.get("ifname"), []).append(str(net))
    return _unique([net for name in interfaces(address_text, route_text) for net in by_name.get(name, ())])


def suggestions(field, address_text="", route_text="", recent=None, isfile=os.path.isfile):
    """What to offer for a field: what was typed before first, then what this kit knows about itself."""
    kit = {
        "network": lambda: networks(address_text, route_text),
        "address": lambda: gateways(route_text),
        "interface": lambda: interfaces(address_text, route_text),
        "wireless": lambda: wireless_interfaces(address_text),
        "url": lambda: ["http://" + gateway for gateway in gateways(route_text)],
        "wordlist": lambda: [path for path in WORDLISTS if isfile(path)],
    }.get(field, list)()
    before = (recent or {}).get(field)
    before = [value for value in before if isinstance(value, str)] if isinstance(before, list) else []
    # Checked again on the way out: the file they are kept in can be edited, and a file can have gone since.
    return _unique(check_field(field, value, isfile)[0] for value in before + kit)


# ---- what was typed before ---------------------------------------------------------------------------------------

KEEP = 5


def remember(recent, field, value):
    """A copy of `recent` with `value` at the front of its field, keeping the last few."""
    recent = dict(recent) if isinstance(recent, dict) else {}
    before = recent.get(field)
    recent[field] = _unique([value] + (before if isinstance(before, list) else []))[:KEEP]
    return recent


def load_recent(path):
    try:
        with open(path, encoding="utf-8") as stream:
            values = json.load(stream)
    except (OSError, ValueError):
        return {}
    return values if isinstance(values, dict) else {}


def save_recent(path, recent):
    """Keep what was typed, readable by this person only: it can name the systems they look after. True when it
    was saved. An empty record removes the file."""
    try:
        if not recent:
            if os.path.exists(path):
                os.unlink(path)
            return True
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        temporary = path + ".tmp"
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(recent, stream)
        os.replace(temporary, path)
        return True
    except OSError:
        return False


# ---- the text for the prompt -------------------------------------------------------------------------------------

def typed_text(preset, values=None, program=None, path=None, isfile=os.path.isfile):
    """The preset as one line of text for the prompt, never with a newline. Every value is checked again and quoted
    for the shell, so nothing typed into a field can become a second command. ValueError when a field is missing
    or wrong. `program` is find_program()'s answer: its name is used, or its full path when the person's own PATH
    would not find it."""
    good = {}
    for field in fields_of(preset):
        good[field], wrong = check_field(field, (values or {}).get(field), isfile)
        if wrong:
            raise ValueError(f"{FIELDS[field][0]}: {wrong}")
    words = list(preset.command)
    if program:
        name, full = program
        at = 1 if words[0] == "sudo" else 0
        folders = (os.environ.get("PATH", os.defpath) if path is None else path).split(os.pathsep)
        # sudo looks in the sbin folders by itself, so the short name is easier to read there.
        words[at] = name if at or os.path.dirname(full) in folders else full
    text = " ".join(shlex.quote(_FIELD.sub(lambda match: good[match.group(1)], word)) for word in words)
    if not text.isprintable():
        raise ValueError("The command has a line break or a hidden character in it.")
    return text


def preview(preset):
    """The command as shown on the page, with its fields named."""
    return " ".join(_FIELD.sub(lambda match: "<" + FIELDS[match.group(1)][0].lower() + ">", word)
                    for word in preset.command)


# ---- help --------------------------------------------------------------------------------------------------------

# Arguments: the shell to leave open, the tool's name, then the help command itself (nothing for a manual page).
_HELP_SCRIPT = """shell=$1; name=$2; shift 2
if [ $# -gt 0 ]; then
    if command -v less >/dev/null 2>&1; then
        "$@" </dev/null 2>&1 | less -FRX '-PsArrows scroll, q leaves the help'
    else
        "$@" </dev/null 2>&1
    fi
elif man -w "$name" >/dev/null 2>&1; then
    man "$name"
else
    printf 'There is no manual page for %s on this system.\\n' "$name"
fi
exec "$shell" -l
"""


def help_argv(tool, program, shell):
    """What a new terminal runs (the program, then its argv) to show a tool's help and then stay open as a shell.
    The arguments come from the catalogue alone, never from a field, and only ever ask for help."""
    name, full = program
    return ["/bin/sh", "sh", "-c", _HELP_SCRIPT, "help", shell, name] + ([full, *tool.help] if tool.help else [])
