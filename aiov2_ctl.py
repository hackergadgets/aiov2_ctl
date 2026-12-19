#!/usr/bin/python3
import sys

if sys.version_info < (3, 11):
    sys.exit("AIO v2 Controller requires Python 3.11 or later.")

import os
import subprocess
import time
import json
import hashlib
import shutil
import shlex
import re
import stat
import math
import select
import socket
import termios
import fcntl
import tty
import pwd
import tempfile
import threading
from statistics import mean, median
from pathlib import Path
from dataclasses import dataclass
from enum import StrEnum

__version__ = "0.1.0.dev0"

INSTALL_META_PATH = "/usr/local/share/aiov2_ctl/install.json"
# The last privileged install/update writes its outcome here, as a small versioned record, so the app can
# report what happened from fact rather than from matching the words the installer printed (see #266).
INSTALL_RESULT_PATH = "/usr/local/share/aiov2_ctl/install-result.json"
INSTALL_RESULT_VERSION = 1
# One previous validated copy is kept beside the controller (and the system config) before it is replaced, so
# there is something to fall back on by hand. Restoring it is always an explicit action, never automatic (#260).
BACKUP_SUFFIX = ".prev"
CONFIG_PATH = "/usr/local/share/aiov2_ctl/config.json"
USER_CONFIG_PATH = os.path.expanduser("~/.config/aiov2_ctl/config.json")
RAILS_BOOT_SERVICE = "aiov2-rails-boot.service"
RAILS_BOOT_SERVICE_PATH = f"/etc/systemd/system/{RAILS_BOOT_SERVICE}"

INSTALLED_PATH = "/usr/local/bin/aiov2_ctl"


def is_trusted_file(path):
    """True if only root can modify this file (and it lives in a root owned dir)."""
    try:
        st = os.stat(path)
        parent = os.stat(os.path.dirname(os.path.realpath(path)))
    except OSError:
        return False
    unsafe = stat.S_IWGRP | stat.S_IWOTH
    return (
        st.st_uid == 0 and not st.st_mode & unsafe
        and parent.st_uid == 0 and not parent.st_mode & unsafe
    )


def rerun_with_sudo(extra_args=None, allow_untrusted=False):
    """
    Re-run this tool as root. Root only ever executes a copy that root alone
    can modify (the installed one, or this file if it is root owned), so a
    user writable checkout cannot be used to escalate. The update flow is
    the one exception, and passes allow_untrusted after the user has
    reviewed and confirmed the incoming changes.
    """
    python3 = shutil.which("python3") or "/usr/bin/python3"

    script = None
    if is_trusted_file(INSTALLED_PATH):
        script = INSTALLED_PATH
    elif is_trusted_file(os.path.realpath(__file__)):
        script = os.path.realpath(__file__)
    elif allow_untrusted:
        script = os.path.realpath(__file__)

    if script is None:
        print("Refusing to run this from a user writable location as root.")
        print("Install first:  sudo python3 ./aiov2_ctl.py --install")
        print("Then re-run:    sudo aiov2_ctl " + " ".join(extra_args or sys.argv[1:]))
        sys.exit(1)

    cmd = ["sudo", python3, script]
    if extra_args:
        cmd += extra_args
    else:
        cmd += sys.argv[1:]

    os.execvp("sudo", cmd)

def is_ssh_session():
    return any(
        os.environ.get(v)
        for v in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")
    )


def has_desktop_session():
    return any(
        os.environ.get(v)
        for v in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE")
    )

def run_cmd(cmd, cwd=None):
    try:
        subprocess.check_call(cmd, cwd=cwd)
        return True
    except subprocess.CalledProcessError:
        return False

def get_git_root(cwd=None):
    # Anchored to the running script by default: the caller's working
    # directory may well be an unrelated repository.
    cwd = cwd or os.path.dirname(os.path.realpath(__file__))
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd,
            stderr=subprocess.DEVNULL,
            text=True
        ).strip()
    except (subprocess.CalledProcessError, OSError):
        # git refuses to look at another user's checkout (root, started by pkexec). A .git folder beside this
        # file says the same thing without asking git.
        return cwd if os.path.isdir(os.path.join(cwd, ".git")) else None


def get_git_branch(repo):
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=repo,
            stderr=subprocess.DEVNULL,
            text=True
        ).strip()
    except (subprocess.CalledProcessError, OSError):
        # git refuses to look at another user's checkout (root, started by pkexec). The answer is in a file.
        try:
            with open(os.path.join(repo, ".git", "HEAD")) as f:
                return branch_from_head(f.read())
        except OSError:
            return None


def origin_from_config(text):
    """The address of the remote called origin, from the text of a checkout's .git/config, or None."""
    section = None
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line
        elif section == '[remote "origin"]' and re.match(r"url\s*=", line):
            return line.split("=", 1)[1].strip() or None
    return None


_GITHUB_ORIGIN = re.compile(
    r"^(?:git@|ssh://git@|git://|https?://)github\.com[:/](?P<owner>[^/]+)/(?P<repo>.+?)(?:\.git)?/?$")


def web_url_from_origin(origin):
    """The https://github.com/OWNER/REPO page for a git origin, or None when it is not a GitHub remote. Follows
    whatever origin points at, so it is the fork now and the original later: nothing is hardcoded."""
    m = _GITHUB_ORIGIN.match((origin or "").strip())
    return f"https://github.com/{m.group('owner')}/{m.group('repo')}" if m else None


def compare_link(web, base_sha, branch):
    """A link to view the incoming changes on the web, or None when there is no GitHub page to link to. Uses a
    compare view from the installed commit to the branch when the base sha is known, else the branch history."""
    if not web:
        return None
    base = (base_sha or "").strip()
    branch = (branch or "").strip()
    if base and branch:
        return f"{web}/compare/{base}...{branch}"
    if branch:
        return f"{web}/commits/{branch}"
    return web


def branch_from_head(text):
    """The branch named by the text of a checkout's .git/HEAD, or None when it is not on a branch."""
    prefix = "ref: refs/heads/"
    text = (text or "").strip()
    return text[len(prefix):] if text.startswith(prefix) and len(text) > len(prefix) else None


def load_install_meta():
    try:
        with open(INSTALL_META_PATH) as f:
            return json.load(f)
    except Exception:
        return None

def read_config_object(path: str | Path) -> dict[str, object]:
    """Preserve unknown keys and reject non-object JSON before changing hardware."""
    config = json.loads(Path(path).read_bytes())
    if not isinstance(config, dict):
        raise ValueError("system config must be a JSON object")
    return config


def _read_config(path: str | Path) -> dict[str, object] | None:
    try:
        return read_config_object(path)
    except (OSError, ValueError, RecursionError):
        return None


def _config_or_warn(path):
    values = _read_config(path)
    if values is None:
        backup = _backup_path(path)
        has_backup = _read_config(backup) is not None
        if os.path.exists(path) or has_backup:
            print(f"Warning: could not read configuration at {path}.", file=sys.stderr)
        if has_backup:
            print(f"A previous configuration is available at {backup}.", file=sys.stderr)
    return values if values is not None else {}


def load_config() -> dict[str, object]:
    config = _config_or_warn(CONFIG_PATH)
    config.update(_config_or_warn(USER_CONFIG_PATH))
    return config


def load_system_config() -> dict[str, object]:
    return _config_or_warn(CONFIG_PATH)


def _atomic_write_json(path, config):
    """Publish a complete configuration, with strict file and directory sync."""
    mode = 0o600
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except FileNotFoundError:
        pass
    _atomic_write(path, json.dumps(config, indent=2), mode=mode, strict_sync=True)


def _save_config_with_backup(path, config):
    """Keep the previous valid config and preserve damaged bytes before replacing them."""
    try:
        with open(path, "rb") as f:
            previous = f.read()
    except FileNotFoundError:
        previous = None
    if previous is not None:
        try:
            valid = isinstance(json.loads(previous), dict)
        except (ValueError, RecursionError):
            valid = False
        backup = _backup_path(path) if valid else os.fspath(path) + ".corrupt"
        _atomic_write(backup, previous, mode=0o600, binary=True, strict_sync=True)
    _atomic_write_json(path, config)
    if _read_config(_backup_path(path)) is None:
        try:
            _atomic_write_json(_backup_path(path), config)
        except OSError:
            print(f"Warning: could not write recovery copy for {path}.", file=sys.stderr)


def save_config(config, allow_user_fallback=True):
    if not isinstance(config, dict):
        return False
    try:
        _save_config_with_backup(CONFIG_PATH, config)
        return True
    except PermissionError:
        if not allow_user_fallback:
            return False
    except (OSError, TypeError, ValueError):
        return False

    try:
        _save_config_with_backup(USER_CONFIG_PATH, config)
    except (OSError, TypeError, ValueError):
        return False
    print(
        f"Warning: could not write {CONFIG_PATH} (permission denied).\n"
        f"Saved to {USER_CONFIG_PATH} instead. The boot service only reads the "
        "system config, so boot settings saved this way will NOT apply at boot. "
        "Re-run with sudo to fix.",
        file=sys.stderr,
    )
    return True


def _rails_on_boot_from_config(config):
    rails = {feature: False for feature in GPIO_MAP}
    raw = config.get("rails_on_boot")
    if isinstance(raw, dict):
        for feature in rails:
            if feature in raw:
                rails[feature] = bool(raw[feature])
    return rails


def get_rails_on_boot_config(system_only=False):
    if system_only:
        return _rails_on_boot_from_config(load_system_config())
    return _rails_on_boot_from_config(load_config())


def set_feature_on_boot(feature, enabled):
    feature = feature.upper()
    if feature not in GPIO_MAP:
        return False

    try:
        config = _read_system_boot_config()
    except (OSError, ValueError, RecursionError) as exc:
        print(f"Could not save boot rails to {CONFIG_PATH}: {exc}", file=sys.stderr)
        return False
    rails = _rails_on_boot_from_config(config)
    rails[feature] = bool(enabled)
    config["rails_on_boot"] = rails
    return save_config(config, allow_user_fallback=False)


def print_rails_on_boot_status():
    rails = get_rails_on_boot_config(system_only=True)
    print("GPIO rails on boot:")
    for feature in GPIO_MAP:
        state = "ON" if rails.get(feature, False) else "OFF"
        print(f"  {feature:<5}: {state}")


def _read_board_config():
    try:
        config = read_config_object(CONFIG_PATH)
    except FileNotFoundError:
        config = {}
    if not isinstance(config, dict):
        raise ValueError("system config must be a JSON object")
    return config


def _read_system_boot_config():
    config = _read_board_config()
    rails = config.get("rails_on_boot", {})
    if not isinstance(rails, dict):
        raise ValueError("rails_on_boot must be a JSON object")
    if set(rails) - GPIO_MAP.keys():
        raise ValueError("rails_on_boot contains an unknown rail")
    if any(type(state) is not bool for state in rails.values()):
        raise ValueError("rail states must be JSON booleans")
    return config


def read_boot_rail_config():
    config = _read_system_boot_config()
    check_active_board(config)
    return _rails_on_boot_from_config(config)


FIRMWARE_GPIO_BEGIN = "# BEGIN aiov2_ctl GPIO"
FIRMWARE_GPIO_END = "# END aiov2_ctl GPIO"


def firmware_gpio_text(text, pins=None):
    """Replace just our marked block. None removes it, leaving other settings alone."""
    lines = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.strip() == FIRMWARE_GPIO_BEGIN]
    ends = [i for i, line in enumerate(lines) if line.strip() == FIRMWARE_GPIO_END]
    if starts or ends:
        if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
            raise ValueError("incomplete or duplicate AIO GPIO markers")
        # Removing the section reset would change the scope of later settings.
        # Retain it when someone has added settings below the managed block.
        after = next((line.strip() for line in lines[ends[0] + 1:]
                      if line.strip() and not line.lstrip().startswith("#")), "")
        replacement = [lines[starts[0] + 1]] if after and not after.startswith("[") else []
        managed = lines[starts[0] + 1:ends[0]]
        if not managed or managed[0].strip() != "[all]" or any(
                not re.fullmatch(r"gpio=\d+=op,d[hl]", line.strip()) for line in managed[1:]):
            raise ValueError("unexpected settings inside AIO GPIO markers")
        lines[starts[0]:ends[0] + 1] = replacement
    if pins is None:
        return "".join(lines)

    # Firmware accepts comma-separated pins and inclusive ranges, e.g. gpio=5,7-9=op,dh.
    # A hand-written setting in any conditional section may apply on this device.
    for line in lines:
        match = re.match(r"^\s*gpio\s*=\s*([^=]+)=", line)
        if not match:
            continue
        for selector in match[1].split(","):
            bounds = re.fullmatch(r"\s*(\d+)(?:\s*-\s*(\d+))?\s*", selector)
            if not bounds:
                raise ValueError(f"cannot check GPIO selector: {line.strip()}")
            low = int(bounds[1])
            high = int(bounds[2]) if bounds[2] else low
            if any(low <= pin <= high for pin in pins):
                raise ValueError(f"conflicting existing GPIO setting: {line.strip()}")

    newline = "\r\n" if "\r\n" in text else "\n"
    base = "".join(lines)
    if base and not base.endswith(("\n", "\r")):
        base += newline
    block = [FIRMWARE_GPIO_BEGIN, "[all]"]
    block.extend(f"gpio={pin}=op,{'dh' if state else 'dl'}" for pin, state in pins.items())
    block.append(FIRMWARE_GPIO_END)
    return base + newline.join(block) + newline


def firmware_gpio_pins():
    """Use the selected system board profile and validated system boot rail settings."""
    config = _read_system_boot_config()
    rails = _rails_on_boot_from_config(config)
    profile = config.get("board_profile", "v2")
    if not isinstance(profile, str) or profile not in BOARD_GPIO_PROFILES:
        raise ValueError(f"unknown board profile: {profile!r}")
    mapping = BOARD_GPIO_PROFILES[profile]
    return {pin: rails[feature] for feature, pin in mapping.items()}


def sync_firmware_gpio_config(remove=False, path=None):
    """Write firmware rail defaults explicitly, keeping the first original as a backup."""
    path = os.path.realpath(path or boot_file("config.txt"))
    folder = os.path.dirname(path)
    prefix = os.path.basename(path) + ".aio-gpio-backup-"
    try:
        # Serialise cooperating sync and remove commands, including the first backup.
        try:
            fd = os.open(folder, os.O_RDONLY)
        except FileNotFoundError:
            if remove:
                return True
            raise
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                with open(path, "rb") as f:
                    original = f.read()
                    mode = stat.S_IMODE(os.fstat(f.fileno()).st_mode)
            except FileNotFoundError:
                if remove:
                    return True
                raise
            pins = None if remove else firmware_gpio_pins()
            updated = firmware_gpio_text(original.decode("latin-1"), pins).encode("latin-1")
            if updated == original:
                print(f"Firmware GPIO config already up to date: {path}")
                return True

            backups = sorted(name for name in os.listdir(folder)
                             if re.fullmatch(re.escape(prefix) + r"\d{8}T\d{6}Z", name))
            if backups:
                backup = os.path.join(folder, backups[0])
                if not os.path.isfile(backup) or os.path.islink(backup):
                    raise ValueError(f"invalid firmware GPIO backup: {backup}")
                print(f"Keeping original firmware GPIO backup: {backup}")
            else:
                backup = os.path.join(folder, prefix + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
                _atomic_write(backup, original, mode=mode, binary=True, strict_sync=True)
                print(f"Saved original firmware GPIO config: {backup}")
            _atomic_write(path, updated, mode=mode, binary=True, strict_sync=True)
            print(f"Firmware GPIO settings {'removed from' if remove else 'written to'} {path}.")
            return True
        finally:
            os.close(fd)
    except (OSError, ValueError, KeyError, RecursionError) as exc:
        print(f"Firmware GPIO config failed ({path}): {exc}", file=sys.stderr)
        return False


def sync_firmware_gpio_command(args):
    if args not in ([], ["--remove"]):
        print("Usage: sudo aiov2_ctl --sync-firmware-gpio [--remove]", file=sys.stderr)
        return 1
    if os.geteuid() != 0:
        print("Run with sudo: aiov2_ctl --sync-firmware-gpio", file=sys.stderr)
        return 1
    return 0 if sync_firmware_gpio_config(remove=bool(args)) else 1


def apply_rails_on_boot(announce=False):
    print("AIO boot rails: started", flush=True)
    try:
        rails = read_boot_rail_config()
    except json.JSONDecodeError as exc:
        print(f"AIO boot rails: failed: invalid JSON at line {exc.lineno}, column {exc.colno}", flush=True)
        return 1
    except (OSError, ValueError) as exc:
        print(f"AIO boot rails: failed: {exc}", flush=True)
        return 1

    failures = []
    if announce:
        print("Applying GPIO rail boot states...")
    for feature, pin in GPIO_MAP.items():
        desired = rails[feature]
        try:
            status = GpioController.set_gpio(pin, desired)
            write = f"exit {status}"
        except (OSError, subprocess.SubprocessError) as exc:
            status = None
            write = type(exc).__name__
        observed, source = GpioController.get_pin_state(pin)
        measured = source in ("pinctrl", "gpiod")
        readback = ("on" if observed else "off") if measured else "unknown"
        print(f"AIO boot rail {feature} (GPIO {pin}): requested {'on' if desired else 'off'}, "
              f"write {write}, readback {readback}", flush=True)
        if status != 0 or not measured or observed != desired:
            failures.append(feature)

    if failures:
        print(f"AIO boot rails: failed: {', '.join(failures)}; see the rail entries in the journal", flush=True)
        return 1
    print(f"AIO boot rails: succeeded: {len(GPIO_MAP)} rails confirmed", flush=True)
    return 0


def apply_mesh_on_boot(enabled, update_config=True, announce=True):
    if update_config:
        config = load_config()
        config["mesh_on_boot"] = bool(enabled)
        if not save_config(config):
            if announce:
                print("Could not save the Meshtastic boot setting.", file=sys.stderr)
            return False

    action = ["enable"] if enabled else ["disable", "--now"]
    status = subprocess.call(
        ["sudo", "-n", "systemctl", *action, "meshtasticd"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    # Read the service's state back rather than trust the call: a sudo -n that could not get root, or a systemd
    # that refused, would otherwise be announced as a change that never happened (#267).
    took = status == 0 and GpioController._service_enabled("meshtasticd") == bool(enabled)
    if announce:
        if took and enabled:
            print("Meshtastic will start on boot.")
        elif took:
            print("Meshtastic will not start on boot (LORA controls startup).")
        else:
            print(f"Meshtastic autostart was not changed (needs root, or systemd refused). "
                  f"Try: sudo systemctl {' '.join(action)} meshtasticd")
    return took

def disable_mesh_autostart_if_default(announce=True):
    config = load_config()
    if bool(config.get("mesh_on_boot", False)):
        return False
    if not GpioController._service_enabled("meshtasticd"):
        return False
    # Only report it as disabled if reading the state back confirms it (#267): a sudo -n with no root leaves it
    # enabled, and claiming otherwise would be wrong.
    return apply_mesh_on_boot(False, update_config=False, announce=announce)

def get_mesh_on_boot_status():
    config = load_config()
    config_enabled = bool(config.get("mesh_on_boot", False))
    service_enabled = GpioController._service_enabled("meshtasticd")
    return {
        "config_enabled": config_enabled,
        "service_enabled": service_enabled,
    }

def format_mesh_on_boot_status(status):
    config_state = "on" if status["config_enabled"] else "off"
    service_state = "enabled" if status["service_enabled"] else "disabled"
    if status["config_enabled"]:
        mode = "override enabled"
    else:
        mode = "default (LORA controls startup)"
    return f"Meshtastic autostart: {service_state} | mesh_on_boot: {config_state} ({mode})"

def print_mesh_on_boot_status():
    print(format_mesh_on_boot_status(get_mesh_on_boot_status()))

def report_and_disable_mesh_autostart_if_default(context_label=None):
    if context_label:
        print(f"\n{context_label}")
    else:
        print("\nMeshtastic boot config status:")

    print_mesh_on_boot_status()
    meshtastic_disabled = disable_mesh_autostart_if_default(announce=False)
    if meshtastic_disabled:
        print("\nMeshtastic autostart disabled (LORA controls startup).")
        print("Override: aiov2_ctl --mesh-on-boot")
        print("Meshtastic boot config status:")
        print_mesh_on_boot_status()
    return meshtastic_disabled

def print_mesh_on_boot_status_hint(context_label=None):
    if context_label:
        print(f"\n{context_label}")
    else:
        print("\nMeshtastic boot config status:")
    print_mesh_on_boot_status()
    print("Override: aiov2_ctl --mesh-on-boot")

BANNER = """
   db    88  dP"Yb      Yb    dP oP"Yb.
  dPYb   88 dP   Yb      Yb  dP  "' dP'
 dP__Yb  88 Yb   dP       YbdP     dP'
dP\"\"\"\"Yb 88  YbodP         YP    .d8888
"""

APP_HEADER = f"""{BANNER}
aiov2_ctl: HackerGadgets uConsole AIOv2 control + telemetry tool
"""

BASH_COMPLETION = r"""# Bash completion for aiov2_ctl

_aiov2_ctl()
{
    local cur prev opts features

    COMPREPLY=()
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev="${COMP_WORDS[COMP_CWORD-1]}"

    opts="
        --help
        --status
        --power
        --watch
        --crash
        --report
        --home
        --battery
        --app
        --power-report
        --power-profile
        --power-auto
        --benchmark
        --gui
        --measure
        --install
        --installer
        --apply
        --features
        --system-updates
        --repair
        --uninstall
        --update
        --channel
        --check-update
        --autostart
        --no-autostart
        --mesh-on-boot
        --mesh-off-boot
        --boot-rail
        --boot-rails-status
        --sync-firmware-gpio
        --firmware-gpio
        --boot-device
        --add-apps
        --remove-apps
        --setup-sudoers
        --companions
        --doctor
        --fixes
        --flipper
        --marauder
        --wifi
        --assess
        --fix-sdr
        --sdr-biastee
        --wifi-monitor
        --sync-rtc
    "

    features="GPS LORA SDR USB"

    if [[ ${COMP_CWORD} -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "${opts} ${features}" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" =~ ^(GPS|LORA|SDR|USB)$ ]] && [[ "${COMP_WORDS[1]}" != "--boot-rail" ]]; then
        COMPREPLY=( $(compgen -W "on off" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--boot-rail" ]]; then
        COMPREPLY=( $(compgen -W "${features}" -- "${cur}") )
        return 0
    fi

    if [[ ${COMP_CWORD} -eq 3 ]] && [[ "${COMP_WORDS[1]}" == "--boot-rail" ]]; then
        COMPREPLY=( $(compgen -W "on off status" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--mesh-on-boot" || "${prev}" == "--sdr-biastee" || "${prev}" == "--wifi-monitor" ]]; then
        COMPREPLY=( $(compgen -W "on off status" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--uninstall" ]]; then
        COMPREPLY=( $(compgen -W "--only --packages --dry-run --yes" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--features" ]]; then
        if [[ "${COMP_CWORD}" == 2 ]]; then
            COMPREPLY=( $(compgen -W "packages update refresh --json" -- "${cur}") )
        else
            COMPREPLY=( $(compgen -W "--json --yes" -- "${cur}") )
        fi
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--system-updates" ]]; then
        COMPREPLY=( $(compgen -W "apply --full --on-battery --yes --json" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--fixes" ]]; then
        if [[ "${COMP_CWORD}" == 2 ]]; then
            COMPREPLY=( $(compgen -W "apply --json" -- "${cur}") )
        else
            COMPREPLY=( $(compgen -W "--only --yes --on-battery" -- "${cur}") )
        fi
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--repair" ]]; then
        COMPREPLY=( $(compgen -W "--dry-run --yes" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--install" ]]; then
        COMPREPLY=( $(compgen -W "--pick --all --only --without --dry-run --yes" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--wifi" ]]; then
        COMPREPLY=( $(compgen -W "radios scan" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--assess" ]]; then
        COMPREPLY=( $(compgen -W "posture devices link explain" -- "${cur}") )
        return 0
    fi

    if [[ ${COMP_CWORD} -ge 3 ]] && [[ "${COMP_WORDS[1]}" == "--assess" ]]; then
        COMPREPLY=( $(compgen -W "--mine --iface --bssid --channel --seconds --yes --json" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--iface" ]]; then
        COMPREPLY=( $(compgen -W "wlan0 wlan1" -- "${cur}") )
        return 0
    fi

    if [[ ${COMP_CWORD} -ge 3 ]] && [[ "${COMP_WORDS[1]}" == "--wifi" ]]; then
        COMPREPLY=( $(compgen -W "--iface --json --save" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--crash" ]]; then
        COMPREPLY=( $(compgen -W "list show latest clear --json" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--app" ]]; then
        COMPREPLY=( $(compgen -W "status restart log" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--report" ]]; then
        COMPREPLY=( $(compgen -W "--save --issue-url" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--home" || "${COMP_WORDS[1]}" == "--battery" ]]; then
        COMPREPLY=( $(compgen -W "--json" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--crash" ]]; then
        COMPREPLY=( $(compgen -W "--json --yes" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--boot-device" ]]; then
        COMPREPLY=( $(compgen -W "status sd nvme toggle" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--measure" ]]; then
        COMPREPLY=( $(compgen -W "${features}" -- "${cur}") )
        return 0
    fi

    if [[ ${COMP_CWORD} -ge 3 ]] && [[ "${COMP_WORDS[1]}" == "--measure" ]]; then
        COMPREPLY=( $(compgen -W "--seconds --interval --settle" -- "${cur}") )
        return 0
    fi
}

complete -F _aiov2_ctl aiov2_ctl
"""



def clear_screen():
    # Works in SSH, local TTY, tmux
    os.system("clear")

def draw_header(title=None):
    clear_screen()
    print(BANNER)
    if title:
        print(f"\n{title}")
        print("-" * len(title))
    print()


# ==============================
# Configuration
# ==============================
class RailFeature(StrEnum):
    GPS = "GPS"
    LORA = "LORA"
    SDR = "SDR"
    USB = "USB"


@dataclass(frozen=True)
class RailDefinition:
    feature: RailFeature
    pin: int
    kind: str
    undriven_default: bool = False
    device: str | None = None


# Keep the established GPIO order and the per-pin fallback for an undriven
# level ("--"). An undriven fallback is independent of the saved boot state.
RAIL_DEFINITIONS = (
    RailDefinition(RailFeature.GPS, 27, "serial", device="/dev/ttyAMA0"),
    RailDefinition(RailFeature.LORA, 16, "spi"),
    RailDefinition(RailFeature.SDR, 7, "usb", undriven_default=True),
    RailDefinition(RailFeature.USB, 23, "usb"),
)


@dataclass(frozen=True)
class BoardDefinition:
    name: str
    rails: tuple[RailDefinition, ...]

    def mappings(self) -> dict[str, dict]:
        return {
            "gpio_map": {rail.feature.value: rail.pin for rail in self.rails},
            "boot_defaults": {rail.pin: rail.undriven_default for rail in self.rails},
            "feature_meta": {
                rail.feature.value: {"type": rail.kind, **({"device": rail.device} if rail.device else {})}
                for rail in self.rails
            },
        }


BOARDS = (BoardDefinition("v2", RAIL_DEFINITIONS),)
BOARD_PROFILES = {board.name: board.mappings() for board in BOARDS}
BOARD_GPIO_PROFILES = {name: profile["gpio_map"] for name, profile in BOARD_PROFILES.items()}


def check_active_board(config):
    name, _ = select_board_profile(config)
    if name != BOARD_PROFILE:
        raise ValueError("Board profile changed. Restart the controller before changing rails.")


def select_board_profile(config):
    name = config.get("board_profile", "v2") if isinstance(config, dict) else "v2"
    if not isinstance(name, str) or name not in BOARD_PROFILES:
        raise ValueError(f"Unsupported AIO board profile: {name!r}. Check {CONFIG_PATH}.")
    return name, BOARD_PROFILES[name]


# Use the system config for hardware mapping so the GUI, sudo commands and
# boot service agree, regardless of the invoking user's preferences.
try:
    try:
        board_config = _read_board_config()
    except PermissionError:
        # A root-only settings file must not prevent an ordinary user reading
        # the one supported pinout. Every write still requires a strict read.
        if set(BOARD_PROFILES) != {"v2"}:
            raise
        board_config = {}
    BOARD_PROFILE, _BOARD = select_board_profile(board_config)
    del board_config
except (ValueError, OSError, RecursionError) as exc:
    # Leave help and firmware removal available, without selecting guessed pins.
    print(exc, file=sys.stderr)
    BOARD_PROFILE = None
    _BOARD = {"gpio_map": {}, "boot_defaults": {}, "feature_meta": {}}
GPIO_MAP = _BOARD["gpio_map"]
BOOT_DEFAULTS = _BOARD["boot_defaults"]
FEATURE_META = _BOARD["feature_meta"]

BATTERY_SUPPLY = "axp20x-battery"
AC_SUPPLY = "axp22x-ac"


# ==============================
# Post-install / Usage tips
# ==============================
POST_INSTALL_TIPS = """
NEXT STEPS / TIPS

Meshtastic
----------
An open-source, off-grid, decentralised mesh network for low-power devices.

 • Launch: meshtastic-ui
 • Set your call sign and country in settings
 • US users: set Frequency Slot to 20
 • Map packs go in: /home/USER/.portduino/default/maps
 • Ensure the LoRa module is powered on (use aiov2_ctl if needed)

SDR++ (Brown)
-------------
A lightweight, open-source SDR application.

 • Launch: sdrpp
 • Select the RTL-SDR from Sources (top-left)
 • Click ▶ Play to start receiving

Audio on Debian Trixie (PipeWire):
 • Open the left sidebar
 • Go to Module Manager
 • Search for: audio
 • Add: linux_pulseaudio_sink
 • Open Sinks and select your audio output

tar1090
-------
Web interface for ADS-B decoders (readsb / dump1090-fa).

 • tar1090 runs on top of readsb
 • The SDR can only be used by one app at a time
 • This setup starts readsb when tar1090 launches and stops it on exit

PyGPSClient
-----------
Graphical GPS / GNSS diagnostics tool.

 • Launch: pygpsclient
 • Initial GPS lock may take time (antenna dependent)
 • Opens on /dev/serial0 (the GPS UART) at 9600 baud
 • Click the USB/UART icon to connect
 • Keep the GPS powered at boot: sudo aiov2_ctl --boot-rail GPS on

General
-------
 • A reboot after install is recommended
"""



# ==============================
# Help text
# ==============================
HELP_TEXT = (
    APP_HEADER
    + f"""
USAGE:
  aiov2_ctl
  aiov2_ctl --status
  aiov2_ctl --power
  aiov2_ctl --watch
  aiov2_ctl --home [--json]                        (Home tiles as text; the one for a dead screen over SSH)
  aiov2_ctl --battery [--json]                     (battery percent, watts, direction, time left, per-rail draw)
  aiov2_ctl --crash [list|show N|latest|clear --yes] [--json]
  aiov2_ctl --report [--save FILE] [--issue-url]   (the same redacted report the app's Debug page prepares)
  aiov2_ctl --app [status|restart|log [-n 200]]
  aiov2_ctl --power-report [--json]
  aiov2_ctl --power-profile [status|performance|balanced|battery]   (changing needs sudo; lasts until reboot)
  aiov2_ctl --power-auto status|on|off|apply|set battery=<profile> charging=<profile>
  aiov2_ctl --benchmark [cpu|memory|disk|all|history] [--json] [--dir FOLDER]
  aiov2_ctl --gui
  aiov2_ctl --measure <FEATURE> [--seconds N] [--interval S] [--settle S]
  aiov2_ctl <FEATURE> on|off
  aiov2_ctl --install
  aiov2_ctl --update
  aiov2_ctl --channel [stable|beta]
  aiov2_ctl --check-update
  aiov2_ctl --version                              (version and controller fingerprint)
  aiov2_ctl --firmware-gpio [show|apply|remove]     (optional early boot rail settings)
  aiov2_ctl --help
  aiov2_ctl --autostart
  aiov2_ctl --no-autostart
    aiov2_ctl --mesh-on-boot [on|off|status]
    aiov2_ctl --boot-rail <FEATURE> on|off|status
    aiov2_ctl --boot-rails-status
    sudo aiov2_ctl --sync-firmware-gpio [--remove]
    aiov2_ctl --net status|neighbors|listen|sweep|ports   (wired network, passive first)
    aiov2_ctl --assess posture|devices|link|explain                (defensive self-assessment of your own network, read-only)
    aiov2_ctl --wifi-listen [--channel 6]                (passive Wi-Fi signal listening for Sense, needs root)
    aiov2_ctl --wifi-survey [--band all] [--pcap]        (passive survey: access points, stations, probes, deauth floods; needs root)
    aiov2_ctl --bt-scan [--seconds 30]                   (passive Bluetooth scan: devices advertising nearby; needs root)
  sudo aiov2_ctl --boot-device <status|sd|nvme|toggle>
  sudo aiov2_ctl --add-apps
  sudo aiov2_ctl --remove-apps
  sudo aiov2_ctl --fix-sdr
  sudo aiov2_ctl --sdr-biastee on|off|status
  sudo aiov2_ctl --wifi-monitor on|off|status
  sudo aiov2_ctl --radio-silence on|off|status [--json]   (Wi-Fi, Bluetooth and LoRa off; off puts back what was on)
  sudo aiov2_ctl --sync-rtc
  aiov2_ctl --fixes [--json]                             (common uConsole fixes: applied, consent-only or documented)
  sudo aiov2_ctl --fixes apply [--only NAME...] [--yes]  (apply the safe fixes; asks first, refuses apt on battery)

RADIO CLI (headless, receive first; the only transmit is the gated --transmit path):
  aiov2_ctl --decode <kind> [--seconds N] [--mhz MHz] [--json]   (receive and classify one radio mode, then print the readings)
  --decode     Receive and classify one mode and print its readings; receive only, never transmits  [--seconds N] [--mhz MHz] [--json]
               kinds: sensors ais aprs adsb rds vor fox-hunt navtex hfdl dab tetra same epirb morse p25 dmr subghz-survey
               takes the shared SDR dongle lock and fails closed if it is busy; --seconds defaults to 20
  --record [--iq|--audio] --mhz F [--seconds N] [--json]  record I/Q (default) or demodulated audio at F MHz to the recordings store
  --calibrate [--mhz F] [--json]  measure oscillator ppm from an FM pilot and print the old and new value
  --fm --mhz F [--seconds N] [--json]  listen to FM broadcast at F MHz and report the RDS station and signal
  aiov2_ctl --satpasses [--hours N] [--json]                              (upcoming satellite passes with downlink frequency; needs a GPS fix)
  aiov2_ctl --tiles download --bbox MINLON,MINLAT,MAXLON,MAXLAT [--zoom A-B]   (cache OSM map tiles offline for the Map tab; honours the no-bulk policy)
  aiov2_ctl --tiles status [--json]                                        (map tile cache coverage and size)
  aiov2_ctl --gps-time [--apply] [--json]                                  (chrony time source, stratum and offset; --apply writes the GPS fragment, needs sudo)
  --webaccess start|stop|status [--window SECS] [--json]  open the read-only phone status page (off until started; serves until Ctrl-C)
  --mqtt start|stop|status [--json]  run the Home Assistant MQTT bridge in the foreground, stop it or check its status
  --mqtt set --host H --port P --topic T [--username U] [--password PW] [--allow LIST] [--deny LIST]  save the broker settings
  --meshcore engine <name>|status [--json]  put meshtastic|meshcore|off on the LoRa radio, or report which engine holds it
  --phone-charge status|on|off|auto [--below N] [--json]  stop the kit charging a tethered iPhone (auto: off on battery below N%, default 30; on/off/auto need root)
  --csi check|status|run [--minutes N] [--json]        (Wi-Fi CSI sensing; listen only, run needs the sudoers rule)
  --wardrive [--ble|--wifi] [--seconds N] [--json]     (passive wardriving log, WiGLE CSV; one radio at a time)
  --traffic --iface IF --subnet CIDR [--authorise CIDR] [--seconds N] [--json]  (own-network traffic picture; listen only)
  --ble-adv [--seconds N] [--json]                     (decode nearby BLE advertisements; passive)
  --remote-id [--seconds N] [--json]                   (decode drone Remote ID broadcasts; passive, BLE)
  --flock [--ble|--wifi] [--seconds N] [--json]        (watch for Flock camera signatures; passive)
  --transmit <fm|fsk|afsk|rds|signalling|remote> --mhz F [mode args] [--callsign CS] [--gain dB] [--json]
      dry run by default (previews, opens no radio); add --yes to transmit, --dry-run always wins
      fm:  --mhz F --target NAME [--tone HZ] [--seconds S] [--dev HZ]   (a test tone, FM)
      fsk: --mhz F --target NAME --bits 0101 [--baud B] [--dev HZ]
      afsk: --mhz F --target NAME --bits 0101 [--baud B] [--dev HZ]    (Bell 202, FM)
      rds: --mhz F --pi CODE --ps NAME [--rt TEXT] [--pty N] [--tone HZ] [--seconds S]
      signalling: --mhz F (one of) --selcall STD --digits D | --dtmf KEYS | --pocsag RIC [--text T|--digits D] [--baud B] [--func 0-3] | --mdc UNIT [--op B] [--arg B]
      remote: (one of) --secplus FIXED --counter N | --keeloq --serial S --button B --hop H | --brand NAME --button WHICH [--pin P] [--mhz F]

FEATURES:
  {', '.join(GPIO_MAP.keys())}

COMMANDS:
  --status     One-shot system + battery snapshot
  --power      Live power monitor (Ctrl+C to exit)
  --watch      Compact live GPIO + power line
  --home       Home tiles as text over SSH: rails, battery, CPU/temp, Wi-Fi, GPS, services  [--json]
  --battery    Battery percent, volts, amps, watts, direction, time left and per-rail draw  [--json]
  --crash      Saved crash reports, redacted: list | show N | latest | clear --yes  [--json]
  --report     The redacted report the Debug page prepares  [--save FILE] [--issue-url]
  --app        Is the app running and where; restart it; tail its log: status | restart | log [-n 200]
  --power-report   Read only report of CPU, temperature, throttling, battery, radios and services, with suggestions
  --power-profile  Performance, balanced or battery mode for the CPU and Wi-Fi (not kept across a reboot)
  --power-auto     Pick the profile by itself on battery and on charge, while the tray or app runs
  --benchmark      Short CPU, memory and disk benchmark, kept in a history to compare runs
  --gui        System tray controller
  --battery-guard status|on|off|shed|calibrate|check  Battery level, warnings, safe shutdown, calibration
  --brownout-check [--json]  What would help the unit survive a flat battery (read only)
  --usb-rail-check [--json]  Whether this unit hits the internal USB-rail brown-out (read only)
  --usb-rail-clear           Forget the USB-rail brown-out marker (after swapping to fixed hardware)
  --usb-rail-mark            Mark this unit affected, if you know its earlier hardware browns out
  --measure    Measure power delta of a feature
  --install    Install everything: the controller, tray, ops app and console, and the radio packages
               [--pick] [--all | --only LIST | --without LIST] [--dry-run] [--yes]
  --installer  The same installer as a window: tick features, see the plan, install or repair
  --apply      Make the installed features exactly a list: the rest are removed, these installed
               --keep LIST [--dry-run] [--yes]
  --features   What can be installed, what is on by default and what is installed now
               (--features --json gives the same as data, for a program to read)
               packages [FEATURE] [--json]  each feature's packages, installed and available versions
               update FEATURE [--yes]       upgrade or install just that feature's packages (sudo)
               refresh [--yes]              fetch fresh package lists: contacts the package servers (sudo)
  --system-updates  What system updates are waiting, read from the package lists here  [--json]
               apply [--full] [--on-battery] [--yes]  install them (sudo); refuses on battery
  --repair     Go over what is installed and put back what is missing  [--dry-run] [--yes]
  --uninstall  Remove what this tool installed; packages, rails and your data are left
               [--only LIST] [--packages] [--dry-run] [--yes]
  --update     Pull latest version from git and reinstall
  --check-update     Check for updates and prompt to install
  --channel          Show the update channel, or switch it: --channel stable|beta [--yes]
  --autostart        Enable GUI autostart on login
  --no-autostart     Disable GUI autostart
        --mesh-on-boot     Enable meshtasticd autostart (or status)
        --mesh-off-boot    Disable meshtasticd autostart (default)
      --boot-rail      Set per-rail GPIO state to apply on boot
      --boot-rails-status   Show configured per-rail boot states
      --sync-firmware-gpio  Copy saved boot rails to config.txt (or --remove)
  --boot-device   Set EEPROM boot order (SD/eMMC vs NVMe first)
  --add-apps   Install HackerGadgets AIO apps
  --fix-sdr    Free the RTL-SDR from the kernel DVB driver
  --sdr-biastee  Power the SDR antenna input (bias tee) while readsb runs
  --wifi-monitor Keep NetworkManager off the USB WiFi for monitor mode
  --sync-rtc   Write current system time to hardware RTC
  --remove-apps   Remove HackerGadgets AIO apps
  --companions    Detect a Flipper Zero or ESP32 board on USB (detection only)
  --doctor        Read only health check for the uConsole (RTC, kernel, EEPROM, battery, storage)
  --flipper       Flipper info, ls, apps, open (see: aiov2_ctl --flipper)
  --marauder      Passive ESP32 Marauder scanning and logging (see: aiov2_ctl --marauder)
  --wifi          Wi-Fi radios and a passive scan: radios, scan [--iface wlan0|wlan1] [--json] [--save]
  --assess        Defensive Wi-Fi self-assessment of your own network, read-only: posture (encryption, WPS,
                  evil-twin, channels), devices (inventory and exposed services, --yes for the confirmed
                  sweep/ports), link --bssid B (signal, roaming, drop-outs). Never transmits.
  --setup-sudoers Let the tray change rails/services without a password (--remove to undo)
  --update --yes  Apply updates without the confirmation prompt

NOTES:
  • Battery power is the truth source
  • <0.05 W deltas are below noise floor
  • --status is a one-shot snapshot
  • GUI left-click opens status window
  • GUI right-click opens menu
"""
    + POST_INSTALL_TIPS
)




# ==============================
# Autostart (XDG)
# ==============================
AUTOSTART_DESKTOP = """[Desktop Entry]
Type=Application
Name=AIO v2 Controller
Comment=GPIO tray controller
Exec=sh -c "sleep 5; exec /usr/bin/python3 /usr/local/bin/aiov2_ctl --gui"
Terminal=false
X-GNOME-Autostart-enabled=true
"""

SYSTEM_DESKTOP_ENTRY = """[Desktop Entry]
Type=Application
Name=AIO v2 Controller
Comment=HackerGadgets uConsole AIO v2 controller
Exec=/usr/bin/python3 /usr/local/bin/aiov2_ctl --gui
Icon=/usr/local/share/aiov2_ctl/img/pcb-board.png
Terminal=false
Categories=System;Utility;
StartupNotify=false
"""

INSTALLER_DESKTOP_ENTRY = """[Desktop Entry]
Type=Application
Name=AIO v2 Installer
Comment=Add, remove or repair the uConsole AIO v2 features
Exec=/usr/bin/python3 /usr/local/bin/aiov2_ctl --installer
Icon=/usr/local/share/aiov2_ctl/img/installer.png
Terminal=false
Categories=System;Settings;
StartupNotify=false
"""

RAILS_BOOT_SERVICE_UNIT = """[Unit]
Description=AIO v2 apply GPIO rail boot states
After=local-fs.target systemd-udev-trigger.service
Before=meshtasticd.service
Before=readsb.service
After=systemd-udevd.service
Wants=local-fs.target systemd-udev-trigger.service

[Service]
Type=oneshot
ProtectSystem=true
ProtectKernelModules=true
PrivateTmp=true
StandardOutput=journal
StandardError=journal
# Give coldplug (including the SPI controller) a bounded chance to finish.
# A missing radio or busy udev queue must not prevent the other rails being set.
ExecStartPre=-/usr/bin/udevadm settle --timeout=10
ExecStart=/usr/bin/python3 /usr/local/bin/aiov2_ctl --apply-boot-rails

[Install]
WantedBy=multi-user.target
"""


def autostart_is_stale(text):
    """Recognise our older entries, including the forced X11 version."""
    return "aiov2_ctl --gui" in (text or "") and text != AUTOSTART_DESKTOP


def check_tray_autostart(text, tray_running):
    """Doctor check. text is the autostart file or None when there is none."""
    if text is None:
        return []
    if autostart_is_stale(text):
        return [("warn", "Tray: your autostart entry is out of date. Fix it with: "
                         "aiov2_ctl --autostart")]
    if not tray_running:
        return [("info", "Tray: autostart is set up but the tray is not running. "
                         "Start it now with: aiov2_ctl --gui")]
    return [("ok", "Tray: autostart is current and the tray is running.")]


def autostart_path():
    return os.path.expanduser("~/.config/autostart/aiov2_ctl.desktop")

def enable_autostart():
    if os.geteuid() == 0:
        print("Do not run --autostart as root.")
        return 1

    path = autostart_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)

    if os.path.exists(path):
        try:
            with open(path) as f:
                current = f.read()
        except OSError:
            current = ""
        if not autostart_is_stale(current):
            print("Autostart already enabled.")
            return 0
        with open(path, "w") as f:
            f.write(AUTOSTART_DESKTOP)
        print(f"Autostart updated: {path}")
        return 0

    with open(path, "w") as f:
        f.write(AUTOSTART_DESKTOP)

    print(f"Autostart enabled: {path}")
    return 0

def disable_autostart():
    if os.geteuid() == 0:
        print("Do not run --no-autostart as root.")
        return 1

    path = autostart_path()
    if os.path.exists(path):
        os.remove(path)
        print("Autostart disabled.")
    else:
        print("Autostart already disabled.")

    return 0

def read_os_release():
    info = {}
    try:
        with open("/etc/os-release") as f:
            for line in f:
                if "=" not in line:
                    continue
                key, _, value = line.strip().partition("=")
                info[key] = value.strip('"')
    except OSError:
        pass
    return info


def meshtastic_repo_dir(info=None, debian_version_path="/etc/debian_version"):
    """
    Pick the OBS repo flavour matching this host.

    The Meshtastic builds are per-suite: the Debian_12 build links against
    libgpiod2, which trixie-based systems (Kali rolling included) no longer
    ship, so picking the wrong one makes meshtasticd uninstallable.
    """
    info = read_os_release() if info is None else info
    codename = info.get("VERSION_CODENAME", "").lower()
    distro_id = info.get("ID", "").lower()

    prefix = "Raspbian" if distro_id == "raspbian" else "Debian"

    if codename == "bookworm":
        return f"{prefix}_12"
    # kali-last-snapshot is a frozen copy of kali-rolling, which is trixie-based.
    if codename in ("trixie", "forky", "sid", "unstable", "kali-rolling", "kali-last-snapshot"):
        return f"{prefix}_13"
    if distro_id == "kali":
        return f"{prefix}_13"

    # Unknown codename: fall back to the base version. Testing and Kali report
    # a name there ("trixie/sid", "kali-rolling"), not a number.
    try:
        with open(debian_version_path) as f:
            text = f.read().strip().lower()
    except OSError:
        return f"{prefix}_13"
    head = text.split(".")[0]
    if text.startswith("bookworm") or (head.isdigit() and int(head) <= 12):
        return f"{prefix}_12"
    return f"{prefix}_13"


def ensure_meshtastic_repo(apt_dir: str | Path = "/etc/apt") -> bool:
    """Install a suite-specific deb822 source and migrate the old unscoped key.

    Download the key before replacing any files so a failed refresh leaves the
    existing repository usable. The legacy files belong to this repository.
    """
    apt_dir = Path(apt_dir)
    legacy = apt_dir / "sources.list.d/network:Meshtastic:beta.list"
    source = apt_dir / "sources.list.d/network_Meshtastic_beta.sources"
    old_key = apt_dir / "trusted.gpg.d/network_Meshtastic_beta.gpg"
    key = apt_dir / "keyrings/network_Meshtastic_beta.gpg"
    repo_dir = meshtastic_repo_dir()
    base = f"https://download.opensuse.org/repositories/network:/Meshtastic:/beta/{repo_dir}/"
    wanted = f"Types: deb\nURIs: {base}\nSuites: /\nSigned-By: {key}\n"

    for entry in (source, legacy, old_key, key):
        if entry.is_symlink():
            raise ValueError(f"Refusing to replace a linked APT file: {entry}")
    if legacy.exists():
        lines = legacy.read_text().splitlines()
        if any(line.strip() and not line.lstrip().startswith("#") and
               not re.fullmatch(r"deb\s+(?:\[[^]]+\]\s+)?https?://download\.opensuse\.org/repositories/"
                                r"network:/Meshtastic:/beta/[^ ]+\s+/", line.strip()) for line in lines):
            raise ValueError(f"Unexpected package source in {legacy}")
    if source.exists() and not _file_is(source, wanted):
        previous = source.read_text()
        if not re.fullmatch(r"Types: deb\nURIs: https://download\.opensuse\.org/repositories/"
                            r"network:/Meshtastic:/beta/[^\s]+/\nSuites: /\nSigned-By: " + re.escape(str(key)) +
                            r"\n?", previous):
            raise ValueError(f"Unexpected package source in {source}")

    current = _file_is(source, wanted) and key.is_file() and key.stat().st_size > 0
    if not current:
        print(f"Pointing Meshtastic repo at {repo_dir}…")
        armoured = subprocess.run(
            ["curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
             "--max-time", "55", f"{base}Release.key"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=60,
        ).stdout
        dearmoured = subprocess.run(
            ["gpg", "--batch", "--dearmor"], input=armoured, stdout=subprocess.PIPE,
            check=True, timeout=30,
        ).stdout
        if not dearmoured:
            raise ValueError("Meshtastic signing key is empty")
        _atomic_write(key, dearmoured, binary=True, strict_sync=True)
        _atomic_write(source, wanted, strict_sync=True)

    changed = not current or legacy.exists() or old_key.exists()
    legacy.unlink(missing_ok=True)
    old_key.unlink(missing_ok=True)
    return changed


def apt_install(packages, recommends=False):
    """Install packages, returning the list that failed."""
    # Several of these packages ship conffiles that earlier source-based
    # installs already wrote, and a conffile prompt would hang a -y run.
    env = apt_quiet_env()

    failed = []
    for pkg in packages:
        cmd = apt_install_argv([pkg])
        if recommends:
            cmd.insert(2, "--install-recommends")

        print(f"\nInstalling {pkg}…")
        try:
            result = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, check=False, timeout=1800)
            if result.returncode == 0:
                continue
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"Could not finish installing {pkg}: {exc}")
        print(f"Failed to install {pkg}.")
        failed.append(pkg)

    return failed


def target_user():
    """The desktop user behind a sudo invocation."""
    user = os.environ.get("SUDO_USER")
    if user and user != "root":
        return user
    try:
        return subprocess.check_output(["logname"], text=True).strip()
    except (subprocess.CalledProcessError, OSError):
        return None


def target_home(user=None):
    user = user or target_user()
    if not user:
        return None
    try:
        return pwd.getpwnam(user).pw_dir
    except KeyError:
        return None


PYGPSCLIENT_PATH_LINE = 'export PATH="$HOME/.pygpsclient/bin:$PATH"'

PYGPSCLIENT_CONFIG = """{
  "userport_s": "/dev/serial0",
  "bpsrate_n": 9600
}
"""


def prepare_pygpsclient_profile(warn=False):
    """
    The pygpsclient package's installer appends a PATH line to the login
    profile and then sources it with bash. On a zsh system that profile
    contains zsh-only builtins, so bash aborts and the postinst never
    creates the launcher symlink. Guard the zsh-only block and drop the
    duplicate PATH lines earlier failed runs left behind.
    """
    home = target_home()
    if not home:
        return

    zsh_profiles = (".zprofile", ".zshrc")
    profiles = zsh_profiles + ((".profile", ".bash_profile", ".bashrc", ".bash_login") if warn else ())
    shadows_python = False
    for name in profiles:
        path = os.path.join(home, name)
        if not os.path.isfile(path):
            continue

        try:
            with open(path) as f:
                lines = f.read().split("\n")
        except OSError:
            continue

        shadows_python |= any(
            line.strip().startswith("export PATH=")
            and ".pygpsclient/bin" in line
            and "$PATH" in line.split(".pygpsclient/bin", 1)[1]
            for line in lines
        )
        if name not in zsh_profiles:
            continue

        out = []
        changed = False
        seen_path_line = False

        for line in lines:
            stripped = line.strip()

            # Collapse the repeated PyGPSClient PATH stanza to one copy.
            if stripped == "# Path to PyGPSClient executable":
                if seen_path_line:
                    changed = True
                    continue
                out.append(line)
                continue

            if stripped.startswith('export PATH=') and ".pygpsclient/bin" in stripped:
                if seen_path_line:
                    changed = True
                    continue
                seen_path_line = True
                shadows_python = True
                # The installer spells the home as /home/"$(logname)", which
                # comes out empty without a controlling terminal.
                if stripped != PYGPSCLIENT_PATH_LINE:
                    indent = line[:len(line) - len(line.lstrip())]
                    line = indent + PYGPSCLIENT_PATH_LINE
                    changed = True
                out.append(line)
                continue

            # zsh-only builtin: skip it when a POSIX shell sources the file.
            if stripped.startswith("emulate ") and "ZSH_VERSION" not in line:
                indent = line[:len(line) - len(line.lstrip())]
                out.append(f'{indent}[ -n "$ZSH_VERSION" ] && {stripped}')
                changed = True
                continue

            out.append(line)

        if changed:
            print(f"Making {path} safe to source from sh…")
            with open(path, "w") as f:
                f.write("\n".join(out))

    if warn and shadows_python:
        print("PyGPSClient puts its virtualenv first on PATH. If the tray cannot import PyQt6, "
              "start it with system Python: /usr/bin/python3 /usr/local/bin/aiov2_ctl --gui")


def finalize_pygpsclient():
    """
    Finish what the pygpsclient postinst leaves undone: the launcher it
    skips when its install script trips, the venv it builds as root inside
    the user's home, and a first-run config that finds the GPS.
    """
    user = target_user()
    home = target_home(user)
    if not home:
        return

    venv = os.path.join(home, ".pygpsclient")
    src = os.path.join(venv, "bin", "pygpsclient")
    link = "/usr/local/bin/pygpsclient"

    if not os.path.isfile(src):
        return

    if not os.path.exists(link):
        print(f"Linking {link} → {src}")
        try:
            os.symlink(src, link)
        except OSError as exc:
            print(f"Could not create the pygpsclient launcher: {exc}")

    # A root-owned venv stops PyGPSClient's in-app updater installing into it.
    owner = pwd.getpwnam(user)
    if os.stat(venv).st_uid != owner.pw_uid:
        print(f"Handing {venv} back to {user}…")
        subprocess.call(["chown", "-R", f"{owner.pw_uid}:{owner.pw_gid}", venv])

    # With no config PyGPSClient preselects the first scanned port,
    # /dev/ttyACM0 — the uConsole keyboard. /dev/serial0 is the GPS UART and,
    # being a symlink, is left out of the scan, so as the user-defined port
    # it is listed first and selected.
    config = os.path.join(home, "pygpsclient.json")
    if not os.path.exists(config):
        print(f"Pointing PyGPSClient at the GPS UART → {config}")
        with open(config, "w") as f:
            f.write(PYGPSCLIENT_CONFIG)
        os.chown(config, owner.pw_uid, owner.pw_gid)


def readsb_json_present():
    return os.path.isfile("/run/readsb/aircraft.json")


def readsb_service_running():
    """
    A decoder only counts if the unit is settled. readsb writes its json
    before it opens the SDR, so with no dongle attached the files appear
    and are then wiped again by the Restart=always loop.
    """
    out = subprocess.run(
        ["systemctl", "is-active", "readsb"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True
    ).stdout.strip()
    return out == "active" and readsb_json_present()


SDR_BLACKLIST_PATH = "/etc/modprobe.d/blacklist-rtlsdr.conf"
SDR_UDEV_PATH = "/etc/udev/rules.d/99-rtlsdr-nosuspend.rules"

SDR_UDEV_RULES = """# RTL2832U SDR on the AIO v2 board.
# USB autosuspend (usbcore default: 2s) leaves the R820T tuner
# unresponsive on I2C (r82xx_write: i2c wr failed=-9) and can drop the
# device off the bus entirely. Keep it powered whenever it is attached.
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="0bda", ATTR{idProduct}=="2832", ATTR{power/control}="on", ATTR{power/autosuspend}="-1"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="0bda", ATTR{idProduct}=="2838", ATTR{power/control}="on", ATTR{power/autosuspend}="-1"
"""

SDR_BLACKLIST = """# The RTL2832U on the AIO v2 board is used as an SDR via librtlsdr
# (readsb, SDR++, rtl_433). The kernel DVB-T driver claims the device
# first and blocks them, so keep it out of the way.
blacklist dvb_usb_rtl28xxu
blacklist rtl2832
blacklist rtl2830
blacklist dvb_usb_v2
"""

SDR_RECOVERY_DROPIN_PATH = "/etc/systemd/system/readsb.service.d/10-aiov2-sdr-recovery.conf"
SDR_BIASTEE_DROPIN_PATH = "/etc/systemd/system/readsb.service.d/20-aiov2-sdr-biastee.conf"
RTL_BIAST = "/usr/bin/rtl_biast"
SDR_WATCHDOG_SERVICE = "aiov2-sdr-watchdog.service"
SDR_WATCHDOG_TIMER = "aiov2-sdr-watchdog.timer"

SDR_RECOVERY_DROPIN = """# Installed by aiov2_ctl --install.
# The on-board RTL2832U intermittently wedges at tuner init or drops off
# USB, and readsb's Restart= loop cannot bring it back on its own. Wait
# for the tuner before starting, and power cycle the SDR rail after a
# failed run.
[Unit]
After=aiov2-rails-boot.service

[Service]
ExecStartPre=+/usr/bin/python3 /usr/local/bin/aiov2_ctl --sdr-recovery prestart
ExecStopPost=+/usr/bin/python3 /usr/local/bin/aiov2_ctl --sdr-recovery poststop
TimeoutStartSec=60
"""

SDR_BIASTEE_DROPIN = f"""# Installed by aiov2_ctl --sdr-biastee on.
# Debian/Kali readsb builds accept --enable-biastee but never switch the
# rtlsdr bias tee, so turn it (GPIO0) on just before readsb opens the
# tuner. It stays on until the SDR loses power and is set again on every
# start, including after an SDR rail power cycle.
[Service]
ExecStartPre=+{RTL_BIAST} -d 0 -b 1
"""

WIFI_MONITOR_CONF_PATH = "/etc/NetworkManager/conf.d/99-aiov2-usb-wifi-unmanaged.conf"

WIFI_MONITOR_CONF = """# Installed by aiov2_ctl --wifi-monitor on.
# Leave the AIO v2 USB WiFi (MT7961, mt7921u: wlan1 / wlan1mon) to
# monitor-mode tools. NetworkManager otherwise re-randomises its MAC for
# scans and fights monitor mode, which is why airmon-ng suggests
# "check kill" -- and that stops the NetworkManager and wpa_supplicant
# keeping the onboard WiFi online. Matching the driver survives both the
# MAC changes and airmon-ng renaming the interface.
[keyfile]
unmanaged-devices=driver:mt7921u
"""

SDR_WATCHDOG_SERVICE_UNIT = """[Unit]
Description=AIO v2 recover readsb if the RTL-SDR stops delivering samples

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /usr/local/bin/aiov2_ctl --sdr-recovery check
"""

SDR_WATCHDOG_TIMER_UNIT = """[Unit]
Description=AIO v2 check readsb RTL-SDR sample flow every minute

[Timer]
OnBootSec=3min
OnUnitActiveSec=1min

[Install]
WantedBy=timers.target
"""


def rtlsdr_present():
    """True if an RTL2832U is on the USB bus."""
    out = GpioController.run(["lsusb"]) or ""
    return "0bda:2832" in out or "0bda:2838" in out


def dvb_driver_loaded():
    return "dvb_usb_rtl28xxu" in (GpioController.run(["lsmod"]) or "")


def rtlsdr_usable():
    """True if librtlsdr can claim the tuner (no DVB driver in the way)."""
    return rtlsdr_present() and not dvb_driver_loaded()


def set_sdr_rail(state):
    pin = GPIO_MAP.get("SDR")
    if pin is None:
        return False
    return GpioController.set_gpio(pin, state) == 0


def wait_for_rtlsdr(seconds=10, check=None):
    check = check or rtlsdr_present
    for _ in range(seconds):
        time.sleep(1)
        if check():
            return True
    return False


def cycle_sdr_rail():
    """
    Power cycle the SDR rail so the tuner re-enumerates.

    The RTL2832U can wedge after a driver unbind or a marginal power
    event — it drops to full-speed and answers descriptor reads with
    -EPIPE until the rail is dropped. We own that rail, so use it.
    """
    if not set_sdr_rail(False):
        return False

    print("Power cycling the SDR rail…")
    try:
        time.sleep(3)
    finally:
        restored = set_sdr_rail(True)
    if not restored:
        return False
    return wait_for_rtlsdr()


def unload_dvb_driver():
    """
    Remove the kernel DVB-T driver from the tuner.

    It holds a reference for as long as the device is attached, so a
    plain `modprobe -r` fails while the rail is up — and the driver then
    simply rebinds the next time the device enumerates. Drop the rail
    first, unload, then bring it back with the blacklist in force.
    """
    if not dvb_driver_loaded():
        return True

    print("Unloading dvb_usb_rtl28xxu…")
    set_sdr_rail(False)
    time.sleep(2)

    for mod in ("dvb_usb_rtl28xxu", "dvb_usb_v2"):
        subprocess.call(["modprobe", "-r", mod],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    removed = not dvb_driver_loaded()

    set_sdr_rail(True)
    wait_for_rtlsdr()

    if not removed:
        print("dvb_usb_rtl28xxu is still loaded; a reboot will apply the blacklist.")

    return removed


def ensure_sdr_driver():
    """
    Keep the kernel DVB-T driver off the RTL2832U.

    Left to itself, dvb_usb_rtl28xxu binds the tuner at enumeration and
    librtlsdr consumers — readsb, SDR++, rtl_433 — fail with
    `usb_claim_interface error -6`. Blacklisting it is a standard
    RTL-SDR setup step and this board is no exception.
    """
    try:
        with open(SDR_BLACKLIST_PATH) as f:
            current = f.read()
    except OSError:
        current = None

    if current != SDR_BLACKLIST:
        print(f"Blacklisting the DVB-T driver → {SDR_BLACKLIST_PATH}")
        with open(SDR_BLACKLIST_PATH, "w") as f:
            f.write(SDR_BLACKLIST)
        os.chmod(SDR_BLACKLIST_PATH, 0o644)

    ensure_sdr_udev_rules()

    return unload_dvb_driver()


def ensure_sdr_udev_rules():
    """Keep USB autosuspend away from the tuner."""
    try:
        with open(SDR_UDEV_PATH) as f:
            current = f.read()
    except OSError:
        current = None

    if current == SDR_UDEV_RULES:
        return

    print(f"Disabling USB autosuspend for the tuner → {SDR_UDEV_PATH}")
    with open(SDR_UDEV_PATH, "w") as f:
        f.write(SDR_UDEV_RULES)
    os.chmod(SDR_UDEV_PATH, 0o644)

    subprocess.call(["udevadm", "control", "--reload-rules"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def ensure_rtlsdr_ready():
    """Get the on-board tuner into a state librtlsdr can open."""
    ensure_sdr_driver()

    if rtlsdr_usable():
        return True

    if not rtlsdr_present():
        print("No RTL-SDR on the USB bus; attempting recovery…")
        cycle_sdr_rail()

    return rtlsdr_usable()


def ensure_adsb_decoder():
    """
    tar1090's installer refuses to run unless a decoder is already
    producing aircraft.json. Install readsb and get it emitting one.

    With no SDR dongle attached readsb exits at sdrOpen(), so fall back to
    reconfiguring the unit for net-only operation: the installer only
    needs the json to exist, and tar1090's own postinst rebuilds readsb
    and restarts the service partway through, which would wipe any
    throwaway instance we started alongside it.

    Returns a handle for stop_temp_decoder(), or None if nothing to undo.
    """
    if readsb_service_running():
        return None

    if not shutil.which("readsb"):
        print("\nInstalling readsb (required by tar1090)…")
        if apt_install(["readsb"]):
            print("readsb could not be installed; skipping tar1090.")
            return None

    ensure_rtlsdr_ready()

    subprocess.call(["systemctl", "start", "readsb"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    for _ in range(10):
        if readsb_service_running():
            return None
        time.sleep(1)

    # A readsb that dies mid-stream can leave the tuner wedged: it drops
    # off the bus and re-enumerates at full speed with failing descriptor
    # reads. Stop the restart loop, power cycle the rail, and retry once.
    print("readsb did not come up; recovering the tuner…")
    subprocess.call(["systemctl", "stop", "readsb"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)

    if ensure_rtlsdr_ready():
        subprocess.call(["systemctl", "start", "readsb"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(10):
            if readsb_service_running():
                return None
            time.sleep(1)
        subprocess.call(["systemctl", "stop", "readsb"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    print("No SDR decoder running; running readsb net-only for the install…")
    print("(tar1090 only needs aircraft.json to exist to complete setup.)")

    defaults = "/etc/default/readsb"
    try:
        with open(defaults) as f:
            original = f.read()
    except OSError:
        print("Could not read /etc/default/readsb; skipping tar1090 setup.")
        return None

    patched, count = re.subn(
        r"^RECEIVER_OPTIONS=.*$",
        'RECEIVER_OPTIONS="--net-only"',
        original,
        flags=re.MULTILINE
    )
    if not count:
        patched = original.rstrip("\n") + '\nRECEIVER_OPTIONS="--net-only"\n'

    with open(defaults, "w") as f:
        f.write(patched)

    subprocess.call(["systemctl", "restart", "readsb"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    handle = {"defaults": defaults, "original": original}

    for _ in range(15):
        if readsb_service_running():
            return handle
        time.sleep(1)

    print("Could not get a decoder to produce aircraft.json.")
    return handle


def stop_temp_decoder(handle):
    """Put the receiver config back the way we found it."""
    if not handle:
        return

    try:
        with open(handle["defaults"], "w") as f:
            f.write(handle["original"])
    except OSError as exc:
        print(f"Could not restore {handle['defaults']}: {exc}")
        return

    # tar1090's postinst leaves readsb stopped and disabled on purpose —
    # the launcher starts it on demand — so only reload a running unit.
    if subprocess.run(
        ["systemctl", "is-active", "readsb"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    ).returncode == 0:
        subprocess.call(["systemctl", "restart", "readsb"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def configure_meshtasticd_gpiochip():
    """Point meshtasticd's LoRa config at the RP1 gpiochip used on Pi 5 / CM5."""
    yaml_path = "/etc/meshtasticd/config.yaml"
    if not os.path.exists(yaml_path):
        return
    try:
        with open(yaml_path, "r") as f:
            content = f.read()
        if re.search(r"^[ \t]*gpiochip:", content, flags=re.MULTILINE):
            return
        content = re.sub(r"^([Ll]ora:.*)$", r"\1\n  gpiochip: 15", content, count=1, flags=re.MULTILINE)
        with open(yaml_path, "w") as f:
            f.write(content)
        print(f"Configured {yaml_path}: added gpiochip: 15 under Lora:")
    except Exception as e:
        print(f"Warning: failed to configure {yaml_path}: {e}")


# Packages that only the HackerGadgets apt source provides.
HACKERGADGETS_PACKAGES = ("hackergadgets-uconsole-aio-board", "meshtastic-mui", "sdrpp-brown",
                          "pygpsclient", "tar1090")


def hackergadgets_repo_available(run=subprocess.run):
    """Does apt know where to get the board package? False when the HackerGadgets source is not configured,
    as on Kali or plain Debian, so --add-apps can say so instead of failing every install."""
    try:
        r = run(["apt-cache", "policy", HACKERGADGETS_PACKAGES[0]],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except (OSError, subprocess.SubprocessError):
        return False
    out = r.stdout or ""
    return r.returncode == 0 and "Candidate:" in out and "Candidate: (none)" not in out


def hackergadgets_repo_missing_message(info=None):
    info = read_os_release() if info is None else info
    name = info.get("PRETTY_NAME") or info.get("ID") or "this system"
    lines = [f"The HackerGadgets apt source is not configured on {name}, so these packages are skipped:"]
    lines += [f"  - {pkg}" for pkg in HACKERGADGETS_PACKAGES]
    if not is_pi_os(info):
        lines.append("They are built for Raspberry Pi OS (bookworm/trixie) and may conflict with this distro's "
                     "kernel and firmware.")
    else:
        lines.append("Add the HackerGadgets apt source, then run: sudo aiov2_ctl --add-apps")
    return "\n".join(lines)


def is_pi_os(info=None):
    """Raspberry Pi OS (raspbian ID on 32-bit, debian ID plus the raspi.list source on 64-bit)."""
    info = read_os_release() if info is None else info
    if info.get("ID", "").lower() == "raspbian":
        return True
    if info.get("ID", "").lower() != "debian":
        return False
    return os.path.exists("/etc/apt/sources.list.d/raspi.list") or os.path.exists(
        "/etc/apt/sources.list.d/raspi.sources")


def add_apps():
    if os.geteuid() != 0:
        print("This command requires sudo.")
        print("Run: sudo aiov2_ctl --add-apps")
        return 1

    draw_header("Installing HackerGadgets AIO applications")

    refresh = ["apt-get", "-o", "APT::Update::Error-Mode=any", "update"]
    refresh_failed = _apt_call(refresh) != 0
    if refresh_failed:
        # A stale Meshtastic source can itself cause this update to fail.
        # Keep the existing package lists available for the board check and
        # repository repair below.
        print("Could not refresh the package lists; checking the existing lists.")

    if not hackergadgets_repo_available():
        print(hackergadgets_repo_missing_message())
        return 0

    sdr_original_state = measured_sdr_state()
    if sdr_original_state is None:
        print("Could not confirm the original SDR rail state. Installation stopped.")
        return 1

    # The board package drops in the Meshtastic APT source, so install it
    # first and correct the suite afterwards.
    failed = []
    try:
        if not sdr_original_state:
            print("Turning on SDR for installation...")
            if GpioController.set_feature("SDR", True):
                print("Could not switch on the SDR rail.")
                return 1
            time.sleep(2)
        failed = apt_install(["hackergadgets-uconsole-aio-board"], recommends=True)
        try:
            repo_changed = ensure_meshtastic_repo()
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f"Could not configure the Meshtastic repository: {exc}")
            return 1
        if (refresh_failed or repo_changed) and _apt_call(refresh):
            print("Could not refresh the Meshtastic package lists.")
            return 1
        failed += apt_install(["meshtastic-mui"])

        # Installed one at a time so a single broken package does not block
        # the rest of the set.
        failed += apt_install(["sdrpp-brown"])
        configure_meshtasticd_gpiochip()

        prepare_pygpsclient_profile()
        failed += apt_install(["pygpsclient"])
        finalize_pygpsclient()
        prepare_pygpsclient_profile(warn=True)

        decoder = ensure_adsb_decoder()
        try:
            failed += apt_install(["tar1090"])
        finally:
            stop_temp_decoder(decoder)
    finally:
        if not sdr_original_state:
            print("Restoring SDR original status...")
            if GpioController.set_feature("SDR", False):
                print("Could not restore the SDR rail.")
                failed.append("SDR rail restoration")

    # tar1090 starts readsb on demand, so keep it out of OS autostart. Meshtastic
    # autostart is handled below by the mesh_on_boot setting.
    subprocess.call(["systemctl", "disable", "readsb.service"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    if failed:
        print("\nInstallation finished with errors.")
        print("These packages could not be installed:")
        for pkg in failed:
            print(f"  - {pkg}")
        print("\nRe-run after checking the apt output above.\n")
    else:
        print("\nInstallation complete.\n")

    print(POST_INSTALL_TIPS)
    report_and_disable_mesh_autostart_if_default("Meshtastic boot config status:")

    if sys.stdin.isatty():
        print("\n" + "=" * 50)
        print("A reboot is recommended so the new drivers and services load correctly.")
        print("=" * 50 + "\n")
        while True:
            resp = input("Would you like to reboot now? [Y/n] ").strip().lower()
            if resp in ("y", "yes", ""):
                print("Rebooting system...")
                subprocess.call(["reboot"])
                break
            if resp in ("n", "no"):
                print("Please remember to reboot later.")
                break

    return 1 if failed else 0


def remove_apps():
    if os.geteuid() != 0:
        print("This command requires sudo.")
        print("Run: sudo aiov2_ctl --remove-apps")
        return 1

    if not sync_firmware_gpio_config(remove=True):
        return 1

    draw_header("Removing HackerGadgets AIO applications")

    print("Stopping related services before removal...")
    subprocess.call(["systemctl", "disable", "--now", "readsb.service", "meshtasticd.service"])
    subprocess.call([
        "apt-get", "remove",
        "meshtastic-mui",
        "sdrpp-brown",
        "tar1090",
        "pygpsclient",
        "-y"
    ], env=apt_quiet_env(), stdin=subprocess.DEVNULL)

    subprocess.call([
        "apt-get", "remove",
        "hackergadgets-uconsole-aio-board",
        "-y"
    ], env=apt_quiet_env(), stdin=subprocess.DEVNULL)

    # No -y here: autoremove can pick up packages unrelated to this tool,
    # so let apt show the list and ask. Skipped when not interactive.
    if sys.stdin.isatty():
        print("\nRunning apt autoremove. Check the list before agreeing.")
        subprocess.call(["apt-get", "autoremove"])
    else:
        print("\nSkipping apt autoremove (not interactive). Run it yourself if wanted.")

    print("=== Starting readsb Cleanup Process ===")
    print("Removing binary programs, logs, and configuration directories...")
    for path in [
        "/lib/systemd/system/readsb.service",
        "/usr/bin/readsb",
        "/etc/default/readsb",
        "/usr/share/readsb",
        "/var/log/readsb",
        "/run/readsb",
        "/usr/local/bin/readsb-gain",
        "/usr/local/bin/readsb-set-location"
    ]:
        if os.path.exists(path) or os.path.islink(path):
            try:
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
            except Exception as e:
                print(f"Warning: Failed to remove {path}: {e}")

    subprocess.call(["systemctl", "daemon-reload"])

    uninstall_script = "/usr/local/share/tar1090/uninstall.sh"
    if os.path.isfile(uninstall_script):
        print("Found tar1090 web interface. Running map uninstaller...")
        subprocess.call(["/bin/bash", uninstall_script])
    else:
        print("tar1090 web interface not detected or already removed.")

    print("=== Cleanup complete! readsb components have been removed. ===")

    yaml_path = "/etc/meshtasticd/config.yaml"
    if os.path.exists(yaml_path):
        try:
            os.remove(yaml_path)
            print(f"Removed {yaml_path}")
        except Exception as e:
            print(f"Warning: Failed to remove {yaml_path}: {e}")

    print("\nApplications removed.")
    return 0



def fix_sdr():
    if os.geteuid() != 0:
        print("This command requires sudo.")
        print("Run: sudo aiov2_ctl --fix-sdr")
        return 1

    draw_header("Repairing RTL-SDR access")

    if ensure_rtlsdr_ready():
        print("\nRTL-SDR is available to librtlsdr.")
        out = GpioController.run(["lsusb"]) or ""
        for line in out.split("\n"):
            if "0bda:2832" in line or "0bda:2838" in line:
                print(f"  {line.strip()}")
        print("\nOnly one app can use the SDR at a time.")
        return 0

    print("\nRTL-SDR is still unavailable.")
    print("Check that the SDR rail is on (aiov2_ctl SDR on) and the module is seated.")
    return 1


def read_sysfs(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def rtlsdr_sysfs():
    """sysfs directory of the on-board RTL2832U, or None."""
    base = "/sys/bus/usb/devices"
    try:
        names = os.listdir(base)
    except OSError:
        return None

    for name in names:
        dev = os.path.join(base, name)
        if (read_sysfs(os.path.join(dev, "idVendor")) == "0bda"
                and read_sysfs(os.path.join(dev, "idProduct")) in ("2832", "2838")):
            return dev
    return None


def rtlsdr_high_speed():
    """A wedged tuner re-enumerates at full speed (12M) or not at all."""
    dev = rtlsdr_sysfs()
    return dev is not None and read_sysfs(os.path.join(dev, "speed")) == "480"


def rtlsdr_in_use():
    """True if another program (SDR++, gqrx, …) holds the tuner open."""
    dev = rtlsdr_sysfs()
    if not dev:
        return False

    try:
        node = "/dev/bus/usb/%03d/%03d" % (
            int(read_sysfs(os.path.join(dev, "busnum"))),
            int(read_sysfs(os.path.join(dev, "devnum"))),
        )
        return subprocess.call(["fuser", "-s", node], timeout=5,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL) != 1
    except (TypeError, ValueError, OSError, subprocess.TimeoutExpired):
        # An unreadable USB identity or missing fuser cannot prove it is free.
        return True


def readsb_uses_rtlsdr(args):
    """Readsb's default receiver is RTL-SDR; respect an explicit alternative."""
    if "--net-only" in args:
        return False
    for index, arg in enumerate(args):
        if arg == "--device-type":
            if index + 1 == len(args) or args[index + 1] != "rtlsdr":
                return False
        elif arg.startswith("--device-type=") and arg != "--device-type=rtlsdr":
            return False
    return True


def readsb_stalled(grace=150, stale=90):
    """
    readsb is up but the tuner has stopped delivering samples. readsb exits
    when it loses the device, but a wedged tuner can also leave it running
    with nothing coming in, or with no tuner at all: librtlsdr then falls
    back to direct sampling, which keeps samples flowing but decodes nothing.
    """
    if not readsb_service_running():
        return False

    pid = GpioController.run(["systemctl", "show", "readsb", "-p", "MainPID", "--value"])
    uptime = GpioController.run(["ps", "-o", "etimes=", "-p", pid or "0"])
    if not pid or not pid.isdecimal() or int(pid) <= 0:
        return False
    if not uptime or not uptime.isdecimal() or int(uptime) < grace:
        return False
    # A network-only decoder intentionally produces no local samples.
    args = read_sysfs(f"/proc/{pid}/cmdline")
    if not args or not readsb_uses_rtlsdr(args.split("\0")):
        return False

    log = GpioController.run(["journalctl", "-b", "-u", "readsb", f"_PID={pid}",
                              "-o", "cat", "-q", "--no-pager"])
    if log and "No supported tuner found" in log:
        return True

    try:
        with open("/run/readsb/stats.json") as f:
            stats = json.load(f)
        return (time.time() - stats["now"] >= stale
                or stats["last1min"]["local"]["samples_processed"] == 0)
    except (OSError, ValueError, KeyError, TypeError):
        return True


def measured_sdr_state():
    """Never power cycle on the strength of an undriven pin default."""
    state, source = GpioController.get_pin_state(GPIO_MAP["SDR"])
    return state if source in ("pinctrl", "gpiod") else None


def sdr_recovery(stage):
    """
    Hooks behind SDR_RECOVERY_DROPIN and the SDR watchdog timer. Always
    succeeds: a failing hook would only stack a unit failure on top of
    readsb's own Restart= loop.
    """
    # Leave a rail that was switched off on purpose alone.
    if not measured_sdr_state():
        if stage == "prestart":
            print("SDR rail is off; turn it on with: aiov2_ctl SDR on")
        return 0

    if stage in ("prestart", "poststop"):
        # systemd supplies the readsb EnvironmentFile to its drop-in hooks.
        try:
            args = shlex.split(" ".join(os.environ.get(name, "") for name in
                                       ("RECEIVER_OPTIONS", "DECODER_OPTIONS", "NET_OPTIONS", "JSON_OPTIONS")))
        except ValueError:
            return 0
        if not readsb_uses_rtlsdr(args):
            return 0

    if stage == "prestart":
        if not wait_for_rtlsdr(20, rtlsdr_high_speed):
            print("RTL-SDR has not enumerated at high speed.")

    elif stage == "poststop":
        # Set by systemd; "success" covers a plain `systemctl stop`.
        if os.environ.get("SERVICE_RESULT", "success") == "success":
            return 0
        if rtlsdr_in_use():
            print("RTL-SDR is held by another program; not power cycling.")
            return 0
        if not cycle_sdr_rail():
            print("RTL-SDR did not come back after the power cycle.")

    elif stage == "check":
        if not readsb_stalled():
            return 0
        print("readsb is running without a working tuner; recovering it…")
        if subprocess.call(["systemctl", "stop", "readsb"]) != 0:
            print("Could not stop readsb; leaving the SDR rail alone.")
            return 0
        if not measured_sdr_state():
            return 0
        if rtlsdr_in_use():
            print("RTL-SDR is held by another program; not power cycling.")
            return 0
        if not cycle_sdr_rail():
            print("RTL-SDR did not come back after the power cycle.")
        if measured_sdr_state():
            subprocess.call(["systemctl", "start", "readsb"])

    return 0


def sdr_biastee(state):
    """Power the SDR antenna input (bias tee) whenever readsb runs."""
    enabled = os.path.exists(SDR_BIASTEE_DROPIN_PATH)
    if state == "status":
        print(f"SDR bias tee for readsb: {'ON' if enabled else 'OFF'}")
        return 0

    if os.geteuid() != 0:
        rerun_with_sudo(["--sdr-biastee", state])

    if state == "on" and not os.path.exists(RTL_BIAST):
        print(f"{RTL_BIAST} not found. Install it with: sudo apt install rtl-sdr")
        return 1

    readsb_active = subprocess.call(["systemctl", "is-active", "--quiet", "readsb"]) == 0

    if state == "on":
        os.makedirs(os.path.dirname(SDR_BIASTEE_DROPIN_PATH), exist_ok=True)
        with open(SDR_BIASTEE_DROPIN_PATH, "w") as f:
            f.write(SDR_BIASTEE_DROPIN)
        os.chmod(SDR_BIASTEE_DROPIN_PATH, 0o644)
    elif enabled:
        os.remove(SDR_BIASTEE_DROPIN_PATH)

    subprocess.call(["systemctl", "daemon-reload"])

    def biast_off():
        if os.path.exists(RTL_BIAST):
            subprocess.call([RTL_BIAST, "-d", "0", "-b", "0"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # The bias tee outlives the process that set it, so switching it off
    # needs the tuner free for a moment.
    if readsb_active and state == "on":
        subprocess.call(["systemctl", "restart", "readsb"])
    elif readsb_active:
        subprocess.call(["systemctl", "stop", "readsb"])
        biast_off()
        subprocess.call(["systemctl", "start", "readsb"])
    elif state == "off" and rtlsdr_present() and not rtlsdr_in_use():
        biast_off()

    print(f"SDR bias tee for readsb set to {state.upper()}")
    if state == "on" and not readsb_active:
        print("It switches on the next time readsb starts.")
    return 0


def wifi_monitor(state):
    """
    Reserve the USB WiFi for monitor mode, so airmon-ng no longer needs
    "check kill" and the onboard WiFi stays connected.
    """
    enabled = os.path.exists(WIFI_MONITOR_CONF_PATH)
    if state == "status":
        print(f"USB WiFi reserved for monitor mode: {'ON' if enabled else 'OFF'}")
        return 0

    if os.geteuid() != 0:
        rerun_with_sudo(["--wifi-monitor", state])

    if state == "on":
        os.makedirs(os.path.dirname(WIFI_MONITOR_CONF_PATH), exist_ok=True)
        with open(WIFI_MONITOR_CONF_PATH, "w") as f:
            f.write(WIFI_MONITOR_CONF)
        os.chmod(WIFI_MONITOR_CONF_PATH, 0o644)
    elif enabled:
        os.remove(WIFI_MONITOR_CONF_PATH)

    # A configuration reload applies unmanaged-devices without touching
    # active connections; a restart would drop the onboard WiFi.
    if shutil.which("nmcli"):
        subprocess.call(["nmcli", "general", "reload", "conf"])
    else:
        print("NetworkManager not found; the setting applies once it runs.")

    print(f"USB WiFi reserved for monitor mode: {state.upper()}")
    if state == "on":
        print("Start monitor mode with: sudo airmon-ng start wlan1")
        print("Skip 'airmon-ng check kill'; it takes the onboard WiFi down too.")
    return 0


def sync_rtc():
    if os.geteuid() != 0:
        print("RTC sync requires sudo.")
        print("Run: sudo aiov2_ctl --sync-rtc")
        return 1

    if not shutil.which("hwclock"):
        print("hwclock not found. RTC sync skipped.")
        return 1

    print("Syncing system time to RTC…")
    rc = subprocess.call(["hwclock", "-w"])
    if rc != 0:
        print(f"hwclock failed (exit code {rc}). RTC was not updated.")
        return 1
    print("RTC updated and synced.")
    return 0


# ==============================
# Boot device / EEPROM boot order
# ==============================
# BOOT_ORDER nibbles are processed right-to-left on the CM5 bootloader:
#   1 = SD/eMMC, 6 = NVMe, f = restart (loop).
SD_FIRST_BOOT_ORDER = "0xf61"     # SD/eMMC -> NVMe -> repeat
NVME_FIRST_BOOT_ORDER = "0xf16"   # NVMe -> SD/eMMC -> repeat


def have_rpi_eeprom_config():
    return shutil.which("rpi-eeprom-config") is not None


RPI_EEPROM_UNAVAILABLE = "rpi-eeprom is not available on this distro (it is packaged for Raspberry Pi OS only)."


def rpi_eeprom_available(info=None, which=None):
    """rpi-eeprom-config is installed, or this is Pi OS where apt can install it. False on Kali and plain Debian,
    where suggesting `apt install rpi-eeprom` would only fail."""
    return (which or shutil.which)("rpi-eeprom-config") is not None or is_pi_os(info)


def rpi_eeprom_hint(command, info=None, which=None):
    """`command` where rpi-eeprom can be had, else say it is not available here."""
    return command if rpi_eeprom_available(info, which) else RPI_EEPROM_UNAVAILABLE


def parse_eeprom_boot_order(config):
    """Locate a single global BOOT_ORDER in recognised EEPROM config text."""
    section = "all"
    found = None
    for index, line in enumerate(config.splitlines()):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if re.fullmatch(r"\[[A-Za-z0-9_]+\]", line):
            section = line[1:-1].lower()
            continue
        match = re.fullmatch(r"([A-Z][A-Z0-9_]*)\s*=\s*(.*)", line)
        if not match:
            return None
        if match[1] == "BOOT_ORDER":
            if found is not None or section != "all" or not re.fullmatch(r"0[xX][0-9a-fA-F]{1,8}", match[2]):
                return None
            found = (index, match[2].lower())
    return found


def get_boot_order():
    if not have_rpi_eeprom_config():
        return None
    try:
        out = subprocess.check_output(
            ["rpi-eeprom-config"], stderr=subprocess.DEVNULL, text=True, timeout=15,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    parsed = parse_eeprom_boot_order(out)
    return parsed[1] if parsed else None


def set_boot_order(order):
    if not have_rpi_eeprom_config():
        print("Missing rpi-eeprom-config.")
        print(rpi_eeprom_hint("Try: sudo apt install rpi-eeprom"))
        return 1
    if order not in (SD_FIRST_BOOT_ORDER, NVME_FIRST_BOOT_ORDER):
        print("Unsupported boot order.")
        return 1
    try:
        current = subprocess.check_output(
            ["rpi-eeprom-config"], text=True, timeout=15,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        print(f"Failed to read EEPROM config: {exc}")
        return 1

    parsed = parse_eeprom_boot_order(current)
    if parsed is None:
        print("Unrecognised or ambiguous EEPROM config; leaving it unchanged.")
        return 1
    index, previous = parsed
    if previous == order:
        return 0
    lines = current.splitlines(keepends=True)
    lines[index] = f"BOOT_ORDER={order}\n" if lines[index].endswith("\n") else f"BOOT_ORDER={order}"

    try:
        with tempfile.NamedTemporaryFile("w") as config:
            config.write("".join(lines))
            config.flush()
            subprocess.check_call(["rpi-eeprom-config", "--apply", config.name], timeout=120)
    except (subprocess.SubprocessError, OSError) as exc:
        print(f"Failed to apply EEPROM config: {exc}")
        return 1
    return 0


def current_root_device():
    try:
        return subprocess.check_output(
            ["findmnt", "-n", "-o", "SOURCE", "/"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:
        return "unknown"


def current_boot_device_guess(rootdev=None):
    if rootdev is None:
        rootdev = current_root_device()

    if rootdev.startswith("/dev/nvme"):
        return "nvme"
    if rootdev.startswith("/dev/mmcblk") or rootdev.startswith("/dev/sd"):
        return "sd"

    return "unknown"


def boot_device_mode_from_order(order):
    if order == SD_FIRST_BOOT_ORDER:
        return "SD/eMMC first, NVMe fallback"
    if order == NVME_FIRST_BOOT_ORDER:
        return "NVMe first, SD/eMMC fallback"
    if not order:
        return "unknown"
    return "custom/unknown"


def print_boot_device_status():
    order = get_boot_order()
    rootdev = current_root_device()
    guess = current_boot_device_guess(rootdev)

    print("Boot device status")
    print("====================")
    print(f"Current root device : {rootdev}")
    print(f"Likely booted from  : {guess}")
    print(f"BOOT_ORDER          : {order or 'unknown'}")
    print(f"Mode                : {boot_device_mode_from_order(order)}")
    print()
    print("Known modes:")
    print(f"  sd   : {SD_FIRST_BOOT_ORDER}   SD/eMMC -> NVMe -> repeat")
    print(f"  nvme : {NVME_FIRST_BOOT_ORDER}  NVMe -> SD/eMMC -> repeat")


def maybe_prompt_reboot():
    if not sys.stdin.isatty():
        print("Reboot required for boot order change to take effect.")
        return

    print()
    ans = input("Reboot now? [y/N] ").strip().lower()
    if ans in ("y", "yes"):
        subprocess.call(["systemctl", "reboot"])
    else:
        print("Not rebooting. Change takes effect after next reboot.")


def boot_device_command(mode):
    mode = (mode or "status").lower()

    if mode == "status":
        print_boot_device_status()
        return 0

    # Read once up front; reused for the toggle decision and the no-op check.
    # May be None if reading the EEPROM isn't permitted unprivileged.
    current = get_boot_order()

    if mode in ("sd", "sdcard", "scard"):
        target = SD_FIRST_BOOT_ORDER
        label = "SD/eMMC first, NVMe fallback"
    elif mode == "nvme":
        target = NVME_FIRST_BOOT_ORDER
        label = "NVMe first, SD/eMMC fallback"
    elif mode == "toggle":
        if os.geteuid() != 0:
            rerun_with_sudo(["--boot-device", mode])
        if current not in (SD_FIRST_BOOT_ORDER, NVME_FIRST_BOOT_ORDER):
            print("Cannot toggle an unknown or custom boot order; select sd or nvme explicitly.")
            return 1
        if current == NVME_FIRST_BOOT_ORDER:
            target = SD_FIRST_BOOT_ORDER
            label = "SD/eMMC first, NVMe fallback"
        else:
            target = NVME_FIRST_BOOT_ORDER
            label = "NVMe first, SD/eMMC fallback"
    else:
        print("Usage: sudo aiov2_ctl --boot-device <status|sd|nvme|toggle>")
        return 2

    # Short-circuit a no-op before prompting for sudo. If the read above was
    # unprivileged-blocked (current is None) we fall through and escalate.
    if current is not None and current == target:
        print(f"Already set: {label}. No change.")
        return 0

    # Re-execs and re-enters this function as root, where `current` is read
    # authoritatively and the no-op check above catches an already-set order.
    if os.geteuid() != 0:
        rerun_with_sudo(["--boot-device", mode])

    print(f"Setting boot mode: {label}")
    rc = set_boot_order(target)
    if rc != 0:
        return rc

    print()
    print_boot_device_status()
    maybe_prompt_reboot()
    return 0


# ---- one backend, three ways in -----------------------------------------------------------------------------------
# The tray, the command line and the ops app all switch the same rails. Whichever one does it leaves a mark (a small
# file in the user's runtime folder) so the others can show the change at once instead of at their next refresh.
# The tray also opens the ops app and the ops console, through the same shortcuts the start menu uses.

OPS_STARTUP_FILE = "uconsole-ops-fullscreen.desktop"   # written by the app (ops_gui/startup.py), in ~/.config/autostart
OPS_SHORTCUTS = (("gui", "uconsole-ops-gui.desktop", "Open uConsole Ops"),
                 ("console", "uconsole-ops-console.desktop", "Open Ops Console"))
OPS_GUI_PROCESS = "python3 -m ops_gui"
OPS_GUI_WINDOW = "uConsole AIO"


def rails_stamp_path(environ=None, uid=None):
    """The file touched whenever a rail is switched. Under sudo it is still the calling user's file, since that
    user's tray and app are the ones watching it."""
    env = os.environ if environ is None else environ
    if uid is None:
        sudo_uid = env.get("SUDO_UID", "")
        uid = int(sudo_uid) if sudo_uid.isdigit() else os.getuid()
    base = f"/run/user/{uid}"
    return os.path.join(base, "aiov2_ctl.rails") if os.path.isdir(base) else f"/tmp/aiov2_ctl-{uid}.rails"


def shared_owner_uid(environ=None, euid=None):
    """Whose files the mark and the kept status are: the user who ran sudo, otherwise whoever is running this."""
    env = os.environ if environ is None else environ
    euid = os.geteuid() if euid is None else euid
    sudo_uid = env.get("SUDO_UID", "")
    return int(sudo_uid) if euid == 0 and sudo_uid.isdigit() else euid


def folder_is_private(st, uid):
    """True for a real folder that belongs to `uid` and that nobody else can write into. Only there is it safe
    for root to leave a file for that user: anywhere else someone could have put a trap in the way."""
    return stat.S_ISDIR(st.st_mode) and st.st_uid == uid and not stat.S_IMODE(st.st_mode) & 0o022


def write_private_file(path, text, uid=None):
    """Write `text` to `path` whole, for the user `uid`, without ever trusting a name in that folder.

    This may run as root (sudo) writing into the calling user's folder. The old way wrote to a name that could be
    guessed and then changed its owner by name, so a link planted under that name made root empty, and hand over,
    some other file. Now: the folder is opened once and must be a real folder owned by that user and writable by
    nobody else; the temporary file gets a random name and is only ever created new (never opened through a
    link); its owner is changed through the open file, not its name; and it is moved over the real name inside
    that same opened folder. Anything going wrong removes the temporary file. Raises OSError when refused."""
    uid = shared_owner_uid() if uid is None else uid
    folder, name = os.path.split(path)
    if not name:
        raise OSError("no file name")
    dfd = os.open(folder or ".", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not folder_is_private(os.fstat(dfd), uid):
            raise OSError(f"{folder} is not a private folder of user {uid}")
        tmp = f".{name}.{os.urandom(8).hex()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
        try:
            try:
                if os.geteuid() == 0 and uid != 0:
                    os.fchown(fd, uid, -1)
                os.write(fd, text.encode())
            finally:
                os.close(fd)
            os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass
            raise
    finally:
        os.close(dfd)


def read_private_file(path, uid=None, limit=1 << 20):
    """The text of `path`, only if it is an ordinary file (not a link, not a pipe) that belongs to `uid` or to
    root and that nobody else can write. Raises OSError otherwise."""
    uid = shared_owner_uid() if uid is None else uid
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid not in (uid, 0) or stat.S_IMODE(st.st_mode) & 0o022:
            raise OSError(f"{path} is not a private file of user {uid}")
        return os.read(fd, limit).decode("utf-8", "replace")
    finally:
        os.close(fd)


def mark_rails_changed(path=None, uid=None, now=None):
    """Leave the mark. Written beside and moved into place, so a watcher never sees half a file and a mark left
    by root can be replaced by the user. Never raises: failing to tell the others must not stop a rail switching."""
    try:
        path = path or rails_stamp_path(uid=uid)
        write_private_file(path, f"{time.time() if now is None else now:.3f}\n")
        return True
    except (OSError, ValueError):
        return False


STATUS_SHARE_SECONDS = 2.0          # how long one reading of the hardware serves everyone who asks
MENU_OPEN_LIMIT = 60.0              # a tray menu "open" for longer than this is taken to have closed unseen


def status_cache_path(environ=None, uid=None):
    """Where the last full status reading is kept, beside the rails mark."""
    return rails_stamp_path(environ, uid)[:-len(".rails")] + ".status.json"


def status_cache_fresh(written, now, mark_time, max_age):
    """True when a reading taken at `written` can still be used at `now`: it is no older than `max_age`, it is
    not from the future, and no rail has been switched since it was taken (`mark_time` is when the rails mark
    last changed, or None when there is no mark)."""
    if written is None or max_age <= 0:
        return False
    if not 0 <= now - written <= max_age:
        return False
    return mark_time is None or mark_time <= written


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def read_shared_status(max_age=STATUS_SHARE_SECONDS, now=None, path=None, mark=None):
    """The last full status reading, if someone took one recently enough; otherwise None."""
    path = path or status_cache_path()
    try:
        kept = json.loads(read_private_file(path))     # never a link, never someone else's file
        written, status = kept.get("written"), kept.get("status")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(status, dict) or "rails" not in status or not isinstance(written, (int, float)):
        return None
    now = time.time() if now is None else now
    mark_time = _mtime(mark or rails_stamp_path())
    return status if status_cache_fresh(written, now, mark_time, max_age) else None


def write_shared_status(status, now=None, path=None):
    """Keep a reading for the others. Private to the user, moved into place whole. Never raises."""
    try:
        path = path or status_cache_path()
        write_private_file(path, json.dumps({"written": time.time() if now is None else now, "status": status}))
        return True
    except (OSError, TypeError, ValueError):
        return False


def shared_status(max_age=STATUS_SHARE_SECONDS, build=None, now=None, path=None, mark=None):
    """The status of the board, for the tray, the command line and the ops app alike. If one of them read the
    hardware within `max_age` seconds and no rail has been switched since, that reading is handed out again;
    otherwise the hardware is read once (status_data) and the reading kept for the others. max_age 0 always
    reads the hardware."""
    kept = read_shared_status(max_age, now, path, mark) if max_age > 0 else None
    if kept is not None:
        return kept
    stamp = time.time() if now is None else now      # taken before reading: a switch during the read outdates it
    mark = mark or rails_stamp_path()
    before = _mtime(mark)
    status = (build or status_data)()
    # A rail switched while the board was being read: this reading may show it either way. The one who asked
    # still gets it, but it is not kept for the others, so the next one to ask reads the board again.
    if _mtime(mark) == before:
        write_shared_status(status, stamp, path)
    return status


def menu_counts_as_open(active, opened_at, now, limit=MENU_OPEN_LIMIT):
    """Whether the tray menu should still be treated as open. Some desktops never tell the tray its menu closed,
    which left the tray reading the hardware every second for hours; an "open" menu is believed for a minute."""
    return bool(active) and opened_at is not None and 0 <= now - opened_at <= limit


def status_max_age(args):
    """The --max-age SECONDS given with --status, or 0 (always read the hardware) when absent or not a number."""
    if "--max-age" in args:
        at = args.index("--max-age")
        try:
            return max(0.0, float(args[at + 1]))
        except (IndexError, ValueError):
            return 0.0
    return 0.0


def ops_shortcut_dir(environ=None):
    env = os.environ if environ is None else environ
    base = env.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "applications")


def ops_shortcuts(directory=None):
    """[(kind, path, label)] for the ops app and ops console shortcuts that are installed. The ops app writes them
    (python3 -m ops_gui --install-launchers); with none there the tray offers nothing it cannot open."""
    d = directory or ops_shortcut_dir()
    return [(kind, os.path.join(d, name), label) for kind, name, label in OPS_SHORTCUTS
            if os.path.isfile(os.path.join(d, name))]


def ops_launch_env(environ=None):
    """The environment a shortcut is started with: the tray's own, minus the Qt platform it was forced onto, so
    the app starts exactly as it does from the start menu."""
    env = dict(os.environ if environ is None else environ)
    env.pop("QT_QPA_PLATFORM", None)
    return env


def ops_gui_running(runner=subprocess.run):
    try:
        return runner(["pgrep", "-f", OPS_GUI_PROCESS], capture_output=True, text=True, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def ops_open(kind, path, runner=subprocess.run, popen=subprocess.Popen):
    """Open a shortcut. Returns 'opened', 'already' (the app is running: it is brought forward if the desktop
    allows, never started twice) or 'failed'."""
    if kind == "gui" and ops_gui_running(runner):
        try:
            runner(["wmctrl", "-a", OPS_GUI_WINDOW], capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
        return "already"
    try:
        popen(["gio", "launch", path], env=ops_launch_env(), start_new_session=True,
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return "opened"
    except OSError:
        return "failed"


def parse_pinctrl_level(out: str):
    """
    Extract pin level from `pinctrl get <pin>` output.
    Returns: "hi", "lo", "--", or None.
    """
    if not out:
        return None

    if re.search(r"\bhi\b", out):
        return "hi"
    if re.search(r"\blo\b", out):
        return "lo"
    if re.search(r"(?<!\S)--(?!\S)", out):
        return "--"

    return None


# ==============================
# How often the tray asks systemd about a service
# ==============================
# The tray used to ask "is readsb running?" on every one second tick. Each
# ask is a new process (and, when the answer was no, a sudo line in the
# journal), all to redraw a status line that changes a few times a day.
# Ten seconds is plenty for a status line.
SERVICE_CHECK_INTERVAL_S = 10


def service_check_due(rail_on, visible, last_asked, now, forced=False,
                      interval=SERVICE_CHECK_INTERVAL_S):
    """
    Should the tray ask systemd about a service now?

    rail_on     the power rail the service needs is on
    visible     the menu or window that shows the answer is open
    last_asked  when we last asked (same clock as now), None if never
    forced      the user just opened the menu or pressed start/stop, so
                the answer must be fresh

    A service whose rail is off cannot be running usefully, and nobody
    can see the answer while the menu is shut, so then we do not ask at
    all. Otherwise we ask at most once per interval.
    """
    if forced:
        return True
    if not rail_on and not visible:
        return False
    if last_asked is None:
        return True
    if now < last_asked:
        # The clock went backwards. Ask rather than wait an unknown time.
        return True
    return now - last_asked >= interval


# ==============================
# GPIO Helpers
# ==============================
GPIOD_CHIP = "gpiochip0"
GPIO_TOOL_HINT = ("Neither pinctrl nor gpioset was found, so the power rails cannot be switched. "
                  "Install raspi-utils (Raspberry Pi OS) or gpiod (Debian, Kali).")


class GpioController:
    @staticmethod
    def run(cmd):
        try:
            return subprocess.run(cmd, text=True, stdout=subprocess.PIPE, check=True, timeout=10).stdout.strip()
        except Exception:
            return None

    @staticmethod
    def _service_active(name):
        # Any user may ask systemd whether a unit is active, and "no" is
        # an ordinary answer, not a failure. This used to ask again under
        # sudo whenever the answer was no, which gave the same answer and
        # wrote a sudo line to the journal each time.
        cmd = ["systemctl", "is-active", name]
        return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0

    @staticmethod
    def _service_enabled(name):
        # Any user may ask this, so it is asked once and plainly. It used to be asked again under sudo when the
        # answer was no, which only repeated the answer and wrote a line in the journal each time.
        cmd = ["systemctl", "is-enabled", name]
        return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0

    @staticmethod
    def _service_installed(name):
        cmd = ["systemctl", "show", "-p", "LoadState", name]
        try:
            output = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    check=True, timeout=10).stdout.strip()
            return output != "LoadState=not-found"
        except Exception:
            return False

    @staticmethod
    def _run_service(action, service_name="meshtasticd"):
        lead = [] if os.geteuid() == 0 else ["sudo", "-n"]
        actions = action if isinstance(action, (list, tuple)) else [action]
        try:
            if action == "start":
                subprocess.run([*lead, "systemctl", "reset-failed", service_name],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            return subprocess.run([*lead, "systemctl", *actions, service_name],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30).returncode
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"Could not control {service_name}: {exc}", file=sys.stderr)
            return 1

    @staticmethod
    def gpio_backend(which=None):
        """'pinctrl' (Pi OS raspi-utils), 'gpiod' (libgpiod gpioset/gpioget, e.g. on Kali) or None."""
        which = which or shutil.which
        if which("pinctrl"):
            return "pinctrl"
        if which("gpioset"):
            return "gpiod"
        return None

    @staticmethod
    def gpiod_major(run=None):
        """libgpiod's CLI major version: 2 changed the syntax (-c chip, --as-is), 1 otherwise."""
        out = (run or GpioController.run)(["gpioset", "--version"]) or ""
        m = re.search(r"v?(\d+)\.\d+", out)
        return int(m.group(1)) if m else 1

    @staticmethod
    def gpioset_argv(pin, state, major):
        value = "1" if state else "0"
        if major >= 2:
            # -t0: set the line and exit, leaving it driven, instead of holding it until killed.
            return ["gpioset", "-t0", "-c", GPIOD_CHIP, f"{pin}={value}"]
        return ["gpioset", GPIOD_CHIP, f"{pin}={value}"]

    @staticmethod
    def set_gpio(pin, state):
        try:
            check_active_board(_read_board_config())
        except (ValueError, OSError, RecursionError) as exc:
            print(f"Cannot verify board profile: {exc}", file=sys.stderr)
            return 1
        backend = GpioController.gpio_backend()
        if backend == "gpiod":
            argv = GpioController.gpioset_argv(pin, state, GpioController.gpiod_major())
        else:
            if backend is None:
                print(GPIO_TOOL_HINT, file=sys.stderr)
            argv = ["pinctrl", "set", str(pin), "op", "dh" if state else "dl"]
        status = subprocess.call(argv)
        mark_rails_changed()                     # the tray and the ops app show the change at once
        return status

    @staticmethod
    def set_feature(feature, state):
        pin = GPIO_MAP.get(feature)
        if pin is None:
            return 1
        status = GpioController.set_gpio(pin, state)
        if status == 0 and feature == "LORA":
            GpioController.sync_lora_service(state)
        return status

    @staticmethod
    def sync_lora_service(state):
        if state:
            # Allow device enumeration after power-on
            time.sleep(0.5)
            GpioController._run_service("start", "meshtasticd.service")
        else:
            GpioController._run_service("stop", "meshtasticd.service")
            disable_mesh_autostart_if_default(announce=False)

    @staticmethod
    def get_gpio(pin):
        state, _ = GpioController.get_pin_state(pin)
        return state

    @staticmethod
    def get_pin_state(pin):
        if GpioController.gpio_backend() == "gpiod":
            # Only libgpiod 2 can read a line without reconfiguring it (--as-is); v1's gpioget would turn
            # a driven rail into an input, so its state is left unknown.
            if GpioController.gpiod_major() < 2:
                return False, "unknown"
            out = GpioController.run(["gpioget", "--as-is", "-c", GPIOD_CHIP, str(pin)]) or ""
            if "=active" in out or out.strip().endswith("1"):
                return True, "gpiod"
            if "=inactive" in out or out.strip().endswith("0"):
                return False, "gpiod"
            return False, "unknown"
        out = GpioController.run(["pinctrl", "get", str(pin)])
        level = parse_pinctrl_level(out)

        # Truth-first
        if level == "hi":
            return True, "pinctrl"
        if level == "lo":
            return False, "pinctrl"

        # Only not-driven pins use explicit per-pin boot defaults
        if level == "--":
            return bool(BOOT_DEFAULTS.get(pin, False)), "boot_default"

        # Unparseable / command-failure path
        return False, "unknown"

# ==============================
# Telemetry
# ==============================
class Telemetry:
    @staticmethod
    def _read_int(path):
        try:
            with open(path) as f:
                return int(f.read().strip())
        except Exception:
            return None

    @staticmethod
    def ac_online():
        return charger_state()[0]

    @staticmethod
    def battery_status():
        try:
            with open(
                f"{battery_path()}/status"
            ) as f:
                return f.read().strip()
        except Exception:
            return None

    @staticmethod
    def battery_capacity():
        return Telemetry._read_int(
            f"{battery_path()}/capacity"
        )

    # Single cell voltage range. The AXP223 gauge on the revised board sometimes
    # returns 1.3 to 1.7 V with 0 A for a moment, so a lone reading is not
    # trusted. Take a few and ignore the ones that cannot be a real cell.
    BATTERY_MIN_V = 2.5
    BATTERY_MAX_V = 4.5
    GAUGE_SAMPLES = 8
    GAUGE_DELAY = 0.05
    GAUGE_SPREAD_V = 0.15
    last_discarded = (0, 0)   # (ignored, taken) from the latest battery_v_i_w()

    @staticmethod
    def battery_v_i_w():
        base = battery_path()
        good = []
        taken = 0
        for n in range(Telemetry.GAUGE_SAMPLES):
            if n:
                time.sleep(Telemetry.GAUGE_DELAY)
            v = Telemetry._read_int(f"{base}/voltage_now")
            i = Telemetry._read_int(f"{base}/current_now")
            if v is None or i is None:
                continue
            taken += 1
            v, i = v / 1e6, i / 1e6
            if Telemetry.BATTERY_MIN_V <= v <= Telemetry.BATTERY_MAX_V:
                good.append((v, i))

        # The glitch only ever reads low, and on the board it ramps through
        # everything between about 1.3 V and the real value. So trust the
        # highest plausible reading and keep only those close to it for the
        # headline voltage ...
        plausible = list(good)
        if good:
            top = max(g[0] for g in good)
            good = [g for g in good if top - g[0] <= Telemetry.GAUGE_SPREAD_V]

        Telemetry.last_discarded = (taken - len(good), taken)
        if not good:
            return None

        v = median(g[0] for g in good)
        i = median(g[1] for g in good)
        # ... but report the lowest plausible sample as well: a real sag under load dips well below the top,
        # and keeping only the top hid exactly the collapse the battery guard needs to see. The peak draw is
        # the most negative current seen, for the load-aware cut-out floor.
        v_min = min(g[0] for g in plausible)
        i_peak = min(g[1] for g in plausible)
        return {
            "voltage": round(v, 2),
            "voltage_min": round(v_min, 2),
            "current": round(i, 2),      # signed
            "current_peak": round(i_peak, 2),   # signed, the hardest pull
            "power": round(v * i, 2),    # signed
        }

    @staticmethod
    def power_summary():
        viw = Telemetry.battery_v_i_w()
        if not viw:
            return None

        ac = Telemetry.ac_online()
        status = Telemetry.battery_status() or "n/a"
        cap = Telemetry.battery_capacity()

        cur = viw["current"]

        if cur > 0.05:
            direction = "charging"
        elif cur < -0.05:
            direction = "discharging"
        else:
            direction = "idle"

        if ac and direction == "charging":
            mode = "AC powering system + battery"
        elif ac:
            mode = "AC powering system"
        else:
            mode = "Battery powering system"

        # The AXP gauge on this board has been seen stuck at 100% ("full") for a whole hour of discharging at
        # 8 W, with the cell at 3.65 V. A percentage the voltage says cannot be true is not passed on: an
        # estimate from the voltage is given instead, and marked as one.
        gauge = cap
        cap, source = choose_capacity(gauge, viw["voltage"], cur)
        full_wh = Telemetry._read_int(f"{battery_path()}/energy_full_design")

        return {
            "source": "AC" if ac else "BAT",
            "status": status,
            "capacity": cap,
            "capacity_source": source,
            "capacity_gauge": gauge,
            "energy_full_wh": round(full_wh / 1e6, 2) if full_wh and full_wh > 0 else None,
            "direction": direction,
            "mode": mode,
            "voltage": viw["voltage"],
            "voltage_min": viw.get("voltage_min", viw["voltage"]),
            "ocv": load_compensated_volts(viw["voltage"], cur),
            "current": round(abs(cur), 2),
            "current_peak": round(abs(viw.get("current_peak", cur)), 2),
            "power": round(abs(viw["power"]), 2),
        }

# ==============================
# Status (snapshot)
# ==============================
# ==============================
# Companion devices (Flipper Zero, ESP32 boards)
# ==============================
# Detection only for now: nothing is opened, written to or reset.
USB_SYSFS_BASE = "/sys/bus/usb/devices"

# (vendor, product) -> (kind, label)
COMPANION_IDS = {
    ("0483", "5740"): ("flipper", "Flipper Zero"),
    ("303a", "0002"): ("esp32", "ESP32-S2 (native USB)"),
    ("303a", "1001"): ("esp32", "ESP32 (USB serial/JTAG)"),
}
# Generic USB-serial chips found on many ESP32 boards. Only a hint: plenty of
# other things use these, so they are reported as "possible".
GENERIC_SERIAL_IDS = {
    ("10c4", "ea60"): "CP210x USB-serial",
    ("1a86", "7523"): "CH340 USB-serial",
}

COMPANION_UDEV_PATH = "/etc/udev/rules.d/99-aiov2-companions.rules"
# uaccess gives the logged in user access to the port (no world writable
# nodes), and ID_MM_DEVICE_IGNORE stops ModemManager grabbing it.
COMPANION_UDEV_RULES = """# Managed by aiov2_ctl --install
# Flipper Zero
SUBSYSTEM=="tty", ATTRS{idVendor}=="0483", ATTRS{idProduct}=="5740", TAG+="uaccess", ENV{ID_MM_DEVICE_IGNORE}="1", SYMLINK+="aiov2-flipper"
# Espressif native USB (ESP32-S2 and friends)
SUBSYSTEM=="tty", ATTRS{idVendor}=="303a", TAG+="uaccess", ENV{ID_MM_DEVICE_IGNORE}="1", SYMLINK+="aiov2-esp32"
"""


def usb_rail_state():
    """'on', 'off' or None when it cannot be read (not a uConsole, no pinctrl)."""
    pin = GPIO_MAP.get("USB")
    if pin is None:
        return None
    try:
        level = GpioController.get_gpio(pin)
    except Exception:
        return None
    if level is None:
        return None
    return "on" if level else "off"


def usb_rail_hint():
    """A sentence to add to 'not found' errors, or '' if the rail looks fine."""
    if usb_rail_state() == "off":
        return " The USB rail is OFF, so turn it on with: aiov2_ctl USB on."
    return ""


def _tty_nodes(dev_path):
    """tty names (ttyACM0, ttyUSB0...) belonging to a USB device, if any."""
    names = []
    try:
        for iface in os.listdir(dev_path):
            tty_dir = os.path.join(dev_path, iface, "tty")
            if os.path.isdir(tty_dir):
                names += sorted(os.listdir(tty_dir))
    except OSError:
        pass
    return names


def detect_companions():
    """
    Look for a Flipper Zero or ESP32 style board on the USB bus.

    Returns a list of dicts: kind ('flipper', 'esp32', 'possible-esp32'),
    name, vid, pid, tty (e.g. '/dev/ttyACM0' or None), serial.
    """
    found = []
    try:
        names = sorted(os.listdir(USB_SYSFS_BASE))
    except OSError:
        return found

    for name in names:
        # Skip interfaces such as "1-1:1.0"; we want whole devices.
        if ":" in name:
            continue
        dev = os.path.join(USB_SYSFS_BASE, name)
        vid = read_sysfs(os.path.join(dev, "idVendor"))
        pid = read_sysfs(os.path.join(dev, "idProduct"))
        if not vid or not pid:
            continue

        key = (vid.lower(), pid.lower())
        if key in COMPANION_IDS:
            kind, label = COMPANION_IDS[key]
        elif key in GENERIC_SERIAL_IDS:
            kind, label = "possible-esp32", GENERIC_SERIAL_IDS[key]
        else:
            continue

        ttys = _tty_nodes(dev)
        found.append({
            "kind": kind,
            "name": read_sysfs(os.path.join(dev, "product")) or label,
            "label": label,
            "vid": key[0],
            "pid": key[1],
            "tty": f"/dev/{ttys[0]}" if ttys else None,
            "serial": read_sysfs(os.path.join(dev, "serial")),
        })
    return found


def companions_summary_line(devices):
    if not devices:
        return "Companions: none"
    parts = []
    for d in devices:
        tag = d["label"] + (" (possible)" if d["kind"] == "possible-esp32" else "")
        parts.append(f"{tag}" + (f" @ {d['tty']}" if d["tty"] else ""))
    return "Companions: " + ", ".join(parts)


def show_companions(as_json=False):
    devices = detect_companions()
    if as_json:
        import json
        print(json.dumps({"usb_rail": usb_rail_state(), "devices": devices}, indent=2))
        return 0
    print("Companion devices")
    print("-----------------")
    if not devices:
        print("None found.")
        hint = usb_rail_hint()
        if hint:
            print(hint.strip())
        print("Plug the device in and check the cable carries data, not just power.")
        return 0

    for d in devices:
        print(f"{d['label']}" + (" (possible, generic USB-serial chip)" if d["kind"] == "possible-esp32" else ""))
        print(f"  USB ID : {d['vid']}:{d['pid']}")
        print(f"  Product: {d['name']}")
        print(f"  Serial : {d['serial'] or 'n/a'}")
        tty = d["tty"]
        print(f"  Port   : {tty or 'no serial port found'}")
        if d["kind"] == "flipper":
            print("  Next   : aiov2_ctl --flipper status   (battery, SD card, apps, Wi-Fi board, tips)")
        if tty and not os.access(tty, os.R_OK | os.W_OK):
            print("  Access : no permission. Run 'sudo aiov2_ctl --install' to add the udev rule, "
                  "then replug the device.")
    return 0


def ensure_companion_udev_rules():
    """Install the udev rule so a logged in user can open the serial port."""
    try:
        with open(COMPANION_UDEV_PATH) as f:
            if f.read() == COMPANION_UDEV_RULES:
                return
    except OSError:
        pass

    print(f"Installing companion device udev rules → {COMPANION_UDEV_PATH}\n")
    with open(COMPANION_UDEV_PATH, "w") as f:
        f.write(COMPANION_UDEV_RULES)
    os.chmod(COMPANION_UDEV_PATH, 0o644)
    subprocess.call(["udevadm", "control", "--reload-rules"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.call(["udevadm", "trigger", "--subsystem-match=tty"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ==============================
# Flipper Zero (phase 2: read only basics over the text CLI)
# ==============================
# Uses the Flipper's own serial CLI with the standard library only, so there
# is nothing extra to install. File transfer needs the RPC protocol and is a
# later phase. The CLI details below follow Flipper's published CLI docs but
# have not been checked on real hardware yet.
FLIPPER_PROMPT = ">: "
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# Anything that reaches the Flipper CLI goes through this, so a path or app
# name can never smuggle in a second command.
_FLIPPER_ARG_RE = re.compile(r"^[A-Za-z0-9_./ +()\-]{1,200}$")


class DeviceBusy(Exception):
    """Another aiov2_ctl process held the device for the whole wait."""


def _lock_dir():
    base = os.environ.get("XDG_RUNTIME_DIR")
    if not (base and os.path.isdir(base)):
        base = os.path.join(tempfile.gettempdir(), f"aiov2_ctl-{os.getuid()}")
        os.makedirs(base, mode=0o700, exist_ok=True)
        st = os.lstat(base)
        if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077:
            raise DeviceBusy(f"Unsafe lock directory {base}")
    return base


def acquire_device_lock(path, wait=15.0):
    """Queue behind other aiov2_ctl processes using the same serial device.

    The Flipper and the Marauder board only allow one opener, so two callers at
    once used to make one of them fail or miss the board. Returns a file
    descriptor to pass to release_device_lock.
    """
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", os.path.basename(path)) or "device"
    lock_path = os.path.join(_lock_dir(), f"aiov2_ctl-{name}.lock")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                raise DeviceBusy(f"{path} is in use by another aiov2_ctl command. Try again in a moment.")
            time.sleep(0.1)


def release_device_lock(fd):
    if fd is not None:
        try:
            os.close(fd)      # closing the descriptor drops the flock
        except OSError:
            pass


class FlipperError(Exception):
    pass


def flipper_safe_arg(value):
    if not _FLIPPER_ARG_RE.match(value or "") or ".." in value.split("/"):
        raise FlipperError(f"Refusing unusual argument: {value!r}")
    return value


class FlipperCli:
    """Minimal client for the Flipper's serial CLI. One command at a time."""

    def __init__(self, path, timeout=3.0):
        self.path = path
        self.timeout = timeout
        self.fd = None
        self.lock_fd = None

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    def open(self):
        try:
            self.lock_fd = acquire_device_lock(self.path)
        except (DeviceBusy, OSError) as exc:
            raise FlipperError(str(exc))
        try:
            self.fd = os.open(self.path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except PermissionError:
            release_device_lock(self.lock_fd)
            self.lock_fd = None
            raise FlipperError(
                f"No permission to open {self.path}. Run 'sudo aiov2_ctl --install' "
                "to add the udev rule, then replug the Flipper."
            )
        except OSError as exc:
            release_device_lock(self.lock_fd)
            self.lock_fd = None
            raise FlipperError(f"Could not open {self.path}: {exc}")

        try:
            tty.setraw(self.fd)
            # Exclusive: refuse to share the port with qFlipper and friends.
            fcntl.ioctl(self.fd, termios.TIOCEXCL)
        except (OSError, termios.error) as exc:
            self.close()
            raise FlipperError(f"Could not set up {self.path}: {exc}")

        # Wake the CLI and wait for its prompt.
        os.write(self.fd, b"\r")
        try:
            self._read_until_prompt()
        except FlipperError:
            self.close()
            raise FlipperError(
                "No CLI prompt from the Flipper. Is another app using it "
                "(qFlipper, the USB-UART Bridge app), or is it locked?"
            )

    def close(self):
        if self.fd is not None:
            try:
                # Give the port back explicitly so the next run can open it.
                fcntl.ioctl(self.fd, termios.TIOCNXCL)
            except (OSError, termios.error):
                pass
            try:
                os.close(self.fd)
            finally:
                self.fd = None
        release_device_lock(getattr(self, "lock_fd", None))
        self.lock_fd = None

    def _read_until_prompt(self):
        buf = b""
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FlipperError("Timed out waiting for the Flipper.")
            ready, _, _ = select.select([self.fd], [], [], remaining)
            if not ready:
                continue
            try:
                chunk = os.read(self.fd, 4096)
            except BlockingIOError:
                continue
            except OSError as exc:
                raise FlipperError(f"Lost the Flipper: {exc}")
            if not chunk:
                raise FlipperError("The Flipper closed the connection.")
            buf += chunk
            text = _ANSI_RE.sub("", buf.decode("utf-8", "replace"))
            if text.rstrip(" ").endswith(FLIPPER_PROMPT.rstrip(" ")) or text.endswith(FLIPPER_PROMPT):
                return text

    def run(self, command):
        if "\r" in command or "\n" in command:
            raise FlipperError("Command may not contain line breaks.")
        os.write(self.fd, command.encode() + b"\r")
        text = self._read_until_prompt()
        lines = text.replace("\r", "").split("\n")
        # Drop the echo of what we typed and the trailing prompt.
        while lines and (not lines[0].strip() or command in lines[0]):
            lines.pop(0)
        while lines and (not lines[-1].strip() or lines[-1].strip().startswith(">:")):
            lines.pop()
        return "\n".join(lines)


def parse_flipper_kv(text):
    """'key : value' lines to a dict."""
    out = {}
    for line in text.splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            if key.strip():
                out[key.strip()] = value.strip()
    return out


def parse_flipper_storage_list(text):
    """Lines like '[D] apps' and '[F] notes.txt 123b' to (kind, name, size)."""
    if "storage error" in text.lower():
        raise FlipperError(text.strip().splitlines()[0])
    entries = []
    for line in text.splitlines():
        m = re.match(r"^\s*\[([DF])\]\s+(.*?)(?:\s+(\d+\s*\w*))?$", line)
        if m:
            kind = "dir" if m.group(1) == "D" else "file"
            entries.append((kind, m.group(2), (m.group(3) or "").strip()))
    return entries


def _flipper_port(explicit=None):
    if explicit:
        return explicit
    for dev in detect_companions():
        if dev["kind"] == "flipper" and dev["tty"]:
            return dev["tty"]
    raise FlipperError(
        "No Flipper found. Plug it in, or pass --port /dev/ttyACMx. "
        "'aiov2_ctl --companions' shows what is detected." + usb_rail_hint()
    )


# ---- RPC (protobuf) for file transfer -------------------------------------
# A small hand written client for the few storage messages needed, so there is
# no protobuf dependency. Field numbers come from flipperdevices/flipperzero-protobuf
# (flipper.proto, storage.proto).
RPC_MAX_FRAME = 4096          # a hostile device cannot make us allocate more
RPC_CHUNK = 512               # File.data max_size in storage.options
MAX_TRANSFER_BYTES = 64 * 1024 * 1024

_RPC_STATUS = {
    1: "unknown error", 2: "decode error", 3: "not implemented", 4: "busy",
    5: "storage not ready (is the SD card in?)", 6: "already exists",
    7: "does not exist", 8: "invalid parameter", 9: "access denied",
    10: "invalid name", 11: "internal storage error", 13: "already open",
    14: "transfer interrupted", 15: "invalid parameters", 17: "another app is running",
    18: "directory not empty",
}
RPC_NOT_EXIST = 7


class FlipperRpcError(FlipperError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"Flipper replied: {_RPC_STATUS.get(status, f'error {status}')}")


def pb_varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def pb_read_varint(buf, pos):
    shift = result = 0
    while True:
        if pos >= len(buf) or shift > 63:
            raise FlipperError("Malformed reply from the Flipper.")
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7


def pb_varint_field(num, value):
    return pb_varint(num << 3) + pb_varint(value) if value else b""


def pb_bytes_field(num, data):
    if isinstance(data, str):
        data = data.encode()
    return pb_varint((num << 3) | 2) + pb_varint(len(data)) + data


def pb_parse(buf):
    """Message to {field_number: [int or bytes]}. Varint and length-delimited only."""
    out, pos = {}, 0
    while pos < len(buf):
        tag, pos = pb_read_varint(buf, pos)
        num, wire = tag >> 3, tag & 7
        if wire == 0:
            value, pos = pb_read_varint(buf, pos)
        elif wire == 2:
            length, pos = pb_read_varint(buf, pos)
            if pos + length > len(buf):
                raise FlipperError("Malformed reply from the Flipper.")
            value, pos = bytes(buf[pos:pos + length]), pos + length
        else:
            raise FlipperError("Unexpected data in the Flipper's reply.")
        out.setdefault(num, []).append(value)
    return out


def pb_main(command_id, content_field, content, has_next=False):
    """Encode a PB.Main message with a length prefix, ready to send."""
    body = (pb_varint_field(1, command_id) + pb_varint_field(3, 1 if has_next else 0)
            + pb_bytes_field(content_field, content))
    return pb_varint(len(body)) + body


class FlipperRpc:
    """Storage RPC over an already open FlipperCli. Always ends the session."""

    def __init__(self, cli):
        self.cli = cli
        self.next_id = 1
        self.active = False

    def __enter__(self):
        fd = self.cli.fd
        os.write(fd, b"start_rpc_session\r")
        # The CLI echoes the command line; after that it is protobuf only.
        deadline = time.monotonic() + self.cli.timeout
        seen = b""
        while b"\n" not in seen:
            seen += self._read(1, deadline)
        self.active = True
        return self

    def __exit__(self, *exc):
        if self.active:
            try:
                os.write(self.cli.fd, pb_main(self._id(), 19, b""))  # StopSession
                time.sleep(0.2)
            except OSError:
                pass
            self.active = False

    def _id(self):
        self.next_id += 1
        return self.next_id

    def _read(self, count, deadline):
        buf = b""
        while len(buf) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FlipperError("Timed out waiting for the Flipper.")
            ready, _, _ = select.select([self.cli.fd], [], [], remaining)
            if not ready:
                continue
            try:
                chunk = os.read(self.cli.fd, count - len(buf))
            except BlockingIOError:
                continue
            except OSError as exc:
                raise FlipperError(f"Lost the Flipper: {exc}")
            if not chunk:
                raise FlipperError("The Flipper closed the connection.")
            buf += chunk
        return buf

    def _frame(self, timeout):
        deadline = time.monotonic() + timeout
        length = shift = 0
        while True:
            b = self._read(1, deadline)[0]
            length |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                break
            if shift > 28:
                raise FlipperError("Malformed reply from the Flipper.")
        if length > RPC_MAX_FRAME:
            raise FlipperError("The Flipper sent an oversized message. Aborting.")
        return pb_parse(self._read(length, deadline))

    def request(self, command_id, field, content, timeout=None):
        """Send one request; return the list of reply Main dicts until has_next is clear."""
        timeout = timeout or self.cli.timeout
        os.write(self.cli.fd, pb_main(command_id, field, content))
        return self.replies(command_id, timeout)

    def replies(self, command_id, timeout=None):
        timeout = timeout or self.cli.timeout
        out = []
        while True:
            msg = self._frame(timeout)
            if msg.get(1, [0])[0] != command_id:
                continue
            status = msg.get(2, [0])[0]
            if status:
                raise FlipperRpcError(status)
            out.append(msg)
            if not msg.get(3, [0])[0]:
                return out

    # -- storage operations --
    def exists(self, path):
        try:
            self.request(self._id(), 24, pb_bytes_field(1, path))  # StatRequest
            return True
        except FlipperRpcError as exc:
            if exc.status == RPC_NOT_EXIST:
                return False
            raise

    def mkdir(self, path):
        self.request(self._id(), 13, pb_bytes_field(1, path))

    def md5(self, path):
        reply = self.request(self._id(), 14, pb_bytes_field(1, path))[0]
        return pb_parse(reply[15][0]).get(1, [b""])[0].decode()

    def write(self, path, data, progress=None):
        cid = self._id()
        chunks = [data[i:i + RPC_CHUNK] for i in range(0, len(data), RPC_CHUNK)] or [b""]
        for n, chunk in enumerate(chunks):
            last = n == len(chunks) - 1
            file_msg = pb_bytes_field(4, chunk)
            req = pb_bytes_field(1, path) + pb_bytes_field(2, file_msg)
            os.write(self.cli.fd, pb_main(cid, 11, req, has_next=not last))
            if progress:
                progress(min(len(data), (n + 1) * RPC_CHUNK), len(data))
        self.replies(cid, timeout=10)

    def read(self, path, progress=None):
        cid = self._id()
        os.write(self.cli.fd, pb_main(cid, 9, pb_bytes_field(1, path)))
        data = bytearray()
        for msg in self.replies(cid, timeout=10):
            if 10 in msg:
                file_msg = pb_parse(pb_parse(msg[10][0]).get(1, [b""])[0])
                data += file_msg.get(4, [b""])[0]
                if len(data) > MAX_TRANSFER_BYTES:
                    raise FlipperError("File is bigger than the transfer limit.")
                if progress:
                    progress(len(data), None)
        return bytes(data)

    def screen_frames(self, seconds):
        """
        Yield (data, orientation) screen frames for `seconds`. Read only: this
        only watches the display, it never sends button presses. The stream is
        always stopped again, even on Ctrl+C or an error.
        """
        cid = self._id()
        os.write(self.cli.fd, pb_main(cid, FLIPPER_START_SCREEN, b""))
        end = time.monotonic() + seconds
        try:
            while time.monotonic() < end:
                msg = self._frame(max(0.5, end - time.monotonic() + 1.0))
                if FLIPPER_SCREEN_FRAME in msg:
                    frame = pb_parse(msg[FLIPPER_SCREEN_FRAME][0])
                    data = frame.get(1, [b""])[0]
                    if len(data) == FLIPPER_SCREEN_BYTES:
                        yield data, frame.get(2, [0])[0]
        finally:
            try:
                os.write(self.cli.fd, pb_main(self._id(), FLIPPER_STOP_SCREEN, b""))
                time.sleep(0.2)
            except OSError:
                pass


# ---- Live screen -------------------------------------------------------------
# Field numbers follow flipperdevices/flipperzero-protobuf (gui.proto).
FLIPPER_START_SCREEN = 20
FLIPPER_STOP_SCREEN = 21
FLIPPER_SCREEN_FRAME = 22
FLIPPER_SCREEN_W, FLIPPER_SCREEN_H = 128, 64
FLIPPER_SCREEN_BYTES = FLIPPER_SCREEN_W * FLIPPER_SCREEN_H // 8


def decode_flipper_frame(data, orientation=0):
    """1024 bytes to 64 rows of 128 booleans (True = pixel on). Bytes are 8 pixel
    tall columns: byte i is x = i % 128, page = i // 128, bit 0 is the top."""
    if len(data) != FLIPPER_SCREEN_BYTES:
        raise FlipperError("Unexpected screen frame size.")
    rows = [[False] * FLIPPER_SCREEN_W for _ in range(FLIPPER_SCREEN_H)]
    for i, byte in enumerate(data):
        x, page = i % FLIPPER_SCREEN_W, i // FLIPPER_SCREEN_W
        for bit in range(8):
            if byte >> bit & 1:
                rows[page * 8 + bit][x] = True
    if orientation == 1:  # horizontal, flipped: turn it back the right way up
        rows = [row[::-1] for row in rows[::-1]]
    return rows


def frame_to_braille(rows):
    """Two by four pixels per character, so the 128x64 screen fits in 64x16."""
    dots = ((0, 0, 0x01), (0, 1, 0x02), (0, 2, 0x04), (1, 0, 0x08),
            (1, 1, 0x10), (1, 2, 0x20), (0, 3, 0x40), (1, 3, 0x80))
    lines = []
    for y in range(0, len(rows), 4):
        line = ""
        for x in range(0, len(rows[0]), 2):
            code = 0
            for dx, dy, bit in dots:
                if rows[y + dy][x + dx]:
                    code |= bit
            line += chr(0x2800 + code)
        lines.append(line)
    return "\n".join(lines)


def frame_to_png(rows, scale=4):
    """A plain black on white PNG using only the standard library."""
    import struct
    import zlib
    w, h = len(rows[0]) * scale, len(rows) * scale
    raw = bytearray()
    for row in rows:
        line = bytearray([0])
        bits = [0 if px else 1 for px in row for _ in range(scale)]
        for i in range(0, w, 8):
            chunk = bits[i:i + 8] + [1] * (8 - len(bits[i:i + 8]))
            line.append(int("".join(map(str, chunk)), 2))
        raw += bytes(line) * scale

    def chunk(kind, body):
        crc = zlib.crc32(kind + body) & 0xFFFFFFFF
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 1, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b""))


def flipper_screen(cli, seconds, live, png_path):
    """Show the Flipper's screen: one frame, live for `seconds`, or saved as a PNG."""
    first = True
    last = None
    with FlipperRpc(cli) as rpc:
        for data, orientation in rpc.screen_frames(seconds):
            last = decode_flipper_frame(data, orientation)
            if png_path:
                break
            if live:
                print(("" if first else "\x1b[H") + frame_to_braille(last), end="\n", flush=True)
                first = False
            else:
                break
    if last is None:
        raise FlipperError("No screen frames arrived. Is the Flipper awake and not in the bridge app?")
    if png_path:
        fd = os.open(png_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(frame_to_png(last))
        print(f"Saved the Flipper screen to {png_path}")
    elif not live:
        print(frame_to_braille(last))


def flipper_sd_path(value):
    """Transfers only touch the SD card, never the Flipper's internal storage."""
    path = flipper_safe_arg(value)
    if path != "/ext" and not path.startswith("/ext/"):
        raise FlipperError("Remote paths must be on the SD card (start with /ext/).")
    return path


def _progress_printer(label):
    last = [-1]

    def show(done, total):
        pct = int(done * 100 / total) if total else None
        step = pct // 10 if pct is not None else done // (64 * 1024)
        if step != last[0]:
            last[0] = step
            print(f"  {label} {pct}%" if pct is not None else f"  {label} {done} bytes")
    return show


def flipper_transfer(cli, sub, rest, force):
    import hashlib
    with FlipperRpc(cli) as rpc:
        if sub == "mkdir":
            rpc.mkdir(flipper_sd_path(rest[0]))
            print(f"Created {rest[0]}")
        elif sub == "put":
            local, remote = rest[0], flipper_sd_path(rest[1])
            if not os.path.isfile(local):
                raise FlipperError(f"{local} is not a file.")
            size = os.path.getsize(local)
            if size > MAX_TRANSFER_BYTES:
                raise FlipperError("File is bigger than the 64 MiB transfer limit.")
            if rpc.exists(remote) and not force:
                raise FlipperError(f"{remote} already exists. Use --force to overwrite.")
            with open(local, "rb") as f:
                data = f.read()
            print(f"Sending {local} ({size} bytes) to {remote}")
            rpc.write(remote, data, _progress_printer("sent"))
            if rpc.md5(remote) != hashlib.md5(data).hexdigest():
                raise FlipperError("Checksum mismatch after sending. The copy on the Flipper is not trusted.")
            print("Done. Checksum verified.")
        elif sub == "get":
            remote = flipper_sd_path(rest[0])
            if len(rest) > 1:
                local = rest[1]
            else:
                # No destination given: keep it in the private captures folder.
                folder = os.path.join(CAPTURES_DIR, "flipper")
                os.makedirs(folder, mode=0o700, exist_ok=True)
                local = os.path.join(folder, os.path.basename(remote))
            if os.path.exists(local):
                raise FlipperError(f"{local} already exists. Choose a new name.")
            data = rpc.read(remote, _progress_printer("received"))
            fd = os.open(local, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            print(f"Saved {len(data)} bytes to {local}")


# ---- Status, module detection and suggestions -------------------------------
# Read only. The Flipper cannot say what is on its GPIO header, so the Wi-Fi
# dev board is only confirmed when the USB-UART Bridge app is running and the
# board answers Marauder's "info". Otherwise it is reported as unchecked.
FLIPPER_KNOWN_MODULES = ("wifi-devboard", "nrf24", "gps", "cc1101", "other")
FLIPPER_APP_HINTS = (
    ("marauder", "ESP32 Marauder"),
    ("uart_terminal", "UART Terminal"),
    ("nrf24", "NRF24 tools"),
    ("gps", "GPS"),
)


def flipper_declared_modules(config=None):
    """Modules the user says are fitted ('flipper_modules' in the config)."""
    config = load_config() if config is None else config
    raw = config.get("flipper_modules", [])
    if not isinstance(raw, list):
        return []
    return [m for m in raw if isinstance(m, str) and m in FLIPPER_KNOWN_MODULES]


def gather_flipper_status(cli, declared=()):
    """Facts from a Flipper whose CLI is open. Each part fails on its own."""
    status = {"mode": "cli", "device": {}, "battery": {}, "sd_card": "unknown",
              "apps": [], "declared_modules": list(declared)}
    try:
        status["device"] = parse_flipper_kv(cli.run("device_info"))
    except FlipperError:
        pass
    try:
        pwr = parse_flipper_kv(cli.run("info power"))
        if not any(k.startswith(("charge", "battery")) for k in pwr):
            pwr = parse_flipper_kv(cli.run("power info"))
        status["battery"] = {k: v for k, v in pwr.items()
                             if k.startswith(("charge", "battery", "gauge", "capacity"))}
    except FlipperError:
        pass
    try:
        parse_flipper_storage_list(cli.run("storage list /ext"))
        status["sd_card"] = "present"
    except FlipperError:
        status["sd_card"] = "missing"
    if status["sd_card"] == "present":
        try:
            cats = [n for k, n, _ in parse_flipper_storage_list(cli.run("storage list /ext/apps"))
                    if k == "dir"]
            for cat in cats[:20]:
                for kind, name, _ in parse_flipper_storage_list(
                        cli.run(f"storage list /ext/apps/{flipper_safe_arg(cat)}")):
                    if kind == "file" and name.lower().endswith(".fap"):
                        status["apps"].append(name[:-4])
        except FlipperError:
            pass
    return status


def probe_wifi_board(path, attempts=2):
    """'present' or 'not-detected' for a Marauder board behind the bridge app.

    The board can miss one "info" if it is still busy from an earlier command, so
    it gets one more try before it is reported as not detected."""
    for attempt in range(attempts):
        try:
            with MarauderSerial(path) as ser:
                lines = ser.collect("info", idle=1.0, limit=4.0)
        except MarauderError:
            lines = []
        blob = " ".join(lines).lower()
        if "marauder" in blob or "esp32" in blob:
            return "present"
        if attempt + 1 < attempts:
            time.sleep(0.5)
    return "not-detected"


def flipper_suggestions(status):
    """Plain sentences with the exact command to run. Pure, so it is easy to test."""
    tips = []
    mode = status.get("mode")
    if mode == "bridge":
        tips.append("The Flipper looks to be in USB-UART Bridge mode. Press Back on it to get the "
                    "CLI back for 'aiov2_ctl --flipper info' and file transfers.")
        if status.get("wifi_board") == "present":
            tips.append("The Wi-Fi dev board answers. Try: aiov2_ctl --marauder scan")
        return tips
    if status.get("sd_card") == "missing":
        tips.append("No SD card was found. Apps and captures need one.")
    apps = " ".join(a.lower() for a in status.get("apps", []))
    if status.get("sd_card") == "present":
        if "marauder" not in apps and "wifi-devboard" in status.get("declared_modules", []):
            tips.append("You say a Wi-Fi dev board is fitted but no Marauder app is on the SD card. "
                        "Install it from the Flipper's own app catalogue, then flash the board.")
        tips.append("Copy a file over with: aiov2_ctl --flipper put LOCAL /ext/NAME")
    if status.get("wifi_board") in (None, "unchecked"):
        tips.append("Wi-Fi dev board: not checked. Open GPIO > USB-UART Bridge on the Flipper, "
                    "then run: aiov2_ctl --flipper status")
    return tips


def flipper_status(port=None, as_json=False):
    declared = flipper_declared_modules()
    path = _flipper_port(port)
    try:
        with FlipperCli(path) as cli:
            status = gather_flipper_status(cli, declared)
        status["wifi_board"] = "unchecked"
    except FlipperError as exc:
        if "No CLI prompt" not in str(exc):
            raise
        status = {"mode": "bridge", "device": {}, "battery": {}, "sd_card": "unknown",
                  "apps": [], "declared_modules": list(declared),
                  "wifi_board": probe_wifi_board(path)}
    status["port"] = path
    status["suggestions"] = flipper_suggestions(status)
    if as_json:
        print(json.dumps(status, indent=2))
        return status
    print("Flipper status")
    print("--------------")
    dev = status["device"]
    if dev:
        print(f"Firmware : {dev.get('firmware_version', 'n/a')} ({dev.get('firmware_origin_fork', 'n/a')})")
    print(f"Mode     : {'USB-UART Bridge' if status['mode'] == 'bridge' else 'CLI'}")
    if status["battery"].get("charge.level"):
        print(f"Battery  : {status['battery']['charge.level']}% ({status['battery'].get('charge.state', 'n/a')})")
    print(f"SD card  : {status['sd_card']}")
    print(f"Apps     : {', '.join(status['apps']) if status['apps'] else 'none seen'}")
    print(f"Wi-Fi board: {status['wifi_board']}")
    if status["declared_modules"]:
        print(f"Declared modules: {', '.join(status['declared_modules'])}")
    for tip in status["suggestions"]:
        print(f"Tip: {tip}")
    return status


# ---- Installing apps and the header pins (phase: Flipper as an extension) ---------------------------
# Apps are .fap files, which are ELF programs that run on the Flipper. They are only ever written to
# /ext/apps/<Category>/ on the SD card, only when the file really is an ELF, and never over an existing
# file without --force. The header pins are limited to the ones on the Flipper's GPIO connector, and
# driving one needs --yes because it puts a voltage on whatever is attached (the Wi-Fi board included).
FLIPPER_APP_CATEGORIES = ("Bluetooth", "GPIO", "Games", "Infrared", "Media", "NFC", "RFID", "Sub-GHz",
                          "Tools", "USB", "iButton", "Misc")
FLIPPER_MAX_APP_BYTES = 8 * 1024 * 1024
FLIPPER_GPIO_PINS = ("PA7", "PA6", "PA4", "PB3", "PB2", "PC3", "PC1", "PC0")
FLIPPER_GPIO_HEADER = {"PA7": 2, "PA6": 3, "PA4": 4, "PB3": 5, "PB2": 6, "PC3": 7, "PC1": 15, "PC0": 16}
FLIPPER_BUSY_TEXT = "cannot be run while an application is open"


def flipper_check_app(local, category):
    """(remote path, bytes) for a .fap about to be installed, or FlipperError."""
    if category not in FLIPPER_APP_CATEGORIES:
        raise FlipperError(f"Category must be one of: {', '.join(FLIPPER_APP_CATEGORIES)}.")
    if not local.lower().endswith(".fap") or not os.path.isfile(local):
        raise FlipperError(f"{local} is not a .fap file.")
    if os.path.getsize(local) > FLIPPER_MAX_APP_BYTES:
        raise FlipperError("That app is bigger than the 8 MiB limit.")
    with open(local, "rb") as f:
        data = f.read()
    if data[:4] != b"\x7fELF":
        raise FlipperError("That file is not a Flipper app (it is not an ELF program).")
    name = flipper_safe_arg(os.path.basename(local))
    return f"/ext/apps/{category}/{name}", data


def flipper_install(cli, local, category="Tools", force=False):
    import hashlib
    remote, data = flipper_check_app(local, category)
    folder = remote.rsplit("/", 1)[0]
    with FlipperRpc(cli) as rpc:
        if not rpc.exists(folder):
            rpc.mkdir(folder)
        if rpc.exists(remote) and not force:
            raise FlipperError(f"{remote} is already there. Use --force to replace it.")
        print(f"Installing {os.path.basename(local)} ({len(data)} bytes) to {remote}")
        rpc.write(remote, data, _progress_printer("sent"))
        if rpc.md5(remote) != hashlib.md5(data).hexdigest():
            raise FlipperError("Checksum mismatch after sending. The copy on the Flipper is not trusted.")
    print("Done. Open it on the Flipper under Apps > " + category + ".")
    return remote


def parse_flipper_gpio(text):
    """0 or 1 from the Flipper's answer to 'gpio read', or None when it is not recognisable."""
    for line in reversed([l.strip() for l in (text or "").splitlines() if l.strip()]):
        m = re.search(r"(?:=|<=|:)\s*([01])\s*$", line) or re.search(r"(?<![\w.])([01])$", line)
        if m:
            return int(m.group(1))
    return None


def flipper_gpio(cli, rest, yes=False):
    if rest and rest[0] == "list":
        for pin in FLIPPER_GPIO_PINS:
            print(f"{pin}  header pin {FLIPPER_GPIO_HEADER[pin]}")
        return
    if len(rest) < 2 or rest[1] not in FLIPPER_GPIO_PINS or rest[0] not in ("read", "set"):
        raise FlipperError("Usage: --flipper gpio list | read PIN | set PIN 0|1 --yes. "
                           f"Pins: {', '.join(FLIPPER_GPIO_PINS)}.")
    pin = rest[1]
    if rest[0] == "read":
        out = cli.run(f"gpio mode {pin} 0")          # make it an input first, so reading is harmless
        if FLIPPER_BUSY_TEXT in out:
            raise FlipperError("Close the app on the Flipper (go to its home screen) before using the pins.")
        out = cli.run(f"gpio read {pin}")
        value = parse_flipper_gpio(out)
        print(f"{pin} reads {value}" if value is not None else out or f"No answer for {pin}.")
        return
    if len(rest) != 3 or rest[2] not in ("0", "1"):
        raise FlipperError("Usage: --flipper gpio set PIN 0|1 --yes")
    if not yes:
        raise FlipperError(f"Driving {pin} puts a voltage on whatever is plugged into that pin. "
                           "Add --yes if you are sure.")
    out = cli.run(f"gpio mode {pin} 1")
    if FLIPPER_BUSY_TEXT in out:
        raise FlipperError("Close the app on the Flipper (go to its home screen) before using the pins.")
    cli.run(f"gpio set {pin} {rest[2]}")
    print(f"{pin} is now an output set to {rest[2]}. Use 'gpio read {pin}' to turn it back into an input.")


# ---- The Flipper's clock ----------------------------------------------------------------------------------
# The Flipper's real-time clock keeps local wall-clock time with no time zone, so it is read and set in this
# computer's local time. Reading is `date`; setting is one `date YYYY-MM-DD HH:MM:SS W` command (W is the
# ISO weekday, Monday 1), which only runs with --yes and is followed by a fresh read to check it took.
def flipper_date_command(when):
    """The single command that sets the Flipper's clock to `when` (a naive local datetime)."""
    return f"date {when:%Y-%m-%d %H:%M:%S} {when.isoweekday()}"


def flipper_date_refused(text):
    """True when the Flipper's answer to a date-setting command says it did not take it."""
    return bool(re.search(r"invalid|usage|error|wrong", text or "", re.IGNORECASE))


def flipper_clock(cli, rest, yes=False):
    import datetime as _dt
    if rest and rest != ["set"]:
        raise FlipperError("Usage: --flipper clock [set --yes]")
    if rest:
        if not yes:
            raise FlipperError("Setting the Flipper's clock needs --yes.")
        command = flipper_date_command(_dt.datetime.now())
        out = cli.run(command)
        if flipper_date_refused(out):
            raise FlipperError("The Flipper did not take the new time: " + out.strip().splitlines()[0])
        print(f"Sent: {command}")
    reading = cli.run("date").strip()
    now = _dt.datetime.now()
    print(f"Flipper clock: {reading.splitlines()[0] if reading else '(no answer)'}")
    print(f"This computer: {now:%Y-%m-%d %H:%M:%S}")


def flipper_command(args):
    usage = (
        "Usage: aiov2_ctl --flipper <command> [--port /dev/ttyACMx]\n"
        "  status [--json]       mode, battery, SD card, apps, Wi-Fi board and next steps\n"
        "  screen [--live] [--seconds N] [--png FILE]   show the Flipper's screen (watch only)\n"
        "  info                  name, firmware and battery\n"
        "  ls [PATH]             list files (default /ext, the SD card)\n"
        "  apps                  list apps the Flipper can launch\n"
        "  open APP              launch an app on the Flipper\n"
        "  put LOCAL REMOTE [--force]   send a file to the SD card (checksum verified)\n"
        "  get REMOTE [LOCAL]    copy a file from the SD card (default: ~/aiov2-captures/flipper/)\n"
        "  mkdir REMOTE          make a folder on the SD card\n"
        "  install APP.fap [--category Tools] [--force]   put an app in /ext/apps/<Category>\n"
        "  gpio list | read PIN | set PIN 0|1 --yes       the Flipper's header pins (home screen only)\n"
        "  clock [set --yes]     read the Flipper's clock; 'set' copies this computer's local time to it\n"
        "Transfers only touch /ext (the SD card), never overwrite without --force "
        "and never overwrite local files."
    )
    args = list(args)
    port = None
    if "--port" in args:
        i = args.index("--port")
        if i + 1 >= len(args):
            print(usage)
            return 1
        port = args[i + 1]
        del args[i:i + 2]
    force = "--force" in args
    if force:
        args.remove("--force")
    yes = "--yes" in args
    if yes:
        args.remove("--yes")
    category = "Tools"
    if "--category" in args:
        i = args.index("--category")
        if i + 1 >= len(args):
            print(usage)
            return 1
        category = args[i + 1]
        del args[i:i + 2]

    as_json = "--json" in args
    if as_json:
        args.remove("--json")
    live = "--live" in args
    if live:
        args.remove("--live")
    png_path = None
    if "--png" in args:
        i = args.index("--png")
        if i + 1 >= len(args):
            print(usage)
            return 1
        png_path = args[i + 1]
        del args[i:i + 2]
    seconds = 10.0
    if "--seconds" in args:
        i = args.index("--seconds")
        try:
            seconds = float(args[i + 1])
            if not 1 <= seconds <= 600:
                raise ValueError
        except (IndexError, ValueError):
            print("--seconds needs a number between 1 and 600.")
            return 1
        del args[i:i + 2]
    arity = {"screen": (0, 0), "status": (0, 0), "info": (0, 0), "apps": (0, 0), "ls": (0, 1), "open": (1, 1),
             "put": (2, 2), "get": (1, 2), "mkdir": (1, 1), "install": (1, 1), "gpio": (1, 3),
             "clock": (0, 1)}
    if not args or args[0] not in arity:
        print(usage)
        return 1
    sub, rest = args[0], args[1:]
    low, high = arity[sub]
    if not low <= len(rest) <= high:
        print(usage)
        return 1

    if sub == "status":
        try:
            flipper_status(port, as_json)
        except FlipperError as exc:
            print(f"Error: {exc}")
            return 1
        return 0
    try:
        with FlipperCli(_flipper_port(port)) as cli:
            if sub in ("put", "get", "mkdir"):
                flipper_transfer(cli, sub, rest, force)
                return 0
            if sub == "install":
                flipper_install(cli, rest[0], category, force)
                return 0
            if sub == "gpio":
                flipper_gpio(cli, rest, yes)
                return 0
            if sub == "clock":
                flipper_clock(cli, rest, yes)
                return 0
            if sub == "screen":
                flipper_screen(cli, seconds if live else 5.0, live, png_path)
                return 0
            if sub == "info":
                dev = parse_flipper_kv(cli.run("device_info"))
                # Newer firmware (checked on Unleashed unlshd-095) uses "info power".
                # Older firmware used "power info", which newer builds answer with a usage message.
                pwr = parse_flipper_kv(cli.run("info power"))
                if not any(k.startswith(("charge", "battery")) for k in pwr):
                    pwr = parse_flipper_kv(cli.run("power info"))
                print("Flipper Zero")
                print("------------")
                for key in ("hardware_name", "hardware_ver", "firmware_version",
                            "firmware_origin_fork", "firmware_commit"):
                    if key in dev:
                        print(f"{key:<22}: {dev[key]}")
                shown = [k for k in pwr if k.startswith(("charge", "battery", "gauge", "capacity"))]
                if shown:
                    print("Battery")
                    for key in shown:
                        print(f"  {key:<20}: {pwr[key]}")
            elif sub == "ls":
                path = flipper_safe_arg(rest[0] if rest else "/ext")
                entries = parse_flipper_storage_list(cli.run(f"storage list {path}"))
                if not entries:
                    print("(empty)")
                for kind, name, size in entries:
                    print(f"{'d' if kind == 'dir' else '-'}  {name}" + (f"  {size}" if size else ""))
            elif sub == "apps":
                print(cli.run("loader list") or "(none)")
            elif sub == "open":
                app = flipper_safe_arg(rest[0])
                out = cli.run(f"loader open {app}")
                print(out or f"Asked the Flipper to open {app}.")
    except FlipperError as exc:
        print(f"Error: {exc}")
        return 1
    return 0


# ==============================
# ESP32 Marauder (phase 3: passive scanning and logging only)
# ==============================
# Talks to Marauder's serial command line (documented as 115200 baud) on an
# ESP32 board, either plugged in directly or through the Flipper's USB-UART
# Bridge app. Only a short allow list of passive commands is built in. There
# is deliberately no way to send attack, spoofing or portal commands from
# here: anything that transmits frames is a separate, explicit decision.
#
# The Marauder wiki does not document the line ending or the output format.
# Checked on a Flipper WiFi dev board running v1.21.0: "\n" works, and the
# output is streamed as raw lines, so the exact format does not matter here.
MARAUDER_BAUD = termios.B115200
MARAUDER_EOL = b"\n"
CAPTURES_DIR = os.path.expanduser("~/aiov2-captures")
MARAUDER_LOG_DIR = CAPTURES_DIR
# Every scan the tool will start, all of them listen only. mode -> (firmware command, what it listens for).
MARAUDER_MODE_INFO = {
    "all": ("scanall", "Everything: access points and the stations talking to them"),
    "ap": ("scanap", "Access points only"),
    "stations": ("scansta", "Stations (phones, laptops) and which access point they are with"),
    "beacon": ("sniffbeacon", "Beacon frames: networks announcing themselves"),
    "probe": ("sniffprobe", "Probe requests: devices asking for networks by name"),
    "deauthwatch": ("sniffdeauth", "Deauthentication frames in the air (detects someone else attacking, sends nothing)"),
    "pwn": ("sniffpwn", "Pwnagotchi devices nearby"),
    "esp": ("sniffesp", "Other ESP32 and ESP8266 devices nearby"),
    "bt": ("sniffbt", "Bluetooth devices nearby"),
    "skimmer": ("sniffskim", "Bluetooth card skimmers (by their usual names)"),
    "packets": ("packetcount", "Packet counts by type, a busy-ness meter"),
    "pineapple": ("sniffpinescan", "Wi-Fi Pineapple devices nearby (detects them, sends nothing)"),
    "multissid": ("sniffmultissid", "One device announcing many network names (detects beacon spam)"),
    "remoteid": ("remoteid scan", "Drone Remote ID broadcasts"),
    "raw": ("sniffraw", "Every raw frame, unfiltered"),
}
MARAUDER_SCAN_MODES = {mode: cmd for mode, (cmd, _d) in MARAUDER_MODE_INFO.items()}
MARAUDER_LISTS = {"aps": "list -a", "stations": "list -c", "ssids": "list -s"}
# Firmware commands that transmit, spoof, capture handshakes or attack. They are never sent, and asking for one says so.
MARAUDER_REFUSED = frozenset({
    "attack", "deauth", "beaconspam", "beacon-spam", "rickroll", "probeflood", "karma", "evilportal", "evil-portal",
    "sniffpmkid", "sniffeapol", "handshake", "pmkid", "blespam", "sourapple", "swiftpair", "spoof", "join", "ping",
    "portscan", "arpscan", "sendpacket", "ssid", "update", "reboot", "sniffsae", "sae", "wardrive-attack",
})


class MarauderError(Exception):
    pass


class MarauderSerial:
    """Raw line oriented serial client. One command at a time."""

    def __init__(self, path):
        self.path = path
        self.fd = None
        self.lock_fd = None
        self._partial = b""

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    def open(self):
        try:
            self.lock_fd = acquire_device_lock(self.path)
        except (DeviceBusy, OSError) as exc:
            raise MarauderError(str(exc))
        try:
            self.fd = os.open(self.path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except PermissionError:
            release_device_lock(self.lock_fd)
            self.lock_fd = None
            raise MarauderError(
                f"No permission to open {self.path}. Run 'sudo aiov2_ctl --install' "
                "to add the udev rule, then replug the device."
            )
        except OSError as exc:
            release_device_lock(self.lock_fd)
            self.lock_fd = None
            raise MarauderError(f"Could not open {self.path}: {exc}")
        try:
            # TCSANOW: the default (TCSAFLUSH) waits for queued output to drain and can block
            # forever when the board is not reading, which hung --wifi radios.
            tty.setraw(self.fd, termios.TCSANOW)
            attrs = termios.tcgetattr(self.fd)
            attrs[4] = attrs[5] = MARAUDER_BAUD  # ispeed, ospeed
            termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
            fcntl.ioctl(self.fd, termios.TIOCEXCL)
        except (OSError, termios.error) as exc:
            self.close()
            raise MarauderError(f"Could not set up {self.path}: {exc}")

    def close(self):
        if self.fd is not None:
            try:
                fcntl.ioctl(self.fd, termios.TIOCNXCL)
            except (OSError, termios.error):
                pass
            try:
                os.close(self.fd)
            finally:
                self.fd = None
        release_device_lock(getattr(self, "lock_fd", None))
        self.lock_fd = None

    def send(self, command):
        if "\r" in command or "\n" in command:
            raise MarauderError("Command may not contain line breaks.")
        os.write(self.fd, command.encode() + MARAUDER_EOL)

    def read_lines(self, wait):
        """Lines that arrive within `wait` seconds (may be empty)."""
        lines = []
        ready, _, _ = select.select([self.fd], [], [], wait)
        while ready:
            try:
                chunk = os.read(self.fd, 4096)
            except BlockingIOError:
                break
            except OSError as exc:
                raise MarauderError(f"Lost the device: {exc}")
            if not chunk:
                raise MarauderError("The device closed the connection.")
            self._partial += chunk
            ready, _, _ = select.select([self.fd], [], [], 0)
        *complete, self._partial = self._partial.split(b"\n")
        for raw in complete:
            text = _ANSI_RE.sub("", raw.decode("utf-8", "replace")).strip("\r ")
            if text:
                lines.append(text)
        return lines

    def collect(self, command, idle=1.0, limit=8.0):
        """Send a command and gather output until it goes quiet."""
        self.send(command)
        out = []
        end = time.monotonic() + limit
        while time.monotonic() < end:
            got = self.read_lines(idle)
            if not got:
                break
            out += got
        return out


class MarauderLog:
    """Capture log. Output can contain SSIDs and MAC addresses, so keep it private."""

    def __init__(self, directory=None):
        directory = directory or MARAUDER_LOG_DIR
        os.makedirs(directory, mode=0o700, exist_ok=True)
        self.path = os.path.join(
            directory, time.strftime("marauder-%Y%m%d-%H%M%S.log"))
        self.fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)

    def write(self, line):
        os.write(self.fd, (line + "\n").encode())

    def close(self):
        os.close(self.fd)


def _marauder_port(explicit=None):
    if explicit:
        return explicit, None
    devices = [d for d in detect_companions() if d["tty"]]
    for kind in ("esp32", "possible-esp32"):
        for dev in devices:
            if dev["kind"] == kind:
                return dev["tty"], None
    for dev in devices:
        if dev["kind"] == "flipper":
            return dev["tty"], (
                "Using the Flipper's port. This only works with the Flipper's "
                "USB-UART Bridge app running (channel 0, 115200 baud)."
            )
    raise MarauderError(
        "No Marauder board found. Plug it in, or pass --port /dev/ttyXXX. "
        "'aiov2_ctl --companions' shows what is detected." + usb_rail_hint()
    )


def marauder_scan(ser, mode, seconds, log, say=print):
    """Run a passive scan, stream and log what comes back, always stop it."""
    command = MARAUDER_SCAN_MODES[mode]
    ser.send(command)
    log.write(f"# {time.strftime('%Y-%m-%d %H:%M:%S')} started: {command} for {seconds}s")
    end = time.monotonic() + seconds
    unsupported = False
    try:
        while time.monotonic() < end and not unsupported:
            for line in ser.read_lines(min(0.5, max(0.0, end - time.monotonic()))):
                say(line)
                log.write(line)
                if "not supported" in line.lower():
                    unsupported = True
    except KeyboardInterrupt:
        say("\nStopping…")
    finally:
        # Never leave the board scanning, even on Ctrl+C or an error.
        try:
            ser.send("stopscan")
        except (OSError, MarauderError):
            pass
        time.sleep(0.3)
    log.write(f"# {time.strftime('%Y-%m-%d %H:%M:%S')} stopped")
    if unsupported:
        raise MarauderError(f"This board cannot do '{mode}' (it said: not supported). The Flipper Wi-Fi board has no Bluetooth.")


def marauder_command(args):
    args = list(args)
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    usage = (
        "Usage: aiov2_ctl --marauder <command> [--port /dev/ttyXXX]\n"
        "  info                       board and firmware info\n"
        "  help                       list the firmware's own commands\n"
        "  scan [MODE] [--seconds N]  (default all and 30 seconds; under about 15 may hear nothing)\n"
        "                             passive scan, streamed and saved to ~/aiov2-captures\n"
        "  modes [--json]             every scan mode and what it listens for\n"
        "  list [aps|stations|ssids]  show what the board has found\n"
        "  channel [N]                show or set the Wi-Fi channel (1-14)\n"
        "  stop                       stop any running scan\n"
        "Passive commands only. Attack, spoofing and portal commands are not available."
    )
    args = list(args)
    port = None
    if "--port" in args:
        i = args.index("--port")
        if i + 1 >= len(args):
            print(usage)
            return 1
        port = args[i + 1]
        del args[i:i + 2]

    seconds = 30.0
    if "--seconds" in args:
        i = args.index("--seconds")
        try:
            seconds = float(args[i + 1])
            if not 1 <= seconds <= 3600:
                raise ValueError
        except (IndexError, ValueError):
            print("--seconds needs a number between 1 and 3600.")
            return 1
        del args[i:i + 2]

    if not args:
        print(usage)
        return 1
    sub, rest = args[0], args[1:]
    if sub in MARAUDER_REFUSED or (sub == "scan" and rest and rest[0] in MARAUDER_REFUSED):
        name = rest[0] if sub == "scan" and rest else sub
        print(f"'{name}' is not available: it transmits, spoofs or captures handshakes. "
              "This tool only listens. 'aiov2_ctl --marauder modes' shows what it can do.")
        return 1
    if sub == "modes" and not rest:
        if as_json:
            print(json.dumps([{"mode": m, "command": c, "listens_for": d} for m, (c, d) in MARAUDER_MODE_INFO.items()], indent=2))
        else:
            for m, (c, d) in MARAUDER_MODE_INFO.items():
                print(f"  {m:<9} {d}")
        return 0

    # Work out the exact device commands up front and refuse anything else
    # before a port is even opened.
    simple = {"info": "info", "help": "help", "stop": "stopscan"}
    if sub in simple and not rest:
        plan = ("simple", simple[sub])
    elif sub == "scan" and len(rest) <= 1 and (not rest or rest[0] in MARAUDER_SCAN_MODES):
        plan = ("scan", rest[0] if rest else "all")
    elif sub == "list" and len(rest) <= 1 and (not rest or rest[0] in MARAUDER_LISTS):
        plan = ("simple", MARAUDER_LISTS[rest[0] if rest else "aps"])
    elif sub == "channel" and len(rest) <= 1:
        if rest:
            if not rest[0].isdigit() or not 1 <= int(rest[0]) <= 14:
                print("Channel must be a number from 1 to 14.")
                return 1
            plan = ("simple", f"channel -s {int(rest[0])}")
        else:
            plan = ("simple", "channel")
    else:
        print(usage)
        return 1

    try:
        path, note = _marauder_port(port)
        if note:
            print(note)
        with MarauderSerial(path) as ser:
            if plan[0] == "scan":
                log = MarauderLog()
                try:
                    print(f"Scanning ({plan[1]}) for {seconds:g}s on {path}. Ctrl+C stops early.")
                    marauder_scan(ser, plan[1], seconds, log)
                    # Show what the board collected, and keep it in the log.
                    for cmd in MARAUDER_LISTS.values():
                        log.write(f"# {cmd}")
                        for line in ser.collect(cmd):
                            print(line)
                            log.write(line)
                finally:
                    log.close()
                print(f"\nSaved to {log.path} (private, mode 600).")
            else:
                for line in ser.collect(plan[1]):
                    print(line)
    except MarauderError as exc:
        print(f"Error: {exc}")
        return 1
    return 0


# ---- Wi-Fi radios and passive scanning ---------------------------------------
# Read only and passive. Radios are found from sysfs (and 'iw dev' when it is
# installed). Scanning uses NetworkManager (nmcli), which a normal user may do
# without root, so no sudoers rule is needed. Nothing here transmits anything
# other than the ordinary probe requests of a managed mode scan. The Flipper
# Wi-Fi dev board is a third source, but only when a Flipper is plugged in AND
# the board answers; with no Flipper on the bus its port is never opened.
SYS_NET = "/sys/class/net"
FLIPPER_RADIO = "flipper-marauder"
MT7921_USB_ID = ("0e8d", "7961")
WIFI_SCAN_SECONDS = 8.0
_IFACE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,15}$")
_MARAUDER_AP_RE = re.compile(r"^\[\d+\]\s*\[CH:\s*(\d+)\]\s*(.*?)\s*(-\d+)?\s*$")


def _wifi_driver_info(iface, base=SYS_NET):
    """(driver, bus, usb_id) for a network interface, from sysfs only."""
    dev = os.path.join(base, iface, "device")
    driver, bus = "", ""
    try:
        driver = os.path.basename(os.readlink(os.path.join(dev, "driver")))
    except OSError:
        pass
    try:
        bus = os.path.basename(os.readlink(os.path.join(dev, "subsystem")))
    except OSError:
        pass
    uevent = read_sysfs(os.path.join(dev, "uevent")) or ""
    fields = dict(line.split("=", 1) for line in uevent.splitlines() if "=" in line)
    driver = driver or fields.get("DRIVER", "")
    usb_id = None
    if "PRODUCT" in fields:  # USB: vendor/product/bcd, hex without leading zeros
        parts = fields["PRODUCT"].split("/")
        if len(parts) >= 2:
            try:
                usb_id = (f"{int(parts[0], 16):04x}", f"{int(parts[1], 16):04x}")
            except ValueError:
                pass
        bus = bus or "usb"
    elif "SDIO_ID" in fields:
        bus = bus or "sdio"
    return driver, bus, usb_id


def classify_wifi_radio(bus, usb_id):
    """'onboard', 'internal-usb' or 'external-usb' from the bus and USB id."""
    if bus == "usb":
        return "internal-usb" if usb_id == MT7921_USB_ID else "external-usb"
    return "onboard"


def parse_iw_dev(text):
    """Interface names from 'iw dev' output."""
    return [m.group(1) for m in re.finditer(r"^\s*Interface\s+(\S+)", text or "", re.M)]


def _iw_dev_names():
    iw = shutil.which("iw") or next(
        (p for p in ("/usr/sbin/iw", "/sbin/iw") if os.access(p, os.X_OK)), None)
    if not iw:
        return []
    try:
        out = subprocess.run([iw, "dev"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_iw_dev(out.stdout) if out.returncode == 0 else []


def detect_wifi_radios(base=SYS_NET, iw_names=None):
    """Wi-Fi radios as [{name, kind, driver, up}], without touching the Flipper."""
    try:
        names = [n for n in sorted(os.listdir(base))
                 if os.path.isdir(os.path.join(base, n, "wireless"))]
    except OSError:
        names = []
    for n in (_iw_dev_names() if iw_names is None else iw_names):
        if n not in names and os.path.isdir(os.path.join(base, n)):
            names.append(n)
    radios = []
    for name in sorted(names):
        driver, bus, usb_id = _wifi_driver_info(name, base)
        flags = read_sysfs(os.path.join(base, name, "flags")) or "0"
        try:
            up = bool(int(flags, 16) & 1)  # IFF_UP
        except ValueError:
            up = False
        radios.append({"name": name, "kind": classify_wifi_radio(bus, usb_id),
                       "driver": driver, "up": up})
    return radios


def _nmcli_split(line):
    """Split one nmcli terse line on unescaped colons."""
    fields, cur, i = [], [], 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and i + 1 < len(line):
            cur.append(line[i + 1])
            i += 2
            continue
        if ch == ":":
            fields.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    fields.append("".join(cur))
    return fields


def wifi_security_label(raw):
    raw = (raw or "").strip()
    if raw in ("", "--"):
        return "Open"
    return "/".join(raw.split())


def parse_nmcli_wifi_list(text, radio):
    """Parse 'nmcli -t -f BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY dev wifi list'.

    NetworkManager reports signal as 0-100, not dBm. It derives that figure
    as 2 * (dBm + 100), so the inverse is used to get an approximate dBm.
    """
    networks = []
    for line in (text or "").splitlines():
        f = _nmcli_split(line)
        if len(f) != 6 or not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", f[0]):
            continue
        try:
            channel = int(f[2])
            freq = int(f[3].split()[0])
            pct = max(0, min(100, int(f[4])))
        except (ValueError, IndexError):
            continue
        networks.append({
            "ssid": f[1], "bssid": f[0].lower(), "channel": channel,
            "freq_mhz": freq, "signal_dbm": round(pct / 2 - 100),
            "security": wifi_security_label(f[5]), "radio": radio,
        })
    return networks


def parse_marauder_aps(lines, radio=FLIPPER_RADIO):
    """Parse Marauder 'list -a' lines such as '[0][CH:6] HomeNet -50'.

    The list carries no BSSID, so that field is empty, and no frequency is
    known for 2.4 GHz channels outside 1-14, so it is derived only for those.
    """
    networks = []
    for line in lines:
        m = _MARAUDER_AP_RE.match(line)
        if not m:
            continue
        channel = int(m.group(1))
        freq = 2407 + 5 * channel if 1 <= channel <= 13 else (2484 if channel == 14 else 0)
        networks.append({
            "ssid": m.group(2), "bssid": "", "channel": channel, "freq_mhz": freq,
            "signal_dbm": int(m.group(3)) if m.group(3) else 0,
            "security": "unknown", "radio": radio,
        })
    return networks


def dedupe_wifi_networks(networks):
    """One entry per (network, radio) pair, keeping the strongest reading."""
    best = {}
    for n in networks:
        key = (n["radio"], n["bssid"] or f"{n['ssid']}|{n['channel']}")
        if key not in best or n["signal_dbm"] > best[key]["signal_dbm"]:
            best[key] = n
    return sorted(best.values(), key=lambda n: n["signal_dbm"], reverse=True)


def scan_wifi_nmcli(iface):
    """Managed mode scan via NetworkManager. Returns (networks, error or None)."""
    nmcli = shutil.which("nmcli")
    if not nmcli:
        return [], "nmcli is not installed"
    cmd = [nmcli, "-t", "-f", "BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY",
           "dev", "wifi", "list", "ifname", iface, "--rescan"]
    err = None
    for rescan in ("yes", "no"):  # NM refuses back to back rescans; fall back to its cache
        try:
            out = subprocess.run(cmd + [rescan], capture_output=True, text=True, timeout=40)
        except (OSError, subprocess.SubprocessError) as exc:
            return [], str(exc)
        if out.returncode == 0:
            return parse_nmcli_wifi_list(out.stdout, iface), None
        err = (out.stderr or out.stdout).strip() or f"nmcli exited {out.returncode}"
    return [], err


class _NullLog:
    def write(self, line):
        pass


def scan_wifi_flipper(seconds=WIFI_SCAN_SECONDS):
    """Access points from a Flipper's Wi-Fi dev board, or None to skip silently.

    Never opens a port unless a Flipper is on the USB bus and the board answers.
    """
    flippers = [d for d in detect_companions() if d["kind"] == "flipper" and d["tty"]]
    if not flippers:
        return None
    path = flippers[0]["tty"]
    if probe_wifi_board(path) != "present":
        return None
    try:
        with MarauderSerial(path) as ser:
            marauder_scan(ser, "all", seconds, _NullLog(), say=lambda _l: None)
            lines = ser.collect(MARAUDER_LISTS["aps"])
    except (MarauderError, OSError):
        return None
    return parse_marauder_aps(lines)


def flipper_board_radio():
    """The Flipper's Wi-Fi dev board as a radio entry, or None.

    Like the scan, this never opens a port unless a Flipper is plugged in and
    the board answers, so people without one see no change at all.
    """
    flippers = [d for d in detect_companions() if d["kind"] == "flipper" and d["tty"]]
    if not flippers or probe_wifi_board(flippers[0]["tty"]) != "present":
        return None
    return {"name": FLIPPER_RADIO, "kind": FLIPPER_RADIO, "driver": "marauder", "up": True}


def collect_wifi_scan(iface=None, say=None):
    """Scan every available radio. Returns the documented JSON structure."""
    radios = detect_wifi_radios()
    networks = []
    for r in radios:
        if iface and r["name"] != iface:
            continue
        found, err = scan_wifi_nmcli(r["name"])
        if err and say:
            say(f"{r['name']}: could not scan ({err})")
        networks += found
    if iface in (None, FLIPPER_RADIO):
        flipper = scan_wifi_flipper()
        if flipper is not None:
            radios.append({"name": FLIPPER_RADIO, "kind": FLIPPER_RADIO,
                           "driver": "marauder", "up": True})
            networks += flipper
    if iface:
        radios = [r for r in radios if r["name"] == iface]
    return {"radios": radios, "networks": dedupe_wifi_networks(networks),
            "scanned_at": time.strftime("%Y-%m-%dT%H:%M:%S")}


def format_wifi_radios(radios):
    if not radios:
        return "No Wi-Fi radios found."
    rows = [f"{'RADIO':<18}{'KIND':<18}{'DRIVER':<12}STATE"]
    for r in radios:
        rows.append(f"{r['name']:<18}{r['kind']:<18}{r['driver'] or '-':<12}"
                    f"{'up' if r['up'] else 'down'}")
    return "\n".join(rows)


def format_wifi_networks(networks):
    if not networks:
        return "No networks found."
    rows = [f"{'SIGNAL':>6}  {'CH':>3}  {'RADIO':<9} {'SECURITY':<14} SSID"]
    for n in sorted(networks, key=lambda n: n["signal_dbm"], reverse=True):
        rows.append(f"{n['signal_dbm']:>6}  {n['channel']:>3}  {n['radio'][:9]:<9} "
                    f"{n['security'][:14]:<14} {n['ssid'] or '(hidden)'}")
    return "\n".join(rows)


def save_wifi_scan(data, directory=None):
    """Write a scan as JSON. Folder 0700, file 0600, never overwrites."""
    directory = directory or CAPTURES_DIR
    os.makedirs(directory, mode=0o700, exist_ok=True)
    stamp = time.strftime("wifi-scan-%Y%m%d-%H%M%S")
    for n in range(100):
        path = os.path.join(directory, stamp + (f"-{n}" if n else "") + ".json")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        return path
    raise OSError("Could not find a free file name in " + directory)


def wifi_command(args):
    usage = (
        "Usage: aiov2_ctl --wifi radios [--json]\n"
        "       aiov2_ctl --wifi scan [--iface wlan0|wlan1] [--json] [--save]\n"
        "Passive only: lists Wi-Fi radios and does a normal managed mode scan.\n"
        "No root needed. --save keeps the scan in ~/aiov2-captures (private)."
    )
    args = list(args)
    as_json = "--json" in args
    save = "--save" in args
    args = [a for a in args if a not in ("--json", "--save")]
    iface = None
    if "--iface" in args:
        i = args.index("--iface")
        if i + 1 >= len(args) or not (
                _IFACE_RE.match(args[i + 1]) or args[i + 1] == FLIPPER_RADIO):
            print(usage)
            return 1
        iface = args[i + 1]
        del args[i:i + 2]
    if len(args) != 1 or args[0] not in ("radios", "scan") or (
            args[0] == "radios" and (iface or save)):
        print(usage)
        return 1

    if args[0] == "radios":
        radios = detect_wifi_radios()
        board = flipper_board_radio()
        if board:
            radios.append(board)
        if as_json:
            print(json.dumps({"radios": radios}, indent=2))
        else:
            print(format_wifi_radios(radios))
        return 0

    known = [r["name"] for r in detect_wifi_radios()]
    if iface and iface not in known + [FLIPPER_RADIO]:
        print(f"No such Wi-Fi radio: {iface}. Found: {', '.join(known) or 'none'}.",
              file=sys.stderr)
        return 1
    data = collect_wifi_scan(iface, say=lambda m: print(m, file=sys.stderr))
    if as_json:
        print(json.dumps(data, indent=2))
    else:
        print(format_wifi_radios(data["radios"]))
        print()
        print(format_wifi_networks(data["networks"]))
    if save:
        try:
            path = save_wifi_scan(data)
        except OSError as exc:
            print(f"Could not save: {exc}", file=sys.stderr)
            return 1
        print(f"Saved to {path} (private, mode 600).", file=sys.stderr if as_json else sys.stdout)
    return 0


# ---- Wired network: link, neighbours, passive listening, and an opt-in look around your own LAN ------------------
# Passive first. `status` and `neighbors` only read. `listen` opens a raw socket and just listens for the
# announcements hosts make on their own (ARP, mDNS, DHCP, LLDP), so it needs root but sends nothing.
# `sweep` and `ports` are active (they send ARP requests or open TCP connections), so they need --yes, only
# work on private address ranges of an interface this machine is on, and are rate limited. Nothing here attacks,
# spoofs, guesses passwords or goes beyond your own subnet.
import ipaddress
import struct

NET_PRIVATE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")]
NET_SWEEP_LIMIT = 1024            # hosts: a /22 at most
NET_SWEEP_RATE = 100              # ARP requests per second
NET_PORT_LIMIT = 200
NET_COMMON_PORTS = (21, 22, 23, 25, 53, 80, 110, 139, 143, 443, 445, 554, 631, 1883, 3389, 5900, 8000, 8080, 8443, 9100)
OUI_PATH = "/usr/share/ieee-data/oui.txt"
_OUI = {}
MAKERS_PATH = None                # the bundled maker list; None means ops_agent/data/macmakers.tsv.gz
_MACMAKERS = {}


def is_private_ip(text):
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    return ip.version == 4 and any(ip in n for n in NET_PRIVATE)


def ethernet_interfaces(base=SYS_NET):
    """Names of real wired interfaces: ethernet type, not wireless, not virtual (docker, bridges, tunnels)."""
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        path = os.path.join(base, name)
        if read_sysfs(os.path.join(path, "type")) != "1" or os.path.isdir(os.path.join(path, "wireless")):
            continue
        try:
            target = os.path.realpath(path)
        except OSError:
            continue
        if "/devices/virtual/" in target:
            continue
        out.append(name)
    return out


def link_info(name, base=SYS_NET):
    """Link facts for one interface from sysfs: up or down, carrier, speed, duplex, address and driver."""
    path = os.path.join(base, name)
    carrier = read_sysfs(os.path.join(path, "carrier")) == "1"
    speed = read_sysfs(os.path.join(path, "speed"))
    try:
        speed = int(speed) if speed and int(speed) > 0 else None
    except ValueError:
        speed = None
    driver = ""
    try:
        driver = os.path.basename(os.readlink(os.path.join(path, "device", "driver")))
    except OSError:
        pass
    return {"name": name, "state": read_sysfs(os.path.join(path, "operstate")) or "unknown", "carrier": carrier,
            "speed_mbps": speed if carrier else None, "duplex": read_sysfs(os.path.join(path, "duplex")) if carrier else None,
            "mac": read_sysfs(os.path.join(path, "address")) or "", "driver": driver}


def parse_ip_addr4(text):
    """[(address, prefix length)] from `ip -4 -o addr show dev X`."""
    out = []
    for line in (text or "").splitlines():
        m = re.search(r"\binet (\d+\.\d+\.\d+\.\d+)/(\d+)", line)
        if m:
            out.append((m.group(1), int(m.group(2))))
    return out


def parse_ip_neigh(text):
    """[{ip, mac, state, dev}] from `ip -4 neigh`, skipping entries with no address."""
    out = []
    for line in (text or "").splitlines():
        parts = line.split()
        if not parts or not re.match(r"^\d+\.\d+\.\d+\.\d+$", parts[0]):
            continue
        mac = parts[parts.index("lladdr") + 1] if "lladdr" in parts and parts.index("lladdr") + 1 < len(parts) else ""
        dev = parts[parts.index("dev") + 1] if "dev" in parts and parts.index("dev") + 1 < len(parts) else ""
        if mac:
            out.append({"ip": parts[0], "mac": mac.lower(), "state": parts[-1], "dev": dev})
    return out


def _macmakers():
    """The ops_agent maker list module (whole IEEE blocks: MA-L, MA-M, MA-S), or None if it cannot be found."""
    if "mod" not in _MACMAKERS:
        _MACMAKERS["mod"] = _ops_agent_module("macmakers")
    return _MACMAKERS["mod"]


def oui_vendor(mac, path=OUI_PATH):
    """The maker of a network card from its address, or ''. Tries the bundled IEEE list's 36, 28 and then
    24-bit blocks (falling back to the system list on a miss); a non-default path reads that
    oui.txt alone."""
    mk = _macmakers() if path == OUI_PATH else None
    if mk is not None:
        try:
            return mk.lookup(mac, path=MAKERS_PATH or mk.MAKERS)
        except Exception:
            pass
    if not isinstance(mac, str):
        return ""
    key = re.sub(r"[:.-]", "", mac.strip().lower())
    if not re.fullmatch(r"[0-9a-f]{12}", key) or int(key[:2], 16) & 3 or key == "000000000000":
        return ""
    if path not in _OUI:
        table = {}
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = re.match(r"^([0-9A-F]{2})-([0-9A-F]{2})-([0-9A-F]{2})\s+\(hex\)\s+(.+)$", line)
                    if m:
                        table["".join(m.groups()[:3]).lower()] = m.group(4).strip()
        except OSError:
            pass
        _OUI[path] = table
    name = _OUI[path].get(key[:6], "")
    return "" if name == "IEEE Registration Authority" else name


def _mac(b):
    return ":".join(f"{x:02x}" for x in b)


def _dns_name(data, off, depth=0):
    """A DNS name starting at `off`, following compression pointers a few times. (name, next offset)."""
    labels, jumped, end = [], False, off
    for _ in range(40):
        if off >= len(data):
            return ".".join(labels), end
        n = data[off]
        if n == 0:
            return ".".join(labels), (end if jumped else off + 1)
        if n & 0xC0 == 0xC0 and off + 1 < len(data) and depth < 4:
            ptr = ((n & 0x3F) << 8) | data[off + 1]
            if not jumped:
                end = off + 2
            jumped = True
            off = ptr
            depth += 1
            continue
        labels.append(data[off + 1:off + 1 + n].decode("ascii", "replace"))
        off += 1 + n
    return ".".join(labels), end


def parse_frame(raw):
    """What a captured Ethernet frame tells us about a host, as {mac, ip, name, proto}, or None.

    Understands ARP, LLDP, mDNS (names the host announces) and DHCP (the host's own name for itself)."""
    if len(raw) < 14:
        return None
    src, ethertype = _mac(raw[6:12]), struct.unpack("!H", raw[12:14])[0]
    body = raw[14:]
    if ethertype == 0x0806 and len(body) >= 28:
        op = struct.unpack("!H", body[6:8])[0]
        sip = ".".join(str(b) for b in body[14:18])
        if sip != "0.0.0.0":
            return {"mac": _mac(body[8:14]), "ip": sip, "name": "", "proto": "arp" if op in (1, 2) else "arp?"}
        return None
    if ethertype == 0x88CC:
        name, pos = "", 0
        while pos + 2 <= len(body):
            head = struct.unpack("!H", body[pos:pos + 2])[0]
            kind, length = head >> 9, head & 0x1FF
            if kind == 0:
                break
            if kind == 5:
                name = body[pos + 2:pos + 2 + length].decode("ascii", "replace")
            pos += 2 + length
        return {"mac": src, "ip": "", "name": name, "proto": "lldp"}
    if ethertype == 0x0800 and len(body) >= 20:
        ihl = (body[0] & 0x0F) * 4
        proto, sip = body[9], ".".join(str(b) for b in body[12:16])
        if proto == 17 and len(body) >= ihl + 8:
            sport, dport = struct.unpack("!HH", body[ihl:ihl + 4])
            payload = body[ihl + 8:]
            if 5353 in (sport, dport) and len(payload) >= 12:
                qd, an = struct.unpack("!HH", payload[4:8])
                off = 12
                name = ""
                for _ in range(qd):
                    name, off = _dns_name(payload, off)
                    off += 4
                if an and not name:
                    name, off = _dns_name(payload, off)
                if an:
                    n2, _off = _dns_name(payload, 12) if qd == 0 else (name, off)
                    name = n2 or name
                return {"mac": src, "ip": sip, "name": name if an else "", "proto": "mdns"}
            if 68 in (sport, dport) and len(payload) >= 240 and payload[236:240] == b"\x63\x82\x53\x63":
                opts, pos, host = payload[240:], 0, ""
                while pos + 2 <= len(opts) and opts[pos] != 255:
                    if opts[pos] == 0:
                        pos += 1
                        continue
                    code, length = opts[pos], opts[pos + 1]
                    if code == 12:
                        host = opts[pos + 2:pos + 2 + length].decode("ascii", "replace")
                    pos += 2 + length
                return {"mac": src, "ip": sip if sip != "0.0.0.0" else "", "name": host, "proto": "dhcp"}
        if sip != "0.0.0.0":
            return {"mac": src, "ip": sip, "name": "", "proto": "ip"}
    return None


class HostTable:
    """Hosts seen on the wire, one per MAC address, with everything learned about each."""

    def __init__(self, own_macs=()):
        self.hosts, self.own = {}, {m.lower() for m in own_macs}

    def see(self, obs, now=None):
        if not obs or not obs.get("mac") or obs["mac"] in self.own or obs["mac"] == "ff:ff:ff:ff:ff:ff":
            return
        h = self.hosts.setdefault(obs["mac"], {"mac": obs["mac"], "ips": [], "names": [], "protos": [], "count": 0})
        h["count"] += 1
        h["seen"] = now if now is not None else time.time()
        for key, field in (("ip", "ips"), ("name", "names"), ("proto", "protos")):
            val = obs.get(key)
            if val and val not in h[field]:
                h[field].append(val)

    def rows(self):
        out = []
        for h in self.hosts.values():
            out.append({"mac": h["mac"], "ip": ", ".join(h["ips"]), "name": ", ".join(h["names"]),
                        "via": ", ".join(h["protos"]), "packets": h["count"], "vendor": oui_vendor(h["mac"])})
        return sorted(out, key=lambda r: (ipaddress.ip_address(r["ip"].split(", ")[0]) if r["ip"] else ipaddress.ip_address("255.255.255.255"), r["mac"]))


def sweep_targets(address, prefix, limit=NET_SWEEP_LIMIT):
    """The host addresses an ARP sweep of this subnet would ask about, or [] when it is not allowed:
    only private ranges, at most `limit` hosts, never our own address."""
    if not is_private_ip(address):
        return []
    net = ipaddress.ip_network(f"{address}/{prefix}", strict=False)
    if net.num_addresses - 2 > limit or net.prefixlen < 16:
        return []
    return [str(h) for h in net.hosts() if str(h) != address]


def arp_request(src_mac, src_ip, target_ip):
    """A raw ARP 'who has' frame, the same thing any computer sends before talking to a neighbour."""
    mac = bytes(int(x, 16) for x in src_mac.split(":"))
    return (b"\xff" * 6 + mac + b"\x08\x06" + struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1) + mac +
            socket.inet_aton(src_ip) + b"\x00" * 6 + socket.inet_aton(target_ip))


def parse_ports(text):
    """A sorted list of ports from '22,80,8000-8010', or None when it is not valid or too long."""
    ports = set()
    try:
        for part in (text or "").split(","):
            part = part.strip()
            if "-" in part:
                a, b = (int(x) for x in part.split("-", 1))
                ports.update(range(a, b + 1))
            elif part:
                ports.add(int(part))
    except ValueError:
        return None
    if not ports or min(ports) < 1 or max(ports) > 65535 or len(ports) > NET_PORT_LIMIT:
        return None
    return sorted(ports)


def host_in_our_subnets(host, subnets):
    """True only when `host` is a private address inside one of our own interface subnets."""
    if not is_private_ip(host):
        return False
    ip = ipaddress.ip_address(host)
    return any(ip in net for net in subnets)


def _net_iface_addrs(name):
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "dev", name], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_ip_addr4(out)


def net_status():
    """Every wired interface: link, speed, addresses, and a plain next step when there is no cable."""
    rows = []
    for name in ethernet_interfaces():
        info = link_info(name)
        info["addresses"] = [f"{a}/{p}" for a, p in _net_iface_addrs(name)]
        info["hint"] = "" if info["carrier"] else "No link. Plug a cable into the port and check the switch or router is on."
        rows.append(info)
    return rows


def net_neighbors(dev=None):
    try:
        out = subprocess.run(["ip", "-4", "neigh"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = parse_ip_neigh(out)
    for r in rows:
        r["vendor"] = oui_vendor(r["mac"])
    return [r for r in rows if not dev or r["dev"] == dev]


def _pick_iface(iface):
    names = ethernet_interfaces()
    if iface:
        if iface not in names:
            raise OSError(f"{iface} is not a wired interface. Found: {', '.join(names) or 'none'}.")
        return iface
    for name in names:
        if link_info(name)["carrier"]:
            return name
    raise OSError("No wired interface has a link. Plug in a cable (or pass --iface).")


def net_listen(iface, seconds, say=print):
    """Listen without sending anything and return the hosts that announced themselves. Needs root."""
    try:
        sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(0x0003))
    except PermissionError:
        raise OSError("Listening needs root: run it as 'sudo aiov2_ctl --net listen'.")
    own = [link_info(iface)["mac"]]
    table = HostTable(own)
    try:
        sock.bind((iface, 0))
        sock.settimeout(0.5)
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                raw = sock.recv(2048)
            except socket.timeout:
                continue
            table.see(parse_frame(raw))
    finally:
        sock.close()
    return table.rows()


def net_sweep(iface, say=print):
    """Ask every address on our own subnet 'who has it?' with ARP, at a gentle rate, and return who answers."""
    addrs = _net_iface_addrs(iface)
    if not addrs:
        raise OSError(f"{iface} has no IPv4 address yet, so there is nothing to sweep.")
    address, prefix = addrs[0]
    targets = sweep_targets(address, prefix)
    if not targets:
        raise OSError(f"{address}/{prefix} is not a private subnet of 1022 hosts or fewer, so it is not swept.")
    mac = link_info(iface)["mac"]
    try:
        sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(0x0003))
    except PermissionError:
        raise OSError("Sweeping needs root: run it as 'sudo aiov2_ctl --net sweep --yes'.")
    table = HostTable([mac])
    try:
        sock.bind((iface, 0))
        sock.settimeout(0.05)
        for i, target in enumerate(targets):
            sock.send(arp_request(mac, address, target))
            deadline = time.monotonic() + 1.0 / NET_SWEEP_RATE
            while time.monotonic() < deadline:
                try:
                    obs = parse_frame(sock.recv(2048))
                except socket.timeout:
                    break
                if obs and obs["proto"] == "arp" and obs["ip"] in targets:
                    table.see(obs)
        end = time.monotonic() + 2.0                      # let the stragglers answer
        while time.monotonic() < end:
            try:
                obs = parse_frame(sock.recv(2048))
            except socket.timeout:
                continue
            if obs and obs["proto"] == "arp" and obs["ip"] in targets:
                table.see(obs)
    finally:
        sock.close()
    return table.rows()


def net_ports(host, ports):
    """Which of `ports` accept a normal TCP connection on a host in our own subnet. Needs no root."""
    from concurrent.futures import ThreadPoolExecutor

    def probe(port):
        try:
            with socket.create_connection((host, port), timeout=0.6):
                return port
        except OSError:
            return None
    with ThreadPoolExecutor(max_workers=16) as pool:
        return [p for p in pool.map(probe, ports) if p]


def net_command(args):
    usage = (
        "Usage: aiov2_ctl --net status [--json]\n"
        "       aiov2_ctl --net neighbors [--json]\n"
        "       aiov2_ctl --net listen [--iface eth0] [--seconds 30] [--json]   (passive, needs root)\n"
        "       aiov2_ctl --net sweep [--iface eth0] --yes [--json]             (active ARP sweep of your own subnet, needs root)\n"
        "       aiov2_ctl --net ports HOST [--ports 22,80,443] --yes [--json]  (TCP connect check of one host on your subnet)\n"
        "Passive by default. sweep and ports send traffic, so they need --yes and only work on private addresses\n"
        "of a network this machine is on. Nothing here attacks, spoofs or guesses passwords."
    )
    args = list(args)
    as_json = "--json" in args
    yes = "--yes" in args
    args = [a for a in args if a not in ("--json", "--yes")]

    def take(flag, default=None):
        if flag in args:
            i = args.index(flag)
            if i + 1 >= len(args):
                raise ValueError(flag)
            value = args[i + 1]
            del args[i:i + 2]
            return value
        return default
    try:
        iface, seconds, port_text = take("--iface"), take("--seconds", "30"), take("--ports")
        seconds = float(seconds)
    except ValueError:
        print(usage)
        return 1
    if not args or args[0] not in ("status", "neighbors", "listen", "sweep", "ports") or not 1 <= seconds <= 600:
        print(usage)
        return 1
    sub, rest = args[0], args[1:]

    def show(rows, header, empty):
        if as_json:
            print(json.dumps(rows, indent=2))
        elif not rows:
            print(empty)
        else:
            print(header)
            for r in rows:
                print("  " + "  ".join(f"{v}" for v in r.values() if v not in ("", None)))

    try:
        if sub == "status" and not rest:
            rows = net_status()
            if as_json:
                print(json.dumps({"interfaces": rows}, indent=2))
            elif not rows:
                print("No wired network interface found.")
            for r in ([] if as_json else rows):
                speed = f", {r['speed_mbps']} Mbit/s {r['duplex'] or ''}".rstrip() if r["speed_mbps"] else ""
                print(f"{r['name']}: {'link up' if r['carrier'] else 'no link'}{speed}  {', '.join(r['addresses']) or 'no address'}  ({r['driver'] or 'unknown driver'})")
                if r["hint"]:
                    print(f"  {r['hint']}")
            return 0
        if sub == "neighbors" and not rest:
            show(net_neighbors(), "Neighbours the system already knows (nothing was sent):", "No neighbours known yet.")
            return 0
        if sub == "listen" and not rest:
            name = _pick_iface(iface)
            print(f"Listening on {name} for {seconds:g}s. Nothing is sent.", file=sys.stderr if as_json else sys.stdout)
            show(net_listen(name, seconds), "Hosts that announced themselves:", "Nobody announced themselves in that time.")
            return 0
        if sub == "sweep" and not rest:
            if not yes:
                print("A sweep asks every address on your subnet who it is. Add --yes if this is your own network.")
                return 1
            name = _pick_iface(iface)
            print(f"Sweeping the subnet on {name} (about {NET_SWEEP_RATE} requests a second)...", file=sys.stderr if as_json else sys.stdout)
            show(net_sweep(name), "Hosts that answered:", "Nobody answered.")
            return 0
        if sub == "ports" and len(rest) == 1:
            if not yes:
                print("A port check opens a TCP connection to each port. Add --yes if this is your own network.")
                return 1
            ports = parse_ports(port_text) if port_text else list(NET_COMMON_PORTS)
            if ports is None:
                print(f"--ports must be numbers from 1 to 65535, at most {NET_PORT_LIMIT} of them.")
                return 1
            subnets = [ipaddress.ip_network(f"{a}/{p}", strict=False) for n in ethernet_interfaces() for a, p in _net_iface_addrs(n)]
            if not host_in_our_subnets(rest[0], subnets):
                print(f"{rest[0]} is not a private address on a wired network this machine is on, so it is not checked.")
                return 1
            found = net_ports(rest[0], ports)
            if as_json:
                print(json.dumps({"host": rest[0], "open": found, "checked": len(ports)}, indent=2))
            else:
                print(f"{rest[0]}: {len(found)} of {len(ports)} ports open" + (": " + ", ".join(map(str, found)) if found else ""))
            return 0
    except OSError as exc:
        print(f"Error: {exc}")
        return 1
    print(usage)
    return 1


# ---- Wi-Fi monitor mode, for Sense -------------------------------------------
# Passive only: the radio is put in monitor mode, every frame it hears is read
# for its signal strength and who sent it, and nothing is ever transmitted.
# The radio is always put back (managed, NetworkManager in charge again) when
# this stops, however it stops. Needs root and the 'iw' package.
MONITOR_IFACE = "wlan1"
MONITOR_CHANNELS = tuple(range(1, 14)) + (36, 40, 44, 48, 149, 153, 157, 161, 165)
MONITOR_SECONDS = 3600
MONITOR_LINKS_PER_SECOND = 8          # senders reported in full (every reading) each second: the busiest
MONITOR_BRIEF_LINKS = 56              # further senders reported as just [frames, average], so none simply vanishes
_MAC_RE = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
SYSTEM_PACKAGES = {"iw": "/usr/sbin/iw"}      # apt package -> a file it provides


def radiotap_info(raw):
    """(signal_dbm or None, bad_checksum, header_length) from a radiotap header, or None if it is not one."""
    got = radiotap_fields(raw)
    return got[:3] if got else None


def radiotap_fields(raw):
    """(signal_dbm or None, bad_checksum, header_length, freq_mhz or None) from a radiotap header, or None."""
    if len(raw) < 8 or raw[0] != 0:
        return None
    length = struct.unpack_from("<H", raw, 2)[0]
    if length < 8 or length > len(raw):
        return None
    present = struct.unpack_from("<I", raw, 4)[0]
    pos, word = 8, present
    while word & 0x80000000:
        if pos + 4 > length:
            return None
        word = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
    flags, signal, freq = 0, None, None
    for bit, (align, size) in enumerate(((8, 8), (1, 1), (1, 1), (2, 4), (2, 2), (1, 1))):
        if not present & (1 << bit):
            continue
        pos = (pos + align - 1) // align * align
        if pos + size > length:
            return None
        if bit == 1:
            flags = raw[pos]
        elif bit == 3:
            freq = struct.unpack_from("<H", raw, pos)[0]
        elif bit == 5:
            signal = struct.unpack_from("<b", raw, pos)[0]
        pos += size
    return signal, bool(flags & 0x40), length, freq


def monitor_frame(raw):
    """(transmitter MAC, signal dBm) for a good frame that carries both, else None."""
    info = radiotap_info(raw)
    if not info or info[0] is None or info[1]:
        return None
    signal, _bad, off = info
    if not -120 <= signal < 0 or len(raw) < off + 16:
        return None
    if (raw[off] >> 2) & 3 == 1:               # control frames mostly lack a transmitter address
        return None
    mac = raw[off + 10:off + 16]
    if mac[0] & 1:                             # a transmitter is never a group address
        return None
    return ":".join(f"{b:02x}" for b in mac), signal


MONITOR_READINGS_PER_LINK = 40


def monitor_summary(seen, now, only=None):
    """One second of readings as a record the Sense page can read.

    `seen` holds (mac, dbm) pairs, or (mac, dbm, time) triples. With times, each sender also gets its individual
    readings as [seconds before the end of the record, dbm], so Sense can follow the signal frame by frame.

    The busiest senders are reported in full. A quiet one used to be left out altogether, so an access point
    chosen to be watched could seem not to be heard while it was. Now the next busiest are still listed, as
    frames and average only, and `only` (one sender's address) is always reported in full when it was heard."""
    per, timed = {}, {}
    for item in seen:
        mac, dbm = item[0], item[1]
        per.setdefault(mac, []).append(dbm)
        if len(item) > 2:
            timed.setdefault(mac, []).append([round(item[2] - now, 2), dbm])
    ranked = sorted(per.items(), key=lambda kv: -len(kv[1]))
    links = ranked[:MONITOR_LINKS_PER_SECOND + MONITOR_BRIEF_LINKS]
    full = {m for m, _v in ranked[:MONITOR_LINKS_PER_SECOND]}
    if only and only in per:
        full.add(only)
        if only not in dict(links):
            links.append((only, per[only]))
    out = {}
    for m, v in links:
        entry = [len(v), round(mean(v), 1)]
        if m in timed and m in full:
            readings = timed[m]
            step = max(1, len(readings) // MONITOR_READINGS_PER_LINK)
            entry.append(readings[::step][:MONITOR_READINGS_PER_LINK])
        out[m] = entry
    return {
        "t": round(now, 2),
        "frames": len(seen),
        "rssi": round(mean(item[1] for item in seen), 1) if seen else None,
        "links": out,
    }


def _tool(name):
    return shutil.which(name) or shutil.which(name, path="/usr/sbin:/sbin:/usr/bin:/bin")


def _monitor_cmd(*cmd, check=True):
    return subprocess.run(list(cmd), check=check, capture_output=True, text=True, timeout=15)


def monitor_restore(iface):
    """Put the radio back the way NetworkManager expects it. Safe to run any time."""
    ip, iw = _tool("ip"), _tool("iw")
    if iw and ip:
        _monitor_cmd(ip, "link", "set", iface, "down", check=False)
        _monitor_cmd(iw, "dev", iface, "set", "type", "managed", check=False)
        _monitor_cmd(ip, "link", "set", iface, "up", check=False)
    if _tool("nmcli"):
        _monitor_cmd("nmcli", "device", "set", iface, "managed", "yes", check=False)


_RADIO_OWNED = {}                    # iface -> lock held by this process for as long as it listens


def own_radio(iface, acquire=None):
    """Make this process the one listener on a radio, or refuse. Survey and Sense both put the internal radio
    into monitor mode; two at once fought over its channel and one's clean-up pulled the radio from under the
    other. The claim is a lock held until this process ends, however it ends, so a crash never leaves the radio
    claimed."""
    if iface in _RADIO_OWNED:
        return _RADIO_OWNED[iface]
    try:
        _RADIO_OWNED[iface] = (acquire or acquire_device_lock)(f"radio-{iface}", wait=0)
    except DeviceBusy:
        raise OSError(f"{iface} is already listening for something else (Survey or Sense). Stop that first.")
    return _RADIO_OWNED[iface]


def monitor_check(iface):
    """Refuse before touching anything: needs iw, a real Wi-Fi interface, one that is not connected, and one
    that nothing else is already listening on."""
    iw, ip = _tool("iw"), _tool("ip")
    if not iw or not ip:
        raise OSError("'iw' is not installed. Run: sudo aiov2_ctl --install   (or: sudo apt install iw)")
    if not _IFACE_RE.match(iface) or not os.path.isdir(os.path.join(SYS_NET, iface, "wireless")):
        raise OSError(f"{iface} is not a Wi-Fi interface on this machine.")
    link = _monitor_cmd(iw, "dev", iface, "link", check=False).stdout
    if "Connected to" in link:
        raise OSError(f"{iface} is connected to a network. Disconnect it first; monitor mode would drop that connection.")
    own_radio(iface)


def monitor_setup(iface, channel):
    """Put the radio in monitor mode on a channel and return a raw socket reading it. The caller must restore."""
    iw, ip = _tool("iw"), _tool("ip")
    if _tool("nmcli"):
        _monitor_cmd("nmcli", "device", "set", iface, "managed", "no", check=False)
    _monitor_cmd(ip, "link", "set", iface, "down")
    _monitor_cmd(iw, "dev", iface, "set", "type", "monitor")
    _monitor_cmd(ip, "link", "set", iface, "up")
    _monitor_cmd(iw, "dev", iface, "set", "channel", str(channel))
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(0x0003))
    sock.bind((iface, 0))
    sock.settimeout(0.25)
    return sock


def monitor_run(iface, channel, seconds, emit, only=None):
    """Listen on one channel for `seconds`, calling emit(record) every second. Restores the radio afterwards.
    `only` is one sender's address that is always reported in full when heard."""
    import signal
    if os.geteuid() != 0:
        raise OSError("Monitor mode needs root: run it as 'sudo aiov2_ctl --wifi-listen'.")
    monitor_check(iface)

    def stop(_sig, _frm):
        raise KeyboardInterrupt
    old = signal.signal(signal.SIGTERM, stop)
    sock = None
    try:
        sock = monitor_setup(iface, channel)
        end = time.monotonic() + seconds
        bucket_end, seen = time.monotonic() + 1.0, []
        while time.monotonic() < end:
            try:
                got = monitor_frame(sock.recv(4096))
                if got:
                    seen.append(got + (time.time(),))
            except socket.timeout:
                pass
            if time.monotonic() >= bucket_end:
                emit(monitor_summary(seen, time.time(), only))
                bucket_end, seen = bucket_end + 1.0, []
    except KeyboardInterrupt:
        pass
    except subprocess.CalledProcessError as exc:
        raise OSError(f"Could not set {iface} up for monitoring: {(exc.stderr or '').strip() or exc}")
    finally:
        if sock:
            sock.close()
        monitor_restore(iface)
        signal.signal(signal.SIGTERM, old)


def monitor_command(args):
    usage = (
        "Usage: aiov2_ctl --wifi-listen [--iface wlan1] [--channel 6] [--seconds 3600] [--only aa:bb:cc:dd:ee:ff|-] [--json]   (passive, needs root)\n"
        "       aiov2_ctl --wifi-listen --restore [--iface wlan1]                                  (put the radio back to normal)\n"
        "Listens to the Wi-Fi traffic in the air on one channel and reports its signal strength once a second.\n"
        "--only names one sender that is always reported in full; '--only -' reads that address from standard input.\n"
        "Never transmits. The radio is returned to normal mode when it stops."
    )
    args = list(args)
    as_json, restore = "--json" in args, "--restore" in args
    args = [a for a in args if a not in ("--json", "--restore")]
    opts = {"--iface": MONITOR_IFACE, "--channel": "6", "--seconds": str(MONITOR_SECONDS), "--only": ""}
    while args:
        if args[0] not in opts or len(args) < 2:
            print(usage)
            return 1
        opts[args[0]] = args[1]
        del args[:2]
    try:
        channel, seconds = int(opts["--channel"]), float(opts["--seconds"])
    except ValueError:
        print(usage)
        return 1
    iface = opts["--iface"]
    if channel not in MONITOR_CHANNELS or not 1 <= seconds <= MONITOR_SECONDS or not _IFACE_RE.match(iface):
        print(usage)
        return 1
    only = opts["--only"]
    if only == "-" and not restore:
        # The address comes on standard input, not as an argument: the password-free sudo rules list every allowed
        # command word for word, and an address cannot be one of a fixed list. It is only ever compared with the
        # addresses heard, and anything that is not exactly an address is refused.
        only = sys.stdin.readline(64).strip()
        if not only:
            print(usage)
            return 1
    only = only.lower() if only != "-" else ""
    if only and not _MAC_RE.match(only):
        print(usage)
        return 1
    try:
        if restore:
            if os.geteuid() != 0:
                raise OSError("Restoring needs root: run it as 'sudo aiov2_ctl --wifi-listen --restore'.")
            monitor_restore(iface)
            print(f"{iface} put back to normal.")
            return 0

        def emit(rec):
            if as_json:
                print(json.dumps(rec), flush=True)
            else:
                print(f"{rec['frames']:4d} frames  {rec['rssi'] if rec['rssi'] is not None else '--':>6} dBm  {len(rec['links'])} senders", flush=True)
        if only:
            monitor_run(iface, channel, seconds, emit, only=only)
        else:
            monitor_run(iface, channel, seconds, emit)
        return 0
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


# ---- Passive survey: access points, stations, probes, deauth floods and channel use ---------------------------
# Listens only. Hops between channels, reads the 802.11 headers of what it hears and keeps tables. The optional
# capture file holds radiotap frames with the payload of data frames cut off (headers only), private to the user.
SURVEY_BANDS = {"2g": tuple(range(1, 14)), "5g": (36, 40, 44, 48, 149, 153, 157, 161, 165),
                "all": tuple(range(1, 14)) + (36, 40, 44, 48, 149, 153, 157, 161, 165)}
SURVEY_DWELL = 0.5
SURVEY_EVERY = 2.0
SURVEY_ROWS = 150
DEAUTH_WINDOW, DEAUTH_ALERT = 5.0, 10
_SURVEY_SUBTYPES = {8: "beacon", 5: "proberesp", 4: "probereq", 12: "deauth", 10: "disassoc"}


def freq_to_channel(freq):
    if not freq:
        return None
    if freq == 2484:
        return 14
    if 2412 <= freq <= 2472:
        return (freq - 2407) // 5
    if 5000 <= freq <= 5900:
        return (freq - 5000) // 5
    return None


def _mac(b):
    return ":".join(f"{x:02x}" for x in b)


def _ies(buf):
    """{element id: first body} for a run of information elements (stops quietly at anything malformed)."""
    out, pos = {}, 0
    while pos + 2 <= len(buf):
        eid, n = buf[pos], buf[pos + 1]
        if pos + 2 + n > len(buf):
            break
        out.setdefault(eid, buf[pos + 2:pos + 2 + n])
        if eid == 221 and n >= 4 and buf[pos + 2:pos + 6] == b"\x00\x50\xf2\x01":
            out.setdefault("wpa", True)
        if eid == 221 and n >= 4 and buf[pos + 2:pos + 6] == b"\x00\x50\xf2\x04":
            out.setdefault("wps", True)     # Wi-Fi Protected Setup information element
        pos += 2 + n
    return out


def security_of(capability, ies):
    rsn = ies.get(48)
    if rsn is not None:
        akms = set()
        try:
            pos = 2 + 4
            pairs = struct.unpack_from("<H", rsn, pos)[0]
            pos += 2 + 4 * pairs
            count = struct.unpack_from("<H", rsn, pos)[0]
            pos += 2
            for _ in range(count):
                if rsn[pos:pos + 3] == b"\x00\x0f\xac":
                    akms.add(rsn[pos + 3])
                pos += 4
        except (struct.error, IndexError):
            pass
        if akms & {1, 5, 11, 12}:
            return "WPA3-Enterprise" if 8 in akms else "WPA2-Enterprise"
        if 18 in akms and not akms & {2, 8}:
            return "OWE"
        if 8 in akms:
            return "WPA3" if not akms & {2, 6} else "WPA2/WPA3"
        return "WPA2"
    if ies.get("wpa"):
        return "WPA"
    return "WEP" if capability & 0x10 else "Open"


def parse_dot11(raw, off):
    """What a frame says about who is around, or None. Never reads past the header unless it must.

    Every result that names a sender carries "tx", the transmitter address (address 2). The signal strength in
    the radiotap header was measured on that transmitter's frame, so it belongs to "tx" and to nobody else: an
    access point's frame to a station says nothing about how strongly the station is heard."""
    if len(raw) < off + 16:
        return None
    fc0, fc1 = raw[off], raw[off + 1]
    ftype, sub = (fc0 >> 2) & 3, fc0 >> 4
    a1, a2 = raw[off + 4:off + 10], raw[off + 10:off + 16]
    if ftype == 1:
        # Request to send, block ack and block ack request name both ends. Which one is the access point is
        # decided later, from the access points already heard.
        if sub in (8, 9, 11) and not a1[0] & 1 and not a2[0] & 1:
            return {"kind": "pair", "a": _mac(a1), "b": _mac(a2), "tx": _mac(a2)}
        return None
    if len(raw) < off + 24:
        return None
    a3 = raw[off + 16:off + 22]
    if ftype == 0:
        kind = _SURVEY_SUBTYPES.get(sub)
        if kind in ("beacon", "proberesp"):
            if len(raw) < off + 36 or a2[0] & 1:
                return None
            cap = struct.unpack_from("<H", raw, off + 34)[0]
            ies = _ies(raw[off + 36:])
            ssid = ies.get(0, b"")
            ssid = "" if ssid and not any(ssid) else ssid.decode("utf-8", "replace")
            ch = ies.get(3)[0] if ies.get(3) else (ies.get(61)[0] if ies.get(61) else None)
            return {"kind": kind, "bssid": _mac(a3), "ssid": ssid, "channel": ch, "security": security_of(cap, ies),
                    "wps": bool(ies.get("wps")), "tx": _mac(a2)}
        if kind == "probereq":
            if a2[0] & 1:
                return None
            ssid = _ies(raw[off + 24:]).get(0, b"")
            return {"kind": kind, "sta": _mac(a2), "ssid": ssid.decode("utf-8", "replace") if ssid and any(ssid) else "",
                    "tx": _mac(a2)}
        if kind in ("deauth", "disassoc"):
            return {"kind": kind, "src": _mac(a2), "dst": _mac(a1), "bssid": _mac(a3)}
        if sub in (0, 1, 2, 3, 11, 13) and not a1[0] & 1 and not a2[0] & 1 and not a3[0] & 1:
            # Association, reassociation, authentication and action frames: whichever end is the BSSID is the
            # access point, the other is a device talking to it.
            if a3 == a2:
                return {"kind": "data", "bssid": _mac(a3), "sta": _mac(a1), "tx": _mac(a2)}
            if a3 == a1:
                return {"kind": "data", "bssid": _mac(a3), "sta": _mac(a2), "tx": _mac(a2)}
        return None
    if ftype == 2:
        # To DS only: a1 = BSSID, a2 = station (the transmitter). From DS only: a1 = station, a2 = BSSID (the
        # transmitter). Neither (a direct or ad hoc link) and both (a bridge between access points) do not say
        # which end is a station of which network, so they name nobody.
        to_ds, from_ds = bool(fc1 & 1), bool(fc1 & 2)
        if to_ds == from_ds:
            return None
        bssid, sta = (a1, a2) if to_ds else (a2, a1)
        if sta[0] & 1 or bssid[0] & 1 or sta == bssid:
            return None
        return {"kind": "data", "bssid": _mac(bssid), "sta": _mac(sta), "tx": _mac(a2)}
    return None


def channel_activity(counts, dwell):
    """{channel: activity} from frame counts and the seconds each channel was actually listened to.

    Channels are listened to for different lengths of time (a failed channel change, or the report cycle, can
    leave one tuned longer), so raw counts are not comparable. Each entry keeps the raw "frames" and "bytes",
    adds "seconds" listened and "per_second" (frames per second of listening: a frame rate, not airtime), and
    a channel never listened to has "per_second" None and "note" "not listened to" rather than a zero."""
    out = {}
    for ch in sorted(set(counts) | set(dwell)):
        got = counts.get(ch, {})
        frames, seconds = got.get("frames", 0), max(0.0, float(dwell.get(ch, 0.0)))
        entry = {"frames": frames, "bytes": got.get("bytes", 0), "seconds": round(seconds, 2)}
        if seconds > 0:
            entry["per_second"] = round(frames / seconds, 2)
        else:
            entry["per_second"], entry["note"] = None, "not listened to"
        out[ch] = entry
    return out


class Survey:
    """The tables a survey fills in. Feed it frames with see(); say how long each channel was listened to with
    listened(); read it with snapshot()."""

    def __init__(self):
        self.aps, self.stations, self.probes, self.deauth, self.channels = {}, {}, {}, {}, {}
        self.dwell = {}

    def listened(self, channel, seconds):
        """Add `seconds` of actual listening on `channel` (only time the radio was really tuned there)."""
        if channel is not None and seconds > 0:
            self.dwell[channel] = self.dwell.get(channel, 0.0) + seconds

    def see(self, raw, now):
        fields = radiotap_fields(raw)
        if not fields or fields[1]:
            return None
        signal, _bad, off, freq = fields
        ch = freq_to_channel(freq)
        if ch:
            slot = self.channels.setdefault(ch, {"frames": 0, "bytes": 0})
            slot["frames"] += 1
            slot["bytes"] += max(0, len(raw) - off)
        info = parse_dot11(raw, off)
        if not info or signal is None or not -120 <= signal < 0:
            return info
        kind = info["kind"]
        tx = info.get("tx")
        if kind == "pair":
            if info["a"] in self.aps:
                info = {"kind": "data", "bssid": info["a"], "sta": info["b"], "tx": tx}
            elif info["b"] in self.aps:
                info = {"kind": "data", "bssid": info["b"], "sta": info["a"], "tx": tx}
            else:
                return info
            kind = "data"
        if kind in ("beacon", "proberesp"):
            if tx != info["bssid"] and info["bssid"] not in self.aps:
                return info                      # sent by someone other than the access point it names
            ap = self.aps.setdefault(info["bssid"], {"first": now, "beacons": 0, "ssid": "", "rssi": float(signal)})
            if tx == info["bssid"]:
                ap["rssi"] = 0.7 * ap["rssi"] + 0.3 * signal
            ap["last"], ap["security"] = now, info["security"]
            ap["channel"] = info["channel"] or ch or ap.get("channel")
            if info["ssid"]:
                ap["ssid"] = info["ssid"]
            if kind == "beacon":
                ap["beacons"] += 1
        elif kind == "data":
            # The frame counts towards the station either way, but its signal goes to whichever end sent it.
            sta = self.stations.setdefault(info["sta"], {"frames": 0, "rssi": None})
            sta.update(bssid=info["bssid"], last=now)
            sta["frames"] += 1
            if tx == info["sta"]:
                sta["rssi"] = float(signal) if sta["rssi"] is None else 0.7 * sta["rssi"] + 0.3 * signal
            elif tx == info["bssid"] and info["bssid"] in self.aps:
                ap = self.aps[info["bssid"]]
                ap["rssi"] = 0.7 * ap["rssi"] + 0.3 * signal
        elif kind == "probereq":
            pr = self.probes.setdefault(info["sta"], {"ssids": [], "count": 0, "rssi": float(signal)})
            pr["count"] += 1
            pr["last"], pr["rssi"] = now, 0.7 * pr["rssi"] + 0.3 * signal
            if info["ssid"] and info["ssid"] not in pr["ssids"] and len(pr["ssids"]) < 8:
                pr["ssids"].append(info["ssid"])
        elif kind in ("deauth", "disassoc"):
            d = self.deauth.setdefault(info["bssid"], {"total": 0, "recent": []})
            d["total"] += 1
            d["recent"] = [x for x in d["recent"] if now - x < DEAUTH_WINDOW] + [now]
            d["last"] = now
        return info

    def snapshot(self, now, channel=None):
        aps = sorted(self.aps.items(), key=lambda kv: -kv[1]["rssi"])[:SURVEY_ROWS]
        stas = sorted(self.stations.items(), key=lambda kv: -kv[1]["last"])[:SURVEY_ROWS]
        probes = sorted(self.probes.items(), key=lambda kv: -kv[1]["last"])[:SURVEY_ROWS]
        floods = []
        for bssid, d in self.deauth.items():
            recent = len([x for x in d["recent"] if now - x < DEAUTH_WINDOW])
            if recent >= DEAUTH_ALERT:
                floods.append({"bssid": bssid, "frames": recent, "total": d["total"]})
        return {
            "t": round(now, 2), "channel": channel,
            "aps": [{"bssid": b, "ssid": a["ssid"], "channel": a.get("channel"), "security": a.get("security", ""),
                     "rssi": round(a["rssi"], 1), "beacons": a["beacons"], "first": round(a["first"], 1),
                     "last": round(a["last"], 1)} for b, a in aps],
            "stations": [{"mac": m, "bssid": s["bssid"],
                          "rssi": None if s["rssi"] is None else round(s["rssi"], 1), "frames": s["frames"],
                          "last": round(s["last"], 1)} for m, s in stas],
            "probes": [{"mac": m, "ssids": p["ssids"], "count": p["count"], "rssi": round(p["rssi"], 1),
                        "last": round(p["last"], 1)} for m, p in probes],
            "deauth": sorted(floods, key=lambda f: -f["frames"]),
            "channels": {str(c): v for c, v in channel_activity(self.channels, self.dwell).items()},
        }


_KEEP_WHOLE = (4, 5, 8)            # probe request, probe response, beacon: what lists networks and devices
_KEEP_REASON = (10, 12)            # disassociation, deauthentication: the header and the two-byte reason code
_EAPOL_SNAP = b"\xaa\xaa\x03\x00\x00\x00\x88\x8e"


def _mesh_control_len(frame, at):
    """The length of the 802.11s mesh control field starting at `at` (6, 12 or 18 bytes), or None when it cannot
    be read or uses the reserved address-extension value."""
    if len(frame) <= at or frame[at] & 3 == 3:
        return None
    return 6 + 6 * (frame[at] & 3)


def _carries_eapol(frame, hdr, amsdu, mesh):
    """Whether the unprotected data frame body after `hdr` carries EAPOL, or might: in doubt, True.

    A plain body starts with its LLC/SNAP. An 802.11s mesh data frame has a mesh control field first. An A-MSDU
    is a series of subframes, each a 14-byte header then its own LLC/SNAP; only the first is looked at. In a mesh
    A-MSDU the mesh control may come before the subframe or inside it, so both places are checked."""
    if not amsdu and not mesh:
        body = frame[hdr:hdr + 8]
        return body == _EAPOL_SNAP or (len(body) < 8 and _EAPOL_SNAP.startswith(body) and bool(body))
    places = []
    if mesh:
        mc = _mesh_control_len(frame, hdr)
        if mc is None:
            return True
        places.append(hdr + mc + (14 if amsdu else 0))
        if amsdu:
            inner = _mesh_control_len(frame, hdr + 14)
            if inner is None:
                return True
            places.append(hdr + 14 + inner)
    else:
        places.append(hdr + 14)
    for at in places:
        snap = frame[at:at + 8]
        if len(snap) < 8 or snap == _EAPOL_SNAP:
            return True
    return False


def capture_keep(frame):
    """The part of one 802.11 frame (without radiotap) that may be written to a capture file, or None to drop it.

    Beacons, probe requests and probe responses are kept whole, as they are what lists networks and devices.
    Deauthentication and disassociation frames keep their header and reason code. Every other management frame,
    authentication and association included, keeps its header only, so no authentication body reaches the file.
    Control frames carry no body and are kept. Data frames keep their header only, and a data frame carrying
    EAPOL (the key exchange, where the PMKID and handshake live) is dropped entirely, A-MSDU and 802.11s mesh
    data frames included; one too short to tell is dropped too. Anything malformed, or of
    the reserved or extension type, is dropped."""
    if len(frame) < 10:
        return None
    fc0, fc1 = frame[0], frame[1]
    if fc0 & 3:
        return None
    ftype, sub = (fc0 >> 2) & 3, fc0 >> 4
    if ftype == 1:
        return bytes(frame)
    if ftype == 0:
        if len(frame) < 24:
            return None
        if sub in _KEEP_WHOLE:
            return bytes(frame)
        if sub in _KEEP_REASON:
            return bytes(frame[:26])
        return bytes(frame[:24])
    if ftype == 2:
        qos = bool(sub & 8)
        qos_at = 24 + (6 if fc1 & 3 == 3 else 0)
        hdr = qos_at + (2 if qos else 0) + (4 if qos and fc1 & 0x80 else 0)
        if len(frame) < hdr:
            return None
        amsdu = qos and bool(frame[qos_at] & 0x80)              # A-MSDU present
        mesh = qos and bool(frame[qos_at + 1] & 0x01)           # 802.11s mesh control present
        if not fc1 & 0x40 and _carries_eapol(frame, hdr, amsdu, mesh):
            return None
        return bytes(frame[:hdr])
    return None


PCAP_FILE_CAP = 512 * 1024 * 1024        # a single survey capture stops growing here
PCAP_FREE_RESERVE = 200 * 1024 * 1024    # and stops while the disk's free space would fall below this


def capture_room(written, add, free, cap=PCAP_FILE_CAP, reserve=PCAP_FREE_RESERVE):
    """True when `add` more bytes may be written to a capture: it stays within the byte `cap`, and the disk keeps
    at least `reserve` free afterwards. `free` None means the free space is unknown, so only the cap is checked;
    `cap` None means no byte cap. This is how a timed survey stops recording cleanly, keeping the valid capture
    already written, rather than filling the card."""
    if cap is not None and written + add > cap:
        return False
    if free is not None and reserve and free - add < reserve:
        return False
    return True


class PcapWriter:
    """A classic pcap file of radiotap frames, created private to the user (mode 0600). What is kept of each frame
    is decided by capture_keep: no data payload, no EAPOL frame and no authentication body is ever written.

    The capture is bounded: once it reaches its byte cap, or the disk's free space would fall below the reserve,
    nothing more is written and the file already on disk stays a whole, valid capture (`full` is then True)."""

    SNAPLEN = 4096

    def __init__(self, path, owner=None, dir_fd=None, cap=PCAP_FILE_CAP, reserve=PCAP_FREE_RESERVE):
        self.fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
        if owner:
            try:
                os.chown(self.fd, owner.pw_uid, owner.pw_gid)
            except OSError:
                pass
        header = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, self.SNAPLEN, 127)
        os.write(self.fd, header)
        self.cap, self.reserve, self.written, self.full = cap, reserve, len(header), False

    def _free(self):
        """Bytes free on the filesystem this capture is on, or None when it cannot be read."""
        try:
            st = os.fstatvfs(self.fd)
            return st.f_bavail * st.f_frsize
        except OSError:
            return None

    def write(self, raw, now):
        """Write what capture_keep allows of one radiotap frame. A frame whose radiotap header cannot be read is
        not written at all, and nothing is written once the capture is full. Returns True if anything was
        written."""
        if self.full:
            return False
        fields = radiotap_fields(raw)
        if not fields:
            return False
        kept = capture_keep(raw[fields[2]:])
        if kept is None:
            return False
        out = (bytes(raw[:fields[2]]) + kept)[:self.SNAPLEN]
        packet = struct.pack("<IIII", int(now), int((now % 1) * 1e6), len(out), len(raw)) + out
        if not capture_room(self.written, len(packet), self._free(), self.cap, self.reserve):
            self.full = True                 # stop cleanly: the frames already written stay a valid capture
            return False
        os.write(self.fd, packet)
        self.written += len(packet)
        return True

    def close(self):
        os.close(self.fd)


def _survey_owner():
    """The user who ran sudo, so a capture file ends up in their own folder and belongs to them."""
    name = os.environ.get("SUDO_USER")
    if not name or os.geteuid() != 0:
        return None
    try:
        return pwd.getpwnam(name)
    except KeyError:
        return None


def capture_folder_fd(folder, owner=None):
    """Open the capture folder, making it if need be, and return it as an open folder for files to be created in.

    Root makes this folder inside the calling user's home. Changing its owner by name would follow a link put
    there in its place and hand some other folder to that user, so the folder is opened without following links,
    must be a real folder, and its owner is changed through the open folder: only when root has just made it.
    A folder that belongs to anyone else is refused."""
    made = False
    try:
        os.mkdir(folder, 0o700)
        made = True
    except FileExistsError:
        pass
    dfd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(dfd)
        want = owner.pw_uid if owner else os.geteuid()
        if owner and made and st.st_uid == os.geteuid() and st.st_uid != want:
            os.fchown(dfd, owner.pw_uid, owner.pw_gid)
            st = os.fstat(dfd)
        if st.st_uid != want or stat.S_IMODE(st.st_mode) & 0o022:
            raise OSError(f"{folder} is not a private folder of the user, so no capture is saved there.")
    except BaseException:
        os.close(dfd)
        raise
    return dfd


def survey_run(iface, band, seconds, emit, pcap=False):
    import signal
    if os.geteuid() != 0:
        raise OSError("Surveying needs root: run it as 'sudo aiov2_ctl --wifi-survey'.")
    monitor_check(iface)
    channels = list(SURVEY_BANDS[band])
    owner = _survey_owner()
    writer, survey = None, Survey()
    if pcap:
        home = owner.pw_dir if owner else os.path.expanduser("~")
        folder = os.path.join(home, "aiov2-captures")
        dfd = capture_folder_fd(folder, owner)
        try:
            writer = PcapWriter(time.strftime("survey-%Y%m%d-%H%M%S.pcap"), owner, dir_fd=dfd)
        finally:
            os.close(dfd)

    def stop(_sig, _frm):
        raise KeyboardInterrupt
    old = signal.signal(signal.SIGTERM, stop)
    sock = None
    try:
        sock = monitor_setup(iface, channels[0])
        iw = _tool("iw")
        # The channel the radio is really on, and since when. Time is credited to it only: a channel change
        # that fails leaves the radio where it was, so that time belongs to the old channel.
        tuned, tuned_at = channels[0], time.monotonic()
        index, hop_at, report_at = 0, time.monotonic() + SURVEY_DWELL, time.monotonic() + SURVEY_EVERY
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                raw = sock.recv(4096)
                survey.see(raw, time.time())
                if writer:
                    was_full = writer.full
                    writer.write(raw, time.time())
                    if writer.full and not was_full:
                        print("Capture full: the file reached its limit or the disk is low; recording stopped, "
                              "the survey keeps running.", file=sys.stderr, flush=True)
            except socket.timeout:
                pass
            now = time.monotonic()
            if now >= hop_at and len(channels) > 1:
                survey.listened(tuned, now - tuned_at)
                tuned_at = now
                for _ in range(len(channels)):
                    index = (index + 1) % len(channels)
                    try:
                        _monitor_cmd(iw, "dev", iface, "set", "channel", str(channels[index]))
                        tuned, tuned_at = channels[index], time.monotonic()
                        break
                    except subprocess.CalledProcessError:
                        channels.pop(index)         # this radio or region cannot use it: it gets no time
                        if not channels:
                            raise OSError("The radio accepted none of the channels.")
                        # step back one, so the next pass tries the channel that followed it rather than skipping it
                        index = (index - 1) % len(channels)
                hop_at = now + SURVEY_DWELL
            if now >= report_at:
                now = time.monotonic()
                survey.listened(tuned, now - tuned_at)
                tuned_at = now
                emit(survey.snapshot(time.time(), channels[index] if channels else None))
                report_at = now + SURVEY_EVERY
    except KeyboardInterrupt:
        pass
    except subprocess.CalledProcessError as exc:
        raise OSError(f"Could not set {iface} up for surveying: {(exc.stderr or '').strip() or exc}")
    finally:
        if sock:
            sock.close()
        if writer:
            writer.close()
        monitor_restore(iface)
        signal.signal(signal.SIGTERM, old)


def survey_command(args):
    usage = (
        "Usage: aiov2_ctl --wifi-survey [--iface wlan1] [--band 2g|5g|all] [--seconds 3600] [--pcap] [--json]   (passive, needs root)\n"
        "Hops between channels and lists the access points, stations, probe requests, deauthentication floods and\n"
        "channel use it hears. --pcap also saves a capture (data frames header only, no EAPOL or authentication bodies) under ~/aiov2-captures.\n"
        "Never transmits; the radio is returned to normal when it stops."
    )
    args = list(args)
    as_json, pcap = "--json" in args, "--pcap" in args
    args = [a for a in args if a not in ("--json", "--pcap")]
    opts = {"--iface": MONITOR_IFACE, "--band": "all", "--seconds": str(MONITOR_SECONDS)}
    while args:
        if args[0] not in opts or len(args) < 2:
            print(usage)
            return 1
        opts[args[0]] = args[1]
        del args[:2]
    try:
        seconds = float(opts["--seconds"])
    except ValueError:
        print(usage)
        return 1
    if opts["--band"] not in SURVEY_BANDS or not 1 <= seconds <= MONITOR_SECONDS or not _IFACE_RE.match(opts["--iface"]):
        print(usage)
        return 1

    def emit(snap):
        if as_json:
            print(json.dumps(snap), flush=True)
        else:
            print(f"ch {snap['channel']}: {len(snap['aps'])} access points, {len(snap['stations'])} stations, "
                  f"{len(snap['probes'])} probing, {len(snap['deauth'])} deauth floods", flush=True)
    try:
        survey_run(opts["--iface"], opts["--band"], seconds, emit, pcap)
        return 0
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


# ---- Passive Bluetooth scan ------------------------------------------------------------------------------------
# Lists the Bluetooth Low Energy devices advertising nearby. The controller is put into PASSIVE scanning: it only
# receives the advertisements devices broadcast anyway. It never sends a scan request, never connects, never pairs
# and never advertises. Needs root for the raw HCI socket; scanning is always switched off again when it stops.
BT_ADAPTER = "hci1"                      # the internal USB card's Bluetooth radio
BT_SECONDS = 600
_BT_ADAPTER_RE = re.compile(r"^hci[0-9]$")
BT_OP_SCAN_PARAMS, BT_OP_SCAN_ENABLE = 0x200B, 0x200C                # legacy LE scanning
BT_OP_EXT_SCAN_PARAMS, BT_OP_EXT_SCAN_ENABLE = 0x2041, 0x2042        # extended (Bluetooth 5) LE scanning
BT_SCAN_PASSIVE = 0x00                   # the scan type that sends nothing. 0x01 (active) is never used here.
BT_INTERVAL, BT_WINDOW = 0x0060, 0x0030  # listen 30 ms in every 60: the card shares its antenna time with Wi-Fi
BT_STATUS_DISALLOWED = 0x0C
BT_KEEP_BYTES = 27                       # at most this much of manufacturer or service data is kept, as hex
BT_ADV_HISTORY = 8                       # newest distinct passive reports per device
BT_ADV_BYTES = 229                       # 255 HCI event bytes less subevent, count and 24-byte extended header

# Short display overrides for the bundled Bluetooth SIG names.
BT_COMPANIES = {
    0x0002: "Intel", 0x0003: "IBM", 0x0006: "Microsoft", 0x000A: "Qualcomm (CSR)", 0x000D: "Texas Instruments",
    0x000F: "Broadcom", 0x001D: "Qualcomm", 0x0030: "STMicroelectronics", 0x0046: "MediaTek", 0x004C: "Apple",
    0x0059: "Nordic Semiconductor", 0x0075: "Samsung", 0x0087: "Garmin", 0x009E: "Bose", 0x00C4: "LG Electronics",
    0x00E0: "Google", 0x012D: "Sony", 0x0131: "Cypress", 0x0157: "Huami", 0x0171: "Amazon", 0x02E5: "Espressif",
    0x038F: "Xiaomi", 0x0499: "Ruuvi",
}
# 16 bit service numbers a device may list, again only well known ones.
BT_SERVICES = {
    0x1802: "immediate alert", 0x1803: "link loss", 0x1805: "current time", 0x1809: "thermometer",
    0x180A: "device information", 0x180D: "heart rate", 0x180F: "battery", 0x1810: "blood pressure",
    0x1812: "keyboard or mouse", 0x1816: "cycling speed", 0x1818: "cycling power", 0x181A: "environment sensor",
    0x181D: "weight scale", 0x1826: "fitness machine", 0xFD6F: "exposure notification", 0xFE2C: "Google Fast Pair",
    0xFEAA: "Eddystone beacon", 0xFEED: "Tile tracker",
}


def bt_cmd(opcode, params=b""):
    """One HCI command packet."""
    return struct.pack("<BHB", 0x01, opcode, len(params)) + params


def bt_scan_commands(extended, enable):
    """The (parameters, enable) command packets for passive scanning, or just the one that switches it off."""
    if extended:
        on = bt_cmd(BT_OP_EXT_SCAN_ENABLE, struct.pack("<BBHH", 1 if enable else 0, 0, 0, 0))
        params = bt_cmd(BT_OP_EXT_SCAN_PARAMS,
                        struct.pack("<BBB", 0x00, 0x00, 0x01) + struct.pack("<BHH", BT_SCAN_PASSIVE, BT_INTERVAL, BT_WINDOW))
    else:
        on = bt_cmd(BT_OP_SCAN_ENABLE, struct.pack("<BB", 1 if enable else 0, 0))
        params = bt_cmd(BT_OP_SCAN_PARAMS, struct.pack("<BHHBB", BT_SCAN_PASSIVE, BT_INTERVAL, BT_WINDOW, 0x00, 0x00))
    return [params, on] if enable else [on]


def bt_addr(raw):
    """A Bluetooth address as text. On the wire it is sent last byte first."""
    return ":".join(f"{b:02x}" for b in reversed(raw))


def bt_addr_kind(addr_type, addr):
    """What sort of address this is. Most phones and wearables use a private address that changes every few
    minutes, so the same device shows up again under a new one; only a public address names its maker."""
    if addr_type in (0x00, 0x02):
        return "public"
    top = int(addr[:2], 16) >> 6
    return {0b11: "random (fixed)", 0b01: "private (changes)", 0b00: "private (changes)"}.get(top, "random")


def bt_parse_ad(data):
    """The fields of one advertisement: {'name', 'company', 'mfr_data', 'services', 'service_data', 'tx_power',
    'flags'}; only what was sent. mfr_data and service_data keep the bytes that were already received (as hex,
    keyed by company or service number as 4 hex digits) so the app can recognise known kinds of device."""
    out, i = {}, 0
    while i + 1 < len(data):
        length = data[i]
        if length == 0 or i + 1 + length > len(data):
            break
        kind, body = data[i + 1], data[i + 2:i + 1 + length]
        if kind in (0x08, 0x09):                                          # shortened or complete local name
            name = body.decode("utf-8", "replace").strip("\x00").strip()
            if name and (kind == 0x09 or "name" not in out):
                out["name"] = "".join(c for c in name if c.isprintable())[:40]
        elif kind == 0xFF and len(body) >= 2:                             # manufacturer data: who made it
            out["company"] = struct.unpack_from("<H", body)[0]
            out.setdefault("mfr_data", {})[f"{out['company']:04x}"] = body[2:2 + BT_KEEP_BYTES].hex()
        elif kind in (0x02, 0x03):                                        # 16 bit service numbers
            out.setdefault("services", [])
            out["services"] += [struct.unpack_from("<H", body, j)[0] for j in range(0, len(body) - 1, 2)]
        elif kind == 0x16 and len(body) >= 2:                             # service data starts with its service
            number = struct.unpack_from("<H", body)[0]
            out.setdefault("services", []).append(number)
            # Public Broadcast Announcement metadata often outgrows the legacy 27-byte field.
            limit = BT_ADV_BYTES if number == 0x1856 else BT_KEEP_BYTES
            out.setdefault("service_data", {})[f"{number:04x}"] = body[2:2 + limit].hex()
        elif kind == 0x30 and body:
            out["broadcast_name"] = "".join(c for c in body.decode("utf-8", "replace") if c.isprintable())
        elif kind == 0x0A and len(body) == 1:
            out["tx_power"] = struct.unpack("<b", body)[0]
        elif kind == 0x01 and body:
            out["flags"] = body[0]
        i += 1 + length
    if "services" in out:
        out["services"] = sorted(set(out["services"]))
    return out


def _bt_rssi(value):
    return value if -127 <= value <= 20 else None                        # 127 means "no reading"


def bt_legacy_reports(params):
    """The reports in an LE Advertising Report event (everything after its subevent byte)."""
    out, i = [], 1
    for _ in range(params[0] if params else 0):
        if i + 9 > len(params):
            break
        event_type, addr_type, raw = params[i], params[i + 1], params[i + 2:i + 8]
        n = params[i + 8]
        if i + 9 + n + 1 > len(params):
            break
        data = params[i + 9:i + 9 + n]
        rssi = struct.unpack_from("<b", params, i + 9 + n)[0]
        addr = bt_addr(raw)
        out.append({"addr": addr, "kind": bt_addr_kind(addr_type, addr), "connectable": event_type in (0x00, 0x01),
                    "rssi": _bt_rssi(rssi), "raw": bytes(data[:BT_ADV_BYTES]).hex(), "scan_rsp": event_type == 0x04,
                    **bt_parse_ad(data)})
        i += 10 + n
    return out


def bt_ext_reports(params):
    """The reports in an LE Extended Advertising Report event (everything after its subevent byte)."""
    out, i = [], 1
    for _ in range(params[0] if params else 0):
        if i + 24 > len(params):
            break
        event_type = struct.unpack_from("<H", params, i)[0]
        addr_type, raw = params[i + 2], params[i + 3:i + 9]
        rssi = struct.unpack_from("<b", params, i + 13)[0]
        n = params[i + 23]
        if i + 24 + n > len(params):
            break
        data = params[i + 24:i + 24 + n]
        addr = bt_addr(raw)
        out.append({"addr": addr, "kind": bt_addr_kind(addr_type, addr), "connectable": bool(event_type & 0x01),
                    "rssi": _bt_rssi(rssi), "raw": bytes(data[:BT_ADV_BYTES]).hex(), "scan_rsp": bool(event_type & 0x08),
                    **bt_parse_ad(data)})
        i += 24 + n
    return out


def bt_event(packet):
    """What one packet from the controller says: ('reports', [...]), ('done', opcode, status) or None."""
    if len(packet) < 3 or packet[0] != 0x04:
        return None
    code, body = packet[1], packet[3:3 + packet[2]]
    if code == 0x3E and body:                                             # LE meta event
        if body[0] == 0x02:
            return ("reports", bt_legacy_reports(body[1:]))
        if body[0] == 0x0D:
            return ("reports", bt_ext_reports(body[1:]))
    elif code == 0x0E and len(body) >= 4:                                 # command complete
        return ("done", struct.unpack_from("<H", body, 1)[0], body[3])
    elif code == 0x0F and len(body) >= 4:                                 # command status
        return ("done", struct.unpack_from("<H", body, 2)[0], body[0])
    return None


class BtScan:
    """Every device heard so far, by address."""

    def __init__(self, vendor=None, names=None):
        self.devices = {}
        self._raw = {}                                                    # addr -> [latest advert hex, latest scan response hex]
        self.vendor = vendor or (lambda mac: "")
        self._names = names            # (btnames module, its loaded tables), or False when unavailable

    def names(self):
        """The bundled SIG name tables, loaded once per scan on first use; None when ops_agent.btnames or its
        data cannot be had, so the short BT_COMPANIES and BT_SERVICES lists name what they can."""
        if self._names is None:
            self._names = False
            try:
                mod = _ops_agent_module("btnames")
                if mod is not None:
                    tables = mod.load()
                    if tables.get("co") or tables.get("svc"):
                        self._names = (mod, tables)
            except Exception:
                self._names = False
        return self._names or None

    def maker_name(self, cid):
        nt = self.names()
        if nt:
            try:
                mod, tables = nt
                return (mod.short_company(cid, overrides=BT_COMPANIES, tables=tables)
                        or mod.company(cid, overrides=BT_COMPANIES, tables=tables))
            except Exception:
                pass
        return BT_COMPANIES.get(cid, f"company 0x{cid:04x}")

    def service_name(self, number):
        nt = self.names()
        if nt:
            try:
                mod, tables = nt
                return mod.service(number, overrides=BT_SERVICES, tables=tables)
            except Exception:
                pass
        return BT_SERVICES.get(number, f"0x{number:04x}")

    def add(self, report, now):
        dev = self.devices.setdefault(report["addr"], {
            "addr": report["addr"], "kind": report["kind"], "name": "", "maker": "", "services": [],
            "mfr_data": {}, "service_uuids": [], "service_data": {}, "connectable": False, "rssi": None, "best": None, "count": 0, "first": now, "last": now})
        dev["count"] += 1
        dev["last"] = now
        dev["connectable"] = dev["connectable"] or bool(report.get("connectable"))
        if report.get("name"):
            dev["name"] = report["name"]
        if report.get("rssi") is not None:
            dev["rssi_at"] = now
            dev["rssi"] = report["rssi"]
            dev["best"] = report["rssi"] if dev["best"] is None else max(dev["best"], report["rssi"])
        if report.get("company") is not None:  # an explicit ID supersedes the address vendor
            dev["maker"] = self.maker_name(report["company"])
        if not dev["maker"] and dev["kind"] == "public":
            dev["maker"] = self.vendor(dev["addr"])
        for number in report.get("services", []):
            label = self.service_name(number)
            if label not in dev["services"]:
                dev["services"].append(label)
            if f"{number:04x}" not in dev["service_uuids"]:
                dev["service_uuids"].append(f"{number:04x}")
        dev["mfr_data"].update(report.get("mfr_data") or {})            # the latest bytes each company sent
        data = dict(report.get("service_data") or {})
        # Names, encryption and quality belong to a single announcement, not to the address.
        if "1852" in data:
            dev["service_data"].pop("1856", None)
            dev.pop("broadcast_name", None)
            if report.get("broadcast_name"):
                dev["broadcast_name"] = report["broadcast_name"]
        else:
            data.pop("1856", None)  # no broadcast ID to associate with the metadata
        dev["service_data"].update(data)
        raw = report.get("raw", report.get("advert_hex"))
        if isinstance(raw, str):                                          # the latest raw AD bytes, overwritten each report
            parts = self._raw.setdefault(report["addr"], ["", ""])
            parts[1 if report.get("scan_rsp") else 0] = raw[:2 * BT_ADV_BYTES]
            packet = parts[1 if report.get("scan_rsp") else 0]
            if packet:
                recent = dev.setdefault("advertisements", [])
                if packet in recent:
                    recent.remove(packet)
                recent.insert(0, packet)
                del recent[BT_ADV_HISTORY:]
            dev["adv"] = parts[0] + parts[1]
            dev["adv_len"] = len(parts[0]) // 2  # never parse an AD structure across the response boundary
        return dev

    def snapshot(self, now, adapter, mode):
        rows = sorted(self.devices.values(), key=lambda d: (-(d["rssi"] if d["rssi"] is not None else -999), d["addr"]))
        return {"t": round(now, 1), "adapter": adapter, "mode": mode, "devices": [dict(d, services=list(d["services"]), mfr_data=dict(d["mfr_data"]),
                                          service_uuids=list(d["service_uuids"]),
                                          service_data=dict(d["service_data"]),
                                          advertisements=list(d.get("advertisements", ()))) for d in rows]}


def _bt_wait(sock, opcode, timeout=2.0):
    """The status the controller gives for one command, feeding nothing else on. None if it never answers."""
    import select
    end = time.time() + timeout
    while time.time() < end:
        ready, _, _ = select.select([sock], [], [], max(0.0, end - time.time()))
        if not ready:
            break
        ev = bt_event(sock.recv(1024))
        if ev and ev[0] == "done" and ev[1] == opcode:
            return ev[2]
    return None


def _bt_send(sock, packet):
    sock.send(packet)
    return _bt_wait(sock, struct.unpack_from("<H", packet, 1)[0])


BT_PHONE_LOCK = "/run/digitalis/phone-bluetooth.lock"
BT_SCAN_BUSY_PATH = "/run/digitalis/bt-scan.busy"


class BtScanBusy:
    """While a scan runs, a marker on tmpfs holding our pid: the iPhone tether keeper (ops_agent.phone_link)
    sees it and leaves the radio alone. Removed when the scan ends; a crash leaves a pid that is gone, which
    the keeper ignores, and a reboot clears it anyway."""

    def __init__(self, path=BT_SCAN_BUSY_PATH):
        self.path = path
        self.made = False

    def __enter__(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "w") as f:
                f.write(f"{os.getpid()}\n")
            self.made = True
        except OSError:
            pass                                    # a scan still runs without the marker; the keeper just won't yield
        return self

    def __exit__(self, *_exc):
        if self.made:
            try:
                os.remove(self.path)
            except OSError:
                pass
        return False


def bt_scan_run(adapter, seconds, emit):
    if os.geteuid() != 0:
        raise OSError("Bluetooth scanning needs root: run it as 'sudo aiov2_ctl --bt-scan'.")
    import fcntl
    os.makedirs(os.path.dirname(BT_PHONE_LOCK), exist_ok=True)
    with open(BT_PHONE_LOCK, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with BtScanBusy():
            return _bt_scan_run(adapter, seconds, emit)


def _bt_scan_run(adapter, seconds, emit):
    import select
    import signal
    import socket
    if not all(hasattr(socket, name) for name in ("AF_BLUETOOTH", "BTPROTO_HCI", "SOL_HCI", "HCI_FILTER")):
        raise OSError("This Python has no Bluetooth socket support.")
    if not os.path.isdir(f"/sys/class/bluetooth/{adapter}"):
        raise OSError(f"No Bluetooth adapter {adapter}. The internal card needs the USB rail on.")

    def stop(_sig, _frm):
        raise KeyboardInterrupt
    old = signal.signal(signal.SIGTERM, stop)
    sock, mode = None, None
    scan = BtScan(oui_vendor)
    try:
        sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
        sock.bind((int(adapter[3:]),))
        # every event packet, nothing else. The kernel wants the whole 16 byte filter, padding included.
        sock.setsockopt(socket.SOL_HCI, socket.HCI_FILTER, struct.pack("<IIIHH", 1 << 0x04, 0xFFFFFFFF, 0xFFFFFFFF, 0, 0))
        status = None
        for extended in (True, False):                                    # Bluetooth 5 cards want the extended form
            status = None
            for packet in bt_scan_commands(extended, True):
                status = _bt_send(sock, packet)
                if status != 0:
                    break
            if status == 0:
                mode = "extended" if extended else "legacy"
                break
        if mode is None:
            if status == BT_STATUS_DISALLOWED:
                raise OSError(f"{adapter} is busy: something else is scanning or connecting with it. Stop that and try again.")
            raise OSError(f"{adapter} would not start a passive scan" + (f" (status 0x{status:02x})." if status is not None
                                                                         else ": no answer. Is Bluetooth switched on?"))
        end, last = time.time() + seconds, 0.0
        while time.time() < end:
            ready, _, _ = select.select([sock], [], [], 0.5)
            now = time.time()
            if ready:
                ev = bt_event(sock.recv(2048))
                if ev and ev[0] == "reports":
                    for report in ev[1]:
                        scan.add(report, now)
            if now - last >= 2.0:
                last = now
                emit(scan.snapshot(now, adapter, mode))
        emit(scan.snapshot(time.time(), adapter, mode))
    except KeyboardInterrupt:
        pass
    finally:
        if sock is not None:
            if mode is not None:
                try:                                                      # always leave the radio not scanning
                    for packet in bt_scan_commands(mode == "extended", False):
                        _bt_send(sock, packet)
                except OSError:
                    pass
            sock.close()
        signal.signal(signal.SIGTERM, old)


def bt_command(args):
    usage = (
        "Usage: aiov2_ctl --bt-scan [--adapter hci1] [--seconds 30] [--json]   (passive, needs root)\n"
        "Lists the Bluetooth Low Energy devices advertising nearby: name, address, maker and signal strength.\n"
        "Passive scanning only: it listens to what devices broadcast and never sends a scan request, connects, pairs\n"
        "or advertises. Scanning is switched off again when it stops."
    )
    args = list(args)
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    opts = {"--adapter": BT_ADAPTER, "--seconds": "30"}
    while args:
        if args[0] not in opts or len(args) < 2:
            print(usage)
            return 1
        opts[args[0]] = args[1]
        del args[:2]
    try:
        seconds = float(opts["--seconds"])
    except ValueError:
        print(usage)
        return 1
    if not _BT_ADAPTER_RE.match(opts["--adapter"]) or not 1 <= seconds <= BT_SECONDS:
        print(usage)
        return 1
    final = {}

    def emit(snap):
        final.clear()
        final.update(snap)
        if as_json:
            print(json.dumps(snap), flush=True)
    try:
        bt_scan_run(opts["--adapter"], seconds, emit)
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if not as_json:
        devices = final.get("devices", [])
        print(f"{len(devices)} Bluetooth devices heard on {opts['--adapter']} ({final.get('mode', 'no')} passive scan):")
        for d in devices:
            signal_text = f"{d['rssi']} dBm" if d["rssi"] is not None else "-"
            print(f"  {d['addr']}  {signal_text:>8}  {d['kind']:<17}  {d['name'] or '-'}"
                  + (f"  [{d['maker']}]" if d["maker"] else "") + (f"  {', '.join(d['services'])}" if d["services"] else ""))
    return 0


def ensure_system_packages(say=print):
    """Install the apt packages this program relies on, if they are missing. Never fatal."""
    missing = [pkg for pkg, path in SYSTEM_PACKAGES.items() if not os.path.exists(path)]
    if not missing:
        return True
    say(f"Installing required packages: {', '.join(missing)}\n")
    try:
        subprocess.check_call(apt_install_argv(missing), env=apt_quiet_env(), stdin=subprocess.DEVNULL)
        return True
    except (OSError, subprocess.CalledProcessError):
        say(f"Could not install {', '.join(missing)}. Run: sudo apt install {' '.join(missing)}\n")
        return False



# Resting voltage of a lithium-ion cell against how full it is. Rough by nature: good to ten percent or so.
CELL_CURVE = ((3.00, 0), (3.30, 2), (3.50, 6), (3.60, 12), (3.65, 20), (3.70, 30), (3.75, 40), (3.80, 50),
              (3.87, 60), (3.92, 70), (4.00, 80), (4.10, 90), (4.20, 100))
CELL_RESISTANCE = 0.10               # ohms, the two-cell pack and its wiring (0.08 to 0.12 seen): sag per amp drawn
GAUGE_TOLERANCE = 30                 # percent the gauge may differ from the voltage's story before it is doubted


def percent_from_voltage(volts, amps=0.0, resistance=None):
    """About how full the cell is, from its voltage. `amps` is positive while charging and negative while
    discharging; the voltage is corrected for the sag (or lift) that current causes. None with no reading."""
    rest = load_compensated_volts(volts, amps, resistance)
    if rest is None:
        return None
    if rest <= CELL_CURVE[0][0]:
        return 0
    for (v0, p0), (v1, p1) in zip(CELL_CURVE, CELL_CURVE[1:]):
        if rest <= v1:
            return int(round(p0 + (p1 - p0) * (rest - v0) / (v1 - v0)))
    return 100


FULL_GAUGE = 99                      # a gauge at or above this is saying "full"
FULL_CHARGE_AMPS = 0.3               # a battery that really is full takes less charge than this


def gauge_unbelievable(gauge, estimate, tolerance=GAUGE_TOLERANCE, amps=0.0):
    """True when the gauge's percentage cannot be right. Two tests. One: it is further from what the voltage
    says than a rough curve can explain. Two: it says full while the battery is still taking a real charging
    current (`amps`, positive while charging). The second is needed because a charger lifts the cell voltage:
    the stuck gauge on this board read 100% at a real 56%, and once on charge the voltage's story rose to
    within the first test's tolerance and the 100% was believed again."""
    if gauge is None or estimate is None:
        return False
    if abs(gauge - estimate) >= tolerance:
        return True
    return gauge >= FULL_GAUGE and isinstance(amps, (int, float)) and amps >= FULL_CHARGE_AMPS and estimate < gauge


def capacity_text(summary):
    """The percentage as --status prints it: '45%', or '~45% (estimated ...)' when it is not the gauge's."""
    cap = summary.get("capacity")
    if summary.get("capacity_source") == "voltage":
        return (f"~{cap}% (estimated from the cell voltage; the gauge says {summary.get('capacity_gauge')}%, "
                "which is overridden)")
    return f"{cap}%"


def gauge_warning_text(summary):
    """What to say when the gauge cannot be believed, or '' when it can. Two different cases. When the
    percentage shown is already our estimate, the sentence is about the gauge being stuck. Otherwise it is the
    older case of a high percentage on a very low cell, which points at the battery itself."""
    if summary.get("capacity_source") == "voltage":
        return (f"the battery gauge says {summary.get('capacity_gauge')}%, which the cell voltage "
                f"({summary.get('voltage')} V) rules out. The percentage above is worked out from the voltage "
                "instead and is rough, good to about ten percent. The gauge needs calibrating: one full "
                "charge, a full discharge, and a full charge again.")
    if gauge_disagrees(summary):
        return (f"the gauge says {summary.get('capacity')}% but the battery is at {summary.get('voltage')} V. "
                "A full cell reads about 4.2 V, so one cell may be flat or not making contact. "
                "Check the battery before running on battery power.")
    return ""


def gauge_disagrees(summary):
    """True when the reported charge level cannot match the cell voltage."""
    if summary.get("capacity_source") == "voltage":
        return True
    cap, volts = summary.get("capacity"), summary.get("voltage")
    return cap is not None and volts is not None and cap >= 90 and volts < 3.3


# ==============================
# Battery guard: one trusted level, warnings, and an optional safe shutdown
# ==============================
# The gauge on this board has read 98 to 100% for hours while the cell sat at 3.45 V under a 2.8 A load, and
# the unit then ran flat with no warning. Everything here is pure: readings in, decisions out. The tray
# (aiov2_ctl --gui) applies it while the ops app is closed, and the ops app applies it while it is open. There
# is no system service: with neither running, nothing warns and nothing shuts down.
CELL_SAG_MAX_AMPS = 4.0              # the load correction is clamped to this current, not to a flat voltage, so a
                                    # real 0.15 ohm pack at 2.8 A is not clipped, while a mad 40 A glitch is
CONFIDENT_FULL_MIN = 80             # a "full" gauge is not believed off charge when the voltage says below this
# All the levels below may need tuning per unit: cells, wiring and age differ. The incident this guards
# against: the console froze at 3.45 V raw under a 2.8 A draw, with the gauge still reading 100%, and had to
# be recovered by pulling a cell. "OCV" volts are the load-compensated resting estimate; "raw" volts are what
# the pin reads under load (the lowest plausible sample, where the sag shows).
GUARD_AVERAGE_S = 30                # window for the moving average of OCV and for the recent peak current
TICK_GAP_RESET_S = 30              # a gap longer than this (sleep, resume, a clock jump) resets every hold
PEAK_CURRENT_HEADROOM_A = 0.5       # the predicted sag allows for a little more draw than the recent peak
# Warning levels, on the worse of the trusted percentage and the averaged OCV. The OCV lines are set to bite
# at about the same fullness as the percentage lines do on CELL_CURVE (40% is about 3.75 V, 15% about 3.62 V),
# so neither path lags far behind the other.
WARN_OCV = 3.75
WARN_HOLD_S = 30
CRITICAL_OCV = 3.62
LEVEL_CLEAR_MARGIN_V = 0.10         # a level clears only once the figure is this far back above its threshold
BATTERY_LOW_PCT = 40               # low also when the trusted percentage is at or below this ...
BATTERY_CRITICAL_PCT = 15          # ... and critical at or below this
PCT_CLEAR_MARGIN = 5
# About to cut out, on the RAW voltage, whatever any percentage says. The floor rises with the load, because
# the cell sags further the harder it is pushed and the freeze struck at a raw voltage that looked fine at
# rest. FREEZE_FLOOR_V is the predicted-sag trip: if the cell is predicted to dip below it at the recent peak
# current, the unit is treated as about to cut out even while the voltage still looks acceptable now.
FREEZE_FLOOR_V = 3.55
CUTOUT_RAW_LOW_LOAD_V = 3.40        # raw floor at or below CUTOUT_LOW_LOAD_A of draw ...
CUTOUT_LOW_LOAD_A = 1.0
CUTOUT_RAW_HIGH_LOAD_V = 3.55       # ... rising to this at or above CUTOUT_HIGH_LOAD_A of draw
CUTOUT_HIGH_LOAD_A = 2.0
CUTOUT_NOW_V = 3.30                 # under this, or on the Pi's under-voltage flag, it is immediate
CUTOUT_HOLD_S = 10
CUTOUT_CLEAR_V = 3.65               # the cut-out state clears only above this raw voltage (or a real charger)
COLLAPSE_DROP_V = 0.10             # a fall this big between ticks while the draw rises counts as collapsing
CHARGER_CONFIRM_TICKS = 3          # a charger counts as connected only after this many non-discharging reads
SYNC_MIN_INTERVAL_S = 30            # the default periodic card sync at critical/cut-out, no faster than this
SAFE_SHUTDOWN_COUNTDOWN_S = 25      # short: at this point the cell is nearly gone
SAFE_SHUTDOWN_IMMEDIATE_V = 3.30    # under this raw voltage the countdown is skipped
SAFE_SHUTDOWN_SNOOZE_S = 600        # an explicit Cancel holds the shutdown off this long
SAFE_SHUTDOWN_BOOT_GRACE_S = 180    # never acts this soon after boot
SAFE_SHUTDOWN_KEY = "battery_safe_shutdown"
LOAD_SHED_KEY = "battery_load_shed"  # part of the opt-in shutdown: SDR rail off, screen dim, governor powersave
GUARD_APPLIED_BY = ("the tray (aiov2_ctl --gui) while the ops app is closed, and the ops app while it is open; "
                    "there is no system service, so with neither running nothing is applied")
GUARD_RANK = {"ok": 0, "low": 1, "critical": 2}


RESISTANCE_KEY = "cell_resistance"   # the measured pack resistance from --battery-guard calibrate, when set
RESISTANCE_MIN = 0.02                # a measured R outside this range is not believed
RESISTANCE_MAX = 0.50
_active_resistance = [CELL_RESISTANCE]   # the R in use: the default until apply_configured_resistance() runs


def active_resistance():
    return _active_resistance[0]


def load_compensated_volts(volts, amps=0.0, resistance=None):
    """The cell's estimated resting (open circuit) voltage: the measured volts plus the sag the current causes.
    `amps` is negative while discharging, so a draw raises the figure and a charge lowers it. The current, not
    the voltage, is clamped (to CELL_SAG_MAX_AMPS), so a genuine high-resistance pack is not clipped but a wild
    current reading cannot invent a huge swing. With no `resistance` the active one (configured or default) is
    used. None with no reading."""
    if not isinstance(volts, (int, float)) or isinstance(volts, bool) or volts <= 0:
        return None
    resistance = _active_resistance[0] if resistance is None else resistance
    amps = amps if isinstance(amps, (int, float)) and not isinstance(amps, bool) else 0.0
    amps = max(-CELL_SAG_MAX_AMPS, min(CELL_SAG_MAX_AMPS, amps))
    return round(volts - amps * resistance, 3)


def read_resistance(load=None):
    """The measured pack resistance from the config, or the default when unset or out of range. Reads through
    load_config, so a value stored under sudo (the shared config) is seen by later non-root runs too."""
    try:
        config = (load or load_config)()
        r = config.get(RESISTANCE_KEY) if isinstance(config, dict) else None
    except (OSError, ValueError, AttributeError):
        return CELL_RESISTANCE
    if isinstance(r, bool) or not isinstance(r, (int, float)):
        return CELL_RESISTANCE
    return r if RESISTANCE_MIN <= r <= RESISTANCE_MAX else CELL_RESISTANCE


def apply_configured_resistance(load=None):
    """Load the measured R (if any) into the value the load compensation uses from here on."""
    _active_resistance[0] = read_resistance(load)
    return _active_resistance[0]


def write_resistance(ohms, load=None, save=None):
    """Store the measured pack resistance through save_config, the mechanism other settings use, so a value
    measured under sudo lands in the shared config and is read back on later runs. Values outside
    RESISTANCE_MIN..RESISTANCE_MAX are refused. True when stored."""
    try:
        ohms = round(float(ohms), 3)
    except (TypeError, ValueError):
        return False
    if not (RESISTANCE_MIN <= ohms <= RESISTANCE_MAX):
        return False
    config = (load or load_config)()
    if not isinstance(config, dict):
        config = {}
    config[RESISTANCE_KEY] = ohms
    (save or save_config)(config)
    return True


def predict_min_volts(ocv, peak_amps, resistance=CELL_RESISTANCE):
    """The voltage the cell is predicted to sag to at `peak_amps` of draw (a magnitude). None without both."""
    if not isinstance(ocv, (int, float)) or not isinstance(peak_amps, (int, float)):
        return None
    return round(ocv - abs(peak_amps) * resistance, 3)


def cutout_floor_for(peak_draw):
    """The raw voltage below which the cell is about to cut out, for a draw of `peak_draw` amps (a magnitude).
    It rises with the load, interpolating between the low-load and high-load floors."""
    draw = abs(peak_draw) if isinstance(peak_draw, (int, float)) else 0.0
    lo_a, lo_v, hi_a, hi_v = CUTOUT_LOW_LOAD_A, CUTOUT_RAW_LOW_LOAD_V, CUTOUT_HIGH_LOAD_A, CUTOUT_RAW_HIGH_LOAD_V
    if draw <= lo_a:
        return lo_v
    if draw >= hi_a:
        return hi_v
    return round(lo_v + (hi_v - lo_v) * (draw - lo_a) / (hi_a - lo_a), 3)


def choose_capacity(gauge, volts, amps=0.0):
    """(percent, source) the whole app shows: the gauge's figure when the voltage agrees with it, otherwise the
    load-compensated voltage estimate ('voltage'). A confident full gauge is never passed on off charge when
    the voltage rules it out."""
    estimate = percent_from_voltage(volts, amps)
    if gauge is None:
        return (estimate, "voltage") if estimate is not None else (None, "gauge")
    if estimate is None:
        return gauge, "gauge"
    if gauge_unbelievable(gauge, estimate, amps=amps):
        return estimate, "voltage"
    if gauge >= FULL_GAUGE and (amps or 0.0) <= 0.05 and estimate < CONFIDENT_FULL_MIN:
        return estimate, "voltage"
    return gauge, "gauge"


def signed_amps(power):
    """The current from a power summary, negative while discharging."""
    cur = (power or {}).get("current")
    if not isinstance(cur, (int, float)):
        return 0.0
    direction = str((power or {}).get("direction", "")).lower()
    return -abs(cur) if direction == "discharging" else abs(cur) if direction == "charging" else 0.0


def trusted_battery(power):
    """The one battery figure, from a power summary written by any version of this program (an older one has no
    capacity_gauge and its capacity is the gauge's, and no voltage_min). None with no summary."""
    if not isinstance(power, dict):
        return None
    volts, amps = power.get("voltage"), signed_amps(power)
    vmin = power.get("voltage_min")
    vmin = vmin if isinstance(vmin, (int, float)) else volts
    gauge = power.get("capacity_gauge") if "capacity_gauge" in power else power.get("capacity")
    pct, source = choose_capacity(gauge, volts, amps)
    direction = str(power.get("direction", "")).lower()
    discharging = direction == "discharging" or (direction not in ("charging", "idle") and amps < -0.05)
    charging = direction == "charging" or amps > 0.05
    return {"percent": pct, "estimated": source == "voltage", "gauge": gauge, "volts": volts,
            "volts_min": vmin, "amps": amps, "ocv": load_compensated_volts(volts, amps),
            "discharging": discharging, "charging": charging,
            "charger": power.get("source") == "AC" or direction == "charging"}


def level_text(pct, estimated):
    """'52%', or '~52%' when it is an estimate."""
    return "---" if pct is None else f"{'~' if estimated else ''}{pct}%"


def guard_level(pct, charger, prev="ok", ocv=None, warn_ocv_held=None, low_pct=BATTERY_LOW_PCT,
                critical_pct=BATTERY_CRITICAL_PCT, pct_margin=PCT_CLEAR_MARGIN, warn_v=WARN_OCV,
                critical_v=CRITICAL_OCV, margin_v=LEVEL_CLEAR_MARGIN_V):
    """'ok', 'low' or 'critical': the worse of what the trusted percentage and the averaged compensated voltage
    (`ocv`) say. A level holds until its figure is back above its threshold by the margin, so it does not flap.
    `warn_ocv_held` is True once the voltage has been under warn_v for the hold time (None: not tracked)."""
    if charger:
        return "ok"
    found = ["ok"]
    def worse(level):
        return level if GUARD_RANK[level] > GUARD_RANK[found[0]] else found[0]
    was_crit, was_low = prev == "critical", prev in ("low", "critical")
    if pct is not None:
        if pct <= critical_pct or (was_crit and pct < critical_pct + pct_margin):
            found[0] = worse("critical")
        elif pct <= low_pct or (was_low and pct < low_pct + pct_margin):
            found[0] = worse("low")
    if isinstance(ocv, (int, float)):
        if ocv < critical_v or (was_crit and ocv < critical_v + margin_v):
            found[0] = worse("critical")
        elif (ocv < warn_v and warn_ocv_held is not False) or (was_low and ocv < warn_v + margin_v):
            found[0] = worse("low")
    return found[0]


def cutout_decision(volts_min, peak_draw, charging, discharging, ocv_avg=None, undervoltage=False,
                    dropped=False, resistance=CELL_RESISTANCE):
    """'now', 'under' or None, on the RAW voltage and the predicted sag, whatever any percentage says. It is
    suppressed only while the cell is actually taking charge (`charging`, a positive current), never while the
    current is negative, so a weak charger mid-discharge cannot switch it off and an empty cell at idle still
    trips. The Pi's under-voltage flag, which latches a spike a 5 s poll would miss, is an immediate cut-out."""
    if charging:
        return None
    if undervoltage:
        return "now"
    if not isinstance(volts_min, (int, float)) or volts_min <= 0:
        return None
    if volts_min < CUTOUT_NOW_V:
        return "now"
    if volts_min < cutout_floor_for(peak_draw):
        return "under"
    predicted = predict_min_volts(ocv_avg, (abs(peak_draw) if isinstance(peak_draw, (int, float)) else 0.0)
                                  + PEAK_CURRENT_HEADROOM_A, resistance)
    if predicted is not None and predicted <= FREEZE_FLOOR_V:
        return "under"
    if dropped:
        return "under"
    return None


def moving_average(samples, now, window=GUARD_AVERAGE_S):
    """Mean of the (time, value) samples within `window` seconds of `now`, or None."""
    vals = [v for t, v in samples if now - t <= window and isinstance(v, (int, float))]
    return round(sum(vals) / len(vals), 3) if vals else None


def recent_peak_draw(samples, now, window=GUARD_AVERAGE_S):
    """The highest discharge current (a magnitude) among recent samples [(t, ocv, volts, amps)], or 0."""
    draws = [abs(a) for t, _o, _v, a in samples if now - t <= window and isinstance(a, (int, float)) and a < 0]
    return round(max(draws), 3) if draws else 0.0


def guard_event(kind, title, body, level, offer=None, latched=False):
    return {"kind": kind, "title": title, "body": body, "level": level, "offer": offer, "latched": latched}


class BatteryGuard:
    """The warnings, the default protective sync, and the opt-in safe shutdown, stepped once per reading. `now`
    must be a monotonic clock (so a wall-clock jump or a resume cannot satisfy a hold or expire a countdown);
    tests pass their own. step() returns events with kind low, critical, cutout, sync, shed, countdown,
    stopped, cancelled or shutdown. The caller shows them, runs os.sync() for 'sync', sheds load for 'shed',
    and runs the privileged poweroff for 'shutdown'."""

    def __init__(self):
        self.level, self.cutout, self.under_since = "ok", False, None
        self.countdown_ends, self.snooze_until, self.offered, self.last = None, None, False, None
        self.samples, self.warn_since, self.prev_volts = [], None, None
        self.charger_streak, self.last_tick, self.last_sync, self.shed = 0, None, None, False
        self.fired = False                                 # a shutdown has been emitted; do not re-emit it

    def active(self):
        return "cutout" if self.cutout else self.level

    def _reset_holds(self):
        self.under_since = self.warn_since = self.countdown_ends = None
        self.samples, self.prev_volts, self.fired = [], None, False

    def step(self, power, now, uptime=None, safe_on=False, undervoltage=False, load_shed=False):
        t = self.last = trusted_battery(power)
        events = []
        if t is None:
            return events + self._stop("there is no battery reading")
        if self.last_tick is not None and now - self.last_tick > TICK_GAP_RESET_S:
            self._reset_holds()                            # a long gap invalidates every hold and the average
        self.last_tick = now

        discharging = t["discharging"]
        self.charger_streak = self.charger_streak + 1 if (t["charger"] and not discharging) else 0
        charger = self.charger_streak >= CHARGER_CONFIRM_TICKS
        if charger:
            self.samples, self.warn_since, self.shed, self.fired = [], None, False, False
        elif isinstance(t["ocv"], (int, float)):
            self.samples = [s for s in self.samples if now - s[0] <= GUARD_AVERAGE_S]
            self.samples.append((now, t["ocv"], t["volts_min"], t["amps"]))

        ocv_avg = moving_average([(s[0], s[1]) for s in self.samples], now)
        peak_draw = recent_peak_draw(self.samples, now)
        if isinstance(ocv_avg, (int, float)) and ocv_avg < WARN_OCV:
            self.warn_since = now if self.warn_since is None else self.warn_since
        else:
            self.warn_since = None
        held = self.warn_since is not None and now - self.warn_since >= WARN_HOLD_S

        level = guard_level(t["percent"], charger, self.level, ocv_avg, held)
        if GUARD_RANK[level] > GUARD_RANK[self.level]:
            text = level_text(t["percent"], t["estimated"])
            if level == "low":
                offer = None if (safe_on or self.offered) else "safe_shutdown"
                self.offered = self.offered or offer is not None
                events.append(guard_event("low", f"Battery low: {text}", "Plug in the charger soon.", "warn", offer))
            else:
                events.append(guard_event("critical", f"Battery critical: {text}",
                                          "Plug in the charger now. The unit will cut out soon.", "hot"))
        self.level = level

        dropped = (self.prev_volts is not None and isinstance(t["volts_min"], (int, float))
                   and self.prev_volts - t["volts_min"] >= COLLAPSE_DROP_V and discharging)
        if isinstance(t["volts_min"], (int, float)):
            self.prev_volts = t["volts_min"]
        reading = cutout_decision(t["volts_min"], peak_draw, t["charging"], discharging, ocv_avg, undervoltage, dropped)
        if reading is None:
            self.under_since = None
            if charger or (isinstance(t["volts_min"], (int, float)) and t["volts_min"] >= CUTOUT_CLEAR_V):
                self.cutout, self.fired = False, False
        else:
            self.under_since = now if self.under_since is None else self.under_since
            if not self.cutout and (reading == "now" or now - self.under_since >= CUTOUT_HOLD_S):
                self.cutout = True
                events.append(guard_event("cutout", "Battery about to cut out",
                                          f"The cell is at {t['volts_min']} V under load. Plug in the charger "
                                          "now, or save your work and shut down.", "hot"))

        # A periodic card sync at critical or cut-out is ON by default: it needs no sudo and cannot hurt, and a
        # brown-out mid-write is what corrupts the card.
        if (self.cutout or level == "critical") and not charger:
            if self.last_sync is None or now - self.last_sync >= SYNC_MIN_INTERVAL_S:
                self.last_sync = now
                events.append(guard_event("sync", "Saving to the card", "", "info"))

        wants = (self.cutout and safe_on and not charger and not self.fired and uptime is not None
                 and uptime >= SAFE_SHUTDOWN_BOOT_GRACE_S
                 and (self.snooze_until is None or now >= self.snooze_until))
        if not wants:
            return events + self._stop("the charger is connected" if charger else "the battery recovered")
        immediate = isinstance(t["volts_min"], (int, float)) and t["volts_min"] < SAFE_SHUTDOWN_IMMEDIATE_V
        if self.countdown_ends is None:
            secs = 0 if immediate else SAFE_SHUTDOWN_COUNTDOWN_S
            self.countdown_ends = now + secs
            if load_shed and not self.shed:
                self.shed = True
                events.append(guard_event("shed", "Freeing power", "Turning the SDR off, dimming the screen and "
                                          "easing the processor, to buy time.", "hot"))
            events.append(guard_event("countdown", f"Shutting down in {secs} s" if secs else "Shutting down now",
                                      "The battery is about to cut out. Plug in the charger, or press Cancel to "
                                      "hold off for 10 minutes.", "hot"))
        elif now >= self.countdown_ends:
            self.countdown_ends, self.fired = None, True   # no snooze here: snoozing belongs to Cancel only
            events.append(guard_event("shutdown", "Shutting down safely", "The battery is about to cut out.",
                                      "hot", latched=True))
        return events

    def _stop(self, why):
        if self.countdown_ends is None:
            return []
        self.countdown_ends = None
        return [guard_event("stopped", "Shutdown called off", f"Not shutting down: {why}.", "good")]

    def cancel(self, now):
        """Cancel pressed: the one thing that snoozes. No shutdown for SAFE_SHUTDOWN_SNOOZE_S."""
        self.countdown_ends, self.snooze_until = None, now + SAFE_SHUTDOWN_SNOOZE_S
        return guard_event("cancelled", "Shutdown cancelled",
                           "Held off for 10 minutes. Plug in the charger.", "warn")



def tray_guard_action(event):
    """What the tray does with a guard event: 'message', 'countdown', 'close' (the countdown ended without a
    shutdown) or 'shutdown'."""
    kind = event.get("kind")
    return {"countdown": "countdown", "stopped": "close", "shutdown": "shutdown",
            "sync": "sync", "shed": "shed"}.get(kind, "message")


def uptime_seconds(path="/proc/uptime"):
    try:
        with open(path) as f:
            return float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def read_safe_shutdown(path=None):
    """The safe shutdown setting from the user config. Off unless it is turned on."""
    try:
        with open(path or USER_CONFIG_PATH) as f:
            return json.load(f).get(SAFE_SHUTDOWN_KEY) is True
    except (OSError, ValueError, AttributeError):
        return False


def write_safe_shutdown(on, path=None):
    """Store the setting in the user config, keeping everything else in it. True when written."""
    path = path or USER_CONFIG_PATH
    try:
        with open(path) as f:
            config = json.load(f)
        config = config if isinstance(config, dict) else {}
    except (OSError, ValueError):
        config = {}
    config[SAFE_SHUTDOWN_KEY] = bool(on)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(config, f, indent=2)
        return True
    except OSError:
        return False


# ---- Calibration: measure the pack resistance the load compensation uses (user-run, touches the SDR rail)
CALIBRATE_MIN_DELTA_A = 0.3          # the two load levels must differ by at least this, or dV/dI is noise


def resistance_from_pair(light, heavy):
    """Pack resistance from a lighter-load and a heavier-load (voltage, signed current) reading. V = OCV + I x
    R, so R = (V_light - V_heavy) / (I_light - I_heavy). None when the load barely changed."""
    if not (isinstance(light, dict) and isinstance(heavy, dict)):
        return None
    di = light.get("current", 0) - heavy.get("current", 0)
    if abs(di) < CALIBRATE_MIN_DELTA_A:
        return None
    return round(abs((light.get("voltage", 0) - heavy.get("voltage", 0)) / di), 3)


def calibrate_resistance(sample_fn, get_sdr, set_sdr, sleep_fn, steps=3, settle=1.5):
    """Measure the pack resistance by toggling the SDR rail between two load levels, R = dV/dI, the median of a
    few steps. The rail is always put back to how it was found. (R or None, detail). Pure but for the injected
    hardware functions, so it tests with fakes."""
    start = get_sdr()
    if start not in ("on", "off"):
        return None, {"error": "the SDR rail state could not be read"}
    readings = []
    try:
        for _ in range(steps):
            set_sdr(False)
            sleep_fn(settle)
            light = sample_fn()
            set_sdr(True)
            sleep_fn(settle)
            heavy = sample_fn()
            r = resistance_from_pair(light, heavy)
            if r is not None:
                readings.append(r)
    finally:
        set_sdr(start == "on")
    if not readings:
        return None, {"error": "the load barely changed, so the resistance could not be measured", "usable": 0}
    r = round(median(readings), 3)
    sane = RESISTANCE_MIN <= r <= RESISTANCE_MAX
    return (r if sane else None), {"r": r, "default": CELL_RESISTANCE, "usable": len(readings),
                                   "sane": sane, "readings": readings}


def sdr_in_use(runner=subprocess.run):
    """True when something is using the SDR, so calibration (which toggles its rail) must refuse."""
    try:
        if readsb_service_running():
            return True
    except Exception:
        pass
    try:
        r = runner(["pgrep", "-f", "rtl_|sdrpp|SDR\\+\\+|soapy|dump1090"], capture_output=True, text=True, timeout=5)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _calibrate_sdr():
    pin = GPIO_MAP.get("SDR")
    if pin is None:
        return None, {"error": "this board has no SDR rail"}

    def get_sdr():
        state, _ = GpioController.get_pin_state(pin)
        return "on" if state else "off"

    return calibrate_resistance(Telemetry.battery_v_i_w, get_sdr,
                                lambda on: GpioController.set_gpio(pin, bool(on)), time.sleep)


# ---- Black box: below LOW, record the readings to the card so a freeze can be studied afterwards. A marker is
# set with each record and cleared on a clean shutdown or a recovery; if it survives to the next boot, the unit
# died unexpectedly on a low battery and the last reading is surfaced so the thresholds can be tuned.
BLACKBOX_MAX = 50                    # the file keeps only the last this-many entries


def blackbox_path():
    return os.path.join(os.path.expanduser("~/.local/state/aiov2_ctl"), "battery-blackbox.jsonl")


def blackbox_marker_path():
    return os.path.join(os.path.expanduser("~/.local/state/aiov2_ctl"), "battery-blackbox.marker")


def blackbox_entry(t, level, undervoltage=False, now=None):
    """One record from a trusted_battery reading."""
    return {"t": round(now if now is not None else time.time()), "level": level,
            "volts": (t or {}).get("volts"), "volts_min": (t or {}).get("volts_min"),
            "amps": (t or {}).get("amps"), "ocv": (t or {}).get("ocv"), "undervoltage": bool(undervoltage)}


def _fsync_write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def blackbox_record(entry, path=None, marker=None, cap=BLACKBOX_MAX):
    """Append one entry (keeping only the last `cap`) and set the marker, both fsynced to the card."""
    path, marker = path or blackbox_path(), marker or blackbox_marker_path()
    try:
        lines = []
        if os.path.exists(path):
            with open(path) as f:
                lines = [l for l in f.read().splitlines() if l.strip()]
        lines = (lines + [json.dumps(entry)])[-cap:]
        _fsync_write(path, "\n".join(lines) + "\n")
        _fsync_write(marker, json.dumps(entry))
        return True
    except (OSError, TypeError, ValueError):
        return False


def blackbox_unclean(marker=None):
    """The marker's entry if it survived (an unclean death after a low-battery record), else None. Reads only."""
    try:
        with open(marker or blackbox_marker_path()) as f:
            e = json.loads(f.read())
        return e if isinstance(e, dict) else None
    except (OSError, ValueError):
        return None


def blackbox_clear(marker=None):
    """Clear the marker: a clean shutdown, or the battery recovered."""
    try:
        os.remove(marker or blackbox_marker_path())
        return True
    except OSError:
        return False


def blackbox_note(entry):
    """A one-line summary of a surviving record, for --brownout-check and --battery-guard status."""
    if not entry:
        return ""
    return (f"the unit last shut down uncleanly on a low battery: {entry.get('volts_min', entry.get('volts'))} V "
            f"at {entry.get('amps')} A ({entry.get('ocv')} V at rest, level {entry.get('level')}"
            + (", under-voltage flagged" if entry.get("undervoltage") else "") + "). Tune the thresholds if this "
            "was earlier than expected. Cleared now.")



def battery_guard_report(power, safe_on=False, uptime=None, undervoltage=False, load_shed=False,
                         last_unclean=None):
    """What --battery-guard status shows, as plain data (also in --status --json as battery_guard). Stateless:
    one reading, so the peak draw is this reading's own current."""
    t = trusted_battery(power)
    if t is None:
        return {"reading": False, "safe_shutdown": bool(safe_on), "load_shed": bool(load_shed),
                "applied_by": GUARD_APPLIED_BY}
    peak = abs(t["amps"]) if isinstance(t["amps"], (int, float)) else 0.0
    cut = cutout_decision(t["volts_min"], peak, t["charging"], t["discharging"], t["ocv"], undervoltage)
    predicted = predict_min_volts(t["ocv"], peak + PEAK_CURRENT_HEADROOM_A)
    level = "cutout" if cut else guard_level(t["percent"], t["charger"], ocv=t["ocv"])
    return {"reading": True, "level": level_text(t["percent"], t["estimated"]), "percent": t["percent"],
            "estimated": t["estimated"], "gauge_percent": t["gauge"], "gauge_overridden": t["estimated"],
            "volts": t["volts"], "volts_min": t["volts_min"], "amps": t["amps"], "ocv": t["ocv"],
            "predicted_min_volts": predicted, "cutout_floor": cutout_floor_for(peak),
            "charger": t["charger"], "discharging": t["discharging"], "undervoltage": bool(undervoltage),
            "warning": level, "under_floor": cut is not None, "safe_shutdown": bool(safe_on),
            "load_shed": bool(load_shed), "uptime": uptime, "applied_by": GUARD_APPLIED_BY, "note": SHED_NOTE,
            "cell_resistance": active_resistance(), "last_unclean": last_unclean,
            "thresholds": {"low_pct": BATTERY_LOW_PCT, "critical_pct": BATTERY_CRITICAL_PCT,
                           "warn_ocv": WARN_OCV, "warn_hold_s": WARN_HOLD_S, "critical_ocv": CRITICAL_OCV,
                           "clear_margin_v": LEVEL_CLEAR_MARGIN_V, "average_s": GUARD_AVERAGE_S,
                           "freeze_floor_v": FREEZE_FLOOR_V, "cutout_floor_low_v": CUTOUT_RAW_LOW_LOAD_V,
                           "cutout_floor_high_v": CUTOUT_RAW_HIGH_LOAD_V, "cutout_hold_s": CUTOUT_HOLD_S,
                           "cutout_now_v": CUTOUT_NOW_V, "countdown_s": SAFE_SHUTDOWN_COUNTDOWN_S,
                           "snooze_s": SAFE_SHUTDOWN_SNOOZE_S, "boot_grace_s": SAFE_SHUTDOWN_BOOT_GRACE_S,
                           "resistance_ohm": CELL_RESISTANCE}}


def shutdown_allowed(report, latched=False):
    """(yes, why) for the final check before poweroff: the setting is on, no charger, the unit is past the boot
    grace, and either this reading is under the cut-out floor or the guard has already latched the cut-out
    (`latched`), so a bounce to just above the floor between the countdown and this check cannot cancel it."""
    if not report.get("reading"):
        return False, "there is no battery reading"
    if not report.get("safe_shutdown"):
        return False, "safe shutdown is off"
    if report.get("charger"):
        return False, "a charger is connected"
    if not (report.get("under_floor") or latched):
        return False, f"the cell is at {report.get('volts_min', report.get('volts'))} V, above the cut-out floor"
    if not isinstance(report.get("uptime"), (int, float)) or report["uptime"] < SAFE_SHUTDOWN_BOOT_GRACE_S:
        return False, "the unit has only just started"
    return True, "the battery is about to cut out"


def safe_poweroff(runner=subprocess.run, systemctl=None):
    """A clean poweroff through sudo's exact rule (aiov2_ctl --setup-sudoers). (ok, message)."""
    systemctl = systemctl or shutil.which("systemctl") or "/usr/bin/systemctl"
    try:
        blackbox_clear()                                               # a clean shutdown, not a freeze
        runner(["sync"], capture_output=True, text=True, timeout=60)   # brown-outs corrupt cards: flush first
        r = runner(["sudo", "-n", systemctl, "poweroff"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"could not shut down: {e}"
    if r.returncode != 0:
        return False, "could not shut down without a password. Run once: sudo aiov2_ctl --setup-sudoers"
    return True, "shutting down"


def poweroff_permitted(runner=subprocess.run, systemctl=None):
    """True when sudo will run systemctl poweroff without a password, checked without running it (sudo -n -l).
    Used so turning the setting on can warn at once if the sudoers rule is missing, rather than failing
    silently at the worst moment."""
    systemctl = systemctl or shutil.which("systemctl") or "/usr/bin/systemctl"
    try:
        r = runner(["sudo", "-n", "-l", systemctl, "poweroff"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def undervoltage_now(throttled):
    """Bit 0 of vcgencmd's throttled word: the Pi is browning out right now. Accepts the int or its hex text
    ('throttled=0x50005' or '0x50005'). False when it cannot be read."""
    if isinstance(throttled, bool):
        return False
    if isinstance(throttled, str):
        text = throttled.split("=")[-1].strip()
        try:
            throttled = int(text, 16 if text.lower().startswith("0x") else 10)
        except ValueError:
            return False
    return isinstance(throttled, int) and bool(throttled & 0x1)


def read_undervoltage(runner=subprocess.run):
    """The Pi's live under-voltage flag, or False when vcgencmd is not there."""
    try:
        r = runner(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return undervoltage_now(r.stdout if r.returncode == 0 else "")


def read_load_shed(path=None):
    """The load-shed setting (part of the opt-in shutdown). Off unless turned on."""
    try:
        with open(path or USER_CONFIG_PATH) as f:
            return json.load(f).get(LOAD_SHED_KEY) is True
    except (OSError, ValueError, AttributeError):
        return False


def _write_setting(key, value, path=None):
    path = path or USER_CONFIG_PATH
    try:
        with open(path) as f:
            config = json.load(f)
        config = config if isinstance(config, dict) else {}
    except (OSError, ValueError):
        config = {}
    config[key] = bool(value)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(config, f, indent=2)
        return True
    except OSError:
        return False


def write_load_shed(on, path=None):
    return _write_setting(LOAD_SHED_KEY, on, path)


# The AXP228 on this board: systemctl poweroff halts the CM5 but does NOT always cut the PMIC rails, so a
# "powered off" unit can still trickle the cell down. The load-shed step and the sync are what actually protect
# the card and buy time; a user who wants the rails truly dead should hold the power button after it halts.
SHED_NOTE = ("note: on this board poweroff halts the system but may not cut the AXP228 rails, so the cell can "
             "keep draining slowly; the sync and the load-shed are the real protection")


def shed_load(sdr_off=None, dim=None, governor=None):
    """The opt-in load-shed, first step of the countdown: SDR rail off, screen to minimum, governor powersave,
    then flush the card. Each step is injected so it is testable and best effort; nothing here is a rail the
    user did not already give the app. Returns the list of steps done."""
    done = []
    for name, fn in (("sdr", sdr_off), ("brightness", dim), ("governor", governor)):
        if fn is None:
            continue
        try:
            fn()
            done.append(name)
        except Exception:
            pass
    try:
        os.sync()
        done.append("sync")
    except Exception:
        pass
    return done


def set_backlight_percent(percent, base="/sys/class/backlight"):
    """Set every backlight to `percent` of its maximum, best effort (needs write access to the sysfs node)."""
    try:
        names = os.listdir(base)
    except OSError:
        return False
    done = False
    for name in names:
        try:
            with open(os.path.join(base, name, "max_brightness")) as f:
                mx = int(f.read().strip())
            value = max(1, min(mx, round(mx * max(0, min(100, percent)) / 100)))
            with open(os.path.join(base, name, "brightness"), "w") as f:
                f.write(str(value))
            done = True
        except (OSError, ValueError):
            continue
    return done


def set_cpu_governor(governor, base="/sys/devices/system/cpu"):
    """Set every CPU's scaling governor, best effort (needs root; it just eases peak draw while shedding)."""
    try:
        cpus = [n for n in os.listdir(base) if n.startswith("cpu") and n[3:].isdigit()]
    except OSError:
        return False
    done = False
    for cpu in cpus:
        try:
            with open(os.path.join(base, cpu, "cpufreq", "scaling_governor"), "w") as f:
                f.write(governor)
            done = True
        except OSError:
            continue
    return done


def battery_guard_lines(report):
    if not report.get("reading"):
        return ["Battery guard: no battery reading.", f"Safe shutdown: {'on' if report['safe_shutdown'] else 'off'}"]
    gauge = f"{report['gauge_percent']}%" + (" (overridden by the voltage estimate)" if report["gauge_overridden"] else "")
    pred = report.get("predicted_min_volts")
    return [f"Level shown    : {report['level']}",
            f"Gauge says     : {gauge}",
            f"Voltage        : {report['volts']} V ({report.get('volts_min')} V lowest) at {report['amps']:+.2f} A "
            f"(about {report['ocv']} V at rest)",
            f"Predicted dip  : {pred} V at the recent peak draw (floor {report.get('cutout_floor')} V)",
            f"Under-voltage  : {'yes, the Pi reports a brown-out now' if report.get('undervoltage') else 'no'}",
            f"Charger        : {'connected' if report['charger'] else 'not connected'}",
            f"Warning        : {report['warning']}" + (" (about to cut out)" if report["under_floor"] else ""),
            f"Safe shutdown  : {'on' if report['safe_shutdown'] else 'off'}"
            + (", load-shed on" if report.get("load_shed") else ""),
            f"Applied by     : {report['applied_by']}"] + (
            [f"Last unclean   : {blackbox_note(report['last_unclean'])}"] if report.get("last_unclean") else [])


BATTERY_GUARD_USAGE = ("Usage: aiov2_ctl --battery-guard status [--json] | on | off | shed on|off | "
                       "check [--json]\n"
                       "  status      the level shown, the gauge, volts, amps, the prediction and the settings\n"
                       "  on|off      shut down safely when the battery is about to cut out (off by default)\n"
                       "  shed on|off also free power first (SDR off, screen dim, governor), part of the opt-in\n"
                       "  check       one evaluation: says what it would do, and never shuts down by itself")


def battery_guard_command(args, power_fn=None, config_path=None, uptime_fn=uptime_seconds,
                          runner=subprocess.run, undervoltage_fn=None, shed_fn=shed_load,
                          sdr_in_use_fn=None, calibrate_fn=None, unclean_fn=None, out=print):
    """--battery-guard. `check --shutdown-now` is the one path that acts: the tray and the app call it at the
    end of their countdown, with --latched so a last-moment bounce above the floor cannot cancel it."""
    sub = args[0] if args else "status"
    uv = (undervoltage_fn or read_undervoltage)
    if sub in ("on", "off"):
        if not write_safe_shutdown(sub == "on", config_path):
            out(f"Could not write {config_path or USER_CONFIG_PATH}.")
            return 1
        out(f"Safe shutdown is {sub}." + (" It is applied by " + GUARD_APPLIED_BY + "." if sub == "on" else ""))
        if sub == "on" and not poweroff_permitted(runner):
            out("Warning: sudo will not run 'systemctl poweroff' without a password, so the safe shutdown "
                "cannot act. Run once: sudo aiov2_ctl --setup-sudoers")
        return 0
    if sub == "calibrate":
        if "--yes" not in args[1:]:
            out("Calibration briefly toggles the SDR rail to measure the pack's resistance. It is put back "
                "afterwards. Re-run with --yes to allow it: aiov2_ctl --battery-guard calibrate --yes")
            return 2
        if (sdr_in_use_fn or sdr_in_use)():
            out("The SDR is in use, and calibration would interrupt it. Stop the SDR first, then re-run.")
            return 1
        r, detail = (calibrate_fn or _calibrate_sdr)()
        if r is None:
            out(f"Calibration failed: {detail.get('error', 'no usable steps')}.")
            return 1
        write_resistance(r)
        apply_configured_resistance()
        out(f"Measured pack resistance: {r} ohm, from {detail.get('usable')} steps "
            f"(default {CELL_RESISTANCE} ohm, {abs(r - CELL_RESISTANCE):.3f} ohm away). Stored and now in use.")
        return 0
    if sub == "shed":
        want = args[1] if len(args) > 1 else ""
        if want not in ("on", "off"):
            out(BATTERY_GUARD_USAGE)
            return 2
        if not write_load_shed(want == "on", config_path):
            out(f"Could not write {config_path or USER_CONFIG_PATH}.")
            return 1
        out(f"Load shedding is {want}. It is part of the opt-in safe shutdown.")
        return 0
    if sub not in ("status", "check"):
        out(BATTERY_GUARD_USAGE)
        return 2
    power = (power_fn or Telemetry.power_summary)()
    unclean = (unclean_fn or blackbox_unclean)()
    report = battery_guard_report(power, read_safe_shutdown(config_path), uptime_fn(), uv(runner),
                                  read_load_shed(config_path), unclean)
    if sub == "status":
        out(json.dumps(report, indent=2) if "--json" in args else "\n".join(battery_guard_lines(report)))
        return 0
    allowed, why = shutdown_allowed(report, latched="--latched" in args[1:])
    if "--shutdown-now" in args[1:]:
        if not allowed:
            out(f"Not shutting down: {why}.")
            return 1
        if report.get("load_shed"):
            shed_fn()
        ok, msg = safe_poweroff(runner)
        out(msg)
        return 0 if ok else 1
    verdict = {"warning": report.get("warning"), "would_shut_down": allowed, "would_sync_first": allowed,
               "would_shed_load": allowed and report.get("load_shed"), "why": why,
               "note": "a single check never shuts down"}
    out(json.dumps(verdict, indent=2) if "--json" in args else
        f"Warning: {report.get('warning')}. Shutdown: "
        f"{'would count down, sync the card, then power off' if allowed else 'no'} ({why}). "
        + ("It would free power first (SDR off, dim, governor). " if verdict["would_shed_load"] else "")
        + "This check does nothing by itself.")
    return 0


# ---- Brown-out check: read only. Each item gives the state, whether it is a risk, and the fix, shown not run.
BROWNOUT_COMMIT_MIN = 60             # seconds between journal commits we recommend on the card
BROWNOUT_SUMMARY = ("The most valuable single step is the voltage guard with a sync before shutdown "
                    "(aiov2_ctl --battery-guard on), then the card's mount options, then capping peak draw.")


def brownout_item(item, state, risk, fix=""):
    return {"item": item, "state": state, "risk": bool(risk), "fix": fix}


def brownout_root_mount(mounts_text):
    """From /proc/mounts: is the root filesystem mounted with noatime and a long commit interval?"""
    for line in (mounts_text or "").splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[1] == "/":
            opts = parts[3].split(",")
            commit = next((o.split("=", 1)[1] for o in opts if o.startswith("commit=")), None)
            low = commit is None or not commit.isdigit() or int(commit) < BROWNOUT_COMMIT_MIN
            state = f"{parts[0]} {parts[2]} {parts[3]}"
            risk = low or "noatime" not in opts
            fix = ("In /etc/fstab, on the line for /, add to the options: noatime,commit=60 "
                   "(for example: PARTUUID=... / ext4 defaults,noatime,commit=60 0 1), then reboot. "
                   "A brown-out mid-write corrupts the card; fewer, batched writes narrow the window.")
            return brownout_item("SD card writes", state, risk, fix if risk else "")
    return brownout_item("SD card writes", "root filesystem not found in /proc/mounts", False)


def brownout_fsck(cmdline_text, fstab_text):
    """Will a browned-out card be repaired on the next boot? fsck.repair=yes, and a root fstab pass of 1."""
    repair = "fsck.repair=yes" in (cmdline_text or "").split()
    passno = None
    for line in (fstab_text or "").splitlines():
        parts = line.split()
        if len(parts) >= 6 and not parts[0].startswith("#") and parts[1] == "/":
            passno = parts[5]
    risk = not repair or passno != "1"
    fixes = []
    if not repair:
        fixes.append(f"add fsck.repair=yes to the single line in {boot_file('cmdline.txt')}")
    if passno != "1":
        fixes.append("set the last field of the / line in /etc/fstab to 1")
    state = f"fsck.repair={'yes' if repair else 'not set'}, root fsck pass {passno or 'not found'}"
    return brownout_item("Repair on boot", state, risk, ("; ".join(fixes) + ". Then a card hit by a brown-out "
                         "is checked and repaired at the next boot.") if fixes else "")


def brownout_logs(journald_text, log2ram_active):
    """Are logs kept in RAM (log2ram, or journald Storage=volatile)?"""
    volatile = any(l.strip().replace(" ", "") == "Storage=volatile" for l in (journald_text or "").splitlines())
    in_ram = bool(log2ram_active) or volatile
    state = "log2ram running" if log2ram_active else "journald Storage=volatile" if volatile else "logs written to the card"
    return brownout_item("Logs in RAM", state, not in_ram, "" if in_ram else
                         "Keeping the journal in RAM cuts card writes: set Storage=volatile in "
                         "/etc/systemd/journald.conf (logs are then lost at shutdown), or install log2ram. "
                         "Suggested only; nothing is installed.")


def brownout_peak_draw(config_text, governor):
    """arm_freq and the CPU governor. Reported only; changing them belongs to --power-profile."""
    freq = None
    for line in (config_text or "").splitlines():
        line = line.split("#", 1)[0].strip()
        if line.startswith("arm_freq="):
            freq = line.split("=", 1)[1].strip()
    gov = (governor or "").strip() or "unknown"
    risk = freq is None and gov in ("performance", "ondemand", "schedutil", "unknown")
    state = f"arm_freq {freq or 'default (uncapped)'}, governor {gov}"
    return brownout_item("Peak draw", state, risk, "" if not risk else
                         "CM5 peak draw is what sags the cells into the freeze. Capping it helps: "
                         "aiov2_ctl --power-profile battery (where available), or arm_freq=1800 in "
                         f"{boot_file('config.txt')}.")


def brownout_upower(upower_text):
    """upower's critical action works on the percentage, which this unit's gauge gets wrong."""
    vals = {}
    for line in (upower_text or "").splitlines():
        key, _, val = line.strip().partition("=")
        if key in ("CriticalPowerAction", "PercentageAction", "PercentageCritical", "UsePercentageForPolicy"):
            vals[key] = val.strip()
    if not vals:
        return brownout_item("upower", "no upower settings found", False,
                             "")
    state = ", ".join(f"{k}={v}" for k, v in vals.items())
    pct = vals.get("UsePercentageForPolicy", "true").lower() != "false"
    return brownout_item("upower", state, pct,
                         "upower acts on the battery percentage, which this unit's gauge gets wrong (100% while "
                         "nearly flat). Do not rely on it: the voltage guard is the real protection "
                         "(aiov2_ctl --battery-guard on)." if pct else "")


def brownout_report(sources, safe_on=False):
    """Every item from plain text sources: mounts, cmdline, fstab, journald, log2ram (bool), config, governor,
    upower. Nothing here reads or writes the system."""
    get = sources.get
    last = get("last_unclean")
    if last:
        items_extra = [brownout_item("Last freeze", blackbox_note(last), True, "")]
    else:
        items_extra = []
    guard = brownout_item("Voltage guard", f"safe shutdown {'on' if safe_on else 'off'}", not safe_on,
                          "" if safe_on else "aiov2_ctl --battery-guard on (it syncs the card, then powers off "
                          "when the battery is about to cut out, while the tray or the app is running)")
    items = [guard, brownout_root_mount(get("mounts")), brownout_fsck(get("cmdline"), get("fstab")),
             brownout_logs(get("journald"), get("log2ram")), brownout_peak_draw(get("config"), get("governor")),
             brownout_upower(get("upower"))]
    return {"items": items_extra + items, "risks": sum(i["risk"] for i in items_extra + items),
            "summary": BROWNOUT_SUMMARY, "applied": False}


def _read_text(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def brownout_sources(runner=subprocess.run):
    """The real sources, read only."""
    try:
        log2ram = runner(["systemctl", "is-active", "log2ram"], capture_output=True, text=True,
                         timeout=5).stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        log2ram = False
    return {"mounts": _read_text("/proc/mounts"),
            "cmdline": _read_text("/proc/cmdline") or _read_text(boot_file("cmdline.txt")),
            "fstab": _read_text("/etc/fstab"), "journald": _read_text("/etc/systemd/journald.conf"),
            "log2ram": log2ram, "config": _read_text(DOCTOR_CONFIG_PATH),
            "governor": _read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"),
            "upower": _read_text("/etc/UPower/UPower.conf"), "last_unclean": blackbox_unclean()}


def brownout_lines(report):
    out = ["Brown-out check (read only: nothing is changed)"]
    for i in report["items"]:
        out.append(f"[{'RISK' if i['risk'] else ' ok '}] {i['item']}: {i['state']}")
        if i["fix"]:
            out.append(f"        fix: {i['fix']}")
    out.append(report["summary"])
    return out


def brownout_doctor(report):
    """One --doctor line."""
    risky = [i["item"] for i in report["items"] if i["risk"]]
    if not risky:
        return [("ok", "Brown-out: the card and the battery guard are set up to survive a flat battery.")]
    return [("info", f"Brown-out: {len(risky)} things to harden ({', '.join(risky)}). "
                     "See: aiov2_ctl --brownout-check. " + BROWNOUT_SUMMARY)]


def brownout_command(args, sources_fn=brownout_sources, out=print):
    report = brownout_report(sources_fn(), read_safe_shutdown())
    if "--json" in args:
        out(json.dumps(report, indent=2))
        return 0
    lines = brownout_lines(report)
    guard = _usb_guard_module()
    if guard and guard.is_affected():
        lines.append("Note: this unit is marked affected by the USB-rail brown-out issue (internal Wi-Fi/BT "
                     "card); the internal USB rail is kept off. See: aiov2_ctl --usb-rail-check.")
    out("\n".join(lines))
    return 0




def status_data():
    """Everything --status shows, as plain data, for the GUI and other tools."""
    rails = {}
    for name, pin in GPIO_MAP.items():
        state_bool, _source = GpioController.get_pin_state(pin)
        rails[name] = "on" if state_bool else "off"
    summary = Telemetry.power_summary()
    ignored, taken = Telemetry.last_discarded
    firmware = read_throttled()
    return {
        "board_profile": BOARD_PROFILE,
        "firmware_power": firmware_power_flags(firmware),
        "rails": rails,
        "power": summary,
        "gauge_ignored": {"ignored": ignored, "taken": taken},
        "gauge_warning": bool(summary and gauge_disagrees(summary)),
        "battery_guard": battery_guard_report(summary, read_safe_shutdown(), uptime_seconds(),
                                              bool(firmware_power_flags(firmware)["undervoltage_now"]),
                                              read_load_shed(), blackbox_unclean()),
        "companions": detect_companions(),
    }


def show_status():
    print(f"AIO {BOARD_PROFILE} Status")
    print("====================")

    debug = os.environ.get("AIOV2_CTL_DEBUG") == "1"

    for f, p in GPIO_MAP.items():
        state_bool, source = GpioController.get_pin_state(p)
        state = "ON" if state_bool else "OFF"
        if debug:
            print(f"{f:<5} GPIO{p}: {state} ({source})")
        else:
            print(f"{f:<5} GPIO{p}: {state}")

    print("--------------------")
    print(companions_summary_line(detect_companions()))
    print("--------------------")

    throttled = read_throttled()
    print_firmware_power(throttled)
    if throttled is not None and throttled & 1:
        print("Warning: the Pi reports under-voltage now.")
    summary = Telemetry.power_summary()
    ignored, taken = Telemetry.last_discarded
    if not summary:
        if taken:
            print("Power: n/a (battery gauge readings were not believable. Check the battery contacts.)")
        else:
            print("Power: n/a")
        return

    print(f"Source    : {summary['source']}")
    print(f"Status    : {summary['status']}")
    print(f"Capacity  : {capacity_text(summary)}")
    print(f"Direction : {summary['direction']}")
    print(f"Mode      : {summary['mode']}")
    print(f"Voltage   : {summary['voltage']} V")
    print(f"Current   : {summary['current']} A")
    print(f"Power     : {summary['power']} W")
    warning = gauge_warning_text(summary)
    if warning:
        print(f"Warning   : {warning}")
    if ignored:
        print(f"Gauge     : {ignored} of {taken} readings ignored as implausible. "
              "If this keeps happening, check the battery contacts.")

# ==============================
# Sampling / Measurement
# ==============================
# ==============================
# Doctor: read only health checks for the uConsole
# ==============================
# Everything here only reads. Each check takes plain text in and returns a list
# of (level, message), where level is "ok", "info" or "warn", so it can be
# tested without a uConsole. Sources are in the README.
def boot_file(name, exists=os.path.exists):
    """Where the Pi firmware's config.txt or cmdline.txt lives: /boot/firmware on Pi OS bookworm and later,
    /boot on older images and Kali's Pi images. /boot/firmware when neither is there."""
    for base in ("/boot/firmware", "/boot"):
        path = f"{base}/{name}"
        if exists(path):
            return path
    return f"/boot/firmware/{name}"


DOCTOR_CONFIG_PATH = boot_file("config.txt")
KERNEL_PACKAGES = ("clockworkpi-kernel", "akrex-kernel")
EEPROM_MIN_DATE = "2025-01-06"   # Rex's Trixie post: CM5 Lite needs newer than this


def _doctor_cmd(args, timeout=10):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def _config_lines(text):
    return [l.strip() for l in (text or "").splitlines()
            if l.strip() and not l.strip().startswith("#")]


def check_rtc(config_text, rtc_names, dmesg_text):
    lines = _config_lines(config_text)
    rtc_off = "dtparam=rtc=off" in lines
    overlay = any(l.startswith("dtoverlay=i2c-rtc") and "pcf85063" in l for l in lines)
    out = []
    if rtc_off and not overlay:
        out.append(("warn", "RTC: dtparam=rtc=off is set but there is no i2c-rtc,pcf85063a overlay, so there is no clock at all. "
                            "Add: dtoverlay=i2c-rtc,pcf85063a,i2c_csi_dsi0 under [pi5]."))
    elif overlay:
        out.append(("ok", "RTC: AIO clock overlay is in config.txt."))
    if overlay and not any("pcf85063" in n for n in rtc_names):
        out.append(("warn", "RTC: the overlay is set but no pcf85063 clock registered. Check the board is seated."))
    if dmesg_text and "POR issue detected" in dmesg_text:
        out.append(("info", "RTC: the clock reported a power on reset at boot. If the time is wrong after power off, "
                            "check the CR1220 battery is fitted, tight and not flat, then set it once with: "
                            "sudo hwclock --systohc"))
    if dmesg_text and "hctosys: unable to read" in dmesg_text:
        out.append(("info", "RTC: the system could not read the clock at boot. It is harmless once the clock is set."))
    return out


def check_kernel(installed, sim_upgrade_text):
    out = []
    if any(p in installed for p in KERNEL_PACKAGES):
        out.append(("ok", "Kernel: uConsole kernel package is installed (" +
                    ", ".join(p for p in KERNEL_PACKAGES if p in installed) + ")."))
    else:
        out.append(("warn", "Kernel: no clockworkpi-kernel or akrex-kernel package found. If you upgraded recently, "
                            "try: sudo apt install clockworkpi-cm-firmware akrex-kernel"))
    removing = [name for name in parse_sim_upgrade(sim_upgrade_text)["remove"]
                if re.search(r"kernel|linux-image|clockworkpi|firmware", name)]
    if removing:
        out.append(("warn", "Upgrade: a full-upgrade would REMOVE " + ", ".join(removing) +
                            ". Do not upgrade until you know why."))
    elif sim_upgrade_text is not None:
        out.append(("ok", "Upgrade: a full-upgrade would not remove any kernel or firmware package."))
    return out


def check_eeprom(version_text):
    m = re.search(r"(\d{4})/(\d{2})/(\d{2})|(\d{4}-\d{2}-\d{2})", version_text or "")
    if not m:
        return [("info", "EEPROM: could not read the bootloader version.")]
    date = m.group(4) or f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    if date <= EEPROM_MIN_DATE:
        return [("warn", f"EEPROM: bootloader is dated {date}. A CM5 Lite should be newer than {EEPROM_MIN_DATE}. "
                         + rpi_eeprom_hint("Check with: sudo rpi-eeprom-update"))]
    return [("ok", f"EEPROM: bootloader is dated {date}.")]


def check_config(config_text):
    lines = _config_lines(config_text)
    out = []
    if "dtparam=spi=on" in lines:
        out.append(("warn", "config.txt: dtparam=spi=on disables the backlight on the CM5. Use dtoverlay=spi1-1cs instead."))
    if any(l.startswith("disable_audio_dither") for l in lines):
        out.append(("info", "config.txt: disable_audio_dither is not recommended on the uConsole."))
    if any(l.startswith("gpio=11=op") for l in lines):
        out.append(("info", "config.txt: gpio=11=op,dh is for the CM3 only."))
    if not out:
        out.append(("ok", "config.txt: no known problem settings."))
    return out


def check_alsa(version):
    if version and version.startswith("1.2.14-1") and not version.startswith("1.2.14-2"):
        return [("info", f"Audio: alsa-utils {version} has a known udev rule typo (Debian bug 1093057). "
                         "It only prints a warning at boot.")]
    return []


def check_battery(summary, throttled):
    out = []
    if summary:
        if summary.get("capacity_source") == "voltage":
            out.append(("warn", f"Battery: the gauge says {summary.get('capacity_gauge')}% but the cell voltage "
                                f"({summary['voltage']} V at {summary.get('current')} A) rules that out, so the gauge "
                                f"is being overridden: the level shown everywhere is the voltage estimate, "
                                f"~{summary['capacity']}%. Plug in if that is low."))
        elif gauge_disagrees(summary):
            out.append(("warn", f"Battery: gauge says {summary['capacity']}% but the cell is at {summary['voltage']} V. "
                                "One cell may be flat or not making contact."))
        else:
            out.append(("ok", f"Battery: {summary['capacity']}% at {summary['voltage']} V."))
    else:
        out.append(("warn", "Battery: the gauge gave no believable reading. Check the battery contacts."))
    if throttled is not None and throttled != 0:
        out.append(("warn", f"Power: the Pi reports under voltage or throttling (0x{throttled:x}). "
                            "Check the charger, cable and battery."))
    elif throttled == 0:
        out.append(("ok", "Power: no undervoltage or throttling since boot."))
    return out


def check_boot_rails(system_cfg, user_cfg):
    """
    The boot service only reads the system config. A rails_on_boot entry in the
    user config (left by a --boot-rail run without sudo) is ignored at boot, so
    say when the two disagree. Reports only, never edits either file.
    """
    if not isinstance(user_cfg, dict) or "rails_on_boot" not in user_cfg:
        return [("ok", "Boot rails: no stray boot settings in your user config.")]
    system = _rails_on_boot_from_config(system_cfg if isinstance(system_cfg, dict) else {})
    user = _rails_on_boot_from_config(user_cfg)
    differ = [f for f in GPIO_MAP if system.get(f) != user.get(f)]
    if not differ:
        return [("ok", "Boot rails: user and system boot settings agree.")]
    wants = ", ".join(f"{f} {'on' if user[f] else 'off'}" for f in differ)
    has = ", ".join(f"{f} {'on' if system[f] else 'off'}" for f in differ)
    return [("info", f"Boot rails: your user config ({USER_CONFIG_PATH}) says {wants}, but the system config "
                     f"({CONFIG_PATH}) says {has}. The boot service only reads the system config, so the user "
                     "entry is ignored. Boot states are set with: sudo aiov2_ctl --boot-rail <RAIL> on|off")]


def check_usb_radio_errors(dmesg_text):
    """Surface the revised board's reported probe/reset errors without touching either radio."""
    if not (dmesg_text or "").strip():
        return [("info", "USB radios: kernel log unavailable; probe and reset errors could not be checked.")]
    results = []
    for pattern, description in (
        (r"^(?=.*\bmt7921u\b).*\bprobe\b.*\bfailed\b", "MediaTek Wi-Fi probe failure"),
        (r"\bBluetooth:\s+hci\d+:\s+Opcode\s+0x0c03\s+failed:", "Bluetooth controller reset failure"),
    ):
        matcher = re.compile(pattern, re.I)
        matches = [line.strip() for line in dmesg_text.splitlines() if matcher.search(line)]
        if matches:
            results.append(("warn", f"USB radios: {description} ({len(matches)} log entries). "
                            f"Latest: {matches[-1]}. Check the current adapter state and boot rail journal; "
                            "a logged failure alone does not establish whether the adapter recovered."))
    return results


def check_storage(root_options, dmesg_text):
    out = []
    if root_options and "ro" in root_options.split(","):
        out.append(("warn", "Storage: the root filesystem is read only. The system may have found errors."))
    errors = [l for l in (dmesg_text or "").splitlines()
              if re.search(r"EXT4-fs.*(error|warning)|mmc\d.*(error|timeout)|I/O error", l, re.I)]
    if errors:
        out.append(("warn", f"Storage: {len(errors)} filesystem or card error line(s) in this boot's kernel log. "
                            "Back up, then run fsck from another machine. Latest: " + errors[-1].strip()))
    if not out:
        out.append(("ok", "Storage: root is read write with no filesystem errors this boot."))
    return out


def check_mesh(known, active, rail, spi_node):
    """
    The LoRa radio needs two things: the LORA rail on and meshtasticd running.
    known: meshtasticd has a unit file (None or False means it is not set up,
    so say nothing). active: the service is running. rail: 'on', 'off' or None.
    """
    if not known or rail is None:
        return []
    if rail == "on" and active:
        if not spi_node:
            return [("warn", "Mesh: LORA rail is on and meshtasticd is running, but /dev/spidev1.0 "
                             f"is missing. Check 'dtoverlay=spi1-1cs' in {DOCTOR_CONFIG_PATH}.")]
        return [("ok", "Mesh: LORA rail on and meshtasticd running.")]
    if rail == "on":
        return [("warn", "Mesh: LORA rail is on but meshtasticd is not running. "
                         "Start it with: sudo systemctl start meshtasticd")]
    if active:
        return [("warn", "Mesh: meshtasticd is running but the LORA rail is off, so the radio has no power. "
                         "Turn it on with: aiov2_ctl LORA on")]
    return [("info", "Mesh: idle (LORA rail off, meshtasticd stopped). Turn the rail on, then "
                     "start meshtasticd, to use it.")]


def parse_iw_modes(text):
    """The interface modes listed under 'Supported interface modes:' in 'iw phy' output, as a list of lower case
    names (for example ['managed', 'monitor']), or None when the output has no such list."""
    modes, inside = None, False
    for line in (text or "").splitlines():
        if re.match(r"^\s*Supported interface modes:", line):
            modes, inside = [], True
            continue
        if inside:
            m = re.match(r"^\s*\*\s*(.+?)\s*$", line)
            if not m:
                inside = False
                continue
            modes.append(m.group(1).lower())
    return modes


def parse_iw_link_freq(text):
    """The frequency in MHz from 'iw dev <iface> link' when connected, or None when not connected."""
    if not text or "Connected to" not in text:
        return None
    m = re.search(r"^\s*freq:\s*(\d+)", text, re.M)
    return int(float(m.group(1))) if m else 0


def check_wifi_monitor(iface, driver, kernel, iw_found, phy_text, link_text):
    """
    What can be told about listening (monitor mode) on the internal card without changing anything.
    iface: its interface name, or None when the card is not present (it is on a switchable power rail and is
    often off). phy_text: 'iw phy <phy> info' output, link_text: 'iw dev <iface> link' output. Advertising
    monitor mode does not prove it works on this kernel; only a real listen shows that.
    """
    if not iface:
        return [("info", "Wi-Fi listening: the internal card (USB 0e8d:7961) is not present, so there is nothing "
                         "to check. It is on a switchable power rail and is often off.")]
    about = f"{iface}, driver {driver or 'unknown'}, kernel {kernel or 'unknown'}"
    if not iw_found:
        return [("info", f"Wi-Fi listening: {about}. 'iw' is not installed, so monitor mode support cannot be read. "
                         "Install it with: sudo apt install iw")]
    modes = parse_iw_modes(phy_text)
    out = []
    if modes is None:
        out.append(("info", f"Wi-Fi listening: {about}. Could not read the card's supported modes from 'iw phy'."))
    elif "monitor" in modes:
        out.append(("ok", f"Wi-Fi listening: {about}. The card advertises monitor mode. That it works on this "
                          "kernel is only shown by a real listen (Survey or Sense)."))
    else:
        out.append(("warn", f"Wi-Fi listening: {about}. The card does not advertise monitor mode, so Survey and "
                            "Sense cannot listen with it."))
    freq = parse_iw_link_freq(link_text)
    if freq is not None:
        where = f" on channel {freq_to_channel(freq)} ({freq} MHz)" if freq and freq_to_channel(freq) else ""
        out.append(("info", f"Wi-Fi listening: {iface} is connected to a network{where}. While it is connected the "
                            "card stays on that network's channel, so listening follows that channel; Survey and "
                            "Sense ask for it to be disconnected first."))
    return out


def _doctor_wifi_monitor():
    """Gather check_wifi_monitor's inputs. Reads only: sysfs, 'iw dev', 'iw phy ... info' and 'iw dev ... link'."""
    iface, driver = None, ""
    for radio in detect_wifi_radios():
        if radio["kind"] == "internal-usb":
            iface, driver = radio["name"], radio["driver"]
            break
    if not iface:
        return check_wifi_monitor(None, "", "", False, None, None)
    iw = _tool("iw")
    phy_text = link_text = None
    if iw:
        phy = (read_sysfs(os.path.join(SYS_NET, iface, "phy80211", "name")) or "").strip()
        if re.match(r"^[A-Za-z0-9_.-]{1,32}$", phy):
            phy_text = _doctor_cmd([iw, "phy", phy, "info"])
        link_text = _doctor_cmd([iw, "dev", iface, "link"])
    return check_wifi_monitor(iface, driver, os.uname().release, bool(iw), phy_text, link_text)


def boot_rail_journal_check():
    """Report the current boot's latest rail application from the service journal."""
    entries = _doctor_cmd([
        "journalctl", "--boot", "--unit", RAILS_BOOT_SERVICE, "--no-pager",
        "--output=cat", "--grep=^AIO boot rails: ", "--lines=1",
    ])
    latest = (entries or "").strip()
    if latest.startswith("AIO boot rails: succeeded: "):
        return ("ok", latest)
    if latest.startswith("AIO boot rails: failed: "):
        return ("warn", latest)
    if latest == "AIO boot rails: started":
        return ("warn", "Boot rails: application started but no result was recorded.")
    return ("info", "Boot rails: no result visible in the service journal for this boot.")


# Radio silence (#470): one switch that stops everything that can transmit, and puts it back afterwards.
RADIO_SILENCE_PATH = "/usr/local/share/aiov2_ctl/radio-silence.json"
RADIO_SILENCE_RFKILL = {"wifi": "wlan", "bluetooth": "bluetooth"}


def parse_rfkill_soft(text):
    """Map 'rfkill -n -o TYPE,SOFT' output to {"wifi": on, "bluetooth": on}. A radio counts as on if any
    device of that type is soft unblocked; a type with no devices is left out."""
    seen = {}
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        for name, kind in RADIO_SILENCE_RFKILL.items():
            if parts[0] == kind:
                seen[name] = seen.get(name, False) or parts[1] == "unblocked"
    return seen


def _silence_probe(cmd, codes=(0,)):
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=5,
                                env=dict(os.environ, LC_ALL="C"))
        if result.returncode in codes:
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _silence_lora():
    try:
        state, source = GpioController.get_pin_state(GPIO_MAP["LORA"])
        if source in ("pinctrl", "gpiod"):
            return state
    except Exception:
        pass
    return None


def radio_silence_snapshot():
    """Unknown readings must never be recorded as a powered-down radio."""
    raw = _silence_probe(["rfkill", "-n", "-r", "-o", "ID,TYPE,SOFT,DEVICE"])
    service = _silence_probe(["systemctl", "is-active", "meshtasticd"], (0, 3, 4))
    snap = {"lora": _silence_lora(), "mesh": {"active": True, "inactive": False,
            "failed": False, "unknown": False}.get(service), "devices": {}}
    if raw is None:
        snap["rfkill"] = None
    for row in (raw or "").splitlines():
        fields = row.split(None, 3)
        if len(fields) != 4 or not fields[0].isdecimal() or fields[2] not in ("blocked", "unblocked"):
            snap["rfkill"] = None
            break
        ident, kind, soft, device = fields
        for name, target in RADIO_SILENCE_RFKILL.items():
            if kind == target:
                enabled = soft == "unblocked"
                snap["devices"][ident] = [name, device, enabled]
                snap[name] = snap.get(name, False) or enabled
    return snap


def load_radio_silence():
    """Only a missing file means off. Preserve unreadable or damaged restore data."""
    try:
        with open(RADIO_SILENCE_PATH) as f:
            saved = json.load(f)
    except FileNotFoundError:
        return None
    before = saved.get("before") if isinstance(saved, dict) else None
    if (not isinstance(before, dict) or not {"mesh", "lora"} <= before.keys()
            or any(type(value) is not bool for key, value in before.items() if key != "devices")
            or not isinstance(before.get("devices", {}), dict)):
        raise ValueError("Damaged radio silence state")
    for ident, item in before.get("devices", {}).items():
        if (not ident.isdecimal() or not isinstance(item, list) or len(item) != 3
                or item[0] not in ("wifi", "bluetooth") or not isinstance(item[1], str)
                or type(item[2]) is not bool):
            raise ValueError("Damaged radio device state")
    if "devices" in before:
        for name in RADIO_SILENCE_RFKILL:
            if bool(before.get(name)) != any(item[0] == name and item[2] for item in before["devices"].values()):
                raise ValueError("Incomplete radio device state")
    return saved


def _radio_silence_run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _silence_set_rail(on):
    try:
        if GpioController.set_gpio(GPIO_MAP["LORA"], on) != 0:
            return False
        if on:
            time.sleep(0.5)
        return _silence_lora() is on
    except Exception:
        return False


def radio_silence_apply(snap):
    failed = set()
    for ident, (name, device, enabled) in snap["devices"].items():
        if enabled and not _radio_silence_run(["rfkill", "block", ident]):
            failed.add(name)
    if snap["mesh"] and not _radio_silence_run(["systemctl", "stop", "meshtasticd"]):
        failed.add("mesh")
    if snap["lora"] and not _silence_set_rail(False):
        failed.add("lora")
    live = radio_silence_snapshot()
    failed.update(k for k, v in live.items() if k != "devices" and v is not False)
    return sorted(failed)


def radio_silence_restore(before, live):
    """Only unblock an adapter that was enabled and still has the saved identity."""
    failed = set()
    devices = before.get("devices")
    if devices is None:
        # Older saves only knew the type. Do not guess between multiple adapters.
        devices = {}
        for name in RADIO_SILENCE_RFKILL:
            if before.get(name):
                matches = [(i, d) for i, (n, d, _) in live["devices"].items() if n == name]
                if len(matches) != 1:
                    failed.add(name)
                else:
                    ident, device = matches[0]
                    devices[ident] = [name, device, True]
    for ident, (name, device, enabled) in devices.items():
        current = live["devices"].get(ident)
        if not enabled:
            continue
        if not current or current[:2] != [name, device]:
            failed.add(name)
        elif not current[2] and not _radio_silence_run(["rfkill", "unblock", ident]):
            failed.add(name)
    if before["lora"] and not live["lora"] and not _silence_set_rail(True):
        failed.add("lora")
    if before["mesh"] and not live["mesh"]:
        if "lora" in failed or not _radio_silence_run(["systemctl", "start", "meshtasticd"]):
            failed.add("mesh")
    check = radio_silence_snapshot()
    for ident, item in devices.items():
        if item[2] and check["devices"].get(ident) != item:
            failed.add(item[0])
    for name in ("mesh", "lora"):
        if before[name] and not check[name]:
            failed.add(name)
    return sorted(failed)


def radio_silence_status():
    engaged = os.path.exists(RADIO_SILENCE_PATH)
    damaged = False
    try:
        saved = load_radio_silence() if engaged else None
    except PermissionError:
        saved = None  # A desktop reader can see the marker but not root's private restore data.
    except (OSError, ValueError):
        saved, damaged = None, True
    live = radio_silence_snapshot()
    transmitting = sorted(k for k, v in live.items() if v is True)
    unknown = sorted(k for k, v in live.items() if v is None)
    if damaged:
        unknown.append("restore data")
    return {"silent": engaged and not transmitting and not unknown, "engaged": engaged,
            "saved": saved["before"] if saved else None, "since": saved.get("since") if saved else None,
            "transmitting": transmitting, "live": live, "unknown": unknown}


def tray_radio_silence(on):
    """Use the same restricted controller command as the Power switch."""
    cmd = ["sudo", "-n", INSTALLED_PATH, "--radio-silence", "on" if on else "off", "--json"]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        data = json.loads(result.stdout)
        if isinstance(data, dict):
            if result.returncode == 0 and data.get("ok") is True:
                return True, "Wi-Fi, Bluetooth and LoRa off." if on else "Previous radio settings restored."
            if data.get("error"):
                return False, str(data["error"])
            if data.get("failed"):
                return False, "Incomplete. Check: " + ", ".join(data["failed"])
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        pass
    return False, "Could not confirm the switch. Check radio silence status and the sudoers setup."


def radio_silence_command(args):
    """--radio-silence on|off|status [--json]. The saved state is written before anything is switched off,
    and only removed once everything that was on is back, so an interrupted run can always be undone."""
    state = (args[0].lower() if args else "status")
    as_json = "--json" in args
    if state not in ("on", "off", "status"):
        print("Usage: aiov2_ctl --radio-silence on|off|status [--json]")
        return 1

    def report(result, lines):
        print(json.dumps(result, indent=2) if as_json else "\n".join(lines))

    if state == "status":
        st = radio_silence_status()
        if st["unknown"]:
            lines = ["Radio silence unverified. Cannot read: " + ", ".join(st["unknown"])]
        elif st["silent"]:
            lines = ["Radio silence: ON. Wi-Fi, Bluetooth and LoRa checked."]
        elif st["engaged"]:
            lines = ["Radio silence: ON, but these are live again: " + ", ".join(st["transmitting"]),
                     "Run: sudo aiov2_ctl --radio-silence on"]
        else:
            lines = ["Radio silence: OFF. Live: " + (", ".join(st["transmitting"]) or "nothing")]
        report(st, lines)
        return 0

    if os.geteuid() != 0:
        rerun_with_sudo(["--radio-silence", *args])

    def error(message):
        report({"ok": False, "error": message}, ["Radio silence: " + message])
        return 1

    try:
        fd = _take_flock(RADIO_SILENCE_PATH + ".lock", 0, "Another radio switch is in progress")
    except (OSError, AlreadyRunning) as exc:
        return error(str(exc))
    try:
        saved = load_radio_silence()
        if state == "off" and saved is None:
            report({"ok": True, "restored": [], "failed": []}, ["Radio silence is not on. Nothing to put back."])
            return 0
        live = radio_silence_snapshot()
        unknown = sorted(k for k, v in live.items() if v is None)
        if unknown:
            return error("Cannot read " + ", ".join(unknown) + ". Nothing changed.")
        if state == "on":
            if saved is None:
                saved = {"before": live, "since": int(time.time())}
                _atomic_write_json(RADIO_SILENCE_PATH, saved)
            elif "devices" in saved["before"]:
                before = saved["before"]
                added = False
                for ident, item in live["devices"].items():
                    previous = before["devices"].get(ident)
                    if previous and previous[:2] != item[:2]:
                        return error("Radio identity changed. Restore the original adapter first.")
                    if previous is None:
                        before["devices"][ident] = item
                        before[item[0]] = before.get(item[0], False) or item[2]
                        added = True
                if added:
                    _atomic_write_json(RADIO_SILENCE_PATH, saved)
            failed = radio_silence_apply(live)
            mark_rails_changed()
            report({"ok": not failed, "failed": failed, "saved": saved["before"]},
                   ["Radio silence: ON." if not failed else
                    "Radio silence incomplete. Check: " + ", ".join(failed)])
        else:
            before = saved["before"]
            failed = radio_silence_restore(before, live)
            restored = sorted(k for k, v in before.items() if v is True and k not in failed)
            mark_rails_changed()
            if not failed:
                os.remove(RADIO_SILENCE_PATH)
            report({"ok": not failed, "restored": restored, "failed": failed},
                   ["Radio silence: OFF. Put back: " + (", ".join(restored) or "nothing was on before")]
                   if not failed else ["Could not put back: " + ", ".join(failed) + ". Saved state kept."])
        return int(bool(failed))
    except (OSError, ValueError) as exc:
        return error(str(exc))
    finally:
        os.close(fd)


# Group membership in doctor (#486): the radios need these groups to work without sudo.
# Linking each group to the hardware that needs it is an idea from Spectral by Stephen Paul.
RADIO_GROUPS = ("plugdev", "dialout", "gpio", "netdev")
GROUP_REASONS = {
    "plugdev": "RTL-SDR and HackRF over USB",
    "dialout": "GPS and serial radios",
    "gpio": "the board power switches",
    "netdev": "Wi-Fi control",
}


def _group_list(groups):
    return ", ".join(f"{g} ({GROUP_REASONS[g]})" if g in GROUP_REASONS else g for g in groups)


def check_groups(user, member_of, existing, session=None):
    """Warn for each radio group that exists on this system and user is not in, with the exact usermod fix.

    session, when given, is the set of groups the running process actually has. A group the user is in
    per the group database but missing from session was added since login, so the fix is to log out and
    back in, not to run usermod again."""
    if not user or user == "root":
        return [("info", "Groups: running as root, so group membership was not checked.")]
    missing = [g for g in RADIO_GROUPS if g in existing and g not in member_of]
    stale = [] if session is None else [g for g in RADIO_GROUPS
                                        if g in existing and g in member_of and g not in session]
    results = []
    if missing:
        results.append(("warn", f"Groups: {user} is not in {_group_list(missing)}, so those need sudo. "
                                f"Fix: sudo usermod -aG {','.join(missing)} {user} (then log out and back in)."))
    if stale:
        results.append(("warn", f"Groups: {user} was added to {_group_list(stale)} since logging in, so this "
                                f"session does not have them yet. Fix: log out and back in (or reboot)."))
    if not results:
        present = [g for g in RADIO_GROUPS if g in existing]
        results.append(("ok", f"Groups: {user} is in " + (", ".join(present) or "no radio groups (none exist here)") + "."))
    return results


def _doctor_groups():
    import grp
    import pwd
    user = target_user() or pwd.getpwuid(os.getuid()).pw_name
    existing = {g.gr_name for g in grp.getgrall()}
    try:
        entry = pwd.getpwnam(user)
        primary = grp.getgrgid(entry.pw_gid).gr_name
    except (KeyError, TypeError):
        entry, primary = None, None
    member_of = {g.gr_name for g in grp.getgrall() if user in g.gr_mem}
    if primary:
        member_of.add(primary)
    session = None
    # Only compare live groups when this process is that user; under sudo they are root's.
    if entry is not None and os.getuid() == entry.pw_uid:
        session = set()
        for gid in os.getgroups() + [os.getgid()]:
            try:
                session.add(grp.getgrgid(gid).gr_name)
            except KeyError:
                pass
    return check_groups(user, member_of, existing, session)


def check_makers(mk, path=None):
    """Doctor line for the network-card maker list: its date and block counts, or that it is missing."""
    if mk is None:
        return [("info", "IEEE maker list: ops_agent not found, using the system 24-bit list")]
    try:
        return [("info", mk.summary(path or MAKERS_PATH or mk.MAKERS))]
    except Exception as e:
        return [("info", f"IEEE maker list could not be read ({e})")]


def doctor_command():
    config = None
    try:
        with open(DOCTOR_CONFIG_PATH) as f:
            config = f.read()
    except OSError:
        pass
    dmesg = _doctor_cmd(["dmesg"])
    rtc_names = []
    try:
        for d in sorted(os.listdir("/sys/class/rtc")):
            rtc_names.append(read_sysfs(f"/sys/class/rtc/{d}/name") or "")
    except OSError:
        pass
    pkgs = _doctor_cmd(["dpkg-query", "-W", "-f=${Package}\\n", *KERNEL_PACKAGES]) or ""
    sim = _doctor_cmd(["apt-get", "-s", "full-upgrade"], timeout=60)
    alsa = (_doctor_cmd(["dpkg-query", "-W", "-f=${Version}", "alsa-utils"]) or "").strip()
    throttled = None
    m = re.search(r"0x([0-9a-fA-F]+)", _doctor_cmd(["vcgencmd", "get_throttled"]) or "")
    if m:
        throttled = int(m.group(1), 16)
    root_opts = (_doctor_cmd(["findmnt", "-no", "OPTIONS", "/"]) or "").strip()

    results = []
    results += check_rtc(config, rtc_names, dmesg)
    results += check_kernel(set(pkgs.split()), sim)
    results += check_eeprom(_doctor_cmd(["vcgencmd", "bootloader_version"]))
    results += check_config(config)
    results += check_alsa(alsa)
    results += check_battery(Telemetry.power_summary(), throttled)
    results += brownout_doctor(brownout_report(brownout_sources(), read_safe_shutdown()))
    try:
        with open(USER_CONFIG_PATH) as f:
            user_cfg = json.load(f)
    except (OSError, ValueError):
        user_cfg = None
    results += check_boot_rails(load_system_config(), user_cfg)
    results.append(boot_rail_journal_check())
    results += check_usb_radio_errors(dmesg)
    results += check_storage(root_opts, dmesg)
    units = _doctor_cmd(["systemctl", "list-unit-files", "meshtasticd.service"]) or ""
    state = (_doctor_cmd(["systemctl", "is-active", "meshtasticd"]) or "").strip()
    lora_pin = GPIO_MAP.get("LORA")
    try:
        lora_level = GpioController.get_gpio(lora_pin) if lora_pin is not None else None
    except Exception:
        lora_level = None
    lora_rail = None if lora_level is None else ("on" if lora_level else "off")
    try:
        with open(autostart_path()) as f:
            autostart_text = f.read()
    except OSError:
        autostart_text = None
    tray_up = bool((_doctor_cmd(["pgrep", "-f", "aiov2_ctl --gui"]) or "").strip())
    results += check_tray_autostart(autostart_text, tray_up)
    results += check_mesh("meshtasticd.service" in units, state == "active", lora_rail,
                          os.path.exists("/dev/spidev1.0"))
    results += _doctor_wifi_monitor()
    results += _doctor_groups()
    results += check_makers(_macmakers())

    guard = _usb_guard_module()
    if guard and guard.is_affected():
        results.append(("warn", "USB rail: this unit is marked affected by the brown-out issue; the internal "
                                "USB rail is kept off. See: aiov2_ctl --usb-rail-check. Wiki: " + guard.WIKI_URL))

    print("aiov2_ctl doctor (read only)")
    print("----------------------------")
    tags = {"ok": "OK  ", "info": "INFO", "warn": "WARN"}
    for level, msg in results:
        print(f"{tags[level]}  {msg}")
    warns = sum(1 for l, _ in results if l == "warn")
    print("----------------------------")
    print("Nothing to worry about." if not warns else f"{warns} thing(s) worth a look.")
    return 0


def sample_battery_power(seconds=3.0, interval=0.2):
    currents, powers = [], []
    voltage = None

    end = time.time() + seconds
    while time.time() < end:
        viw = Telemetry.battery_v_i_w()
        if viw:
            voltage = viw["voltage"]
            currents.append(viw["current"])
            powers.append(viw["power"])
        time.sleep(interval)

    if not currents:
        return None

    return {
        "voltage": voltage,
        "current_mean": round(mean(currents), 2),
        "power_mean": round(mean(powers), 2),
        "samples": len(currents),
    }

def measure_feature(feature, seconds=3.0, settle=1.0, interval=0.2):
    feature = feature.upper()
    if feature not in GPIO_MAP:
        print(f"Unknown feature '{feature}'")
        return 2

    if not all(math.isfinite(x) for x in (seconds, interval, settle)) or seconds <= 0 or interval <= 0 or settle < 0:
        print("Measurement needs positive finite durations and a non-negative settling time.", file=sys.stderr)
        return 2

    pin = GPIO_MAP[feature]
    orig, source = GpioController.get_pin_state(pin)
    if source not in ("pinctrl", "gpiod"):
        print("Cannot confirm the original rail state. Measurement cancelled.", file=sys.stderr)
        return 1

    print(f"Measure: {feature} (GPIO{pin})")
    print(f"Power source: {'AC online' if Telemetry.ac_online() else 'Battery'}")
    print(f"Current state: {'ON' if orig else 'OFF'}")
    before = read_throttled()

    print(f"Before measurement ({feature} {'ON' if orig else 'OFF'}):")
    print_firmware_power(before)
    changed = False
    try:
        first = sample_battery_power(seconds, interval)
        changed = True
        if GpioController.set_feature(feature, not orig):
            print("Could not switch the rail for measurement.", file=sys.stderr)
            return 1
        time.sleep(settle)
        second = sample_battery_power(seconds, interval)
        on, off = (first, second) if orig else (second, first)
        # A live under-voltage can clear as soon as the load is removed.
        print(f"After measurement ({feature} {'OFF' if orig else 'ON'}):")
        after = read_throttled()
        print_firmware_power(after)
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130
    finally:
        if changed:
            restore_failed = GpioController.set_feature(feature, orig)
            if restore_failed:
                print("Could not restore the original rail state.", file=sys.stderr)

    if restore_failed:
        return 1
    if after is None:
        print("Under-voltage check: unavailable")
    elif after & 1:
        print("Warning: the Pi reports under-voltage now.")
    elif after & (1 << 16):
        if before is not None and not before & (1 << 16):
            print("Warning: under-voltage occurred during measurement.")
        else:
            print("Warning: under-voltage has occurred since boot.")

    if not on or not off:
        print("Sampling failed.")
        return 1

    print("\nResults")
    print("----------------")
    print(f"OFF: {off['power_mean']:.2f} W")
    print(f"ON : {on['power_mean']:.2f} W")
    print(f"Δ   {on['power_mean'] - off['power_mean']:+.2f} W")
    return 0

# ==============================
# Live modes
# ==============================
def show_power_live():
    try:
        while True:
            summary = Telemetry.power_summary()
            os.system("clear")
            print("Power Monitor (Ctrl+C)")
            print("----------------------")

            if not summary:
                print("Telemetry unavailable")
            else:
                print(f"Source: {summary['source']} | {summary['status']}")
                print(
                    f"Battery: {summary['capacity']}% | "
                    f"{summary['current']} A ({summary['direction']})"
                )
                print(
                    f"Battery rail: {summary['voltage']} V | "
                    f"{summary['power']} W"
                )
                print(f"Mode: {summary['mode']}")

            time.sleep(1)
    except KeyboardInterrupt:
        pass

def show_watch():
    try:
        while True:
            states = [
                f"{f}:{'ON' if GpioController.get_gpio(p) else 'OFF'}"
                for f, p in GPIO_MAP.items()
            ]

            summary = Telemetry.power_summary()
            if summary:
                print(
                    "  ".join(states)
                    + f"  Src:{summary['source']}"
                    + f"  Batt:{summary['status']}"
                    + f"  {summary['capacity']}%"
                    + f"  {summary['power']:.2f}W",
                    end="\r",
                    flush=True,
                )
            else:
                print("  ".join(states) + "  Power:n/a", end="\r", flush=True)

            time.sleep(1)
    except KeyboardInterrupt:
        pass

# ==============================
# Headless debug CLI: read only app state over SSH when the screen is dead
# ==============================
# A dead screen after a brown out still leaves the controller reachable over SSH.
# These commands print the app's state the way the Home screen shows it, reusing
# the GUI's own gather and format code. Everything is read only except --app
# restart and --crash clear --yes, which both need the action spelled out. The
# decisions and formatting live in ops_gui/reports.py as pure, unit tested
# functions; these wrappers only gather the live data, redact it and print.

def _ops_gui_module(name):
    """Import an ops_gui submodule, looking beside this file (the checkout and the dev box) and then at the
    recorded install source, as the installed controller is a lone file. None when it cannot be found."""
    import importlib
    bases = [os.path.dirname(os.path.realpath(__file__))]
    try:
        s = app_source(source_repo())
        if s:
            bases.append(s)
    except Exception:
        pass
    for base in bases:
        if base and os.path.isdir(os.path.join(base, "ops_gui")):
            if base not in sys.path:
                sys.path.insert(0, base)
            try:
                return importlib.import_module("ops_gui." + name)
            except Exception:
                continue
    return None


def _ops_agent_module(name):
    """Import an ops_agent submodule, looking beside this file (the checkout and the dev box) and then at the
    recorded install source, as the installed controller is a lone file. None when it cannot be found."""
    import importlib
    bases = [os.path.dirname(os.path.realpath(__file__))]
    try:
        s = app_source(source_repo())
        if s:
            bases.append(s)
    except Exception:
        pass
    for base in bases:
        if base and os.path.isdir(os.path.join(base, "ops_agent")):
            if base not in sys.path:
                sys.path.insert(0, base)
            try:
                return importlib.import_module("ops_agent." + name)
            except Exception:
                continue
    return None


def _ops_agent_cli(name, argv):
    """Delegate to an ops_agent CLI handler module's main(argv); a plain message and non-zero exit when the
    full checkout is not beside the lone-file install."""
    mod = _ops_agent_module(name)
    if mod is None:
        print("This feature needs the full ops_agent checkout beside the controller; it is not available on this install.")
        sys.exit(1)
    return mod.main(argv)


def _reports_module():
    m = _ops_gui_module("reports")
    if m is None:
        print("The debug reports module (ops_gui.reports) could not be found beside the controller here.")
        sys.exit(1)
    return m


def crash_command(args):
    """--crash [list | show N | latest | clear --yes] [--json]: the saved crash reports, redacted."""
    reports = _reports_module()
    sub, selector, as_json, yes = reports.parse_crash_args(args)
    names = reports.pending_crashes()
    if sub == "list":
        if as_json:
            print(json.dumps({"crashes": names, "dir": reports.redact(reports.crash_dir())}, indent=2))
        else:
            print(reports.crash_list_text(names))
        return 0
    if sub == "clear":
        if not yes:
            print("This deletes every saved crash report, the local log and the saved sessions. "
                  "Re-run to confirm:\n  aiov2_ctl --crash clear --yes")
            return 1
        print(f"Cleared {reports.clear_all()} file(s).")
        return 0
    if sub in ("show", "latest"):
        name = reports.resolve_crash(names, selector)
        if not name:
            print("No crash reports saved." if not names else "No such crash report.")
            return 1
        try:
            with open(os.path.join(reports.crash_dir(), name)) as f:
                text = f.read()
        except OSError:
            print("Could not read that crash report.")
            return 1
        if as_json:
            sig = reports.crash_signature(text)
            print(json.dumps({"name": name, "title": reports.crash_title(text),
                              "fingerprint": sig[0] if sig else None,
                              "traceback": reports.redact(text)}, indent=2))
        else:
            print(reports.redact(reports.crash_show_text(name, text)))
        return 0
    print("Usage: aiov2_ctl --crash [list | show N | latest | clear --yes] [--json]")
    return 2


def report_command(args):
    """--report [--save FILE] [--issue-url]: the same redacted report the GUI's Debug page prepares."""
    reports = _reports_module()
    save, issue, err = reports.parse_report_args(args)
    if err:
        print(err)
        print("Usage: aiov2_ctl --report [--save FILE] [--issue-url]")
        return 2
    text = reports.build_report()
    print(text)
    if save:
        try:
            with open(save, "w") as f:
                f.write(text + "\n")
            print(f"\nSaved to {save}")
        except OSError as e:
            print(f"\nCould not save to {save}: {e}")
            return 1
    if issue:
        print("\nOpen a pre-filled issue:\n" + reports.issue_url())
    return 0


def gather_wifi():
    """Connected SSID and signal from nmcli, or {'connected': False}. Best effort; never raises."""
    try:
        out = subprocess.run(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "dev", "wifi"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return {"connected": False}
    for line in out.splitlines():
        parts = line.split(":")
        if parts and parts[0] == "yes":
            try:
                sig = int(parts[2]) if len(parts) > 2 and parts[2] else None
            except ValueError:
                sig = None
            return {"connected": True, "ssid": parts[1] if len(parts) > 1 else "", "signal": sig}
    return {"connected": False}


def gather_home_facts():
    """The Home tiles as plain data, reusing the GUI's gather functions."""
    snap = status_data()
    rt = _ops_gui_module("runtime")
    appdata = _ops_gui_module("data")
    hp = _ops_gui_module("home_panel")
    statusbar = _ops_gui_module("statusbar")
    pixel = _ops_gui_module("pixel")
    rails = snap.get("rails") or {}
    wh = rt.load_capacity()[0] if rt else None
    draws = rt.rail_draws(snap, appdata.load_rail_power()) if rt and appdata else {}
    stats = statusbar.read_stats() if statusbar else {}
    gps = {"on": rails.get("GPS") == "on", "present": False, "mode": None, "sats": None}
    if gps["on"] and hp and pixel:
        lines = hp.query_gpsd()
        gps["present"] = bool(lines)
        if lines:
            gps["mode"], gps["sats"] = pixel.parse_gpsd(lines)
    sdr_mhz, mesh = hp.scan_processes() if hp else (None, False)
    return {
        "rails": rails, "power": snap.get("power"), "wh_per_pct": wh, "draws": draws,
        "cpu": stats.get("cpu"), "temp": stats.get("temp"), "load": stats.get("load"),
        "uptime": stats.get("uptime"), "wifi": gather_wifi(), "gps": gps,
        "services": {"sdr_mhz": sdr_mhz, "mesh": mesh, "running": []},
    }


def home_command(args):
    """--home [--json]: a text version of the Home tiles. The key report for a dead screen."""
    reports = _reports_module()
    facts = gather_home_facts()
    if "--json" in args:
        print(json.dumps(reports.home_dict(facts), indent=2))
    else:
        print(reports.redact("\n".join(reports.home_lines(facts))))
    return 0


def battery_cli_command(args):
    """--battery [--json]: percent, volts, amps, watts, direction, time left and per-rail draw."""
    reports = _reports_module()
    snap = status_data()
    rt = _ops_gui_module("runtime")
    appdata = _ops_gui_module("data")
    wh = rt.load_capacity()[0] if rt else None
    draws = rt.rail_draws(snap, appdata.load_rail_power()) if rt and appdata else {}
    power = snap.get("power")
    if "--json" in args:
        print(json.dumps(reports.battery_dict(power, wh, draws), indent=2))
    else:
        print(reports.redact("\n".join(reports.battery_lines(power, wh, draws))))
    return 0


def _process_display(pid):
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            env = dict(p.split("=", 1) for p in f.read().decode("utf-8", "replace").split("\x00") if "=" in p)
    except OSError:
        return None
    return env.get("WAYLAND_DISPLAY") or env.get("DISPLAY")


def ops_gui_processes():
    """[{'pid', 'kind', 'display'}] for the running ops app and tray, from /proc. 'kind' is 'app' or 'tray'."""
    found = []
    for pid, uid, parent, argv, cwd in process_table():
        if is_tray_process(argv, cwd):
            kind = "tray"
        elif any(a == "-m" and b == "ops_gui" for a, b in zip(argv, argv[1:])):
            kind = "app"
        else:
            continue
        found.append({"pid": pid, "kind": kind, "display": _process_display(pid)})
    return found


def app_restart():
    """Close the running app with SIGTERM (never SIGKILL) and start it again the same way the app's own
    Restart button does, reusing ops_gui.features.restart_argv and the controller's close_processes."""
    base = next((b for b in [os.path.dirname(os.path.realpath(__file__))]
                 if os.path.isdir(os.path.join(b, "ops_gui"))), None)
    features = _ops_gui_module("features")
    if features is None or base is None:
        print("Cannot restart: ops_gui is not beside the controller here.")
        return 1
    pids = [p["pid"] for p in ops_gui_processes() if p["kind"] == "app"]
    if pids:
        print(f"Asked {close_processes(pids)} app process(es) to close.")
    else:
        print("The app was not running; starting it.")
    python = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
    subprocess.Popen(features.restart_argv(python), cwd=base, start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print("Started the app again.")
    return 0


def app_command(args):
    """--app [status | restart | log [-n 200]]: is the GUI running and where, restart it, or tail its log."""
    reports = _reports_module()
    sub, count, err = reports.parse_app_args(args)
    if err:
        print(err)
        return 2
    if sub == "status":
        print(reports.redact("\n".join(reports.app_status_lines(ops_gui_processes()))))
        return 0
    if sub == "log":
        print(reports.redact(reports.tail_log(count)) or "(logging is off or empty)")
        return 0
    if sub == "restart":
        return app_restart()
    return 2


# ==============================
# GUI (Tray + Left-click window)
# ==============================
def fallback_window_actions(shortcuts, open_ops, quit_fn):
    """(label, action) for every button in the no-tray fallback window: each installed ops shortcut (the
    control app and its diagnostics console), opened through the usual ops_open, then Quit. Each action takes
    no arguments, so the window just connects them. Nothing here touches hardware."""
    actions = [(label, (lambda k=kind, p=path: open_ops(k, p))) for kind, path, label in shortcuts]
    actions.append(("Quit", quit_fn))
    return actions


def run_tray_fallback_window(app, instance_lock, shortcuts=None, open_ops=ops_open):
    """Shown when the session has no system tray: a small window that still offers the ops app, its
    diagnostics console and Quit, reusing the same launch handling the tray uses. The single-instance lock the
    caller already holds is kept alive on the window, so a second GUI still cannot start while it is open.
    Changes no hardware state."""
    from PyQt6.QtWidgets import QWidget, QVBoxLayout, QLabel, QPushButton
    shortcuts = ops_shortcuts() if shortcuts is None else shortcuts
    app.setQuitOnLastWindowClosed(True)         # with no tray, closing the window is how you quit
    window = QWidget()
    window.setWindowTitle("AIOv2 Tools")
    window._instance_lock = instance_lock       # hold the single-instance lock for the window's lifetime
    layout = QVBoxLayout(window)
    layout.addWidget(QLabel("No system tray is available, so this window stands in for it."))
    for label, action in fallback_window_actions(shortcuts, open_ops, app.quit):
        button = QPushButton(label)
        button.clicked.connect(lambda _checked=False, run=action: run())
        layout.addWidget(button)
    window.resize(360, 200)
    window.show()
    return app.exec()


def run_gui():
    if os.geteuid() == 0:
        print("Do not run GUI as root.")
        sys.exit(1)

    if is_ssh_session() and not has_desktop_session():
        print("GUI cannot be launched over SSH.")
        print("Run this on the device desktop or enable autostart.")
        sys.exit(1)

    if not has_desktop_session():
        print("No graphical session detected.")
        print("Run the GUI from the device desktop or enable autostart.")
        sys.exit(1)

    try:
        from PyQt6.QtWidgets import (
            QApplication, QSystemTrayIcon, QMenu,
            QWidget, QVBoxLayout, QLabel, QCheckBox
        )
        from PyQt6.QtGui import QAction, QActionGroup, QIcon, QCursor
        from PyQt6.QtCore import Qt, QTimer, QLockFile, QObject, pyqtSignal
    except ImportError:
        # PyQt6 from apt lives in the system Python's dist-packages. If a venv
        # python (e.g. ~/.pygpsclient/bin) is first on PATH it can't see it,
        # so retry once with the system interpreter before giving up.
        system_python = "/usr/bin/python3"
        if (
            os.path.exists(system_python)
            and os.path.abspath(sys.executable) != system_python
            and not os.environ.get("AIOV2_CTL_REEXEC")
        ):
            os.environ["AIOV2_CTL_REEXEC"] = "1"
            os.execv(system_python, [system_python, os.path.realpath(__file__), *sys.argv[1:]])

        print("PyQt6 could not be imported.")
        print(f"Python in use: {sys.executable}")
        print("Install it with:")
        print("  sudo apt install python3-pyqt6")
        print("If it is already installed, a virtualenv python may be first on your PATH.")
        print("Check with: which python3  (expected: /usr/bin/python3)")
        sys.exit(1)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setDesktopFileName("aiov2_ctl")

    # QLockFile detects stale locks left by a crashed process, unlike
    # QSharedMemory which can stay claimed on Linux after a crash.
    lock_dir = os.path.expanduser("~/.cache/aiov2_ctl")
    os.makedirs(lock_dir, exist_ok=True)
    instance_lock = QLockFile(os.path.join(lock_dir, "gui.lock"))
    instance_lock.setStaleLockTime(0)
    if not instance_lock.tryLock(100):
        print("AIOv2 GUI already running.")
        return

    if not QSystemTrayIcon.isSystemTrayAvailable():
        print("No system tray available in this session. Showing the fallback window instead.")
        print("For the tray itself on GNOME (e.g. Ubuntu) install the AppIndicator extension:")
        print("  sudo apt install gnome-shell-extension-appindicator")
        print("Enable the extension in GNOME Extensions and sign out and back in if needed.")
        sys.exit(run_tray_fallback_window(app, instance_lock))

    tray = QSystemTrayIcon()

    # 1) Prefer installed PCB icon (system-wide asset path)
    icon = QIcon("/usr/local/share/aiov2_ctl/img/pcb-board.png")

    # 2) Fallback to desktop theme icon (same as autostart)
    if icon.isNull():
        icon = QIcon.fromTheme("utilities-system-monitor")

    # 3) Absolute last-resort Qt fallback
    if icon.isNull():
        icon = app.style().standardIcon(
            app.style().StandardPixmap.SP_ComputerIcon
        )

    tray.setIcon(icon)
    tray.setToolTip("AIOv2 Tools")



    # -------- Init Right-click menu --------
    menu = QMenu()
    actions = {}

    def open_ops(kind, path):
        result = ops_open(kind, path)
        if result == "already":
            tray.showMessage("uConsole Ops", "It is already open.", QSystemTrayIcon.MessageIcon.Information, 2500)
        elif result == "failed":
            tray.showMessage("uConsole Ops", "Could not open it.", QSystemTrayIcon.MessageIcon.Warning, 4000)

    ops_actions = []
    for kind, path, label in ops_shortcuts():
        a = QAction(label)
        a.triggered.connect(lambda _checked=False, kind=kind, path=path: open_ops(kind, path))
        menu.addAction(a)
        ops_actions.append(a)
    if ops_actions:
        menu.addSeparator()


    meta = load_install_meta()
    repo = None

    if meta and "repo_path" in meta and os.path.isdir(meta["repo_path"]):
        repo = os.path.realpath(meta["repo_path"])

    update_action = QAction("Checking for updates…")
    update_action.setEnabled(False)


    for f in GPIO_MAP:
        a = QAction(f)
        a.setCheckable(True)
        a.triggered.connect(
            lambda checked, f=f: GpioController.set_feature(f, checked)
        )
        menu.addAction(a)
        actions[f] = a

    menu.addSeparator()
    boot_menu = QMenu("Rails on boot")
    boot_actions = {}

    for f in GPIO_MAP:
        a = QAction(f)
        a.setCheckable(True)
        def on_boot_toggled(checked, f=f):
            state = "on" if checked else "off"
            rc = subprocess.call(
                ["sudo", "-n", "/usr/local/bin/aiov2_ctl", "--boot-rail", f, state],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if rc != 0:
                tray.showMessage(
                    "AIOv2 Boot Rails",
                    "Boot rail changes need permission. Run once: sudo aiov2_ctl --setup-sudoers",
                    QSystemTrayIcon.MessageIcon.Warning,
                    5000,
                )
            refresh()

        a.triggered.connect(on_boot_toggled)
        boot_menu.addAction(a)
        boot_actions[f] = a

    menu.addMenu(boot_menu)

    # Boot device (EEPROM boot order). Reads spawn a subprocess, so this
    # submenu is refreshed only at startup and after a change, not per tick.
    boot_device_menu = QMenu("Boot device")
    boot_device_actions = {}
    boot_device_group = QActionGroup(boot_device_menu)
    boot_device_group.setExclusive(True)

    def refresh_boot_device():
        order = get_boot_order()
        boot_device_actions["sd"].blockSignals(True)
        boot_device_actions["nvme"].blockSignals(True)
        boot_device_actions["sd"].setChecked(order == SD_FIRST_BOOT_ORDER)
        boot_device_actions["nvme"].setChecked(order == NVME_FIRST_BOOT_ORDER)
        boot_device_actions["sd"].blockSignals(False)
        boot_device_actions["nvme"].blockSignals(False)

    for mode, text in (("sd", "SD/eMMC first"), ("nvme", "NVMe first")):
        a = QAction(text)
        a.setCheckable(True)
        def on_boot_device_selected(checked, mode=mode):
            rc = subprocess.call(
                ["sudo", "-n", "/usr/local/bin/aiov2_ctl", "--boot-device", mode],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if rc != 0:
                tray.showMessage(
                    "AIOv2 Boot Device",
                    "Boot device changes need permission. Run once: sudo aiov2_ctl --setup-sudoers",
                    QSystemTrayIcon.MessageIcon.Warning,
                    5000,
                )
            else:
                tray.showMessage(
                    "AIOv2 Boot Device",
                    "Boot order updated. Reboot for it to take effect.",
                    QSystemTrayIcon.MessageIcon.Information,
                    5000,
                )
            refresh_boot_device()

        a.triggered.connect(on_boot_device_selected)
        boot_device_group.addAction(a)
        boot_device_menu.addAction(a)
        boot_device_actions[mode] = a

    menu.addMenu(boot_device_menu)
    refresh_boot_device()

    class SilenceReply(QObject):
        ready = pyqtSignal(bool, str)

    silence_reply = SilenceReply()
    silence_action = QAction("Radio silence")
    silence_action.setCheckable(True)

    def refresh_silence():
        engaged = os.path.exists(RADIO_SILENCE_PATH)
        silence_action.setChecked(engaged)
        silence_action.setText("Restore Wi-Fi, Bluetooth and LoRa" if engaged else "Radio silence")

    def finish_silence(ok, message):
        silence_action.setEnabled(True)
        refresh_silence()
        icon = QSystemTrayIcon.MessageIcon.Information if ok else QSystemTrayIcon.MessageIcon.Warning
        tray.showMessage("Radio silence", message, icon, 5000)
        refresh(force=True)

    def switch_silence(on):
        silence_action.setEnabled(False)
        refresh_silence()

        def work():
            ok, message = tray_radio_silence(on)
            silence_reply.ready.emit(ok, message)

        threading.Thread(target=work, daemon=True).start()

    silence_reply.ready.connect(finish_silence, Qt.ConnectionType.QueuedConnection)
    silence_action.triggered.connect(switch_silence)
    menu.aboutToShow.connect(refresh_silence)
    menu.addAction(silence_action)

    app_services_menu = QMenu("App Services")

    mesh_title_action = QAction("meshtasticd.service")
    mesh_title_action.setEnabled(False)
    mesh_status_action = QAction("    Status: Stopped")
    mesh_status_action.setEnabled(False)
    mesh_start_action = QAction("    ▶ Start")
    mesh_stop_action = QAction("    ■ Stop")
    mesh_restart_action = QAction("    ↻ Restart")
    mesh_start_action.triggered.connect(lambda _=False: change_service("start", "meshtasticd.service"))
    mesh_stop_action.triggered.connect(lambda _=False: change_service("stop", "meshtasticd.service"))
    mesh_restart_action.triggered.connect(lambda _=False: change_service("restart", "meshtasticd.service"))

    app_services_menu.addAction(mesh_title_action)
    app_services_menu.addAction(mesh_status_action)
    app_services_menu.addAction(mesh_start_action)
    app_services_menu.addAction(mesh_stop_action)
    app_services_menu.addAction(mesh_restart_action)

    app_services_menu.addSeparator()

    readsb_title_action = QAction("readsb.service")
    readsb_title_action.setEnabled(False)
    readsb_status_action = QAction("    Status: Stopped")
    readsb_status_action.setEnabled(False)
    readsb_start_action = QAction("    ▶ Start")
    readsb_stop_action = QAction("    ■ Stop")
    readsb_restart_action = QAction("    ↻ Restart")
    readsb_start_action.triggered.connect(lambda _=False: change_service("start", "readsb.service"))
    readsb_stop_action.triggered.connect(lambda _=False: change_service("stop", "readsb.service"))
    readsb_restart_action.triggered.connect(lambda _=False: change_service("restart", "readsb.service"))

    app_services_menu.addAction(readsb_title_action)
    app_services_menu.addAction(readsb_status_action)
    app_services_menu.addAction(readsb_start_action)
    app_services_menu.addAction(readsb_stop_action)
    app_services_menu.addAction(readsb_restart_action)

    menu.addMenu(app_services_menu)

    menu.addSeparator()
    power_action = QAction("Power: -- W")
    power_action.setEnabled(False)
    menu.addAction(power_action)

    companion_action = QAction("Companions: --")
    companion_action.setEnabled(False)
    menu.addAction(companion_action)

    menu.addSeparator()
    menu.addAction("Add or remove features…", lambda: subprocess.Popen(
        [INSTALLED_PATH, "--installer"], start_new_session=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    menu.addAction(update_action)

    menu.addSeparator()
    menu.addAction("Quit", app.quit)
    menu_active = [False]
    menu_opened_at = [None]
    def on_menu_show():
        menu_active[0] = True
        menu_opened_at[0] = time.monotonic()
        refresh(force=True)
    def on_menu_hide():
        menu_active[0] = False
        
    menu.aboutToShow.connect(on_menu_show)
    menu.aboutToHide.connect(on_menu_hide)
    tray.setContextMenu(menu)

    # -------- Left-click window --------
    window = QWidget()
    window.setWindowTitle("AIO v2 Status")
    window.setWindowFlags(Qt.WindowType.Tool)
    layout = QVBoxLayout(window)

    power_label = QLabel("Power: -- W")
    layout.addWidget(power_label)

    checkboxes = {}
    for f in GPIO_MAP:
        cb = QCheckBox(f)
        cb.toggled.connect(
            lambda checked, f=f: GpioController.set_feature(f, checked)
        )
        layout.addWidget(cb)
        checkboxes[f] = cb

    # What systemd last said about each service: name -> (when, installed,
    # active). refresh() runs every second while the menu or window is
    # open; the answers are reused until service_check_due says ask again.
    service_seen = {}

    def service_state(name, rail_on, visible, forced):
        seen = service_seen.get(name)
        last_asked = seen[0] if seen else None
        if seen is None or service_check_due(rail_on, visible, last_asked,
                                             time.monotonic(), forced):
            installed = GpioController._service_installed(name)
            active = bool(installed and GpioController._service_active(name))
            seen = (time.monotonic(), installed, active)
            service_seen[name] = seen
        return seen[1], seen[2]

    def change_service(action, name):
        if GpioController._run_service(action, name) != 0:
            tray.showMessage("AIOv2 App Services",
                             f"Could not {action} {name}. Check service status and sudoers permissions.",
                             QSystemTrayIcon.MessageIcon.Warning, 5000)
        service_changed(name)

    def service_changed(name):
        # The user just started or stopped it: forget the old answer.
        service_seen.pop(name, None)
        refresh()

    def refresh(force=False):
        visible = window.isVisible() or menu_counts_as_open(menu_active[0], menu_opened_at[0], time.monotonic())
        if not force and not visible:
            return
        # one reading of the board, shared with the command line and the ops app
        status = shared_status(0 if force else STATUS_SHARE_SECONDS)
        summary = status.get("power")
        rails_on_boot = get_rails_on_boot_config(system_only=True)
        if summary:
            power_label.setText(
                f"{summary['mode']} | {summary['power']} W | {summary['capacity']}%"
            )
            power_action.setText(f"Power: {summary['power']} W")
        else:
            power_label.setText("Power: n/a")
            power_action.setText("Power: n/a")

        companion_action.setText(companions_summary_line(status.get("companions") or []))

        rail_on = {}
        for f, p in GPIO_MAP.items():
            state = (status.get("rails") or {}).get(f) == "on"
            rail_on[f] = bool(state)

            checkboxes[f].blockSignals(True)
            checkboxes[f].setChecked(state)
            checkboxes[f].blockSignals(False)

            actions[f].blockSignals(True)
            actions[f].setChecked(state)
            actions[f].blockSignals(False)

            boot_actions[f].blockSignals(True)
            boot_actions[f].setChecked(bool(rails_on_boot.get(f, False)))
            boot_actions[f].blockSignals(False)

        mesh_installed, mesh_active = service_state(
            "meshtasticd.service", rail_on.get("LORA", False), visible, force)
        if not mesh_installed:
            mesh_state = "Not installed"
            mesh_start_action.setVisible(False)
            mesh_stop_action.setVisible(False)
            mesh_restart_action.setVisible(False)
        else:
            mesh_state = "Running" if mesh_active else "Stopped"
            mesh_start_action.setVisible(True)
            mesh_stop_action.setVisible(True)
            mesh_restart_action.setVisible(True)
            mesh_start_action.setEnabled(not mesh_active)
            mesh_stop_action.setEnabled(mesh_active)

        mesh_status_action.setText(f"    Status: {mesh_state}")

        readsb_installed, readsb_active = service_state(
            "readsb.service", rail_on.get("SDR", False), visible, force)
        if not readsb_installed:
            readsb_state = "Not installed"
            readsb_start_action.setVisible(False)
            readsb_stop_action.setVisible(False)
            readsb_restart_action.setVisible(False)
        else:
            readsb_state = "Running" if readsb_active else "Stopped"
            readsb_start_action.setVisible(True)
            readsb_stop_action.setVisible(True)
            readsb_restart_action.setVisible(True)
            readsb_start_action.setEnabled(not readsb_active)
            readsb_stop_action.setEnabled(readsb_active)
            
        readsb_status_action.setText(f"    Status: {readsb_state}")

    def on_activate(reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            refresh(force=True)
            window.move(QCursor.pos())
            window.show()
            window.raise_()
            window.activateWindow()

    tray.activated.connect(on_activate)

    timer = QTimer()
    timer.timeout.connect(refresh)
    timer.start(1000)

    # The automatic power profile: applied here while the tray runs (and by the ops app's Power tab), never by
    # a service. Only a power source that has held for a few seconds counts, so a wobbly cable does nothing.
    power_watch = SourceWatch()

    def power_auto_tick():
        try:
            changed = power_watch.feed(read_power_source(), time.monotonic())
            if changed is not None and read_power_auto()["enabled"]:
                threading.Thread(target=power_auto_apply, daemon=True).start()
        except Exception:
            pass

    power_timer = QTimer()
    power_timer.timeout.connect(power_auto_tick)
    power_timer.start(2000)


    class UpdateSignal(QObject):
        result = pyqtSignal(bool)

    update_signal = UpdateSignal()

    def run_update():
        subprocess.Popen([
            "x-terminal-emulator",
            "-e",
            "aiov2_ctl --update"
        ])
        update_action.setText("Updating...")
        update_action.setEnabled(False)
        # Recheck after 30 seconds (time for update to complete)
        QTimer.singleShot(30000, update_check)

    # Connected once. Connecting inside update_check stacked handlers.
    update_action.triggered.connect(run_update)

    def on_update_result(available):
        if available:
            update_action.setText("Update available → Install")
            update_action.setEnabled(True)
            tray.showMessage(
                "AIOv2 Update",
                "A new version is available. Right-click to install.",
                QSystemTrayIcon.MessageIcon.Information,
                30000  # Show for 30 seconds
            )
        elif update_is_unfinished():
            # An older updater put this version in place without running its installer.
            update_action.setText("Finish the update → Install")
            update_action.setEnabled(True)
        else:
            update_action.setText("Up to date")
            update_action.setEnabled(False)

    update_signal.result.connect(on_update_result)

    def update_check():
        if not repo:
            update_action.setText("Not installed from git")
            return

        # git fetch can take seconds, so keep it off the Qt main thread.
        threading.Thread(
            target=lambda: update_signal.result.emit(check_update_available(repo)),
            daemon=True,
        ).start()

    # Initial check after 10 seconds
    QTimer.singleShot(10000, update_check)

    def finish_prompt():
        # An older updater put this version in place without running its installer: offer to finish, once.
        stamp = file_stamp(INSTALLED_PATH)
        try:
            with open(FINISH_ASKED_PATH) as f:
                asked = f.read()
        except OSError:
            asked = ""
        if not finish_prompt_due(update_is_unfinished(), stamp, asked):
            return
        try:
            os.makedirs(os.path.dirname(FINISH_ASKED_PATH), exist_ok=True)
            with open(FINISH_ASKED_PATH, "w") as f:
                f.write(stamp)
        except OSError:
            pass
        from PyQt6.QtWidgets import QMessageBox
        box = QMessageBox()
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("AIO v2: finish the update")
        box.setText(FINISH_PROMPT)
        now = box.addButton("Finish now", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Later", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is now:
            subprocess.Popen([INSTALLED_PATH, "--installer"], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    QTimer.singleShot(5000, finish_prompt)
    
    # Periodic recheck every 3 hours
    update_timer = QTimer()
    update_timer.timeout.connect(update_check)
    update_timer.start(10800000)  # 3 hours in milliseconds


    # Battery guard: warnings and the optional safe shutdown while the ops app is closed (it takes over when open)
    guard, guard_box = BatteryGuard(), [None]
    guard_icons = {"warn": QSystemTrayIcon.MessageIcon.Warning, "hot": QSystemTrayIcon.MessageIcon.Critical}

    def guard_close_box():
        if guard_box[0] is not None:
            guard_box[0].close()
            guard_box[0] = None

    def guard_cancel():
        guard_close_box()
        ev = guard.cancel(time.monotonic())
        tray.showMessage(ev["title"], ev["body"], QSystemTrayIcon.MessageIcon.Warning, 8000)

    def guard_shed():
        # Only things the app already drives: the SDR rail off, the screen to minimum, the governor eased.
        def sdr_off():
            pin = GPIO_MAP.get("SDR")
            if pin is not None:
                GpioController.set_gpio(pin, False)
        shed_load(sdr_off=sdr_off, dim=lambda: set_backlight_percent(1), governor=lambda: set_cpu_governor("powersave"))

    def guard_tick():
        if ops_gui_running():
            guard.countdown_ends = None                    # the app has the board; it runs the guard
            guard_close_box()
            return
        status = shared_status(STATUS_SHARE_SECONDS)
        uv = read_undervoltage()
        events = guard.step(status.get("power"), time.monotonic(), uptime_seconds(), read_safe_shutdown(),
                            uv, read_load_shed())
        t = guard.last
        if t and guard.active() != "ok" and t.get("discharging"):
            blackbox_record(blackbox_entry(t, guard.active(), uv))
        elif guard.active() == "ok":
            blackbox_clear()
        for ev in events:
            kind = tray_guard_action(ev)
            if kind == "sync":
                threading.Thread(target=os.sync, daemon=True).start()
            elif kind == "shed":
                guard_shed()
                tray.showMessage(ev["title"], ev["body"], QSystemTrayIcon.MessageIcon.Critical, 20000)
            elif kind == "message":
                body = ev["body"] + (" To shut down safely when it is about to cut out: aiov2_ctl --battery-guard on"
                                     if ev.get("offer") else "")
                tray.showMessage(ev["title"], body, guard_icons.get(ev["level"], QSystemTrayIcon.MessageIcon.Information),
                                 20000)
            elif kind == "countdown":
                from PyQt6.QtWidgets import QMessageBox
                guard_close_box()
                box = QMessageBox()
                box.setIcon(QMessageBox.Icon.Warning)
                box.setWindowTitle("AIO v2: battery")
                box.setText(f"{ev['title']}. {ev['body']}")
                box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole).clicked.connect(guard_cancel)
                box.setModal(False)
                box.show()
                guard_box[0] = box
            elif kind == "close":
                guard_close_box()
                tray.showMessage(ev["title"], ev["body"], QSystemTrayIcon.MessageIcon.Information, 8000)
            elif kind == "shutdown":
                guard_close_box()
                out = []
                if battery_guard_command(["check", "--shutdown-now", "--latched"],
                                         power_fn=lambda: status.get("power"), shed_fn=guard_shed,
                                         out=out.append) != 0:
                    tray.showMessage("Shutdown did not happen", " ".join(out), QSystemTrayIcon.MessageIcon.Warning, 20000)

    _survivor = blackbox_unclean()
    if _survivor:
        tray.showMessage("Battery: the last shutdown was unclean", blackbox_note(_survivor),
                         QSystemTrayIcon.MessageIcon.Warning, 20000)
        blackbox_clear()

    guard_timer = QTimer()
    guard_timer.timeout.connect(guard_tick)
    guard_timer.start(5000)

    tray.show()
    sys.exit(app.exec())


def ensure_sudo_path_link(dst):
    """
    sudo's secure_path does not include /usr/local/bin on every distro
    (Kali, for one), which breaks the documented `sudo aiov2_ctl ...`
    commands. Drop a symlink somewhere secure_path does cover.
    """
    try:
        out = subprocess.check_output(
            ["sudo", "-n", "sh", "-c", "printf %s \"$PATH\""],
            stderr=subprocess.DEVNULL,
            text=True
        )
        sudo_path = out.split(":")
    except (subprocess.CalledProcessError, OSError):
        return

    bin_dir = os.path.dirname(dst)
    if bin_dir in sudo_path:
        return

    for candidate in ("/usr/bin", "/usr/sbin"):
        if candidate not in sudo_path:
            continue
        link = os.path.join(candidate, os.path.basename(dst))
        if os.path.islink(link) and os.path.realpath(link) == os.path.realpath(dst):
            return
        if os.path.exists(link) and not os.path.islink(link):
            return
        print(f"sudo does not search {bin_dir}; linking {link} → {dst}\n")
        if os.path.islink(link):
            os.remove(link)
        os.symlink(dst, link)
        return


# ==============================
# One installer
# ==============================
# Everything that can be installed is a row in FEATURES: plain data, so the command line here, and later a picker
# and a graphical installer, all read the same list. install_plan() turns a selection into steps (also plain
# data) without touching the machine; run_install() carries the steps out. Rules the plan keeps:
#   - no step switches a rail on or starts a radio;
#   - nothing is made to start at boot, except this tool's own two housekeeping units that install has always
#     set up (OWN_BOOT_UNITS) and the tray when 'autostart' is picked. A service that a package brings with it
#     is switched back off if this install is what added it;
#   - root does only what needs root: git and python in the user's home run as that user.

# The ops app and the ops console are part of this repository: ops_gui/, ops_agent/ and ops.py, beside this
# file. They run, as the user, from the same checkout this tool is installed from. They used to be a repository
# of their own, cloned into a folder in the user's home; that folder is only recognised now, so that an install
# or an uninstall can clear it away.
APP_FILES = (os.path.join("ops_gui", "__main__.py"), "ops.py")
OPS_REPO_NAME = "AceMedia/uConsole-AIO-OPS"
OPS_CHECKOUT_NAME = "ops-agentic"
FLIPPER_USB_ID = ("0483", "5740")
RTLSDR_USB_IDS = (("0bda", "2832"), ("0bda", "2838"))
ASSET_BASE = "/usr/local/share/aiov2_ctl"
COMPLETION_PATH = "/etc/bash_completion.d/aiov2_ctl"
SYSTEM_DESKTOP_PATH = "/usr/share/applications/aiov2_ctl.desktop"
INSTALLER_DESKTOP_PATH = "/usr/share/applications/aiov2_ctl-installer.desktop"
AIO_BOARD_PACKAGE_DOC = "/usr/share/doc/hackergadgets-uconsole-aio-board"
# The only units an install step may enable at boot. Both are this tool's own and both were enabled by install
# before features existed: one sets each rail to the state the owner saved (all off unless they chose otherwise),
# the other checks once a minute whether a running readsb has lost its tuner. Neither switches on a rail that
# was off.
OWN_BOOT_UNITS = (RAILS_BOOT_SERVICE, SDR_WATCHDOG_TIMER)

FEATURES = (
    {"key": "core", "title": "Controller and command line",
     "summary": "The aiov2_ctl command, rail control, bash completion and the rules that let it work without a password.",
     "required": True, "default": True, "apt": (), "hardware": "aio_board", "needs": ()},
    {"key": "tray", "title": "Tray",
     "summary": "The tray icon for rails and services (aiov2_ctl --gui) and its start-menu entry.",
     "required": False, "default": True, "apt": ("python3-pyqt6", "qt6-wayland"), "hardware": "desktop", "needs": ("core",)},
    {"key": "app", "title": "Ops app",
     "summary": "The uConsole Ops window: rails, radios, GPS, LoRa, SDR and the Flipper in one place.",
     "required": False, "default": True, "apt": ("git", "python3-pyqt6", "fonts-spleen"), "hardware": "desktop",
     "needs": ("core",)},
    {"key": "console", "title": "Ops console",
     "summary": "The same tools in a terminal (ops.py).",
     "required": False, "default": True, "apt": ("git", "python3-textual", "python3-numpy", "python3-scipy"), "hardware": None,
     "needs": ("core",)},
    {"key": "wiki", "title": "Local wiki",
     "summary": "The project's wiki as a tab in the ops app, read offline. The pages come with the checkout.",
     "required": False, "default": True, "apt": (), "hardware": None, "needs": ("app",)},
    {"key": "wikipics", "title": "Wiki pictures",
     "summary": "The wiki's pictures, downloaded once (about 3 MB), and the package that lets the app show them.",
     "required": False, "default": False, "apt": ("qt6-image-formats-plugins",), "hardware": None,
     "needs": ("wiki",)},
    {"key": "ghost", "title": "Ghost hunt (for fun)",
     "summary": "A tab of playful meters for entertainment, built from the app's real radio readings; it cannot detect anything.",
     "required": False, "default": False, "apt": (), "hardware": None, "needs": ("app",)},
    {"key": "browser", "title": "IGA browser",
     "summary": "A small web browser as a tab in the ops app (Qt WebEngine); an open page takes about 350 MB of memory.",
     "required": False, "default": False, "apt": ("python3-pyqt6.qtwebengine",), "hardware": None,
     "needs": ("app",)},
    {"key": "media", "title": "Media",
     "summary": "A native player for local video and audio (MP3 and the rest) as a tab in the ops app, using "
                "Qt's own multimedia (python3-pyqt6.qtmultimedia). Music browses as artists, albums and tracks "
                "with its tags, cover art and a visualiser; video is software decoded. Tags use python3-mutagen "
                "and the visualiser uses python3-numpy where they are there; both are optional and the tab still "
                "works without them. Audio plays well; video is software decoded.",
     "required": False, "default": True,
     "apt": ("python3-pyqt6.qtmultimedia", "python3-mutagen", "python3-numpy"), "hardware": "desktop",
     "needs": ("app",)},
    {"key": "terminal", "title": "Terminal",
     "summary": "A real, interactive terminal as a tab in the ops app: your own login shell in a pseudo "
                "terminal, drawn with pyte (python3-pyte). It runs as you, never as root.",
     "required": False, "default": True, "apt": ("python3-pyte",), "hardware": "desktop",
     "needs": ("app",)},
    {"key": "gps", "title": "GPS",
     "summary": "gpsd, which reads the GPS receiver for the app and the console.",
     "required": False, "default": True, "apt": ("gpsd",), "hardware": "aio_board", "needs": ("core",)},
    {"key": "mesh", "title": "LoRa mesh",
     "summary": "meshtasticd, the service that runs the LoRa mesh radio.",
     "required": False, "default": True, "apt": ("meshtasticd",), "hardware": "aio_board", "needs": ("core",)},
    {"key": "sdr", "title": "Software radio",
     "summary": "The RTL-SDR tools, and the recovery that brings back a tuner that has stopped answering.",
     "required": False, "default": True, "apt": ("rtl-sdr",), "hardware": "aio_board", "needs": ("core",)},
    {"key": "adsb", "title": "Aircraft receiver",
     "summary": "readsb, which decodes aircraft positions from the software radio.",
     "required": False, "default": False, "apt": ("readsb",), "hardware": "aio_board", "needs": ("sdr",)},
    {"key": "listening", "title": "Passive Wi-Fi and Bluetooth listening",
     "summary": "Listening only, on the internal card: --wifi-listen, --wifi-survey and --bt-scan without a password.",
     "required": False, "default": True, "apt": ("iw",), "hardware": "internal_card", "needs": ("core",)},
    {"key": "flipper", "title": "Flipper and Marauder",
     "summary": "The rule that lets you, not just root, open a Flipper Zero or ESP32 board on USB.",
     "required": False, "default": True, "apt": (), "hardware": "flipper", "needs": ("core",)},
    {"key": "wifi-active", "title": "Wi-Fi active testing (operator only)",
     "summary": "Active, single-target, authorised Wi-Fi testing tools (aircrack-ng, hcxdumptool and the "
                "rest). Off by default, never advertised, installed only on request, and every transmit is "
                "gated behind a per-run authorisation in the app.",
     "required": False, "default": False, "hidden": True,
     "apt": ("aircrack-ng", "hcxdumptool", "hcxtools", "reaver", "bully", "mdk4", "hostapd", "dnsmasq",
             "bettercap", "kismet"),
     "hardware": "internal_card", "needs": ("core",)},
    {"key": "autostart", "title": "Tray at login",
     "summary": "Start the tray when you log in.",
     "required": False, "default": False, "apt": (), "hardware": "desktop", "needs": ("tray",)},
)

# Packages a feature can do without: where one is not in the package sources the feature still installs.
OPTIONAL_PACKAGES = {"console": ("python3-textual", "python3-numpy", "python3-scipy"), "wifi-active": ("kismet",),
                     "terminal": ("python3-pyte",)}
# What to say when a package is not in this system's package sources.
PACKAGE_HINTS = {
    "meshtasticd": "It comes from the Meshtastic package source, which 'sudo aiov2_ctl --add-apps' sets up.",
    "readsb": "'sudo aiov2_ctl --add-apps' installs it together with the map.",
    "kismet": "Kismet ships from its own source at kismetwireless.net, not Debian's; the feature installs and "
              "works without it, the other capture tools cover the same ground.",
}
# Units a package enables as it installs. This install switches them back off, and only when it is what added
# the package: nothing starts at boot unless the owner says so.
PACKAGE_UNITS = {
    "gps": ("gpsd", ("gpsd.socket", "gpsd.service"), "sudo systemctl enable --now gpsd.socket"),
    "mesh": ("meshtasticd", ("meshtasticd.service",), "aiov2_ctl --mesh-on-boot on"),
    "adsb": ("readsb", ("readsb.service",), "sudo systemctl start readsb"),
}
HARDWARE_TITLES = {
    "aio_board": "the AIO board",
    "internal_card": "the internal Wi-Fi and Bluetooth card",
    "flipper": "a Flipper Zero",
    "desktop": "a desktop",
}
HARDWARE_MISSING = {
    "aio_board": "No sign of the AIO board. Its radios only show while their rail is on, so this may mean nothing. "
                 "It is installed anyway and no rail was switched on to look.",
    "internal_card": "The internal Wi-Fi and Bluetooth card (USB 0e8d:7961) was not found. It only shows while the "
                     "USB rail is on. It is installed anyway and the rail is left as it is.",
    "flipper": "No Flipper is plugged in (USB 0483:5740). The rule is installed anyway and applies when one is.",
    "desktop": "No desktop was found on this machine. It is installed anyway and needs a desktop to show.",
}
# What install did, in order, before features existed. The default selection must still do every one of these.
LEGACY_INSTALL_STEPS = (
    "listening.apt", "core.copy", "tray.assets", "core.completion", "tray.desktop-entry", "flipper.udev",
    "core.rails-boot", "sdr.recovery", "core.sudoers", "core.meta",
)
NO_USER_MESSAGE = (
    "Cannot tell whose home the ops app belongs in: this is running as root with no SUDO_USER. "
    "Log in as yourself and run: sudo aiov2_ctl --install"
)
INSTALL_USAGE = (
    "Usage: sudo aiov2_ctl --install [--pick] [--all | --only LIST | --without LIST] [--dry-run] [--yes]\n"
    "       --pick lets you tick features on screen. LIST is feature keys separated by commas.\n"
    "       --dry-run includes readiness and the apt transaction. --approve-plan=TOKEN approves that exact preview.\n"
    "       See them with: aiov2_ctl --features"
)


class InstallError(ValueError):
    """A selection or command line the installer refuses, with words fit to show the user."""


def feature_keys():
    return [f["key"] for f in FEATURES]

def installable_keys(state=None):
    """feature_keys() with hidden features dropped unless they are already installed.

    A hidden feature is never offered for installation and never part of --all or a picker; it goes in
    only by an explicit --only. Once it is installed it reappears here so a picker can show it to be
    managed or removed. `state` is the install state; without it no hidden feature counts as installed."""
    return [k for k in feature_keys()
            if not feature_row(k).get("hidden")
            or (state is not None and feature_installed(k, state) != "no")]

def _valid_feature_hint():
    """The keys worth suggesting in an error: every non-hidden feature. A hidden key still works when
    named explicitly with --only, it is just not advertised here."""
    return ', '.join(k for k in feature_keys() if not feature_row(k).get("hidden"))


def feature_row(key):
    for f in FEATURES:
        if f["key"] == key:
            return f
    raise InstallError(f"Unknown feature '{key}'. Valid features: {_valid_feature_hint()}")


def default_features():
    return [f["key"] for f in FEATURES if f["required"] or f["default"]]


# Features fall into three tiers, derived from the two flags on each row. Required features (only `core`)
# are always installed and cannot be unticked. Recommended features are the usual set, ticked by default.
# Optional features go in only if you choose them. This rule lives here and nowhere else: every surface that
# shows features (the pickers, the table, the JSON report and the ops app) orders and groups off feature_tier.
TIER_ORDER = ("required", "recommended", "optional")
TIER_TITLES = {"required": "Required", "recommended": "Recommended", "optional": "Optional"}
TIER_HEADINGS = {
    "required": "Required (always installed, cannot be unticked)",
    "recommended": "Recommended (the usual set, ticked by default)",
    "optional": "Optional (off unless you tick it)",
}


def feature_tier(feature):
    """'required', 'recommended' or 'optional' for a feature row (or its key)."""
    row = feature if isinstance(feature, dict) else feature_row(feature)
    if row["required"]:
        return "required"
    return "recommended" if row["default"] else "optional"


def by_tier(keys):
    """`keys` grouped required, then recommended, then optional; the registry's order kept within each tier."""
    order = feature_keys()
    return sorted(keys, key=lambda k: (TIER_ORDER.index(feature_tier(k)), order.index(k)))


def _key_list(text):
    keys = [k.strip().lower() for k in (text or "").split(",") if k.strip()]
    if not keys:
        raise InstallError("A list of features is needed, for example: --only core,tray\n" + INSTALL_USAGE)
    unknown = [k for k in keys if k not in feature_keys()]
    if unknown:
        raise InstallError(f"Unknown feature{'s' if len(unknown) > 1 else ''}: {', '.join(unknown)}. "
                           f"Valid features: {_valid_feature_hint()}")
    return keys


def parse_install_args(args):
    """The words after --install as a dict. Raises InstallError for anything it does not know."""
    opts = {"all": False, "only": None, "without": [], "dry_run": False, "yes": False, "show_mesh_status": False,
            "pick": False, "repair": False, "source": None}
    args = list(args or [])
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--all":
            opts["all"] = True
        elif arg == "--source":
            if i + 1 >= len(args):
                raise InstallError("--source needs the path of a staged tree.\n" + INSTALL_USAGE)
            opts["source"] = args[i + 1]
            i += 1
        elif arg in ("--only", "--without"):
            if i + 1 >= len(args):
                raise InstallError(f"{arg} needs a list of features.\n" + INSTALL_USAGE)
            keys = _key_list(args[i + 1])
            if arg == "--only":
                opts["only"] = (opts["only"] or []) + keys
            else:
                opts["without"] += keys
            i += 1
        elif arg.startswith("--approve-plan=") and re.fullmatch(r"[0-9a-f]{64}", arg[15:]):
            opts["approve_plan"] = arg[15:]
        elif arg == "--dry-run":
            opts["dry_run"] = True
        elif arg == "--pick":
            opts["pick"] = True
        elif arg == "--repair":
            opts["repair"] = True
        elif arg in ("--yes", "-y"):
            opts["yes"] = True
        elif arg == "--show-mesh-status":
            opts["show_mesh_status"] = True
        else:
            raise InstallError(f"Unknown option for --install: {arg}\n" + INSTALL_USAGE)
        i += 1
    if opts["all"] and opts["only"] is not None:
        raise InstallError("--all and --only cannot be used together.\n" + INSTALL_USAGE)
    if opts["repair"] and (opts["all"] or opts["only"] is not None or opts["without"] or opts["pick"]):
        raise InstallError("--repair goes over what is already installed, so it takes no choice of features. "
                           "Use: sudo aiov2_ctl --repair [--dry-run] [--yes]")
    return opts


def resolve_features(keys):
    """The selection with everything it depends on and every required feature added, in the registry's order."""
    wanted = set()
    todo = [f["key"] for f in FEATURES if f["required"]] + list(keys)
    while todo:
        key = todo.pop()
        if key not in wanted:
            wanted.add(key)
            todo += list(feature_row(key)["needs"])
    return [k for k in feature_keys() if k in wanted]


def select_features(args, facts=None, state=None):
    """Which features to install, from --all, --only LIST, --without LIST, or the defaults when none is given.

    `facts` is taken so a caller can pass what it knows, but missing hardware never removes a feature here: it is
    still installed and the plan says what was not found."""
    opts = args if isinstance(args, dict) else parse_install_args(args)
    if opts["only"] is not None:
        keys = list(opts["only"])
    elif opts["all"]:
        keys = installable_keys(state)
    else:
        keys = default_features()
    for key in opts["without"]:
        if feature_row(key)["required"]:
            raise InstallError(f"'{key}' cannot be left out: everything else needs it.")
    keys = resolve_features(keys)
    # Leaving a feature out also leaves out whatever cannot work without it.
    dropped = set(opts["without"])
    changed = True
    while changed:
        changed = False
        for key in keys:
            if key not in dropped and dropped & set(feature_row(key)["needs"]):
                dropped.add(key)
                changed = True
    if opts["only"] is not None:
        clash = sorted(dropped & set(resolve_features(opts["only"])) - set(opts["without"]))
        if clash:
            raise InstallError(f"{', '.join(clash)} was asked for with --only but needs a feature left out "
                               f"with --without.")
    return [k for k in keys if k not in dropped]


# ---- what is here: hardware and what is already installed -----------------------------------------------------

def usb_ids_present(base=None):
    """{(vendor, product)} for every device on the USB bus, from sysfs."""
    base = base or USB_SYSFS_BASE
    ids = set()
    try:
        names = os.listdir(base)
    except OSError:
        return ids
    for name in names:
        if ":" in name:           # an interface such as 1-1:1.0, not a device
            continue
        vid = read_sysfs(os.path.join(base, name, "idVendor"))
        pid = read_sysfs(os.path.join(base, name, "idProduct"))
        if vid and pid:
            ids.add((vid.lower(), pid.lower()))
    return ids


def desktop_available(environ=None, listdir=os.listdir):
    """True with a desktop session running, or one installed to log in to. sudo drops most of the session's
    variables, so the installed sessions are looked at as well."""
    env = os.environ if environ is None else environ
    if any(env.get(v) for v in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE")):
        return True
    for folder in ("/usr/share/xsessions", "/usr/share/wayland-sessions"):
        try:
            if any(name.endswith(".desktop") for name in listdir(folder)):
                return True
        except OSError:
            pass
    return False


def hardware_facts(usb_ids=None, environ=None, exists=os.path.exists, listdir=os.listdir):
    """Plain facts about this machine, for the planner. Read only: nothing is switched on to look, so a radio
    whose rail is off is honestly 'not found'."""
    ids = usb_ids_present() if usb_ids is None else set(usb_ids)
    internal_card = MT7921_USB_ID in ids
    aio_board = bool(internal_card or any(i in ids for i in RTLSDR_USB_IDS)
                     or exists(AIO_BOARD_PACKAGE_DOC) or exists("/dev/spidev1.0"))
    return {
        "aio_board": aio_board,
        "internal_card": internal_card,
        "flipper": FLIPPER_USB_ID in ids,
        "desktop": desktop_available(environ, listdir),
    }


def invoking_user(environ=None, euid=None, by_name=pwd.getpwnam, by_uid=pwd.getpwuid):
    """The person this install is for, as a passwd entry, or None when that cannot be told.

    Not root: whoever is running this. Root: only the user named by sudo. Plain root (a root login, su, a boot
    script) gets None on purpose: guessing would put the ops app in the wrong home or run git as root."""
    env = os.environ if environ is None else environ
    euid = os.geteuid() if euid is None else euid
    try:
        if euid != 0:
            return by_uid(euid)
        name = env.get("SUDO_USER", "")
        uid = env.get("PKEXEC_UID", "")
        if not name and uid.isdigit() and int(uid) != 0:
            # Started by pkexec (the installer window asking for a password): it names the user by number.
            entry = by_uid(int(uid))
            return entry if entry.pw_uid != 0 and _USERNAME_RE.match(entry.pw_name) else None
        if not name or name == "root" or not _USERNAME_RE.match(name):
            return None
        entry = by_name(name)
    except KeyError:
        return None
    return entry if entry.pw_uid != 0 else None


def as_user(user, cmd, euid=None, env=None):
    """The command line that runs `cmd` as `user`. As root that is sudo -u (with the user's own HOME); when
    already that user it is the command itself. `env` is passed on the command line because sudo starts the
    command with a clean environment."""
    euid = os.geteuid() if euid is None else euid
    cmd = list(cmd)
    if env:
        cmd = ["env", *[f"{k}={v}" for k, v in sorted(env.items())], *cmd]
    if euid == 0:
        return ["sudo", "-u", user, "-H", "--", *cmd]
    return cmd


def ops_checkout_path(home):
    """Where the ops app used to be cloned, when it was a repository of its own."""
    return os.path.join(home, OPS_CHECKOUT_NAME)


def app_source(repo, isfile=os.path.isfile):
    """The folder the ops app and console run from: this tool's checkout when it holds them, else None. An
    install made from a single downloaded file has no checkout, and so no app."""
    if repo and all(isfile(os.path.join(repo, name)) for name in APP_FILES):
        return repo
    return None


def source_repo():
    """The checkout this run would install from, or None: the one it is run from, else the one an earlier
    install recorded."""
    recorded = (load_install_meta() or {}).get("repo_path")
    repo = source_checkout(os.path.realpath(__file__), os.path.realpath(INSTALLED_PATH), get_git_root(),
                           recorded if recorded and os.path.isdir(recorded) else None)
    return os.path.realpath(repo) if repo else None


def is_ops_remote(url):
    """True when a git remote address is the old ops repository, however it is spelled (https, ssh, with or without
    .git)."""
    text = (url or "").strip().lower()
    if text.endswith(".git"):
        text = text[:-4]
    text = text.rstrip("/")
    want = OPS_REPO_NAME.lower()
    return any(text == prefix + want for prefix in (
        "https://github.com/", "http://github.com/", "git@github.com:", "ssh://git@github.com/",
        "git://github.com/"))


def _run_text(cmd, cwd=None, timeout=None):
    """(return code, stdout, stderr). A command that cannot be started counts as failed."""
    try:
        done = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return done.returncode, done.stdout or "", done.stderr or ""
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)


def checkout_state(path, user, run=_run_text, lstat=os.lstat, euid=None):
    """What is at the place the ops app used to be cloned: 'missing', 'ours' (that repository), 'link' (a
    symbolic link, never followed), 'not-git' (something else is there) or 'other' (a different repository). git runs as the
    user, never as root."""
    try:
        st = lstat(path)
    except OSError:
        return "missing"
    if stat.S_ISLNK(st.st_mode):
        return "link"
    if not stat.S_ISDIR(st.st_mode):
        return "not-git"
    rc, out, _ = run(as_user(user, ["git", "-C", path, "remote", "get-url", "origin"], euid=euid), timeout=30)
    if rc != 0:
        return "not-git"
    return "ours" if is_ops_remote(out) else "other"


def apt_candidate(policy_text):
    """The version apt would install, from 'apt-cache policy PKG', or None when there is none."""
    m = re.search(r"^\s*Candidate:\s*(\S+)", policy_text or "", re.M)
    if not m or m.group(1) == "(none)":
        return None
    return m.group(1)


def package_installed(pkg, run=_run_text):
    rc, out, _ = run(["dpkg-query", "-W", "-f=${Status}", pkg], timeout=30)
    return rc == 0 and "install ok installed" in out


def package_available(pkg, run=_run_text):
    rc, out, _ = run(["apt-cache", "policy", pkg], timeout=60)
    return rc == 0 and apt_candidate(out) is not None


def package_lists_present(listdir=os.listdir, path="/var/lib/apt/lists"):
    """True when apt has fetched its package lists. A fresh system image often has none, and then apt knows
    of no package at all, which says nothing about what its sources hold."""
    try:
        return any(n.endswith("_Packages") or "_Packages." in n for n in listdir(path))
    except OSError:
        return False


def all_feature_packages():
    seen = []
    for f in FEATURES:
        for pkg in f["apt"]:
            if pkg not in seen:
                seen.append(pkg)
    return seen


def _file_is(path, text):
    try:
        with open(path) as f:
            return f.read() == text
    except OSError:
        return False


def install_state(environ=None, euid=None, run=_run_text):
    """What is installed now, for the planner and for --features. Read only and safe without root; what cannot
    be read without root is left as 'not known' (None)."""
    euid = os.geteuid() if euid is None else euid
    who = invoking_user(environ, euid)
    installed = {p for p in all_feature_packages() if package_installed(p, run)}
    lists = package_lists_present()
    unavailable = ({p for p in all_feature_packages() if p not in installed and not package_available(p, run)}
                   if lists else set())
    present = set()
    if os.path.isfile(INSTALLED_PATH):
        present.add("exe")
    if os.path.isfile(COMPLETION_PATH):
        present.add("completion")
    if os.path.isfile(RAILS_BOOT_SERVICE_PATH):
        present.add("rails-unit")
    if os.path.isfile(SYSTEM_DESKTOP_PATH):
        present.add("desktop-entry")
    if _file_is(COMPANION_UDEV_PATH, COMPANION_UDEV_RULES):
        present.add("udev")
    if os.path.isfile(SDR_RECOVERY_DROPIN_PATH):
        present.add("sdr-recovery")
    source = app_source(source_repo())
    old_checkout = False
    if who:
        old_checkout = checkout_state(ops_checkout_path(who.pw_dir), who.pw_name, run, euid=euid) == "ours"
        apps = os.path.join(who.pw_dir, ".local", "share", "applications")
        for marker, (_, name, _) in zip(("gui-shortcut", "console-shortcut"), OPS_SHORTCUTS):
            if os.path.isfile(os.path.join(apps, name)):
                present.add(marker)
        if os.path.isfile(os.path.join(who.pw_dir, ".config", "autostart", "aiov2_ctl.desktop")):
            present.add("autostart")
    if source:
        present.add("app-files")
    pictures = load_wiki_pictures(source) if source else {}
    if who:
        if os.path.isfile(os.path.join(wiki_home(who.pw_dir), "enabled")):
            present.add("wiki-on")
        if pictures and not wiki_pictures_missing(pictures, wiki_home(who.pw_dir)):
            present.add("wiki-pictures")
        if os.path.isfile(os.path.join(ghost_home(who.pw_dir), "enabled")):
            present.add("ghost-on")
        if os.path.isfile(os.path.join(iga_home(who.pw_dir), "enabled")):
            present.add("browser-on")
        if os.path.isfile(os.path.join(apps, IGA_LAUNCHER_FILE)):
            present.add("browser-launcher")
        if os.path.isfile(os.path.join(media_home(who.pw_dir), "enabled")):
            present.add("media-on")
        if os.path.isfile(os.path.join(terminal_home(who.pw_dir), "enabled")):
            present.add("terminal-on")
        if os.path.isfile(os.path.join(wifi_active_home(who.pw_dir), "enabled")):
            present.add("wifi-active-on")
    # The rules file can only be read by root; anyone else asks sudo what they may run, which needs no password
    # once the rules are there.
    listening = None
    if euid == 0:
        try:
            with open(SUDOERS_PATH) as f:
                listening = "--wifi-listen" in f.read()
        except OSError:
            listening = False
    else:
        rc, out, _ = run(["sudo", "-n", "-l"], timeout=20)
        if rc == 0:
            listening = "--wifi-listen" in out
    if listening:
        present.add("sudoers-listening")
    return {
        "user": who.pw_name if who else None,
        "home": who.pw_dir if who else None,
        "app_source": source,
        "old_checkout": old_checkout,
        "wiki_pictures": {"count": len(pictures), "bytes": sum(p["bytes"] for p in pictures.values())},
        "remote": (load_install_meta() or {}).get("remote"),
        "installed": installed,
        "unavailable": unavailable,
        "no_package_lists": not lists,
        "sudoers_listening": listening,
        "present": present,
    }


FEATURE_MARKERS = {
    "core": ("exe", "completion", "rails-unit"),
    "tray": ("desktop-entry",),
    "app": ("app-files", "gui-shortcut"),
    "console": ("app-files", "console-shortcut"),
    "wiki": ("wiki-on",),
    "wikipics": ("wiki-pictures",),
    "ghost": ("ghost-on",),
    "browser": ("browser-on", "browser-launcher"),
    "media": ("media-on",),
    "terminal": ("terminal-on",),
    "wifi-active": ("wifi-active-on",),
    "sdr": ("sdr-recovery",),
    "listening": ("sudoers-listening",),
    "flipper": ("udev",),
    "autostart": ("autostart",),
}


def feature_installed(key, state):
    """'yes', 'partly' or 'no': whether a feature looks installed, from the state alone."""
    f = feature_row(key)
    optional = OPTIONAL_PACKAGES.get(key, ())
    packages = [pkg in state.get("installed", ()) for pkg in f["apt"] if pkg not in optional]
    markers = FEATURE_MARKERS.get(key, ())
    marks = [m in state.get("present", ()) for m in markers]
    if (packages or marks) and all(packages + marks):
        return "yes"
    # A package on its own proves nothing (git and PyQt are on most machines), and nor do the app's files, which
    # come with every checkout. Where a feature writes something of its own, only that counts as a start.
    own = [m in state.get("present", ()) for m in markers if m != "app-files"]
    return "partly" if any(own if own else packages) else "no"


def feature_runtime_ready(key, state):
    """Runtime prerequisites present, separate from all the installer's convenience/housekeeping files."""
    feature = feature_row(key)
    packages = [pkg in state.get("installed", ()) for pkg in feature["apt"]
                if pkg not in OPTIONAL_PACKAGES.get(key, ())]
    markers = FEATURE_MARKERS.get(key, ())
    if key == "core":
        markers = ("exe",)               # completion and the boot housekeeping unit do not run the app
    elif key == "sdr":
        markers = ()                     # the watchdog is housekeeping, not a decoder dependency
    elif key == "browser":
        markers = ("browser-on",)
    checks = packages + [marker in state.get("present", ()) for marker in markers]
    return bool(checks) and all(checks)


# ---- the planner ------------------------------------------------------------------------------------------------

def _step(feature_key, name, kind, detail, root, undo, **extra):
    step = {"id": f"{feature_key}.{name}", "feature": feature_key, "kind": kind, "detail": detail, "root": root,
            "undo": undo}
    step.update(extra)
    return step


def _apt_step(key, state):
    f = feature_row(key)
    if not f["apt"]:
        return []
    have = [p for p in f["apt"] if p in state.get("installed", ())]
    need = [p for p in f["apt"] if p not in have]
    if need:
        detail = "Install the package" + ("s " if len(need) > 1 else " ") + ", ".join(need)
        if have:
            detail += f" (already here: {', '.join(have)})"
    else:
        detail = "Packages already here: " + ", ".join(have)
    steps = [_step(key, "apt", "apt", detail + ".", True,
                   "Remove with: sudo apt remove " + " ".join(f["apt"]),
                   packages=tuple(f["apt"]), optional=tuple(OPTIONAL_PACKAGES.get(key, ())))]
    for pkg in need:
        if pkg in state.get("unavailable", ()):
            if pkg in OPTIONAL_PACKAGES.get(key, ()):
                if pkg in PACKAGE_HINTS:
                    text = f"{pkg} is not in this system's package sources. {PACKAGE_HINTS[pkg]}"
                else:
                    text = (f"{pkg} is not in this system's package sources. The console installs what it lacks "
                            f"itself the first time you run it, as you, not as root.")
            else:
                text = f"{pkg} is not in this system's package sources, so it cannot be installed from here."
                if pkg in PACKAGE_HINTS:
                    text += " " + PACKAGE_HINTS[pkg]
            steps.append(_step(key, f"apt-missing-{pkg}", "note", text, False, ""))
    return steps


def _hold_step(key):
    if key not in PACKAGE_UNITS:
        return []
    pkg, units, start = PACKAGE_UNITS[key]
    return [_step(key, "hold", "service-off",
                  f"If this install is what adds {pkg}, stop it and keep it from starting at boot "
                  f"({', '.join(units)}). One that was already here is left exactly as it is. "
                  f"Start it yourself with: {start}", True, "", package=pkg, disables=tuple(units), start=start)]


# ---- the local wiki ----------------------------------------------------------------------------------------------
# The wiki's pages come with the checkout (docs/wiki) and the ops app shows them in a Wiki tab. Its pictures do
# not come with it: they are lossless WebP files kept in the project's GitHub wiki, listed in
# docs/wiki/pictures.json with their size and SHA-256, and downloaded only for someone who picks 'wikipics'.
WIKI_DIR = os.path.join("docs", "wiki")
PROJECT_REPO = "AceMedia/aiov2_ctl"
WIKI_PICTURE_LIMIT = 4 << 20          # no single picture is anywhere near this
_WIKI_PICTURE_PATH = re.compile(r"img/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_.-]+\.webp")


def wiki_home(home):
    """Where a user's wiki switch and downloaded pictures are kept."""
    return os.path.join(home, ".local", "share", "aiov2_ctl", "wiki")


def repo_slug(url):
    """'OWNER/NAME' from a GitHub address, however it is spelled, or None."""
    m = re.search(r"github\.com[:/]+([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?\s*$", url or "")
    return f"{m.group(1)}/{m.group(2)}" if m else None


def ghost_home(home):
    """Where a user's Ghost hunt switch and saved sessions are kept: only on the device, only for that user."""
    return os.path.join(home, ".local", "share", "aiov2_ctl", "ghost")


def media_home(home):
    """Where a user's Media tab switch is kept: only on the device, only for that user."""
    return os.path.join(home, ".local", "share", "aiov2_ctl", "media")


def terminal_home(home):
    """Where a user's Terminal tab switch is kept: only on the device, only for that user."""
    return os.path.join(home, ".local", "share", "aiov2_ctl", "terminal")


def wifi_active_home(home):
    """Where the operator's Wi-Fi+ switch and private captures live: only on the device, only for that user."""
    return os.path.join(home, ".local", "share", "aiov2_ctl", "wifi-active")


WIFI_ACTIVE_NOTICE = (
    "Authorised use only. These are active Wi-Fi testing tools for the owner of this device. Use them ONLY "
    "on networks you own or have explicit written authorisation to test. In the app, every transmit is "
    "single-target and behind a per-run authorisation; there is no broadcast or mass option."
)


def _wifi_active_steps(key, state):
    """Switch on the hidden Wi-Fi+ tab: an authorised-use notice and one empty switch file written as the
    user (folder 0700). The packages are installed by the usual apt step before this; no rail is switched."""
    user, home = state.get("user"), state.get("home")
    if not user or not home:
        return [_step(key, "no-user", "note", NO_USER_MESSAGE.replace("the ops app", "the Wi-Fi+ tab"),
                      False, "", blocks=True)]
    folder = wifi_active_home(home)
    return [_step(key, "notice", "note", WIFI_ACTIVE_NOTICE, False, ""),
            _step(key, "on", "wifi-active-on",
                  f"Switch on the Wi-Fi+ tab in the ops app for {user}: an empty file, {folder}/enabled, the "
                  f"folder 0700. The tab stays hidden until this switch is on. Every transmit it offers is "
                  f"single-target and behind a per-run authorisation; it switches no rail and starts nothing "
                  f"at boot. Captures and per-run logs are kept in {folder}/captures, readable only by you.",
                  False, f"Remove {folder}/enabled", path=folder),
            _step(key, "sudoers", "wifi-active-sudoers",
                  f"Install a scoped rule so {user} can run the gated active-radio command without a "
                  f"password prompt each time ({WIFI_ACTIVE_SUDOERS_PATH}, for exactly the --wifi-active "
                  f"command path). Every run still needs the per-run authorisation, the single-target rule, "
                  f"the SDR and battery checks and the log; this only removes the become-root-each-time "
                  f"step. It is removed when the feature is disabled.", True,
                  "sudo aiov2_ctl --uninstall --only wifi-active")]


def _ghost_steps(key, state):
    """The one step for the Ghost hunt tab: an empty switch file, written as the user. Nothing is installed."""
    user, home = state.get("user"), state.get("home")
    if not user or not home:
        return [_step(key, "no-user", "note", NO_USER_MESSAGE.replace("the ops app", "the Ghost hunt tab"), False,
                      "", blocks=True)]
    folder = ghost_home(home)
    return [_step(key, "on", "ghost-on",
                  f"Switch on the Ghost hunt tab in the ops app for {user}: an empty file, {folder}/enabled. It is "
                  f"for fun only: playful meters built from readings the app already has. It installs no "
                  f"packages, switches no rail and starts no scan. Sessions you record are kept in {folder}, "
                  f"readable only by you, and are never sent anywhere.",
                  False, f"Remove {folder}/enabled", path=folder)]


def _media_steps(key, state):
    """The one step for the Media tab: an empty switch file, written as the user. Its package,
    python3-pyqt6.qtmultimedia, is installed by the usual package step before this."""
    user, home = state.get("user"), state.get("home")
    if not user or not home:
        return [_step(key, "no-user", "note", NO_USER_MESSAGE.replace("the ops app", "the Media tab"), False,
                      "", blocks=True)]
    folder = media_home(home)
    return [_step(key, "on", "media-on",
                  f"Switch on the Media tab in the ops app for {user}: an empty file, {folder}/enabled. It plays "
                  f"the video and audio files already in your ~/Music, ~/Videos and ~/Downloads folders; it "
                  f"installs no files of your own, switches no rail and sends nothing anywhere.",
                  False, f"Remove {folder}/enabled", path=folder)]


def _terminal_steps(key, state):
    """The one step for the Terminal tab: an empty switch file, written as the user. Its package, python3-pyte,
    is installed by the usual package step before this."""
    user, home = state.get("user"), state.get("home")
    if not user or not home:
        return [_step(key, "no-user", "note", NO_USER_MESSAGE.replace("the ops app", "the Terminal tab"), False,
                      "", blocks=True)]
    folder = terminal_home(home)
    return [_step(key, "on", "terminal-on",
                  f"Switch on the Terminal tab in the ops app for {user}: an empty file, {folder}/enabled. It "
                  f"runs your own login shell in a pseudo terminal, as you, never as root; it switches no rail "
                  f"and sends nothing anywhere.",
                  False, f"Remove {folder}/enabled", path=folder)]


IGA_LAUNCHER_FILE = "iga-browser.desktop"


def iga_home(home):
    """Where a user's IGA browser switch, bookmarks, history (only if asked for) and browser profile are kept."""
    return os.path.join(home, ".local", "share", "aiov2_ctl", "iga")


def _browser_steps(key, state):
    """The IGA browser's own step: a switch file and a start-menu entry, both written as the user. Its package,
    python3-pyqt6.qtwebengine, is installed by the usual package step before this."""
    user, home = state.get("user"), state.get("home")
    if not user or not home:
        return [_step(key, "no-user", "note", NO_USER_MESSAGE.replace("the ops app", "the IGA browser"), False,
                      "", blocks=True)]
    folder = iga_home(home)
    return [_step(key, "on", "browser-on",
                  f"Switch on the IGA tab in the ops app for {user}: an empty file, {folder}/enabled, and a "
                  f"start-menu entry 'IGA browser' that opens a standalone browser window. IGA loads only the pages you "
                  f"ask for. Its bookmarks, cookies and saved logins are kept in {folder}, readable only by you. "
                  f"It switches no rail.",
                  False, f"Remove {folder}/enabled and the 'IGA browser' start-menu entry", path=folder,
                  source=state.get("app_source"))]


def wiki_pictures_url(remote=None):
    """Where the wiki's pictures are served from: the wiki of the repository this was installed from."""
    return f"https://raw.githubusercontent.com/wiki/{repo_slug(remote) or PROJECT_REPO}/"


def good_wiki_pictures(data):
    """The entries of a pictures list that are what they should be: a WebP under img/, a sane size, a SHA-256.
    Anything else is dropped, so a path can never lead out of the pictures folder."""
    good = {}
    for path, info in (data.items() if isinstance(data, dict) else ()):
        if (isinstance(path, str) and _WIKI_PICTURE_PATH.fullmatch(path) and ".." not in path
                and isinstance(info, dict) and isinstance(info.get("bytes"), int)
                and not isinstance(info.get("bytes"), bool) and 0 < info["bytes"] <= WIKI_PICTURE_LIMIT
                and isinstance(info.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", info["sha256"])):
            good[path] = {"bytes": info["bytes"], "sha256": info["sha256"]}
    return good


def load_wiki_pictures(source):
    """The list of the wiki's pictures kept in the checkout, or {} when there is none."""
    try:
        with open(os.path.join(source, WIKI_DIR, "pictures.json"), encoding="utf-8") as f:
            return good_wiki_pictures(json.load(f))
    except (OSError, ValueError, TypeError):
        return {}


def wiki_pictures_missing(pictures, folder, size=os.path.getsize):
    """The listed pictures that are not in `folder` at their right size."""
    gone = []
    for path, info in sorted(pictures.items()):
        try:
            if size(os.path.join(folder, path)) != info["bytes"]:
                gone.append(path)
        except OSError:
            gone.append(path)
    return gone


def fetch_wiki_pictures(pictures, folder, base_url, get=None):
    """Download the listed pictures that are not already here. Each is checked against its size and SHA-256
    before it is put in place, so a wrong or cut-off file is never kept. Returns (fetched, already, failed);
    failed is [(path, why)]."""
    import hashlib

    def over_the_network(url):
        import urllib.request
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.read(WIKI_PICTURE_LIMIT + 1)
    get = get or over_the_network
    fetched, already, failed = [], [], []
    for path, info in sorted(pictures.items()):
        target = os.path.join(folder, path)
        try:
            with open(target, "rb") as f:
                if hashlib.sha256(f.read()).hexdigest() == info["sha256"]:
                    already.append(path)
                    continue
        except OSError:
            pass
        try:
            data = get(base_url + path)
        except Exception as exc:
            failed.append((path, str(exc) or type(exc).__name__))
            continue
        if len(data) != info["bytes"] or hashlib.sha256(data).hexdigest() != info["sha256"]:
            failed.append((path, "what came back is not the listed picture"))
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        part = target + ".part"
        with open(part, "wb") as f:
            f.write(data)
        os.replace(part, target)
        fetched.append(path)
    return fetched, already, failed


def wiki_pictures_command(args):
    """aiov2_ctl --wiki-pictures fetch CHECKOUT FOLDER URL: the download step, run as the user by the
    installer. Returns the exit code."""
    args = list(args or ())
    if len(args) != 4 or args[0] != "fetch":
        print("Usage: aiov2_ctl --wiki-pictures fetch CHECKOUT FOLDER URL")
        return 2
    if os.geteuid() == 0:
        print("Run this as yourself, not as root: the pictures go in your own folder.")
        return 1
    if not args[3].startswith(("https://", "file://")):
        print("The address must start with https:// (or file:// for a copy on this machine).")
        return 2
    pictures = load_wiki_pictures(args[1])
    if not pictures:
        print(f"No list of pictures in {os.path.join(args[1], WIKI_DIR)}.")
        return 1
    fetched, already, failed = fetch_wiki_pictures(pictures, args[2], args[3])
    print(f"{len(fetched)} downloaded, {len(already)} already here, {len(failed)} failed.")
    for path, why in failed[:5]:
        print(f"  {path}: {why}")
    return 1 if failed else 0


def _wiki_steps(key, state):
    """The steps for the local wiki (the Wiki tab's switch) and for its pictures (the download)."""
    user, home, source = state.get("user"), state.get("home"), state.get("app_source")
    if not user or not home:
        return [_step(key, "no-user", "note", NO_USER_MESSAGE.replace("the ops app", "the wiki"), False, "",
                      blocks=True)]
    if not source:
        return [_step(key, "no-files", "note",
                      "The wiki's pages come with this tool's git checkout, and this install is not running "
                      "from one. Install git and run install.sh, and they go in with it.", False, "",
                      skips=True)]
    folder = wiki_home(home)
    if key == "wiki":
        return [_step(key, "on", "wiki-on",
                      f"Switch on the Wiki tab in the ops app for {user}: an empty file, {folder}/enabled. The "
                      f"pages are already here, in {os.path.join(source, WIKI_DIR)}, and are read offline.",
                      False, f"Remove {folder}/enabled", path=folder)]
    info = state.get("wiki_pictures") or {}
    if not info.get("count"):
        return [_step(key, "no-list", "note",
                      "This version has no list of the wiki's pictures, so there is nothing to download.",
                      False, "", skips=True)]
    url = wiki_pictures_url(state.get("remote"))
    return [_step(key, "fetch", "wiki-pictures",
                  f"Download the wiki's {info['count']} pictures ({info['bytes'] / 1e6:.1f} MB) from {url} "
                  f"into {folder}, as {user}. Each is checked against the list in docs/wiki/pictures.json "
                  f"before it is kept. Nothing about you or this machine is sent.", False,
                  f"Remove {folder}/img", path=folder, source=source, url=url)]


def _ops_steps(key, selected, state):
    """Each app/console launcher has its own prerequisites; old-checkout cleanup is shared housekeeping."""
    both = [candidate for candidate in ("app", "console") if candidate in selected]
    user, home = state.get("user"), state.get("home")
    if not user or not home:
        return [_step(key, "no-user", "note", NO_USER_MESSAGE, False, "", blocks=True)]
    path = state.get("app_source")
    if not path:
        return [_step(key, "no-files", "note",
                      "The ops app and console come with this tool's git checkout, and this install is not "
                      "running from one that holds them. Install git and run install.sh, which keeps such a "
                      "checkout, and they go in with it.", False, "", skips=True)]
    title = "uConsole Ops" if key == "app" else "uConsole Ops Console"
    name = OPS_SHORTCUTS[0 if key == "app" else 1][1]
    steps = [_step(key, "launchers", "launchers",
                   f"Write the start-menu shortcut {title} as {user}: "
                   f"python3 -m ops_gui --install-launchers --only {key}, run in {path}. "
                   f"It runs from that folder, as {user}.", False,
                   f"Remove {home}/.local/share/applications/{name}", path=path, launcher=key)]
    if key == "app":
        steps.append(_step(key, "phone-services", "phone-services",
                           "Install optional phone units without starting or enabling them.", True,
                           "Remove the installed phone units and their private scripts.", path=path))
    if state.get("old_checkout") and key == both[0]:
        old = ops_checkout_path(home)
        steps.append(_step(key, "old-folder", "old-folder",
                           f"Remove {old}, as {user}: the ops app used to be kept there and now comes with "
                           f"this tool. Only if it holds nothing of yours: no changed files, nothing unpushed, "
                           f"nothing stashed. Otherwise it is left and you are told why. An ops app or "
                           f"console running from it is closed first.", False, "",
                           path=old, shared_with=tuple(both[1:]), housekeeping=True))
    return steps


def install_prerequisites(plan):
    """Attach a step graph and keep prerequisites ahead of their dependants.

    Independent feature branches keep running. Each feature needs its parents, and activation/setup also
    needs its own packages. Package-only features carry the parent prerequisites on their apt step.
    service-off is safety cleanup: it must still run after a partly failed apt operation added a service.
    core.meta also stays independent so a failed install can retain its diagnostic journal.
    """
    anchors = {}
    for step in plan:
        relevant = (step["kind"] in ("apt", "launchers", "udev") or step["kind"].endswith("-on")
                    or step["id"] in ("core.copy", "tray.desktop-entry"))
        if relevant or step.get("blocks") or step.get("skips"):
            for key in (step["feature"], *step.get("shared_with", ())):
                anchors.setdefault(key, []).append(step["id"])
    ids = {step["id"] for step in plan}
    annotated = []
    for step in plan:
        needs = list(step.get("requires", ()))
        if (step["kind"] != "service-off" and step["id"] != "core.meta"
                and (step["kind"] != "note" or step.get("blocks") or step.get("skips"))):
            owners = (step["feature"], *step.get("shared_with", ()))
            for key in owners:
                own_apt = f"{key}.apt"
                if own_apt in ids and own_apt != step["id"]:
                    needs.append(own_apt)
                for parent in feature_row(key)["needs"]:
                    needs.extend(anchors.get(parent, ()))
            if step["feature"] == "core" and step["id"] != "core.copy":
                needs.append("core.copy")
            if step["kind"] == "old-folder":
                needs.extend(s["id"] for s in plan if s["kind"] == "launchers")
        annotated.append(dict(step, requires=tuple(dict.fromkeys(needs))))
    ordered, finished = [], set()
    while annotated:
        ready = next((step for step in annotated if set(step["requires"]) <= finished), None)
        if ready is None:
            raise InstallError("The install plan has a missing or circular prerequisite; nothing was installed.")
        ordered.append(ready)
        finished.add(ready["id"])
        annotated.remove(ready)
    return ordered


def install_plan(selected_keys, facts, state):
    """The steps that install a selection, in order, as plain data. Pure: reads nothing and changes nothing.

    Each step is a dict: id, feature, kind (apt, copy, sudoers, udev, systemd, service-off, old-folder,
    launchers, desktop-entry, autostart, note), detail in plain words, root (whether it needs root), undo (how
    to take it back, '' when there is nothing to take back). Dependencies are added. A feature whose hardware
    was not found is still planned, with a note saying what was missing."""
    facts = facts or {}
    state = state or {}
    selected = resolve_features(selected_keys)
    user = state.get("user")
    listening = "listening" in selected or bool(state.get("sudoers_listening"))
    plan = []
    for key in selected:
        f = feature_row(key)
        if f["hardware"] and facts.get(f["hardware"]) is False:
            plan.append(_step(key, "hardware", "note", HARDWARE_MISSING[f["hardware"]], False, ""))
        plan += _apt_step(key, state)
        if key == "core":
            if state.get("no_package_lists"):
                plan.append(_step(key, "no-lists", "note",
                                  "This system has not fetched its package lists yet. The install fetches them "
                                  "first (apt-get update); until then it is not known whether a package is "
                                  "missing from the package sources.", False, ""))
            plan.append(_step(key, "copy", "copy",
                              f"Copy this program to {INSTALLED_PATH}, and link it where sudo looks if it "
                              f"would not find it there.", True, f"Remove {INSTALLED_PATH}"))
            plan.append(_step(key, "completion", "copy", f"Write bash completion to {COMPLETION_PATH}.", True,
                              f"Remove {COMPLETION_PATH}"))
            plan.append(_step(key, "rails-boot", "systemd",
                              f"Write {RAILS_BOOT_SERVICE} and keep it enabled, as install always has: at boot "
                              f"it puts each rail in the state you saved (all off unless you chose otherwise). "
                              f"It switches nothing now.", True,
                              f"sudo systemctl disable {RAILS_BOOT_SERVICE}; remove {RAILS_BOOT_SERVICE_PATH}",
                              enables=(RAILS_BOOT_SERVICE,)))
            who = user or "the user who ran sudo"
            plan.append(_step(key, "sudoers", "sudoers",
                              f"Write {SUDOERS_PATH} for {who}: exact commands only, for rails, the boot "
                              f"device and the mesh and aircraft services"
                              + (", and passive listening." if listening else "; no listening rules."), True,
                              "sudo aiov2_ctl --setup-sudoers --remove", listening=listening))
            plan.append(_step(key, "meta", "copy",
                              f"Note where this was installed from in {INSTALL_META_PATH}, for --update.", True,
                              f"Remove {INSTALL_META_PATH}"))
        elif key == "tray":
            plan.append(_step(key, "assets", "copy", f"Copy the icons to {ASSET_BASE}.", True,
                              f"Remove {ASSET_BASE}/img"))
            plan.append(_step(key, "desktop-entry", "desktop-entry",
                              f"Write the start-menu entry {SYSTEM_DESKTOP_PATH}.", True,
                              f"Remove {SYSTEM_DESKTOP_PATH}"))
            plan.append(_step(key, "installer-entry", "desktop-entry",
                              f"Write the installer's start-menu entry {INSTALLER_DESKTOP_PATH}.", True,
                              f"Remove {INSTALLER_DESKTOP_PATH}"))
        elif key in ("app", "console"):
            plan += _ops_steps(key, selected, state)
            if key == "console":
                plan.append(_step(key, "python", "note",
                                  "The console's meshtastic library is not an apt package. The console installs "
                                  "what it lacks itself the first time you run it, as you; this installer "
                                  "never runs pip as root.", False, ""))
        elif key in ("wiki", "wikipics"):
            plan += _wiki_steps(key, state)
        elif key == "ghost":
            plan += _ghost_steps(key, state)
        elif key == "browser":
            plan += _browser_steps(key, state)
        elif key == "media":
            plan += _media_steps(key, state)
        elif key == "terminal":
            plan += _terminal_steps(key, state)
        elif key == "wifi-active":
            plan += _wifi_active_steps(key, state)
        elif key == "sdr":
            plan.append(_step(key, "recovery", "systemd",
                              f"Write the readsb recovery ({SDR_RECOVERY_DROPIN_PATH}) and the once-a-minute "
                              f"check ({SDR_WATCHDOG_TIMER}), kept enabled as install always has. It acts only "
                              f"while the SDR rail is on and readsb is running without a tuner; it never "
                              f"switches on a rail that is off.", True,
                              f"sudo systemctl disable --now {SDR_WATCHDOG_TIMER}; remove "
                              f"{SDR_RECOVERY_DROPIN_PATH}", enables=(SDR_WATCHDOG_TIMER,)))
        elif key == "flipper":
            plan.append(_step(key, "udev", "udev",
                              f"Write {COMPANION_UDEV_PATH} so you can open a Flipper or ESP32 board without "
                              f"root.", True, f"Remove {COMPANION_UDEV_PATH}"))
        elif key == "autostart":
            who = user or "you"
            if user:
                plan.append(_step(key, "entry", "autostart",
                                  f"Start the tray when {who} logs in: write "
                                  f"~{who}/.config/autostart/aiov2_ctl.desktop as {who}.", False,
                                  "aiov2_ctl --no-autostart", starts_at_login=True))
            else:
                plan.append(_step(key, "no-user", "note", NO_USER_MESSAGE.replace("the ops app", "the tray"),
                                  False, "", blocks=True))
        plan += _hold_step(key)
    return install_prerequisites(plan)


def format_plan(plan, selected):
    lines = ["This will install: " + ", ".join(selected), ""]
    current = None
    n = 0
    for step in plan:
        if step["feature"] != current:
            current = step["feature"]
            lines.append(f"{feature_row(current)['title']} ({current})")
        if step["kind"] == "note":
            lines.append(f"      note: {step['detail']}")
        else:
            n += 1
            lines.append(f"  {n:>2}. {step['detail']}" + ("" if step["root"] else "  [as you, not root]"))
    lines.append("")
    lines.append("No rail is switched on, no radio is started, and nothing is made to start at boot beyond "
                 "what is listed above.")
    return "\n".join(lines)


def format_features(state, facts, show_hidden=False):
    lines = [f"{'feature':<10} {'default':<8} {'installed':<10} what it is, and what it needs", "-" * 78]
    for tier in TIER_ORDER:
        group = [f for f in FEATURES if feature_tier(f) == tier
                 and not (f.get("hidden") and not show_hidden and feature_installed(f["key"], state) == "no")]
        if not group:
            continue
        lines.append("")
        lines.append(TIER_HEADINGS[tier])
        for f in group:
            default = "always" if f["required"] else ("on" if f["default"] else "off")
            needs = []
            if f["apt"]:
                needs.append("packages " + ", ".join(f["apt"]))
            if f["hardware"]:
                found = facts.get(f["hardware"])
                needs.append(HARDWARE_TITLES[f["hardware"]]
                             + (" (found)" if found else " (not found now)" if found is False else ""))
            if f["needs"]:
                needs.append("feature " + ", ".join(f["needs"]))
            lines.append(f"{f['key']:<10} {default:<8} {feature_installed(f['key'], state):<10} {f['title']}: "
                         f"{f['summary']}")
            lines.append(f"{'':<30} needs: {'; '.join(needs) if needs else 'nothing else'}")
    lines.append("")
    lines.append("Install with: sudo aiov2_ctl --install [--pick] [--all | --only LIST | --without LIST] [--dry-run] [--yes]")
    lines.append("Tick them on screen with: sudo aiov2_ctl --install --pick     In a window: aiov2_ctl --installer")
    lines.append("Put back what is missing: sudo aiov2_ctl --repair      Remove: sudo aiov2_ctl --uninstall [--only LIST]")
    return "\n".join(lines)


def features_report(state, meta, facts, how=None, unfinished=False, policy=None, show_hidden=False):
    """The features as data, for a program that shows them (the ops app's Settings). Each says whether the
    installer has it down as installed, what is missing from it, what adding it would bring with it and what
    removing it would take with it. `root` is how a program gets root for a change: 'sudo', 'pkexec' or None.
    `unfinished` is what is left of an update: '' or False (nothing), 'program' (a newer version is in the
    checkout but was never put in place) or 'installer' (it is in place but its installer has not run); True,
    from an older caller, means 'installer'. The report carries it as `pending`, and as `unfinished` (true or
    false) for an app older than `pending`. `policy` is parse_apt_policy() of the features' packages: each row
    then counts its missing and upgradable packages (None for both when it is not known)."""
    pending = unfinished if unfinished in ("program", "installer") else ("installer" if unfinished else "")
    recorded = recorded_features(meta, state)
    rows = []
    for f in sorted(FEATURES, key=lambda f: TIER_ORDER.index(feature_tier(f))):
        key = f["key"]
        if f.get("hidden") and not show_hidden and key not in recorded and feature_installed(key, state) == "no":
            continue
        found = facts.get(f["hardware"]) if f["hardware"] else None
        installation = feature_installed(key, state)
        prerequisites_missing = [feature_row(parent)["title"] for parent in resolve_features([key])
                                 if parent != key and not feature_runtime_ready(parent, state)]
        rows.append({
            "key": key,
            "title": f["title"],
            "summary": f["summary"],
            "required": bool(f["required"]),
            "tier": feature_tier(f),
            # Asked for, and something of it is here: the same test the table uses. A feature whose package this
            # system does not have, or an app with no checkout to run from, is wanted and not installed, and
            # `missing` says what it lacks.
            "installed": key in recorded and feature_installed(key, state) != "no",
            "wanted": key in recorded,
            "installation": installation,
            "usable": key in recorded and feature_runtime_ready(key, state) and not prerequisites_missing,
            "prerequisites_missing": prerequisites_missing if key in recorded else [],
            "missing": feature_missing(key, state) if key in recorded else [],
            "adds": [k for k in resolve_features([key]) if k != key and k not in recorded],
            "removes": [k for k in uninstall_selection([key]) if k != key and k in recorded],
            "hardware": HARDWARE_TITLES[f["hardware"]] if f["hardware"] else "",
            "hardware_found": found if isinstance(found, bool) else None,
            "packages_missing": len(feature_packages(key, policy)["missing"]) if policy is not None else None,
            "packages_upgradable": len(feature_packages(key, policy)["upgradable"]) if policy is not None else None,
        })
    return {"version": 2, "root": how, "unfinished": bool(pending), "pending": pending, "features": rows}


def features_command(args=()):
    args = list(args or ())
    if args[:1] == ["bootstrap-git"]:
        return bootstrap_git(args[1:])
    if args[:1] == ["preview"]:
        if len(args) != 3 or args[1] not in ("add", "update") or args[2] not in feature_keys():
            print("Usage: aiov2_ctl --features preview add|update FEATURE")
            return 2
        what, key = args[1:]
        if what == "add":
            state = install_state()
            report = plan_package_preview(install_plan([key], hardware_facts(), state), state)
        else:
            policy = read_policy(list(feature_row(key)["apt"]))
            if policy is None:
                print(NOT_AVAILABLE)
                return 1
            report = update_package_preview(feature_update_plan(key, policy))
        print(json.dumps(report))
        return int(bool(report["errors"]))
    if args and args[0] in ("packages", "update", "refresh"):
        return packages_command(args)
    show_hidden = "--all" in args or "--hidden" in args
    args = [a for a in args if a not in ("--all", "--hidden")]
    if args == ["--json"]:
        how = elevation(_run_text(["sudo", "-n", "true"], timeout=10)[0] == 0, shutil.which("pkexec"))
        print(json.dumps(features_report(install_state(), load_install_meta(), hardware_facts(), how,
                                         pending_update(), read_policy(all_feature_packages()), show_hidden=show_hidden), indent=1))
        return 0
    if args:
        print("Usage: aiov2_ctl --features [--json] [--all]\n" + PACKAGES_USAGE)
        return 2
    print(format_features(install_state(), hardware_facts(), show_hidden=show_hidden))
    return 0


# ---- packages and system updates ---------------------------------------------------------------------------------
# What each feature's packages are at, updating one feature's packages, and the system's own updates. Nothing here
# runs by itself: no timer, no service. Reading only looks at the package lists already on this machine; the one
# thing that contacts the package servers is apt itself, when asked to refresh, update or install. No rail is ever
# touched, and every apt call goes through apt_quiet_env and the options that never stop to ask.

APT_LISTS_DIR = "/var/lib/apt/lists"
REBOOT_REQUIRED_PATH = "/var/run/reboot-required"
# Never removed by --uninstall --packages, whatever is uninstalled: the controller, the app and the system itself
# run on these. The packages of every feature that stays installed are kept as well.
PROTECTED_PACKAGES = ("python3", "python3-pyqt6", "python3-pyqt6.sip", "python3-minimal", "git", "apt", "dpkg",
                      "sudo", "systemd", "policykit-1", "pkexec", "network-manager", "bash", "coreutils")
PACKAGES_USAGE = (
    "Usage: aiov2_ctl --features packages [FEATURE] [--json]\n"
    "       sudo aiov2_ctl --features update FEATURE [--yes]\n"
    "       sudo aiov2_ctl --features refresh [--yes]"
)
SYSTEM_UPDATES_USAGE = (
    "Usage: aiov2_ctl --system-updates [--json]\n"
    "       sudo aiov2_ctl --system-updates apply [--full] [--on-battery] [--yes]"
)
NOT_AVAILABLE = "Package information is not available on this system (no apt-cache, or the package lists cannot be read)."
REFRESH_NOTE = "This is the one step that contacts the package servers."
_RESTART_NAME = re.compile(r"^(linux-image|linux-firmware|raspberrypi-kernel|raspberrypi-bootloader|raspi-firmware|"
                           r"rpi-eeprom|u-boot|grub|firmware-|clockworkpi-|akrex-kernel)|(-kernel|-firmware|-bootloader)$")


def parse_apt_policy(text):
    """{package: {'installed': version or None, 'candidate': version or None}} from 'apt-cache policy P1 P2 ...'.
    A package apt has never heard of is simply not in it."""
    out = {}
    current = None
    for line in (text or "").splitlines():
        m = re.match(r"^(\S+):\s*$", line)
        if m:
            current = m.group(1)
            out[current] = {"installed": None, "candidate": None}
            continue
        m = re.match(r"^\s+(Installed|Candidate):\s*(\S+)", line)
        if m and current:
            value = None if m.group(2) == "(none)" else m.group(2)
            out[current][m.group(1).lower()] = value
    return out


def package_state(pkg, policy):
    """'ok', 'upgradable', 'missing' (not installed, can be), 'unavailable' (not installed, nowhere to get it)."""
    info = policy.get(pkg) or {"installed": None, "candidate": None}
    if info["installed"]:
        return "upgradable" if info["candidate"] and info["candidate"] != info["installed"] else "ok"
    return "missing" if info["candidate"] else "unavailable"


def feature_packages(key, policy):
    """One feature's packages as data: each with its versions and state, and which are missing or upgradable."""
    f = feature_row(key)
    rows = []
    for pkg in f["apt"]:
        info = policy.get(pkg) or {"installed": None, "candidate": None}
        rows.append({"name": pkg, "installed": info["installed"], "candidate": info["candidate"],
                     "state": package_state(pkg, policy)})
    return {"key": key, "title": f["title"], "packages": rows,
            "missing": [r["name"] for r in rows if r["state"] == "missing"],
            "upgradable": [r["name"] for r in rows if r["state"] == "upgradable"],
            "unavailable": [r["name"] for r in rows if r["state"] == "unavailable"]}


def lists_info(listdir=os.listdir, getmtime=os.path.getmtime, now=None, path=APT_LISTS_DIR):
    """{'present': bool, 'age': seconds since the package lists were last fetched, or None}."""
    now = time.time() if now is None else now
    try:
        names = [n for n in listdir(path) if n.endswith("_Packages") or "_Packages." in n]
        newest = max((getmtime(os.path.join(path, n)) for n in names), default=None)
    except OSError:
        return {"present": False, "age": None}
    if newest is None:
        return {"present": False, "age": None}
    return {"present": True, "age": max(0, int(now - newest))}


def age_text(seconds):
    if seconds is None:
        return "never fetched"
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = seconds // size
            return f"{n} {word}{'' if n == 1 else 's'} old"
    return "just fetched"


def lists_text(lists):
    if not lists["present"]:
        return "The package lists have never been fetched. Refresh them with: sudo aiov2_ctl --features refresh"
    text = f"Package lists: {age_text(lists['age'])}, so what is shown is as of then."
    if lists["age"] >= 7 * 86400:
        text += " Refresh them with: sudo aiov2_ctl --features refresh (this contacts the package servers)."
    return text


def read_policy(packages, run=_run_text):
    """What apt-cache knows of the packages, or None when there is no apt-cache or it fails. Reads only the lists
    on this machine: no network."""
    if not packages:
        return {}
    rc, out, _ = run(["apt-cache", "policy", *packages], timeout=120)
    if rc != 0 and not out:
        return None
    return parse_apt_policy(out)


def packages_report(policy, lists, keys=None):
    """--features packages as data. `policy` None means not available."""
    keys = feature_keys() if keys is None else keys
    if policy is None:
        return {"version": 1, "available": False, "error": NOT_AVAILABLE, "lists": lists, "features": []}
    return {"version": 1, "available": True, "error": "", "lists": lists,
            "features": [feature_packages(k, policy) for k in keys]}


def format_packages(report):
    if not report["available"]:
        return report["error"]
    lines = []
    for f in report["features"]:
        if not f["packages"]:
            lines.append(f"{f['title']} ({f['key']}): no packages of its own")
            continue
        notes = []
        if f["upgradable"]:
            notes.append(f"{len(f['upgradable'])} upgradable")
        if f["missing"]:
            notes.append(f"{len(f['missing'])} missing")
        lines.append(f"{f['title']} ({f['key']})" + (": " + ", ".join(notes) if notes else ""))
        for p in f["packages"]:
            where = {"ok": "up to date", "upgradable": f"{p['candidate']} available", "missing": "not installed",
                     "unavailable": "not in this system's package sources"}[p["state"]]
            lines.append(f"    {p['name']:<28} {p['installed'] or '-':<26} {where}")
    lines.append("")
    lines.append(lists_text(report["lists"]))
    return "\n".join(lines)


def feature_update_plan(key, policy):
    """{'upgrade': [...], 'install': [...], 'unavailable': [...]} for one feature's packages."""
    f = feature_packages(key, policy)
    return {"upgrade": f["upgradable"], "install": f["missing"], "unavailable": f["unavailable"]}


def feature_simulation(argv, run=_run_text):
    """Resolve the exact install command against the local lists, without taking a lock or writing caches."""
    cmd = ["env", "LC_ALL=C", argv[0], "-s", "-o", "Dir::Cache::pkgcache=",
           "-o", "Dir::Cache::srcpkgcache=", *argv[1:]]
    code, out, err = run(cmd, timeout=90)
    if code:
        raise InstallError((err or out or "apt simulation failed").strip())
    changes = parse_sim_upgrade(out)
    count = sum(len(rows) for rows in changes.values())
    if count != sum(line.startswith(("Inst ", "Remv ", "Purg ")) for line in out.splitlines()):
        raise InstallError("Unrecognised apt change in the simulation. Review apt's output in a terminal.")
    return changes


def transaction_rows(changes):
    return {(kind, row["name"], row.get("from", ""), row["to"]) if isinstance(row, dict)
            else (kind, row, "", "") for kind, rows in changes.items() for row in rows}


def install_readiness(destinations, run=_run_text):
    errors, notes = [], []
    for cmd, hint in ((["dpkg", "--audit"], "Review dpkg --audit. To finish an interrupted configuration, run sudo dpkg --configure -a."),
                      (["apt-get", "-s", "check"], "Check dependencies with apt-get -s --fix-broken install.")):
        rc, out, err = run(cmd, timeout=60)
        if rc or (cmd[0] == "dpkg" and out.strip()):
            errors.append((err.strip() or out.strip() or "Package manager check failed.") + "\n" + hint)
    battery = charger_on_battery()
    try:
        if any(name.isdecimal() for name in os.listdir("/var/lib/dpkg/updates")):
            errors.append("dpkg has unfinished updates. Review dpkg --audit and run sudo dpkg --configure -a.")
    except OSError as exc:
        if not isinstance(exc, PermissionError):
            errors.append(str(exc))
    if battery:
        errors.append("Running on battery. Connect external power before installing.")
    elif battery is None:
        notes.append("External power state is unavailable.")
    for directory in dict.fromkeys(destinations):
        path = directory
        while not os.path.exists(path) and path != "/":
            path = os.path.dirname(path)
        try:
            if not os.path.isdir(path) or os.statvfs(path).f_flag & os.ST_RDONLY:
                errors.append(f"{directory}: destination is not a writable filesystem.")
            elif os.geteuid() == 0 and not os.access(path, os.W_OK | os.X_OK):
                errors.append(f"{directory}: destination is not writable.")
            elif shutil.disk_usage(path).free < 128 * 1024**2:
                errors.append(f"{directory}: less than 128 MiB of working space remains.")
        except OSError as exc:
            errors.append(f"{directory}: {exc}")
    return errors, notes


def package_space(transactions, run):
    """Budget the full unpacked size plus archives, counting shared dependencies only once."""
    versions = sorted({name + "=" + new for t in transactions
                       for kind, name, old, new in transaction_rows(t["changes"]) if kind != "remove"})
    if not versions:
        return [], []
    code, out, err = run(["apt-cache", "show", *versions], timeout=90)
    sizes = {}
    for record in out.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in record.splitlines() if ": " in line and not line.startswith(" "))
        if not {"Package", "Version", "Architecture", "Size", "Installed-Size"} <= fields.keys():
            continue
        if not fields["Size"].isdigit() or not fields["Installed-Size"].isdigit():
            continue
        size = int(fields["Size"]), int(fields["Installed-Size"]) * 1024
        key = fields["Package"] + "=" + fields["Version"]
        sizes[key] = size
        sizes[fields["Package"] + ":" + fields["Architecture"] + "=" + fields["Version"]] = size
    if code or any(v not in sizes for v in versions):
        return ["Could not establish the archive and unpacked sizes from the package lists. Refresh and retry."], []
    archive = sum(sizes[v][0] for v in versions)
    unpacked = sum(sizes[v][1] for v in versions)
    errors = []
    try:
        archive_dir = "/var/cache/apt/archives"
        shared = os.stat(archive_dir).st_dev == os.stat("/usr").st_dev
        for path, needed in ((archive_dir, archive + (unpacked if shared else 0)), ("/usr", unpacked)):
            if shutil.disk_usage(path).free < needed + 128 * 1024**2:
                errors.append(f"{path}: insufficient space for this transaction and the 128 MiB working reserve.")
    except OSError as exc:
        errors.append(str(exc))
    return errors, [f"Package space budget: {archive // 1024} KiB of archives and {unpacked // 1024} KiB unpacked."]


def package_preview(commands, unavailable=(), destinations=(), run=_run_text):
    """The approval identifies requested commands, exact versions, dependencies and unavailable packages."""
    errors, notes = install_readiness(("/var/lib/dpkg", "/var/cache/apt/archives", *destinations), run)
    transactions = []
    risky = False
    for argv in commands:
        try:
            changes = feature_simulation(argv, run)
        except InstallError as exc:
            errors.append(str(exc))
            continue
        transactions.append({"argv": argv, "changes": changes})
        notes.append("Requested: " + " ".join(argv))
        for kind, name, old, new in sorted(transaction_rows(changes)):
            risky |= kind == "remove" or name.split(":")[0] in PROTECTED_PACKAGES or needs_restart(name.split(":")[0])
            notes.append(f"{kind.capitalize()} {name}" + (f" {old} →" if old else "") + (f" {new}" if new else ""))
    space_errors, budget = package_space(transactions, run)
    errors.extend(space_errors)
    notes.extend(budget)
    unavailable = sorted(unavailable)
    if unavailable:
        notes.append("Unavailable in local package lists: " + ", ".join(unavailable))
    if not transactions and not errors:
        notes.append("No package changes.")
    if risky:
        notes.append("This transaction removes packages or changes a protected package. Review before approving.")
    digest = hashlib.sha256(json.dumps([transactions, unavailable], sort_keys=True).encode()).hexdigest()
    return {"version": 1, "token": digest, "transactions": transactions, "unavailable": unavailable, "risk": risky, "errors": errors, "notes": notes}


def plan_package_preview(plan, state):
    commands, unavailable = [], set()
    installed, absent = state.get("installed", ()), state.get("unavailable", ())
    blocked, prerequisite_notes = set(), []
    for step in plan:
        if step.get("blocks") or step.get("skips"):
            blocked.add(step["id"])
            prerequisite_notes.append(step["detail"])
        if blocked.intersection(step.get("requires", ())):
            blocked.add(step["id"])
            continue
        if step["kind"] == "apt":
            missing = [p for p in step["packages"] if p not in installed]
            unavailable.update(p for p in missing if p in absent)
            wanted = [p for p in missing if p not in absent]
            if wanted:
                commands.append(apt_install_argv(wanted))
    dirs = ["/usr/local/bin", "/usr/local/share", "/etc/systemd/system", "/etc/sudoers.d",
            os.path.dirname(COMPLETION_PATH)]
    kinds = {step["kind"] for step in plan}
    if "udev" in kinds:
        dirs.append(os.path.dirname(COMPANION_UDEV_PATH))
    if "desktop-entry" in kinds:
        dirs.append(os.path.dirname(SYSTEM_DESKTOP_PATH))
    if state.get("home"):
        dirs += [os.path.join(state["home"], ".config"), os.path.join(state["home"], ".local/share")]
    preview = package_preview(commands, unavailable, dirs)
    preview["notes"].extend(prerequisite_notes)
    if (commands or unavailable) and state.get("no_package_lists"):
        preview["errors"].append("Package lists are missing. Run sudo aiov2_ctl --features refresh and preview again.")
    return preview


def approve_preview(report, token, interactive, ask, say):
    for line in report["notes"] + report["errors"]:
        say(line)
    if report["errors"]:
        return False
    if token and token != report["token"]:
        say("The package transaction changed. Preview and approve it again.")
        return False
    if report["risk"] and not token:
        if not interactive or not _confirm(ask, "Approve the listed protected changes or removals? [y/N]: "):
            say("Approval required for this exact plan: --approve-plan=" + report["token"])
            return False
    return True


def recheck_transaction(argv, expected, run=_run_text):
    current = feature_simulation(argv, run)
    # Earlier approved steps may already have satisfied dependencies.
    if not transaction_rows(current) <= transaction_rows(expected):
        raise InstallError("Package resolution changed since the preview. Review a new preview before continuing.")


def apt_upgrade_only_argv(packages):
    """Upgrade packages that are installed and nothing else, without ever stopping to ask."""
    argv = apt_install_argv(packages)
    return [argv[0], argv[1], "--only-upgrade", *argv[2:]]


def apt_remove_argv(packages):
    """Remove packages, keeping their settings files (not purge) and nothing else with them (not autoremove)."""
    return ["apt-get", "remove", "-y", "-o", "Dpkg::Options::=--force-confdef",
            "-o", "Dpkg::Options::=--force-confold", *packages]


def apt_upgrade_argv(full=False):
    return ["apt-get", "full-upgrade" if full else "upgrade", "-y", "-o", "Dpkg::Options::=--force-confdef",
            "-o", "Dpkg::Options::=--force-confold"]


def _apt_call(argv, call=None):
    call = subprocess.call if call is None else call
    try:
        return call(argv, env=apt_quiet_env(), stdin=subprocess.DEVNULL)
    except OSError as exc:
        print(f"Could not run {argv[0]}: {exc}")
        return 127


def packages_to_remove(selected, kept, installed):
    """Which packages --uninstall --packages removes: those the removed features list, that are installed, that no
    feature staying installed lists and that are not protected."""
    keep = set(PROTECTED_PACKAGES)
    for key in kept:
        if key not in selected:
            keep.update(feature_row(key)["apt"])
    gone = []
    for key in selected:
        for pkg in feature_row(key)["apt"]:
            if pkg in installed and pkg not in keep and pkg not in gone:
                gone.append(pkg)
    return gone


def _confirm(ask, question):
    try:
        answer = ask(question)
    except EOFError:
        answer = ""
    return answer.strip().lower() in ("y", "yes")


def bootstrap_git(args):
    """Optional git dependency of install.sh. The feature-install approval applies to a different plan."""
    if os.geteuid() != 0:
        print("The git bootstrap requires root.")
        return 1
    try:
        flags = parse_install_args(args)
        if flags["dry_run"]:
            report = package_preview([apt_install_argv(["git"])])
            print("\n".join(report["notes"] + report["errors"]))
            return int(bool(report["errors"]))
        lock = acquire_privileged_lock()
    except (InstallError, AlreadyRunning) as exc:
        print(str(exc))
        return 1
    try:
        argv = apt_install_argv(["git"])
        errors, _ = install_readiness(("/usr", "/var/cache/apt/archives"))
        if errors:
            print("\n".join(errors))
            return 1
        if _apt_call(["apt-get", "-o", "APT::Update::Error-Mode=any", "update"]):
            print("Package list refresh failed; git availability is unknown.")
            return 1
        report = package_preview([argv])
        if not approve_preview(report, flags.get("approve_plan"), sys.stdin.isatty(), input, print):
            return 1
        if not report["risk"] and not flags["yes"] and not _confirm(input, "Install git? [y/N]: "):
            return 1
        try:
            recheck_transaction(argv, report["transactions"][0]["changes"])
        except InstallError as exc:
            print(exc)
            return 1
        return _apt_call(argv)
    finally:
        release_lock(lock)


def update_package_preview(plan, run=_run_text):
    commands = []
    if plan["upgrade"]:
        commands.append(apt_upgrade_only_argv(plan["upgrade"]))
    if plan["install"]:
        commands.append(apt_install_argv(plan["install"]))
    return package_preview(commands, plan["unavailable"], run=run)


def packages_command(args, run=_run_text, lists=None, euid=None, ask=input, isatty=None, call=None, say=print):
    """aiov2_ctl --features packages | update | refresh."""
    args = list(args)
    word, rest = args[0], args[1:]
    yes = any(a in ("--yes", "-y") for a in rest)
    want_json = "--json" in rest
    token = None
    if word == "update":
        for arg in list(rest):
            if re.fullmatch(r"--approve-plan=[0-9a-f]{64}", arg) and token is None:
                token = arg[15:]
                rest.remove(arg)
    names = [a for a in rest if not a.startswith("-")]
    unknown = [a for a in rest if a.startswith("-") and a not in ("--yes", "-y", "--json")]
    if unknown or (word == "packages" and (yes or len(names) > 1)) or \
            (word == "update" and (want_json or len(names) != 1)) or (word == "refresh" and (want_json or names)):
        say(PACKAGES_USAGE)
        return 2
    for key in names:
        if key not in feature_keys():
            say(f"Unknown feature '{key}'. Valid features: {_valid_feature_hint()}")
            return 2
    lists = lists_info() if lists is None else lists
    if word == "packages":
        keys = names or None
        pkgs = []
        for k in (keys or feature_keys()):
            pkgs += [p for p in feature_row(k)["apt"] if p not in pkgs]
        report = packages_report(read_policy(pkgs, run), lists, keys)
        say(json.dumps(report, indent=1) if want_json else format_packages(report))
        return 0
    euid = os.geteuid() if euid is None else euid
    if euid != 0:
        say(f"This needs root. Run: sudo aiov2_ctl --features {' '.join(args)}")
        return 1
    interactive = sys.stdin.isatty() if isatty is None else isatty
    if not yes and not interactive:
        say("Not a terminal, so there is nobody to ask. Run it again with --yes.")
        return 1
    # One lock across the privileged change, so a package change cannot overlap an install or another one. The
    # real apt runs take it; a test that passes its own `call` does not touch it.
    lock = None
    if call is None:
        try:
            lock = acquire_privileged_lock()
        except AlreadyRunning as exc:
            say(str(exc))
            return 1
    try:
        if word == "refresh":
            say("Fetch fresh package lists with apt-get update. " + REFRESH_NOTE)
            if not yes and not _confirm(ask, "Go ahead? [y/N]: "):
                say("Nothing was changed.")
                return 0
            code = _apt_call(["apt-get", "update", "-o", "APT::Update::Error-Mode=any"], call)
            say("Package lists refreshed." if code == 0 else f"apt-get update did not finish (exit {code}).")
            return 0 if code == 0 else 1
        key = names[0]
        policy = read_policy(list(feature_row(key)["apt"]), run)
        if policy is None:
            say(NOT_AVAILABLE)
            return 1
        plan = feature_update_plan(key, policy)
        title = feature_row(key)["title"]
        if not plan["upgrade"] and not plan["install"]:
            say(f"{title}: nothing to update." + (f" Not in this system's package sources: "
                                                  f"{', '.join(plan['unavailable'])}." if plan["unavailable"] else ""))
            say(lists_text(lists))
            return 0
        if plan["upgrade"]:
            say(f"Upgrade: {', '.join(plan['upgrade'])}")
        if plan["install"]:
            say(f"Install: {', '.join(plan['install'])}")
        if plan["unavailable"]:
            say(f"Not in this system's package sources, left alone: {', '.join(plan['unavailable'])}")
        say(lists_text(lists))
        say("apt downloads what it needs from the package servers. No rail is switched.")
        report = update_package_preview(plan, run)
        if not approve_preview(report, token, interactive, ask, say):
            return 1
        if not yes and not _confirm(ask, "Go ahead? [y/N]: "):
            say("Nothing was changed.")
            return 0
        code = 0
        for transaction in report["transactions"]:
            try:
                recheck_transaction(transaction["argv"], transaction["changes"], run)
            except InstallError as exc:
                say(str(exc))
                return 1
            code = _apt_call(transaction["argv"], call)
            if code:
                break
        say(f"{title}: packages updated." if code == 0 else f"{title}: apt did not finish (exit {code}).")
        return 0 if code == 0 else 1
    finally:
        release_lock(lock)


def parse_sim_upgrade(text):
    """What a simulated 'apt-get -s upgrade' or 'full-upgrade' would do: {'upgrade': [{'name', 'from', 'to'}],
    'install': [{'name', 'to'}], 'remove': [name]}. 'Conf' lines repeat the 'Inst' ones and are left out."""
    out = {"upgrade": [], "install": [], "remove": []}
    for line in (text or "").splitlines():
        m = re.match(r"^Inst (\S+) (?:\[(\S+)\] )?\((\S+)", line)
        if m:
            if m.group(2):
                out["upgrade"].append({"name": m.group(1), "from": m.group(2), "to": m.group(3)})
            else:
                out["install"].append({"name": m.group(1), "to": m.group(3)})
            continue
        m = re.match(r"^Remv (\S+)", line)
        if m:
            out["remove"].append(m.group(1))
    return out


def needs_restart(name):
    """True for a kernel, firmware or bootloader package: it only takes effect after a restart."""
    return bool(_RESTART_NAME.search(name)) or name in KERNEL_PACKAGES


def system_updates_report(sim_upgrade, sim_full, lists, reboot_required=False, on_battery=None):
    """--system-updates as data. A simulation that could not run (None) means not available."""
    if sim_upgrade is None:
        return {"version": 1, "available": False, "error": NOT_AVAILABLE, "lists": lists, "count": 0,
                "packages": [], "restart": [], "full": None, "reboot_required": bool(reboot_required),
                "on_battery": on_battery}
    plain = parse_sim_upgrade(sim_upgrade)
    rows = [dict(p, restart=needs_restart(p["name"])) for p in plain["upgrade"]]
    full = None
    if sim_full is not None:
        more = parse_sim_upgrade(sim_full)
        names = {p["name"] for p in plain["upgrade"]}
        full = {"kept_back": [p["name"] for p in more["upgrade"] if p["name"] not in names],
                "install": [p["name"] for p in more["install"]], "remove": more["remove"]}
        full["restart"] = [n for n in full["kept_back"] + full["install"] if needs_restart(n)]
    return {"version": 1, "available": True, "error": "", "lists": lists, "count": len(rows), "packages": rows,
            "restart": [p["name"] for p in rows if p["restart"]], "full": full,
            "reboot_required": bool(reboot_required), "on_battery": on_battery}


def format_system_updates(rep):
    if not rep["available"]:
        return rep["error"]
    lines = []
    if rep["count"]:
        lines.append(f"{rep['count']} package{'' if rep['count'] == 1 else 's'} can be upgraded:")
        for p in rep["packages"]:
            lines.append(f"    {p['name']:<32} {p['from']} -> {p['to']}" + ("   needs a restart" if p["restart"] else ""))
    else:
        lines.append("No package upgrades waiting.")
    full = rep["full"]
    if full and (full["kept_back"] or full["install"] or full["remove"]):
        lines.append("")
        lines.append("A full upgrade (--full) would also:")
        if full["kept_back"]:
            lines.append("    upgrade what a plain upgrade holds back: " + ", ".join(full["kept_back"]))
        if full["install"]:
            lines.append("    newly install: " + ", ".join(full["install"]))
        if full["remove"]:
            lines.append("    REMOVE: " + ", ".join(full["remove"]))
        if full["restart"]:
            lines.append("    and then need a restart for: " + ", ".join(full["restart"]))
    if rep["restart"]:
        lines.append("")
        lines.append("Needs a restart afterwards (kernel, firmware or bootloader): " + ", ".join(rep["restart"]))
    if rep["reboot_required"]:
        lines.append("A restart is already needed for updates installed earlier.")
    lines.append("")
    lines.append(lists_text(rep["lists"]))
    if rep["count"] or (full and full["kept_back"]):
        lines.append("Install with: sudo aiov2_ctl --system-updates apply [--full]")
    return "\n".join(lines)


def _simulate(full, run=_run_text):
    rc, out, _ = run(["apt-get", "-s", "full-upgrade" if full else "upgrade"], timeout=180)
    return out if rc == 0 else None


def read_system_updates(run=_run_text, lists=None, exists=os.path.exists, on_battery=None):
    lists = lists_info() if lists is None else lists
    sim = _simulate(False, run)
    return system_updates_report(sim, _simulate(True, run) if sim is not None else None, lists,
                                 exists(REBOOT_REQUIRED_PATH), on_battery)


def charger_on_battery(ac_online=None):
    """True when running on battery, False on the charger, None when the charger cannot be read."""
    ac = Telemetry.ac_online() if ac_online is None else ac_online
    return None if ac is None else not ac


def system_updates_command(args, run=_run_text, lists=None, euid=None, ask=input, isatty=None, call=None,
                           exists=os.path.exists, battery=charger_on_battery, say=print):
    """aiov2_ctl --system-updates [--json] | apply [--full] [--on-battery] [--yes]."""
    args = list(args)
    if args in ([], ["--json"]):
        rep = read_system_updates(run, lists, exists, battery())
        say(json.dumps(rep, indent=1) if args else format_system_updates(rep))
        return 0
    if args[0] != "apply" or any(a not in ("--full", "--yes", "-y", "--on-battery") for a in args[1:]):
        say(SYSTEM_UPDATES_USAGE)
        return 2
    full = "--full" in args
    yes = "--yes" in args or "-y" in args
    euid = os.geteuid() if euid is None else euid
    if euid != 0:
        say("This needs root. Run: sudo aiov2_ctl --system-updates " + " ".join(args))
        return 1
    on_battery = battery()
    if on_battery and "--on-battery" not in args:
        say("Refused: this uConsole is on battery. A system upgrade that stops half way on a flat battery is worse "
            "than waiting. Plug in the charger, or run it again with --on-battery.")
        return 1
    interactive = sys.stdin.isatty() if isatty is None else isatty
    if not yes and not interactive:
        say("Not a terminal, so there is nobody to ask. Run it again with --yes.")
        return 1
    rep = read_system_updates(run, lists, exists, on_battery)
    if not rep["available"]:
        say(rep["error"])
        return 1
    say(format_system_updates(rep))
    if on_battery is None:
        say("\nThe charger could not be read, so it is not known whether this is on battery.")
    full_more = bool(rep["full"] and rep["full"]["kept_back"])
    if not rep["count"] and not (full and full_more):
        say("\nNothing to install.")
        say(restart_line(exists(REBOOT_REQUIRED_PATH), []))
        return 0
    say(f"\nThis runs apt-get {'full-upgrade' if full else 'upgrade'}, which downloads from the package servers.")
    if full and rep["full"] and rep["full"]["remove"]:
        say("It will REMOVE: " + ", ".join(rep["full"]["remove"]))
    if not yes and not _confirm(ask, "Install these updates? [y/N]: "):
        say("Nothing was changed.")
        return 0
    code = _apt_call(apt_upgrade_argv(full), call)
    say("")
    say("Updates installed." if code == 0 else f"apt did not finish (exit {code}). What it said is above.")
    flagged = rep["restart"] + (rep["full"]["restart"] if full and rep["full"] else [])
    say(restart_line(exists(REBOOT_REQUIRED_PATH), flagged if code == 0 else []))
    return 0 if code == 0 else 1


def restart_line(reboot_required, flagged):
    """The last line of an apply, which the app reads: it always starts 'Restart needed: yes' or ': no'."""
    if reboot_required or flagged:
        why = ", ".join(flagged) if flagged else "the system says so"
        return f"Restart needed: yes ({why})."
    return "Restart needed: no."



# ---- the picker: choosing features on a terminal ---------------------------------------------------------------
# FeaturePicker and picker_lines are pure. The two front ends (a full screen, and plain numbered lines for a
# terminal that cannot do one) only read keys and draw what picker_lines returns.

PICKER_KEYS_HELP = "Up/Down move   Space tick or untick   A everything   U the usual set   N only what is needed   Enter go on   Q quit"


class FeaturePicker:
    """Which features are ticked, and where the cursor is. Ticking one ticks what it needs; unticking one unticks
    whatever cannot work without it; a required feature stays ticked."""

    def __init__(self, ticked=None, state=None):
        self.keys = by_tier(installable_keys(state))
        self.ticked = set(resolve_features(default_features() if ticked is None else ticked))
        self.cursor = 0
        self.message = ""

    def selected(self):
        return [k for k in self.keys if k in self.ticked]

    def current(self):
        return self.keys[self.cursor]

    def move(self, delta):
        self.cursor = max(0, min(len(self.keys) - 1, self.cursor + delta))
        self.message = ""

    def toggle(self, key=None):
        key = self.current() if key is None else key
        row = feature_row(key)
        if key in self.ticked:
            if row["required"]:
                self.message = f"{row['title']} cannot be left out: everything else needs it."
                return
            gone = {key}
            changed = True
            while changed:
                changed = False
                for other in self.keys:
                    if other in self.ticked and other not in gone and gone & set(feature_row(other)["needs"]):
                        gone.add(other)
                        changed = True
            self.ticked -= gone
            also = [feature_row(k)["title"] for k in self.keys if k in gone and k != key]
            self.message = (f"Also left out, because it needs {row['title']}: {', '.join(also)}." if also else "")
        else:
            added = set(resolve_features([key])) - self.ticked
            self.ticked |= added
            also = [feature_row(k)["title"] for k in self.keys if k in added and k != key]
            self.message = (f"Also ticked, because {row['title']} needs it: {', '.join(also)}." if also else "")

    def choose(self, keys, message=""):
        self.ticked = set(resolve_features(keys))
        self.message = message

    def press(self, key):
        """One key press, by name. Returns 'accept', 'cancel' or None to carry on."""
        if key in ("up", "k"):
            self.move(-1)
        elif key in ("down", "j"):
            self.move(1)
        elif key == "home":
            self.move(-len(self.keys))
        elif key == "end":
            self.move(len(self.keys))
        elif key in ("space", "x"):
            self.toggle()
        elif key == "a":
            self.choose(self.keys, "Everything is ticked.")
        elif key == "u":
            self.choose(default_features(), "The usual set is ticked.")
        elif key == "n":
            self.choose([], "Only what everything else needs is ticked.")
        elif key == "enter":
            return "accept"
        elif key in ("q", "escape"):
            return "cancel"
        return None


def picker_row_note(key, state, facts):
    """The few words at the end of a feature's row: whether it is installed and whether its hardware was found."""
    row = feature_row(key)
    words = {"yes": "installed", "partly": "partly installed", "no": ""}[feature_installed(key, state)]
    notes = [words] if words else []
    if row["hardware"] and facts.get(row["hardware"]) is False:
        notes.append(HARDWARE_TITLES[row["hardware"]] + " not found")
    return ", ".join(notes)


def picker_lines(picker, state, facts, numbered=False):
    """What the picker shows, as [(text, is_the_cursor_row)]: a heading, a row per feature, then what the feature
    under the cursor is and needs, and any message."""
    lines = [("Choose what to install", False), ("", False)]
    width = max(len(feature_row(k)["title"]) for k in picker.keys)
    current_tier = None
    for i, key in enumerate(picker.keys):
        row = feature_row(key)
        tier = feature_tier(row)
        if tier != current_tier:
            if current_tier is not None:
                lines.append(("", False))
            lines.append((TIER_HEADINGS[tier], False))
            current_tier = tier
        mark = "[x]" if key in picker.ticked else "[ ]"
        number = f"{i + 1:>2}. " if numbered else ""
        note = picker_row_note(key, state, facts)
        if row["required"]:
            note = ", ".join(n for n in ("always", note) if n)
        text = f" {number}{mark} {row['title']:<{width}}  {note}".rstrip()
        lines.append((text, i == picker.cursor and not numbered))
    lines.append(("", False))
    if not numbered:
        row = feature_row(picker.current())
        lines.append((row["summary"], False))
        needs = []
        if row["apt"]:
            needs.append("packages " + ", ".join(row["apt"]))
        if row["needs"]:
            needs.append(", ".join(feature_row(k)["title"] for k in row["needs"]))
        lines.append(("Needs: " + ("; ".join(needs) if needs else "nothing else"), False))
        if row["hardware"] and facts.get(row["hardware"]) is False:
            lines.append((HARDWARE_MISSING[row["hardware"]], False))
        lines.append(("", False))
    if any(k not in picker.ticked and feature_installed(k, state) != "no" for k in picker.keys):
        lines.append(("Unticking something that is already installed does not remove it. Remove it with: "
                      "sudo aiov2_ctl --uninstall --only LIST", False))
    if picker.message:
        lines.append((picker.message, False))
    return lines


def wrap_for_screen(lines, width):
    """picker_lines folded to a screen `width` wide, keeping which row is the cursor's."""
    import textwrap
    out = []
    for text, cursor in lines:
        # A feature's row that is too long carries on under its title, not under its tick box.
        hang = "     " if text.startswith((" [", "  ")) and "] " in text[:12] else ""
        parts = textwrap.wrap(text, max(20, width - 1), subsequent_indent=hang) or [""]
        out += [(part, cursor) for part in parts]
    return out


def pick_on_screen(picker, state, facts):
    """The full-screen picker. Returns the chosen keys, or None if the user quit. Raises if the terminal cannot
    do a full screen, so the caller can fall back to plain lines."""
    import curses

    names = {curses.KEY_UP: "up", curses.KEY_DOWN: "down", curses.KEY_HOME: "home", curses.KEY_END: "end",
             curses.KEY_ENTER: "enter", 10: "enter", 13: "enter", 27: "escape", ord(" "): "space"}

    def loop(screen):
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        while True:
            screen.erase()
            height, width = screen.getmaxyx()
            rows = wrap_for_screen(picker_lines(picker, state, facts), width)
            rows += [("", False)] + wrap_for_screen([(PICKER_KEYS_HELP, False)], width)
            for y, (text, cursor) in enumerate(rows[:height]):
                try:
                    screen.addstr(y, 0, text[:width - 1], curses.A_REVERSE if cursor else curses.A_NORMAL)
                except curses.error:
                    pass
            screen.refresh()
            code = screen.getch()
            name = names.get(code) or (chr(code).lower() if 32 < code < 127 else "")
            done = picker.press(name)
            if done:
                return picker.selected() if done == "accept" else None

    return curses.wrapper(loop)


def pick_by_lines(picker, state, facts, ask=input, say=print):
    """The picker for a terminal that cannot do a full screen: a numbered list and a typed answer."""
    while True:
        say("")
        for text, _ in picker_lines(picker, state, facts, numbered=True):
            say(text)
        try:
            answer = ask("\nA number to tick or untick it, a = everything, u = the usual set, n = only what is "
                         "needed, Enter = go on, q = quit: ").strip().lower()
        except EOFError:
            return None
        if answer == "":
            return picker.selected()
        if answer in ("q", "quit"):
            return None
        if answer in ("a", "u", "n"):
            picker.press(answer)
            continue
        picker.message = ""
        for word in answer.replace(",", " ").split():
            if word.isdigit() and 1 <= int(word) <= len(picker.keys):
                picker.toggle(picker.keys[int(word) - 1])
            elif word in picker.keys:
                picker.toggle(word)
            else:
                picker.message = f"'{word}' is not one of the numbers or names above."


def pick_features(picker, state, facts, ask=input, say=print, screen=pick_on_screen, environ=None):
    """Run whichever picker this terminal can show."""
    env = os.environ if environ is None else environ
    if env.get("TERM", "dumb") not in ("", "dumb"):
        try:
            return screen(picker, state, facts)
        except Exception:
            pass
    return pick_by_lines(picker, state, facts, ask, say)


# ---- carrying a plan out --------------------------------------------------------------------------------------
# Each action returns (status, words): 'done', 'already' (nothing needed changing), 'failed' or 'note'.

def source_checkout(this_file, installed_path, git_root, recorded):
    """The checkout to install from, or None to install the running file itself. The file being run always
    wins: its own git checkout if it is in one, else itself. Only the installed copy running itself falls back
    to the checkout an earlier install recorded. (A downloaded newer file used to be passed over for that older
    checkout, and the install reported success having put the old program back.)"""
    if git_root:
        return git_root
    if this_file == installed_path:
        return recorded
    return None


def install_source(staged=None):
    """(source file, icons folder or None, metadata) for this run: the git checkout this is run from when there
    is one, else just this file; the installed copy run by itself uses the checkout a previous install recorded.

    With `staged` the files come from that root-owned staged tree (an update installing only the reviewed
    commit) instead of the live checkout, while the metadata still records the real checkout, since that is
    where later update checks look."""
    if staged:
        _, _, meta = install_source()
        simg = os.path.join(staged, "img")
        return os.path.join(staged, "aiov2_ctl.py"), (simg if os.path.isdir(simg) else None), meta
    stored = load_install_meta() or {}
    recorded = stored.get("repo_path")
    repo = source_checkout(os.path.realpath(__file__), os.path.realpath(INSTALLED_PATH), get_git_root(),
                           recorded if recorded and os.path.isdir(recorded) else None)
    meta = dict(stored)
    if not repo and os.path.realpath(__file__) != os.path.realpath(INSTALLED_PATH):
        # Run from a loose file (a download, a copy): the old record no longer says where this came from.
        for key in ("repo_path", "branch"):
            meta.pop(key, None)
    if repo and os.path.isfile(os.path.join(repo, "aiov2_ctl.py")):
        repo = os.path.realpath(repo)
        meta["repo_path"] = repo
        try:
            meta["remote"] = subprocess.check_output(["git", "remote", "get-url", "origin"], cwd=repo,
                                                     text=True).strip()
        except Exception:
            # The same refusal as in get_git_root: read the address from the checkout's own file.
            try:
                with open(os.path.join(repo, ".git", "config")) as f:
                    url = origin_from_config(f.read())
            except OSError:
                url = None
            if url:
                meta["remote"] = url
        meta["branch"] = get_git_branch(repo) or "main"
        return os.path.join(repo, "aiov2_ctl.py"), os.path.join(repo, "img"), meta
    return os.path.realpath(__file__), None, meta


def _fsync_dir(path):
    """Flush the directory entry itself, so a rename into it survives an immediate power cut (the device can
    brown out mid-write). Best effort: some filesystems do not allow a directory fsync, so a failure here is
    swallowed. Read only beyond the fsync, and never fatal."""
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _atomic_write(path, data, mode=0o644, binary=False, strict_sync=False):
    """Write data to path atomically: a unique sibling temp in the same folder, flushed and fsynced, chmod'd,
    then renamed over the destination. A rename on one filesystem is atomic, so a reader (or an interruption)
    only ever sees the whole old file or the whole new one, never a half-written one. A failed temp is removed
    and the old file is left exactly as it was."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb" if binary else "w") as f:
            os.fchmod(f.fileno(), mode)
            if f.write(data) != len(data):
                raise OSError("incomplete staged file write")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        if strict_sync:
            fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        else:
            _fsync_dir(directory)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _backup_path(path):
    """Where the one kept previous copy of a file lives."""
    return os.fspath(path) + BACKUP_SUFFIX


def _keep_previous(path):
    """Keep one previous validated copy beside a file before it is replaced, so there is something to fall back
    on by hand (see restore_previous). Only one copy is kept: an older one is overwritten. A missing original,
    or a copy that cannot be written, is not fatal and the install goes on; nothing is ever restored here."""
    if not os.path.isfile(path):
        return False
    try:
        with open(path, "rb") as f:
            data = f.read()
        mode = os.stat(path).st_mode & 0o777
        _atomic_write(_backup_path(path), data, mode=mode, binary=True)
        return True
    except OSError:
        return False


def restore_previous(path):
    """Put the one kept previous copy of a file back in place, atomically. Only ever called when a person asks
    for it explicitly (never during an install or at boot). Returns True when a copy was restored, False when
    there is none to restore."""
    backup = _backup_path(path)
    if not os.path.isfile(backup):
        return False
    with open(backup, "rb") as f:
        data = f.read()
    is_config = path in (CONFIG_PATH, USER_CONFIG_PATH)
    if is_config:
        try:
            if not isinstance(json.loads(data), dict):
                return False
        except (ValueError, RecursionError):
            return False
    mode = os.stat(backup).st_mode & 0o777
    _atomic_write(path, data, mode=mode, binary=True, strict_sync=is_config)
    return True


RESTORE_TARGETS = {
    "controller": (lambda: INSTALLED_PATH, "the controller"),
    "config": (lambda: CONFIG_PATH, "the system config"),
}
RESTORE_USAGE = ("Usage: sudo aiov2_ctl --restore-previous controller|config\n"
                 "       Puts back the one previous copy kept beside the file before a save or install replaced\n"
                 "       it. This is only ever done when you ask for it.")


def restore_command(args, euid=None, say=print):
    """aiov2_ctl --restore-previous TARGET. Puts back the one kept previous copy, by hand. Returns the exit
    code: 0 restored, 1 nothing to restore or not allowed, 2 bad arguments."""
    args = list(args or [])
    if len(args) != 1 or args[0] not in RESTORE_TARGETS:
        say(RESTORE_USAGE)
        return 2
    path = RESTORE_TARGETS[args[0]][0]()
    label = RESTORE_TARGETS[args[0]][1]
    euid = os.geteuid() if euid is None else euid
    if euid != 0:
        say("Restoring needs sudo.\nRun: sudo aiov2_ctl --restore-previous " + args[0])
        return 1
    if not os.path.isfile(_backup_path(path)):
        say(f"There is no kept previous copy of {label} to restore.")
        return 1
    try:
        if not restore_previous(path):
            say(f"The previous copy of {label} is missing or damaged.")
            return 1
    except OSError as exc:
        say(f"{label} could not be restored: {exc}")
        return 1
    say(f"Put back the previous copy of {label}. Restart the app to use it.")
    return 0


def _write_system_file(path, text, mode=0o644):
    """Write a file root owns, in a folder root owns, atomically: a temp in the same folder, flushed and renamed
    into place, so an interruption leaves the old file whole rather than half written. True when it changed."""
    if _file_is(path, text):
        os.chmod(path, mode)
        return False
    _atomic_write(path, text, mode)
    return True


def apt_install_argv(packages):
    """The command that installs packages without ever stopping to ask. `-y` answers apt's own question, but
    not the package tool's when a package brings a settings file and one is already there (left by an earlier
    install, or edited): that one waits for a key, and a run with --yes, or one inside the installer window,
    waited for ever. The two options tell it to keep the file that is there and carry on."""
    return ["apt-get", "install", "-y", "-o", "Dpkg::Options::=--force-confdef",
            "-o", "Dpkg::Options::=--force-confold", *packages]


def apt_quiet_env(environ=None):
    """The environment for it: no package's own set-up questions either."""
    return dict(os.environ if environ is None else environ, DEBIAN_FRONTEND="noninteractive")


def _act_apt(step, ctx):
    missing = [p for p in step["packages"] if not package_installed(p)]
    if not missing:
        return "already", ""
    if not ctx.get("apt_updated"):
        ctx["apt_updated"] = True
        if subprocess.call(["apt-get", "-o", "APT::Update::Error-Mode=any", "update"]):
            ctx["apt_updated"] = False
            return "failed", "Package list refresh failed; package availability is unknown."
    absent = [p for p in missing if not package_available(p)]
    wanted = [p for p in missing if p not in absent]
    env = apt_quiet_env()
    failed = []
    if wanted and "approved_transactions" in ctx:
        allowed = next((t for t in ctx["approved_transactions"] if set(wanted) <= set(t["argv"][len(apt_install_argv([])):])), None)
        if allowed is None:
            return "failed", "Packages changed since preview; review again."
        try:
            recheck_transaction(apt_install_argv(wanted), allowed["changes"])
        except InstallError as exc:
            return "failed", str(exc)
    if wanted and subprocess.call(apt_install_argv(wanted), env=env, stdin=subprocess.DEVNULL) != 0:
        if "approved_transactions" in ctx:
            return "failed", "The approved apt command failed. Review a fresh preview before retrying."
        # One at a time, so one broken package does not keep the others out.
        for pkg in wanted:
            if not package_installed(pkg) and subprocess.call(apt_install_argv([pkg]), env=env,
                                                               stdin=subprocess.DEVNULL) != 0:
                failed.append(pkg)
    ctx.setdefault("added", set()).update(p for p in wanted if p not in failed)
    hard = [p for p in absent if p not in step.get("optional", ())]
    soft = [p for p in absent if p in step.get("optional", ())]
    words = []
    if failed:
        words.append(f"could not install {', '.join(failed)}. Try: sudo apt install {' '.join(failed)}")
    for pkg in hard:
        words.append(f"{pkg} is not in this system's package sources. {PACKAGE_HINTS.get(pkg, '')}".strip())
    for pkg in soft:
        if pkg in PACKAGE_HINTS:
            words.append(f"{pkg} not in the package sources. {PACKAGE_HINTS[pkg]}")
        else:
            words.append(f"{pkg} not in the package sources: the console installs it on first run, as you")
    if failed or any(p not in PACKAGE_HINTS for p in hard):
        return "failed", "; ".join(words)
    if hard:
        # A package known to come from outside this system's sources: nothing went wrong, it just is not here
        # yet. The feature is reported as not installed and the rest of the install is a success.
        return "skipped", "; ".join(words)
    return ("done" if wanted else "note"), "; ".join(words)


def _act_service_off(step, ctx):
    if step["package"] not in ctx.get("added", ()):
        return "already", ""
    if step["feature"] == "mesh" and load_config().get("mesh_on_boot"):
        return "note", "you have set the mesh to start at boot, so that was kept"
    subprocess.call(["systemctl", "disable", "--now", *step["disables"]],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return "note", f"not started and will not start at boot. Start it with: {step['start']}"


def _act_core_copy(step, ctx):
    src = ctx["source"][0]
    if os.path.realpath(src) == os.path.realpath(INSTALLED_PATH):
        ensure_sudo_path_link(INSTALLED_PATH)
        return "already", ""
    try:
        with open(src, "rb") as f:
            data = f.read()
    except OSError as exc:
        return "failed", f"the new program could not be read, so nothing was changed: {exc}"
    same = False
    try:
        with open(INSTALLED_PATH, "rb") as b:
            same = b.read() == data
    except OSError:
        pass
    if same:
        ensure_sudo_path_link(INSTALLED_PATH)
        return "already", ""
    # Stage the new program in the destination folder, check it landed whole, keep the working copy to fall
    # back to by hand, then rename over the installed program. The rename is atomic, so an interruption leaves
    # the old program whole and runnable, never half written.
    directory = os.path.dirname(INSTALLED_PATH) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=os.path.basename(INSTALLED_PATH) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        with open(tmp, "rb") as f:
            if f.read() != data:
                raise OSError("the staged copy does not match the program being installed")
        os.chmod(tmp, 0o755)
        # One previous validated copy of the controller, and of the system config, kept before the swap. Only
        # done on a real version change (not when the bytes are identical), and never restored on its own.
        _keep_previous(INSTALLED_PATH)
        if _read_config(CONFIG_PATH) is not None:
            _keep_previous(CONFIG_PATH)
        os.replace(tmp, INSTALLED_PATH)
        _fsync_dir(directory)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    ensure_sudo_path_link(INSTALLED_PATH)
    return "done", ""


def _act_core_completion(step, ctx):
    return ("done" if _write_system_file(COMPLETION_PATH, BASH_COMPLETION) else "already"), ""


def verify_unit(text, kind="service"):
    """(ok, reason). A light check that a systemd unit file is whole before it replaces the one in place, so a
    truncated, empty or malformed generated unit is caught rather than installed over a working one. Read only:
    it starts, reloads and enables nothing. `kind` is 'service', 'timer' or 'dropin'."""
    text = text or ""
    if not text.strip():
        return False, "the unit file is empty"
    if kind == "dropin":
        return (True, "") if "[" in text else (False, "the drop-in has no section")
    if "[Unit]" not in text:
        return False, "the unit has no [Unit] section"
    if kind == "timer":
        if "[Timer]" not in text:
            return False, "the timer has no [Timer] section"
    else:
        if "[Service]" not in text:
            return False, "the service has no [Service] section"
        if "ExecStart" not in text:
            return False, "the service has no ExecStart"
    return True, ""


def unit_is_enabled(name, is_enabled=None):
    """True when systemd reports the unit enabled. Read only: asks is-enabled, never is-active, so it does not
    start anything while checking."""
    if is_enabled is not None:
        return is_enabled(name)
    return GpioController._service_enabled(name)


def enable_unit(name, now=False, run=None, is_enabled=None):
    """Enable a systemd unit and check it really took. Returns (ok, detail). daemon-reload and enable both have
    their exit codes checked, and then the unit's own enablement state is read back, so a silently failed enable
    is not reported as success (#267). On failure the detail names the journal command to look at. Never starts
    a service to check: the readback is is-enabled, not is-active."""
    run = subprocess.call if run is None else run
    reload_rc = run(["systemctl", "daemon-reload"])
    enable_rc = run(["systemctl", "enable", "--now", name] if now else ["systemctl", "enable", name])
    if not unit_is_enabled(name, is_enabled) or reload_rc != 0 or enable_rc != 0:
        return False, (f"the unit was written but systemd did not enable it. "
                       f"Look at why with: journalctl -xeu {name}")
    return True, ""


def _act_core_rails_boot(step, ctx):
    ok, reason = verify_unit(RAILS_BOOT_SERVICE_UNIT, kind="service")
    if not ok:
        return "failed", f"the boot service was not written ({reason}); the one in place was left as it was"
    changed = _write_system_file(RAILS_BOOT_SERVICE_PATH, RAILS_BOOT_SERVICE_UNIT)
    ok, detail = enable_unit(RAILS_BOOT_SERVICE)
    if not ok:
        return "failed", detail
    return ("done" if changed else "already"), ""


def _act_core_sudoers(step, ctx):
    before = None
    try:
        with open(SUDOERS_PATH) as f:
            before = f.read()
    except OSError:
        pass
    # Exact, validated rules for the invoking user only (see build_sudoers).
    if setup_sudoers(listening=step.get("listening", True)) != 0:
        return "failed", "the rules were not written. Run 'sudo aiov2_ctl --setup-sudoers' from your own account"
    return ("already" if _file_is(SUDOERS_PATH, before) else "done"), ""


def _act_core_meta(step, ctx):
    meta = dict(ctx.get("meta") or ctx["source"][2])
    if ctx.get("features") is not None:
        meta["features"] = list(ctx["features"])
    # installed_by, the fingerprint the update check reads, is NOT written here: it marks the install as
    # finished, and the feature steps after this one have not run yet. On a full install it is written only
    # once everything succeeds (see _finalize_install_meta). On a targeted run (--only) the old record is kept
    # as it was. Here we only note that a full install is now in progress and has not finished.
    if ctx.get("full_install"):
        journal = dict(meta.get("journal") or {})
        journal.update({"revision": ctx.get("stamp"), "requested": list(ctx.get("requested") or []),
                        "completed": False})
        meta["journal"] = journal
    ctx["meta"] = meta
    text = json.dumps(meta, indent=2)
    return ("done" if _write_system_file(INSTALL_META_PATH, text) else "already"), ""


def _act_tray_assets(step, ctx):
    img = ctx["source"][1]
    if not img or not os.path.isdir(img):
        return "note", "no icons beside this file (it was not run from a git checkout), so the tray uses a stock icon"
    import filecmp
    there = os.path.join(ASSET_BASE, os.path.basename(os.path.normpath(img)))
    if os.path.isdir(there):
        cmp = filecmp.dircmp(img, there)
        if not cmp.left_only and not cmp.diff_files and not cmp.funny_files:
            return "already", ""
    subprocess.check_call(["mkdir", "-p", ASSET_BASE])
    subprocess.check_call(["cp", "-r", img, ASSET_BASE])
    return "done", ""


def _act_tray_desktop_entry(step, ctx):
    return ("done" if _write_system_file(SYSTEM_DESKTOP_PATH, SYSTEM_DESKTOP_ENTRY) else "already"), ""


def _act_tray_installer_entry(step, ctx):
    return ("done" if _write_system_file(INSTALLER_DESKTOP_PATH, INSTALLER_DESKTOP_ENTRY) else "already"), ""


def _act_flipper_udev(step, ctx):
    if _file_is(COMPANION_UDEV_PATH, COMPANION_UDEV_RULES):
        return "already", ""
    ensure_companion_udev_rules()
    return "done", "replug the device for the rule to apply"


def _act_sdr_recovery(step, ctx):
    units = (
        (SDR_RECOVERY_DROPIN_PATH, SDR_RECOVERY_DROPIN, "dropin"),
        (f"/etc/systemd/system/{SDR_WATCHDOG_SERVICE}", SDR_WATCHDOG_SERVICE_UNIT, "service"),
        (f"/etc/systemd/system/{SDR_WATCHDOG_TIMER}", SDR_WATCHDOG_TIMER_UNIT, "timer"),
    )
    # Check every unit is whole before writing any of them, so a bad one never half-replaces the set in place.
    for path, content, kind in units:
        ok, reason = verify_unit(content, kind=kind)
        if not ok:
            return "failed", f"the recovery unit {os.path.basename(path)} was not written ({reason})"
    changed = False
    for path, content, kind in units:
        changed = _write_system_file(path, content) or changed
    ok, detail = enable_unit(SDR_WATCHDOG_TIMER, now=True)
    if not ok:
        return "failed", detail
    return ("done" if changed else "already"), ""


def _act_old_folder(step, ctx, run=_run_text, closer=None, asking=None):
    """Clear away the folder the ops app used to be cloned into, under the same rule an uninstall uses: only
    when it holds nothing of the user's. An app running from it that asked for this install keeps its folder:
    it goes at the next install, once the app has been started again from its new place."""
    return _remove_ops_folder(step["path"], ctx, run, closer, keep_if_asked=True, asking=asking)


def _act_feature_switch_on(step, ctx, run, tab_name, *, private=False):
    user = ctx.get("user")
    if not user:
        return "failed", NO_USER_MESSAGE
    path = step["path"]
    if os.path.isfile(os.path.join(path, "enabled")):
        return "already", ""
    script = 'mkdir -p "$1"'
    if private:
        script += ' && chmod 700 "$1"'
    script += ' && : > "$1/enabled"'
    rc, _, err = run(as_user(user, ["sh", "-c", script, "sh", path]), cwd="/", timeout=30)
    if rc != 0:
        return "failed", (err.strip().splitlines() or ["the switch could not be written"])[-1]
    return "done", f"restart the ops app to see the {tab_name} tab"


def _act_wiki_on(step, ctx, run=_run_text):
    return _act_feature_switch_on(step, ctx, run, "Wiki")


def _act_ghost_on(step, ctx, run=_run_text):
    return _act_feature_switch_on(step, ctx, run, "Ghost hunt", private=True)


def _act_media_on(step, ctx, run=_run_text):
    return _act_feature_switch_on(step, ctx, run, "Media")


def _act_terminal_on(step, ctx, run=_run_text):
    return _act_feature_switch_on(step, ctx, run, "Terminal")


def _act_browser_on(step, ctx, run=_run_text):
    """The IGA switch file (folder 0700) and its start-menu entry, both as the user, never as root."""
    user = ctx.get("user")
    if not user:
        return "failed", NO_USER_MESSAGE
    source = step.get("source")
    if not source or not app_source(source):
        return "failed", "cannot locate the Ops app to install the IGA start-menu entry"
    had = os.path.isfile(os.path.join(step["path"], "enabled"))
    if not had:
        rc, _, err = run(as_user(user, ["sh", "-c", 'mkdir -p "$1" && chmod 700 "$1" && : > "$1/enabled"', "sh",
                                        step["path"]]), cwd="/", timeout=30)
        if rc != 0:
            return "failed", (err.strip().splitlines() or ["the switch could not be written"])[-1]
    rc, _, err = run(as_user(user, ["/usr/bin/python3", "-m", "ops_gui", "--install-iga-launcher"]),
                     cwd=source, timeout=120)
    if rc != 0:
        last = err.strip().splitlines()
        return "failed", "the tab is on, but the start-menu entry could not be written" + (
            f": {last[-1].strip()}" if last else "")
    return ("already" if had else "done"), "" if had else "restart the ops app to see the IGA tab"


def _act_wifi_active_sudoers(step, ctx):
    """The one-time scoped sudoers rule, written as root within the feature install (one password for the
    whole install). It never loosens the per-run gate the command enforces."""
    before = None
    try:
        with open(WIFI_ACTIVE_SUDOERS_PATH) as f:
            before = f.read()
    except OSError:
        pass
    if setup_wifi_active_sudoers() != 0:
        return "failed", "the scoped sudoers rule could not be written"
    return ("already" if _file_is(WIFI_ACTIVE_SUDOERS_PATH, before) else "done"), ""


def _act_wifi_active_on(step, ctx, run=_run_text):
    """The Wi-Fi+ switch file, folder 0700, written as the user, never as root (modelled on _act_ghost_on)."""
    return _act_feature_switch_on(step, ctx, run, "Wi-Fi+", private=True)


def _act_wiki_pictures(step, ctx, run=_run_text):
    user = ctx.get("user")
    if not user:
        return "failed", NO_USER_MESSAGE
    pictures = load_wiki_pictures(step["source"])
    if pictures and not wiki_pictures_missing(pictures, step["path"]):
        return "already", ""
    # The download runs as the user, never as root: the pictures go in the user's own folder.
    rc, out, err = run(as_user(user, ["/usr/bin/python3", os.path.realpath(__file__), "--wiki-pictures", "fetch",
                                      step["source"], step["path"], step["url"]]), cwd="/", timeout=1800)
    said = [line.strip() for line in (out + "\n" + err).splitlines() if line.strip()]
    if rc != 0:
        return "failed", "; ".join(said[-3:]) or "the pictures could not be downloaded"
    return "done", (said[0] if said else "")


def _shortcut_texts(home, launcher=None):
    texts = []
    selected = (OPS_SHORTCUTS[0 if launcher == "app" else 1],) if launcher else OPS_SHORTCUTS
    for _, name, _ in selected:
        try:
            fd = os.open(os.path.join(home, ".local", "share", "applications", name),
                         os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                texts.append(os.read(fd, 1 << 16))
            finally:
                os.close(fd)
        except OSError:
            texts.append(None)
    return texts


def _act_launchers(step, ctx, run=_run_text):
    user, home, path = ctx.get("user"), ctx.get("home"), step["path"]
    if not user or not home:
        return "failed", NO_USER_MESSAGE
    if not app_source(path):
        return "failed", "the ops app is not there, so no shortcuts were written"
    launcher = step.get("launcher")
    before = _shortcut_texts(home, launcher)
    python3 = "/usr/bin/python3"
    command = [python3, "-m", "ops_gui", "--install-launchers"]
    if launcher:
        command += ["--only", launcher]
    rc, _, err = run(as_user(user, command), cwd=path, timeout=120)
    if rc != 0:
        last = [l for l in err.strip().splitlines() if l.strip()]
        return "failed", "the shortcuts could not be written" + (f": {last[-1].strip()}" if last else "")
    return ("already" if None not in before and _shortcut_texts(home, launcher) == before else "done"), ""


PHONE_MODULES = {
    "link": "9cb38ca5b1ed0ad498d7587ab22f57665f7016d14413c54a6c86854b13a0b2d1",
    "charge": "5fa753394160c0a8acacc6078f1bc404802841b4dbe3368b9ab7c704aebde70f",
}
PHONE_DIR = "/usr/local/share/aiov2_ctl/phone"


def _act_phone_services(step, ctx, run=_run_text):
    """Install verified standalone scripts. Never run Python from a writable checkout as a root service."""
    import hashlib
    import json
    settings = os.path.join(ctx["home"], ".config", "ops_gui", "settings.json")
    arg = json.dumps(settings.replace("%", "%%").replace("$", "$$"), ensure_ascii=False)
    files = {}
    for name, digest in PHONE_MODULES.items():
        module = "phone_" + name + ".py"
        with open(os.path.join(step["path"], "ops_agent", module), encoding="utf-8") as stream:
            text = stream.read()
        if hashlib.sha256(text.encode()).hexdigest() != digest:
            return "failed", f"{module} does not match this controller. Update the checkout and controller together."
        script = os.path.join(PHONE_DIR, module)
        files[script] = text
        files[f"/etc/systemd/system/aiov2-phone-{name}.service"] = (
            f"[Unit]\nDescription=Ops iPhone {name} service\nAfter=NetworkManager.service bluetooth.service\n"
            "[Service]\nType=simple\nWorkingDirectory=/\n"
            f"ExecStart=/usr/bin/python3 -I {script} --service {arg}\n"
            "Restart=on-failure\nRestartSec=15\nNoNewPrivileges=yes\n"
            "[Install]\nWantedBy=multi-user.target\n")
    changed = False
    for path, content in files.items():
        changed |= _write_system_file(path, content)
    if changed:
        rc, out, err = run(["systemctl", "daemon-reload"], cwd="/", timeout=60)
        if rc:
            return "failed", (err or out).strip()
    return ("done" if changed else "already"), "Enable each desired aiov2-phone service separately."


def _act_autostart(step, ctx, run=_run_text):
    user = ctx.get("user")
    if not user:
        return "failed", NO_USER_MESSAGE
    rc, out, err = run(as_user(user, ["/usr/bin/python3", INSTALLED_PATH, "--autostart"]), cwd="/", timeout=60)
    if rc != 0:
        return "failed", (err or out).strip() or "the autostart entry could not be written"
    return ("already" if "already" in out.lower() else "done"), ""


def _act_note(step, ctx):
    if step.get("skips"):
        return "skipped", step["detail"]
    return ("failed" if step.get("blocks") else "note"), step["detail"]


INSTALL_ACTIONS = {
    "core.copy": _act_core_copy,
    "core.completion": _act_core_completion,
    "core.rails-boot": _act_core_rails_boot,
    "core.sudoers": _act_core_sudoers,
    "core.meta": _act_core_meta,
    "tray.assets": _act_tray_assets,
    "tray.desktop-entry": _act_tray_desktop_entry,
    "tray.installer-entry": _act_tray_installer_entry,
    "flipper.udev": _act_flipper_udev,
    "sdr.recovery": _act_sdr_recovery,
    "autostart.entry": _act_autostart,
}
INSTALL_ACTIONS_BY_KIND = {
    "apt": _act_apt,
    "service-off": _act_service_off,
    "old-folder": _act_old_folder,
    "launchers": _act_launchers,
    "phone-services": _act_phone_services,
    "wiki-on": _act_wiki_on,
    "ghost-on": _act_ghost_on,
    "browser-on": _act_browser_on,
    "media-on": _act_media_on,
    "terminal-on": _act_terminal_on,
    "wifi-active-on": _act_wifi_active_on,
    "wifi-active-sudoers": _act_wifi_active_sudoers,
    "wiki-pictures": _act_wiki_pictures,
    "note": _act_note,
}


def step_action(step):
    return INSTALL_ACTIONS.get(step["id"]) or INSTALL_ACTIONS_BY_KIND.get(step["kind"])


def run_install(plan, ctx, say=print, action_for=step_action):
    """Run independent work after a failure, but never execute a step whose prerequisites did not finish."""
    outcomes, finished = [], {}
    pending = [(step, "pending", "") for step in plan]
    if ctx.get("full_install"):
        ctx["meta"] = _finalize_install_meta(ctx, pending, completed=False)
    for index, step in enumerate(plan):
        if step["kind"] != "note":
            say(f"• {step['detail']}")
        unmet = [key for key in step.get("requires", ()) if finished.get(key, (None, True))[0]
                 not in ("done", "already", "note")]
        if unmet:
            hard = any(finished.get(key, (None, True))[1] for key in unmet)
            step = dict(step, blocked_by=tuple(unmet), blocked_failure=hard)
            status, words = "blocked", "prerequisites did not finish: " + ", ".join(
                f"{key} ({finished.get(key, ('missing', True))[0]})" for key in unmet)
        else:
            try:
                action = action_for(step)
                if action is None:
                    status, words = "failed", f"this version does not know how to do '{step['id']}'"
                else:
                    status, words = action(step, ctx)
            except Exception as exc:
                status, words = "failed", f"{type(exc).__name__}: {exc}"
            hard = status == "failed"
        if status in ("failed", "blocked"):
            say(f"  {status}: {words}")
        elif status == "skipped":
            say(f"  not installed: {words}")
        finished[step["id"]] = (status, hard)
        outcomes.append((step, status, words))
        if ctx.get("full_install"):
            ctx["meta"] = _finalize_install_meta(ctx, outcomes + pending[index + 1:], completed=False)
    return outcomes


def feature_results(selected, outcomes):
    """[(feature, 'installed' | 'already there' | 'not installed' | 'failed', words)] in the selection's order.
    'blocked' means a failed prerequisite prevented setup; expected unavailable packages remain non-fatal
    'not installed' results even when they block dependent steps."""
    rows = []
    for key in selected:
        mine = [(s, st, w) for s, st, w in outcomes if key == s["feature"] or key in s.get("shared_with", ())]
        failed = [w for _, st, w in mine if st == "failed"]
        blocked = [(s, w) for s, st, w in mine if st == "blocked" and not s.get("housekeeping")]
        skipped = [w for _, st, w in mine if st == "skipped"]
        notes = [w for s, st, w in mine if st in ("note", "already", "done") and w and s["kind"] != "note"]
        notes += [f"cleanup deferred: {w}" for s, st, w in mine if st == "blocked" and s.get("housekeeping")]
        if failed:
            rows.append((key, "failed", "; ".join(failed)))
        elif any(s.get("blocked_failure", True) for s, _ in blocked):
            rows.append((key, "blocked", "; ".join(w for _, w in blocked)))
        elif skipped or blocked:
            rows.append((key, "not installed", "; ".join(skipped + [w for _, w in blocked])))
        elif any(st == "done" for _, st, _ in mine):
            rows.append((key, "installed", "; ".join(notes)))
        else:
            rows.append((key, "already there", "; ".join(notes)))
    return rows


def format_results(rows):
    lines = ["", "Result", "------"]
    for key, status, words in rows:
        if status in ("failed", "blocked", "not installed"):
            lines.append(f"  {key:<10} {status}: {words}")
        else:
            lines.append(f"  {key:<10} {status}" + (f" ({words})" if words else ""))
    return "\n".join(lines)


# ---- the install record (#261 journal, #266 result record) ---------------------------------------------------
# install.json keeps a journal: the revision going in, the features this run was asked for, each step's
# outcome (checkpointed after every step), and whether the whole install finished. installed_by is
# written only once a full install finishes with nothing failed, so an interrupted or part-failed install is
# correctly seen as still needing to be run. install-result.json records how the last privileged run ended,
# so the app reports it from fact rather than from the words the installer printed.

def build_install_journal(revision, requested, outcomes, completed):
    """The journal written into install.json. `outcomes` is run_install's [(step, status, words)]."""
    steps = [dict({"id": s["id"], "feature": s.get("feature"), "status": st},
                  **({"blocked_by": list(s.get("blocked_by", ()))} if st == "blocked" else {}))
             for s, st, w in outcomes if s["kind"] != "note" or st in ("failed", "blocked")]
    return {"revision": revision, "requested": list(requested), "steps": steps, "completed": bool(completed)}


def unfinished_steps(meta):
    """The ids of install steps that did not finish, from the journal in install.json. [] when the record says
    the install completed, or when there is no journal (an older record)."""
    journal = meta.get("journal") if isinstance(meta, dict) else None
    if not isinstance(journal, dict) or journal.get("completed"):
        return []
    steps = journal.get("steps")
    if not isinstance(steps, list):
        return []
    return [s.get("id") for s in steps if isinstance(s, dict)
            and s.get("status") in ("failed", "blocked", "pending") and s.get("id")]


def build_install_result(phase, changed, failed, left, restart, features, started, finished):
    """The versioned record of how a privileged install/update/uninstall run ended (#266). outcome is 'ok'
    (everything asked for went in), 'partial' (nothing failed, but something could not be installed here) or
    'failed' (something failed)."""
    outcome = "failed" if failed else ("partial" if left else "ok")
    return {"version": INSTALL_RESULT_VERSION, "phase": phase, "outcome": outcome,
            "changed": list(changed), "failed": list(failed), "left": list(left),
            "restart": bool(restart), "features": list(features),
            "started": started, "finished": finished}


def write_install_result(record, path=None):
    """Write the result record atomically. Never fatal: a record that cannot be written just means the app
    falls back to reading the terminal output, as it did before."""
    try:
        _atomic_write(path or INSTALL_RESULT_PATH, json.dumps(record, indent=2), 0o644)
        return True
    except OSError:
        return False


def load_install_result(path=None):
    """The last install result record, or None when there is none or it is not a record this version knows."""
    try:
        with open(path or INSTALL_RESULT_PATH) as f:
            data = json.load(f)
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("version") != INSTALL_RESULT_VERSION:
        return None
    return data


def _finalize_install_meta(ctx, outcomes, completed):
    """Checkpoint the full install journal, recording installed_by only on completion."""
    meta = dict(ctx.get("meta") or (ctx.get("source") or (None, None, {}))[2] or load_install_meta() or {})
    if ctx.get("features") is not None:
        meta["features"] = list(ctx["features"])
    meta["journal"] = build_install_journal(ctx.get("stamp"), ctx.get("requested") or [], outcomes, completed)
    if completed and ctx.get("stamp"):
        meta["installed_by"] = ctx["stamp"]
    _write_system_file(INSTALL_META_PATH, json.dumps(meta, indent=2))
    return meta


def install_command(args, facts=None, state=None, execute=run_install, ask=input, isatty=None, euid=None,
                    say=print, pick=pick_features, known=None):
    """aiov2_ctl --install. Returns the exit code: 0 done (a feature whose package this system does not have is
    said so and is not a failure), 1 something failed or was refused, 2 bad arguments."""
    try:
        opts = parse_install_args(args)
        selected = select_features(opts, facts, state)
    except InstallError as exc:
        say(str(exc))
        return 2
    euid = os.geteuid() if euid is None else euid
    if not opts["dry_run"] and euid != 0:
        say("Install requires sudo.")
        say("Run: sudo aiov2_ctl --install")
        say("To see what it would do without changing anything: aiov2_ctl --install --dry-run")
        return 1
    interactive = sys.stdin.isatty() if isatty is None else isatty
    if opts.get("pick") and not interactive:
        say("Not a terminal, so there is nowhere to show the list. Choose with --only LIST or --without LIST; "
            "see the features with: aiov2_ctl --features")
        return 1
    if not opts["dry_run"] and not opts["yes"] and not interactive:
        say("Not a terminal, so there is nobody to ask. Run it again with --yes to install, or --dry-run to "
            "see the plan.")
        return 1

    facts = hardware_facts() if facts is None else facts
    state = install_state(euid=euid) if state is None else state
    meta = (load_install_meta() or {}) if known is None else {"features": known}
    if opts["only"] is None and not opts["all"] and not opts["without"] and not opts.get("repair"):
        selected, left = plain_selection(meta, state)
        if left:
            say("Keeping to what is installed. Not installed, and left that way: "
                + ", ".join(feature_row(k)["title"] for k in left)
                + ".\nAdd them with --only LIST, --pick or --all.\n")
    if opts.get("repair"):
        selected = repair_selection(state, meta)
        if not selected:
            say("Nothing of this tool's is installed, so there is nothing to repair. Install with: "
                "sudo aiov2_ctl --install")
            return 0
        say(format_repair(selected, state, meta))
    if opts.get("pick"):
        # Starts from what the other flags chose (the usual set when there are none).
        selected = pick(FeaturePicker(selected, state), state, facts)
        if selected is None:
            say("Nothing was chosen and nothing was changed.")
            return 0
    plan = install_plan(selected, facts, state)
    say(format_plan(plan, selected))
    preview = None
    if execute is run_install:
        preview = plan_package_preview(plan, state)
        if opts["dry_run"]:
            for line in preview["notes"] + preview["errors"]:
                say(line)
            say("Approval token: --approve-plan=" + preview["token"])
        elif not approve_preview(preview, opts.get("approve_plan"), interactive, ask, say):
            return 1
    if opts["dry_run"]:
        say("\nDry run: nothing was changed.")
        if preview and preview["errors"]:
            return 1
        return 0
    if not opts["yes"]:
        try:
            answer = ask("\nContinue? [y/N]: ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            say("Nothing was changed.")
            return 0

    # What is recorded as installed afterwards: what was there before, and this selection.
    keep = set(recorded_features(meta, state)) | set(selected)
    # A full install (no --only, no --pick) installs the whole recorded set, so it is the run that records the
    # install as finished. A targeted run (--only, --pick, and the first --only core step of an update) leaves
    # installed_by and the journal as they were, so it cannot wrongly mark a part-done install as complete.
    full_install = opts["only"] is None and not opts.get("pick")
    ctx = {"user": state.get("user"), "home": state.get("home"), "source": None, "added": set(),
           "features": [k for k in feature_keys() if k in keep],
           "requested": list(selected), "full_install": full_install}
    staged = None
    if execute is run_install:
        staged = opts.get("source")
        if staged:
            # A staged tree is only ever used by an update installing exactly the reviewed commit. It must be
            # one only root can change, with the controller in it, or we refuse before anything is installed.
            if not is_trusted_dir(staged) or not os.path.isfile(os.path.join(staged, "aiov2_ctl.py")):
                say("The staged copy to install from is missing or not root-owned, so nothing was installed.")
                return 1

    # One lock across the privileged change. When this install is a step of an update, the supervisor already
    # holds it and marked the environment, so this shares it rather than deadlocking behind the supervisor.
    lock = None
    if execute is run_install:
        try:
            lock = acquire_privileged_lock()
        except AlreadyRunning as exc:
            say(str(exc))
            return 1
    try:
        say("")
        if execute is run_install:
            if preview["transactions"] or preview["unavailable"]:
                if _apt_call(["apt-get", "-o", "APT::Update::Error-Mode=any", "update"]):
                    say("Package list refresh failed. Availability is unknown. Check the sources and retry.")
                    return 1
            current = plan_package_preview(plan, install_state(euid=euid))
            if current["errors"] or current["token"] != preview["token"]:
                say("Readiness or package resolution changed after refresh. Review a new preview.")
                for line in current["errors"] + current["notes"]:
                    say(line)
                return 1
            ctx["apt_updated"] = True
            ctx["approved_transactions"] = preview["transactions"]
            ctx["source"] = install_source(staged)
            # Taken now, before this run copies a newer program over the installed one.
            ctx["stamp"] = file_stamp(os.path.realpath(__file__))
        started = time.time()
        try:
            outcomes = execute(plan, ctx, say)
        except OSError as exc:
            if execute is not run_install:
                raise
            say(f"Could not checkpoint install progress: {exc}. Review the install record and run repair.")
            return 1
        rows = feature_results(selected, outcomes)
        say(format_results(rows))
        failed = [key for key, status, _ in rows if status in ("failed", "blocked")]
        left = [key for key, status, _ in rows if status == "not installed"]
        if left:
            say(f"Not installed: {', '.join(left)}. The list above says why and what to do. Run the install again "
                f"afterwards.")
        if execute is run_install:
            # Record the outcome as fact. On a full install, finish the journal and write installed_by only when
            # nothing failed; on a targeted run leave the record as it was. Either way write the result record so
            # the app can report what happened without reading the printed text.
            restart = any(st == "done" and (s["id"] == "core.copy" or s.get("feature") in ("app", "console"))
                          for s, st, _ in outcomes)
            changed = [key for key in selected if any(st == "done" and
                       (step["feature"] == key or key in step.get("shared_with", ()))
                       for step, st, _ in outcomes)]
            if full_install:
                try:
                    _finalize_install_meta(ctx, outcomes, completed=not failed)
                except OSError as exc:
                    say(f"Could not record install completion: {exc}. Run repair.")
                    return 1
            phase = "update" if staged else "install"
            write_install_result(build_install_result(phase, changed, failed, left, restart,
                                                       ctx["features"], started, time.time()))
        say("\nInstall complete." if not failed else
            f"\nInstall finished, but not everything went in: {', '.join(failed)}. Run it again once that is sorted.")
        say("Open a new shell for bash completion to activate.")
        if opts["show_mesh_status"]:
            print_mesh_on_boot_status_hint("Meshtastic boot config status:")
        return 1 if failed else 0
    finally:
        release_lock(lock)


# ---- repair: put back whatever is missing from what is installed -------------------------------------------------

MARKER_WORDS = {
    "exe": "the program itself",
    "completion": "bash completion",
    "rails-unit": "the rail boot service",
    "desktop-entry": "the tray's start-menu entry",
    "app-files": "the ops app's own files, which come with this tool's checkout",
    "gui-shortcut": "the uConsole Ops shortcut",
    "console-shortcut": "the uConsole Ops Console shortcut",
    "wiki-on": "the Wiki tab's switch",
    "ghost-on": "the Ghost hunt tab's switch",
    "browser-on": "the IGA tab's switch",
    "browser-launcher": "the IGA start-menu entry",
    "media-on": "the Media tab's switch",
    "terminal-on": "the Terminal tab's switch",
    "wifi-active-on": "the Wi-Fi+ tab's switch",
    "wiki-pictures": "the wiki's pictures",
    "sdr-recovery": "the readsb recovery",
    "sudoers-listening": "the rules for listening without a password",
    "udev": "the Flipper rule",
    "autostart": "the tray's login entry",
}


def feature_missing(key, state):
    """What a feature should have and does not, in words. Empty when it looks complete."""
    f = feature_row(key)
    optional = OPTIONAL_PACKAGES.get(key, ())
    gone = [f"the package {p}" for p in f["apt"] if p not in optional and p not in state.get("installed", ())]
    gone += [MARKER_WORDS[m] for m in FEATURE_MARKERS.get(key, ()) if m not in state.get("present", ())]
    return gone


def features_in_place(state):
    """The features that look installed, for a machine set up before installs were recorded. A package on its
    own proves nothing (git and iw are on most machines), so a feature counts only by something this tool wrote
    for it. The app and the console count by their own shortcut, since they share their files. The features that
    are only a package (GPS, mesh, aircraft) count when the package is here and this tool is too."""
    present = state.get("present", ())
    found = []
    for key in feature_keys():
        own = [m for m in FEATURE_MARKERS.get(key, ()) if m != "app-files"]
        if own and any(m in present for m in own):
            found.append(key)
    if found:
        for key in feature_keys():
            f = feature_row(key)
            if key not in FEATURE_MARKERS and f["apt"] and all(p in state.get("installed", ()) for p in f["apt"]):
                found.append(key)
    return [k for k in feature_keys() if k in found]


def recorded_features(meta, state):
    """What has been installed: the list the installer keeps, or what is in place when there is no list yet."""
    listed = (meta or {}).get("features")
    if isinstance(listed, list):
        return [k for k in feature_keys() if k in listed]
    return features_in_place(state)


def plain_selection(meta, state):
    """What `--install` with no choice installs, and which usual features that leaves alone.

    With a record of what is installed it keeps to that, so an update never brings back something that was
    removed. With no record (a new machine, or one set up by a version from before installs were recorded) it
    is the usual set and whatever is already in place."""
    listed = (meta or {}).get("features")
    if isinstance(listed, list) and listed:
        chosen = set(resolve_features([k for k in feature_keys() if k in listed]))
        left = [k for k in default_features() if k not in chosen]
    else:
        chosen = set(resolve_features(default_features())) | set(resolve_features(features_in_place(state)))
        left = []
    return [k for k in feature_keys() if k in chosen], left


def file_stamp(path):
    """A fingerprint of a program file, or None when it cannot be read."""
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def update_state(meta, installed_stamp, source_stamp=None):
    """What is left of an update: '' (nothing), 'program' or 'installer'.

    'program': the checkout holds a different aiov2_ctl from the installed one. The new code was pulled, by
    `git pull` in the checkout or by anything else that is not --update, and never put in place. Everything
    that follows the copy has not happened either: the new installer has not run, and what it keeps up to date
    (the wiki's pictures, for one) is stale.
    'installer': the installed program is not the one whose installer last ran. An updater from an older
    version pulls the new program and then installs it with the old code, so the new version's own install
    steps have not happened yet.

    No record or no installed program means nothing is installed, not that an update is half done."""
    if not isinstance(meta, dict) or not installed_stamp:
        return ""
    if source_stamp and source_stamp != installed_stamp:
        return "program"
    journal = meta.get("journal")
    if isinstance(journal, dict) and journal.get("completed") is False:
        return "installer"
    return "installer" if meta.get("installed_by") != installed_stamp else ""


def update_unfinished(meta, installed_stamp, source_stamp=None):
    """True when an update has something left to do (see update_state)."""
    return bool(update_state(meta, installed_stamp, source_stamp))


def source_stamp(meta):
    """The fingerprint of aiov2_ctl in the checkout this was installed from, or None when there is none."""
    try:
        return file_stamp(os.path.join(os.path.realpath(meta["repo_path"]), "aiov2_ctl.py"))
    except (KeyError, TypeError):
        return None


def pending_update():
    """'' , 'program' or 'installer' for this computer, now."""
    meta = load_install_meta()
    return update_state(meta, file_stamp(INSTALLED_PATH), source_stamp(meta))


def update_is_unfinished():
    return bool(pending_update())


UNFINISHED_NOTICE = ("aiov2_ctl was updated, but the new version's installer has not run yet, so some of it is "
                     "not set up.\nFinish the update with: sudo aiov2_ctl --install")
PENDING_NOTICE = ("A newer aiov2_ctl is in the checkout than the one installed: it was pulled but not put in place."
                  "\nPut it in place with: aiov2_ctl --update")
# Commands a person runs to look at things, where the notice is worth a line.
NOTICE_ARGS = (None, "--status", "--help", "-h", "--doctor", "--features", "--check-update", "--channel")


def unfinished_notice_for(arg, rest, isatty, unfinished):
    """The notice, or '' when this command should stay quiet: not a terminal, a command a program reads, or
    nothing to say."""
    if not isatty or arg not in NOTICE_ARGS or "--json" in rest:
        return ""
    state = unfinished()
    if state == "program":
        return PENDING_NOTICE
    return UNFINISHED_NOTICE if state else ""


def update_install_steps(python3, installed, source=None):
    """The two installs an update is made of. The first is the installed (old) program copying the new one into
    place; the second is the new program running its own installer, which keeps to the features already
    installed. Both run the root-owned installed copy, never the checkout. With `source` both install only from
    that root-owned staged tree, never from the live checkout."""
    staged = ["--source", source] if source else []
    return [[python3, installed, "--install", "--only", "core", "--yes", *staged],
            [python3, installed, "--install", "--yes", "--show-mesh-status", *staged]]


def update_commands(python3, installed, two_steps, lead=("sudo",), commit=None):
    """What an update runs as root once the new code is pulled: one command, so root is asked for once. With
    two_steps it is --update-install, which runs both installs; without, it is the new program's installer
    alone (finishing an update an older updater left half done). `commit` pins the reviewed revision so the
    root half installs only from a tree exported from it."""
    pin = ["--commit", commit] if commit else []
    if two_steps:
        return [[*lead, python3, installed, "--update-install", *pin]]
    return [[*lead, *update_install_steps(python3, installed)[1]]]


def root_lead(isatty, sudo_without_password, pkexec_path):
    """How to start a command as root: sudo on a terminal (it can ask there); otherwise sudo when it needs no
    password, or the desktop's password box. None when there is no way from here."""
    if isatty:
        return ["sudo"]
    how = elevation(sudo_without_password(), pkexec_path)
    return {"sudo": ["sudo", "-n"], "pkexec": [pkexec_path]}.get(how)


# ---- one lock for every privileged change -----------------------------------------------------------------
# apt keeps its own lock, but nothing guards the controller swap, the install metadata or the git checkout, so
# a CLI, the installer window and the tray could each start a privileged change at the same time. They all
# queue behind one shared lock instead. Two locks, always taken in the same order so nothing can deadlock on
# them: the checkout lock first (held by the user side while it touches the git checkout), then the privileged
# lock (held by root while it changes the system). We never delete apt's locks and never kill another
# installer; on contention we say what is already running and leave it be.

PRIV_LOCK_ENV = "AIOV2_CTL_PRIV_LOCK"   # set for the nested installs a lock-holding supervisor spawns
_LOCK_BUSY_HINT = ("Another aiov2_ctl install or update is already running. Wait for it to finish, or see what "
                   "is happening with: aiov2_ctl --status")


class AlreadyRunning(Exception):
    """Raised when a privileged or checkout lock is held by another aiov2_ctl process."""


def privileged_lock_path():
    """The shared privileged lock, in a root-owned runtime folder so every user and root queue on the same
    file. Falls back to a temp file only when there is no runtime folder (a dev box)."""
    for base in ("/run", "/var/run"):
        if os.path.isdir(base):
            folder = os.path.join(base, "aiov2_ctl")
            try:
                os.makedirs(folder, mode=0o755, exist_ok=True)
                return os.path.join(folder, "privileged.lock")
            except OSError:
                pass
    return os.path.join(tempfile.gettempdir(), f"aiov2_ctl-privileged-{os.getuid()}.lock")


def checkout_lock_path(repo):
    """A per-checkout lock, taken while an update changes that git checkout."""
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", os.path.realpath(repo)).strip("_") or "checkout"
    return os.path.join(_lock_dir(), f"aiov2_ctl-checkout-{name}.lock")


def _take_flock(path, wait, busy_message):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                raise AlreadyRunning(busy_message)
            time.sleep(0.2)


def acquire_privileged_lock(wait=0.0, environ=None, path=None):
    """Take the one privileged lock, or raise AlreadyRunning. A supervisor that already holds it marks the
    environment it passes down (PRIV_LOCK_ENV), so a nested install returns a token that owns nothing and
    shares the lock rather than deadlocking behind its own parent. Returns an opaque token for release."""
    env = os.environ if environ is None else environ
    if env.get(PRIV_LOCK_ENV):
        return ("inherited", None)
    return ("held", _take_flock(path or privileged_lock_path(), wait, _LOCK_BUSY_HINT))


def acquire_checkout_lock(repo, wait=0.0, path=None):
    """Take the lock for one checkout, or raise AlreadyRunning. Returns a token for release."""
    busy = ("Another aiov2_ctl update is already working on this checkout. Wait for it to finish, or see what "
            "is happening with: aiov2_ctl --status")
    return ("held", _take_flock(path or checkout_lock_path(repo), wait, busy))


def release_lock(token):
    """Drop a lock taken by acquire_privileged_lock or acquire_checkout_lock. An inherited token owns nothing."""
    if token and token[0] == "held" and token[1] is not None:
        try:
            os.close(token[1])      # closing the descriptor drops the flock
        except OSError:
            pass


def mark_privileged_lock_held(held=True, environ=None):
    """Tell the nested installs a supervisor spawns that the privileged lock is already held, so they share it
    instead of queueing behind the supervisor that is waiting on them. Returns the previous value to restore."""
    env = os.environ if environ is None else environ
    previous = env.get(PRIV_LOCK_ENV)
    if held:
        env[PRIV_LOCK_ENV] = "1"
    else:
        env.pop(PRIV_LOCK_ENV, None)
    return previous


def restore_privileged_lock_mark(previous, environ=None):
    """Put PRIV_LOCK_ENV back to what it was before a supervisor marked it held."""
    env = os.environ if environ is None else environ
    if previous is None:
        env.pop(PRIV_LOCK_ENV, None)
    else:
        env[PRIV_LOCK_ENV] = previous


def _arg_value(args, flag):
    """The value after `flag` in a list of arguments, or '' when it is absent or has nothing after it."""
    args = list(args or ())
    for i, arg in enumerate(args):
        if arg == flag:
            return args[i + 1] if i + 1 < len(args) else ""
    return ""


# ---- install exactly the commit that was reviewed ----------------------------------------------------------
# The review verifies origin/<branch>, but a second network step (git pull) or a local edit could put a
# different tree in place than the one that was shown. So we pin the reviewed commit by its SHA, fast-forward
# the checkout to it with no second fetch (refusing, never resetting, when the checkout has gone its own way),
# and have root install only from a tree exported straight from that commit into a root-owned folder, checked
# against what the commit records before anything is installed.

_COMMIT_RE = re.compile(r"\A[0-9a-f]{40}\Z")


def resolve_verified_commit(repo, ref, require_signed, run=_run_text):
    """The exact commit `ref` points at (it must already be fetched; this does no network), verified-signed
    when that is required. Returns (sha, '') or ('', reason). Pinning by SHA stops a ref that moves between the
    review and the install from slipping a different commit in."""
    rc, out, _ = run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=repo, timeout=30)
    sha = (out or "").strip()
    if rc != 0 or not _COMMIT_RE.match(sha):
        return "", f"Could not work out which commit {ref} is."
    if require_signed and run(["git", "verify-commit", sha], cwd=repo, timeout=30)[0] != 0:
        return "", f"{ref} ({sha[:12]}) is not a validly signed commit, so it was not installed."
    return sha, ""


def git_committed_blob(repo, sha, path, run=_run_text):
    """The object id git records for `path` in commit `sha`, or '' when it is not in that commit. Read only, and
    staging runs it as root inside the user's checkout, so safe.directory keeps git from refusing the owner."""
    rc, out, _ = run(["git", "-c", "safe.directory=*", "rev-parse", "--verify", "--quiet", f"{sha}:{path}"],
                     cwd=repo, timeout=30)
    return (out or "").strip() if rc == 0 else ""


def git_blob_id(path):
    """git's own blob object id for a file (sha1 of 'blob <len>\\0' then the bytes), or '' when unreadable.
    Lets us check a staged file against what a commit records without trusting the staging folder to be a
    checkout."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return ""
    h = hashlib.sha1()
    h.update(b"blob %d\0" % len(data))
    h.update(data)
    return h.hexdigest()


def stage_commit(repo, sha, dest, archive=None, extract=None, run=_run_text):
    """Lay the tree of commit `sha` out in `dest` (an existing, root-owned folder) using `git archive`, so
    nothing from the live worktree (staged or unstaged edits, untracked files) can get in. Then check the
    controller in `dest` is byte-for-byte the blob the commit records. Returns '' on success or a reason to
    abort on, so the caller stops before anything is installed."""
    archive = archive or _git_archive
    extract = extract or _untar
    tar_path = os.path.join(dest, ".aiov2_ctl-stage.tar")
    try:
        if archive(repo, sha, tar_path) != 0:
            return f"Could not export commit {sha[:12]} from the checkout."
        if extract(tar_path, dest) != 0:
            return "Could not lay out the staged copy of the update."
    except OSError as exc:
        return f"Could not stage the update: {exc}"
    finally:
        try:
            os.unlink(tar_path)
        except OSError:
            pass
    want = git_committed_blob(repo, sha, "aiov2_ctl.py", run)
    got = git_blob_id(os.path.join(dest, "aiov2_ctl.py"))
    if not want or want != got:
        return "The staged controller does not match the reviewed commit, so nothing was installed."
    return ""


def _git_archive(repo, sha, tar_path):
    # Read only, and run as root inside the user's checkout, so safe.directory keeps git from refusing the owner.
    with open(tar_path, "wb") as fh:
        return subprocess.call(["git", "-c", "safe.directory=*", "archive", "--format=tar", sha], cwd=repo,
                               stdout=fh, stderr=subprocess.DEVNULL)


def _untar(tar_path, dest):
    return subprocess.call(["tar", "-xf", tar_path, "-C", dest], stderr=subprocess.DEVNULL)


def staging_base():
    """A root-owned folder to stage an update inside, or None. It must not be world-writable (so /tmp will not
    do), because the staged tree it holds is what a privileged install reads."""
    for base in ("/run", "/var/run"):
        if os.path.isdir(base):
            folder = os.path.join(base, "aiov2_ctl")
            try:
                os.makedirs(folder, mode=0o755, exist_ok=True)
                return folder
            except OSError:
                pass
    return None


def is_trusted_dir(path):
    """True when a directory and its parent can only be changed by root. The staged tree root installs from
    must pass this, so a user cannot point a privileged install at a tree they can still edit."""
    try:
        st = os.stat(path)
        parent = os.stat(os.path.dirname(os.path.realpath(path)))
    except OSError:
        return False
    unsafe = stat.S_IWGRP | stat.S_IWOTH
    return (stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & unsafe
            and parent.st_uid == 0 and not parent.st_mode & unsafe)


def update_install_command(run=subprocess.call, say=print, euid=None, trusted=None, args=(), repo=None,
                           stage=stage_commit):
    """--update-install: the root half of an update, both installs one after the other. Each is a fresh run of
    the installed program, so the second one is the new version."""
    if (os.geteuid() if euid is None else euid) != 0:
        say("This is the root half of an update. Run: aiov2_ctl --update")
        return 1
    if not (is_trusted_file(INSTALLED_PATH) if trusted is None else trusted):
        say(f"{INSTALLED_PATH} is not a root-owned program, so it was not run.")
        return 1
    commit = _arg_value(args, "--commit")
    if commit and not _COMMIT_RE.match(commit):
        say("The commit to install is not a valid revision, so nothing was installed.")
        return 1

    # One privileged lock held across both nested installs. The two install processes see it is already held
    # (through the environment) and share it, rather than each trying to take it and deadlocking behind us.
    try:
        lock = acquire_privileged_lock()
    except AlreadyRunning as exc:
        say(str(exc))
        return 1
    staged_dir = None
    previous_mark = mark_privileged_lock_held(True)
    try:
        source = None
        if commit:
            # Install only from a tree exported straight from the reviewed commit into a root-owned folder,
            # checked before anything is installed. Abort here, before any install step, on any failure.
            checkout = repo if repo is not None else (load_install_meta() or {}).get("repo_path")
            checkout = os.path.realpath(checkout) if checkout else None
            if not checkout or not os.path.isdir(checkout):
                say("The checkout the update came from could not be found, so nothing was installed.")
                return 1
            base = staging_base()
            if not base:
                say("There is no root-owned folder to stage the update in, so nothing was installed.")
                return 1
            staged_dir = tempfile.mkdtemp(prefix="stage-", dir=base)
            reason = stage(checkout, commit, staged_dir)
            if reason:
                say(reason)
                return 1
            if not is_trusted_dir(staged_dir):
                say("The staged copy is not in a root-owned folder, so nothing was installed.")
                return 1
            source = staged_dir

        python3 = shutil.which("python3") or "/usr/bin/python3"
        steps = update_install_steps(python3, INSTALLED_PATH, source)
        for i, cmd in enumerate(steps, 1):
            say(f"\nStep {i} of {len(steps)}: "
                + ("putting the new program in place" if i == 1 else "running the new version's installer") + "\n")
            sys.stdout.flush()
            if run(cmd) != 0:
                say("\nThe update stopped here. Finish it with: sudo aiov2_ctl --install")
                return 1
        return 0
    finally:
        restore_privileged_lock_mark(previous_mark)
        release_lock(lock)
        if staged_dir:
            shutil.rmtree(staged_dir, ignore_errors=True)


def finish_update(two_steps, run=subprocess.call, trusted=None, say=print, lead=None, commit=None):
    """Run the root half of an update. Returns an exit code. `commit` pins the reviewed revision so the root
    half installs only from a tree exported from it."""
    trusted = is_trusted_file(INSTALLED_PATH) if trusted is None else trusted
    if not trusted:
        # Not installed yet, so there is no root-owned copy to run: install from here, as before.
        rerun_with_sudo(["--install", "--yes", "--show-mesh-status"], allow_untrusted=True)
        return 0
    if lead is None:
        lead = root_lead(sys.stdin.isatty(), lambda: _run_text(["sudo", "-n", "true"], timeout=10)[0] == 0,
                         shutil.which("pkexec"))
    if lead is None:
        say("\nThere is no way to get root from here. Run this in a terminal: aiov2_ctl --update")
        return 1
    python3 = shutil.which("python3") or "/usr/bin/python3"
    sys.stdout.flush()
    for cmd in update_commands(python3, INSTALLED_PATH, two_steps, lead, commit):
        if run(cmd) != 0:
            say("\nThe update stopped here. Finish it with: sudo aiov2_ctl --install")
            return 1
    return 0


# ---- channels -------------------------------------------------------------------------------------------------
# A channel is a branch of the repository this was installed from. Stable is main; beta is the branch where
# changes are tried first. Switching checks out the other branch and then updates in the usual way, so it keeps
# to the installed features. Going back to stable installs an older version: what beta added is not removed.

CHANNELS = (("stable", "main"), ("beta", "beta"))
CHANNEL_USAGE = ("Usage: aiov2_ctl --channel                 show the channel and what is waiting\n"
                 "       aiov2_ctl --channel stable|beta [--yes]   switch, then update\n"
                 "       aiov2_ctl --channel --json")


def channel_of(branch):
    """'stable' or 'beta' for a branch, or None for a branch that is not a channel (someone's own work)."""
    for name, b in CHANNELS:
        if b == branch:
            return name
    return None


def channel_branch(name):
    return dict(CHANNELS).get(name)


def update_branch(meta, checkout_branch):
    """The branch an update follows: the one the checkout is on; failing that, the recorded one; else main."""
    if checkout_branch and checkout_branch != "HEAD":
        return checkout_branch
    return (meta or {}).get("branch") or "main"


RELEASE_REFS = "refs/aiov2-releases/origin"
_SEMVER_NUMBER = r"(0|[1-9][0-9]*)"
_RELEASE_PATTERNS = {
    "main": re.compile(r"v{0}\.{0}\.{0}".format(_SEMVER_NUMBER)),
    "beta": re.compile(r"v{0}\.{0}\.{0}-beta\.{0}".format(_SEMVER_NUMBER)),
}


def signed_updates_required():
    """A user preference can tighten but never disable the system policy."""
    return bool(load_system_config().get("require_signed_updates") or load_config().get("require_signed_updates"))


def fetch_update_target(repo, branch, timeout=30, run=_run_text):
    """Fetch origin's channel and release refs, returning the exact target commit."""
    channel = f"refs/remotes/origin/{branch}"
    rc, _, error = run(
        ["git", "fetch", "--quiet", "--no-tags", "--prune", "origin",
         f"+refs/heads/{branch}:{channel}", f"+refs/tags/v*:{RELEASE_REFS}/v*"],
        cwd=repo, timeout=timeout)
    if rc:
        raise RuntimeError(error or "Git fetch failed.")

    target = channel
    require_signed = signed_updates_required()
    pattern = _RELEASE_PATTERNS.get(branch)
    if pattern:
        rc, out, error = run(
            ["git", "for-each-ref", f"--merged={channel}", "--format=%(refname)", RELEASE_REFS + "/"],
            cwd=repo, timeout=5)
        if rc:
            raise RuntimeError(error or "Could not read release tags.")
        releases = []
        for ref in out.splitlines():
            # The whole tag name must match: vendor/v9.0.0 is not one of this project's releases.
            name = ref[len(RELEASE_REFS) + 1:] if ref.startswith(RELEASE_REFS + "/") else ""
            match = pattern.fullmatch(name)
            if match:
                releases.append((tuple(map(int, match.groups())), ref))
        if releases:
            target = max(releases)[1]
            if require_signed:
                # Verify the tag object itself and peel that same object, never a ref fetched again.
                rc, out, _ = run(["git", "rev-parse", "--verify", target + "^{tag}"], cwd=repo, timeout=5)
                tag = out.strip()
                if rc or not _COMMIT_RE.fullmatch(tag) or run(
                        ["git", "verify-tag", tag], cwd=repo, timeout=30)[0]:
                    raise RuntimeError("The selected release needs a valid signed annotated tag.")
                target = tag
        elif require_signed:
            raise RuntimeError("No signed release is available on this channel.")

    rc, out, error = run(["git", "rev-parse", "--verify", target + "^{commit}"], cwd=repo, timeout=5)
    if rc or not out.strip():
        raise RuntimeError(error or "Could not resolve the update target.")
    commit = out.strip()
    if require_signed:
        commit, reason = resolve_verified_commit(repo, commit, True, run)
        if reason:
            raise RuntimeError(reason)
    return commit


def remote_heads(text):
    """The branch names in the output of `git ls-remote --heads`."""
    heads = set()
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].startswith("refs/heads/"):
            heads.add(parts[1][len("refs/heads/"):])
    return heads


# The fields and records git writes for a readable changelog: unit separator between fields, record separator
# between commits, so multi-line bodies stay whole. First-parent history only, so a merged pull request shows as
# one line, not every commit inside it.
CHANGELOG_FORMAT = "%H%x1f%P%x1f%cI%x1f%s%x1f%b%x1e"
CHANGELOG_LOG = ["git", "log", "--first-parent", "--no-decorate", "--pretty=format:" + CHANGELOG_FORMAT]
_MERGE_PR = re.compile(r"^Merge pull request #\d+ from ")


def changelog_records(text):
    """The commits in the changelog output, newest first, each as {sha, parents, date, subject, body}."""
    records = []
    for chunk in (text or "").split("\x1e"):
        if not chunk.strip():
            continue
        parts = chunk.strip("\n").split("\x1f")
        if len(parts) < 4:
            continue
        records.append({"sha": parts[0].strip(), "parents": parts[1].split(), "date": parts[2].strip(),
                        "subject": parts[3].strip(), "body": (parts[4] if len(parts) > 4 else "").strip()})
    return records


def change_title(record):
    """The readable title of one change, or '' to skip it. A GitHub merge keeps the pull request title in its
    body, so for a 'Merge pull request #N from ...' commit that body is the title and the subject is skipped; a
    direct commit uses its subject."""
    subject = record.get("subject", "").strip()
    body_first = next((ln.strip() for ln in record.get("body", "").splitlines() if ln.strip()), "")
    is_merge = len(record.get("parents", [])) > 1
    if _MERGE_PR.match(subject):
        return body_first
    if is_merge:
        return body_first or subject
    return subject


def change_titles(records, limit=5):
    """Up to `limit` readable titles for the waiting changes, newest first, then 'and N more' when there are
    more. Merge boilerplate is left out, so when titles cannot be had this is shorter than the change count."""
    titles = [t for t in (change_title(r) for r in records) if t]
    shown = titles[:limit]
    if len(titles) > limit:
        shown.append(f"and {len(titles) - limit} more")
    return shown


def changelog_lines(records):
    """The waiting changes as '<short sha> <title>' lines for the channel report, merge boilerplate left out."""
    return [f"{r['sha'][:9]} {t}" for r in records if (t := change_title(r))]


def pretty_date(iso):
    """A git ISO date as a plain '28 Nov 2026', or '' when it cannot be read."""
    import datetime as _dt
    try:
        d = _dt.datetime.fromisoformat((iso or "").strip())
    except (ValueError, TypeError):
        return ""
    return f"{d.day} {d.strftime('%b %Y')}"


def update_summary_line(count, latest=""):
    """One calm line: how many changes are waiting and, when known, the date of the newest."""
    if count <= 0:
        return "Up to date."
    line = f"{count} update{'s' if count != 1 else ''} waiting."
    if latest:
        line += f" Newest {latest}."
    return line


def channel_report(branch, heads, incoming, how, error="", latest="", link=None):
    """The channels as data, for the ops app. `heads` is the branches the repository has, or None when it could
    not be reached; `incoming` is the waiting changes, one line each, or None when not known."""
    return {
        "version": 1,
        "channel": channel_of(branch),
        "branch": branch,
        "channels": [{"name": name, "branch": b, "available": heads is not None and b in heads,
                      "current": b == branch} for name, b in CHANNELS],
        "incoming": None if incoming is None else list(incoming),
        "latest": latest or "",
        "link": link,
        "root": how,
        "error": error,
    }


def format_channel(report):
    name = report["channel"]
    lines = [f"Channel: {name} (branch {report['branch']})" if name
             else f"Channel: none. This checkout is on its own branch, {report['branch']}."]
    if report["error"]:
        lines.append(report["error"])
    elif report["incoming"] is not None:
        n = len(report["incoming"])
        lines.append("Up to date." if n == 0 else f"{n} change{'s' if n != 1 else ''} waiting. "
                     "Install with: aiov2_ctl --update")
    for ch in report["channels"]:
        if ch["current"]:
            continue
        if ch["available"]:
            lines.append(f"Switch to {ch['name']} with: aiov2_ctl --channel {ch['name']}")
        elif not report["error"]:
            lines.append(f"This repository has no {ch['name']} channel.")
    return "\n".join(lines)


def switch_problem(name, current, heads, dirty):
    """Why a switch to a channel cannot go ahead, or ''."""
    target = channel_branch(name)
    if target is None:
        return f"Unknown channel: {name}. The channels are: " + ", ".join(n for n, _ in CHANNELS) + "."
    if target == current:
        return f"Already on the {name} channel. Update with: aiov2_ctl --update"
    if heads is None:
        return "The repository could not be reached, so nothing was changed."
    if target not in heads:
        return f"This repository has no {name} channel yet, so nothing was changed."
    if dirty:
        return ("The checkout this was installed from has changes of your own, so it was left as it is. "
                "Commit or stash them, then switch.")
    return ""


def switch_summary(name, incoming, leaving):
    """What a switch means, before it is confirmed."""
    lines = [f"Switching to the {name} channel."]
    if incoming:
        lines.append(f"It brings {len(incoming)} change{'s' if len(incoming) != 1 else ''}:")
        lines += ["  " + line for line in incoming[:15]]
        if len(incoming) > 15:
            lines.append(f"  and {len(incoming) - 15} more")
    if leaving:
        lines.append(f"It leaves {leaving} newer change{'s' if leaving != 1 else ''} behind: this installs an "
                     "older version. What the newer one set up is not removed.")
    if name == "beta":
        lines.append("Beta gets changes first, before they are well tested.")
    return "\n".join(lines)


def _update_source():
    """(repo, branch) to update from, or (None, None) after saying why not."""
    meta = load_install_meta()
    if not meta or "repo_path" not in meta:
        print("No install metadata found.")
        print("Reinstall from the original git checkout.")
        return None, None
    repo = os.path.realpath(meta["repo_path"])
    if not os.path.isdir(repo):
        print(f"Source repo not found: {repo}")
        print("Reinstall required.")
        return None, None
    return repo, update_branch(meta, get_git_branch(repo))


def origin_url(repo):
    """The address of the remote called origin in a checkout, or None."""
    try:
        with open(os.path.join(repo, ".git", "config")) as fh:
            return origin_from_config(fh.read())
    except OSError:
        return None


def repo_changes_link(repo, branch, run=_run_text):
    """A link to view the incoming changes on the web, or None when origin is not a GitHub remote."""
    web = web_url_from_origin(origin_url(repo))
    if not web:
        return None
    rc, out, _ = run(["git", "rev-parse", "HEAD"], cwd=repo, timeout=20)
    base = out.strip() if rc == 0 else ""
    return compare_link(web, base, branch)


def channel_look(repo, branch, run=_run_text):
    """(heads or None, incoming lines or None, newest date, web link, error) from the repository. Fetches;
    changes no file. The incoming lines are the readable changes, newest first, merge boilerplate left out."""
    rc, out, _ = run(["git", "ls-remote", "--heads", "origin"], cwd=repo, timeout=30)
    if rc != 0:
        return None, None, "", None, "The repository could not be reached just now."
    heads = remote_heads(out)
    if branch not in heads:
        return heads, None, "", None, ""
    try:
        target = fetch_update_target(repo, branch, timeout=120, run=run)
    except RuntimeError as exc:
        return heads, None, "", None, str(exc)
    rc, out, _ = run([*CHANGELOG_LOG, f"HEAD..{target}"], cwd=repo, timeout=60)
    if rc != 0:
        return heads, None, "", None, ""
    records = changelog_records(out)
    latest = pretty_date(records[0]["date"]) if records else ""
    return heads, changelog_lines(records), latest, repo_changes_link(repo, target, run), ""


def channel_command(args=()):
    args = list(args or ())
    yes = any(a in ("--yes", "-y") for a in args)
    rest = [a for a in args if a not in ("--yes", "-y")]
    if rest in ([], ["--json"]):
        if os.geteuid() == 0:
            print("Run this as yourself, not with sudo.")
            return 1
        repo, branch = _update_source()
        if not repo:
            return 1
        heads, incoming, latest, link, error = channel_look(repo, branch)
        how = None
        if rest:
            how = elevation(_run_text(["sudo", "-n", "true"], timeout=10)[0] == 0, shutil.which("pkexec"))
        report = channel_report(branch, heads, incoming, how, error, latest=latest, link=link)
        print(json.dumps(report, indent=1) if rest else format_channel(report))
        return 0
    if len(rest) != 1 or rest[0].startswith("-"):
        print(CHANNEL_USAGE)
        return 2
    return switch_channel(rest[0], confirmed=yes)


def switch_channel(name, confirmed=False):
    if os.geteuid() == 0:
        print("Do not switch channel with sudo.")
        print(f"Run: aiov2_ctl --channel {name}")
        return 1
    repo, current = _update_source()
    if not repo:
        return 1
    try:
        checkout_lock = acquire_checkout_lock(repo)
    except AlreadyRunning as exc:
        print(str(exc))
        return 1
    try:
        return _switch_channel_locked(repo, current, name, confirmed)
    finally:
        release_lock(checkout_lock)


def _switch_channel_locked(repo, current, name, confirmed):
    rc, out, _ = _run_text(["git", "ls-remote", "--heads", "origin"], cwd=repo, timeout=30)
    heads = remote_heads(out) if rc == 0 else None
    rc, out, _ = _run_text(["git", "status", "--porcelain", "--untracked-files=no"], cwd=repo, timeout=60)
    problem = switch_problem(name, current, heads, rc != 0 or bool(out.strip()))
    if problem:
        print(problem)
        return 1
    target = channel_branch(name)
    try:
        release = fetch_update_target(repo, target, timeout=60)
    except RuntimeError as exc:
        print(f"Could not resolve the channel: {exc}")
        return 1
    incoming = _run_text(["git", "log", "--oneline", "--no-decorate", f"HEAD..{release}"],
                         cwd=repo, timeout=60)[1].strip().splitlines()
    leaving = _run_text(["git", "rev-list", "--count", f"{release}..HEAD"], cwd=repo, timeout=60)[1].strip()
    print(switch_summary(name, incoming, int(leaving) if leaving.isdigit() else 0))

    # Pin the exact commit being switched to, by its SHA, and verify its signature when required. Everything
    # from here works on that SHA, never origin/<target> again.
    require_signed = signed_updates_required()
    commit, reason = resolve_verified_commit(repo, release, require_signed)
    if reason:
        print("\n" + (reason.replace("was not installed", "was not switched to")
                      if "was not installed" in reason else reason))
        return 1

    if not confirmed:
        if not sys.stdin.isatty():
            print("\nNot interactive. Re-run with --yes to switch and install as root.")
            return 1
        resp = input("\nThis will run that version's code as root to install it. Continue? [y/N]: ")
        if resp.strip().lower() not in ("y", "yes"):
            print("Left on the channel it was on.")
            return 0

    def back(why):
        # Refuse, never reset: put the branch back exactly as it was, keeping any work on it.
        run_cmd(["git", "checkout", "--quiet", current], cwd=repo)
        print(f"\n{why} Nothing was changed: still on {channel_of(current) or current}.")
        return 1

    local = _run_text(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{target}"], cwd=repo)[0] == 0
    move = False
    # Fully qualified refs: a tag that happens to be called main must not stand in for the branch.
    if local and _run_text(["git", "merge-base", "--is-ancestor", f"refs/heads/{target}", commit],
                           cwd=repo)[0] != 0:
        # The local branch is ahead of the release. If everything on it is already on the channel (for
        # example main moved on past the latest stable tag), nothing of the user's is lost by moving it back
        # to the release; only refuse when it carries commits of its own.
        if _run_text(["git", "merge-base", "--is-ancestor", f"refs/heads/{target}",
                      f"refs/remotes/origin/{target}"], cwd=repo)[0] != 0:
            print(f"Your copy of {target} has commits of its own. Nothing was changed.")
            return 1
        move = True
    if move:
        checkout = ["git", "checkout", "--quiet", "-B", target, commit]
    else:
        checkout = (["git", "checkout", "--quiet", target] if local
                    else ["git", "checkout", "--quiet", "-b", target, commit])
    if not run_cmd(checkout, cwd=repo):
        return back("The checkout could not change branch.")
    if (move or not local) and not run_cmd(["git", "branch", "--set-upstream-to", f"origin/{target}", target], cwd=repo):
        return back("The new branch could not track its channel.")
    # Fast-forward only, to the pinned commit; refuse (and go back) if the local branch has gone its own way.
    if local and not move and not run_cmd(["git", "merge", "--quiet", "--ff-only", commit], cwd=repo):
        return back(f"Your copy of {target} has gone its own way.")

    print("\nInstalling that version…\n")
    report_and_disable_mesh_autostart_if_default("Meshtastic boot config status:")
    before = file_stamp(INSTALLED_PATH)
    said = []
    code = finish_update(two_steps=True, say=said.append, commit=commit)
    if code != 0 and file_stamp(INSTALLED_PATH) == before:
        return back("The install did not start.")
    for line in said:
        print(line)
    if code == 0:
        print(f"\nNow on the {name} channel.")
    return code


# ---- the tray's offer to finish an update ---------------------------------------------------------------------
FINISH_ASKED_PATH = os.path.expanduser("~/.config/aiov2_ctl/finish_asked")
FINISH_PROMPT = ("aiov2_ctl was updated, and the new version has more to set up: the ops app, its console and "
                 "the installer's menu entries.\n\nFinish now opens the installer. It shows what it will do and "
                 "asks before it changes anything.")


def finish_prompt_due(unfinished, stamp, asked):
    """True when the tray should offer to finish the update: it is unfinished, and this version has not asked
    yet (Later is remembered, so the box does not come back at every login; the menu item stays)."""
    return bool(unfinished and stamp and (asked or "").strip() != stamp)


def repair_selection(state, meta=None):
    """The features to repair: every one that was installed, with what they need."""
    found = recorded_features(meta, state)
    return resolve_features(found) if found else []


def format_repair(selected, state, meta=None):
    lines = ["Repair goes over everything that is installed and puts back what is missing or out of date.", ""]
    for key in selected:
        gone = feature_missing(key, state)
        lines.append(f"  {key:<10} " + ("missing: " + ", ".join(gone) if gone else "looks complete"))
    unfinished = unfinished_steps(meta)
    if unfinished:
        lines.append("")
        lines.append("The last install did not finish these steps: " + ", ".join(unfinished) + ".")
        lines.append("Repair runs them again.")
    lines.append("")
    return "\n".join(lines)


# ---- uninstall ------------------------------------------------------------------------------------------------
# Removes what this tool wrote and nothing else. It never removes a package, never switches a rail, never stops
# a radio service, and never deletes your saved data. The old ops app folder goes only when it holds nothing of
# yours: no changed files, nothing unpushed, nothing stashed.

UNINSTALL_USAGE = (
    "Usage: sudo aiov2_ctl --uninstall [--only LIST] [--packages] [--purge-browser-profile] [--dry-run] [--yes]\n"
    "       With no LIST everything this tool installed is removed. LIST is feature keys separated by commas;\n"
    "       whatever cannot work without them is removed too. See them with: aiov2_ctl --features\n"
    "       --packages also removes their apt packages that nothing staying installed uses (never a protected one)"
)
SUDO_LINK_DIRS = ("/usr/bin", "/usr/sbin")


def parse_uninstall_args(args):
    opts = {"only": None, "dry_run": False, "yes": False, "packages": False}
    args = list(args or [])
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--packages":
            opts["packages"] = True
        elif arg == "--purge-browser-profile":
            opts["purge_browser_profile"] = True
        elif arg == "--only":
            if i + 1 >= len(args):
                raise InstallError("--only needs a list of features.\n" + UNINSTALL_USAGE)
            opts["only"] = (opts["only"] or []) + _key_list(args[i + 1])
            i += 1
        elif arg == "--dry-run":
            opts["dry_run"] = True
        elif arg in ("--yes", "-y"):
            opts["yes"] = True
        else:
            raise InstallError(f"Unknown option for --uninstall: {arg}\n" + UNINSTALL_USAGE)
        i += 1
    return opts


def uninstall_selection(only=None):
    """The features to remove, last installed first: everything, or the ones named with whatever needs them."""
    keys = feature_keys()
    if only is None:
        gone = set(keys)
    else:
        gone = set(only)
        changed = True
        while changed:
            changed = False
            for key in keys:
                if key not in gone and gone & set(feature_row(key)["needs"]):
                    gone.add(key)
                    changed = True
    return [k for k in reversed(keys) if k in gone]


def _unstep(feature_key, name, kind, detail, root, **extra):
    step = {"id": f"un.{feature_key}.{name}", "feature": feature_key, "kind": kind, "detail": detail, "root": root}
    step.update(extra)
    return step


def uninstall_plan(selected, state, purge_browser_profile=False):
    """The steps that remove a selection, as plain data. Pure: reads nothing and changes nothing."""
    state = state or {}
    selected = list(selected)
    user, home = state.get("user"), state.get("home")
    apps = os.path.join(home, ".local", "share", "applications") if home else None
    plan = []
    for key in selected:
        if key == "autostart":
            if home:
                plan.append(_unstep(key, "entry", "user-file",
                                    f"Remove the tray's login entry, as {user}.", False,
                                    paths=(os.path.join(home, ".config", "autostart", "aiov2_ctl.desktop"),)))
            else:
                plan.append(_unstep(key, "no-user", "note", NO_USER_MESSAGE.replace("the ops app", "the tray"),
                                    False, blocks=True))
        elif key in ("wiki", "wikipics"):
            if not home:
                plan.append(_unstep(key, "no-user", "note", NO_USER_MESSAGE.replace("the ops app", "the wiki"),
                                    False, blocks=True))
            elif key == "wiki":
                plan.append(_unstep(key, "off", "user-file",
                                    f"Switch off the Wiki tab in the ops app, as {user}. The pages stay in "
                                    f"the checkout.", False,
                                    paths=(os.path.join(wiki_home(home), "enabled"),)))
            else:
                gone = os.path.join(wiki_home(home), "img")
                plan.append(_unstep(key, "pictures", "wiki-pictures-gone",
                                    f"Remove the downloaded wiki pictures in {gone}, as {user}. The package "
                                    f"that shows them stays installed.", False, path=gone))
        elif key == "ghost":
            if not home:
                plan.append(_unstep(key, "no-user", "note",
                                    NO_USER_MESSAGE.replace("the ops app", "the Ghost hunt tab"), False, blocks=True))
            else:
                plan.append(_unstep(key, "off", "user-file",
                                    f"Switch off the Ghost hunt tab in the ops app, as {user}. Any sessions you "
                                    f"recorded stay in {ghost_home(home)} until you delete them.", False,
                                    paths=(os.path.join(ghost_home(home), "enabled"),)))
        elif key == "browser":
            if not home:
                plan.append(_unstep(key, "no-user", "note",
                                    NO_USER_MESSAGE.replace("the ops app", "the IGA browser"), False, blocks=True))
            else:
                plan.append(_unstep(key, "off", "user-file",
                                    f"Switch off the IGA tab in the ops app and remove its start-menu entry, as "
                                    f"{user}. Your bookmarks and browser data stay in {iga_home(home)} until you "
                                    f"delete them.", False,
                                    paths=(os.path.join(iga_home(home), "enabled"),
                                           os.path.join(apps, IGA_LAUNCHER_FILE))))
                if purge_browser_profile:
                    plan.append(_unstep(key, "profile", "browser-profile-gone",
                                        "Delete your IGA browsing data, bookmarks and saved logins. Close IGA "
                                        "and the Ops app first. The WebEngine package stays installed.", False,
                                        source=state.get("app_source")))
        elif key == "media":
            if not home:
                plan.append(_unstep(key, "no-user", "note",
                                    NO_USER_MESSAGE.replace("the ops app", "the Media tab"), False, blocks=True))
            else:
                plan.append(_unstep(key, "off", "user-file",
                                    f"Switch off the Media tab in the ops app, as {user}. Your media files are "
                                    f"left where they are; the package stays installed, remove it with apt if "
                                    f"you want it gone.", False,
                                    paths=(os.path.join(media_home(home), "enabled"),)))
        elif key == "terminal":
            if not home:
                plan.append(_unstep(key, "no-user", "note",
                                    NO_USER_MESSAGE.replace("the ops app", "the Terminal tab"), False, blocks=True))
            else:
                plan.append(_unstep(key, "off", "user-file",
                                    f"Switch off the Terminal tab in the ops app, as {user}. The package stays "
                                    f"installed, remove it with apt if you want it gone.", False,
                                    paths=(os.path.join(terminal_home(home), "enabled"),)))
        elif key == "wifi-active":
            if not home:
                plan.append(_unstep(key, "no-user", "note",
                                    NO_USER_MESSAGE.replace("the ops app", "the Wi-Fi+ tab"), False, blocks=True))
            else:
                plan.append(_unstep(key, "off", "user-file",
                                    f"Switch off the Wi-Fi+ tab in the ops app, as {user}. Your captures and "
                                    f"per-run logs stay in {wifi_active_home(home)} until you delete them. The "
                                    f"packages stay installed; remove them with apt if you want them gone.",
                                    False, paths=(os.path.join(wifi_active_home(home), "enabled"),)))
                plan.append(_unstep(key, "sudoers", "wifi-active-sudoers-off",
                                    f"Remove the scoped sudoers rule ({WIFI_ACTIVE_SUDOERS_PATH}): the "
                                    f"active-radio command will ask for a password again.", True))
        elif key == "flipper":
            plan.append(_unstep(key, "udev", "udev",
                                f"Remove {COMPANION_UDEV_PATH}. After that only root can open a Flipper or ESP32 "
                                f"board on USB.", True))
        elif key == "listening":
            if "core" not in selected:
                plan.append(_unstep(key, "sudoers", "sudoers-quiet",
                                    f"Rewrite {SUDOERS_PATH} without the listening rules: --wifi-listen, "
                                    f"--wifi-survey and --bt-scan will ask for a password again.", True))
        elif key == "sdr":
            plan.append(_unstep(key, "recovery", "units",
                                f"Switch off the once-a-minute SDR check ({SDR_WATCHDOG_TIMER}) and remove it "
                                f"and the readsb recovery. The SDR rail and readsb are left as they are.", True,
                                units=(SDR_WATCHDOG_TIMER,),
                                paths=(f"/etc/systemd/system/{SDR_WATCHDOG_TIMER}",
                                       f"/etc/systemd/system/{SDR_WATCHDOG_SERVICE}", SDR_RECOVERY_DROPIN_PATH)))
        elif key in ("app", "console"):
            which = "gui" if key == "app" else "console"
            name = next(n for k, n, _ in OPS_SHORTCUTS if k == which)
            title = next(t for k, _, t in OPS_SHORTCUTS if k == which)
            if not home:
                plan.append(_unstep(key, "no-user", "note", NO_USER_MESSAGE, False, blocks=True))
                continue
            plan.append(_unstep(key, "shortcut", "user-file",
                                f"Remove the start-menu shortcut '{title}', as {user}.", False,
                                paths=(os.path.join(apps, name),)))
            if key == "app":
                units = tuple(f"aiov2-phone-{name}.service" for name in PHONE_MODULES)
                plan.append(_unstep(key, "phone-services", "units", "Remove optional phone services.", True,
                                    units=units, paths=tuple("/etc/systemd/system/" + unit for unit in units)
                                    + tuple(os.path.join(PHONE_DIR, f"phone_{name}.py") for name in PHONE_MODULES)))
                plan.append(_unstep(key, "startup", "user-file",
                                    f"Remove the file that opens the app in full screen at login, as {user}, if "
                                    f"Settings > General put one there.", False,
                                    paths=(os.path.join(home, ".config", "autostart", OPS_STARTUP_FILE),)))
            src = state.get("app_source")
            if src:
                what = "uConsole Ops app" if key == "app" else "Ops console"
                plan.append(_unstep(key, "close", "close-ops",
                                    f"Close the {what} if it is running. If it is what asked for this, it is "
                                    f"left open.", False, path=src, which=which))
            other = "console" if key == "app" else "app"
            last = key == [k for k in selected if k in ("app", "console")][-1]
            if state.get("old_checkout") and other in selected and last:
                old = ops_checkout_path(home)
                plan.append(_unstep(key, "checkout", "checkout",
                                    f"Remove {old}, as {user}: the folder the ops app used to be kept in. Only "
                                    f"if it holds nothing of yours: no changed files, nothing unpushed, nothing "
                                    f"stashed. Otherwise it is left and you are told why. An ops app or "
                                    f"console running from it is closed first.", False,
                                    path=old, shared_with=(other,)))
            if last:
                plan.append(_unstep(key, "files-kept", "note",
                                    "The app's own files are part of this tool's checkout and stay there. Your "
                                    "logs and settings in ~/.local/state/ops_gui are never touched.", False))
        elif key == "tray":
            plan.append(_unstep(key, "close", "close-tray",
                                "Close the tray if it is running. If the tray is what asked for this, it is "
                                "left open: quit it yourself afterwards.", True))
            plan.append(_unstep(key, "desktop-entry", "files",
                                f"Remove the start-menu entries for the tray and the installer, and the "
                                f"tray's icons.", True,
                                paths=(SYSTEM_DESKTOP_PATH, INSTALLER_DESKTOP_PATH), trees=(os.path.join(ASSET_BASE, "img"),)))
        elif key == "core":
            plan.append(_unstep(key, "firmware-gpio", "firmware-gpio",
                                "Remove the managed GPIO settings from config.txt, keeping the original backup.", True))
            plan.append(_unstep(key, "sudoers", "files",
                                f"Remove {SUDOERS_PATH}: rails and services will ask for a password again.", True,
                                paths=(SUDOERS_PATH,)))
            plan.append(_unstep(key, "rails-boot", "units",
                                f"Switch off and remove {RAILS_BOOT_SERVICE}. Rails are no longer set at boot; "
                                f"none is switched now.", True,
                                units=(RAILS_BOOT_SERVICE,), paths=(RAILS_BOOT_SERVICE_PATH,)))
            plan.append(_unstep(key, "files", "files",
                                f"Remove bash completion and the note of where this was installed from.", True,
                                paths=(COMPLETION_PATH, INSTALL_META_PATH, INSTALL_RESULT_PATH)))
            plan.append(_unstep(key, "exe", "exe",
                                f"Remove the program {INSTALLED_PATH} and any link to it where sudo looks. "
                                f"Your saved rail settings in {CONFIG_PATH} are left.", True,
                                requires=("un.core.firmware-gpio",)))
        elif key in PACKAGE_UNITS:
            pkg, units, _ = PACKAGE_UNITS[key]
            plan.append(_unstep(key, "kept", "note",
                                f"Nothing of this tool's to remove. The {pkg} package and its service "
                                f"({', '.join(units)}) are left exactly as they are.", False))
    return plan


def uninstall_packages_left(selected):
    seen = []
    for key in reversed(selected):
        for pkg in feature_row(key)["apt"]:
            if pkg not in seen:
                seen.append(pkg)
    return seen


def format_uninstall_plan(plan, selected, removing=None):
    lines = ["This will remove: " + ", ".join(selected), ""]
    current = None
    n = 0
    for step in plan:
        if step["feature"] != current:
            current = step["feature"]
            lines.append(f"{feature_row(current)['title']} ({current})")
        if step["kind"] == "note":
            lines.append(f"      note: {step['detail']}")
        else:
            n += 1
            lines.append(f"  {n:>2}. {step['detail']}" + ("" if step["root"] else "  [as you, not root]"))
    lines.append("")
    packages = uninstall_packages_left(selected)
    if removing is not None:
        kept = [p for p in packages if p not in removing]
        lines.append(("These packages are removed too, with apt-get remove (their settings files are kept): "
                      + ", ".join(removing) + ".") if removing else "No package needs removing.")
        if kept:
            lines.append("These stay installed, being protected, used by a feature that stays, or not installed: "
                         + ", ".join(kept) + ".")
    elif packages:
        lines.append("No package is removed. These stay installed, since other things may use them: "
                     + ", ".join(packages) + ".")
    lines.append("No rail is switched and no radio service is stopped or started.")
    if "autostart" in selected and "core" in selected:
        lines.append("The tray's login entry is not part of the usual set, so installing again does not bring it "
                     "back. Afterwards, run: aiov2_ctl --autostart")
    return "\n".join(lines)


def process_table(proc="/proc"):
    """[(pid, uid, parent, argv, cwd)] for each process that can be read. Reads only."""
    rows = []
    try:
        names = os.listdir(proc)
    except OSError:
        return rows
    for name in names:
        if not name.isdigit():
            continue
        base = os.path.join(proc, name)
        try:
            uid = os.stat(base).st_uid
            with open(os.path.join(base, "cmdline"), "rb") as f:
                argv = [a.decode("utf-8", "replace") for a in f.read().split(b"\0") if a]
            with open(os.path.join(base, "stat")) as f:
                parent = int(f.read().rsplit(")", 1)[1].split()[1])
            cwd = os.readlink(os.path.join(base, "cwd"))
        except (OSError, ValueError, IndexError):
            continue
        rows.append((int(name), uid, parent, argv, cwd))
    return rows


def is_tray_process(argv, cwd):
    return INSTALLED_PATH in argv[:2] and "--gui" in argv


def runs_ops_from(path, which=None):
    """A test for process_table rows: the ops app or the ops console, started in `path`. Not a shell or an
    editor that merely has the folder open. `which` narrows it to the app ('gui') or the console."""
    def test(argv, cwd):
        if cwd != path:
            return False
        if not argv or not os.path.basename(argv[0]).startswith("python"):
            return False
        app = any(a == "-m" and b == "ops_gui" for a, b in zip(argv, argv[1:]))
        console = any(os.path.basename(a) == "ops.py" for a in argv[1:])
        return {"gui": app, "console": console}.get(which, app or console)
    return test


def processes_to_close(table, uid, own_pid, wanted):
    """(pids to close, asked) for the user's processes that `wanted(argv, cwd)` picks. A picked process that is
    this one or one that started it is not closed, since closing it would stop the removal half way: asked is
    True then."""
    parents = {pid: parent for pid, _, parent, _, _ in table}
    line, pid = set(), own_pid
    while pid and pid not in line:
        line.add(pid)
        pid = parents.get(pid)
    picked = [pid for pid, owner, _, argv, cwd in table if owner == uid and wanted(argv, cwd)]
    return [p for p in picked if p not in line], any(p in line for p in picked)


def close_processes(pids, kill=os.kill, alive=None, sleep=time.sleep, wait=3.0):
    """Ask each to finish (SIGTERM, never SIGKILL) and wait a moment for them. Returns how many went."""
    alive = alive or (lambda pid: os.path.exists(f"/proc/{pid}"))
    asked = []
    for pid in pids:
        try:
            kill(pid, 15)
            asked.append(pid)
        except OSError:
            pass
    waited = 0.0
    while waited < wait and any(alive(p) for p in asked):
        sleep(0.2)
        waited += 0.2
    return len([p for p in asked if not alive(p)])


def _close_users(user, wanted, table=None, close=close_processes):
    """(how many closed, asked) for the user's processes `wanted` picks."""
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        return 0, False
    pids, asked = processes_to_close(process_table() if table is None else table, uid, os.getpid(), wanted)
    return (close(pids) if pids else 0), asked


def _un_close_tray(step, ctx, table=None, close=close_processes):
    user = ctx.get("user")
    if not user:
        return "already", ""
    closed, asked = _close_users(user, is_tray_process, table, close)
    if asked:
        return "note", "the tray asked for this, so it is still open: quit it yourself"
    return ("done" if closed else "already"), ""


def _remove_paths(paths):
    """Remove each file that is there. True if any was."""
    removed = False
    for path in paths:
        try:
            os.remove(path)
            removed = True
        except FileNotFoundError:
            pass
    return removed


def _un_files(step, ctx):
    removed = _remove_paths(step.get("paths", ()))
    for tree in step.get("trees", ()):
        if os.path.isdir(tree) and not os.path.islink(tree):
            shutil.rmtree(tree)
            removed = True
    return ("done" if removed else "already"), ""


def _un_user_file(step, ctx, run=_run_text):
    user = ctx.get("user")
    if not user:
        return "failed", NO_USER_MESSAGE
    there = [p for p in step["paths"] if os.path.lexists(p)]
    if not there:
        return "already", ""
    rc, _, err = run(as_user(user, ["rm", "-f", "--", *there]), cwd="/", timeout=30)
    if rc != 0:
        return "failed", (err.strip().splitlines() or ["could not be removed"])[-1]
    return "done", ""


def _un_browser_profile(step, ctx, run=_run_text):
    user, source = ctx.get("user"), step.get("source")
    if not user:
        return "failed", NO_USER_MESSAGE
    if not source or not app_source(source):
        return "failed", "cannot locate the Ops app to remove the IGA profile"
    rc, _, err = run(as_user(user, ["/usr/bin/python3", "-m", "ops_gui", "--purge-iga-profile"]),
                     cwd=source, timeout=60)
    if rc:
        return "failed", (err.strip().splitlines() or ["could not remove the IGA profile"])[-1]
    return "done", ""


def _un_wiki_pictures(step, ctx, run=_run_text):
    user, home = ctx.get("user"), ctx.get("home")
    if not user or not home:
        return "failed", NO_USER_MESSAGE
    if step["path"] != os.path.join(wiki_home(home), "img"):
        return "failed", f"{step['path']} is not where the wiki's pictures go; nothing was removed"
    if not os.path.lexists(step["path"]):
        return "already", ""
    rc, _, err = run(as_user(user, ["rm", "-rf", "--", step["path"]]), cwd="/", timeout=60)
    if rc != 0:
        return "failed", (err.strip().splitlines() or ["could not be removed"])[-1]
    return "done", ""


def _un_units(step, ctx):
    there = [p for p in step["paths"] if os.path.lexists(p)]
    if not there:
        return "already", ""
    for unit in step.get("units", ()):
        subprocess.call(["systemctl", "disable", "--now", unit], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _remove_paths(there)
    subprocess.call(["systemctl", "daemon-reload"])
    return "done", ""


def _un_udev(step, ctx):
    if not os.path.lexists(COMPANION_UDEV_PATH):
        return "already", ""
    if not _file_is(COMPANION_UDEV_PATH, COMPANION_UDEV_RULES):
        return "note", f"{COMPANION_UDEV_PATH} is not as this tool wrote it, so it was left alone"
    os.remove(COMPANION_UDEV_PATH)
    subprocess.call(["udevadm", "control", "--reload-rules"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return "done", ""


def _un_sudoers_quiet(step, ctx):
    if not os.path.lexists(SUDOERS_PATH):
        return "already", ""
    with open(SUDOERS_PATH) as f:
        if "--wifi-listen" not in f.read():
            return "already", ""
    if setup_sudoers(listening=False) != 0:
        return "failed", "the rules could not be rewritten; they are as they were"
    return "done", ""


def _un_wifi_active_sudoers(step, ctx):
    if not os.path.lexists(WIFI_ACTIVE_SUDOERS_PATH):
        return "already", ""
    if setup_wifi_active_sudoers(remove=True) != 0:
        return "failed", "the scoped rule could not be removed"
    return "done", ""


def _un_firmware_gpio(step, ctx):
    if sync_firmware_gpio_config(remove=True):
        return "done", ""
    return "failed", "could not remove the managed firmware GPIO settings"


def _un_exe(step, ctx):
    removed = False
    for folder in SUDO_LINK_DIRS:
        link = os.path.join(folder, os.path.basename(INSTALLED_PATH))
        if os.path.islink(link) and os.path.realpath(link) == os.path.realpath(INSTALLED_PATH):
            os.remove(link)
            removed = True
    removed = _remove_paths(compiled_copies(INSTALLED_PATH)) or removed
    try:
        os.rmdir(os.path.join(os.path.dirname(INSTALLED_PATH), "__pycache__"))     # only when it is empty
    except OSError:
        pass
    # Take the one kept previous copy with it: an uninstall removes what this tool wrote, backup included.
    removed = _remove_paths((_backup_path(INSTALLED_PATH),)) or removed
    return ("done" if _remove_paths((INSTALLED_PATH,)) or removed else "already"), ""


def compiled_copies(path, listdir=os.listdir):
    """The copies Python compiled of the program at `path` and left in __pycache__ beside it."""
    cache = os.path.join(os.path.dirname(path), "__pycache__")
    name = os.path.basename(path)
    try:
        names = listdir(cache)
    except OSError:
        return []
    return [os.path.join(cache, n) for n in sorted(names)
            if n.endswith(".pyc") and (n.startswith(name + ".") or n.startswith(name + "cpython-"))]


def checkout_holds_nothing(path, user, run=_run_text):
    """(True, '') when the ops checkout has nothing of the user's in it, else (False, why)."""
    def git(*args):
        return run(as_user(user, ["git", "-C", path, *args]), cwd="/", timeout=60)
    rc, out, _ = git("status", "--porcelain")
    if rc != 0:
        return False, "git could not read it"
    if out.strip():
        return False, "it has files you changed or added"
    rc, out, _ = git("stash", "list")
    if rc != 0 or out.strip():
        return False, "it has stashed work"
    rc, out, _ = git("log", "--branches", "--not", "--remotes", "--oneline")
    if rc != 0 or out.strip():
        return False, "it has commits that were never pushed"
    return True, ""


def _user_asked(user, wanted, table=None):
    """True when one of the user's processes that `wanted` picks is what started this run. Closes nothing."""
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        return False
    return processes_to_close(process_table() if table is None else table, uid, os.getpid(), wanted)[1]


def _remove_ops_folder(path, ctx, run=_run_text, closer=None, keep_if_asked=False, asking=None):
    """Remove the folder the ops app used to be cloned into, and nothing else, when it holds nothing of the
    user's. With `keep_if_asked`, an app running from it that asked for this keeps its folder."""
    user, home = ctx.get("user"), ctx.get("home")
    if not user or not home:
        return "failed", NO_USER_MESSAGE
    if path != ops_checkout_path(home):
        return "failed", f"{path} is not where the ops app used to go; nothing was removed"
    kind = checkout_state(path, user, run)
    if kind == "missing":
        return "already", ""
    if kind != "ours":
        return "note", f"{path} is not a checkout of {OPS_REPO_NAME}, so it was left alone"
    empty, why = checkout_holds_nothing(path, user, run)
    if not empty:
        return "note", f"{path} was left: {why}. Delete it yourself if you want it gone"
    kept = (f"{path} was left for now: the app that asked for this is running from it. Start the app again "
            f"from the start menu; the folder goes at the next install or update")
    if keep_if_asked and (asking or _user_asked)(user, runs_ops_from(path)):
        return "note", kept                      # decided before anything is closed
    _, asked = (closer or _close_users)(user, runs_ops_from(path))
    if asked and keep_if_asked:
        return "note", kept
    rc, _, err = run(as_user(user, ["rm", "-rf", "--", path]), cwd="/", timeout=120)
    if rc != 0:
        return "failed", (err.strip().splitlines() or [f"{path} could not be removed"])[-1]
    return "done", ("the ops app asked for this, so it is still open: close it yourself" if asked else "")


def _un_checkout(step, ctx, run=_run_text, closer=None):
    return _remove_ops_folder(step["path"], ctx, run, closer)


def _un_close_ops(step, ctx, closer=None):
    user = ctx.get("user")
    if not user:
        return "already", ""
    closed, asked = (closer or _close_users)(user, runs_ops_from(step["path"], step.get("which")))
    if asked:
        return "note", "it asked for this, so it is still open: close it yourself"
    return ("done" if closed else "already"), ""


def _un_note(step, ctx):
    return ("failed" if step.get("blocks") else "note"), ("" if not step.get("blocks") else step["detail"])


UNINSTALL_ACTIONS = {
    "files": _un_files,
    "user-file": _un_user_file,
    "units": _un_units,
    "udev": _un_udev,
    "sudoers-quiet": _un_sudoers_quiet,
    "wifi-active-sudoers-off": _un_wifi_active_sudoers,
    "firmware-gpio": _un_firmware_gpio,
    "exe": _un_exe,
    "close-tray": _un_close_tray,
    "close-ops": _un_close_ops,
    "wiki-pictures-gone": _un_wiki_pictures,
    "browser-profile-gone": _un_browser_profile,
    "checkout": _un_checkout,
    "note": _un_note,
}


def uninstall_action(step):
    return UNINSTALL_ACTIONS.get(step["kind"])


def uninstall_results(selected, outcomes):
    """[(feature, 'removed' | 'was not there' | 'nothing to remove' | 'failed', words)] in the selection's order."""
    rows = []
    for key in selected:
        mine = [(s, st, w) for s, st, w in outcomes if key == s["feature"] or key in s.get("shared_with", ())]
        failed = [w for _, st, w in mine if st == "failed"]
        notes = [w for s, st, w in mine if st in ("note", "done") and w]
        real = [st for s, st, _ in mine if s["kind"] != "note"]
        if failed:
            rows.append((key, "failed", "; ".join(failed)))
        elif "done" in real:
            rows.append((key, "removed", "; ".join(notes)))
        elif real:
            rows.append((key, "was not there", "; ".join(notes)))
        else:
            rows.append((key, "nothing to remove", "; ".join(notes)))
    return rows


def forget_features(removed, state):
    """Take features out of the installer's record, so repair does not put them back."""
    meta = load_install_meta() or {}
    kept = [k for k in recorded_features(meta, state) if k not in removed]
    meta["features"] = kept
    _write_system_file(INSTALL_META_PATH, json.dumps(meta, indent=2))


def uninstall_command(args, state=None, execute=run_install, ask=input, isatty=None, euid=None, say=print,
                      forget=forget_features, meta=None, remove_call=None):
    """aiov2_ctl --uninstall. Returns the exit code: 0 done, 1 something failed or was refused, 2 bad arguments."""
    try:
        opts = parse_uninstall_args(args)
        selected = uninstall_selection(opts["only"])
        if opts.get("purge_browser_profile") and "browser" not in selected:
            raise InstallError("--purge-browser-profile requires removing the browser feature.")
    except InstallError as exc:
        say(str(exc))
        return 2
    euid = os.geteuid() if euid is None else euid
    if not opts["dry_run"] and euid != 0:
        say("Uninstall requires sudo.")
        say("Run: sudo aiov2_ctl --uninstall")
        say("To see what it would remove without changing anything: aiov2_ctl --uninstall --dry-run")
        return 1
    interactive = sys.stdin.isatty() if isatty is None else isatty
    if not opts["dry_run"] and not opts["yes"] and not interactive:
        say("Not a terminal, so there is nobody to ask. Run it again with --yes to remove, or --dry-run to see "
            "the plan.")
        return 1
    state = install_state(euid=euid) if state is None else state
    plan = uninstall_plan(selected, state, opts.get("purge_browser_profile", False))
    kept = recorded_features(load_install_meta() if meta is None else meta, state)
    removing = (packages_to_remove(selected, kept, state.get("installed", ())) if opts["packages"] else None)
    say(format_uninstall_plan(plan, selected, removing))
    if opts["dry_run"]:
        say("\nDry run: nothing was changed.")
        return 0
    if not opts["yes"]:
        try:
            answer = ask("\nRemove these? [y/N]: ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            say("Nothing was changed.")
            return 0
    lock = None
    if execute is run_install:
        try:
            lock = acquire_privileged_lock()
        except AlreadyRunning as exc:
            say(str(exc))
            return 1
    try:
        say("")
        ctx = {"user": state.get("user"), "home": state.get("home")}
        started = time.time()
        outcomes = execute(plan, ctx, say, uninstall_action) if execute is run_install else execute(plan, ctx, say)
        rows = uninstall_results(selected, outcomes)
        say(format_results(rows))
        failed = [key for key, status, _ in rows if status == "failed"]
        if removing:
            # Only the packages of features that really went, and still none that a staying feature uses.
            gone = packages_to_remove([k for k in selected if k not in failed], kept + failed,
                                      state.get("installed", ()))
            if gone:
                say("\nRemoving packages: " + ", ".join(gone))
                if _apt_call(apt_remove_argv(gone), remove_call) != 0:
                    say("apt-get remove did not finish. Try: sudo apt-get remove " + " ".join(gone))
                    failed.append("packages")
        if "core" not in selected:
            # With the controller gone its record went with it; otherwise note what is no longer installed. The
            # record is read against the state from before the removal, so a machine with no record yet gets one.
            forget([key for key in selected if key not in failed], state)
        say("\nUninstall complete." if not failed else
            f"\nUninstall finished, but not everything was removed: {', '.join(failed)}.")
        if "core" not in selected:
            say("Put anything back with: sudo aiov2_ctl --install --only LIST")
        if execute is run_install and opts["only"] and "core" not in selected:
            # A targeted feature removal (the app does these); record how it ended so the app reports it from
            # fact. A full uninstall takes the controller and its folder with it, so nothing is written there.
            changed = [key for key, status, _ in rows if status == "removed"]
            restart = any(k in ("app", "console") for k in changed)
            write_install_result(build_install_result("remove", changed, failed, [], restart,
                                                      selected, started, time.time()))
        return 1 if failed else 0
    finally:
        release_lock(lock)


# ---- apply: make what is installed exactly a list -----------------------------------------------------------------

APPLY_USAGE = (
    "Usage: sudo aiov2_ctl --apply --keep LIST [--dry-run] [--yes]\n"
    "       Makes the installed features exactly LIST (feature keys separated by commas, and whatever they\n"
    "       need): installed features not in it are removed, then LIST is installed or brought up to date."
)


def parse_apply_args(args):
    opts = {"keep": None, "dry_run": False, "yes": False}
    args = list(args or [])
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--keep":
            if i + 1 >= len(args):
                raise InstallError("--keep needs a list of features.\n" + APPLY_USAGE)
            opts["keep"] = (opts["keep"] or []) + _key_list(args[i + 1])
            i += 1
        elif arg == "--purge-browser-profile":
            opts["purge_browser_profile"] = True
        elif re.fullmatch(r"--approve-plan=[0-9a-f]{64}", arg):
            opts["approve_plan"] = arg[15:]
        elif arg == "--dry-run":
            opts["dry_run"] = True
        elif arg in ("--yes", "-y"):
            opts["yes"] = True
        else:
            raise InstallError(f"Unknown option for --apply: {arg}\n" + APPLY_USAGE)
        i += 1
    if not opts["keep"]:
        raise InstallError("--apply needs --keep LIST.\n" + APPLY_USAGE)
    return opts


def apply_changes(keep, recorded):
    """{'remove': [...], 'install': [...]} to make the installed features exactly `keep` and what it needs.
    Removal is last installed first; only features that are installed are ever removed."""
    wanted = set(resolve_features(list(keep)))
    gone = [k for k in recorded if k not in wanted]
    remove = [k for k in uninstall_selection(gone) if k in recorded] if gone else []
    return {"remove": remove, "install": [k for k in feature_keys() if k in wanted]}


def apply_command(args, state=None, meta=None, remove=None, install=None, say=print):
    """aiov2_ctl --apply. Returns an exit code. The removing and the installing are the ordinary commands."""
    remove = uninstall_command if remove is None else remove
    install = install_command if install is None else install
    try:
        opts = parse_apply_args(args)
        state = install_state() if state is None else state
        meta = (load_install_meta() or {}) if meta is None else meta
        changes = apply_changes(opts["keep"], recorded_features(meta, state))
    except InstallError as exc:
        say(str(exc))
        return 2
    flags = (["--dry-run"] if opts["dry_run"] else []) + (["--yes"] if opts["yes"] else [])
    approved = opts.get("approve_plan")
    if changes["remove"] and install is install_command and not opts["dry_run"]:
        preview = plan_package_preview(install_plan(changes["install"], hardware_facts(), state), state)
        if not approve_preview(preview, approved, sys.stdin.isatty(), input, say):
            return 1
        approved = preview["token"]
    if changes["remove"]:
        remove_flags = list(flags)
        if opts.get("purge_browser_profile") and "browser" in changes["remove"]:
            remove_flags.append("--purge-browser-profile")
        code = remove(["--only", ",".join(changes["remove"]), *remove_flags])
        if code != 0:
            return code
        say("")
    if approved:
        flags.append("--approve-plan=" + approved)
    return install(["--only", ",".join(changes["install"]), *flags])


# ---- the graphical installer ------------------------------------------------------------------------------------
# A window over the same pieces: FeaturePicker for the ticks, install_plan for the plan, and this same program run
# as root for the work. The window itself never runs as root. Everything it decides is in the pure helpers here;
# the window only shows them.

def elevation(sudo_without_password, pkexec_path):
    """How the window gets root for the install: 'sudo' when sudo needs no password, 'pkexec' when the desktop
    can ask for one, else None (the user is shown the command to run in a terminal)."""
    if sudo_without_password:
        return "sudo"
    return "pkexec" if pkexec_path else None


def installer_arguments(mode, keys=()):
    """What follows the program's name for a run from the window."""
    if mode == "repair":
        return ["--repair", "--yes"]
    return ["--apply", "--keep", ",".join(keys), "--yes"]


def installer_argv(how, program, mode, keys=(), python="/usr/bin/python3", pkexec="pkexec"):
    """The full command the window runs as root. -u so the output arrives line by line."""
    lead = ["sudo", "-n"] if how == "sudo" else [pkexec]
    return [*lead, python, "-u", program, *installer_arguments(mode, keys)]


def installer_command_text(mode, keys=()):
    """The same thing as a person would type it, for when the window cannot get root itself."""
    return "sudo aiov2_ctl " + " ".join(installer_arguments(mode, keys)[:-1])


def installer_rows(picker, state, facts):
    """A row per feature for the window: what to show and whether its box is ticked or fixed."""
    rows = []
    for key in picker.keys:
        f = feature_row(key)
        needs = [feature_row(k)["title"] for k in f["needs"] if not feature_row(k)["required"]]
        rows.append({
            "key": key,
            "title": f["title"],
            "summary": f["summary"] + (f" Needs {', '.join(needs)}." if needs else ""),
            "ticked": key in picker.ticked,
            "fixed": bool(f["required"]),
            "installed": feature_installed(key, state),
            "note": picker_row_note(key, state, facts),
        })
    return rows


def installer_summary(picker, state, recorded=()):
    """One line under the list: how many are ticked, how many of those are new, and what unticking removes."""
    chosen = picker.selected()
    new = [k for k in chosen if feature_installed(k, state) != "yes"]
    gone = apply_changes(chosen, list(recorded))["remove"]
    if not new:
        text = f"{len(chosen)} ticked, all already installed. Installing again brings them up to date."
    else:
        text = (f"{len(chosen)} ticked, {len(new)} to add or finish: "
                + ", ".join(feature_row(k)["title"] for k in new) + ".")
    if gone:
        text += f" {len(gone)} to remove: " + ", ".join(feature_row(k)["title"] for k in gone) + "."
    return text


def installer_finished_text(mode, exit_code):
    what = "Repair" if mode == "repair" else "Install"
    if exit_code == 0:
        return f"{what} complete."
    if exit_code in (126, 127):
        return f"{what} did not start: the password was not given, or root was refused. Nothing was changed."
    return f"{what} finished, but not everything went in. The list above says what failed."


INSTALLER_STYLE = """
QWidget { font-size: 12pt; }
QLabel#heading { font-size: 17pt; font-weight: bold; }
QLabel#summary { font-size: 10pt; }
QLabel#note { font-size: 10pt; }
QLabel#message { font-size: 11pt; }
QCheckBox { font-weight: bold; spacing: 10px; }
QCheckBox::indicator { width: 22px; height: 22px; }
QPushButton { padding: 8px 16px; }
QPlainTextEdit { font-family: monospace; font-size: 10pt; }
"""


def build_installer_window(state=None, facts=None, how=None, program=None):
    """The installer window, built but not shown. Needs a QApplication. Kept apart from run_installer so it can
    be driven by hand on a real screen."""
    from PyQt6.QtCore import QProcess, Qt
    from PyQt6.QtWidgets import (QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
                                 QScrollArea, QStackedWidget, QVBoxLayout, QWidget)

    state = install_state() if state is None else state
    facts = hardware_facts() if facts is None else facts
    if how is None:
        how = elevation(_run_text(["sudo", "-n", "true"], timeout=10)[0] == 0, shutil.which("pkexec"))
    program = program or os.path.realpath(__file__)

    from PyQt6.QtCore import pyqtSignal

    class InstallerWindow(QWidget):
        preview_finished = pyqtSignal(int, dict)

        def __init__(self):
            super().__init__()
            self.setWindowTitle("AIO v2 installer")
            self.setStyleSheet(INSTALLER_STYLE)
            self.state, self.facts, self.how, self.program = state, facts, how, program
            self.preview_generation = 0
            self.preview_finished.connect(self.show_preview)
            self.picker = FeaturePicker(recorded_features(load_install_meta() or {}, state) or None, state)
            self.mode = "install"
            self.process = None
            self.boxes, self.notes = {}, {}
            self.stack = QStackedWidget()
            outer = QVBoxLayout(self)
            outer.setContentsMargins(18, 14, 18, 14)
            outer.addWidget(self.stack)
            self.stack.addWidget(self.choose_page())
            self.stack.addWidget(self.plan_page())
            self.stack.addWidget(self.run_page())
            self.show_ticks()

        # -- page 1: choose
        def choose_page(self):
            page = QWidget()
            col = QVBoxLayout(page)
            head = QLabel("Choose what to install")
            head.setObjectName("heading")
            col.addWidget(head)
            inner = QWidget()
            grid = QGridLayout(inner)
            grid.setColumnStretch(0, 1)
            grid.setVerticalSpacing(2)
            for i, row in enumerate(installer_rows(self.picker, self.state, self.facts)):
                box = QCheckBox(row["title"])
                box.clicked.connect(lambda _=False, key=row["key"]: self.toggle(key))
                note = QLabel()
                note.setObjectName("note")
                note.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                summary = QLabel(row["summary"])
                summary.setObjectName("summary")
                summary.setWordWrap(True)
                summary.setContentsMargins(34, 0, 0, 8)
                grid.addWidget(box, i * 2, 0)
                grid.addWidget(note, i * 2, 1)
                grid.addWidget(summary, i * 2 + 1, 0, 1, 2)
                self.boxes[row["key"]], self.notes[row["key"]] = box, note
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(inner)
            col.addWidget(scroll, 1)
            self.message = QLabel()
            self.message.setObjectName("message")
            self.message.setWordWrap(True)
            col.addWidget(self.message)
            keys = QHBoxLayout()
            for text, name in (("The usual set", "u"), ("Everything", "a"), ("Only what is needed", "n")):
                b = QPushButton(text)
                b.clicked.connect(lambda _=False, name=name: self.preset(name))
                keys.addWidget(b)
            keys.addStretch(1)
            self.repair_button = QPushButton("Repair what is installed")
            self.repair_button.clicked.connect(lambda: self.show_plan("repair"))
            keys.addWidget(self.repair_button)
            self.next_button = QPushButton("See the plan")
            self.next_button.setDefault(True)
            self.next_button.clicked.connect(lambda: self.show_plan("install"))
            keys.addWidget(self.next_button)
            col.addLayout(keys)
            return page

        def toggle(self, key):
            self.picker.toggle(key)
            self.show_ticks()

        def preset(self, name):
            self.picker.press(name)
            self.show_ticks()

        def show_ticks(self):
            for row in installer_rows(self.picker, self.state, self.facts):
                box = self.boxes[row["key"]]
                box.blockSignals(True)
                box.setChecked(row["ticked"])
                box.blockSignals(False)
                self.notes[row["key"]].setText(", ".join(n for n in ("always" if row["fixed"] else "", row["note"]) if n))
            self.recorded = recorded_features(load_install_meta() or {}, self.state)
            self.message.setText(self.picker.message
                                 or installer_summary(self.picker, self.state, self.recorded))
            self.repair_button.setEnabled(bool(repair_selection(self.state, load_install_meta() or {})))

        # -- page 2: the plan
        def plan_page(self):
            page = QWidget()
            col = QVBoxLayout(page)
            self.plan_head = QLabel()
            self.plan_head.setObjectName("heading")
            col.addWidget(self.plan_head)
            self.plan_text = QPlainTextEdit()
            self.plan_text.setReadOnly(True)
            col.addWidget(self.plan_text, 1)
            self.purge_browser_profile = QCheckBox("Also delete IGA history, bookmarks and saved logins")
            self.purge_browser_profile.setToolTip("Close IGA and the Ops app first. This cannot be undone.")
            col.addWidget(self.purge_browser_profile)
            self.how_label = QLabel()
            self.how_label.setObjectName("message")
            self.how_label.setWordWrap(True)
            col.addWidget(self.how_label)
            keys = QHBoxLayout()
            back = QPushButton("Back")
            back.clicked.connect(lambda: self.stack.setCurrentIndex(0))
            keys.addWidget(back)
            keys.addStretch(1)
            self.go_button = QPushButton("Install")
            self.go_button.clicked.connect(self.start)
            keys.addWidget(self.go_button)
            col.addLayout(keys)
            return page

        def show_plan(self, mode):
            self.mode = mode
            self.purge_browser_profile.setChecked(False)
            self.purge_browser_profile.hide()
            if mode == "repair":
                self.chosen = repair_selection(self.state, load_install_meta() or {})
                lead = format_repair(self.chosen, self.state)
            else:
                self.chosen = self.picker.selected()
                gone = apply_changes(self.chosen, self.recorded)["remove"]
                self.purge_browser_profile.setVisible("browser" in gone)
                lead = format_uninstall_plan(uninstall_plan(gone, self.state), gone) + chr(10) if gone else ""
            plan = install_plan(self.chosen, self.facts, self.state)
            self.plan_head.setText("This is what repair will do" if mode == "repair" else "This is what will happen")
            self.plan_text.setPlainText((lead + chr(10) if lead else lead) + format_plan(plan, self.chosen))
            self.go_button.setText("Repair" if mode == "repair" else "Remove and install" if lead else "Install")
            self.go_button.setEnabled(False)
            self.approval = None
            self.how_label.setText({
                "sudo": "Nothing has been changed yet. Pressing the button runs this as root with sudo.",
                "pkexec": "Nothing has been changed yet. Pressing the button asks for your password, then runs "
                          "this as root.",
                None: "This window cannot get root on this system. Run this in a terminal instead:  "
                      + installer_command_text(mode, self.chosen),
            }[self.how])
            self.stack.setCurrentIndex(1)

            self.preview_generation += 1
            generation, state = self.preview_generation, self.state
            self.plan_text.appendPlainText("Checking readiness and resolving packages…")

            def resolve():
                try:
                    report = plan_package_preview(plan, state)
                except Exception as exc:
                    report = {"errors": [str(exc)], "notes": []}
                self.preview_finished.emit(generation, report)
            threading.Thread(target=resolve, daemon=True).start()

        def show_preview(self, generation, report):
            if generation != self.preview_generation:
                return
            self.plan_text.appendPlainText("\n".join(report["notes"] + report["errors"]))
            if not report["errors"]:
                self.approval = report["token"]
                self.go_button.setEnabled(self.how is not None)

        # -- page 3: doing it
        def run_page(self):
            page = QWidget()
            col = QVBoxLayout(page)
            self.run_head = QLabel()
            self.run_head.setObjectName("heading")
            col.addWidget(self.run_head)
            self.log = QPlainTextEdit()
            self.log.setReadOnly(True)
            col.addWidget(self.log, 1)
            self.done_label = QLabel()
            self.done_label.setObjectName("message")
            self.done_label.setWordWrap(True)
            col.addWidget(self.done_label)
            keys = QHBoxLayout()
            self.again_button = QPushButton("Back to the list")
            self.again_button.clicked.connect(self.back_to_list)
            keys.addWidget(self.again_button)
            keys.addStretch(1)
            self.close_button = QPushButton("Close")
            self.close_button.clicked.connect(self.close)
            keys.addWidget(self.close_button)
            col.addLayout(keys)
            return page

        def start(self):
            argv = installer_argv(self.how, self.program, self.mode, self.chosen)
            if not self.approval:
                return
            argv.append("--approve-plan=" + self.approval)
            if self.purge_browser_profile.isChecked():
                argv.append("--purge-browser-profile")
            self.run_head.setText("Repairing" if self.mode == "repair" else "Installing")
            self.log.setPlainText("")
            self.done_label.setText("Working. This can take a few minutes when packages are downloaded.")
            self.again_button.setEnabled(False)
            self.close_button.setEnabled(False)
            self.stack.setCurrentIndex(2)
            self.process = QProcess(self)
            self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
            self.process.readyReadStandardOutput.connect(self.read_output)
            self.process.finished.connect(self.finished)
            self.process.errorOccurred.connect(self.failed_to_start)
            self.process.start(argv[0], argv[1:])

        def read_output(self):
            text = bytes(self.process.readAllStandardOutput()).decode("utf-8", "replace")
            self.log.moveCursor(self.log.textCursor().MoveOperation.End)
            self.log.insertPlainText(text)
            self.log.ensureCursorVisible()

        def failed_to_start(self, error):
            if error == QProcess.ProcessError.FailedToStart:
                self.finished(127)

        def finished(self, code, _status=None):
            self.run_head.setText("Finished")
            self.done_label.setText(installer_finished_text(self.mode, code))
            self.again_button.setEnabled(True)
            self.close_button.setEnabled(True)

        def back_to_list(self):
            self.state = install_state()
            self.picker.message = ""
            self.show_ticks()
            self.stack.setCurrentIndex(0)

        def closeEvent(self, event):
            # An install that is under way is never cut off half done by closing the window.
            if self.process is not None and self.process.state() != QProcess.ProcessState.NotRunning:
                event.ignore()
                return
            super().closeEvent(event)

    return InstallerWindow()


def run_installer():
    """aiov2_ctl --installer. Returns an exit code."""
    if os.geteuid() == 0:
        print("Run the installer window as yourself, not as root: it asks for root when it installs.")
        return 1
    if not desktop_running():
        print("There is no desktop to show a window on. Use the terminal picker instead: "
              "sudo aiov2_ctl --install --pick")
        return 1
    try:
        from PyQt6.QtWidgets import QApplication
    except ImportError:
        print("The installer window needs PyQt6, which is not installed.")
        print("Install it with: sudo apt install python3-pyqt6")
        print("Or use the terminal picker, which needs nothing extra: sudo aiov2_ctl --install --pick")
        return 1
    app = QApplication(sys.argv[:1])
    window = build_installer_window()
    window.resize(900, 620)
    window.show()
    return app.exec()


def desktop_running(environ=None):
    """True when this process has a display to open a window on."""
    env = os.environ if environ is None else environ
    return bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))


def install_self():
    """Kept for callers of the old name: the same as `aiov2_ctl --install` with whatever followed it."""
    return install_command(sys.argv[2:])


SUDOERS_PATH = "/etc/sudoers.d/aiov2_ctl"
_USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
_SUDOERS_SERVICES = ("meshtasticd", "meshtasticd.service", "readsb", "readsb.service")


def build_sudoers(user, listening=True):
    """
    Exact, argument-by-argument rules for what the tray needs. No wildcards,
    so the user cannot smuggle extra arguments past sudo. `listening` False
    leaves out the passive Wi-Fi and Bluetooth listening commands (the
    installer's 'listening' feature).
    """
    systemctl = shutil.which("systemctl") or "/usr/bin/systemctl"
    cmds = []
    for feature in GPIO_MAP:
        for state in ("on", "off"):
            cmds.append(f"{INSTALLED_PATH} --boot-rail {feature} {state}")
    for mode in ("sd", "nvme"):
        cmds.append(f"{INSTALLED_PATH} --boot-device {mode}")
    for svc in _SUDOERS_SERVICES:
        for action in ("start", "stop", "restart", "reset-failed"):
            cmds.append(f"{systemctl} {action} {svc}")
    # Wired network: listening is passive, the sweep is the one active command and the app asks first.
    cmds.append(f"{INSTALLED_PATH} --net listen --seconds 30 --json")
    cmds.append(f"{INSTALLED_PATH} --net sweep --yes --json")
    # Wi-Fi monitor mode for Sense: passive, fixed radio and duration, one rule per channel.
    for ch in (MONITOR_CHANNELS if listening else ()):
        cmds.append(f"{INSTALLED_PATH} --wifi-listen --iface {MONITOR_IFACE} --channel {ch} --seconds {MONITOR_SECONDS} --json")
        # The same, with one sender always reported. Its address is read from standard input, so this rule is
        # still one exact command and no argument is left open.
        cmds.append(f"{INSTALLED_PATH} --wifi-listen --iface {MONITOR_IFACE} --channel {ch} --seconds {MONITOR_SECONDS} --only - --json")
    if listening:
        cmds.append(f"{INSTALLED_PATH} --wifi-listen --restore --iface {MONITOR_IFACE}")
    for band in (SURVEY_BANDS if listening else ()):
        for extra in ("", " --pcap"):
            cmds.append(f"{INSTALLED_PATH} --wifi-survey --iface {MONITOR_IFACE} --band {band} --seconds {MONITOR_SECONDS}{extra} --json")
    # Passive Bluetooth scan on the internal card: fixed adapter and duration.
    if listening:
        cmds.append(f"{INSTALLED_PATH} --bt-scan --adapter {BT_ADAPTER} --seconds {BT_SECONDS} --json")
    # Power profiles: CPU governor, frequency range and Wi-Fi power save only, nothing kept across a reboot.
    for profile in POWER_PROFILES:
        cmds.append(f"{INSTALLED_PATH} --power-profile {profile}")
        cmds.append(f"{INSTALLED_PATH} --power-profile {profile} --by rule")
    # Radio silence (#470): the GUI switch, one exact command each way.
    for state in ("on", "off"):
        cmds.append(f"{INSTALLED_PATH} --radio-silence {state} --json")
    cmds.append(f"{systemctl} enable meshtasticd")
    cmds.append(f"{systemctl} disable --now meshtasticd")
    cmds.append(f"{systemctl} poweroff")                       # the battery guard's safe shutdown (off by default)

    lines = [
        "# Managed by aiov2_ctl --setup-sudoers. Remove with --setup-sudoers --remove.",
        "# Lets the tray GUI change rails and services without a password prompt.",
        f"{user} ALL=(root) NOPASSWD: " + ", \\\n    ".join(cmds),
        "",
    ]
    return "\n".join(lines)


def setup_sudoers(remove=False, listening=True):
    if os.geteuid() != 0:
        print("This command requires sudo.")
        print("Run: sudo aiov2_ctl --setup-sudoers" + (" --remove" if remove else ""))
        return 1

    if remove:
        try:
            os.remove(SUDOERS_PATH)
            print(f"Removed {SUDOERS_PATH}")
        except FileNotFoundError:
            print("Nothing to remove.")
        return 0

    if not is_trusted_file(INSTALLED_PATH):
        print(f"{INSTALLED_PATH} must be installed and owned by root first.")
        print("Run: sudo python3 ./aiov2_ctl.py --install")
        return 1

    user = target_user()
    if not user or not _USERNAME_RE.match(user):
        print("Could not work out a safe username to grant. Run this with sudo from your own account.")
        return 1

    visudo = shutil.which("visudo", path=os.environ.get("PATH", "") + ":/usr/sbin:/sbin")
    if not visudo:
        print("visudo not found, so the rules cannot be validated. Nothing written.")
        return 1

    content = build_sudoers(user, listening)
    # Names containing '.' or '~' are ignored by sudo, so a half written temp
    # file in this directory can never take effect.
    fd, tmp = tempfile.mkstemp(prefix="aiov2_ctl.", dir="/etc/sudoers.d")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(content)
        os.chmod(tmp, 0o440)
        if subprocess.call([visudo, "-cf", tmp], stdout=subprocess.DEVNULL) != 0:
            print("Generated sudoers rules failed validation. Nothing written.")
            return 1
        os.replace(tmp, SUDOERS_PATH)
        tmp = None
    finally:
        if tmp and os.path.exists(tmp):
            os.remove(tmp)

    print(f"Installed {SUDOERS_PATH} for user '{user}'.")
    print("The tray can now change boot rails, boot device and the meshtasticd/readsb services without a password.")
    print("Remove it any time with: sudo aiov2_ctl --setup-sudoers --remove")
    return 0


WIFI_ACTIVE_SUDOERS_PATH = "/etc/sudoers.d/aiov2_ctl-wifi-active"


def build_wifi_active_sudoers(user):
    """A scoped rule so the enabled operator runs the gated active-radio command without a password prompt
    each time. It covers exactly the --wifi-active command path and nothing broader. It never weakens the
    per-run gate: the command itself still demands --authorised --target, the single-target rule, the SDR
    and battery checks and the run log. It is installed only when the wifi-active feature is enabled and is
    removed when it is disabled."""
    return "\n".join([
        "# Managed by aiov2_ctl: installed when the wifi-active feature is enabled, removed when it is",
        "# disabled. Lets the ops app run the gated active-radio command without a password prompt each",
        "# time. Every run still needs the per-run --authorised --target acknowledgement, the SDR and",
        "# battery checks and the log; this only removes the become-root-each-time step. Scoped to exactly",
        "# the --wifi-active command path.",
        f"{user} ALL=(root) NOPASSWD: {INSTALLED_PATH} --wifi-active *",
        "",
    ])


def setup_wifi_active_sudoers(remove=False):
    """Write or remove the scoped --wifi-active rule, modelled on setup_sudoers and validated with visudo."""
    if os.geteuid() != 0:
        print("This command requires sudo.")
        return 1
    if remove:
        try:
            os.remove(WIFI_ACTIVE_SUDOERS_PATH)
            print(f"Removed {WIFI_ACTIVE_SUDOERS_PATH}")
        except FileNotFoundError:
            print("Nothing to remove.")
        return 0
    if not is_trusted_file(INSTALLED_PATH):
        print(f"{INSTALLED_PATH} must be installed and owned by root first.")
        return 1
    user = target_user()
    if not user or not _USERNAME_RE.match(user):
        print("Could not work out a safe username to grant.")
        return 1
    visudo = shutil.which("visudo", path=os.environ.get("PATH", "") + ":/usr/sbin:/sbin")
    if not visudo:
        print("visudo not found, so the rule cannot be validated. Nothing written.")
        return 1
    content = build_wifi_active_sudoers(user)
    fd, tmp = tempfile.mkstemp(prefix="aiov2_ctl.", dir="/etc/sudoers.d")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(content)
        os.chmod(tmp, 0o440)
        if subprocess.call([visudo, "-cf", tmp], stdout=subprocess.DEVNULL) != 0:
            print("Generated rule failed validation. Nothing written.")
            return 1
        os.replace(tmp, WIFI_ACTIVE_SUDOERS_PATH)
        tmp = None
    finally:
        if tmp and os.path.exists(tmp):
            os.remove(tmp)
    print(f"Installed {WIFI_ACTIVE_SUDOERS_PATH} for user '{user}'.")
    return 0


def _wifi_active_sudoers_present(run=_run_text):
    """Whether the scoped --wifi-active rule is in place. Read directly as root, else asked of sudo -l."""
    if os.geteuid() == 0:
        try:
            with open(WIFI_ACTIVE_SUDOERS_PATH) as f:
                return "--wifi-active" in f.read()
        except OSError:
            return False
    rc, out, _ = run(["sudo", "-n", "-l"], timeout=20)
    return rc == 0 and "--wifi-active" in out


def update_self(confirmed=False, expected_target=None):
    if os.geteuid() == 0:
        print("Do not run --update with sudo.")
        print("Run: aiov2_ctl --update")
        return 1

    draw_header("Updating aiov2_ctl")

    meta = load_install_meta()
    if not meta or "repo_path" not in meta:
        print("No install metadata found.")
        print("Reinstall from the original git checkout.")
        return 1

    repo = os.path.realpath(meta["repo_path"])
    if not os.path.isdir(repo):
        print(f"Source repo not found: {repo}")
        print("Reinstall required.")
        return 1

    branch = update_branch(meta, get_git_branch(repo))
    print(f"Current branch: {branch}\n")

    # One update at a time on this checkout. Taken before the privileged lock the install takes, always in
    # that order, so two flows can never deadlock on them.
    try:
        checkout_lock = acquire_checkout_lock(repo)
    except AlreadyRunning as exc:
        print(str(exc))
        return 1
    try:
        return _update_self_locked(repo, branch, confirmed, expected_target)
    finally:
        release_lock(checkout_lock)


def _update_self_locked(repo, branch, confirmed, expected_target=None):
    require_signed = signed_updates_required()

    # The install step runs the new code as root, so look before pulling.
    print("Fetching…\n")
    try:
        target = fetch_update_target(repo, branch, timeout=60)
    except RuntimeError as exc:
        print(f"Could not fetch the update channel: {exc}")
        return 1

    if expected_target is not None and target != expected_target:
        print("The update target changed. Check for updates again before installing.")
        return 1

    incoming = f"HEAD..{target}"
    rc, log, _ = _run_text([*CHANGELOG_LOG, incoming], cwd=repo, timeout=60)
    if rc:
        print("Could not read the incoming changes. Nothing was installed.")
        return 1
    records = changelog_records(log)
    if not records:
        print("Nothing new to fetch.")
        state = pending_update()
        if state:
            pulled = state == "program"         # the new program is in the checkout and still has to be copied
            print("\n" + (PENDING_NOTICE if pulled else UNFINISHED_NOTICE).split("\n")[0])
            later = "aiov2_ctl --update --yes" if pulled else "sudo aiov2_ctl --install --yes"
            commit = None
            if pulled:
                # Nothing was fetched to look over, so what goes in as root is the checkout as it stands: it has
                # to be a signed commit (when that is required) with nothing changed on top, pinned by its SHA.
                rc, changed, _ = _run_text(["git", "status", "--porcelain", "--untracked-files=no"],
                                           cwd=repo, timeout=30)
                if rc:
                    print("Could not verify the checkout. Nothing was installed.")
                    return 1
                if changed.strip():
                    print("\nThe checkout has changes on top of its last commit, so it was not installed. "
                          "Put them aside (git stash) or commit them, then run: aiov2_ctl --update")
                    return 1
                # Only ever the resolved release, never HEAD: a checkout that has moved past the release holds
                # unreleased code, and installing the release under it would leave the update pending forever.
                head = _run_text(["git", "rev-parse", "--verify", "HEAD^{commit}"], cwd=repo, timeout=5)[1].strip()
                if head != target:
                    print("\nThe checkout is ahead of the latest release on this channel, so nothing was installed. "
                          "Move it back to the release, or wait for the next release, then run: aiov2_ctl --update")
                    return 1
                commit, reason = resolve_verified_commit(repo, target, require_signed)
                if reason:
                    print("\n" + reason)
                    return 1
            if not confirmed and "--yes" not in sys.argv:
                if not sys.stdin.isatty():
                    print(f"Finish the update with: {later}")
                    return 1
                resp = input("\nRun the installer now, as root, to finish the update? [y/N]: ")
                if resp.strip().lower() not in ("y", "yes"):
                    print(f"Left as it is. Finish it later with: {later.replace(' --yes', '')}")
                    return 0
            report_and_disable_mesh_autostart_if_default("Meshtastic boot config status:")
            return finish_update(two_steps=pulled, commit=commit)
        print("Already up to date.")
        return 0

    print(update_summary_line(len(changelog_lines(records)), pretty_date(records[0]["date"])))
    titles = change_titles(records)
    if titles:
        print("\nWhat is in this update:")
        for title in titles:
            print(f"  {title}")
    link = repo_changes_link(repo, target)
    if link:
        print(f"\nView the changes in the repository:\n  {link}")

    # Pin the exact commit that was reviewed, by its SHA, and verify its signature here, once. The signature
    # covers the whole repository: this tool, which runs as root, and the ops app, which does not. Everything
    # from here on works on that SHA, never on origin/<branch> again, so a ref that moves between now and the
    # install cannot slip a different tree in.
    commit, reason = resolve_verified_commit(repo, target, require_signed)
    if reason:
        print("\n" + reason)
        return 1
    if require_signed:
        print("\nSignature on %s (%s) verified." % (branch, commit[:12]))

    if not confirmed and "--yes" not in sys.argv:
        if not sys.stdin.isatty():
            print("\nNot interactive. Re-run with --yes to apply these changes as root.")
            return 1
        resp = input("\nThis will run the new code as root to install it. Continue? [y/N]: ")
        if resp.strip().lower() not in ("y", "yes"):
            print("Update cancelled.")
            return 0

    # Move the checkout to exactly that commit, with the objects already fetched, so there is no second
    # network step. A fast-forward only: if the checkout has gone its own way or carries local changes, refuse
    # and leave it exactly as it is. Never reset, clean or overwrite the user's checkout.
    print("\nMoving the checkout to the reviewed commit…\n")
    if not run_cmd(["git", "merge", "--ff-only", commit], cwd=repo):
        print("The checkout could not be fast-forwarded to the reviewed commit, so nothing was changed. "
              "It has local commits or changes of its own. Sort those out, then run: aiov2_ctl --update")
        return 1

    print("\nReinstalling updated version…\n")

    report_and_disable_mesh_autostart_if_default("Meshtastic boot config status:")

    # Root is only used for the install; the user has just reviewed the changes.
    return finish_update(two_steps=True, commit=commit)

def check_update_interactive():
    """Check for updates, show diff, and prompt user to update."""
    draw_header("Checking for updates")

    meta = load_install_meta()
    if not meta or "repo_path" not in meta:
        print("No install metadata found.")
        print("Reinstall from the original git checkout.")
        return 1

    repo = os.path.realpath(meta["repo_path"])
    if not os.path.isdir(repo):
        print(f"Source repo not found: {repo}")
        print("Reinstall required.")
        return 1

    branch = update_branch(meta, get_git_branch(repo))
    print(f"Repository: {repo}")
    print(f"Branch: {branch}\n")

    print("Fetching latest changes...\n")
    try:
        target = fetch_update_target(repo, branch, timeout=10)
    except Exception as e:
        print(f"Failed to fetch updates: {e}")
        return 1

    # What is waiting, read as a readable changelog rather than raw merge subjects.
    try:
        records = changelog_records(subprocess.check_output(
            [*CHANGELOG_LOG, f"HEAD..{target}"], cwd=repo, text=True))
    except Exception:
        print("Could not determine update status.")
        return 1

    if not records:
        print("Already up to date.")
        return 0

    print(update_summary_line(len(changelog_lines(records)), pretty_date(records[0]["date"])))
    titles = change_titles(records)
    if titles:
        print("\nWhat is in this update:")
        for title in titles:
            print(f"  {title}")
    link = repo_changes_link(repo, target)
    if link:
        print(f"\nView the changes in the repository:\n  {link}")

    response = input("\nUpdate now? [Y/n]: ").strip().lower()

    if response in ("", "y", "yes"):
        print("\nStarting update...\n")
        return update_self(confirmed=True, expected_target=target)
    else:
        print("\nUpdate cancelled.")
        return 0


def check_update_available(repo):
    """Quick check if updates are available (used by GUI)."""
    try:
        branch = update_branch(load_install_meta(), get_git_branch(repo) if repo else None)

        if not repo:
            return False
        target = fetch_update_target(repo, branch, timeout=5)
        incoming = subprocess.check_output(
            ["git", "rev-list", "--max-count=1", f"HEAD..{target}"],
            cwd=repo, text=True, timeout=5,
        )
        return bool(incoming.strip())
    except Exception:
        return False

# ==============================
# Entrypoint
# ==============================
# ---- power tools: --power-report, --power-profile and --benchmark
#
# Every reader takes the file system root and the command runner as parameters, so the tests run them against a
# temporary folder and a fake runner. Nothing here contacts the network, switches a rail or changes anything at
# boot. A reading that cannot be taken is None and is shown as "not available on this unit".

PT_NA = "not available on this unit"
PT_CPUFREQ = "/sys/devices/system/cpu/cpufreq"
PT_THERMAL = "/sys/class/thermal/thermal_zone0/temp"
PT_BACKLIGHT = "/sys/class/backlight"
PT_SUPPLIES = "/sys/class/power_supply"
PT_NET = "/sys/class/net"
PT_BLUETOOTH = "/sys/class/bluetooth"
PT_MEMINFO = "/proc/meminfo"
PT_SWAPPINESS = "/proc/sys/vm/swappiness"
PT_AUTOSUSPEND = "/sys/module/usbcore/parameters/autosuspend"
PT_IW_PLACES = ("/usr/sbin/iw", "/sbin/iw", "/usr/bin/iw")
POWER_PROFILES = ("performance", "balanced", "battery")
PROFILE_NOT_KEPT = "This lasts until the next reboot: nothing is written to the boot configuration."

# Services that are optional on a handheld: (name shown, units to check, what it is for, stop and disable command).
OPTIONAL_SERVICES = (
    ("docker", ("docker.service",), "Runs Docker containers. Nothing in AIO v2 needs it.",
     "sudo systemctl disable --now docker.service docker.socket"),
    ("containerd", ("containerd.service",), "The container runtime under Docker. Only needed with Docker.",
     "sudo systemctl disable --now containerd.service"),
    ("cups", ("cups.service",), "The printing system. Only needed if you print from the uConsole.",
     "sudo systemctl disable --now cups.service cups.socket cups.path"),
    ("cups-browsed", ("cups-browsed.service",), "Looks for network printers. Only needed if you print.",
     "sudo systemctl disable --now cups-browsed.service"),
    ("snapd", ("snapd.service",), "The Snap package service. Only needed if you install Snap packages.",
     "sudo systemctl disable --now snapd.service snapd.socket"),
    ("lighttpd", ("lighttpd.service",), "A web server, here usually for the tar1090 aircraft map.",
     "sudo systemctl disable --now lighttpd.service"),
    ("tar1090", ("tar1090.service",), "The aircraft map web page for readsb. Only needed while you track aircraft.",
     "sudo systemctl disable --now tar1090.service"),
    ("ModemManager", ("ModemManager.service",), "Drives mobile data modems. Only needed with a 4G modem fitted.",
     "sudo systemctl disable --now ModemManager.service"),
    ("rpcbind", ("rpcbind.service",), "Needed for NFS network file shares. Not needed otherwise.",
     "sudo systemctl disable --now rpcbind.service rpcbind.socket"),
    ("nfs-blkmap", ("nfs-blkmap.service",), "Part of NFS (pNFS block layout). Not needed without NFS.",
     "sudo systemctl disable --now nfs-blkmap.service"),
    ("avahi-daemon", ("avahi-daemon.service",), "Announces this machine on the local network (name.local).",
     "sudo systemctl disable --now avahi-daemon.service avahi-daemon.socket"),
)

THROTTLE_BITS = (
    (0, "under-voltage now", "Under-voltage right now"),
    (1, "frequency capped now", "CPU frequency capped right now"),
    (2, "throttled now", "Throttled right now"),
    (3, "soft temperature limit now", "Soft temperature limit active right now"),
    (16, "under-voltage has happened", "Under-voltage has happened since boot"),
    (17, "frequency capped has happened", "CPU frequency has been capped since boot"),
    (18, "throttled has happened", "Throttled since boot"),
    (19, "soft temperature limit has happened", "Soft temperature limit has been reached since boot"),
)


def _pt_path(root, path):
    return os.path.join(root, path.lstrip("/")) if root else path


def _pt_text(root, path):
    try:
        with open(_pt_path(root, path)) as f:
            return f.read().strip()
    except (OSError, UnicodeDecodeError):
        return None


def _pt_int(root, path):
    text = _pt_text(root, path)
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def _pt_listdir(root, path):
    try:
        return sorted(os.listdir(_pt_path(root, path)))
    except OSError:
        return []


def pt_run(cmd, timeout=10):
    """(returncode, stdout) of a command, or (None, '') when it is not there or fails to start."""
    try:
        r = subprocess.run(cmd, text=True, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None, ""
    return r.returncode, r.stdout or ""


def read_cpu(root=""):
    """The CPU frequency policy: governor, the range it may use, where it is now. None for what is missing."""
    policies = [p for p in _pt_listdir(root, PT_CPUFREQ) if p.startswith("policy")]
    base = f"{PT_CPUFREQ}/{policies[0]}" if policies else f"{PT_CPUFREQ}/policy0"
    govs = _pt_text(root, f"{base}/scaling_available_governors")
    return {
        "policies": policies,
        "governor": _pt_text(root, f"{base}/scaling_governor"),
        "governors": govs.split() if govs else [],
        "min_khz": _pt_int(root, f"{base}/scaling_min_freq"),
        "max_khz": _pt_int(root, f"{base}/scaling_max_freq"),
        "cur_khz": _pt_int(root, f"{base}/scaling_cur_freq"),
        "hw_min_khz": _pt_int(root, f"{base}/cpuinfo_min_freq"),
        "hw_max_khz": _pt_int(root, f"{base}/cpuinfo_max_freq"),
        "cores": os.cpu_count(),
    }


def read_temperature(root="", runner=pt_run):
    """The SoC temperature in degrees C, from the thermal zone or vcgencmd, or None."""
    milli = _pt_int(root, PT_THERMAL)
    if milli is not None:
        return round(milli / 1000.0, 1)
    rc, out = runner(["vcgencmd", "measure_temp"])
    m = re.search(r"temp=([0-9.]+)", out or "") if rc == 0 else None
    return float(m.group(1)) if m else None


def read_throttled(runner=pt_run):
    """The firmware's throttle flags as an int, or None when vcgencmd is not there."""
    rc, out = runner(["vcgencmd", "get_throttled"])
    m = re.search(r"throttled=(0x[0-9a-fA-F]+)", out or "") if rc == 0 else None
    return int(m.group(1), 16) if m else None



def firmware_power_flags(value):
    return {
        "undervoltage_now": None if value is None else bool(value & 1),
        "undervoltage_since_boot": None if value is None else bool(value & (1 << 16)),
    }


def print_firmware_power(value):
    flags = firmware_power_flags(value)
    if value is None:
        print("Pi under-voltage: unavailable")
    else:
        print("Pi under-voltage: " + ("YES" if flags["undervoltage_now"] else "no")
              + " (since boot: " + ("YES" if flags["undervoltage_since_boot"] else "no") + ")")


def decode_throttled(value):
    """[{bit, key, text, set}] for every flag the firmware reports, set or not. [] when there is no value."""
    if value is None:
        return []
    return [{"bit": bit, "key": key, "text": text, "set": bool(value & (1 << bit))} for bit, key, text in THROTTLE_BITS]


def _pt_supply(root, kinds, prefer=()):
    names = _pt_listdir(root, PT_SUPPLIES)
    for name in list(prefer) + names:
        if name in names and _pt_text(root, f"{PT_SUPPLIES}/{name}/type") in kinds:
            return name
    return None



def configured_supply(key, config):
    """Overrides are sysfs entry names, never arbitrary filesystem paths."""
    value = config.get(key) if isinstance(config, dict) else None
    if value is None and isinstance(config, dict):
        supplies = config.get("power_supplies")
        if isinstance(supplies, dict):
            value = supplies.get(key.removesuffix("_supply"))
    if isinstance(value, str) and value not in ("", ".", "..") and "/" not in value and "\x00" not in value:
        return value
    return None


def battery_supply(root="", config=None):
    config = load_system_config() if config is None else config
    override = configured_supply("battery_supply", config)
    if override:
        return override
    name = _pt_supply(root, ("Battery",), (BATTERY_SUPPLY,))
    if name is None and BATTERY_SUPPLY in _pt_listdir(root, PT_SUPPLIES):
        if _pt_text(root, f"{PT_SUPPLIES}/{BATTERY_SUPPLY}/type") is None:
            return BATTERY_SUPPLY
    return name


def battery_path():
    # Retain the legacy path for older kernels without a typed supply.
    return f"{PT_SUPPLIES}/{battery_supply() or BATTERY_SUPPLY}"


def charger_state(root="", config=None):
    config = load_system_config() if config is None else config
    override = configured_supply("ac_supply", config)
    names = [override] if override else [
        name for name in _pt_listdir(root, PT_SUPPLIES)
        if (_pt_text(root, f"{PT_SUPPLIES}/{name}/type") or "").startswith(("USB", "Mains"))
    ]
    if not names and not override:
        names = [AC_SUPPLY]
    readings = {name: _pt_int(root, f"{PT_SUPPLIES}/{name}/online") for name in names}
    online = [name for name, value in readings.items() if value == 1]
    state = True if online else False if all(value == 0 for value in readings.values()) else None
    return state, online, names


def wear_percent(full, design):
    """How much of its design capacity the battery has lost, as a whole percent, or None."""
    if not full or not design or design <= 0:
        return None
    return max(0, round(100 - 100.0 * full / design))


def current_direction(status, amps):
    """'out' (the battery is being drained), 'in' (being charged) or None, from the status or else the sign."""
    status = (status or "").lower()
    if status == "discharging":
        return "out"
    if status == "charging":
        return "in"
    if amps:
        return "out" if amps < 0 else "in"
    return None


def amps_text(bat):
    if bat.get("amps") is None:
        return PT_NA
    return f"{bat['amps']:.2f} A" + (f" {bat['direction']}" if bat.get("direction") else "")


def input_limit_text(bat):
    if bat.get("charger_online") is False:
        return "not available while no charger is connected"
    return _na(None if bat.get("input_limit_a") is None else abs(bat["input_limit_a"]), "{:.2f} A")


def read_battery(root=""):
    """Battery and charger readings in plain units (V, A, W, Wh). None for any that cannot be read."""
    name = battery_supply(root)
    out = {"present": bool(name and name in _pt_listdir(root, PT_SUPPLIES)), "name": name}
    if out["present"]:
        b = f"{PT_SUPPLIES}/{name}"
        scale = lambda key, div: (lambda v: None if v is None else round(v / div, 3))(_pt_int(root, f"{b}/{key}"))
        out.update({
            "percent": _pt_int(root, f"{b}/capacity"),
            "volts": scale("voltage_now", 1e6),
            "amps": scale("current_now", 1e6),
            "watts": scale("power_now", 1e6),
            "status": _pt_text(root, f"{b}/status"),
            "health": _pt_text(root, f"{b}/health"),
            "charge_limit_a": scale("constant_charge_current", 1e6),
            "charge_limit_max_a": scale("constant_charge_current_max", 1e6),
            "full_wh": scale("energy_full", 1e6),
            "design_wh": scale("energy_full_design", 1e6),
        })
        # Some gauges (the AXP228 among them) leave power_now at 0: work it out from volts and amps instead.
        if not out["watts"] and out["volts"] is not None and out["amps"] is not None:
            out["watts"] = round(abs(out["volts"] * out["amps"]), 3)
        elif out["watts"] is not None:
            out["watts"] = abs(out["watts"])
        out["direction"] = current_direction(out["status"], out["amps"])
        if out["amps"] is not None:
            out["amps"] = abs(out["amps"])
        out["wear_percent"] = wear_percent(out["full_wh"], out["design_wh"])
    state, online, _ = charger_state(root)
    input_limit = None
    for sup in online:
        limit = _pt_int(root, f"{PT_SUPPLIES}/{sup}/input_current_limit")
        if limit is not None and limit >= 0:
            input_limit = round(limit / 1e6, 3)
            break
    out["charger_online"] = state
    out["chargers"] = online
    out["input_limit_a"] = input_limit
    status = (out.get("status") or "").lower()
    out["charging"] = None if not out.get("status") else status == "charging"
    out["on_battery"] = (status == "discharging") if out.get("status") else (
        None if out["charger_online"] is None else not out["charger_online"])
    return out


def read_backlight(root=""):
    for name in _pt_listdir(root, PT_BACKLIGHT):
        level = _pt_int(root, f"{PT_BACKLIGHT}/{name}/brightness")
        top = _pt_int(root, f"{PT_BACKLIGHT}/{name}/max_brightness")
        if level is not None:
            return {"name": name, "level": level, "max": top}
    return None


def wifi_iface(root=""):
    """The first wireless interface (wlan0 on the uConsole), or None."""
    for name in _pt_listdir(root, PT_NET):
        if os.path.isdir(_pt_path(root, f"{PT_NET}/{name}/wireless")):
            return name
    return None


def iw_path(exists=os.path.exists):
    found = shutil.which("iw")
    if found:
        return found
    for place in PT_IW_PLACES:
        if exists(place):
            return place
    return None


def read_wifi_powersave(iface, runner=pt_run, iw=None):
    """True, False, or None when there is no Wi-Fi or no iw."""
    iw = iw or iw_path()
    if not iface or not iw:
        return None
    rc, out = runner([iw, "dev", iface, "get", "power_save"])
    m = re.search(r"Power save:\s*(on|off)", out or "", re.I) if rc == 0 else None
    return None if not m else m.group(1).lower() == "on"


def services_active(units, runner=pt_run):
    """{unit: True/False} from one `systemctl is-active`, or None when systemctl is not there."""
    if not units:
        return {}
    rc, out = runner(["systemctl", "is-active", *units])
    lines = (out or "").split()
    if rc is None or len(lines) != len(units):
        return None
    return {u: s == "active" for u, s in zip(units, lines)}


def read_bluetooth(root="", runner=pt_run, active=None):
    """{'adapter': bool, 'service': True/False/None}."""
    adapter = any(n.startswith("hci") for n in _pt_listdir(root, PT_BLUETOOTH))
    if active is None:
        got = services_active(["bluetooth.service"], runner)
        active = None if got is None else got["bluetooth.service"]
    return {"adapter": adapter, "service": active}


def read_memory(root=""):
    text = _pt_text(root, PT_MEMINFO)
    if not text:
        return None
    vals = {}
    for line in text.splitlines():
        m = re.match(r"(\w+):\s+(\d+)", line)
        if m:
            vals[m.group(1)] = int(m.group(2))
    mb = lambda k: None if k not in vals else round(vals[k] / 1024)
    return {"total_mb": mb("MemTotal"), "available_mb": mb("MemAvailable"), "swap_total_mb": mb("SwapTotal"),
            "swap_free_mb": mb("SwapFree"), "swappiness": _pt_int(root, PT_SWAPPINESS),
            "usb_autosuspend_s": _pt_int(root, PT_AUTOSUSPEND)}


def read_rails():
    """The four AIO rails, read the same way --status reads them, or None if they cannot be read."""
    try:
        return {name: ("on" if GpioController.get_pin_state(pin)[0] else "off") for name, pin in GPIO_MAP.items()}
    except Exception:
        return None


def power_report(root="", runner=pt_run, rails_reader=read_rails, iw=None):
    """Everything --power-report shows, as plain data. Read only."""
    cpu = read_cpu(root)
    throttled = read_throttled(runner)
    iface = wifi_iface(root)
    units = [u for _, us, _, _ in OPTIONAL_SERVICES for u in us]
    states = services_active(units + ["bluetooth.service"], runner)
    running = None
    if states is not None:
        running = [{"name": n, "what": what, "command": cmd} for n, us, what, cmd in OPTIONAL_SERVICES
                   if any(states.get(u) for u in us)]
    report = {
        "cpu": cpu,
        "temperature_c": read_temperature(root, runner),
        "throttled": None if throttled is None else hex(throttled),
        "throttle_flags": decode_throttled(throttled),
        "battery": read_battery(root),
        "backlight": read_backlight(root),
        "wifi": {"iface": iface, "power_save": read_wifi_powersave(iface, runner, iw)},
        "bluetooth": read_bluetooth(root, runner, None if states is None else states.get("bluetooth.service")),
        "rails": rails_reader() if rails_reader else None,
        "memory": read_memory(root),
        "services": running,
    }
    report["profile"] = match_profile(report)
    report["findings"] = power_findings(report)
    return report


def _mhz(khz):
    return PT_NA if khz is None else f"{khz // 1000} MHz"


def _na(value, fmt="{}"):
    return PT_NA if value is None else fmt.format(value)


def power_findings(report):
    """Plain suggestions about what is costing battery or performance right now. Never an action."""
    out = []
    cpu = report.get("cpu") or {}
    bat = report.get("battery") or {}
    on_battery = bat.get("on_battery") is True
    flags = {f["key"]: f["set"] for f in report.get("throttle_flags") or []}
    if flags.get("under-voltage now"):
        out.append("The supply is too weak right now (under-voltage). Use a stronger charger or a shorter cable, "
                   "or check the battery contacts.")
    elif flags.get("under-voltage has happened"):
        out.append("Under-voltage has happened since boot. If it keeps happening, try a stronger charger or check "
                   "the battery contacts.")
    if flags.get("throttled now") or flags.get("frequency capped now"):
        out.append("The firmware is holding the CPU back right now. Check the temperature and the supply.")
    elif flags.get("throttled has happened") or flags.get("frequency capped has happened"):
        out.append("The CPU has been throttled or capped since boot, so benchmarks may read low. A cooler case or "
                   "the battery profile reduces it.")
    temp = report.get("temperature_c")
    if temp is not None and temp >= 80:
        out.append(f"The CPU is hot ({temp:.0f} C). It will slow itself down; the battery or balanced profile "
                   "runs cooler.")
    if on_battery and cpu.get("governor") == "performance":
        out.append("The CPU governor is 'performance' on battery: it holds the top frequency and costs battery. "
                   "'aiov2_ctl --power-profile balanced' saves power.")
    if cpu.get("max_khz") and cpu.get("hw_max_khz") and cpu["max_khz"] < cpu["hw_max_khz"]:
        out.append(f"The CPU is limited to {_mhz(cpu['max_khz'])} of {_mhz(cpu['hw_max_khz'])}. That saves "
                   "power but costs speed; a profile puts the full range back.")
    wifi = report.get("wifi") or {}
    if on_battery and wifi.get("power_save") is False:
        out.append(f"Wi-Fi power save is off on {wifi.get('iface')}. On battery the battery profile turns it on.")
    light = report.get("backlight") or {}
    if on_battery and light.get("max") and light.get("level") == light["max"]:
        out.append("The screen is at full brightness on battery. A step or two down saves noticeable power.")
    bt = report.get("bluetooth") or {}
    if on_battery and bt.get("service"):
        out.append("Bluetooth is on. If you are not using it, 'sudo systemctl stop bluetooth' saves a little.")
    rails = report.get("rails") or {}
    on_rails = [r for r, s in rails.items() if s == "on"]
    if on_battery and on_rails:
        out.append(f"These AIO rails are on and draw power: {', '.join(on_rails)}. Turn them off when you are "
                   "not using them.")
    services = report.get("services") or []
    if len(services) == 1:
        out.append(f"{services[0]['name']} is running and nothing in AIO v2 needs it. It costs memory and some "
                   "power. The list above has the command to stop it.")
    elif services:
        out.append(f"{len(services)} optional services are running: {', '.join(s['name'] for s in services)}. "
                   "They cost memory and some power. The list above has the command to stop each.")
    if bat.get("wear_percent") is not None and bat["wear_percent"] >= 20:
        out.append(f"The battery holds {100 - bat['wear_percent']}% of its design capacity. Run times will be "
                   "shorter than when it was new.")
    mem = report.get("memory") or {}
    if mem.get("total_mb") and mem.get("available_mb") is not None and mem["available_mb"] < mem["total_mb"] * 0.1:
        out.append("Less than a tenth of the memory is free, so the system may be swapping and feel slow.")
    if not out:
        out.append("Nothing obvious is costing battery or performance right now.")
    return out


def profile_plan(name, cpu, wifi_present=False):
    """(settings, error). settings: governor, min_khz, max_khz and wifi_power_save (on for battery, off for the
    others, None on a unit where it cannot be read or set, which is then left alone)."""
    if name not in POWER_PROFILES:
        return None, f"Unknown profile '{name}'. Use one of: {', '.join(POWER_PROFILES)}."
    govs = (cpu or {}).get("governors") or []
    if not govs or not (cpu or {}).get("policies"):
        return None, f"CPU frequency control is {PT_NA}."
    if name == "performance":
        gov = "performance"
    elif name == "battery":
        gov = "powersave"
    else:
        gov = "ondemand" if "ondemand" in govs else "schedutil" if "schedutil" in govs else None
    if gov not in govs:
        return None, (f"This unit has no '{gov or 'ondemand or schedutil'}' CPU governor (it has: "
                      f"{', '.join(govs)}). Nothing was changed.")
    if cpu.get("hw_min_khz") is None or cpu.get("hw_max_khz") is None:
        return None, f"The CPU frequency range is {PT_NA}. Nothing was changed."
    return {"governor": gov, "min_khz": cpu["hw_min_khz"], "max_khz": cpu["hw_max_khz"],
            "wifi_power_save": (name == "battery") if wifi_present else None}, None


def profile_differences(name, report):
    """What in the current state differs from a profile, as plain lines ([] means it matches)."""
    cpu = report.get("cpu") or {}
    wifi = report.get("wifi") or {}
    # Wi-Fi power save only counts where it can be read; otherwise the profile is judged on the CPU alone.
    plan, err = profile_plan(name, cpu, wifi.get("power_save") is not None)
    if err:
        return [err]
    diffs = []
    if cpu.get("governor") != plan["governor"]:
        diffs.append(f"governor is {cpu.get('governor') or PT_NA}, {name} uses {plan['governor']}")
    if cpu.get("min_khz") != plan["min_khz"]:
        diffs.append(f"lowest frequency is {_mhz(cpu.get('min_khz'))}, {name} uses {_mhz(plan['min_khz'])}")
    if cpu.get("max_khz") != plan["max_khz"]:
        diffs.append(f"highest frequency is {_mhz(cpu.get('max_khz'))}, {name} uses {_mhz(plan['max_khz'])}")
    want = plan["wifi_power_save"]
    if want is not None and wifi.get("power_save") is not want:
        diffs.append(f"Wi-Fi power save is {_pt_on_off(wifi.get('power_save'))}, {name} turns it "
                     f"{'on' if want else 'off'}")
    return diffs


def match_profile(report):
    """{'name': profile or 'custom' or None, 'differs': [...]} for the current state."""
    cpu = report.get("cpu") or {}
    if not cpu.get("governors") or not cpu.get("policies"):
        return {"name": None, "differs": [f"CPU frequency control is {PT_NA}"]}
    for name in POWER_PROFILES:
        if not profile_differences(name, report):
            return {"name": name, "differs": []}
    closest = {"performance": "performance", "powersave": "battery"}.get(cpu.get("governor"), "balanced")
    return {"name": "custom", "closest": closest, "differs": profile_differences(closest, report)}


def _pt_write(path, text):
    with open(path, "w") as f:
        f.write(text)


def apply_profile(name, root="", runner=pt_run, writer=_pt_write, iw=None):
    """Apply a profile now. (code, changed lines, problems). Only the CPU policy and Wi-Fi power save are touched."""
    cpu = read_cpu(root)
    iface = wifi_iface(root)
    iw = iw or iw_path()
    wifi_now = read_wifi_powersave(iface, runner, iw)
    plan, err = profile_plan(name, cpu, wifi_now is not None)
    if err:
        return 1, [], [err]
    changed, problems = [], []
    for policy in cpu["policies"]:
        base = f"{PT_CPUFREQ}/{policy}"
        # Widen first (max up, then min down), so no write is refused for crossing the other limit.
        for key, value in (("scaling_governor", plan["governor"]), ("scaling_max_freq", str(plan["max_khz"])),
                           ("scaling_min_freq", str(plan["min_khz"]))):
            path = _pt_path(root, f"{base}/{key}")
            before = _pt_text(root, f"{base}/{key}")
            if before == value:
                continue
            try:
                writer(path, value)
                changed.append(f"{policy} {key}: {before} -> {value}")
            except OSError as e:
                problems.append(f"Could not set {policy} {key} to {value}: {e.strerror or e}")
    want = plan["wifi_power_save"]
    if want is None:
        changed.append("Left alone: Wi-Fi power save (" + ("no Wi-Fi" if not iface else "iw cannot read it" if iw
                                                            else "iw is not installed") + " on this unit).")
    elif wifi_now is not want:
        word = "on" if want else "off"
        rc, _ = runner([iw, "dev", iface, "set", "power_save", word])
        if rc == 0:
            changed.append(f"Wi-Fi power save on {iface}: {_pt_on_off(wifi_now)} -> {word}")
        else:
            problems.append(f"Could not turn Wi-Fi power save {word} for {iface}.")
    return (1 if problems else 0), changed, problems


def _pt_on_off(value):
    return PT_NA if value is None else ("on" if value else "off")


def power_report_text(report):
    """The report as plain text lines, for the terminal and the app's Copy report."""
    cpu, bat = report.get("cpu") or {}, report.get("battery") or {}
    L = ["AIO v2 power report", "==================="]
    L.append("CPU")
    L.append(f"  Governor:            {_na(cpu.get('governor'))}")
    L.append(f"  Available governors: {' '.join(cpu.get('governors') or []) or PT_NA}")
    L.append(f"  Frequency now:       {_mhz(cpu.get('cur_khz'))}")
    L.append(f"  Allowed range:       {_mhz(cpu.get('min_khz'))} to {_mhz(cpu.get('max_khz'))}")
    L.append(f"  Hardware range:      {_mhz(cpu.get('hw_min_khz'))} to {_mhz(cpu.get('hw_max_khz'))}")
    L.append(f"  Cores:               {_na(cpu.get('cores'))}")
    prof = report.get("profile") or {}
    L.append(f"  Profile:             {prof.get('name') or PT_NA}"
             + (f" ({'; '.join(prof['differs'])})" if prof.get("name") == "custom" and prof.get("differs") else ""))
    L.append(f"Temperature:           {_na(report.get('temperature_c'), '{:.1f} C')}")
    L.append(f"Firmware throttle:     {_na(report.get('throttled'))}")
    for f in report.get("throttle_flags") or []:
        L.append(f"  {'YES' if f['set'] else 'no ':<4}{f['text']}")
    L.append("Battery and charger")
    if not bat.get("present"):
        L.append(f"  Battery:             {PT_NA}")
    else:
        L.append(f"  Charge:              {_na(bat.get('percent'), '{}%')}")
        L.append(f"  Status:              {_na(bat.get('status'))}")
        L.append(f"  Voltage:             {_na(bat.get('volts'), '{:.2f} V')}")
        L.append(f"  Current:             {amps_text(bat)}")
        L.append(f"  Power:               {_na(bat.get('watts'), '{:.2f} W')}")
        L.append(f"  Health:              {_na(bat.get('health'))}")
        L.append(f"  Charge current limit:{_na(bat.get('charge_limit_a'), ' {:.2f} A')}"
                 + (f" (most {bat['charge_limit_max_a']:.2f} A)" if bat.get("charge_limit_max_a") else ""))
        cap = (f"{bat['full_wh']:.1f} Wh of {bat['design_wh']:.1f} Wh design, {bat['wear_percent']}% worn"
               if bat.get("wear_percent") is not None else PT_NA)
        L.append(f"  Capacity:            {cap}")
    charger = bat.get("charger_online")
    L.append(f"  Charger connected:   {PT_NA if charger is None else ('yes' if charger else 'no')}")
    L.append(f"  Input current limit: {input_limit_text(bat)}")
    light = report.get("backlight")
    L.append(f"Display brightness:    {PT_NA if not light else str(light['level']) + ' of ' + _na(light.get('max'))}")
    wifi = report.get("wifi") or {}
    L.append(f"Wi-Fi power save:      {_pt_on_off(wifi.get('power_save'))}"
             + (f" ({wifi['iface']})" if wifi.get("iface") else ""))
    bt = report.get("bluetooth") or {}
    L.append(f"Bluetooth:             {_pt_on_off(bt.get('service'))}"
             + ("" if bt.get("adapter") else " (no adapter found)"))
    rails = report.get("rails")
    L.append(f"AIO rails:             {PT_NA if not rails else '  '.join(f'{k} {v}' for k, v in rails.items())}")
    mem = report.get("memory") or {}
    if mem.get("total_mb") is None:
        L.append(f"Memory:                {PT_NA}")
    else:
        L.append(f"Memory:                {_na(mem.get('available_mb'))} MB free of {mem['total_mb']} MB")
        swap = (f"{mem['swap_total_mb'] - mem['swap_free_mb']} MB used of {mem['swap_total_mb']} MB"
                if mem.get("swap_total_mb") is not None and mem.get("swap_free_mb") is not None else PT_NA)
        L.append(f"Swap:                  {swap}, swappiness {_na(mem.get('swappiness'))}")
        L.append(f"USB autosuspend:       {_na(mem.get('usb_autosuspend_s'), '{} s')}")
    L.append("Optional services running")
    services = report.get("services")
    if services is None:
        L.append(f"  {PT_NA} (no systemctl)")
    elif not services:
        L.append("  none of the usual optional ones")
    for s in services or []:
        L.append(f"  {s['name']}: {s['what']}")
        L.append(f"    to stop and disable: {s['command']}")
    L.append("Findings (suggestions only, nothing has been changed)")
    for line in report.get("findings") or []:
        L.append(f"  - {line}")
    return L


def power_report_command(args, report_fn=power_report):
    report = report_fn()
    if "--json" in args:
        print(json.dumps(report, indent=2))
    else:
        print("\n".join(power_report_text(report)))
    return 0


def power_profile_command(args, euid=None, report_fn=None, apply_fn=apply_profile, rule_path=None,
                          last_path=None, source_fn=None):
    args = list(args)
    by = "hand"
    if "--by" in args:
        at = args.index("--by")
        by = args[at + 1] if at + 1 < len(args) else ""
        del args[at:at + 2]
    what = (args[0].lower() if args else "status")
    if what not in ("status",) + POWER_PROFILES or by not in ("hand", "rule") or len(args) > 1:
        print("Usage: aiov2_ctl --power-profile [status|performance|balanced|battery]")
        return 1
    if what == "status":
        prof = match_profile((report_fn or power_report_light)())
        if prof["name"] is None:
            print("Profile: " + "; ".join(prof["differs"]))
        elif prof["name"] == "custom":
            print(f"Profile: custom (closest is {prof['closest']}: " + "; ".join(prof["differs"]) + ")")
        else:
            print(f"Profile: {prof['name']}")
        rule = read_power_auto(rule_path)
        print(f"Automatic rule: {'on' if rule['enabled'] else 'off'} (on battery {rule['battery']}, "
              f"on charge {rule['charging']}; see aiov2_ctl --power-auto status)")
        return 0
    euid = os.geteuid() if euid is None else euid
    if euid != 0:
        print("This command requires sudo.")
        print(f"Run: sudo aiov2_ctl --power-profile {what}")
        return 1
    code, changed, problems = apply_fn(what)
    if code == 0:
        write_power_last(what, by, (source_fn or read_power_source)(), last_path or POWER_LAST_PATH)
    for line in changed:
        print(line if line.startswith("Left alone:") else "Changed: " + line)
    if not [c for c in changed if not c.startswith("Left alone:")] and not problems:
        print(f"Already on the {what} profile; nothing changed.")
    for line in problems:
        print("Problem: " + line)
    print(("Applied the " + what + " profile. " if code == 0 else "The profile was not fully applied. ")
          + PROFILE_NOT_KEPT)
    return code


# ---- benchmark

BENCH_WORK = 45_000_000          # loop steps per core: about five seconds on a Pi 5 at 2.4 GHz
BENCH_MEM_MB = 64
BENCH_MEM_ROUNDS = 64
BENCH_DISK_MB = 128
BENCH_DISK_MIN_FREE = 1 << 30
BENCH_HISTORY_KEEP = 50
BENCH_TESTS = ("cpu", "memory", "disk")


def bench_work(n):
    """The fixed CPU workload: integer sums and remainders, the same on every unit."""
    s = 0
    for i in range(n):
        s = (s + i * i) % 1000003
    return s


def bench_state_dir(environ=None):
    env = os.environ if environ is None else environ
    base = env.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "aiov2_ctl")


def bench_cache_dir(environ=None):
    env = os.environ if environ is None else environ
    return env.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")


def bench_context(root="", runner=pt_run):
    """What the device was doing at one moment: for the before and after of each test."""
    cpu = read_cpu(root)
    bat = read_battery(root)
    flags = read_throttled(runner)
    return {"temperature_c": read_temperature(root, runner), "cur_khz": cpu.get("cur_khz"),
            "governor": cpu.get("governor"), "throttled": None if flags is None else hex(flags),
            "battery_watts": bat.get("watts") if bat.get("on_battery") else None}


def parse_openssl_speed(text):
    """sha256 throughput in MB/s at the largest block size from `openssl speed`, or None."""
    for line in (text or "").splitlines():
        if line.startswith("sha256"):
            vals = re.findall(r"([0-9.]+)k", line)
            if vals:
                return round(float(vals[-1]) / 1000.0, 1)
    return None


def bench_cpu(work=BENCH_WORK, cores=None, clock=time.monotonic, runner=pt_run, which=shutil.which):
    import multiprocessing
    cores = cores or os.cpu_count() or 1
    t = clock()
    bench_work(work)
    single = clock() - t
    t = clock()
    with multiprocessing.Pool(cores) as pool:
        pool.map(bench_work, [work] * cores)
    multi = clock() - t
    out = {"work": work, "cores": cores,
           "single_seconds": round(single, 2), "single_score": round(work / single / 1e6, 2) if single > 0 else None,
           "multi_seconds": round(multi, 2),
           "multi_score": round(work * cores / multi / 1e6, 2) if multi > 0 else None,
           "openssl_sha256_mb_s": None}
    if which("openssl"):
        rc, text = runner(["openssl", "speed", "-seconds", "3", "sha256"], 60)
        out["openssl_sha256_mb_s"] = parse_openssl_speed(text) if rc == 0 else None
    return out


def bench_memory(mb=BENCH_MEM_MB, rounds=BENCH_MEM_ROUNDS, clock=time.monotonic):
    src = bytearray(mb << 20)
    dst = bytearray(mb << 20)
    t = clock()
    for _ in range(rounds):
        dst[:] = src
    took = clock() - t
    return {"mb": mb, "rounds": rounds, "seconds": round(took, 3),
            "copy_gb_s": round(mb * rounds / 1024.0 / took, 2) if took > 0 else None}


MEMORY_FILESYSTEMS = ("tmpfs", "ramfs")


def folder_fs_type(folder, mounts_path="/proc/mounts"):
    """The file system type of the mount `folder` is on (the longest mount point that contains it), or None."""
    try:
        with open(mounts_path) as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    path = os.path.realpath(folder)
    best, kind = "", None
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        point = parts[1].replace("\\040", " ")
        inside = path == point or path.startswith(point.rstrip("/") + "/")
        if inside and len(point) >= len(best):
            best, kind = point, parts[2]
    return kind


def bench_disk(folder, mb=BENCH_DISK_MB, clock=time.monotonic, free=None, mounts_path="/proc/mounts",
               memory_backed=None):
    """Sequential write (fsync included in the time) then read of a temp file in `folder`, always deleted.
    `memory_backed` overrides the tmpfs/ramfs detection: None (the default) detects it from /proc/mounts,
    a bool forces it. The tests force it so they do not depend on where the temp dir happens to live."""
    try:
        os.makedirs(folder, exist_ok=True)
        space = shutil.disk_usage(folder).free if free is None else free
    except OSError as e:
        return {"skipped": f"Cannot use {folder}: {e.strerror or e}"}
    fs_type = folder_fs_type(folder, mounts_path)
    in_memory = (fs_type in MEMORY_FILESYSTEMS) if memory_backed is None else bool(memory_backed)
    if in_memory:
        where = fs_type if fs_type in MEMORY_FILESYSTEMS else "tmpfs"
        return {"skipped": f"{folder} is in memory ({where}), so this would not be a "
                           "disk speed. Pick a folder on the card or drive with --dir."}
    if space < BENCH_DISK_MIN_FREE:
        return {"skipped": f"Less than 1 GB free in {folder}, so the disk test was skipped."}
    fd, path = tempfile.mkstemp(prefix="aiov2-bench-", dir=folder)
    chunk = os.urandom(1 << 20)
    try:
        t = clock()
        for _ in range(mb):
            os.write(fd, chunk)
        os.fsync(fd)
        write_s = clock() - t
        dropped = False
        if hasattr(os, "posix_fadvise"):          # ask the kernel to forget the file, so the read hits the disk
            try:
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
                dropped = True
            except OSError:
                pass
        os.close(fd)
        fd = None
        t = clock()
        with open(path, "rb", buffering=0) as f:
            while f.read(1 << 20):
                pass
        read_s = clock() - t
    finally:
        if fd is not None:
            os.close(fd)
        try:
            os.remove(path)
        except OSError:
            pass
    return {"folder": folder, "mb": mb, "write_seconds": round(write_s, 2), "read_seconds": round(read_s, 2),
            "write_mb_s": round(mb / write_s, 1) if write_s > 0 else None,
            "read_mb_s": round(mb / read_s, 1) if read_s > 0 else None,
            "cache_dropped": dropped,
            "read_note": ("The file was dropped from the page cache before reading, so the read should be the "
                          "disk's, though the kernel may still keep some of it." if dropped else
                          "The read may come partly from memory (the page cache), so it can read high.")}


def run_benchmark(which="all", folder=None, root="", runner=pt_run, progress=None, tests=None, now=time.time):
    """Run the chosen tests, each wrapped in a before/after reading. Returns one history entry."""
    tests = tests or {"cpu": bench_cpu, "memory": bench_memory,
                      "disk": lambda: bench_disk(folder or bench_cache_dir())}
    names = BENCH_TESTS if which == "all" else (which,)
    entry = {"time": round(now()), "profile": match_profile(power_report_light(root, runner)).get("name"),
             "tests": {}}
    for name in names:
        if progress:
            progress(f"Running {name}...")
        before = bench_context(root, runner)
        try:
            result = tests[name]()
        except Exception as e:
            result = {"error": str(e)}
        result["before"] = before
        result["after"] = bench_context(root, runner)
        entry["tests"][name] = result
    return entry


def power_report_light(root="", runner=pt_run):
    """Just what the profile match needs: no services, no rails."""
    iface = wifi_iface(root)
    return {"cpu": read_cpu(root), "wifi": {"iface": iface, "power_save": read_wifi_powersave(iface, runner)}}


def bench_history_path(environ=None):
    return os.path.join(bench_state_dir(environ), "benchmark.jsonl")


def load_bench_history(path):
    rows = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        pass
    return rows


def save_bench_entry(path, entry, keep=BENCH_HISTORY_KEEP):
    rows = (load_bench_history(path) + [entry])[-keep:]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")
    os.replace(tmp, path)
    return rows


def _ctx_text(c):
    return (f"{_na(c.get('temperature_c'), '{:.1f} C')}, {_mhz(c.get('cur_khz'))}, {_na(c.get('governor'))}, "
            f"throttle {_na(c.get('throttled'))}"
            + (f", {c['battery_watts']:.2f} W from battery" if c.get("battery_watts") is not None else ""))


def bench_entry_text(entry):
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(entry.get("time") or 0))
    L = [f"Benchmark {when}, profile {entry.get('profile') or PT_NA}"]
    for name, r in (entry.get("tests") or {}).items():
        if r.get("error"):
            L.append(f"  {name}: failed: {r['error']}")
        elif r.get("skipped"):
            L.append(f"  {name}: {r['skipped']}")
        elif name == "cpu":
            L.append(f"  cpu: single core {_na(r.get('single_score'))} (in {r.get('single_seconds')} s), "
                     f"{r.get('cores')} cores {_na(r.get('multi_score'))} (in {r.get('multi_seconds')} s), "
                     "in million loop steps a second, higher is faster")
            L.append(f"       openssl sha256: {_na(r.get('openssl_sha256_mb_s'), '{} MB/s')}")
        elif name == "memory":
            L.append(f"  memory: copy {_na(r.get('copy_gb_s'), '{} GB/s')} (in {r.get('seconds')} s)")
        elif name == "disk":
            L.append(f"  disk: write {_na(r.get('write_mb_s'), '{} MB/s')}, read {_na(r.get('read_mb_s'), '{} MB/s')}"
                     f" ({r.get('mb')} MB in {r.get('folder')})")
            L.append(f"        {r.get('read_note', '')}")
        if r.get("before") and r.get("after"):
            L.append(f"    before: {_ctx_text(r['before'])}")
            L.append(f"    after:  {_ctx_text(r['after'])}")
            if (r["after"].get("throttled") or "0x0") not in ("0x0",) and \
                    int(r["after"]["throttled"], 16) & 0xF:
                L.append("    The device was throttled at the end of this test, so the result is lower than it could be.")
    return L


BENCH_USAGE = "Usage: aiov2_ctl --benchmark [cpu|memory|disk|all|history] [--json] [--dir FOLDER]"


def benchmark_command(args, history_path=None, run=run_benchmark):
    json_out = "--json" in args
    rest = [x for x in args if x != "--json"]
    folder = None
    if "--dir" in rest:
        at = rest.index("--dir")
        if at + 1 >= len(rest):
            print(BENCH_USAGE)
            return 1
        folder = rest[at + 1]
        del rest[at:at + 2]
    which = (rest[0].lower() if rest else "all")
    if len(rest) > 1 or which not in BENCH_TESTS + ("all", "history"):
        print(BENCH_USAGE)
        return 1
    path = history_path or bench_history_path()
    if which == "history":
        rows = load_bench_history(path)
        if json_out:
            print(json.dumps(rows, indent=2))
        elif not rows:
            print("No benchmark has been run yet. Run: aiov2_ctl --benchmark")
        else:
            for row in rows:
                print("\n".join(bench_entry_text(row)))
        return 0
    say = lambda text: print(text, file=sys.stderr, flush=True)
    say("The CPU tests take about five seconds each; nothing else should be busy while they run.")
    entry = run(which, folder=folder, progress=say)
    try:
        save_bench_entry(path, entry)
    except OSError as e:
        say(f"Could not keep this run in {path}: {e.strerror or e}")
    if json_out:
        print(json.dumps(entry, indent=2))
    else:
        print("\n".join(bench_entry_text(entry)))
    return 1 if any(r.get("error") for r in entry["tests"].values()) else 0



# ---- automatic profile by power source: --power-auto
#
# The rule lives in the user's config (~/.config/aiov2_ctl/config.json, key "power_auto"). It is applied by the
# tray and the ops app while they run, never by a system service: nothing new starts at boot. Who last set the
# profile is kept in /run (cleared by a reboot, like the profile itself).

POWER_AUTO_DEFAULT = {"enabled": False, "battery": "battery", "charging": "balanced"}
POWER_LAST_PATH = "/run/aiov2_ctl/power_profile.json"
POWER_AUTO_STEADY = 5.0           # seconds the power source must hold before the rule acts
POWER_AUTO_WHO = ("the tray (aiov2_ctl --gui) or the ops app is running; it is not a system service, "
                  "so nothing applies it at boot or when neither is open.")


def read_power_auto(path=None):
    """The rule, with the defaults filled in for anything missing or wrong."""
    rule = dict(POWER_AUTO_DEFAULT)
    try:
        with open(path or USER_CONFIG_PATH) as f:
            got = json.load(f).get("power_auto") or {}
    except (OSError, ValueError, AttributeError):
        got = {}
    if isinstance(got, dict):
        if isinstance(got.get("enabled"), bool):
            rule["enabled"] = got["enabled"]
        for key in ("battery", "charging"):
            if got.get(key) in POWER_PROFILES:
                rule[key] = got[key]
    return rule


def write_power_auto(rule, path=None):
    """Save the rule into the user config, keeping every other setting in it."""
    path = path or USER_CONFIG_PATH
    try:
        with open(path) as f:
            config = json.load(f)
        if not isinstance(config, dict):
            config = {}
    except (OSError, ValueError):
        config = {}
    config["power_auto"] = {k: rule[k] for k in ("enabled", "battery", "charging")}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(config, f, indent=2)
    os.replace(tmp, path)


def read_power_source(root=""):
    """'charging' when a charger is online, 'battery' when none is, None when this unit cannot tell."""
    online, _, _ = charger_state(root)
    if online is not None:
        return "charging" if online else "battery"
    bat = battery_supply(root)
    status = (_pt_text(root, f"{PT_SUPPLIES}/{bat}/status") or "").lower() if bat else ""
    if status == "discharging":
        return "battery"
    if status in ("charging", "full", "not charging"):
        return "charging"
    return None


def source_text(source):
    return {"charging": "on charge", "battery": "on battery"}.get(source, PT_NA)


def read_power_last(path=POWER_LAST_PATH):
    try:
        with open(path) as f:
            got = json.load(f)
        return got if isinstance(got, dict) else None
    except (OSError, ValueError):
        return None


def write_power_last(profile, by, source, path=POWER_LAST_PATH, now=time.time):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump({"profile": profile, "by": by, "source": source, "time": round(now())}, f)
        os.chmod(path, 0o644)
    except OSError:
        pass


def power_auto_decision(rule, source, current, last=None):
    """(action, profile, reason). action is 'apply' or 'none'. Pure: the rule, the power source now, the profile
    now (a name, 'custom' or None) and who last set it ({'by', 'source'} or None)."""
    if not (rule or {}).get("enabled"):
        return "none", None, "The automatic rule is off."
    if source not in ("battery", "charging"):
        return "none", None, "The power source is not known on this unit, so nothing was changed."
    want = rule.get(source)
    if want not in POWER_PROFILES:
        return "none", None, f"No valid profile is set for {source_text(source)}."
    if last and last.get("by") == "hand" and last.get("source") == source:
        return "none", None, (f"{str(last.get('profile') or current).capitalize()} was chosen by hand. The rule takes "
                              "over again when you plug in or unplug.")
    if current == want:
        return "none", want, f"Already on {want}, the profile for {source_text(source)}."
    return "apply", want, f"{source_text(source).capitalize()}: switching to {want}."


class SourceWatch:
    """Debounce for the power source: says a source once it has held for `steady` seconds and differs from the
    last one acted on. The first steady reading counts as a change, so the rule is applied once on start."""

    def __init__(self, steady=POWER_AUTO_STEADY):
        self.steady = steady
        self.seen = None
        self.since = None
        self.acted = object()

    def feed(self, source, now):
        if source != self.seen:
            self.seen, self.since = source, now
            return None
        if source is None or now - self.since < self.steady or source == self.acted:
            return None
        self.acted = source
        return source


def power_auto_status(rule, source, profile, last):
    """The lines of --power-auto status (and the app's Automatically block), all plain words."""
    L = [f"Automatic rule:   {'on' if rule['enabled'] else 'off'}",
         f"  On battery:     {rule['battery']}",
         f"  On charge:      {rule['charging']}",
         f"Power source now: {source_text(source)}",
         f"Profile now:      {(profile or {}).get('name') or PT_NA}"]
    if last:
        L.append(f"Last set by:      {'the automatic rule' if last.get('by') == 'rule' else 'hand'}"
                 f" ({last.get('profile')}, {source_text(last.get('source'))})")
    else:
        L.append("Last set by:      not known since boot")
    action, _, reason = power_auto_decision(rule, source, (profile or {}).get("name"), last)
    L.append(f"Rule says:        {reason}")
    L.append("The rule is applied while " + POWER_AUTO_WHO)
    return L


def run_privileged_ctl(args, timeout=60):
    """aiov2_ctl through sudo -n (the installed copy, as the password-free rules allow). (code, output)."""
    try:
        r = subprocess.run(["sudo", "-n", INSTALLED_PATH, *args], text=True, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()


def power_auto_apply(root="", rule_path=None, last_path=POWER_LAST_PATH, euid=None, runner=pt_run,
                     privileged=run_privileged_ctl, apply_fn=None, source=None):
    """Apply the rule once. (code, message). Root applies directly; anyone else goes through sudo -n."""
    rule = read_power_auto(rule_path)
    source = read_power_source(root) if source is None else source
    current = match_profile(power_report_light(root, runner)).get("name")
    action, want, reason = power_auto_decision(rule, source, current, read_power_last(last_path))
    if action != "apply":
        return 0, reason
    euid = os.geteuid() if euid is None else euid
    if euid == 0:
        code, changed, problems = (apply_fn or apply_profile)(want)
        if code == 0:
            write_power_last(want, "rule", source, last_path)
        return code, "\n".join([reason] + changed + problems)
    code, out = privileged(["--power-profile", want, "--by", "rule"])
    return code, reason + ("" if code == 0 else f" It could not be applied: {out or 'no answer from sudo'}")


POWER_AUTO_USAGE = ("Usage: aiov2_ctl --power-auto status|on|off|apply\n"
                    "       aiov2_ctl --power-auto set battery=<profile> charging=<profile>   (either or both)")


def power_auto_command(args, rule_path=None, root="", last_path=POWER_LAST_PATH, runner=pt_run, apply=None):
    what = args[0].lower() if args else "status"
    rule = read_power_auto(rule_path)
    if what == "status":
        report = power_report_light(root, runner)
        if "--json" in args:
            src = read_power_source(root)
            last = read_power_last(last_path)
            prof = match_profile(report)
            print(json.dumps({"rule": rule, "source": src, "profile": prof, "last": last,
                              "decision": power_auto_decision(rule, src, prof.get("name"), last)}, indent=2))
        else:
            print("\n".join(power_auto_status(rule, read_power_source(root), match_profile(report),
                                              read_power_last(last_path))))
        return 0
    if what in ("on", "off"):
        rule["enabled"] = what == "on"
        write_power_auto(rule, rule_path)
        print(f"Automatic rule turned {what}. It is applied while " + POWER_AUTO_WHO)
        return 0
    if what == "set":
        pairs = args[1:]
        if not pairs:
            print(POWER_AUTO_USAGE)
            return 1
        for pair in pairs:
            key, _, value = pair.partition("=")
            if key not in ("battery", "charging") or value not in POWER_PROFILES:
                print(f"Not understood: {pair}")
                print(POWER_AUTO_USAGE)
                return 1
            rule[key] = value
        write_power_auto(rule, rule_path)
        print(f"On battery: {rule['battery']}. On charge: {rule['charging']}. "
              f"The rule is {'on' if rule['enabled'] else 'off'}.")
        return 0
    if what == "apply":
        code, message = (apply or power_auto_apply)()
        print(message)
        return code
    print(POWER_AUTO_USAGE)
    return 1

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


def _wifi_active_import():
    """Locate the pure ops_gui.wifi_active module. The installed controller is a lone file, so look beside it
    (the checkout, for the app and the dev box) and then at the recorded install source."""
    import importlib
    bases = [os.path.dirname(os.path.realpath(__file__))]
    try:
        s = app_source(source_repo())
        if s:
            bases.append(s)
    except Exception:
        pass
    for base in bases:
        if base and os.path.isdir(os.path.join(base, "ops_gui")):
            if base not in sys.path:
                sys.path.insert(0, base)
            try:
                return importlib.import_module("ops_gui.wifi_active")
            except Exception:
                continue
    return None


def _wifi_active_installed(state=None):
    state = install_state() if state is None else state
    return feature_installed("wifi-active", state) != "no"


def _wifi_active_switch_on(who=None):
    who = who or invoking_user(os.environ, os.geteuid())
    return bool(who and os.path.isfile(os.path.join(wifi_active_home(who.pw_dir), "enabled")))


def _wifi_active_status(as_json=False):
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


def _wifi_active_stop(wa):
    if os.geteuid() != 0:
        rerun_with_sudo(["--wifi-active", "stop"])
        return 1
    iface = MONITOR_IFACE
    if wa is not None:
        for step in wa.kill_steps(iface):
            try:
                subprocess.call(step, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass
    monitor_restore(iface)
    print(wa.restore_note(iface) if wa is not None
          else f"{iface} put back to managed mode. Nothing is transmitting.")
    return 0


def _wifi_active_build(wa, mode, opts, home):
    iface = MONITOR_IFACE
    target = opts["target"]
    channel = opts.get("channel")
    client = opts.get("client")
    prefix = os.path.join(wifi_active_home(home), "captures",
                          f"{mode}-{time.strftime('%Y%m%d-%H%M%S')}")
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


def wifi_active_command(args):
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
        print("The wifi-active tools are not available here (ops_gui.wifi_active could not be found).")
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
        return 1
    power = Telemetry.power_summary()
    ok, warning, reason = wa.tx_allowed(power, mode=sub)
    if warning:
        print("Warning: " + warning)
    if not ok:
        print("Refused: " + reason)
        return 1
    try:
        argv = _wifi_active_build(wa, sub, opts, who.pw_dir)
    except wa.Refused as exc:
        print("Refused: " + str(exc))
        return 1
    started = time.time()
    caps = os.path.join(wifi_active_home(who.pw_dir), "captures")
    try:
        _path, log = wa.open_log(caps, started)
        log.write(wa.log_header_line(started, wa.require_target(auth_state), sub, wa.ACK_PROMPT) + "\n")
        log.write(wa.log_event_line("argv", argv=argv) + "\n")
        log.flush()
    except OSError as exc:
        print(f"Could not open the run log ({exc}); refusing so nothing runs unlogged.")
        return 1
    print("Authorised run. " + wa.AUTHORISED_USE_NOTICE)
    print("$ " + " ".join(argv))
    rc = 1
    try:
        rc = subprocess.call(argv)
    except OSError as exc:
        print(f"Could not run the tool: {exc}")
        try:
            log.write(wa.log_event_line("error", message=str(exc)) + "\n")
        except OSError:
            pass
    finally:
        try:
            log.write(wa.log_event_line("stop", exit=rc) + "\n")
            log.close()
        except OSError:
            pass
        monitor_restore(MONITOR_IFACE)      # a transmit mode always leaves the radio managed and silent
    return rc


# ================================================================================================================
# Common fixes: aiov2_ctl --fixes [--json] (read only) and sudo aiov2_ctl --fixes apply [--only NAME...] [--yes]
#
# Everything here is one self-contained block so it merges cleanly with other controller branches. Each fix is a
# pure checker returning a Fix, so it tests with fixtures (config text, model string, apt simulation, package set,
# file contents). The apply path is the only part that writes, every writer and runner is a parameter, and it
# touches only SAFE idempotent fixes (or a consent fix named explicitly). It backs up any file it edits to
# *.pre-fix and refuses apt steps on battery unless overridden.
# ----------------------------------------------------------------------------------------------------------------

FIXES_BLOCK_BEGIN = "# BEGIN aiov2_ctl fixes (managed)"
FIXES_BLOCK_END = "# END aiov2_ctl fixes (managed)"
WIFI_POWERSAVE_CONF_PATH = "/etc/NetworkManager/conf.d/wifi-powersave.conf"
WIFI_POWERSAVE_CONF = "# Installed by aiov2_ctl --fixes. Remove this file to restore the default.\n[connection]\nwifi.powersave=2\n"
FIXES_STATES = ("applied", "needed", "n/a", "info")
FIXES_CLASSES = ("safe", "consent", "document")
# The safe fixes the apply path may install without being named, and the consent fixes it will install only when
# named. Everything else is report or document only and is never written.
FIXES_SAFE_APPLIABLE = ("config-txt", "wifi-powersave", "cm5-backlight", "qt6-wayland")
FIXES_CONSENT_APPLIABLE = ("eeprom-poweroff", "ant2")
FIXES_APT = ("cm5-backlight", "qt6-wayland")   # steps that call apt, so they are refused on battery


class Fix:
    """One common fix as plain data. `state` is applied/needed/n-a/info, `cls` is safe/consent/document, `command`
    is the exact command or config line that would fix it (shown, never run by the checker), `appliable` says
    whether the apply path can carry it out."""
    __slots__ = ("name", "title", "cls", "state", "risk", "command", "detail", "appliable")

    def __init__(self, name, title, cls, state, risk, command="", detail="", appliable=False):
        self.name, self.title, self.cls, self.state = name, title, cls, state
        self.risk, self.command, self.detail, self.appliable = risk, command, detail, appliable

    def as_dict(self):
        return {"name": self.name, "title": self.title, "class": self.cls, "state": self.state,
                "risk": self.risk, "command": self.command, "detail": self.detail, "appliable": self.appliable}


def pi_model(cpuinfo_text=None, dt_model_text=None):
    """'CM5', 'CM4' or None. Reads /proc/device-tree/model and /proc/cpuinfo. The Compute Module name decides it
    when named; otherwise the SoC does, told from the model string ('Raspberry Pi 5'/'4'), the SoC name
    (bcm2712 is the Pi 5 / CM5 family, bcm2711 the Pi 4 / CM4) or the revision code's processor nibble (4 is
    BCM2712, 3 is BCM2711). The two families share overlays, so a Pi 5 board reads as CM5 here."""
    low = ((dt_model_text or "") + " " + (cpuinfo_text or "")).lower()
    if "compute module 5" in low or "cm5" in low:
        return "CM5"
    if "compute module 4" in low or "cm4" in low:
        return "CM4"
    if "bcm2712" in low or re.search(r"raspberry pi 5\b", low):
        return "CM5"
    if "bcm2711" in low or re.search(r"raspberry pi 4\b", low):
        return "CM4"
    m = re.search(r"^\s*revision\s*:\s*([0-9a-fA-F]+)", cpuinfo_text or "", re.M | re.I)
    if m and len(m.group(1)) >= 6:
        processor = (int(m.group(1), 16) >> 12) & 0xF    # new-style revision code: processor field
        if processor == 4:
            return "CM5"
        if processor == 3:
            return "CM4"
    return None


def desired_config_lines(model, rtc_probed):
    """The AIO lines the managed block should hold for this module. The block opens with [all] so the lines are
    unconditional, and it is always kept at the end of the file (apply moves it there), so that [all] never
    changes the section of anything below it."""
    lines = ["[all]", "dtoverlay=spi1-1cs"]
    if rtc_probed:
        lines.append("dtoverlay=i2c-rtc,pcf85063a,i2c_csi_dsi0" if model == "CM5"
                     else "dtoverlay=i2c-rtc,pcf85063a")
    if model == "CM5":
        lines.append("dtparam=uart0=on")
    elif model == "CM4":
        lines.append("enable_uart=1")
    return lines


def render_managed_block(lines):
    return "\n".join([FIXES_BLOCK_BEGIN, *lines, FIXES_BLOCK_END])


def strip_managed_block(text, begin=FIXES_BLOCK_BEGIN, end=FIXES_BLOCK_END):
    """`text` with any existing managed block (BEGIN..END inclusive) removed."""
    out, skipping = [], False
    for line in (text or "").splitlines():
        if line.strip() == begin:
            if skipping:
                raise ValueError("nested managed config.txt block")
            skipping = True
            continue
        if line.strip() == end:
            if not skipping:
                raise ValueError("unmatched managed config.txt end marker")
            skipping = False
            continue
        if not skipping:
            out.append(line)
    if skipping:
        raise ValueError("unterminated managed config.txt block")
    return "\n".join(out)


def firmware_gpio_command(args, path=None, say=print):
    """Preview, explicitly install, or remove early firmware rail settings."""
    if len(args) > 1 or (args and args[0] not in ("show", "apply", "remove")):
        say("Usage: aiov2_ctl --firmware-gpio [show|apply|remove]")
        return 2
    action = args[0] if args else "show"
    if action != "show" and os.geteuid() != 0:
        say("Changing firmware GPIO settings needs root.")
        return 1
    if action != "show":
        return 0 if sync_firmware_gpio_config(remove=action == "remove", path=path) else 1
    path = path or boot_file("config.txt")
    try:
        with open(path, encoding="latin-1", newline="") as f:
            say(firmware_gpio_text(f.read(), firmware_gpio_pins()))
        return 0
    except (OSError, ValueError, KeyError, RecursionError) as exc:
        say(f"Could not preview firmware GPIO settings ({path}): {exc}")
        return 1


def extract_managed_block(text):
    """The lines inside the managed block, or None when there is no block."""
    inside, body = False, []
    for line in (text or "").splitlines():
        if line.strip() == FIXES_BLOCK_BEGIN:
            inside, body = True, []
            continue
        if inside:
            if line.strip() == FIXES_BLOCK_END:
                return body
            body.append(line)
    return None


def apply_managed_block(text, lines):
    """`text` with the managed block set to `lines` and kept at the end. Idempotent: applying the result again
    returns it unchanged."""
    block = render_managed_block(lines)
    base = strip_managed_block(text).rstrip("\n")
    return (base + "\n\n" + block + "\n") if base else (block + "\n")


def _config_line_list(config_text):
    return _config_lines(config_text)   # strips comments and blanks, already defined for the doctor


def fix_kernel_guard(installed, sim_full_text):
    removing = ([n for n in parse_sim_upgrade(sim_full_text)["remove"]
                 if re.search(r"kernel|linux-image|clockworkpi|firmware", n)]
                if sim_full_text is not None else [])
    if removing:
        return Fix("kernel-guard", "Kernel package guard", "safe", "needed",
                   "high: a full-upgrade that removes the uConsole kernel or firmware can leave the unit unable to boot",
                   command="sudo apt-mark hold " + " ".join(sorted(set(removing))),
                   detail="A pending apt full-upgrade would REMOVE: " + ", ".join(removing) +
                          ". Reported only and never changed automatically. Hold these, or resolve the conflict, "
                          "before you upgrade.")
    if not any(p in installed for p in KERNEL_PACKAGES):
        return Fix("kernel-guard", "Kernel package guard", "safe", "needed",
                   "medium: a stock kernel may not drive the uConsole display or radios",
                   command="sudo apt install clockworkpi-cm-firmware akrex-kernel",
                   detail="Neither clockworkpi-kernel nor akrex-kernel is installed. Reported only.")
    return Fix("kernel-guard", "Kernel package guard", "safe", "applied", "none",
               detail="The uConsole kernel package is installed and a full-upgrade would not remove it.")


def fix_config_txt(config_text, model, rtc_probed):
    if model is None:
        return Fix("config-txt", "Managed config.txt block", "safe", "n/a",
                   "none", detail="The Pi model could not be read, so the right overlays are not known.")
    lines = desired_config_lines(model, rtc_probed)
    if config_text is None:
        return Fix("config-txt", "Managed config.txt block", "safe", "n/a",
                   "none", detail="config.txt could not be read.")
    try:
        new_text = apply_managed_block(config_text, lines)
    except ValueError as exc:
        return Fix("config-txt", "Managed config.txt block", "safe", "n/a",
                   "none", detail=str(exc))
    block = render_managed_block(lines)
    if new_text == (config_text or ""):
        return Fix("config-txt", "Managed config.txt block", "safe", "applied", "none",
                   command=block, detail="The managed AIO block is present and up to date in "
                                         f"{DOCTOR_CONFIG_PATH}.", appliable=True)
    return Fix("config-txt", "Managed config.txt block", "safe", "needed",
               "low: adds AIO overlay lines between markers; reversible by deleting the block; backed up first",
               command=block,
               detail=f"Write these lines to {DOCTOR_CONFIG_PATH} between the markers so they survive upgrades "
                      f"and can be removed cleanly (module {model}" +
                      (", RTC chip present" if rtc_probed else "") + ").", appliable=True)


def fix_cm5_backlight(model, config_lines, backlight_installed):
    if model != "CM5":
        return Fix("cm5-backlight", "CM5 SPI backlight fix", "safe", "n/a", "none",
                   detail="Only the CM5 blacks the screen when plain SPI is enabled.")
    spi_plain = "dtparam=spi=on" in config_lines
    extra = (" The config has dtparam=spi=on, which blacks the CM5 screen; the managed config.txt block replaces "
             "it with dtoverlay=spi1-1cs." if spi_plain else "")
    if backlight_installed:
        return Fix("cm5-backlight", "CM5 SPI backlight fix", "safe", "applied", "none",
                   detail="clockworkpi-backlight is installed." + extra, appliable=True)
    return Fix("cm5-backlight", "CM5 SPI backlight fix", "safe", "needed",
               "low: installs clockworkpi-backlight (apt) so enabling SPI does not black the screen",
               command="sudo apt install clockworkpi-backlight",
               detail="clockworkpi-backlight is not installed." + extra, appliable=True)


def fix_wifi_powersave(conf_text):
    if conf_text is not None and "wifi.powersave=2" in conf_text.replace(" ", ""):
        return Fix("wifi-powersave", "Wi-Fi power-save off", "safe", "applied", "none",
                   command=WIFI_POWERSAVE_CONF_PATH,
                   detail="Wi-Fi power-save is turned off via " + WIFI_POWERSAVE_CONF_PATH + ".", appliable=True)
    return Fix("wifi-powersave", "Wi-Fi power-save off", "safe", "needed",
               "low: writes a NetworkManager drop-in; reversible by deleting the file",
               command="write " + WIFI_POWERSAVE_CONF_PATH + " with [connection] wifi.powersave=2",
               detail="Wi-Fi power-save left on causes lag and drops on the uConsole radio.", appliable=True)


def fix_qt6_wayland(wayland_installed, desktop):
    if not desktop:
        return Fix("qt6-wayland", "qt6-wayland present", "safe", "n/a", "none",
                   detail="No desktop session, so the Qt GUI is not used here.")
    if wayland_installed:
        return Fix("qt6-wayland", "qt6-wayland present", "safe", "applied", "none",
                   detail="qt6-wayland is installed, so the GUI loads on Wayland.", appliable=True)
    return Fix("qt6-wayland", "qt6-wayland present", "safe", "needed",
               "low: installs qt6-wayland (apt) so the Qt GUI loads on a Wayland session",
               command="sudo apt install qt6-wayland",
               detail="Without qt6-wayland the GUI fails to start on a Wayland session.", appliable=True)


def fix_mesh_restart(mesh_known):
    if not mesh_known:
        return Fix("meshtastic-restart", "meshtasticd restart on LoRa power-on", "safe", "n/a", "none",
                   detail="meshtasticd is not installed.")
    return Fix("meshtastic-restart", "meshtasticd restart on LoRa power-on", "safe", "info",
               "none",
               command="sudo systemctl restart meshtasticd",
               detail="The SX126x only initialises once it has power, so after the LORA rail is switched on "
                      "meshtasticd should be restarted. Wiring this into the rail-on path belongs in the "
                      "controller or app; reported here with the command so it is not missed.")


def fix_rail_defaults(rails_unit_present):
    if rails_unit_present:
        return Fix("rail-defaults", "Rail defaults at boot", "safe", "applied", "none",
                   detail="The rails are set to their saved defaults at boot by " + RAILS_BOOT_SERVICE + ".")
    return Fix("rail-defaults", "Rail defaults at boot", "safe", "needed",
               "low: installs the boot service that restores saved rail states",
               command="sudo aiov2_ctl --install --only core",
               detail="The rails-at-boot service is not installed, so saved rail states are not restored at boot.")


def fix_eeprom_poweroff(eeprom_config_text, available=None):
    on = bool(eeprom_config_text) and "POWER_OFF_ON_HALT=1" in eeprom_config_text.replace(" ", "")
    if on:
        return Fix("eeprom-poweroff", "EEPROM POWER_OFF_ON_HALT", "consent", "applied", "none",
                   detail="POWER_OFF_ON_HALT is already set in the bootloader EEPROM.", appliable=True)
    # A config text means rpi-eeprom-config ran, so the tool is there.
    if available is None:
        available = bool(eeprom_config_text) or rpi_eeprom_available()
    if not available:
        return Fix("eeprom-poweroff", "EEPROM POWER_OFF_ON_HALT", "consent", "n-a", "none",
                   detail=RPI_EEPROM_UNAVAILABLE)
    return Fix("eeprom-poweroff", "EEPROM POWER_OFF_ON_HALT", "consent", "needed",
               "medium: rewrites the bootloader EEPROM; backed up first, applied only when named with --only",
               command="sudo rpi-eeprom-config --apply (with POWER_OFF_ON_HALT=1)",
               detail="Setting POWER_OFF_ON_HALT=1 lets the PMIC cut power on halt so the unit does not keep "
                      "draining. Never applied automatically: run with --only eeprom-poweroff --yes.", appliable=True)


def fix_battery_capacity(config_lines):
    present = any(l.startswith("dtparam=battery") or "max17040" in l or "battery_capacity" in l for l in config_lines)
    state = "applied" if present else "needed"
    return Fix("battery-capacity", "Battery-capacity overlay", "consent", state,
               "needs your cell's mAh, so it cannot be applied automatically",
               command="add the fuel-gauge overlay for your cell size to config.txt",
               detail="The fuel gauge needs the design capacity of your actual cell. Reported only: supply the "
                      "mAh yourself. Follow the battery section of the Common Fixes wiki page.")


def fix_fuel_gauge():
    return Fix("fuel-gauge", "Fuel-gauge calibration guide", "consent", "info",
               "hands-on calibration, not a one-shot command",
               command="see the Common Fixes wiki page",
               detail="Calibrating the fuel gauge means a full charge then a measured discharge. It is a guide, "
                      "not something applied for you.")


def fix_ant2(config_lines):
    if "dtparam=ant2" in config_lines:
        return Fix("ant2", "dtparam=ant2 (second antenna)", "consent", "applied", "none",
                   command="dtparam=ant2", detail="dtparam=ant2 is set in config.txt.", appliable=True)
    return Fix("ant2", "dtparam=ant2 (second antenna)", "consent", "needed",
               "depends on how your antenna is wired; wrong here loses reception",
               command="dtparam=ant2",
               detail="Selects the second antenna port. Only correct for specific antenna wiring, so it is never "
                      "applied automatically: run with --only ant2 --yes. Backed up first.", appliable=True)


def _fix_document(name, title, detail, command):
    return Fix(name, title, "document", "info", "documented only, never applied", command=command, detail=detail)


def evaluate_fixes(env):
    """The full ordered list of Fix objects from already-gathered, read-only `env`. Pure: no I/O here."""
    model = env.get("model")
    config_text = env.get("config_text") or ""
    config_lines = _config_line_list(config_text)
    return [
        fix_kernel_guard(env.get("installed", set()), env.get("sim_full")),
        fix_config_txt(config_text, model, env.get("rtc_probed", False)),
        fix_cm5_backlight(model, config_lines, env.get("backlight_installed", False)),
        fix_wifi_powersave(env.get("wifi_powersave_conf")),
        fix_mesh_restart(env.get("mesh_known", False)),
        fix_qt6_wayland(env.get("qt6_wayland_installed", False), env.get("desktop", False)),
        fix_rail_defaults(env.get("rails_unit_present", False)),
        fix_eeprom_poweroff(env.get("eeprom_config_text")),
        fix_battery_capacity(config_lines),
        fix_fuel_gauge(),
        fix_ant2(config_lines),
        _fix_document("charge-current", "Charge-current udev rule",
                      "A udev rule can raise the USB charge current on some chargers. Hardware dependent, so it is "
                      "documented, not applied. See the Common Fixes wiki page.",
                      "see the Common Fixes wiki page"),
        _fix_document("keyboard-firmware", "Keyboard firmware flashing",
                      "Flashing the keyboard firmware fixes some key and backlight issues. Risky and model "
                      "specific, so it is documented only. See the Common Fixes wiki page.",
                      "see the Common Fixes wiki page"),
        _fix_document("console-rotation", "Console rotation",
                      "Rotating the text console (not the desktop) is a personal preference set in cmdline.txt. "
                      "Documented, not applied. See the Common Fixes wiki page.",
                      "see the Common Fixes wiki page"),
    ]


def fixes_needed_count(report, cls="safe"):
    """How many fixes of a class are in the 'needed' state: what the install/update offer counts."""
    return sum(1 for f in report if f.state == "needed" and f.cls == cls)


def gather_fixes_env(doctor_cmd=_doctor_cmd, read_file=None, facts_fn=hardware_facts,
                     battery=charger_on_battery, exists=os.path.exists):
    """Read every input the fixes need, changing nothing. Reads config.txt, the Pi model, the RTC probe, the
    relevant package states, the apt full-upgrade simulation, the Wi-Fi drop-in, the EEPROM config and the
    desktop/board facts."""
    read_file = _fixes_read_file if read_file is None else read_file
    rtc_probed = False
    try:
        for d in os.listdir("/sys/class/rtc"):
            if "pcf85063" in (read_sysfs(f"/sys/class/rtc/{d}/name") or ""):
                rtc_probed = True
    except OSError:
        pass
    want = ("clockworkpi-backlight", "qt6-wayland", *KERNEL_PACKAGES)
    pkgs = set((doctor_cmd(["dpkg-query", "-W", "-f=${Package}\\n", *want]) or "").split())
    facts = facts_fn()
    return {
        "model": pi_model(read_file("/proc/cpuinfo"), read_file("/proc/device-tree/model")),
        "config_text": read_file(DOCTOR_CONFIG_PATH),
        "rtc_probed": rtc_probed,
        "installed": pkgs,
        "backlight_installed": "clockworkpi-backlight" in pkgs,
        "qt6_wayland_installed": "qt6-wayland" in pkgs,
        "sim_full": doctor_cmd(["apt-get", "-s", "full-upgrade"], timeout=120),
        "wifi_powersave_conf": read_file(WIFI_POWERSAVE_CONF_PATH),
        "eeprom_config_text": doctor_cmd(["rpi-eeprom-config"]),
        "desktop": facts.get("desktop", False),
        "aio_board": facts.get("aio_board", False),
        "mesh_known": "meshtasticd.service" in (doctor_cmd(["systemctl", "list-unit-files",
                                                            "meshtasticd.service"]) or ""),
        "rails_unit_present": exists(RAILS_BOOT_SERVICE_PATH),
        "on_battery": battery(),
    }


def _fixes_read_file(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def format_fixes(report):
    tag = {"applied": "OK  ", "needed": "FIX ", "n/a": "n/a ", "info": "INFO"}
    cls_word = {"safe": "safe", "consent": "consent only", "document": "documented only"}
    lines = ["aiov2_ctl common fixes (read only)", "----------------------------------"]
    for f in report:
        lines.append(f"{tag[f.state]} [{cls_word[f.cls]}] {f.title}")
        if f.state in ("needed", "info") and f.detail:
            lines.append(f"       {f.detail}")
        if f.state == "needed" and f.risk and f.risk != "none":
            lines.append(f"       risk: {f.risk}")
        if f.state == "needed" and f.command:
            lines.append(f"       fix:  {f.command}")
    safe = fixes_needed_count(report, "safe")
    consent = fixes_needed_count(report, "consent")
    lines.append("----------------------------------")
    if safe:
        lines.append(f"{safe} safe fix(es) can be applied: sudo aiov2_ctl --fixes apply")
    else:
        lines.append("No safe fixes needed.")
    if consent:
        lines.append(f"{consent} consent-only fix(es) need you to decide: apply with --only NAME --yes.")
    lines.append("Nothing is applied without asking. Documented fixes are never applied.")
    return "\n".join(lines)


# ---- the apply path: the only part that writes, every writer and runner a parameter -----------------------------

def _fixes_read_root(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def _fixes_backup(path):
    """Copy `path` to `path`.pre-fix once, before it is first edited. Returns the backup path or None."""
    backup = os.fspath(path) + ".pre-fix"
    if os.path.exists(path) and not os.path.exists(backup):
        with open(path, "rb") as f:
            original = f.read()
        _atomic_write(backup, original, mode=stat.S_IMODE(os.stat(path).st_mode), binary=True, strict_sync=True)
        return backup
    return backup if os.path.exists(backup) else None


def _fixes_write_root(path, text):
    """Write `text` to a root-owned system file atomically (temp in the same folder, then replace)."""
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except FileNotFoundError:
        mode = 0o644
    _atomic_write(path, text, mode=mode, strict_sync=True)


def _fixes_apt_run(argv):
    return subprocess.call(apt_install_argv(argv), env=apt_quiet_env(), stdin=subprocess.DEVNULL)


def default_fixes_io():
    return {"read": _fixes_read_root, "write": _fixes_write_root, "backup": _fixes_backup, "apt": _fixes_apt_run}


def _apply_config_txt(env, io):
    model, path = env.get("model"), DOCTOR_CONFIG_PATH
    if model is None:
        return ("skipped", "the Pi model could not be read, so the overlays are not known")
    current = io["read"](path)
    if current is None:
        return ("failed", f"could not read {path}")
    new_text = apply_managed_block(current, desired_config_lines(model, env.get("rtc_probed", False)))
    if new_text == current:
        return ("already", "the managed config.txt block is already up to date")
    io["backup"](path)
    io["write"](path, new_text)
    return ("done", f"wrote the managed AIO block to {path} (backup at {path}.pre-fix)")


def _apply_wifi_powersave(env, io):
    path = WIFI_POWERSAVE_CONF_PATH
    current = io["read"](path)
    if current is not None and "wifi.powersave=2" in current.replace(" ", ""):
        return ("already", f"{path} already turns Wi-Fi power-save off")
    io["backup"](path)
    io["write"](path, WIFI_POWERSAVE_CONF)
    return ("done", f"wrote {path}; delete it to restore the default")


def _apply_cm5_backlight(env, io):
    if env.get("backlight_installed"):
        return ("already", "clockworkpi-backlight is already installed")
    code = io["apt"](["clockworkpi-backlight"])
    return ("done", "installed clockworkpi-backlight") if code == 0 else ("failed", f"apt exit {code}")


def _apply_qt6_wayland(env, io):
    if env.get("qt6_wayland_installed"):
        return ("already", "qt6-wayland is already installed")
    code = io["apt"](["qt6-wayland"])
    return ("done", "installed qt6-wayland") if code == 0 else ("failed", f"apt exit {code}")


def _apply_eeprom_poweroff(env, io):
    text = env.get("eeprom_config_text")
    if text and "POWER_OFF_ON_HALT=1" in text.replace(" ", ""):
        return ("already", "POWER_OFF_ON_HALT is already set")
    # Consent-only and system specific: this does not rewrite the EEPROM itself (that stays a deliberate, named
    # hands-on step); it reports the exact command so the user runs it knowingly.
    if not text and not rpi_eeprom_available():
        return ("manual", RPI_EEPROM_UNAVAILABLE)
    return ("manual", "run: sudo rpi-eeprom-config --edit and add POWER_OFF_ON_HALT=1, then reboot "
                      "(back up first with: sudo rpi-eeprom-config > eeprom.pre-fix.conf)")


def _apply_ant2(env, io):
    path = DOCTOR_CONFIG_PATH
    current = io["read"](path)
    if current is None:
        return ("failed", f"could not read {path}")
    if "dtparam=ant2" in _config_line_list(current):
        return ("already", "dtparam=ant2 is already set")
    io["backup"](path)
    io["write"](path, current.rstrip("\n") + "\n\n[all]\ndtparam=ant2\n")
    return ("done", f"added dtparam=ant2 to {path} (backup at {path}.pre-fix)")


_FIXES_APPLY = {
    "config-txt": _apply_config_txt,
    "wifi-powersave": _apply_wifi_powersave,
    "cm5-backlight": _apply_cm5_backlight,
    "qt6-wayland": _apply_qt6_wayland,
    "eeprom-poweroff": _apply_eeprom_poweroff,
    "ant2": _apply_ant2,
}


def choose_fixes_to_apply(report, only):
    """The names the apply path will act on. With no --only: every SAFE appliable fix that is needed. With
    --only: exactly those named, so a consent fix is applied only when named. Returns (names, errors)."""
    by_name = {f.name: f for f in report}
    errors = []
    if only:
        names = []
        for n in only:
            f = by_name.get(n)
            if f is None:
                errors.append(f"unknown fix '{n}'")
            elif n not in FIXES_SAFE_APPLIABLE and n not in FIXES_CONSENT_APPLIABLE:
                errors.append(f"'{n}' is {f.cls} and report only, so it cannot be applied")
            else:
                names.append(n)
        return names, errors
    return [f.name for f in report if f.state == "needed" and f.name in FIXES_SAFE_APPLIABLE], errors


def fixes_apply_command(args, env=None, io=None, euid=None, ask=input, isatty=None, say=print):
    """sudo aiov2_ctl --fixes apply [--only NAME...] [--yes] [--on-battery]."""
    only, yes, on_battery_ok = [], False, False
    i = 0
    args = list(args)
    while i < len(args):
        a = args[i]
        if a == "--only":
            if i + 1 >= len(args):
                say("--only needs a fix name.")
                return 2
            only += [n for n in re.split(r"[,\s]+", args[i + 1]) if n]
            i += 1
        elif a in ("--yes", "-y"):
            yes = True
        elif a == "--on-battery":
            on_battery_ok = True
        else:
            say(f"Unknown option for --fixes apply: {a}")
            return 2
        i += 1
    euid = os.geteuid() if euid is None else euid
    if euid != 0:
        say("Applying fixes needs root. Run: sudo aiov2_ctl --fixes apply " + " ".join(args))
        return 1
    env = gather_fixes_env() if env is None else env
    io = default_fixes_io() if io is None else io
    report = evaluate_fixes(env)
    names, errors = choose_fixes_to_apply(report, only)
    for e in errors:
        say("Refused: " + e)
    if errors:
        return 2
    if not names:
        say("No fixes to apply." + ("" if only else " Run 'aiov2_ctl --fixes' to see what is available."))
        return 0
    by_name = {f.name: f for f in report}
    on_battery = env.get("on_battery")
    say("Plan:")
    for n in names:
        f = by_name[n]
        apt = " (apt" + (", refused on battery" if on_battery and not on_battery_ok else "") + ")" if n in FIXES_APT else ""
        say(f"  {n}: {f.title}{apt}")
    interactive = sys.stdin.isatty() if isatty is None else isatty
    if not yes:
        if not interactive:
            say("Not a terminal, so there is nobody to ask. Run it again with --yes.")
            return 1
        try:
            answer = ask("\nApply these fixes? [y/N]: ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            say("Nothing was changed.")
            return 0
    say("")
    failed = False
    for n in names:
        if n in FIXES_APT and on_battery and not on_battery_ok:
            say(f"  {n}: refused, this uConsole is on battery and the step uses apt. Plug in, or add --on-battery.")
            continue
        try:
            status, words = _FIXES_APPLY[n](env, io)
        except Exception as exc:
            status, words = "failed", f"{type(exc).__name__}: {exc}"
        say(f"  {n}: {status}: {words}")
        if status == "failed":
            failed = True
    say("")
    say("Done." if not failed else "Finished, but something failed (see above).")
    return 1 if failed else 0


def fixes_command(args, env=None, say=print):
    """aiov2_ctl --fixes [--json] | --count | apply ... . Read only unless 'apply' is given."""
    args = list(args)
    if args and args[0] == "apply":
        return fixes_apply_command(args[1:], env=env, say=say)
    if args == ["--count"]:
        report = evaluate_fixes(gather_fixes_env() if env is None else env)
        n = fixes_needed_count(report, "safe")
        if n:
            say(f"{n} fix(es) available: run aiov2_ctl --fixes")
        return 0
    if args not in ([], ["--json"]):
        say("Usage: aiov2_ctl --fixes [--json]\n       sudo aiov2_ctl --fixes apply [--only NAME...] [--yes] [--on-battery]")
        return 2
    report = evaluate_fixes(gather_fixes_env() if env is None else env)
    if args == ["--json"]:
        say(json.dumps({"version": 1, "fixes": [f.as_dict() for f in report],
                        "safe_needed": fixes_needed_count(report, "safe"),
                        "consent_needed": fixes_needed_count(report, "consent")}, indent=1))
    else:
        say(format_fixes(report))
    return 0


# ================================================================================================================
# ---- assess (defensive Wi-Fi self-assessment) BEGIN ---------------------------------------------------------
# Read-only reasoning over your OWN network, built on the passive backends above (collect_wifi_scan, the saved
# BSSID registry, monitor_run) and the owner-confirmed LAN checks (net_neighbors, and with --yes net_sweep and
# net_ports). All classification lives in the pure ops_gui.assess module; this block only gathers data and prints
# the findings. It never transmits: there is no call here to the active Wi-Fi modes (--wifi-active), the Marauder
# attack verbs or any deauthentication path, and the sweep and port-check owner-confirmation (--yes) is left
# intact. This is defence of your own network, never an attack on anyone else's.

def _assess_module():
    """The pure findings module, importable even from an installed copy of this script (a lone file in
    /usr/local/bin): use the same checkout-finding path the other ops_gui commands use, which also looks at
    the recorded install source, not only beside this file."""
    mod = _ops_gui_module("assess")
    if mod is None:
        raise ImportError("ops_gui.assess not found")
    return mod


def _assess_registry():
    """The saved BSSID registry as a baseline (newest facts per address), or {} when it cannot be read."""
    try:
        from ops_gui import registry
        reg = registry.Registry()
        reg.load()
        return reg.entries
    except Exception:
        return {}


def _assess_my_bssids():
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
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return out
    for line in res.stdout.splitlines():
        if line.startswith("yes:"):
            b = line[4:].strip().replace("\\:", ":").lower()
            if _MAC_RE.match(b):
                out.add(b)
    return out


def assess_command(args):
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

    def take(flag, default=None):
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

        def emit(rec):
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


# ---- USB-rail brown-out guard (issue #175) ------------------------------------------------------------------
# The internal MT7921 Wi-Fi+BT card (0e8d:7961) sits on the current-limited internal USB rail on the earlier
# AIO hardware. When it browns out we mark the unit, warn, and keep the rail off. The pure decision logic and
# the persisted marker live in ops_gui/usb_guard.py, loaded beside the controller like the other shared modules.

USB_GUARD_SETTLE_ENUM_S = 1.5        # let the card enumerate after the rail comes up
USB_GUARD_WATCH_S = 4.0              # the Bluetooth-init window where the brown-out bites


def _usb_guard_module():
    return _ops_gui_module("usb_guard")


def _cell_volts_now():
    """The rested cell voltage (OCV) right now, or None when it cannot be read."""
    try:
        summary = Telemetry.power_summary()
    except Exception:
        return None
    return summary.get("ocv") if summary else None


def usb_rail_on_guarded():
    """Turn the USB rail on, watching for the brown-out symptom on a not-yet-seen unit.
    A marked unit is enabled as asked (the app pre-warns and the user chose to override); an unmarked unit is
    sampled once and, if it browns out, marked affected and switched straight back off."""
    guard = _usb_guard_module()
    if guard is None:
        return GpioController.set_feature("USB", True)
    if guard.is_affected():
        status = GpioController.set_feature("USB", True)
        if status:
            return status
        print("Note: this unit is marked affected by the USB-rail brown-out issue "
              "(internal Wi-Fi/BT card). Wiki: " + guard.WIKI_URL)
        return 0
    if guard.is_checked():
        # already watched once on this unit with no symptom: enable straight away, no delay
        return GpioController.set_feature("USB", True)

    status = GpioController.set_feature("USB", True)
    if status:
        return status
    time.sleep(USB_GUARD_SETTLE_ENUM_S)
    card_mid = MT7921_USB_ID in usb_ids_present()
    time.sleep(USB_GUARD_WATCH_S)
    card_after = MT7921_USB_ID in usb_ids_present()

    # Only the unambiguous card-drop symptom is used at enable time: the cell voltage naturally
    # droops when the rail's ~1 A load comes on, so a pre-vs-post "sag" would false-positive on
    # fixed hardware. (symptom_seen keeps its voltage path for a future under-load monitor.)
    before = {"card": card_mid, "volts": None, "resets": None}
    after = {"card": card_after, "volts": None, "resets": None}
    note = guard.guard_usb_on(lambda: (before, after),
                              lambda: GpioController.set_feature("USB", False))
    if note:
        print(note)
    else:
        guard.mark_checked()        # clean watch: remember it so later enables are instant
    return 0


def usb_rail_check_command(args):
    """--usb-rail-check [--json]: say whether this unit is marked affected. Read only."""
    guard = _usb_guard_module()
    affected = bool(guard and guard.is_affected())
    if "--json" in args:
        print(json.dumps({"affected": affected,
                          "marker": (guard.marker_path() if guard else None),
                          "wiki": (guard.WIKI_URL if guard else None)}, indent=2))
        return 0
    if affected:
        print("USB rail brown-out guard: this unit is MARKED AFFECTED.")
        print("The internal USB rail is kept off to protect it; the app warns before any enable.")
        print("Swapped to a fixed board? Clear with: aiov2_ctl --usb-rail-clear")
        print("Wiki: " + guard.WIKI_URL)
    else:
        print("USB rail brown-out guard: no brown-out seen on this unit.")
    return 0


def usb_rail_clear_command():
    """--usb-rail-clear: forget the affected marker (e.g. after swapping to fixed hardware)."""
    if os.geteuid() != 0:
        return subprocess.call(["sudo", "aiov2_ctl", "--usb-rail-clear"])
    guard = _usb_guard_module()
    if guard is None:
        print("The USB-rail guard module (ops_gui.usb_guard) could not be found beside the controller.")
        return 1
    ok = guard.clear_affected()
    try:
        guard.clear_checked()
    except Exception:
        pass
    print("USB-rail brown-out marker cleared; the next enable will be re-checked."
          if ok else "Could not clear the USB-rail marker.")
    return 0 if ok else 1


def usb_rail_mark_command():
    """--usb-rail-mark: mark this unit as affected, for an owner who already knows their earlier
    hardware browns out. The app then warns before every USB-rail enable and keeps it off."""
    if os.geteuid() != 0:                 # the marker lives in the root-owned system dir
        return subprocess.call(["sudo", "aiov2_ctl", "--usb-rail-mark"])
    guard = _usb_guard_module()
    if guard is None:
        print("The USB-rail guard module (ops_gui.usb_guard) could not be found beside the controller.")
        return 1
    ok = guard.mark_affected(note="marked by the owner")
    print("This unit is now marked affected by the USB-rail brown-out issue. "
          "Clear with: aiov2_ctl --usb-rail-clear" if ok else "Could not write the USB-rail marker.")
    return 0 if ok else 1


def main():
    if sys.argv[1:] == ["--version"]:
        stamp = file_stamp(os.path.realpath(__file__))
        if stamp is None:
            print("Could not read the aiov2_ctl controller fingerprint.", file=sys.stderr)
            sys.exit(1)
        print(f"aiov2_ctl {__version__} (controller SHA-256 {stamp})")
        return

    if BOARD_PROFILE is None and (len(sys.argv) == 1 or sys.argv[1] in (
            "--app", "--gui", "--add-apps", "--sdr-recovery", "--wifi-active",
            "--apply-boot-rails", "--boot-rail", "--boot-rails-status", "--measure")):
        print(f"Cannot verify the board profile in {CONFIG_PATH}.", file=sys.stderr)
        sys.exit(1)

    apply_configured_resistance()
    notice = unfinished_notice_for(sys.argv[1] if len(sys.argv) > 1 else None, sys.argv[2:],
                                   sys.stdout.isatty(), pending_update)
    if notice:
        print(notice + "\n", file=sys.stderr)
    if len(sys.argv) == 1:
        for f, p in GPIO_MAP.items():
            print(f"{f}: {'ON' if GpioController.get_gpio(p) else 'OFF'}")
        return

    arg = sys.argv[1]

    if arg in ("--help", "-h"):
        print(HELP_TEXT)

    elif arg == "--install":
        sys.exit(install_command(sys.argv[2:]))

    elif arg == "--features":
        sys.exit(features_command(sys.argv[2:]))

    elif arg == "--system-updates":
        sys.exit(system_updates_command(sys.argv[2:]))

    elif arg == "--wiki-pictures":
        sys.exit(wiki_pictures_command(sys.argv[2:]))

    elif arg == "--installer":
        sys.exit(run_installer())

    elif arg == "--apply":
        sys.exit(apply_command(sys.argv[2:]))

    elif arg == "--repair":
        sys.exit(install_command(["--repair", *sys.argv[2:]]))

    elif arg == "--uninstall":
        sys.exit(uninstall_command(sys.argv[2:]))

    elif arg == "--restore-previous":
        sys.exit(restore_command(sys.argv[2:]))

    elif arg == "--update":
        sys.exit(update_self())

    elif arg == "--update-install":
        sys.exit(update_install_command(args=sys.argv[2:]))

    elif arg == "--channel":
        sys.exit(channel_command(sys.argv[2:]))

    elif arg == "--check-update":
        sys.exit(check_update_interactive())

    elif arg == "--status":
        if "--json" in sys.argv[2:]:
            print(json.dumps(shared_status(status_max_age(sys.argv[2:])), indent=2))
        else:
            show_status()

    elif arg == "--battery-guard":
        sys.exit(battery_guard_command(sys.argv[2:]))

    elif arg == "--brownout-check":
        sys.exit(brownout_command(sys.argv[2:]))

    elif arg == "--power":
        show_power_live()

    elif arg == "--crash":
        sys.exit(crash_command(sys.argv[2:]))

    elif arg == "--report":
        sys.exit(report_command(sys.argv[2:]))

    elif arg == "--home":
        sys.exit(home_command(sys.argv[2:]))

    elif arg == "--battery":
        sys.exit(battery_cli_command(sys.argv[2:]))

    elif arg == "--app":
        sys.exit(app_command(sys.argv[2:]))

    elif arg == "--watch":
        show_watch()

    elif arg == "--power-report":
        sys.exit(power_report_command(sys.argv[2:]))

    elif arg == "--power-profile":
        sys.exit(power_profile_command(sys.argv[2:]))

    elif arg == "--power-auto":
        sys.exit(power_auto_command(sys.argv[2:]))

    elif arg == "--benchmark":
        sys.exit(benchmark_command(sys.argv[2:]))

    elif arg == "--gui":
        run_gui()

    elif arg == "--autostart":
        sys.exit(enable_autostart())

    elif arg == "--no-autostart":
        sys.exit(disable_autostart())

    elif arg == "--mesh-on-boot":
        state = None
        if len(sys.argv) > 2:
            state = sys.argv[2].lower()
            if state not in ("on", "off", "status"):
                print("Usage: aiov2_ctl --mesh-on-boot [on|off|status]")
                sys.exit(1)
        if state == "status":
            print_mesh_on_boot_status()
            return
        sys.exit(0 if apply_mesh_on_boot(state != "off") else 1)

    elif arg == "--mesh-off-boot":
        sys.exit(0 if apply_mesh_on_boot(False) else 1)

    elif arg == "--boot-rail":
        if len(sys.argv) < 4:
            print("Usage: aiov2_ctl --boot-rail <FEATURE> on|off|status")
            sys.exit(1)

        feature = sys.argv[2].upper()
        state = sys.argv[3].lower()

        if feature not in GPIO_MAP or state not in ("on", "off", "status"):
            print("Usage: aiov2_ctl --boot-rail <FEATURE> on|off|status")
            sys.exit(1)

        if state == "status":
            rails = get_rails_on_boot_config(system_only=True)
            print(f"{feature} boot state: {'ON' if rails.get(feature, False) else 'OFF'}")
        else:
            if os.geteuid() != 0:
                rerun_with_sudo(["--boot-rail", feature, state])
            if not set_feature_on_boot(feature, state == "on"):
                print(f"Could not save the {feature} boot state.", file=sys.stderr)
                sys.exit(1)
            print(f"{feature} boot state set to {'ON' if state == 'on' else 'OFF'}")

    elif arg == "--sync-firmware-gpio":
        sys.exit(sync_firmware_gpio_command(sys.argv[2:]))

    elif arg == "--boot-rails-status":
        print_rails_on_boot_status()

    elif arg == "--apply-boot-rails":
        sys.exit(apply_rails_on_boot())

    elif arg == "--firmware-gpio":
        sys.exit(firmware_gpio_command(sys.argv[2:]))

    elif arg == "--sdr-recovery":
        stage = sys.argv[2] if len(sys.argv) > 2 else ""
        if stage not in ("prestart", "poststop", "check"):
            print("Usage: aiov2_ctl --sdr-recovery prestart|poststop|check")
            sys.exit(1)
        sys.exit(sdr_recovery(stage))

    elif arg == "--wifi-monitor":
        state = sys.argv[2].lower() if len(sys.argv) > 2 else ""
        if state not in ("on", "off", "status"):
            print("Usage: aiov2_ctl --wifi-monitor on|off|status")
            sys.exit(1)
        sys.exit(wifi_monitor(state))

    elif arg == "--sdr-biastee":
        state = sys.argv[2].lower() if len(sys.argv) > 2 else ""
        if state not in ("on", "off", "status"):
            print("Usage: aiov2_ctl --sdr-biastee on|off|status")
            sys.exit(1)
        sys.exit(sdr_biastee(state))

    elif arg == "--add-apps":
        sys.exit(add_apps())

    elif arg == "--wifi":
        sys.exit(wifi_command(sys.argv[2:]))

    elif arg == "--net":
        sys.exit(net_command(sys.argv[2:]))

    elif arg == "--assess":
        sys.exit(assess_command(sys.argv[2:]))

    elif arg == "--wifi-survey":
        sys.exit(survey_command(sys.argv[2:]))

    elif arg == "--wifi-listen":
        sys.exit(monitor_command(sys.argv[2:]))

    elif arg == "--wifi-active":
        sys.exit(wifi_active_command(sys.argv[2:]))

    elif arg == "--bt-scan":
        sys.exit(bt_command(sys.argv[2:]))

    elif arg == "--marauder":
        sys.exit(marauder_command(sys.argv[2:]))

    elif arg == "--flipper":
        sys.exit(flipper_command(sys.argv[2:]))

    elif arg == "--doctor":
        sys.exit(doctor_command())

    elif arg == "--radio-silence":
        sys.exit(radio_silence_command(sys.argv[2:]))

    elif arg == "--usb-rail-check":
        sys.exit(usb_rail_check_command(sys.argv[2:]))

    elif arg == "--usb-rail-clear":
        sys.exit(usb_rail_clear_command())
    elif arg == "--usb-rail-mark":
        sys.exit(usb_rail_mark_command())

    elif arg == "--fixes":
        sys.exit(fixes_command(sys.argv[2:]))

    elif arg == "--companions":
        sys.exit(show_companions(as_json="--json" in sys.argv[2:]))

    elif arg == "--setup-sudoers":
        sys.exit(setup_sudoers(remove="--remove" in sys.argv[2:]))

    elif arg == "--remove-apps":
        sys.exit(remove_apps())

    elif arg == "--fix-sdr":
        sys.exit(fix_sdr())

    elif arg == "--sync-rtc":
        sys.exit(sync_rtc())

    elif arg == "--boot-device":
        mode = sys.argv[2] if len(sys.argv) > 2 else "status"
        sys.exit(boot_device_command(mode))

    elif arg == "--measure":
        if len(sys.argv) < 3:
            print("Usage: aiov2_ctl --measure <FEATURE> [--seconds N] [--interval S] [--settle S]")
            sys.exit(1)
        
        feature = sys.argv[2]
        kwargs = {}
        
        # Parse optional arguments
        i = 3
        while i < len(sys.argv):
            if sys.argv[i] == "--seconds" and i + 1 < len(sys.argv):
                try:
                    kwargs["seconds"] = float(sys.argv[i + 1])
                    i += 2
                except ValueError:
                    print(f"Invalid value for --seconds: {sys.argv[i + 1]}")
                    sys.exit(1)
            elif sys.argv[i] == "--interval" and i + 1 < len(sys.argv):
                try:
                    kwargs["interval"] = float(sys.argv[i + 1])
                    i += 2
                except ValueError:
                    print(f"Invalid value for --interval: {sys.argv[i + 1]}")
                    sys.exit(1)
            elif sys.argv[i] == "--settle" and i + 1 < len(sys.argv):
                try:
                    kwargs["settle"] = float(sys.argv[i + 1])
                    i += 2
                except ValueError:
                    print(f"Invalid value for --settle: {sys.argv[i + 1]}")
                    sys.exit(1)
            else:
                print(f"Unknown argument: {sys.argv[i]}")
                sys.exit(1)
        
        sys.exit(measure_feature(feature, **kwargs))

    elif arg == "--decode":
        sys.exit(_ops_agent_cli("cli_decode", sys.argv[2:]))

    elif arg == "--transmit":
        sys.exit(_ops_agent_cli("cli_tx", sys.argv[2:]))

    elif arg in ("--record", "--calibrate", "--fm"):
        sys.exit(_ops_agent_cli("cli_sdr", sys.argv[1:]))

    elif arg in ("--satpasses", "--tiles", "--gps-time"):
        sys.exit(_ops_agent_cli("cli_geo", sys.argv[1:]))

    elif arg in ("--webaccess", "--mqtt", "--meshcore", "--phone-charge"):
        sys.exit(_ops_agent_cli("cli_link", sys.argv[1:]))

    elif arg in ("--csi", "--wardrive", "--traffic", "--ble-adv", "--remote-id", "--flock"):
        sys.exit(_ops_agent_cli("cli_sense", sys.argv[1:]))

    elif len(sys.argv) == 3:
        feature = arg.upper()
        state = sys.argv[2].lower()

        if feature not in GPIO_MAP or state not in ("on", "off"):
            print("Use --help")
            sys.exit(1)

        if feature == "USB" and state == "on":
            sys.exit(usb_rail_on_guarded())
        sys.exit(GpioController.set_feature(feature, state == "on"))

    else:
        print("Use --help")
        sys.exit(1)

if __name__ == "__main__":
    main()

