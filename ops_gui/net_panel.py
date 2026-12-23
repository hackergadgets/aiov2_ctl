"""
The Network tab: your wired link and the hosts around you, through `aiov2_ctl --net` (one backend with the CLI).

What it does by default is only read: the link (cable, speed, address) and the neighbours the system already
knows. Listening is passive (it hears what hosts announce, sends nothing) and takes thirty seconds. The two
active actions, a sweep of your own subnet and a port check of one host, ask first, only work on your own private
network, and say what they will do. Nothing here attacks, spoofs or guesses passwords.
The helpers at the top are pure so they can be tested without a cable.
"""
import json
import shutil
import subprocess
import threading
import time


LISTEN_ARGS = ["sudo", "-n", "aiov2_ctl", "--net", "listen", "--seconds", "30", "--json"]
SWEEP_ARGS = ["sudo", "-n", "aiov2_ctl", "--net", "sweep", "--yes", "--json"]
STATUS_ARGS = ["aiov2_ctl", "--net", "status", "--json"]
NEIGH_ARGS = ["aiov2_ctl", "--net", "neighbors", "--json"]
MODEM_LOOK_S = 30                        # a 4G modem is looked for this often while the page shows


def ports_args(host):
    return ["aiov2_ctl", "--net", "ports", host, "--yes", "--json"]


def link_summary(info):
    """(headline, detail, level) for the link card from one interface dict of `--net status --json`."""
    if not info:
        return "NO WIRED PORT", "No wired network interface was found.", "off"
    name = info.get("name", "eth")
    if not info.get("carrier"):
        return f"{name.upper()}  NO LINK", info.get("hint") or "Plug a cable in.", "warn"
    speed = f"{info['speed_mbps']} Mbit/s" if info.get("speed_mbps") else "link up"
    addrs = ", ".join(info.get("addresses") or []) or "waiting for an address (DHCP)"
    return f"{name.upper()}  {speed}", addrs, "good"


def modem_card(st):
    """(headline, detail, action) for the 4G card from `--modem status --json`, or None when there is no modem and
    no connection was set up. The action is what its button does: 'up', 'down' or '' for nothing."""
    st = st if isinstance(st, dict) else {}
    modems, link = st.get("modems") or [], st.get("connection") or {}
    if not modems and not link.get("set_up"):
        return None
    if not modems:
        return "NO MODEM", "Plug the modem in. It can take half a minute to appear.", ""
    best = max(modems, key=lambda m: (m["state"] == "connected", m["state"] == "registered"))
    words = {"registered": "READY"}.get(best["state"], best["state"].upper())
    if link.get("active"):
        action = "down"
    else:
        action = "up" if link.get("set_up") and best["state"] not in ("locked", "failed") else ""
    lines = [best["summary"] + ".", *(st.get("notes") or [])]
    if not link.get("set_up"):
        lines.append("To use it, run aiov2_ctl --modem setup with the APN from your mobile provider.")
    return f"{words}  {best['network']}".strip(), "\n".join(lines), action


def can_probe(info):
    """Active actions need a link and an address."""
    return bool(info and info.get("carrier") and info.get("addresses"))


def merge_hosts(*lists):
    """One row per MAC from neighbours, a listen and a sweep: the addresses, names and sources of each."""
    hosts = {}
    for source, rows in lists:
        for r in rows or []:
            if not isinstance(r, dict):
                continue
            mac = (r.get("mac") or "").lower()
            if not mac:
                continue
            h = hosts.setdefault(mac, {"mac": mac, "ip": "", "name": "", "vendor": "", "via": []})
            for key in ("ip", "name", "vendor"):
                if r.get(key) and not h[key]:
                    h[key] = r[key]
            if source not in h["via"]:
                h["via"].append(source)
    rows = list(hosts.values())

    def order(h):
        try:
            return tuple(int(x) for x in h["ip"].split(", ")[0].split("."))
        except ValueError:
            return (999, 0, 0, 0)
    return sorted(rows, key=order)


AIR_KEEP = 600.0                         # a device last heard on the air longer ago than this is not matched


def wifi_note(mac, air, now):
    """What Survey has heard of this host on Wi-Fi, matched by address: the network it is using and how strongly
    it is heard here. '-' when Survey has not heard it (it may be wired, or Survey may not have run)."""
    seen = (air or {}).get((mac or "").lower())
    if not seen or now - (seen.get("last") or 0) > AIR_KEEP:
        return "-"
    rssi = seen.get("rssi")
    return (seen.get("network") or "a network") + (f", {rssi:.0f} dBm" if isinstance(rssi, (int, float)) else "")


def host_columns(air):
    """The table's headings. The Wi-Fi column is only there once Survey has heard devices to match against."""
    return ["Address", "Name", "Maker", "MAC", "Seen by"] + (["On Wi-Fi"] if air else [])


def host_table_rows(hosts, air=None, now=0.0):
    rows = [(h["ip"] or "-", h["name"] or "-", h["vendor"] or "-", h["mac"], ", ".join(h["via"])) for h in hosts]
    return [row + (wifi_note(h["mac"], air, now),) for row, h in zip(rows, hosts)] if air else rows


STRETCH_COL = 1                          # the Name column stretches; the rest are sized to their contents


def plan_table_update(old_order, old_cells, new_order, new_cells):
    """Work out the least the neighbour table must change to show the rows wanted.

    old_order/new_order are the row keys (host MACs) in display order; old_cells/new_cells
    map each key to a tuple of its cell texts. Returns (row_count, cell_writes, resize_cols)
    where cell_writes lists (row, col, text) for only the cells whose text differs from what
    that position holds now, and resize_cols is the sorted content columns whose width may have
    changed. A steady list, where only the shown precision of a cell is unchanged, yields no
    writes and no resizes, so the table is left alone.
    """
    row_count = len(new_order)
    writes = []
    resize = set()
    for row, key in enumerate(new_order):
        cells = new_cells[key]
        prev_key = old_order[row] if row < len(old_order) else None
        prev = old_cells.get(prev_key) if prev_key is not None else None
        for col, text in enumerate(cells):
            if prev is None or col >= len(prev) or prev[col] != text:
                writes.append((row, col, text))
                if col != STRETCH_COL:
                    resize.add(col)
    for key in old_order[row_count:]:                        # rows dropped off the end may have been the widest
        for col in range(len(old_cells.get(key, ()))):
            if col != STRETCH_COL:
                resize.add(col)
    return row_count, writes, sorted(resize)


def hosts_by_mac(hosts):
    """{mac: {'ip', 'name'}} for Survey, so a device it hears can be shown by the name this page knows it by."""
    return {h["mac"]: {"ip": h.get("ip", ""), "name": h.get("name", "")} for h in hosts if h.get("mac")}


def parse_json_list(text, key=None):
    """The list a --json command printed, or [] when it printed an error or nothing."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return []
    if key and isinstance(data, dict):
        data = data.get(key)
    return data if isinstance(data, list) else []


def error_line(text):
    for line in (text or "").splitlines():
        if line.startswith("Error:"):
            return line[6:].strip()
    return ""


def sweep_warning(info):
    addr = ", ".join((info or {}).get("addresses") or [])
    return (f"Sweep {addr}? This sends one ARP request to every address on your own subnet, about a hundred a "
            "second, and lists who answers. It never leaves your network. Only do this on a network you own or "
            "have permission to look at.")


def ports_warning(host):
    return (f"Check {host}? This opens an ordinary TCP connection to about twenty common ports on that one "
            "machine to see which are open. Only do this on a machine you own or have permission to check.")


TIER_LABELS = (("quick", "Quick"), ("profile", "Profile"), ("deep", "Deep"))


def scan_link(info):
    """(link, own) for ops_agent.netscan from one interface of `--net status`: link = {'iface', 'net'}."""
    import ipaddress
    addrs = (info or {}).get("addresses") or []
    for a in addrs:
        try:
            iface = ipaddress.ip_interface(a)
        except ValueError:
            continue
        if iface.version == 4:
            own = [str(ipaddress.ip_interface(x).ip) for x in addrs if ":" not in x]
            return {"iface": info.get("name", ""), "net": str(iface.network)}, own
    return None, []


def scan_hosts(profiles):
    """Scan profiles as rows merge_hosts takes: the guess stands in for a name."""
    return [{"mac": p.get("mac") or "", "ip": p.get("ip") or "", "name": p.get("guess") or "",
             "vendor": p.get("maker") or ""} for p in profiles or [] if not p.get("is_kit")]


def progress_text(d):
    """One line for the progress label from a NmapRunner on_progress dict."""
    return "Step %d of %d: %s (%d%%)" % (d.get("step", 0), d.get("steps", 0), d.get("label", ""),
                                         int(d.get("pct") or 0))


def scan_summary(result):
    """The note after a scan from a NmapRunner on_done dict."""
    if result.get("error"):
        return "Scan ended: %s." % result["error"]
    profs, found = result.get("profiles") or [], result.get("findings") or []
    text = "Scan found %d devices" % len(profs)
    if not found:
        return text + " and nothing to flag."
    return text + ", %d things to check: %s" % (len(found), " ".join(f["what"] for f in found[:3]))


def report_meta(tier, link, gentle, folder=None):
    """What the draft report says about the scan it came from, and the scan folder report.html goes in."""
    from ops_agent import netscan
    return {"iface": (link or {}).get("iface"), "tier": netscan.TIER_TITLE.get(tier, tier),
            "net": (link or {}).get("net"), "gentle": bool(gentle),
            "when": time.strftime("%Y-%m-%d %H:%M"), "folder": folder}


def report_saved_text(path):
    return ("Draft report saved to %s." % path) if path else "Draft report shown, but report.html could not be saved."


def speed_consent(server, url):
    """Show the destination without exposing credentials or query strings."""
    import re
    from urllib.parse import urlsplit

    if server:
        if not re.fullmatch(r"[a-zA-Z0-9:][a-zA-Z0-9.:-]{0,252}", server):
            raise ValueError("Enter an iperf3 hostname or IP address.")
        action = f"Run iperf3 against {server} for ten seconds? This can use a lot of data."
    else:
        try:
            address = urlsplit(url)
            valid = (address.scheme == "https" and address.hostname and address.username is None
                     and re.fullmatch(r"[a-zA-Z0-9.:\[\]-]+", address.netloc)
                     and address.port != 0 and not any(c.isspace() for c in url))
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("Enter an HTTPS download address without credentials.")
        action = f"Download up to 25 MB from {address.netloc}?"
    return (action + " The server sees your IP address. Data charges may apply. "
            "The system chooses the connection. Continue only if this is your network "
            "and you have permission to test this server.")


def speed_measurement(result):
    """Keep only a local timestamp and measured values, never the URL or a server response."""
    if not isinstance(result, dict) or result.get("method") not in ("http", "iperf3"):
        return None
    values = {"method": result["method"]}
    for key in ("mbps", "seconds", "jitter_ms", "first_byte_ms"):
        value = result.get(key)
        if value is None and key in ("jitter_ms", "first_byte_ms"):
            continue
        if type(value) not in (int, float) or not 0 <= value <= 1e12:
            return None
        values[key] = value
    if not values["seconds"]:
        return None
    return time.strftime("%Y-%m-%d %H:%M") + " · " + speed_summary(values)


def speed_summary(r):
    """One line from ops_agent.netscan.speed_test's result, or its error text."""
    if isinstance(r, str):
        return "Speed test failed: %s" % r
    text = "Download %.1f Mbit/s over %g s (%s)" % (r.get("mbps") or 0, r.get("seconds") or 0, r.get("method"))
    if r.get("jitter_ms") is not None:
        text += ", jitter %.1f ms" % r["jitter_ms"]
    if r.get("first_byte_ms") is not None:
        text += ", first byte %.0f ms" % r["first_byte_ms"]
    return text + "."


# ---- passive traffic (ops_agent.traffic) and the MQTT bridge readout (ops_agent.mqtt_bridge). Both are off
# until their Settings flag is on. Traffic only listens, and only on your own private subnet (or one on the
# operator's authorised list), the same rule the sweep and port check follow.
TRAFFIC_FLAG = "traffic_monitor"
TRAFFIC_AUTH_KEY = "traffic_authorised"
MQTT_FLAG = "mqtt_bridge"


def win_flag(win, key):
    getter = getattr(win, "flag", None)
    if callable(getter):
        return bool(getter(key))
    return bool((getattr(win, "settings", None) or {}).get(key))


def traffic_ready(flag, info):
    """(can start, why not) for the passive traffic picture."""
    if not flag:
        return False, "Traffic monitoring is off. Switch it on in Settings to listen on your own network."
    link, _own = scan_link(info)
    if not link:
        return False, "Traffic monitoring needs a wired link with an address."
    return True, ""


# ---- the outside programs this tab runs, and the installer feature that brings all three. The tab never
# installs anything: it says what is missing and opens that feature's row in Settings > Features, where the
# packages are reviewed before anything changes.
NET_TOOLS_FEATURE = "nettools"
NET_TOOLS = (("nmap", "Scan"), ("iperf3", "Speed test against your own server"), ("tcpdump", "Traffic listening"))
SETUP_TOOLS_LABEL = "Set up network tools"


def missing_tools(which=None):
    """The names of the tab's programs that are not on PATH, in the order of NET_TOOLS."""
    which = which or shutil.which
    return tuple(name for name, _ in NET_TOOLS if not which(name))


def tool_missing_text(tool, offer=True):
    """What a control says in place of starting when its program is missing."""
    use = dict(NET_TOOLS)[tool]
    return (f"{use} needs {tool}, which is not installed."
            + (f" Choose {SETUP_TOOLS_LABEL} to review and add it." if offer else
               " Add the Network tools feature with the installer."))


def tools_notice(missing, offer=True):
    """The standing line under the scan controls while a program is missing, '' when all are there."""
    if not missing:
        return ""
    uses = dict(NET_TOOLS)
    names = ", ".join(f"{name} ({uses[name][0].lower()}{uses[name][1:]})" for name in missing)
    return (f"Not installed: {names}. "
            + (f"{SETUP_TOOLS_LABEL} opens the Network tools feature in Settings > Features. "
               "Nothing is installed until you review and approve the packages there." if offer else
               "Add the Network tools feature with the installer."))


def mqtt_text(flag, settings, bridge=None):
    """One line on the MQTT bridge: off, configured but idle, connected or failing."""
    if not flag:
        return "MQTT bridge off."
    s = settings or {}
    where = f"{s.get('host') or 'localhost'}:{s.get('port') or 1883}"
    if bridge is None:
        return f"MQTT bridge on, broker {where}, not running."
    if getattr(bridge, "client", None) is not None:
        return f"MQTT bridge connected to {where}, {getattr(bridge, 'sent', 0)} messages sent."
    err = getattr(bridge, "last_error", "")
    return f"MQTT bridge on, broker {where}, not connected" + (f": {err}." if err else ".")


def tether_row(on, state, why="", paused=False):
    """The read-only phone tether line: the keeper's state and what it is waiting on. power_tools words the
    off and paused cases; the switch itself lives on the Power tab and in Settings."""
    from ops_gui.power_tools import tether_text
    if not on or paused:
        return "Phone tether: " + tether_text(on, state, why, paused)
    words = f"Phone tether: {state or 'no status from aiov2-phone-link.service (is it running?)'}"
    why = (why or "").strip()
    return f"{words}. {why[:1].upper()}{why[1:]}" if why else words


def tether_status(win):
    from ops_gui.power_tools import read_tether
    try:
        return tether_row(win_flag(win, "tether_keeper"), *read_tether())
    except Exception:
        return "Phone tether: unknown."


def usb_tether_status():
    """A phone's USB tether (Android or iPhone) as a read-only line, '' while no phone is on USB."""
    from ops_gui import usb_tether
    return usb_tether.read_text()


def build_panel(win, Switch=None):
    from .panel_widgets import no_focus_button as button
    from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
    from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFrame, QHBoxLayout, QHeaderView,
                                 QLabel, QProgressBar, QScrollArea, QSizePolicy, QTableWidget, QTableWidgetItem,
                                 QVBoxLayout, QWidget)

    def keep_height(w):
        """Never squeeze this widget below the height its text and style need (the pixel look's #tag chips)."""
        w.setSizePolicy(w.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Minimum)
        return w

    class Signals(QObject):
        done = pyqtSignal(str, str)
        scan_progress = pyqtSignal(dict)
        scan_done = pyqtSignal(dict)
        speed_done = pyqtSignal(object)
        modem = pyqtSignal(str, str)

    class Page(QWidget):
        def __init__(self):
            super().__init__()
            self.info, self.lists, self.busy = None, {"known": [], "heard": [], "swept": [], "scanned": []}, False
            self.signals = Signals()
            self.signals.done.connect(self.on_done)
            self.signals.scan_progress.connect(self.on_scan_progress)
            self.signals.scan_done.connect(self.on_scan_done)
            self.signals.speed_done.connect(self.on_speed_done)
            self.signals.modem.connect(self.on_modem)
            self.modem_busy, self.modem_action, self.modem_looked = "", "", None
            self.runner, self.speeding = None, False
            self.speed_source = self.speed_link = self.speed_reading = None
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh)
            # The three cards need more height than a 480px screen leaves for a page, so they sit in a scroller
            # and each keeps the height it asks for: squeezed to fit, rows of buttons were drawn over each other.
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            self.scroller = QScrollArea()
            self.scroller.setWidgetResizable(True)
            self.scroller.setFrameShape(QFrame.Shape.NoFrame)
            self.scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.scroller.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            body = QWidget()
            root = QVBoxLayout(body)
            self.scroller.setWidget(body)
            outer.addWidget(self.scroller)
            head = QFrame()
            head.setObjectName("card")
            hl = QVBoxLayout(head)
            link_tag = keep_height(QLabel("WIRED LINK"))
            link_tag.setObjectName("tag")
            tag_row = QHBoxLayout()
            tag_row.addWidget(link_tag)
            tag_row.addStretch(1)
            hl.addLayout(tag_row)
            self.title = keep_height(QLabel("Looking for a wired port..."))
            self.title.setStyleSheet("font-size: 16pt; font-weight: bold;")
            self.detail = QLabel("")
            self.detail.setWordWrap(True)
            self.detail.setStyleSheet("font-size: 12pt; color: #9e9e9e;")
            hl.addWidget(self.title)
            hl.addWidget(self.detail)
            row = QHBoxLayout()
            self.listen_b = button("Listen 30s (passive)", self.listen)
            self.sweep_b = button("Sweep my subnet", self.sweep)
            self.ports_b = button("Check ports", self.check_ports)
            self.refresh_b = button("Refresh", self.refresh)
            for b in (self.listen_b, self.sweep_b, self.ports_b, self.refresh_b):
                row.addWidget(b)
            row.addStretch(1)
            hl.addLayout(row)
            scan_row = QHBoxLayout()
            self.tier = QComboBox()
            for key, label in TIER_LABELS:
                self.tier.addItem(label, key)
            self.gentle = QCheckBox("Gentle")
            self.gentle.setChecked(bool(getattr(win, "settings", {}).get("netscan_gentle")))
            self.scan_b = button("Scan", self.scan)
            self.speed_b = button("Speed test", self.speed)
            self.report_b = button("Report", self.show_report)
            for w in (self.tier, self.gentle, self.scan_b, self.speed_b, self.report_b):
                scan_row.addWidget(w)
            scan_row.addStretch(1)
            hl.addLayout(scan_row)
            # Shown only while one of the tab's programs is missing (check_tools, each time the tab is shown).
            self.missing = ()
            self.tools_note = QLabel("")
            self.tools_note.setWordWrap(True)
            self.tools_note.setStyleSheet("font-size: 12pt; color: #9e9e9e;")
            self.tools_b = button(SETUP_TOOLS_LABEL, self.setup_tools)
            tools_row = QHBoxLayout()
            tools_row.addWidget(self.tools_b)
            tools_row.addStretch(1)
            self.tools_note.hide()
            self.tools_b.hide()
            hl.addWidget(keep_height(self.tools_note))
            hl.addLayout(tools_row)
            self.progress = QLabel("")
            self.progress.setStyleSheet("font-size: 12pt; color: #9e9e9e;")
            self.bar = QProgressBar()
            self.bar.setRange(0, 100)
            self.progress.hide()
            self.bar.hide()
            hl.addWidget(self.progress)
            hl.addWidget(self.bar)
            root.addWidget(head)
            self.modem_box = QFrame()                         # shown by on_modem, for a modem or a saved connection
            self.modem_box.setObjectName("card")
            ml = QVBoxLayout(self.modem_box)
            modem_tag = keep_height(QLabel("4G MODEM"))
            modem_tag.setObjectName("tag")
            modem_row = QHBoxLayout()
            modem_row.addWidget(modem_tag)
            modem_row.addStretch(1)
            ml.addLayout(modem_row)
            self.modem_title = keep_height(QLabel(""))
            self.modem_title.setStyleSheet("font-size: 16pt; font-weight: bold;")
            self.modem_detail = keep_height(QLabel(""))
            self.modem_detail.setWordWrap(True)
            self.modem_detail.setStyleSheet("font-size: 12pt; color: #9e9e9e;")
            for lab in (self.modem_title, self.modem_detail):
                lab.setTextFormat(Qt.TextFormat.PlainText)
                ml.addWidget(lab)
            self.modem_b = button("Connect", self.switch_modem)
            modem_row = QHBoxLayout()
            modem_row.addWidget(self.modem_b)
            modem_row.addStretch(1)
            ml.addLayout(modem_row)
            self.modem_box.hide()
            root.addWidget(self.modem_box)
            box = QFrame()
            box.setObjectName("card")
            bl = QVBoxLayout(box)
            hosts_tag = keep_height(QLabel("NEIGHBOURS"))
            hosts_tag.setObjectName("tag")
            hosts_row = QHBoxLayout()
            hosts_row.addWidget(hosts_tag)
            hosts_row.addStretch(1)
            bl.addLayout(hosts_row)
            self.table = QTableWidget(0, 5)
            self.table.setHorizontalHeaderLabels(["Address", "Name", "Maker", "MAC", "Seen by"])
            self.table.verticalHeader().setVisible(False)
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            for col in (0, 2, 3, 4):                                  # addresses and MACs are shown whole, but the
                self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            # width is measured only when a cell that affects it changes (see fill), not on every refresh
            self.table.itemSelectionChanged.connect(self.sync)
            # Right-click a neighbour row for its menu. widgetAt returns the table's viewport, so the hooks live
            # there and the row is read with rowAt; the host is found again by its MAC in menu_do.
            self.table.viewport().menu_target_at = self._menu_target_at
            self.table.viewport().menu_do = self._menu_do
            self.table.setMinimumHeight(160)                          # a few rows, even scrolled to
            bl.addWidget(self.table)
            root.addWidget(box, 1)
            extra = QFrame()
            extra.setObjectName("card")
            el = QVBoxLayout(extra)
            traffic_tag = keep_height(QLabel("TRAFFIC (PASSIVE)"))
            traffic_tag.setObjectName("tag")
            el.addWidget(traffic_tag)
            from ops_agent import traffic as traffic_mod
            self.traffic_mod, self.capture = traffic_mod, None
            banner = QLabel(traffic_mod.BANNER)
            banner.setWordWrap(True)
            el.addWidget(keep_height(banner))
            trow = QHBoxLayout()
            self.traffic_b = button("Start listening", self.toggle_traffic)
            trow.addWidget(self.traffic_b)
            trow.addStretch(1)
            el.addLayout(trow)
            self.traffic_note = QLabel("")
            self.traffic_note.setWordWrap(True)
            self.conversation_note = QLabel("")
            self.conversation_note.setTextFormat(Qt.TextFormat.PlainText)
            self.conversation_note.setWordWrap(True)
            self.conversation_note.hide()
            self.mqtt_note = QLabel("")
            self.mqtt_note.setWordWrap(True)
            self.tether_note = QLabel("")
            self.tether_note.setWordWrap(True)
            for lab in (self.traffic_note, self.mqtt_note, self.tether_note):
                lab.setStyleSheet("font-size: 12pt; color: #9e9e9e;")
            el.addWidget(keep_height(self.traffic_note))
            el.addWidget(keep_height(self.conversation_note))
            el.addWidget(keep_height(self.mqtt_note))
            el.addWidget(keep_height(self.tether_note))
            root.addWidget(extra)
            self.note = QLabel("Listening and the neighbour list only read. Sweep and Check ports ask first.")
            self.note.setWordWrap(True)
            self.note.setStyleSheet("font-size: 12pt; color: #9e9e9e;")
            root.addWidget(self.note)
            self.hosts, self.last_profiles, self.last_findings = [], [], []
            self.last_result, self.last_meta, self.report_view = None, {}, None
            self._row_order, self._row_cells = [], {}                 # what the table shows now, keyed by MAC
            self.sync()

        def _menu_target_at(self, pos):
            """The menu for a neighbour row: check its ports (only when an active check can run and the host has
            an address), copy its address, its MAC and its name."""
            r = self.table.rowAt(pos.y())
            if not (0 <= r < len(self.hosts)):
                return None
            host = self.hosts[r]
            self._menu_mac = host["mac"]
            can_ports = bool(can_probe(self.info) and not self.busy and host["ip"])
            return ("net_host", {"can_probe": can_ports, "addr": bool(host["ip"]),
                                 "mac": bool(host["mac"]), "name": bool(host["name"])})

        def _menu_do(self, item_id):
            mac = getattr(self, "_menu_mac", "")
            r = next((i for i, h in enumerate(self.hosts) if h["mac"] == mac), -1)
            if r < 0:
                return
            host = self.hosts[r]
            if item_id == "ports":
                self.table.selectRow(r)
                self.check_ports()
            elif item_id == "copy_addr":
                win.copy_text(host["ip"], "Address copied.")
            elif item_id == "copy_mac":
                win.copy_text(host["mac"], "MAC copied.")
            elif item_id == "copy_name":
                win.copy_text(host["name"], "Name copied.")

        # ---- lifecycle: it only works while it is showing
        def showEvent(self, event):
            super().showEvent(event)
            self.fill()                                       # Survey may have heard more since last time
            self.check_tools()                                # and a program may have been added since
            self.refresh()
            self.timer.start(5000)

        def hideEvent(self, event):
            super().hideEvent(event)
            self.timer.stop()
            self.stop_traffic()
            if self.speeding:
                self.speed()

        # ---- the programs the tab runs: say which are missing and offer the installer's review, nothing more
        def can_set_up(self):
            return callable(getattr(win, "show_decoder_feature", None))

        def tool_text(self, tool):
            return tool_missing_text(tool, self.can_set_up())

        def check_tools(self):
            """Look for nmap, iperf3 and tcpdump. Only reads PATH: it starts and installs nothing."""
            was, self.missing = self.missing, missing_tools()
            offer = self.can_set_up()
            self.tools_note.setText(tools_notice(self.missing, offer))
            self.tools_note.setVisible(bool(self.missing))
            self.tools_b.setVisible(bool(self.missing) and offer)
            self.scan_b.setToolTip("nmap is not installed" if "nmap" in self.missing else "")
            self.traffic_b.setToolTip("tcpdump is not installed" if "tcpdump" in self.missing else "")
            if "tcpdump" in was and "tcpdump" not in self.missing:
                self.traffic_note.clear()                     # the line that said it was missing
            if was != self.missing:
                self.sync_extra()

        def setup_tools(self):
            """Open the Network tools row in Settings > Features. Only its own Add there starts the package
            review; nothing is installed, scanned or captured from here."""
            if not self.can_set_up():
                return
            if self.runner is not None or self.speeding or (self.capture is not None and self.capture.running()):
                # Leaving this page stops listening and a speed test. Keep running work in place.
                self.note.setText("Stop the scan, speed test or traffic listening before opening setup.")
                return
            win.show_decoder_feature(NET_TOOLS_FEATURE)

        # ---- passive traffic and the MQTT readout
        def toggle_traffic(self):
            if self.capture is not None and self.capture.running():
                self.stop_traffic()
                self.traffic_note.setText("Stopped listening.")
            else:
                self.start_traffic()
            self.sync_extra()

        def start_traffic(self):
            ok, why = traffic_ready(win_flag(win, TRAFFIC_FLAG), self.info)
            if not ok:
                self.traffic_note.setText(why)
                return
            if "tcpdump" in self.missing:
                self.traffic_note.setText(self.tool_text("tcpdump"))
                return
            link, _own = scan_link(self.info)
            authorised = (getattr(win, "settings", None) or {}).get(TRAFFIC_AUTH_KEY) or ()
            try:
                self.capture = self.traffic_mod.Capture(link["iface"], link["net"], authorised).start()
                self.traffic_note.setText(f"Listening on {link['net']}. Nothing is saved or sent.")
                win.activity.add(f"traffic: listening on {link['net']}")
            except self.traffic_mod.Refused as e:
                self.capture = None
                self.traffic_note.setText(f"Not listening: {e}.")
            except OSError as e:
                self.capture = None
                self.traffic_note.setText(f"Could not start tcpdump: {e}.")

        def stop_traffic(self):
            if self.capture is not None:
                self.capture.stop()
                self.capture = None
            self.conversation_note.clear()
            self.conversation_note.hide()

        def sync_extra(self):
            flag = win_flag(win, TRAFFIC_FLAG)
            running = self.capture is not None and self.capture.running()
            if not flag and running:                          # switched off in Settings: stop at once
                self.stop_traffic()
                running = False
            self.traffic_b.setText("Stop listening" if running else "Start listening")
            self.traffic_b.setEnabled(running or traffic_ready(flag, self.info)[0])
            if running:
                state = self.capture.traffic.state()
                self.traffic_note.setText("\n".join(self.traffic_mod.summary(state)))
                conversations = [f"{a} <-> {b} ({n})" for a, b, n in state["convs"]]
                self.conversation_note.setText("Conversations (packets)\n" +
                                               "\n".join(conversations or ["No conversations yet."]))
            elif not flag:
                self.traffic_note.setText(traffic_ready(False, self.info)[1])
            elif "tcpdump" in self.missing:
                self.traffic_note.setText(self.tool_text("tcpdump"))
            if not running:
                self.conversation_note.clear()
            self.conversation_note.setVisible(running)
            from ops_agent import mqtt_bridge
            try:
                mqtt_settings = mqtt_bridge.load_settings()
            except Exception:
                mqtt_settings = {}
            self.mqtt_note.setText(mqtt_text(win_flag(win, MQTT_FLAG), mqtt_settings,
                                             getattr(win, "mqtt_bridge", None)))
            self.tether_note.setText("\n".join(filter(None, (tether_status(win), usb_tether_status()))))

        def sync(self):
            self.sync_extra()
            ok = can_probe(self.info) and not self.busy
            self.listen_b.setEnabled(bool(self.info and self.info.get("carrier")) and not self.busy)
            self.sweep_b.setEnabled(ok)
            row = self.table.currentRow()
            self.ports_b.setEnabled(ok and 0 <= row < len(self.hosts) and bool(self.hosts[row]["ip"]))
            scanning = self.runner is not None
            self.scan_b.setText("Stop" if scanning else "Scan")
            self.scan_b.setEnabled(scanning or ok)
            self.tier.setEnabled(not scanning)
            self.gentle.setEnabled(not scanning)
            self.speed_b.setText("Cancel test" if self.speeding else "Speed test")
            self.speed_b.setEnabled(not self.speed_cancel.is_set() if self.speeding else
                                    bool(self.info and self.info.get("carrier")))
            self.report_b.setEnabled(not scanning and not self.speeding and
                                     (self.last_result is not None or self.speed_reading is not None))

        # ---- the nmap scan and the speed test, through ops_agent.netscan
        def scan(self):
            if self.runner is not None:
                self.runner.stop()
                self.note.setText("Stopping the scan...")
                return
            if "nmap" in self.missing:
                self.note.setText(self.tool_text("nmap"))
                return
            from ops_agent import netscan
            link, own = scan_link(self.info)
            tier, gentle = self.tier.currentData(), self.gentle.isChecked()
            if not link:
                self.note.setText("No IPv4 address on the wired link to scan.")
                return
            if not win.ask(netscan.scan_warning(tier, link, gentle)):
                return
            targets = None
            if tier == "deep":
                targets = netscan.deep_candidates(self.last_profiles) or None
                if not targets:
                    row = self.table.currentRow()
                    ip = self.hosts[row]["ip"].split(", ")[0] if 0 <= row < len(self.hosts) else ""
                    if not ip:
                        self.note.setText("A deep scan needs a flagged device from a profile scan, or a selected row.")
                        return
                    targets = [ip]
            try:
                runner = netscan.NmapRunner(tier, link, own=own, never=netscan.read_never(), targets=targets,
                                            gentle=gentle)
                runner.start(True, on_progress=self.signals.scan_progress.emit, on_done=self.signals.scan_done.emit)
            except (netscan.Refused, OSError) as e:
                self.note.setText("Scan not started: %s." % e)
                return
            self.runner = runner
            if self.speed_link != link:
                self.speed_reading = None
            self.last_meta = report_meta(tier, link, gentle, getattr(runner, "outdir", None))
            win.activity.add("%s started" % netscan.TIER_TITLE[tier].lower())
            self.progress.setText("Starting...")
            self.bar.setValue(0)
            self.progress.show()
            self.bar.show()
            self.sync()

        def on_scan_progress(self, d):
            self.progress.setText(progress_text(d))
            steps = max(1, d.get("steps", 1))
            self.bar.setValue(int(((d.get("step", 1) - 1) + (d.get("pct") or 0) / 100.0) * 100 / steps))

        def on_scan_done(self, result):
            self.runner = None
            self.progress.hide()
            self.bar.hide()
            self.last_profiles = result.get("profiles") or []
            self.last_findings = result.get("findings") or []
            self.last_result = result
            if self.last_profiles:
                self.lists["scanned"] = scan_hosts(self.last_profiles)
            self.note.setText(scan_summary(result))
            win.activity.add("network scan: %d devices, %d flags" % (len(self.last_profiles), len(self.last_findings)))
            self.fill()
            self.sync()

        def speed_context(self):
            # Keep the interface and addresses local. A lost carrier invalidates
            # the measurement even if the OS still lists the old addresses.
            if self.info and self.info.get("carrier"):
                return self.info.get("name"), tuple(sorted(self.info.get("addresses") or ()))
            return None

        def speed_current(self):
            if self.speed_source is not None and self.speed_source == self.speed_context():
                return True
            self.speed_source = self.speed_link = self.speed_reading = None
            self.note.setText("Network changed. Check the connection and confirm a new speed test.")
            self.sync()
            return False

        def show_report(self):
            """Save and show existing results without starting any network activity."""
            from . import reports, style
            from PyQt6.QtWidgets import QDialog, QTextBrowser
            if self.speeding or self.runner is not None:
                return
            if self.speed_reading and not self.speed_current():
                return
            if self.last_result is None and not self.speed_reading:
                self.note.setText("Nothing to report yet: run a scan first or choose Speed test.")
                return
            # Do not attribute an independent speed test to a different interface or subnet.
            link = {key: self.last_meta.get(key) for key in ("iface", "net")}
            standalone = self.last_result is None or bool(self.speed_reading and self.speed_link != link)
            result = None if standalone else self.last_result
            meta = {} if standalone else self.last_meta
            html = reports.net_report_html(result, meta, both=style.TOKENS, speed=self.speed_reading)
            path = (reports.save_net_report(html, None, speed_only=True) if standalone
                    else reports.save_net_report(html, meta.get("folder")))
            view = QDialog(self)
            view.setWindowTitle("Speed test report" if standalone else "Network scan: draft report")
            lay = QVBoxLayout(view)
            text = QTextBrowser()
            text.setOpenLinks(False)
            text.setHtml(reports.net_report_html(result, meta, speed=self.speed_reading,
                                                 tokens=style.TOKENS[style.theme()]))
            lay.addWidget(text)
            saved = QLabel(report_saved_text(path))
            saved.setWordWrap(True)
            lay.addWidget(saved)
            lay.addWidget(button("Close", view.accept))
            view.resize(720, 520)
            self.report_view = view
            self.note.setText(report_saved_text(path))
            view.open()

        def speed(self):
            if self.speeding:
                self.speed_cancel.set()
                self.note.setText("Cancelling speed test, waiting for any pending read...")
                self.sync()
                return
            if not self.info or not self.info.get("carrier"):
                return
            from ops_agent import netscan
            st = getattr(win, "settings", {}) or {}
            server = (st.get("speedtest_server") or "").strip() or None
            url = (st.get("speedtest_url") or "").strip() or netscan.DEFAULT_SPEED_URL
            if server and "iperf3" in self.missing:           # the download test needs no outside program
                self.note.setText(self.tool_text("iperf3"))
                return
            try:
                question = speed_consent(server, url)
            except ValueError as exc:
                self.note.setText(str(exc))
                return
            source = self.speed_context()
            if not win.ask(question):
                return
            self.speed_source = source
            if not self.speed_current():
                return
            self.speed_link = scan_link(self.info)[0]
            self.speed_reading = None
            self.speed_cancel = threading.Event()
            self.speeding = True
            self.note.setText("Running a speed test, about ten seconds...")
            self.sync()

            def work():
                try:
                    r = netscan.speed_test(server=server, url="" if server else url, cancel=self.speed_cancel)
                except Exception as e:
                    # Never print arbitrary server responses or signed URLs.
                    if isinstance(e, TimeoutError):
                        r = "timed out"
                    elif isinstance(e, OSError) and str(e) in (
                            "iperf3 is not installed", "no measurable iperf3 result",
                            "no measurable download", "the download redirected to another address"):
                        r = str(e)
                    else:
                        r = "check iperf3 and the server" if server else "check the HTTPS address and connection"
                self.signals.speed_done.emit(r)

            threading.Thread(target=work, daemon=True).start()

        def on_speed_done(self, r):
            self.speeding = False
            if self.speed_cancel.is_set():
                self.note.setText("Speed test cancelled.")
                self.sync()
                return
            if not self.speed_current():
                return
            self.speed_reading = speed_measurement(r)
            if self.speed_reading:
                self.note.setText(speed_summary(r))
                win.activity.add("speed test: %.1f Mbit/s" % (r.get("mbps") or 0))
            else:
                self.note.setText(speed_summary(r if isinstance(r, str) else "no usable measurement"))
            self.sync()

        def run(self, tag, args, timeout):
            if self.busy:
                return
            self.busy = True
            self.sync()

            def work():
                try:
                    out = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
                    text = out.stdout or out.stderr
                except Exception as e:
                    text = f"Error: {e}"
                self.signals.done.emit(tag, text)

            threading.Thread(target=work, daemon=True).start()

        def refresh(self):
            self.run("status", STATUS_ARGS, 10)
            if self.modem_looked is None or time.monotonic() - self.modem_looked >= MODEM_LOOK_S:
                self.look_for_modem()

        # ---- the 4G modem, through `aiov2_ctl --modem`. It has its own thread: connecting can take over a minute
        def look_for_modem(self):
            self.modem_looked = time.monotonic()
            if not self.modem_busy and shutil.which("mmcli") and shutil.which("nmcli"):
                self.run_modem("status")

        def switch_modem(self):
            if self.modem_action and self.modem_busy in ("", "status"):    # a look under way is dropped by on_modem
                self.modem_title.setText("Connecting..." if self.modem_action == "up" else "Disconnecting...")
                self.modem_b.setEnabled(False)
                self.run_modem(self.modem_action)

        def run_modem(self, what):
            self.modem_busy = what

            def work():
                try:
                    out = subprocess.run(["aiov2_ctl", "--modem", what, "--json"], text=True, capture_output=True,
                                         timeout=60 if what == "status" else 200)
                    text = out.stdout or out.stderr
                except Exception as e:
                    text = f"Error: {e}"
                self.signals.modem.emit(what, text)

            threading.Thread(target=work, daemon=True).start()

        def on_modem(self, what, text):
            if what != self.modem_busy:
                return
            self.modem_busy, self.modem_looked = "", time.monotonic()
            why = error_line(text)
            if why and what != "status":                      # keep the card, and say what went wrong on it
                self.modem_title.setText("NOT CONNECTED" if what == "up" else "STILL CONNECTED")
                self.modem_detail.setText(why)
                self.modem_b.setEnabled(True)
                return
            try:
                card = modem_card(json.loads(text))
            except (ValueError, TypeError, KeyError, AttributeError):
                return                                        # an older controller, or no answer: leave it be
            self.modem_box.setVisible(card is not None)
            if card is None:
                return
            head, detail, self.modem_action = card
            self.modem_title.setText(head)
            self.modem_detail.setText(detail)
            self.modem_b.setText("Disconnect" if self.modem_action == "down" else "Connect")
            self.modem_b.setEnabled(bool(self.modem_action))
            if what != "status":
                win.activity.add("4G modem " + ("connected" if what == "up" else "disconnected"))

        def listen(self):
            self.note.setText("Listening for 30 seconds. Nothing is sent.")
            self.run("listen", LISTEN_ARGS, 60)

        def sweep(self):
            if win.ask(sweep_warning(self.info)):
                self.note.setText("Sweeping your subnet...")
                win.activity.add("network sweep started")
                self.run("sweep", SWEEP_ARGS, 120)

        def check_ports(self):
            row = self.table.currentRow()
            if 0 <= row < len(self.hosts):
                host = self.hosts[row]["ip"].split(", ")[0]
                if host and win.ask(ports_warning(host)):
                    self.note.setText(f"Checking {host}...")
                    win.activity.add(f"port check of {host}")
                    self.run("ports", ports_args(host), 60)

        def on_done(self, tag, text):
            self.busy = False
            why = error_line(text)
            if tag == "status":
                rows = parse_json_list(text, "interfaces")
                self.info = rows[0] if rows else None
                if self.speed_source is not None and self.speed_source != self.speed_context():
                    self.speed_source = self.speed_link = self.speed_reading = None
                head, detail, level = link_summary(self.info)
                self.title.setText(head)
                self.detail.setText(detail)
                self.run("neigh", NEIGH_ARGS, 10)
                return
            if tag == "neigh":
                self.lists["known"] = parse_json_list(text)
            elif tag == "listen":
                if why:
                    self.note.setText(why)
                else:
                    self.lists["heard"] = parse_json_list(text)
                    self.note.setText(f"Heard {len(self.lists['heard'])} hosts announce themselves.")
            elif tag == "sweep":
                if why:
                    self.note.setText(why)
                else:
                    self.lists["swept"] = parse_json_list(text)
                    self.note.setText(f"{len(self.lists['swept'])} hosts answered the sweep.")
                    win.activity.add(f"network sweep: {len(self.lists['swept'])} hosts")
            elif tag == "ports":
                try:
                    found = json.loads(text)
                    self.note.setText(f"{found['host']}: open ports {', '.join(map(str, found['open'])) or 'none'} "
                                      f"(checked {found['checked']}).")
                except (ValueError, KeyError, TypeError):
                    self.note.setText(why or "No answer from the port check.")
            self.fill()
            self.sync()

        def fill(self):
            self.hosts = merge_hosts(("known", self.lists["known"]), ("heard", self.lists["heard"]),
                                     ("swept", self.lists["swept"]), ("scanned", self.lists["scanned"]))
            import time
            air = getattr(win, "air_devices", None)                   # what Survey has heard, if it has run
            win.net_hosts = hosts_by_mac(self.hosts)                  # and what Survey can name its devices by
            columns = host_columns(air)
            if self.table.columnCount() != len(columns):              # the Wi-Fi column came or went: start afresh
                self.table.setColumnCount(len(columns))
                self.table.setHorizontalHeaderLabels(columns)
                self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
                for col in range(len(columns)):
                    if col != STRETCH_COL:
                        self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
                self._row_order, self._row_cells = [], {}
            new_order = [h["mac"] for h in self.hosts]
            new_cells = {mac: tuple(row) for mac, row in zip(new_order, host_table_rows(self.hosts, air, time.time()))}
            row_count, writes, resize = plan_table_update(self._row_order, self._row_cells, new_order, new_cells)
            if self.table.rowCount() != row_count:
                self.table.setRowCount(row_count)
            for r, c, text in writes:                                 # only the cells that actually changed
                item = self.table.item(r, c)
                if item is None:
                    self.table.setItem(r, c, QTableWidgetItem(text))
                else:
                    item.setText(text)
            for col in resize:                                        # and measure only the columns a change touched
                self.table.resizeColumnToContents(col)
            self._row_order, self._row_cells = new_order, new_cells

    return Page()
