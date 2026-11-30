import subprocess
import sys
import termios
import tty
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

def get_key():
    """Get a single keypress without waiting for Enter"""
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(sys.stdin.fileno())
        ch = sys.stdin.read(1)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
    return ch


# -----------------------------
# Runtime flags
# -----------------------------

DEBUG = False


# -----------------------------
# Logging
# -----------------------------

status_log = []
debug_log = []

def log(msg):
    status_log.append(f"{datetime.now(timezone.utc).strftime('%H:%M:%S')} {msg}")
    del status_log[:-6]

def debug(msg):
    if DEBUG:
        debug_log.append(f"{datetime.now(timezone.utc).strftime('%H:%M:%S')} {msg}")
        del debug_log[:-20]


# -----------------------------
# AIO v2 power control
# -----------------------------

FEATURES = {
    "GPS":  "gps",
    "SDR":  "sdr",
    "LORA": "lora",
    "USB":  "usb",
}

# How long to wait on a rail command before giving up. The hardware
# rails flip in well under a second; anything slower is a stuck call,
# not a slow one, so we would rather fail honestly than hang a shutdown.
RAIL_TIMEOUT = 15


@dataclass(frozen=True)
class RailResult:
    """
    Outcome of a rail command, read back from the hardware rather than
    assumed. `state` is the rail as it stands after the command: True for
    on, False for off, and None when it could not be read. `ok` is True
    only when the rail actually reached the requested state; it is never
    True on a guess. `changed` says whether the state moved (None when the
    state before or after is unknown).
    """
    feature: str
    requested: str
    ok: bool
    state: Optional[bool]
    changed: Optional[bool]
    detail: str = ""

    def __bool__(self):
        return self.ok


def valid_feature(feature_name):
    """True if feature_name names a known rail (case-insensitive)."""
    return isinstance(feature_name, str) and feature_name.upper() in FEATURES


def read_rail(feature_name):
    """
    Read one rail's current state: True (on), False (off), or None when it
    is unknown (status unreadable, or the feature not reported).
    """
    if not valid_feature(feature_name):
        return None
    return get_aio_status().get(feature_name.upper())


def set_feature(feature_name, on):
    """
    Set a hardware rail on or off and report honestly what happened.

    Runs `sudo -n aiov2_ctl <FEATURE> on|off` non-interactively (so a GUI
    caller never blocks on a password prompt) with a timeout, checks the
    return code, then reads the rail state back. Returns a RailResult that
    is only `ok` when the rail genuinely reached the requested state, and
    carries state None when the rail cannot be read rather than guessing.
    """
    requested = "on" if on else "off"

    if not valid_feature(feature_name):
        debug(f"Rejected unknown feature {feature_name!r}")
        return RailResult(str(feature_name), requested, False, None, None,
                          f"unknown feature {feature_name!r}")

    feature = feature_name.upper()
    before = read_rail(feature)
    debug(f"Setting {feature} {requested} (was {before})")

    try:
        proc = subprocess.run(
            ["sudo", "-n", "aiov2_ctl", feature, requested],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=RAIL_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        debug(f"{feature} {requested} timed out after {RAIL_TIMEOUT}s")
        return RailResult(feature, requested, False, read_rail(feature), None,
                          f"command timed out after {RAIL_TIMEOUT}s")
    except Exception as e:
        debug(f"{feature} {requested} failed to run: {e}")
        return RailResult(feature, requested, False, before, None, str(e))

    if proc.returncode != 0:
        msg = (proc.stderr or "").strip() or f"exit code {proc.returncode}"
        debug(f"{feature} {requested} returned {proc.returncode}: {msg}")
        return RailResult(feature, requested, False, read_rail(feature), None, msg)

    after = read_rail(feature)
    if after is None:
        debug(f"{feature} rail state unreadable after {requested}")
        return RailResult(feature, requested, False, None, None,
                          "rail state could not be read")

    ok = after == on
    changed = (before != after) if before is not None else None
    detail = "" if ok else f"rail still {'on' if after else 'off'} after {requested}"
    debug(f"{feature} now {'on' if after else 'off'} (ok={ok}, changed={changed})")
    return RailResult(feature, requested, ok, after, changed, detail)


def get_aio_status():
    try:
        out = subprocess.check_output(
            ["aiov2_ctl", "--status"],
            text=True
        )
        debug("aiov2_ctl --status OK")
    except Exception as e:
        debug(f"aiov2_ctl status failed: {e}")
        return {}

    status = {}
    for line in out.splitlines():
        for name in FEATURES:
            if line.startswith(name):
                status[name] = "ON" in line
    return status


def enable_feature(feature_name):
    """
    Enable a hardware feature via aiov2_ctl, reading the rail back.
    Returns a RailResult; the rail is confirmed, never assumed.
    """
    return set_feature(feature_name, True)


def disable_feature(feature_name):
    """
    Disable a hardware feature via aiov2_ctl, reading the rail back.
    Returns a RailResult; the rail is confirmed, never assumed.
    """
    return set_feature(feature_name, False)


def startup_enabled(status):
    """Rails as they are, with no questions: on stays enabled, off stays off."""
    return {name: bool(flag) for name, flag in (status or {}).items()}


def prompt_for_power(status):
    enabled = {}
    print("\nAIO v2 hardware check:\n")

    for name, flag in status.items():
        if flag:
            debug(f"{name} is ON")
            print(f"{name} is ON. Keep it on? [y/n]: ", end='', flush=True)

            # Get single keypress
            while True:
                key = get_key().lower()
                if key in ['y', 'n']:
                    print(key)  # Echo the choice
                    break

            if key == 'y':
                enabled[name] = True
                print(f"✔ {name} stays ON")
                debug(f"{name} stays ON")
            else:
                result = disable_feature(name)
                enabled[name] = bool(result.state) if result.state is not None else True
                if result.ok:
                    print(f"→ {name} powered OFF")
                    debug(f"{name} powered OFF")
                else:
                    print(f"✘ {name} could not be powered off ({result.detail})")
                    debug(f"{name} off failed: {result.detail}")
        else:
            debug(f"{name} is OFF")
            print(f"{name} is OFF. Power it on? [y/n]: ", end='', flush=True)

            # Get single keypress
            while True:
                key = get_key().lower()
                if key in ['y', 'n']:
                    print(key)  # Echo the choice
                    break

            if key == 'y':
                result = enable_feature(name)
                enabled[name] = bool(result.state) if result.state is not None else False
                if result.ok:
                    print(f"→ {name} powered ON")
                    debug(f"{name} powered ON")
                else:
                    print(f"✘ {name} could not be powered on ({result.detail})")
                    debug(f"{name} on failed: {result.detail}")
            else:
                enabled[name] = False
                print(f"✘ {name} left OFF")
                debug(f"{name} left OFF")

    print()
    return enabled


def prompt_for_shutdown(enabled):
    """Ask user which hardware features to power off before exit"""
    # Check current status to see what's actually ON
    status = get_aio_status()
    
    # Find enabled features that are currently ON
    active_features = {name: flag for name, flag in status.items() if flag and enabled.get(name)}
    
    if not active_features:
        print("\nNo hardware features to power off.\n")
        return
    
    print("\n\nShutdown - Active hardware:\n")
    
    for name in active_features:
        print(f"{name} is ON. Power it off? [y/n]: ", end='', flush=True)
        
        # Get single keypress
        while True:
            key = get_key().lower()
            if key in ['y', 'n']:
                print(key)  # Echo the choice
                break
        
        if key == 'y':
            result = disable_feature(name)
            if result.ok:
                print(f"→ {name} powered OFF")
                debug(f"{name} powered OFF at shutdown")
            else:
                print(f"✘ {name} could not be powered off ({result.detail})")
                debug(f"{name} off failed at shutdown: {result.detail}")
        else:
            print(f"✘ {name} left ON")
            debug(f"{name} left ON at shutdown")
    
    print()


def set_debug(enabled):
    global DEBUG
    DEBUG = enabled
