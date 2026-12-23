"""Read one view of radios already held by the app. No Qt imports or radio lifecycle calls."""

from copy import deepcopy
from functools import partial
from math import isfinite
import os
import time

from . import position


RADIOS = ("wifi", "bt", "mesh", "gps", "sdr", "sense")
RAILS = {"mesh": "LORA", "gps": "GPS", "sdr": "SDR"}
# aiov2_ctl.RADIO_SILENCE_PATH: present while radio silence is on (#470). Mirrored, not imported, so the
# header refresh never loads the controller.
RADIO_SILENCE_PATH = "/usr/local/share/aiov2_ctl/radio-silence.json"


def radio_silent(path=RADIO_SILENCE_PATH):
    """Whether radio silence is engaged: the controller keeps its saved state file exactly as long."""
    try:
        os.lstat(path)
        return True
    except (OSError, TypeError, ValueError):
        return False


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def noise_floor(spectrum):
    """A fifth of the uncalibrated spectrum bins fall below this level."""
    levels = sorted(float(value) for value in spectrum or () if _number(value))
    return levels[len(levels) // 5] if levels else None


def dbm_of(text):
    try:
        dbm = float(str(text).split()[0])
    except (IndexError, ValueError):
        return None
    return dbm if isfinite(dbm) else None


def wifi_heard(survey_rows, scan_networks):
    """Prefer the survey strength when both scans contain the same BSSID."""
    out, seen = [], set()
    for rows, strength in ((survey_rows, lambda row: dbm_of(row.get("signal"))),
                           (scan_networks, lambda row: row.get("signal_dbm"))):
        for row in rows or ():
            if not isinstance(row, dict):
                continue
            key = str(row.get("bssid") or "").lower()
            dbm = strength(row)
            if key and key not in seen and _number(dbm):
                seen.add(key)
                out.append({"id": key, "rssi": dbm})
    return out


def _age(stamp, now):
    return now - stamp if _number(stamp) and 0 < stamp <= now else None


def _rows(values):
    return deepcopy([row for row in values or () if isinstance(row, dict)])


def _wifi(win, _pages, _wall, _mono):
    panel = getattr(win, "wifi_panel", None)
    survey = getattr(panel, "survey", None)
    scan = getattr(panel, "scan_data", None) or {}
    report = getattr(panel, "defence_report", None) or {}
    running = bool(getattr(survey, "feed", None))
    return running, "No Wi-Fi survey is running", getattr(survey, "snapshot_at", None), {
        "present": panel is not None,
        "survey_present": survey is not None,
        "survey_aps": _rows(getattr(survey, "ap_list", None)),
        "station_labels": tuple(getattr(survey, "station_labels", ())),
        "networks": _rows(scan.get("networks")),
        "assessment_findings": _rows(report.get("findings")),
        "assessment_at": getattr(panel, "defence_report_at", None),
    }


def _bt(_win, pages, _wall, _mono):
    panel = pages.get("Bluetooth")
    snap = getattr(panel, "last_snap", None) or {}
    return bool(getattr(panel, "feed", None)), "No Bluetooth scan is running", snap.get("t"), {
        "present": panel is not None,
        "devices": _rows(snap.get("devices")),
        "heard_count": getattr(panel, "heard", None),
    }


def _mesh(win, _pages, _wall, _mono, *, summary=False):
    hub = getattr(win, "mesh_hub", None)
    engine = getattr(hub, "engine", None)
    if engine is None:
        return False, "No mesh receiver is held", None, {}
    data = engine.held_readings(include_nodes=False) if summary else engine.held_readings()
    active = bool(data.get("active"))
    return active, data.get("connection_status") or "Mesh receiver is not connected", data.get("last_rx_time"), data


def _gps(win, _pages, wall, mono):
    panel = getattr(win, "gps_widget", None)
    live = getattr(panel, "live", None) or panel
    engine = getattr(live, "gps", None)
    held = getattr(win, "position", None)
    fix = None
    stamp = getattr(held, "got_at", None)
    if _age(stamp, mono) is not None and position.fresh(stamp, mono):
        fix = getattr(held, "tpv", None)
    if fix is None and engine is not None:
        check = getattr(engine, "has_live_fix", None)
        if callable(check) and check(wall):
            fix = getattr(engine, "last_tpv", None)
    rails = ((getattr(win, "snap", None) or {}).get("rails") or {})
    if rails.get("GPS") != "on" or not position.good_fix(fix):
        fix = None
    sky = getattr(live, "sky", None) or getattr(panel, "sky", None)
    active = bool(getattr(engine, "connected", engine is not None))
    return active, getattr(engine, "disconnect_reason", None) or "No live GPS connection", getattr(
        engine, "last_message_time", None), {
        "present": panel is not None,
        "sats": _rows(getattr(sky, "sats", None)),
        "fix": dict(fix) if fix else None,
        "used": (getattr(engine, "sky_quality", None) or {}).get("used"),
        "live": engine is not None,
    }


def _sdr(_win, pages, _wall, mono, *, summary=False):
    panel = pages.get("SDR")
    engine = getattr(panel, "sdr", None)
    if engine is None:
        return False, "No SDR receiver is held", None, {}
    frequency = getattr(engine, "freq_mhz", None)
    frames = getattr(panel, "frames", None)
    floor = None
    if not summary:
        current = frames is None or (
            frames.current and not frames.label(mono)
            and frames.capture is engine.panadapter_fd and engine.pending_freq is None
            and engine.spectrum_center_mhz is not None and engine.spectrum_center_mhz == engine.center_mhz
        )
        if current:
            floor = noise_floor(getattr(engine, "spectrum", None))
    return bool(getattr(engine, "active", True)), getattr(engine, "last_error", None) or "SDR receiver is idle", getattr(
        engine, "last_fft_success_time", None), {"mhz": float(frequency) if _number(frequency) else None, "floor": floor}


def _sense(win, _pages, _wall, _mono):
    page = getattr(getattr(win, "wifi_panel", None), "sense", None)
    timer = getattr(page, "timer", None)
    engine = getattr(page, "engine", None)
    active = engine is not None and timer is not None and timer.isActive()
    if not active:
        return False, "Sense is not listening", None, {}
    db = float(getattr(engine, "db", 0.0) or 0.0)
    return True, "", None, {"db": db if isfinite(db) else 0.0,
                            "state": str(getattr(engine, "state", "")),
                            "links": len(getattr(engine, "links", None) or ())}


_READERS = dict(zip(RADIOS, (_wifi, _bt, _mesh, _gps, _sdr, _sense)))


_SUMMARY_READERS = dict(_READERS, mesh=partial(_mesh, summary=True), sdr=partial(_sdr, summary=True))


def capture(win, *, wall_now=None, monotonic_now=None, include=RADIOS, sdr_metrics=False, summary=False,
            wifi_tx_interval=None):
    """Return detached data, owner and receipt age for each requested source.

    A missing age means no timestamp is held. An off rail can still have cached data.
    Consumers choose whether to display it. Calling capture never creates or polls an engine.
    """
    wall = time.time() if wall_now is None else wall_now
    mono = time.monotonic() if monotonic_now is None else monotonic_now
    pages = getattr(win, "pages", None) or {}
    rails = (getattr(win, "snap", None) or {}).get("rails") or {}
    holders = getattr(win, "res_held", None) or {}
    out = {}
    readers = _SUMMARY_READERS if summary else _READERS
    for key in include:
        reader = readers[key]
        try:
            active, reason, stamp, reading = reader(win, pages, wall, mono)
            if key == "sdr" and active and sdr_metrics:
                metrics = getattr(pages.get("SDR"), "receive_metrics", None)
                if callable(metrics):
                    reading["metrics"] = metrics()
            state = "off" if rails.get(RAILS.get(key)) == "off" else "active" if active else "idle"
            if state == "off":
                reason = "Power rail is off"
        except (AttributeError, RuntimeError, TypeError, ValueError):
            state, reason, stamp, reading = "unavailable", "Held reading could not be read", None, {}
        owner_key = {"mesh": "lora", "wifi": "wifi_monitor"}.get(key, key)
        holder = holders.get(owner_key)
        if not holder and state == "active":
            holder = {"wifi": "Wi-Fi", "bt": "Bluetooth", "sense": "Sense"}.get(key)
        out[key] = {"state": state, "reason": "" if state == "active" else reason,
                    "holder": holder, "age": _age(stamp, wall), "data": reading}
    if "sdr" in out and out["sdr"]["data"].get("floor") is not None:
        from . import local_tx
        age = out["sdr"]["age"]
        mesh_at = out.get("mesh", {}).get("data", {}).get("last_tx_time")
        out["sdr"]["data"]["local_tx"] = local_tx.near_frame(
            wall - age if age is not None else None, mesh_at, wifi_tx_interval)
    return out


def now_state(win, now=None):
    """What the radio is doing right now, for the header's 'now' line (statusbar.now_line). Plain data, read
    from what the SDR and Decoders pages already hold; nothing is created or polled. Missing pages, or ones
    that cannot be read, just leave their part out.

    {"sdr": {"mhz", "scanning", "holding"} or None, "decoders": [{"key", "status", "count"}]}"""
    mono = time.monotonic() if now is None else now
    pages = getattr(win, "pages", None) or {}
    out = {"sdr": None, "decoders": []}
    try:
        panel = pages.get("SDR")
        engine = getattr(panel, "sdr", None)
        if engine is not None and getattr(engine, "active", False):
            mhz = getattr(engine, "freq_mhz", None)
            seeker = getattr(panel, "seeker", None)
            seeking = bool(getattr(seeker, "active", False))
            scanning = seeking and bool(getattr(seeker, "scanning", False))
            dwell = getattr(seeker, "dwell_until", None)
            out["sdr"] = {"mhz": float(mhz) if _number(mhz) else None, "seeking": seeking and not scanning,
                          "scanning": scanning, "holding": scanning and _number(dwell) and dwell > mono}
    except (AttributeError, RuntimeError, TypeError, ValueError):
        out["sdr"] = None
    for card in getattr(pages.get("Decoders"), "cards", None) or ():
        try:
            if not card.running():
                continue
            adapter = card.adapter
            positions = adapter.positions()
            out["decoders"].append({"key": card.spec.key, "status": str(getattr(adapter, "status", "") or ""),
                                    "count": len(positions) if positions else 0})
        except (AttributeError, RuntimeError, TypeError, ValueError):
            continue
    return out


def _unread_from_tab(page):
    """The Mesh page's unread total, read back off its 'Messages (N)' tab label (the one place it is held)."""
    try:
        for i in range(page.count()):
            text = page.tabText(i)
            if text.startswith("Messages (") and text.endswith(")"):
                return int(text[len("Messages ("):-1])
    except (AttributeError, RuntimeError, TypeError, ValueError):
        pass
    return 0


def _wifi_up(sys_net="/sys/class/net"):
    """True when a wireless interface reports it is up, from sysfs (a file read, no subprocess)."""
    try:
        for name in os.listdir(sys_net):
            if os.path.isdir(os.path.join(sys_net, name, "wireless")):
                with open(os.path.join(sys_net, name, "operstate")) as f:
                    if f.read().strip() == "up":
                        return True
    except OSError:
        pass
    return False


def kit_state(win, *, clock=None, wifi_up=None):
    """The header's kit chips as plain data (statusbar.kit_chips), from what the window already holds. Every
    part degrades to 'unknown'/'off' on its own rather than failing the lot."""
    rails = (getattr(win, "snap", None) or {}).get("rails") or {}
    held = getattr(win, "res_held", None) or {}
    out = {"sdr": None if "SDR" not in rails else rails.get("SDR") == "on", "mesh": None, "gps": None,
           "wifi": {"monitor": bool(held.get("wifi_monitor")), "up": None},
           "clock": time.strftime("%H:%M", time.localtime(clock)), "silent": radio_silent()}
    check = getattr(win, "silence_check", None)
    if out["silent"] and isinstance(check, tuple) and time.monotonic() - check[0] < 10:
        out["silence_verified"] = check[1] and rails.get("LORA") != "on"
    engine = getattr(getattr(win, "mesh_hub", None), "engine", None)
    if engine is not None and getattr(engine, "active", False):
        kind = "MC" if "meshcore" in type(engine).__name__.lower() else "MT"
        out["mesh"] = {"kind": kind, "unread": _unread_from_tab((getattr(win, "pages", None) or {}).get("LoRa"))}
    if rails.get("GPS") == "on":
        try:
            gps = capture(win, include=("gps",), summary=True)["gps"]["data"]
            fix = gps.get("fix") or {}
            used = gps.get("used")
            out["gps"] = {"mode": fix.get("mode") or 0, "sats": used if _number(used) else None}
        except (KeyError, AttributeError, TypeError):
            out["gps"] = {"mode": 0, "sats": None}
    try:
        out["wifi"]["up"] = _wifi_up() if wifi_up is None else bool(wifi_up)
    except (OSError, TypeError):
        out["wifi"]["up"] = None
    return out


def heard(snapshot):
    """The four Signals bands, using None for a source with no view."""
    wifi, bt, mesh, gps = (snapshot[key]["data"] for key in ("wifi", "bt", "mesh", "gps"))
    nodes = mesh.get("node_info")
    return {
        "wifi": wifi_heard(wifi.get("survey_aps"), wifi.get("networks")) if wifi.get("present") else None,
        "bt": [{"id": d.get("addr"), "rssi": d.get("rssi")} for d in bt.get("devices", ())] if bt.get("present") else None,
        "mesh": [{"id": node, "snr": info.get("snr")} for node, info in (nodes or {}).items()
                 if isinstance(info, dict)] if nodes is not None else None,
        "gps": [{"id": s.get("prn", s.get("PRN")), "ss": s.get("ss")} for s in gps.get("sats", ())] if gps.get("present") else None,
    }


def ghost_sources(snapshot):
    gps, sdr = (snapshot[key]["data"] for key in ("gps", "sdr"))
    sats = [[s.get("az") if _number(s.get("az")) else None, s.get("el") if _number(s.get("el")) else None,
             float(s["ss"])] for s in gps.get("sats", ()) if _number(s.get("ss")) and s["ss"] > 0]
    return {
        "sense": snapshot["sense"]["data"] or None,
        "sdr": {"floor": sdr["floor"], "mhz": sdr["mhz"], **({"local_tx": sdr["local_tx"]} if sdr.get("local_tx") else {})}
        if sdr.get("floor") is not None and sdr.get("mhz") is not None else None,
        "gps": {"sats": sats, "live": gps["live"]} if sats else None,
    }
