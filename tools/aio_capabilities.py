"""Read-only capability catalogue for the bundled MCP server."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess

FEATURES = {
    "core": ("cli", "Installation.md"),
    "tray": ("gui", "Ops-App.md"),
    "app": ("gui", "Ops-App.md"),
    "console": ("console", "Ops-Console.md"),
    "wiki": ("gui", "Ops-App.md"),
    "wikipics": ("gui", "Ops-App.md"),
    "ghost": ("gui", "Ops-App.md"),
    "browser": ("gui", "Ops-App.md"),
    "media": ("gui", "Media-Player.md"),
    "terminal": ("gui", "Ops-App.md"),
    "together": ("gui", "Together.md"),
    "gps": ("gui console", "GPS.md"),
    "mesh": ("gui console", "LoRa-Mesh.md"),
    "sdr": ("gui console", "SDR.md"),
    "adsb": ("gui console", "SDR.md"),
    "listening": ("cli gui console", "Ops-Console.md"),
    "flipper": ("cli gui console", "Ops-App.md"),
    "autostart": ("cli gui", "Ops-App.md"),
}
APP_TOOLS = {"app": ["status", "list_tabs", "open_tab", "sources", "read_source", "source_switch", "voices", "voice", "audio_devices", "audio_switch"], "sdr": ["tune", "cb", "stop_sdr"],
             "media": ["play_station", "play_media", "stop_audio"], "together": ["find_stations"]}
RAILS = {"gps": "GPS", "mesh": "LORA", "sdr": "SDR", "adsb": "SDR", "listening": "USB"}


def revision(root):
    result = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
                            capture_output=True, text=True, timeout=5)
    value = result.stdout.strip()
    return value if not result.returncode and re.fullmatch(r"[a-f0-9]{40,64}", value) else None


def identity(root):
    result = {"checkout_commit": None, "controller_sha256": None, "controller_matches_checkout": None}
    try:
        result["checkout_commit"] = revision(root)
    except (OSError, subprocess.SubprocessError):
        pass
    controller = shutil.which("aiov2_ctl")
    if controller:
        try:
            result["controller_sha256"] = hashlib.sha256(Path(controller).read_bytes()).hexdigest()
            result["controller_matches_checkout"] = (
                result["controller_sha256"] == hashlib.sha256((root / "aiov2_ctl.py").read_bytes()).hexdigest())
        except OSError:
            pass
    return result


def role(argv):
    if argv[1:3] == [b"-m", b"ops_gui"]:
        return "gui"
    if len(argv) > 1 and Path(os.fsdecode(argv[1])).name == "ops.py":
        return "console"
    return "other"


def session_status(proc=Path("/proc"), lock_dir=None):
    uid = os.getuid()
    lock_dir = lock_dir or Path("/tmp") / f"aiov2-radios-{uid}"
    desktop = "not_observed"
    roles = {}
    try:
        for path in proc.iterdir():
            if not path.name.isdecimal():
                continue
            try:
                if path.stat().st_uid == uid:
                    roles[path.name] = role((path / "cmdline").read_bytes().split(b"\0"))
            except OSError:
                continue
        if "gui" in roles.values():
            desktop = "running"
        held = {}
        for line in (proc / "locks").read_text().splitlines():
            fields = line.split()
            if len(fields) >= 6 and fields[1:4] == ["FLOCK", "ADVISORY", "WRITE"]:
                major, minor, inode = fields[5].split(":")
                held[(int(major, 16), int(minor, 16), int(inode))] = roles.get(fields[4], "unknown")
    except (OSError, ValueError):
        return {"desktop": "unknown", "radio_ownership": {"GPS": "unknown", "LORA": "unknown"}}
    owners = {}
    for rail in ("GPS", "LORA"):
        try:
            info = (lock_dir / (rail.lower() + ".lock")).lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != uid:
                owners[rail] = "unknown"
                continue
            key = (os.major(info.st_dev), os.minor(info.st_dev), info.st_ino)
            owners[rail] = held.get(key, "not_observed")
        except FileNotFoundError:
            owners[rail] = "not_observed"
        except OSError:
            owners[rail] = "unknown"
    return {"desktop": desktop, "radio_ownership": owners}


def feature_rows(inventory, board):
    installed = {row["key"]: row for row in inventory.get("features", [])}
    rails = board.get("rails", {})
    rows = []
    for key, (surfaces, page) in FEATURES.items():
        status = installed.get(key, {})
        rail = RAILS.get(key)
        power = rails.get(rail)
        availability = ("unknown" if not status else "not_installed" if not status.get("installed")
                        else "rail_off" if power == "off" and key not in ("mesh", "flipper")
                        else "unavailable" if not status.get("usable") or status.get("hardware_found") is False
                        else "ready" if not rail or power == "on" else "unknown")
        rows.append({"id": key, "title": status.get("title", key), "surfaces": surfaces.split(),
                     "guide": "docs/wiki/" + page, "installed": status.get("installed"),
                     "availability": availability, "required_hardware": status.get("hardware"),
                     "hardware_detected": status.get("hardware_found"), "onboard_rail": rail, "rail_state": power,
                     "automation": APP_TOOLS.get(key, "unsupported")})
    return rows
