import shlex
import typing as _planner
from functools import lru_cache
from pathlib import Path
from .config import USER_CONFIG_PATH, _read_config, read_boot_flag
from .config import set_ethernet_overlay, set_fan_curve, sync_firmware_gpio_config, load_system_config
from .battery_size import set_battery_size
import fcntl
import hashlib
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping, MutableMapping
from typing import Any, Callable, Collection, Iterable, Literal, NamedTuple, NotRequired, Sequence, TYPE_CHECKING, TypedDict
from . import CONTROLLER_PATH, asset
from .adsb_feed import (
    ADSB_FEED_SERVICE, FEED_BAD_OPTION, FEED_FAILED, FEED_NO_DONGLE, READSB_DEFAULTS_PATH,
    adsb_feed_present, adsb_feed_wanted, biastee_dropin_path, readsb_reads_rtlsdr, remove_adsb_feed, sync_adsb_feed
)
from .common import (
    _directory_exists, checked_command, checked_output, command_status,
    call_command, compare_link, get_git_branch, get_git_root, install_call, is_trusted_file,
    origin_from_config, rerun_with_sudo, run_cmd, web_url_from_origin
)
from .config import (
    BACKUP_SUFFIX, CONFIG_PATH, GPIO_MAP, INSTALLED_PATH, INSTALL_META_PATH, INSTALL_RESULT_PATH,
    INSTALL_RESULT_VERSION, RAILS_BOOT_SERVICE, RAILS_BOOT_SERVICE_PATH, load_config,
    load_install_meta
)
from .desktop import OPS_SHORTCUTS, OPS_STARTUP_FILE
from .devices import (
    BT_ADAPTER, BT_SECONDS, COMPANION_UDEV_PATH, COMPANION_UDEV_RULES, MONITOR_CHANNELS,
    MONITOR_IFACE, MONITOR_SECONDS, MT7921_USB_ID, SURVEY_BANDS, SYSTEM_PACKAGES, USB_SYSFS_BASE,
    _lock_dir, ensure_companion_udev_rules
)
from .gpio import GpioController
from .power import POWER_PROFILES
from .release_check import (
    _git_bytes, check_release, forget_old_refusal, load_release_check, new_version_problem, release_check_line,
    save_release_check
)
from .rootcode import ROOT_CODE_DIR, install_root_code
from .service import print_mesh_on_boot_status_hint, report_and_disable_mesh_autostart_if_default
from .status import KERNEL_PACKAGES, remembered_apt_answer
from .telemetry import Telemetry


# ==============================
# Autostart (XDG)
# ==============================
AUTOSTART_DESKTOP = asset("autostart.desktop")

SYSTEM_DESKTOP_ENTRY = asset("aiov2_ctl.desktop")

INSTALLER_DESKTOP_ENTRY = asset("aiov2_ctl-installer.desktop")

RAILS_BOOT_SERVICE_UNIT = asset("aiov2-rails-boot.service")


def autostart_is_stale(text: str) -> bool:
    """Recognise our older entries, including the forced X11 version."""
    return "aiov2_ctl --gui" in (text or "") and text != AUTOSTART_DESKTOP


def check_tray_autostart(text: str, tray_running: bool) -> list[tuple[str, str]]:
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


def autostart_path() -> str:
    return os.path.expanduser("~/.config/autostart/aiov2_ctl.desktop")


def _autostart_exists(path: Path) -> bool:
    """Follow links and treat inaccessible entries as absent, as os.path.exists did."""
    try:
        path.stat()
    except (OSError, ValueError):
        return False
    return True


def enable_autostart() -> int:
    if os.geteuid() == 0:
        print("Do not run --autostart as root.")
        return 1

    path = Path(autostart_path())
    try:
        info = path.lstat()
    except FileNotFoundError:
        _atomic_write(str(path), AUTOSTART_DESKTOP, mode=0o600)
        print(f"Autostart enabled: {path}")
        return 0

    if not stat.S_ISREG(info.st_mode):
        print(f"Autostart entry is not a regular file. Check {path} before retrying.")
        return 1
    try:
        current = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        print(f"Could not read autostart entry {path}: {error}")
        return 1
    if not autostart_is_stale(current):
        print("Autostart already enabled.")
        return 0
    _atomic_write(str(path), AUTOSTART_DESKTOP, mode=info.st_mode & 0o777)
    print(f"Autostart updated: {path}")
    return 0


def disable_autostart() -> int:
    if os.geteuid() == 0:
        print("Do not run --no-autostart as root.")
        return 1

    path = Path(autostart_path())
    if _autostart_exists(path):
        path.unlink()
        print("Autostart disabled.")
    else:
        print("Autostart already disabled.")

    return 0

def read_os_release() -> dict[str, str]:
    info = {}
    try:
        with Path("/etc/os-release").open() as f:
            for line in f:
                if "=" not in line:
                    continue
                key, _, value = line.strip().partition("=")
                info[key] = value.strip('"')
    except OSError:
        pass
    return info


def meshtastic_repo_dir(info: Mapping[str, str] | None = None,
                        debian_version_path: str | Path = "/etc/debian_version") -> str:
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
        text = Path(debian_version_path).read_text().strip().lower()
    except OSError:
        return f"{prefix}_13"
    head = text.split(".")[0]
    if text.startswith("bookworm") or (head.isdigit() and int(head) <= 12):
        return f"{prefix}_12"
    return f"{prefix}_13"


def _meshtastic_repo_paths(apt_dir: str | Path) -> tuple[Path, Path, Path, Path]:
    apt_dir = Path(apt_dir)
    legacy = apt_dir / "sources.list.d/network:Meshtastic:beta.list"
    source = apt_dir / "sources.list.d/network_Meshtastic_beta.sources"
    old_key = apt_dir / "trusted.gpg.d/network_Meshtastic_beta.gpg"
    key = apt_dir / "keyrings/network_Meshtastic_beta.gpg"
    return legacy, source, old_key, key


def meshtastic_repo_notice(apt_dir: str | Path = "/etc/apt") -> str:
    """Inspect names only. Do not read key material, follow linked files or change APT."""
    legacy, _, old_key, _ = _meshtastic_repo_paths(apt_dir)
    found = []
    for path, label in ((old_key, "a key in APT's global trust directory"),
                        (legacy, "a legacy .list source file")):
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            continue
        except OSError:
            return "Meshtastic: could not check the legacy APT files. Review them manually."
        if not stat.S_ISREG(mode):
            return f"Meshtastic: unexpected file type at {path}. Review it manually before migration."
        found.append(label)
    if not found:
        return ""
    return ("Meshtastic: found " + " and ".join(found) + ". Review the old files before migrating to "
            "a repository-specific Signed-By key. Normal updates leave these files alone. "
            "The optional --add-apps migration also installs packages and may power the SDR.")


def ensure_meshtastic_repo(apt_dir: str | Path = "/etc/apt") -> bool:
    """Install a suite-specific deb822 source and migrate the old unscoped key.

    Download the key before replacing any files so a failed refresh leaves the
    existing repository usable. The legacy files belong to this repository.
    """
    legacy, source, old_key, key = _meshtastic_repo_paths(apt_dir)
    repo_dir = meshtastic_repo_dir()
    base = f"https://download.opensuse.org/repositories/network:/Meshtastic:/beta/{repo_dir}/"
    wanted = f"Types: deb\nURIs: {base}\nSuites: /\nSigned-By: {key}\n"

    # --extras meshtasticd keeps the same source in files of its own. Two entries with different keys stop apt.
    ours = (Path(apt_dir) / "sources.list.d/aiov2-extra-meshtasticd.sources", Path(apt_dir) / "keyrings/aiov2-extra-meshtasticd.asc")
    for entry in (source, legacy, old_key, key, *ours):
        if entry.is_symlink():
            raise ValueError(f"Refusing to replace a linked APT file: {entry}")
    before = {path: _apt_snapshot(path) for path in (key, source, legacy, old_key, *ours)}
    if before[ours[0]] is not None and before[ours[1]] is not None and before[legacy] is None and before[source] is None \
            and f"URIs: {base}\n".encode() in before[ours[0]][0]:
        return False
    if before[legacy] is not None:
        lines = before[legacy][0].decode().splitlines()
        if any(line.strip() and not line.lstrip().startswith("#") and
               not re.fullmatch(r"deb\s+(?:\[[^]]+\]\s+)?https?://download\.opensuse\.org/repositories/"
                                r"network:/Meshtastic:/beta/[^ ]+\s+/", line.strip()) for line in lines):
            raise ValueError(f"Unexpected package source in {legacy}")
    previous = before[source][0].decode().replace("\r\n", "\n") if before[source] is not None else None
    if previous is not None:
        if not re.fullmatch(r"Types: deb\nURIs: https://download\.opensuse\.org/repositories/"
                            r"network:/Meshtastic:/beta/[^\s]+/\nSuites: /\nSigned-By: " + re.escape(str(key)) +
                            r"\n?", previous):
            raise ValueError(f"Unexpected package source in {source}")

    # APT reads the scoped public key as _apt. Never widen permissions on
    # unknown key bytes or reuse a key that another account could write.
    scoped = before[key]
    current = (previous == wanted and scoped is not None and bool(scoped[0])
               and scoped[1] in (0o444, 0o644))
    after = dict(before)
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
        after[key] = (dearmoured, 0o644)
        after[source] = (wanted.encode(), 0o644)
    elif before[source] is not None and before[source][1] not in (0o444, 0o644):
        # Regenerate only the recognised stanza. A healthy key needs no download.
        after[source] = (wanted.encode(), 0o644)
    after[legacy] = after[old_key] = after[ours[0]] = after[ours[1]] = None
    if after == before:
        return False
    _publish_meshtastic_repo(before, after)
    return True


def _apt_snapshot(path: Path) -> tuple[bytes, int] | None:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(mode):
        raise OSError(f"Refusing to replace a non-regular APT file: {path}")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(mode):
            raise OSError(f"Refusing to replace a non-regular APT file: {path}")
        return stream.read(), mode & 0o777


def _check_apt_files(expected: dict[Path, tuple[bytes, int] | None]) -> None:
    for path, value in expected.items():
        if _apt_snapshot(path) != value:
            raise OSError(f"APT file changed independently: {path}")


def _set_apt_file(path: Path, value: tuple[bytes, int] | None,
                  expected: dict[Path, tuple[bytes, int] | None]) -> None:
    _check_apt_files(expected)
    if value is None:
        path.unlink()
        _fsync_dir(path.parent, strict=True)
    else:
        data, mode = value
        _atomic_write(path, data, mode=mode, binary=True, strict_sync=True,
                      before_replace=lambda: _check_apt_files(expected))


def _publish_meshtastic_repo(before: dict[Path, tuple[bytes, int] | None],
                             after: dict[Path, tuple[bytes, int] | None]) -> None:
    """Publish the scoped pair first, then retire both legacy files. Undo only our own changes."""
    expected = dict(before)
    attempted = []
    try:
        _check_apt_files(expected)
        for path, value in after.items():
            if value == before[path]:
                continue
            attempted.append(path)
            _set_apt_file(path, value, expected)
            expected[path] = value
        _check_apt_files(expected)
    except (OSError, KeyboardInterrupt) as failure:
        errors = []
        for path in reversed(attempted):
            try:
                if _apt_snapshot(path) != before[path]:
                    _set_apt_file(path, before[path], {path: after[path]})
            except OSError as exc:
                errors.append(f"{path}: {exc}")
        if errors:
            raise OSError("Meshtastic repository rollback incomplete: " + ", ".join(errors)) from failure
        raise


def apt_install(packages: Iterable[str], recommends: bool = False) -> list[str]:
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


def target_user() -> str | None:
    """The desktop user behind a sudo invocation."""
    user = os.environ.get("SUDO_USER")
    if user and user != "root":
        return user
    try:
        user = checked_output(["logname"], timeout=10).strip()
    except (subprocess.SubprocessError, OSError):
        user = ""
    if os.geteuid() and user in ("", "root"):                   # no login to name, or root's before a su
        try:
            return pwd.getpwuid(os.geteuid()).pw_name
        except KeyError:
            return None
    return user or None


def target_home(user: str | None = None) -> str | None:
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


def _optional_app_mode(path: Path, *, follow: bool = True) -> int:
    """Missing or inaccessible files fail the old exists/isfile checks even on Python 3.11."""
    try:
        return path.stat(follow_symlinks=follow).st_mode
    except (OSError, ValueError):
        return 0


def _publish_profile(path: Path, original: os.stat_result, text: str) -> None:
    """Replace only the profile we inspected, retaining its owner and access mode."""
    import secrets

    directory = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        temp = f".{path.name}.{secrets.token_hex(12)}.tmp"
        fd = os.open(temp, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                data = text.encode("utf-8")
                if stream.write(data) != len(data):
                    raise OSError("incomplete profile write")
                stream.flush()
                staged = os.fstat(fd)
                if (staged.st_uid, staged.st_gid) != (original.st_uid, original.st_gid):
                    os.fchown(fd, original.st_uid, original.st_gid)
                os.fchmod(fd, original.st_mode & 0o777)
                os.fsync(fd)
                current = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
                if (not os.path.samestat(current, original) or current.st_ctime_ns != original.st_ctime_ns
                        or current.st_mtime_ns != original.st_mtime_ns or current.st_size != original.st_size
                        or not os.path.samestat(staged, os.stat(temp, dir_fd=directory, follow_symlinks=False))):
                    raise OSError(f"{path} changed during repair")
            os.replace(temp, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            try:
                os.unlink(temp, dir_fd=directory)
            except FileNotFoundError:
                pass
            raise
        os.fsync(directory)
    finally:
        os.close(directory)


def prepare_pygpsclient_profile(warn: bool = False) -> None:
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
        path = Path(home) / name
        try:
            if not stat.S_ISREG(_optional_app_mode(path, follow=False)):
                continue
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                original = os.fstat(fd)
                if not stat.S_ISREG(original.st_mode):
                    continue
                lines = stream.read().decode("utf-8").split("\n")
                # Shared profiles are still readable even when they must not be rewritten.
                shadows_python |= any(
                    re.match(r"^\s*(?:export\s+)?PATH=", line)
                    and re.search(r"\$(?:PATH\b|\{PATH\})", line.partition(".pygpsclient/bin")[2])
                    for line in lines
                )
                if name in zsh_profiles and (original.st_nlink != 1 or os.listxattr(fd)):
                    print(f"Leaving {path} unchanged: shared file or extended attributes. Review it manually.")
                    continue
        except (OSError, UnicodeError):
            continue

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

            # Only rewrite installer stanzas. Custom paths may put system Python first.
            if stripped in (PYGPSCLIENT_PATH_LINE, 'export PATH="/home/"$(logname)"/.pygpsclient/bin:$PATH"'):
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
            _publish_profile(path, original, "\n".join(out))

    if warn and shadows_python:
        print("PyGPSClient puts its virtualenv first on PATH. If the tray cannot import PyQt6, "
              "start it with system Python: /usr/bin/python3 /usr/local/bin/aiov2_ctl --gui")


def finalize_pygpsclient() -> None:
    """
    Finish what the pygpsclient postinst leaves undone: the launcher it
    skips when its install script trips, the venv it builds as root inside
    the user's home, and a first-run config that finds the GPS.
    """
    user = target_user()
    home = target_home(user)
    if not home:
        return

    venv = Path(home) / ".pygpsclient"
    src = venv / "bin" / "pygpsclient"
    link = Path("/usr/local/bin/pygpsclient")

    if not stat.S_ISREG(_optional_app_mode(src)):
        return

    if not _optional_app_mode(link):
        print(f"Linking {link} → {src}")
        try:
            link.symlink_to(src)
        except OSError as exc:
            print(f"Could not create the pygpsclient launcher: {exc}")

    # A root-owned venv stops PyGPSClient's in-app updater installing into it.
    owner = pwd.getpwnam(user)
    if venv.stat().st_uid != owner.pw_uid:
        print(f"Handing {venv} back to {user}…")
        call_command(["chown", "-R", f"{owner.pw_uid}:{owner.pw_gid}", str(venv)])

    # With no config PyGPSClient preselects the first scanned port,
    # /dev/ttyACM0 — the uConsole keyboard. /dev/serial0 is the GPS UART and,
    # being a symlink, is left out of the scan, so as the user-defined port
    # it is listed first and selected.
    config = Path(home) / "pygpsclient.json"
    if not _optional_app_mode(config):
        print(f"Pointing PyGPSClient at the GPS UART → {config}")
        config.write_text(PYGPSCLIENT_CONFIG)
        os.chown(config, owner.pw_uid, owner.pw_gid)


def readsb_json_present() -> bool:
    return stat.S_ISREG(_optional_app_mode(Path("/run/readsb/aircraft.json")))


def readsb_service_running() -> bool:
    """
    A decoder only counts if the unit is settled. readsb writes its json
    before it opens the SDR, so with no dongle attached the files appear
    and are then wiped again by the Restart=always loop.
    """
    out = subprocess.run(
        ["systemctl", "is-active", "readsb"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
        timeout=10,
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

SDR_RECOVERY_DROPIN = asset("10-aiov2-sdr-recovery.conf")

SDR_BIASTEE_DROPIN = asset("20-aiov2-sdr-biastee.conf").format(RTL_BIAST=RTL_BIAST)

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

SDR_WATCHDOG_SERVICE_UNIT = asset("aiov2-sdr-watchdog.service")

SDR_WATCHDOG_TIMER_UNIT = asset("aiov2-sdr-watchdog.timer")


def rtlsdr_present() -> bool:
    """True if an RTL2832U is on the USB bus."""
    out = GpioController.run(["lsusb"]) or ""
    return "0bda:2832" in out or "0bda:2838" in out


def dvb_driver_loaded() -> bool:
    return "dvb_usb_rtl28xxu" in (GpioController.run(["lsmod"]) or "")


def rtlsdr_usable() -> bool:
    """True if librtlsdr can claim the tuner (no DVB driver in the way)."""
    return rtlsdr_present() and not dvb_driver_loaded()


def set_sdr_rail(state: bool) -> bool:
    pin = GPIO_MAP.get("SDR")
    if pin is None:
        return False
    return GpioController.set_gpio(pin, state) == 0


def wait_for_rtlsdr(seconds: float = 10, check: Callable[[], bool] | None = None) -> bool:
    check = check or rtlsdr_present
    for _ in range(seconds):
        time.sleep(1)
        if check():
            return True
    return False


def cycle_sdr_rail() -> bool:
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


def unload_dvb_driver() -> bool:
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
        call_command(["modprobe", "-r", mod],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    removed = not dvb_driver_loaded()

    set_sdr_rail(True)
    wait_for_rtlsdr()

    if not removed:
        print("dvb_usb_rtl28xxu is still loaded; a reboot will apply the blacklist.")

    return removed


def ensure_sdr_driver() -> bool:
    """
    Keep the kernel DVB-T driver off the RTL2832U.

    Left to itself, dvb_usb_rtl28xxu binds the tuner at enumeration and
    librtlsdr consumers — readsb, SDR++, rtl_433 — fail with
    `usb_claim_interface error -6`. Blacklisting it is a standard
    RTL-SDR setup step and this board is no exception.
    """
    path = Path(SDR_BLACKLIST_PATH)
    try:
        current = path.read_text()
    except OSError:
        current = None

    if current != SDR_BLACKLIST:
        print(f"Blacklisting the DVB-T driver → {SDR_BLACKLIST_PATH}")
        path.write_text(SDR_BLACKLIST)
        path.chmod(0o644)

    ensure_sdr_udev_rules()

    return unload_dvb_driver()


def ensure_sdr_udev_rules() -> None:
    """Keep USB autosuspend away from the tuner."""
    path = Path(SDR_UDEV_PATH)
    try:
        current = path.read_text()
    except OSError:
        current = None

    if current == SDR_UDEV_RULES:
        return

    print(f"Disabling USB autosuspend for the tuner → {SDR_UDEV_PATH}")
    path.write_text(SDR_UDEV_RULES)
    path.chmod(0o644)

    call_command(["udevadm", "control", "--reload-rules"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def ensure_rtlsdr_ready() -> bool:
    """Get the on-board tuner into a state librtlsdr can open."""
    ensure_sdr_driver()

    if rtlsdr_usable():
        return True

    if not rtlsdr_present():
        print("No RTL-SDR on the USB bus; attempting recovery…")
        cycle_sdr_rail()

    return rtlsdr_usable()


def ensure_adsb_decoder() -> dict[str, str] | None:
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
    if adsb_feed_wanted() and not shutil.which("rtl_sdr"):
        apt_install(["rtl-sdr"])
    status, words = sync_adsb_feed()
    if words:
        print(f"ADS-B: {words}.")

    call_command(["systemctl", "start", "readsb"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    for _ in range(10):
        if readsb_service_running():
            return None
        time.sleep(1)

    # A readsb that dies mid-stream can leave the tuner wedged: it drops
    # off the bus and re-enumerates at full speed with failing descriptor
    # reads. Stop the restart loop, power cycle the rail, and retry once.
    # A readsb that cannot read the dongle at all did not fail because of it.
    direct = not adsb_feed_present() and readsb_reads_rtlsdr()
    print("readsb did not come up; recovering the tuner…" if direct else "readsb did not come up.")
    call_command(["systemctl", "stop", "readsb"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)

    if direct and ensure_rtlsdr_ready():
        call_command(["systemctl", "start", "readsb"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(10):
            if readsb_service_running():
                return None
            time.sleep(1)
        call_command(["systemctl", "stop", "readsb"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    print("No SDR decoder running; running readsb net-only for the install…")
    print("(tar1090 only needs aircraft.json to exist to complete setup.)")

    defaults = Path("/etc/default/readsb")
    try:
        original = defaults.read_text()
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

    defaults.write_text(patched)

    call_command(["systemctl", "restart", "readsb"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    handle = {"defaults": str(defaults), "original": original}

    for _ in range(15):
        if readsb_service_running():
            return handle
        time.sleep(1)

    print("Could not get a decoder to produce aircraft.json.")
    return handle


def stop_temp_decoder(handle: Mapping[str, str]) -> None:
    """Put the receiver config back the way we found it."""
    if not handle:
        return

    try:
        Path(handle["defaults"]).write_text(handle["original"])
    except OSError as exc:
        print(f"Could not restore {handle['defaults']}: {exc}")
        return

    # tar1090's postinst leaves readsb stopped and disabled on purpose —
    # the launcher starts it on demand — so only reload a running unit.
    if subprocess.run(
        ["systemctl", "is-active", "readsb"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=10,
    ).returncode == 0:
        call_command(["systemctl", "restart", "readsb"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def configure_meshtasticd_gpiochip() -> None:
    """Point meshtasticd's LoRa config at the RP1 gpiochip used on Pi 5 / CM5."""
    yaml_path = Path("/etc/meshtasticd/config.yaml")
    if not _optional_app_mode(yaml_path):
        return
    try:
        content = yaml_path.read_text()
        if re.search(r"^[ \t]*gpiochip:", content, flags=re.MULTILINE):
            return
        content = re.sub(r"^([Ll]ora:.*)$", r"\1\n  gpiochip: 15", content, count=1, flags=re.MULTILINE)
        yaml_path.write_text(content)
        print(f"Configured {yaml_path}: added gpiochip: 15 under Lora:")
    except Exception as e:
        print(f"Warning: failed to configure {yaml_path}: {e}")


# Packages that only the HackerGadgets apt source provides.
HACKERGADGETS_PACKAGES = ("hackergadgets-uconsole-aio-board", "meshtastic-mui", "sdrpp-brown",
                          "pygpsclient", "tar1090")


def hackergadgets_repo_available(run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> bool:
    """Does apt know where to get the board package? False when the HackerGadgets source is not configured,
    as on Kali or plain Debian, so --add-apps can say so instead of failing every install."""
    try:
        r = run(["apt-cache", "policy", HACKERGADGETS_PACKAGES[0]],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=15, env=english_env())
    except (OSError, subprocess.SubprocessError):
        return False
    out = r.stdout or ""
    return r.returncode == 0 and "Candidate:" in out and "Candidate: (none)" not in out


def hackergadgets_repo_missing_message(info: Mapping[str, str] | None = None) -> str:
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


def is_pi_os(info: Mapping[str, str] | None = None) -> bool:
    """Raspberry Pi OS (raspbian ID on 32-bit, debian ID plus the raspi.list source on 64-bit)."""
    info = read_os_release() if info is None else info
    if info.get("ID", "").lower() == "raspbian":
        return True
    if info.get("ID", "").lower() != "debian":
        return False
    sources = Path("/etc/apt/sources.list.d")
    return any(_optional_app_mode(sources / name) for name in ("raspi.list", "raspi.sources"))


def add_apps() -> int:
    from .cli import POST_INSTALL_TIPS, draw_header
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

        try:
            prepare_pygpsclient_profile()
        except OSError as exc:
            failed.append(f"PyGPSClient profile preparation: {exc}")
        else:
            failed += apt_install(["pygpsclient"])
            try:
                finalize_pygpsclient()
                prepare_pygpsclient_profile(warn=True)
            except OSError as exc:
                failed.append(f"PyGPSClient profile setup: {exc}")

        decoder = ensure_adsb_decoder()
        try:
            failed += apt_install(["tar1090"])
        finally:
            stop_temp_decoder(decoder)
        # tar1090's installer can replace readsb with a build that reads the dongle itself.
        status, words = sync_adsb_feed()
        if status == "failed":
            failed.append(f"ADS-B feed: {words}")
    finally:
        if not sdr_original_state:
            print("Restoring SDR original status...")
            if GpioController.set_feature("SDR", False):
                print("Could not restore the SDR rail.")
                failed.append("SDR rail restoration")

    # tar1090 starts readsb on demand, so keep it out of OS autostart. Meshtastic
    # autostart is handled below by the mesh_on_boot setting.
    try:
        disabled = install_call(["systemctl", "disable", "readsb.service"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0
    except OSError:
        disabled = False
    if not disabled:
        failed.append("Disabling readsb.service at boot")

    if failed:
        print("\nInstallation finished with errors.")
        print("These installation steps failed:")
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
                install_call(["reboot"])
                break
            if resp in ("n", "no"):
                print("Please remember to reboot later.")
                break

    return 1 if failed else 0


def _remove_readsb_path(path: Path) -> None:
    # Remove a link itself, even if dangling or pointing at a directory.
    mode = _optional_app_mode(path, follow=False)
    if not mode:
        return
    try:
        if stat.S_ISDIR(mode):
            shutil.rmtree(path)
        else:
            path.unlink()
    except Exception as e:
        print(f"Warning: Failed to remove {path}: {e}")


def remove_apps() -> int:
    from .cli import draw_header
    if os.geteuid() != 0:
        print("This command requires sudo.")
        print("Run: sudo aiov2_ctl --remove-apps")
        return 1

    if not sync_firmware_gpio_config(remove=True):
        return 1

    draw_header("Removing HackerGadgets AIO applications")

    print("Stopping related services before removal...")
    install_call(["systemctl", "disable", "--now", "readsb.service", "meshtasticd.service"])
    for packages in (("meshtastic-mui", "sdrpp-brown", "tar1090", "pygpsclient"),
                     ("hackergadgets-uconsole-aio-board",)):
        if _apt_call(["apt-get", "remove", *packages, "-y"]):
            print("Package removal failed. Stopping before file cleanup. Check the apt output and retry.")
            return 1

    # No -y here: autoremove can pick up packages unrelated to this tool,
    # so let apt show the list and ask. Skipped when not interactive.
    if sys.stdin.isatty():
        print("\nRunning apt autoremove. Check the list before agreeing.")
        install_call(["apt-get", "autoremove"])
    else:
        print("\nSkipping apt autoremove (not interactive). Run it yourself if wanted.")

    print("=== Starting readsb Cleanup Process ===")
    remove_adsb_feed(restart=False)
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
        _remove_readsb_path(Path(path))

    install_call(["systemctl", "daemon-reload"])

    uninstall_script = "/usr/local/share/tar1090/uninstall.sh"
    if stat.S_ISREG(_optional_app_mode(Path(uninstall_script))):
        print("Found tar1090 web interface. Running map uninstaller...")
        install_call(["/bin/bash", uninstall_script])
    else:
        print("tar1090 web interface not detected or already removed.")

    print("=== Cleanup complete! readsb components have been removed. ===")

    yaml_path = Path("/etc/meshtasticd/config.yaml")
    if _optional_app_mode(yaml_path):
        try:
            yaml_path.unlink()
            print(f"Removed {yaml_path}")
        except Exception as e:
            print(f"Warning: Failed to remove {yaml_path}: {e}")

    print("\nApplications removed.")
    return 0



def fix_sdr() -> int:
    from .cli import draw_header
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


def read_sysfs(path: str | Path) -> str | None:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def rtlsdr_sysfs() -> str | None:
    """sysfs directory of the on-board RTL2832U, or None."""
    base = Path("/sys/bus/usb/devices")
    try:
        devices = list(base.iterdir())
    except OSError:
        return None

    found = [dev for dev in devices if read_sysfs(dev / "idVendor") == "0bda"
             and read_sysfs(dev / "idProduct") in ("2832", "2838")]
    # The board's own receiver names itself. An extra USB one must not be reset or judged in its place.
    for dev in found:
        if (read_sysfs(dev / "manufacturer") or "").lower() == "hackergadgets":
            return str(dev)
    return str(found[0]) if found else None


def rtlsdr_high_speed() -> bool:
    """A wedged tuner re-enumerates at full speed (12M) or not at all."""
    dev = rtlsdr_sysfs()
    return dev is not None and read_sysfs(Path(dev) / "speed") == "480"


def rtlsdr_in_use() -> bool:
    """True if another program (SDR++, gqrx, …) holds the tuner open."""
    dev = rtlsdr_sysfs()
    if not dev:
        return False

    try:
        node = "/dev/bus/usb/%03d/%03d" % (
            int(read_sysfs(Path(dev) / "busnum")),
            int(read_sysfs(Path(dev) / "devnum")),
        )
        return command_status(
            ["fuser", "-s", node], timeout=5,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL) != 1
    except (TypeError, ValueError, OSError, subprocess.TimeoutExpired):
        # An unreadable USB identity or missing fuser cannot prove it is free.
        return True


def readsb_uses_rtlsdr(args: list[str]) -> bool:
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


def readsb_stalled(grace: float = 150, stale: float = 90) -> bool:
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
        with Path("/run/readsb/stats.json").open() as f:
            stats = json.load(f)
        stamp = stats["now"]
        samples = stats["last1min"]["local"]["samples_processed"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        # A missing or partially written report cannot justify stopping readsb.
        return False

    now = time.time()
    if type(stamp) not in (int, float) or not 0 < stamp <= now:
        return False
    if type(samples) is not int or samples < 0:
        return False
    return now - stamp >= stale or samples == 0


def measured_sdr_state() -> bool | None:
    """Never power cycle on the strength of an undriven pin default."""
    state, source = GpioController.get_pin_state(GPIO_MAP["SDR"])
    return state if source in ("pinctrl", "gpiod") else None


# What readsb says when its options, not the dongle, are the reason it stopped.
READSB_OPTION_FAULTS = re.compile(r"not recognized; supported SDR types|Unknown device type|unrecognized option|"
                                  r"invalid option|requires an argument|Too many arguments|Address already in use")


def sdr_run_lost_the_dongle() -> bool:
    """Whether the run systemd has just ended failed because of the dongle. Only that is worth a power cycle."""
    status = os.environ.get("EXIT_STATUS", "")
    if os.environ.get("AIOV2_ADSB_FEED") == "1":
        # The feed says so itself. Before it starts, a tuner that is not there (the bias tee hook fails) says it.
        return status == str(FEED_NO_DONGLE) or (
            status not in (str(FEED_BAD_OPTION), str(FEED_FAILED)) and not rtlsdr_high_speed())
    if status == "64" or not readsb_reads_rtlsdr():         # 64: readsb could not read its options
        return False
    run = os.environ.get("INVOCATION_ID")
    log = GpioController.run(["journalctl", "-b", f"_SYSTEMD_INVOCATION_ID={run}", "-n", "200", "-o", "cat", "-q",
                              "--no-pager"]) if run else ""
    return not READSB_OPTION_FAULTS.search(log or "")


def sdr_recovery(stage: str) -> int:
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
        if not sdr_run_lost_the_dongle():
            print("The dongle was not the reason, so the SDR rail is left alone.")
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
        if call_command(["systemctl", "stop", "readsb"]) != 0:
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
            call_command(["systemctl", "start", "readsb"])

    return 0


def sdr_biastee(state: str) -> int:
    """Power the SDR antenna input (bias tee) whenever readsb runs."""
    dropin = Path(biastee_dropin_path())
    if state == "status":
        try:
            dropin.stat()
        except FileNotFoundError:
            print("SDR bias tee for readsb: OFF")
        except OSError as exc:
            print(f"Cannot check the bias tee setting: {exc}")
            return 1
        else:
            print("SDR bias tee for readsb: ON")
        return 0

    if state not in ("on", "off"):
        return 1
    if os.geteuid() != 0:
        rerun_with_sudo(["--sdr-biastee", state])

    available = Path(RTL_BIAST).is_file() and os.access(RTL_BIAST, os.X_OK)
    if state == "on" and not available:
        print(f"Cannot run {RTL_BIAST}. Repair the Software radio feature first.")
        return 1

    active = call_command(["systemctl", "is-active", "--quiet", "readsb"])
    if active not in (0, 3, 4):
        print("Cannot check readsb. The bias tee setting is unchanged.")
        return 1
    readsb_active = active == 0
    try:
        if state == "on":
            _atomic_write(dropin, SDR_BIASTEE_DROPIN)
        else:
            dropin.unlink(missing_ok=True)
    except OSError as exc:
        print(f"Cannot update {dropin}: {exc}")
        return 1

    if call_command(["systemctl", "daemon-reload"]):
        print("Setting saved, but systemd did not reload it. Retry before relying on antenna power.")
        return 1

    def biast_off() -> bool:
        if available:
            try:
                if not call_command([RTL_BIAST, "-d", "0", "-b", "0"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL):
                    return True
            except OSError as exc:
                print(f"Cannot run {RTL_BIAST}: {exc}")
        print("Automatic bias tee disabled. Antenna power off is unconfirmed. Check rtl_biast and retry.")
        return False

    if readsb_active and state == "on":
        if call_command(["systemctl", "restart", "readsb"]):
            print("Setting saved, but readsb did not restart. Antenna power is unconfirmed.")
            return 1
    elif readsb_active:
        if not available:
            print("Automatic bias tee disabled. Cannot confirm power off without rtl_biast.")
            return 1
        if call_command(["systemctl", "stop", "readsb"]):
            print("Cannot stop readsb. Antenna power off is unconfirmed.")
            return 1
        try:
            confirmed = biast_off()
        finally:
            restarted = call_command(["systemctl", "start", "readsb"]) == 0
        if not restarted:
            print("Failed to start readsb again. Check its service status.")
        if not confirmed or not restarted:
            return 1
    elif state == "off" and rtlsdr_present():
        if rtlsdr_in_use():
            print("Automatic bias tee disabled. Tuner busy, so antenna power off is unconfirmed.")
            return 1
        if not biast_off():
            return 1

    print(f"SDR bias tee for readsb set to {state.upper()}")
    if state == "on" and not readsb_active:
        print("It switches on the next time readsb starts.")
    elif state == "on" and adsb_feed_present():
        print("It switches on when the ADS-B feed opens the dongle, a few seconds after readsb starts.")
    return 0


def wifi_monitor(state: str) -> int:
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
        call_command(["nmcli", "general", "reload", "conf"])
    else:
        print("NetworkManager not found; the setting applies once it runs.")

    print(f"USB WiFi reserved for monitor mode: {state.upper()}")
    if state == "on":
        print("Start monitor mode with: sudo airmon-ng start wlan1")
        print("Skip 'airmon-ng check kill'; it takes the onboard WiFi down too.")
    return 0


def sync_rtc() -> int:
    if os.geteuid() != 0:
        print("RTC sync requires sudo.")
        print("Run: sudo aiov2_ctl --sync-rtc")
        return 1

    if not shutil.which("hwclock"):
        print("hwclock not found. RTC sync skipped.")
        return 1

    print("Syncing system time to RTC…")
    rc = call_command(["hwclock", "-w"])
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


def have_rpi_eeprom_config() -> bool:
    return shutil.which("rpi-eeprom-config") is not None


RPI_EEPROM_UNAVAILABLE = "rpi-eeprom is not available on this distro (it is packaged for Raspberry Pi OS only)."


def rpi_eeprom_available(info: Mapping[str, str] | None = None,
                         which: Callable[[str], str | None] | None = None) -> bool:
    """rpi-eeprom-config is installed, or this is Pi OS where apt can install it. False on Kali and plain Debian,
    where suggesting `apt install rpi-eeprom` would only fail."""
    return (which or shutil.which)("rpi-eeprom-config") is not None or is_pi_os(info)


def rpi_eeprom_hint(command: str, info: Mapping[str, str] | None = None,
                    which: Callable[[str], str | None] | None = None) -> str:
    """`command` where rpi-eeprom can be had, else say it is not available here."""
    return command if rpi_eeprom_available(info, which) else RPI_EEPROM_UNAVAILABLE


def parse_eeprom_boot_order(config: str) -> tuple[int, str] | None:
    """Locate a single global BOOT_ORDER in recognised EEPROM config text."""
    # splitlines also recognises vertical tabs and Unicode separators, which
    # could make a commented-out order look like a separate assignment.
    if any(not char.isprintable() and char not in "\t\r\n" for char in config):
        return None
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


def get_boot_order() -> str | None:
    if not have_rpi_eeprom_config():
        return None
    try:
        out = checked_output(
            ["rpi-eeprom-config"], stderr=subprocess.DEVNULL, timeout=15,
        )
    except (subprocess.SubprocessError, OSError, UnicodeDecodeError):
        return None
    parsed = parse_eeprom_boot_order(out)
    return parsed[1] if parsed else None


def set_boot_order(order: str) -> int:
    if not have_rpi_eeprom_config():
        print("Missing rpi-eeprom-config.")
        print(rpi_eeprom_hint("Try: sudo apt install rpi-eeprom"))
        return 1
    if order not in (SD_FIRST_BOOT_ORDER, NVME_FIRST_BOOT_ORDER):
        print("Unsupported boot order.")
        return 1
    try:
        current = checked_output(
            ["rpi-eeprom-config"], timeout=15,
        )
    except (subprocess.SubprocessError, OSError, UnicodeDecodeError) as exc:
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
            checked_command(["rpi-eeprom-config", "--apply", config.name], timeout=120)
    except (subprocess.SubprocessError, OSError) as exc:
        print(f"Failed to apply EEPROM config: {exc}")
        return 1
    return 0


def current_root_device() -> str:
    try:
        return checked_output(
            ["findmnt", "-n", "-o", "SOURCE", "/"],
            stderr=subprocess.DEVNULL,
            timeout=10,
        ).strip()
    except Exception:
        return "unknown"


def current_boot_device_guess(rootdev: str | None = None) -> str:
    if rootdev is None:
        rootdev = current_root_device()

    if rootdev.startswith("/dev/nvme"):
        return "nvme"
    if rootdev.startswith("/dev/mmcblk") or rootdev.startswith("/dev/sd"):
        return "sd"

    return "unknown"


def boot_device_mode_from_order(order: str | None) -> str:
    if order == SD_FIRST_BOOT_ORDER:
        return "SD/eMMC first, NVMe fallback"
    if order == NVME_FIRST_BOOT_ORDER:
        return "NVMe first, SD/eMMC fallback"
    if not order:
        return "unknown"
    return "custom/unknown"


def print_boot_device_status() -> None:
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


def maybe_prompt_reboot() -> None:
    if not sys.stdin.isatty():
        print("Reboot required for boot order change to take effect.")
        return

    print()
    ans = input("Reboot now? [y/N] ").strip().lower()
    if ans in ("y", "yes"):
        call_command(["systemctl", "reboot"])
    else:
        print("Not rebooting. Change takes effect after next reboot.")


def boot_device_command(mode: str) -> int:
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


def _installer_target_exists(path: str | Path) -> bool:
    """Follow links, treating missing and inaccessible targets as absent."""
    if not path:
        return False
    try:
        Path(path).stat()
    except (OSError, ValueError):
        return False
    return True


def ensure_system_packages(say: Callable[[str], object] = print) -> bool:
    """Install the apt packages this program relies on, if they are missing. Never fatal."""
    missing = [pkg for pkg, path in SYSTEM_PACKAGES.items() if not _installer_target_exists(path)]
    if not missing:
        return True
    say(f"Installing required packages: {', '.join(missing)}\n")
    try:
        checked_command(apt_install_argv(missing), env=apt_quiet_env(), stdin=subprocess.DEVNULL, timeout=1800)
        return True
    except (OSError, subprocess.SubprocessError):
        say(f"Could not install {', '.join(missing)}. Run: sudo apt install {' '.join(missing)}\n")
        return False


def ensure_sudo_path_link(dst: str | Path) -> None:
    """
    sudo's secure_path does not include /usr/local/bin on every distro
    (Kali, for one), which breaks the documented `sudo aiov2_ctl ...`
    commands. Drop a symlink somewhere secure_path does cover.
    """
    try:
        out = checked_output(
            ["sudo", "-n", "sh", "-c", "printf %s \"$PATH\""],
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        sudo_path = out.split(":")
    except (subprocess.SubprocessError, OSError):
        return

    target = Path(dst)
    search = {Path(entry) for entry in sudo_path if entry}
    if target.parent in search:
        return

    for folder in SUDO_LINK_DIRS:
        candidate = Path(folder)
        if candidate not in search:
            continue
        link = candidate / target.name
        # Create exclusively. A package or a local administrator may own an
        # existing shortcut, including a temporarily dangling one.
        try:
            link.symlink_to(target)
        except FileExistsError:
            if not _controller_link(link, target):
                print(f"Keeping existing {link}. Use sudo {target} to run this controller.")
            return
        print(f"sudo does not search {target.parent}; linked {link} → {target}\n")
        return


def _controller_link(link: Path, target: Path) -> bool:
    """Match the direct link written by the installer, even after target removal."""
    try:
        return link.readlink() == target
    except (OSError, ValueError):
        return False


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
APP_FILES = (str(Path("ops_gui") / "__main__.py"), "ops.py")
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
ADSB_FEED_PLAN = (f"If this readsb cannot read the dongle itself (Debian 13's cannot), write {ADSB_FEED_SERVICE}, which "
                  f"reads it for readsb and runs only while readsb does. Your {READSB_DEFAULTS_PATH} is not changed and "
                  f"a stopped readsb stays stopped. It is taken away once readsb no longer needs it.")

FEATURES = (
    {"key": "core", "title": "Controller and command line",
     "summary": "The aiov2_ctl command, rail control, bash completion and the rules that let it work without a password.",
     "required": True, "default": True, "apt": (), "hardware": "aio_board", "needs": ()},
    {"key": "tray", "title": "Tray",
     "summary": "The tray icon for rails and services (aiov2_ctl --gui) and its start-menu entry.",
     "required": False, "default": True, "apt": ("python3-pyqt6", "qt6-wayland"), "hardware": "desktop", "needs": ("core",)},
    {"key": "app", "title": "Ops app",
     "summary": "The uConsole Ops window: rails, radios, GPS, LoRa and SDR in one place.",
     "required": False, "default": True, "apt": ("git", "python3-pyqt6", "fonts-spleen", "fonts-terminus", "fontconfig", "age", "python3-numpy", "qt6-wayland"),
     "hardware": "desktop",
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
    {"key": "gpsspeed", "title": "Steady GPS",
     "summary": "Fixes gpsd at the board receiver's speed (9600), so the GPS is heard about a second after its rail "
                "comes on instead of sometimes staying lost. It applies to every GPS gpsd reads, so leave it off if "
                "you also use a serial GPS at another speed.",
     "required": False, "default": False, "apt": (), "hardware": "aio_board", "needs": ("gps",)},
    {"key": "windows", "title": "Open windows",
     "summary": "wlrctl, a very small program that lets the Ops app list, switch and close windows on a Wayland desktop. "
                "Turn the tab on in Settings > Tabs.",
     "required": False, "default": False, "apt": ("wlrctl",), "hardware": "desktop", "needs": ("app",)},
    {"key": "voice", "title": "Spoken voice",
     "summary": "espeak-ng, a small robotic voice that works offline. The Ops app uses it to read kit tests aloud, once "
                "you turn that on in Settings > Accessibility.",
     "required": False, "default": False, "apt": ("espeak-ng",), "hardware": "desktop", "needs": ("app",)},
    {"key": "localai", "title": "Local AI model",
     "summary": "A small model that runs on the uConsole, for Squelch and the Local AI tab. It works offline and "
                "needs no account. It is a big download, about 1.2 GB, and its engine is built here, which takes about six "
                "minutes on a CM5 and longer on a CM4. It needs 4 GB of memory or more.",
     "required": False, "default": False,
     "apt": ("python3-venv", "python3-pip", "python3-numpy", "python3-jinja2", "python3-diskcache",
             "python3-typing-extensions", "cmake", "ninja-build", "build-essential"),
     "hardware": "desktop", "needs": ("app",)},
    {"key": "mesh", "title": "LoRa mesh",
     "summary": "meshtasticd, the service that runs the LoRa mesh radio.",
     "required": False, "default": True, "apt": ("meshtasticd", "qrencode"), "hardware": "aio_board", "needs": ("core",)},
    {"key": "sdr", "title": "Software radio",
     "summary": "The RTL-SDR tools, and the recovery that brings back a tuner that has stopped answering.",
     "required": False, "default": True, "apt": ("rtl-sdr",), "hardware": "aio_board", "needs": ("core",)},
    {"key": "adsb", "title": "Aircraft receiver",
     "summary": "readsb, which decodes aircraft positions from the software radio.",
     "required": False, "default": False, "apt": ("readsb",), "hardware": "aio_board", "needs": ("sdr",)},
    {"key": "wxsat", "title": "Weather satellite pictures (SatDump)",
     "summary": "Decode Meteor-M weather pictures with SatDump. Pass predictions and saved pictures work without it.",
     "required": False, "default": False, "apt": ("satdump", "python3-ephem"), "hardware": "aio_board", "needs": ("sdr",)},
    {"key": "dab", "title": "DAB and DAB+ radio",
     "summary": "Listen to digital radio stations with welle-cli, supplied by welle.io.",
     "required": False, "default": False, "apt": ("welle.io",), "hardware": "aio_board", "needs": ("sdr",)},
    {"key": "iqfiles", "title": "Beacon recordings",
     "summary": "Read saved EPIRB recordings with NumPy. No receiver required.",
     "required": False, "default": False, "apt": ("python3-numpy",), "hardware": None, "needs": ("core",)},
    {"key": "wxalerts", "title": "NAVTEX and SAME weather alerts",
     "summary": "Receive marine broadcasts and weather alerts with the SDR, NumPy and SciPy.",
     "required": False, "default": False, "apt": ("python3-scipy",), "hardware": "aio_board",
     "needs": ("sdr", "iqfiles")},
    {"key": "aprs", "title": "APRS receiver",
     "summary": "Receive amateur radio position reports on the map and in Decoders using Direwolf.",
     "required": False, "default": False, "apt": ("direwolf",), "hardware": "aio_board", "needs": ("sdr",)},
    {"key": "sensors433", "title": "433 MHz sensors",
     "summary": "Receive local weather station and sensor readings with rtl_433.",
     "required": False, "default": False, "apt": ("rtl-433",), "hardware": "aio_board", "needs": ("sdr",)},
    {"key": "pagers", "title": "Pager decoder",
     "summary": "Decode POCSAG and FLEX pager messages in Decoders with multimon-ng.",
     "required": False, "default": False, "apt": ("multimon-ng",), "hardware": "aio_board", "needs": ("sdr",)},
    {"key": "listening", "title": "Passive Wi-Fi and Bluetooth listening",
     "summary": "Listening only, on the internal card: --wifi-listen, --wifi-survey and --bt-scan without a password.",
     "required": False, "default": True, "apt": ("iw",), "hardware": "internal_card", "needs": ("core",)},
    {"key": "nettools", "title": "Network tools",
     "summary": "nmap, iperf3 and tcpdump for the Network tab: its scan, a speed test against your own server "
                "and the passive traffic picture. Also brings network discovery programs for the terminal, "
                "such as masscan, arp-scan and sslscan. For networks you own or may test.",
     "required": False, "default": False,
     "apt": ("nmap", "iperf3", "tcpdump", "masscan", "arp-scan", "netdiscover", "nbtscan", "smbclient", "snmp",
             "onesixtyone", "sslscan", "testssl.sh"),
     "hardware": None, "needs": ("core",)},
    {"key": "webtools", "title": "Web and DNS tools",
     "summary": "Terminal programs for checking web sites and DNS, such as nikto, gobuster, sqlmap and dnsrecon. "
                "For systems you own or may test.",
     "required": False, "default": False,
     "apt": ("nikto", "whatweb", "dirb", "gobuster", "ffuf", "wfuzz", "sqlmap", "dnsrecon", "dnsenum", "whois"),
     "hardware": None, "needs": ("core",)},
    {"key": "passtools", "title": "Password and hash tools",
     "summary": "Terminal programs for testing passwords and hashes, such as john, hashcat and hydra. "
                "For accounts and systems you own or may test.",
     "required": False, "default": False,
     "apt": ("john", "hashcat", "hydra", "medusa", "ncrack", "cewl", "crunch"),
     "hardware": None, "needs": ("core",)},
    {"key": "wirelesstools", "title": "Wireless and capture tools",
     "summary": "Terminal programs for Wi-Fi testing and packet capture, such as aircrack-ng, hcxtools and "
                "Wireshark. It only installs them: authorised Wi-Fi testing in the app keeps its own switch and "
                "permission check. For networks you own or may test.",
     "required": False, "default": False,
     "apt": ("aircrack-ng", "hcxtools", "hcxdumptool", "reaver", "bully", "wifite", "macchanger", "bettercap",
             "wireshark", "tshark"),
     "hardware": None, "needs": ("core",)},
    {"key": "hamradio", "title": "Amateur radio programs",
     "summary": "WSJT-X, JS8Call, fldigi, QSSTV for pictures, Pat for Winlink, CHIRP and the KLog logbook. It only "
                "installs them: nothing is started or set up, and transmitting in the app keeps its own switch.",
     "required": False, "default": False,
     "apt": ("wsjtx", "js8call", "fldigi", "pat", "chirp", "klog", "qsstv"),
     "hardware": None, "needs": ("core",)},
    {"key": "library", "title": "Offline library",
     "summary": "What the ops app's Library tab uses for PDF pages and Kiwix books. Switch the tab on in "
                "Settings > Tabs.",
     "required": False, "default": False, "apt": ("poppler-utils", "python3-libzim", "kiwix-tools"), "hardware": None,
     "needs": ("app",)},
    {"key": "together", "title": "Together",
     "summary": "A tab for to.gether.earth: look up and compare places, see world moments, and find radio stations and "
                "KiwiSDR receivers. It uses the network when you ask it to and never sends your exact position.",
     "required": False, "default": False, "apt": (), "hardware": None, "needs": ("app",)},
    {"key": "flipper", "title": "Flipper and Marauder",
     "summary": "The rule that lets you, not just root, open a Flipper Zero or ESP32 board on USB.",
     "required": False, "default": False, "apt": (), "hardware": "flipper", "needs": ("core",)},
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
                     "terminal": ("python3-pyte",), "library": ("python3-libzim", "kiwix-tools"),
                     "app": ("fonts-spleen", "fonts-terminus", "fontconfig", "age"), "mesh": ("qrencode",)}
# The security tool groups. Debian and Kali do not carry quite the same packages, so one that is not in this
# system's sources is reported and skipped. Unlike an optional package, one that is there to be had still counts:
# without it the feature is incomplete and a repair puts it back. The three programs the Network tab itself runs
# are not in this list, because that feature does not do its job without them.
SECURITY_FEATURES = ("nettools", "webtools", "passtools", "wirelesstools")
# The amateur radio programs follow the same rules: a choice, and what a system does not carry is skipped.
CHOSEN_TOOLS = (*SECURITY_FEATURES, "hamradio")
NETWORK_TAB_TOOLS = ("nmap", "iperf3", "tcpdump")
SKIPPABLE_PACKAGES = {f["key"]: tuple(p for p in f["apt"] if p not in NETWORK_TAB_TOOLS)
                      for f in FEATURES if f["key"] in CHOSEN_TOOLS}
# Qt's multimedia package must match the rest of PyQt exactly, so on a system that is behind its package sources it may
# not fit. The Media tab then plays through GStreamer, which such a system usually has already.
QT_PLAYER = "python3-pyqt6.qtmultimedia"
NATIVE_PLAYER = ("python3-gi", "gir1.2-gstreamer-1.0", "gstreamer1.0-plugins-base", "gstreamer1.0-plugins-good",
                 "gstreamer1.0-libav")
# What to say when a package is not in this system's package sources.
PACKAGE_HINTS = {
    "meshtasticd": "It comes from the Meshtastic project's own package source. Tick it in the last step, Extras from "
                   "other people, or run: sudo aiov2_ctl --extras meshtasticd --yes",
    "readsb": "'sudo aiov2_ctl --add-apps' installs it together with the map.",
    "kismet": "The other capture tools work without it. You can add it at the end, under Extras from other people.",
    "python3-libzim": "Kiwix books cannot be opened without it; the other kinds of book still work.",
    "kiwix-tools": "The Library tab works without it.",
    "satdump": "It is under Extras: see how to add it with aiov2_ctl --extras satdump.",
    "wlrctl": "It is under Extras: see how to add it with aiov2_ctl --extras wlrctl.",
    "fonts-spleen": "The Ops app uses the other installed fonts.",
    "fonts-terminus": "The Ops app uses the other installed fonts.",
    "fontconfig": "The Ops app uses the fonts already installed.",
    "age": "The Files tab vault cannot encrypt or unlock without it.",
    "qrencode": "Mesh channel QR codes are not shown without it.",
}


def not_in_sources(pkg: str) -> str:
    """What to say when this system's package sources do not carry a package: that, and what the person can do."""
    hint = PACKAGE_HINTS.get(pkg, "Everything else goes in without it. Look under Extras with: aiov2_ctl --extras")
    return f"{pkg} is not in this system's package sources. {hint}"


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
# With its rail off the receiver is silent, and gpsd guesses at other speeds until it hears something. It was seen to
# stay lost for over half a minute after power came back, and told the speed it heard the receiver in a second. gpsd's
# own unit already passes $OPTIONS on, so this one file does it and removing the file undoes it.
GPS_SPEED_DROPIN_PATH = "/etc/systemd/system/gpsd.service.d/aiov2-speed.conf"
GPS_SPEED_DROPIN = ("# Installed by aiov2_ctl (Steady GPS). Remove this file to let gpsd find the speed itself.\n"
                    '[Service]\nEnvironment="OPTIONS=-s 9600 -f 8N1"\n')
# What install did, in order, before features existed. Flipper permissions now require a choice (#39).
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
    "       A download of 100 MB or more asks for its own yes. --allow-download LIST agrees to them beforehand.\n"
    "       See them with: aiov2_ctl --features"
)


class InstallError(ValueError):
    """A selection or command line the installer refuses, with words fit to show the user."""


def feature_keys() -> list[str]:
    return list(_FEATURE_BY_KEY)

def installable_keys(state: Mapping[str, Any] | None = None) -> list[str]:
    """feature_keys() with hidden features dropped unless they are already installed.

    A hidden feature is never offered for installation and never part of --all or a picker; it goes in
    only by an explicit --only. Once it is installed it reappears here so a picker can show it to be
    managed or removed. `state` is the install state; without it no hidden feature counts as installed."""
    return [k for k in feature_keys()
            if not feature_row(k).get("hidden")
            or (state is not None and feature_installed(k, state) != "no")]

def _offer_feature(feature: Mapping[str, Any], state: Mapping[str, Any] | None,
                   facts: Mapping[str, bool] | None, chosen: Iterable[str] = ()) -> bool:
    """Only suggest companion permissions for attached or deliberately selected devices."""
    key = feature["key"]
    if key == "flipper":
        # Legacy installs without a feature list already recover their choices from markers.
        # A leftover rule must not override an explicit selection that omitted this feature.
        return key in chosen or (facts or {}).get(key) is True
    return not feature.get("hidden") or key in chosen or bool(state and feature_installed(key, state) != "no")


def _valid_feature_hint() -> str:
    """Suggest ordinary features without probing for optional companions."""
    return ', '.join(f['key'] for f in FEATURES if _offer_feature(f, None, None))


# A plan visits each feature for dependency resolution, packages and
# individual steps. Keep the registry order and the original row objects.
_FEATURE_BY_KEY = {row["key"]: row for row in FEATURES}


def feature_row(key: str) -> dict[str, Any]:
    row = _FEATURE_BY_KEY.get(key)
    if row is not None:
        return row
    raise InstallError(f"Unknown feature '{key}'. Valid features: {_valid_feature_hint()}")


def default_features() -> list[str]:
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


def feature_tier(feature: str | dict[str, Any]) -> Literal["required", "recommended", "optional"]:
    """'required', 'recommended' or 'optional' for a feature row (or its key)."""
    row = feature if isinstance(feature, dict) else feature_row(feature)
    if row["required"]:
        return "required"
    return "recommended" if row["default"] else "optional"


def by_tier(keys: Iterable[str]) -> list[str]:
    """`keys` grouped required, then recommended, then optional; the registry's order kept within each tier."""
    order = feature_keys()
    return sorted(keys, key=lambda k: (TIER_ORDER.index(feature_tier(k)), order.index(k)))


def _key_list(text: str) -> list[str]:
    keys = [k.strip().lower() for k in (text or "").split(",") if k.strip()]
    if not keys:
        raise InstallError("A list of features is needed, for example: --only core,tray\n" + INSTALL_USAGE)
    unknown = [k for k in keys if k not in feature_keys()]
    if unknown:
        raise InstallError(f"Unknown feature{'s' if len(unknown) > 1 else ''}: {', '.join(unknown)}. "
                           f"Valid features: {_valid_feature_hint()}")
    return keys


def parse_install_args(args: list[str]) -> dict[str, Any]:
    """The words after --install as a dict. Raises InstallError for anything it does not know."""
    opts = {"all": False, "only": None, "without": [], "dry_run": False, "yes": False, "show_mesh_status": False,
            "pick": False, "repair": False, "source": None, "whole": False}
    args = list(args or [])
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--bootstrap":
            opts["bootstrap"] = True
        elif arg == "--all":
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
        elif arg == "--allow-download":
            if i + 1 >= len(args):
                raise InstallError("--allow-download needs a list of features.\n" + INSTALL_USAGE)
            opts["allow_download"] = opts.get("allow_download", []) + _key_list(args[i + 1])
            i += 1
        elif arg == "--dry-run":
            opts["dry_run"] = True
        elif arg == "--pick":
            opts["pick"] = True
        elif arg == "--whole":
            opts["whole"] = True      # with --only: the list is everything wanted here, not an addition
        elif arg == "--repair":
            opts["repair"] = True
        elif arg in ("--yes", "-y"):
            opts["yes"] = True
        elif arg == "--show-mesh-status":
            opts["show_mesh_status"] = True
        else:
            raise InstallError(f"Unknown option for --install: {arg}\n" + INSTALL_USAGE)
        i += 1
    if opts.get("bootstrap") and (opts["all"] or opts["only"] is not None or opts["without"]
                                  or opts["pick"] or opts["repair"]):
        raise InstallError("--bootstrap cannot be combined with a feature selection.")
    if opts["all"] and opts["only"] is not None:
        raise InstallError("--all and --only cannot be used together.\n" + INSTALL_USAGE)
    if opts["repair"] and (opts["all"] or opts["only"] is not None or opts["without"] or opts["pick"]):
        raise InstallError("--repair goes over what is already installed, so it takes no choice of features. "
                           "Use: sudo aiov2_ctl --repair [--dry-run] [--yes]")
    return opts


def resolve_features(keys: Iterable[str]) -> list[str]:
    """The selection with everything it depends on and every required feature added, in the registry's order."""
    wanted = set()
    todo = [f["key"] for f in FEATURES if f["required"]] + list(keys)
    while todo:
        key = todo.pop()
        if key not in wanted:
            wanted.add(key)
            todo.extend(feature_row(key)["needs"])
    return [k for k in _FEATURE_BY_KEY if k in wanted]


def select_features(args: list[str] | dict[str, Any], facts: Mapping[str, bool] | None = None,
                    state: Mapping[str, Any] | None = None) -> list[str]:
    """Which features to install, from --all, --only LIST, --without LIST, or the defaults when none is given.

    `facts` is taken so a caller can pass what it knows, but missing hardware never removes a feature here: it is
    still installed and the plan says what was not found."""
    opts = args if isinstance(args, dict) else parse_install_args(args)
    if opts["only"] is not None:
        keys = list(opts["only"])
    elif opts.get("bootstrap"):
        # Keep IGA and companion USB permissions opt-in even with hardware attached.
        # The security tools and amateur radio programs are a choice as well, never part of a first install.
        keys = [k for k in installable_keys(state) if k not in ("browser", "flipper", *CHOSEN_TOOLS)]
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

def usb_ids_present(base: str | Path | None = None) -> set[tuple[str, str]]:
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
        vid = read_sysfs(Path(base) / name / "idVendor")
        pid = read_sysfs(Path(base) / name / "idProduct")
        if vid and pid:
            ids.add((vid.lower(), pid.lower()))
    return ids


def desktop_available(environ: Mapping[str, str] | None = None,
                      listdir: Callable[[str], list[str]] = os.listdir) -> bool:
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


RAIL_PACKAGE = "gpiod"
BOARD_MODEL_PATH = "/proc/device-tree/model"


def rail_package_needed(which: Callable[[str], str | None] = shutil.which, model: str | None = None) -> bool:
    """True on a Raspberry Pi board with nothing here that can switch a rail. Raspberry Pi OS brings pinctrl; Kali
    and plain Debian bring neither that nor gpiod."""
    if which("pinctrl") or which("gpioset"):
        return False
    if model is None:
        try:
            model = Path(BOARD_MODEL_PATH).read_text(errors="replace")
        except OSError:
            return False
    return model.startswith("Raspberry Pi")


def hardware_facts(usb_ids: Iterable[tuple[str, str]] | None = None,
                   environ: Mapping[str, str] | None = None,
                   exists: Callable[[str], bool] = _installer_target_exists,
                   listdir: Callable[[str], list[str]] = os.listdir) -> dict[str, bool]:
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


def invoking_user(environ: Mapping[str, str] | None = None, euid: int | None = None,
                  by_name: Callable[[str], pwd.struct_passwd] = pwd.getpwnam,
                  by_uid: Callable[[int], pwd.struct_passwd] = pwd.getpwuid) -> pwd.struct_passwd | None:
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


def as_user(user: str, cmd: list[str], euid: int | None = None,
            env: Mapping[str, str] | None = None) -> list[str]:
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


def ops_checkout_path(home: str) -> str:
    """Where the ops app used to be cloned, when it was a repository of its own."""
    return str(Path(home) / OPS_CHECKOUT_NAME)


def _checkout_file(path: str | Path, *, staged: bool = False) -> bool:
    """Ordinary checkouts follow links. A staged controller must be a regular file in the stage itself."""
    try:
        target = Path(path)
        return stat.S_ISREG(target.lstat().st_mode) if staged else target.is_file()
    except (OSError, ValueError):
        return False


def app_source(repo: str | Path | None, isfile: Callable[[str], bool] = _checkout_file) -> str | Path | None:
    """The folder the ops app and console run from: this tool's checkout when it holds them, else None. An
    install made from a single downloaded file has no checkout, and so no app."""
    if repo and all(isfile(str(Path(repo) / name)) for name in APP_FILES):
        return repo
    return None


def source_repo() -> str | None:
    """The checkout this run would install from, or None: the one it is run from, else the one an earlier
    install recorded."""
    recorded = (load_install_meta() or {}).get("repo_path")
    repo = source_checkout(CONTROLLER_PATH, _update_checkout_path(INSTALLED_PATH), get_git_root(),
                           _checkout_directory(recorded))
    return str(_update_checkout_path(repo)) if repo else None


def is_ops_remote(url: str) -> bool:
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


# Programs whose words are read here, not only shown. Each of them translates its output to the system's language.
READ_IN_ENGLISH = frozenset(("apt", "apt-cache", "apt-get", "apt-mark", "dpkg", "dpkg-query", "systemctl"))


def english_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment for a command whose words are read: untranslated, whatever language the system is in."""
    env = dict(os.environ if environ is None else environ, LC_ALL="C")
    env.pop("LANGUAGE", None)
    return env


def _run_text(cmd: list[str], cwd: str | Path | None = None, timeout: float = 60) -> tuple[int, str, str]:
    """(return code, stdout, stderr). A command that cannot be started counts as failed. The package tools and
    systemctl always answer in English, so their words can be read."""
    env = english_env() if Path(cmd[0]).name in READ_IN_ENGLISH else None
    try:
        done = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False, timeout=timeout, env=env)
        return done.returncode, done.stdout or "", done.stderr or ""
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)


def checkout_state(path: str | Path, user: str,
                   run: Callable[..., tuple[int, str, str]] = _run_text,
                   lstat: Callable[[str | Path], os.stat_result] = os.lstat,
                   euid: int | None = None) -> Literal["link", "missing", "not-git", "ours", "other"]:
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


def apt_candidate(policy_text: str) -> str | None:
    """The version apt would install, from 'apt-cache policy PKG', or None when there is none."""
    m = re.search(r"^\s*Candidate:\s*(\S+)", policy_text or "", re.M)
    if not m or m.group(1) == "(none)":
        return None
    return m.group(1)


def package_installed(pkg: str, run: Callable[..., tuple[int, str, str]] = _run_text) -> bool:
    rc, out, _ = run(["dpkg-query", "-W", "-f=${Status}", pkg], timeout=30)
    return rc == 0 and "install ok installed" in out


def package_available(pkg: str, run: Callable[..., tuple[int, str, str]] = _run_text) -> bool:
    rc, out, _ = run(["apt-cache", "policy", pkg], timeout=60)
    return rc == 0 and apt_candidate(out) is not None


def _apt_list_names(path: str | Path) -> list[str]:
    return [entry.name for entry in Path(path).iterdir()]


def _apt_index(name: str) -> bool:
    return name.endswith("_Packages") or "_Packages." in name


def package_lists_present(listdir: Callable[[str | Path], Iterable[str]] = _apt_list_names,
                          path: str | Path = "/var/lib/apt/lists") -> bool:
    """True when apt has fetched its package lists. A fresh system image often has none, and then apt knows
    of no package at all, which says nothing about what its sources hold."""
    try:
        return any(_apt_index(n) for n in listdir(path))
    except OSError:
        return False


def all_feature_packages() -> list[str]:
    seen = []
    for f in FEATURES:
        for pkg in f["apt"]:
            if pkg not in seen:
                seen.append(pkg)
    return seen


def _file_is(path: str | Path, text: str) -> bool:
    try:
        with open(path) as f:
            return f.read() == text
    except OSError:
        return False


def _user_marker_present(path: Path) -> bool:
    """Keep unreadable directories from aborting feature discovery on Python 3.11."""
    try:
        return path.is_file()
    except (OSError, ValueError):
        return False


# Inspect Debian package files without loading third-party Python as root.
DECODER_LIBRARIES = {
    "ephem": "/usr/lib/python3/dist-packages/ephem/__init__.py",
    "numpy": "/usr/lib/python3/dist-packages/numpy/__init__.py",
    "scipy.signal": "/usr/lib/python3/dist-packages/scipy/signal/__init__.py",
}

DECODER_TOOLS = {
    "iqfiles": ("numpy",),
    "wxalerts": ("scipy.signal",),
    "wxsat": ("satdump", "nice", "timeout", "ephem", "satdump-data"),
    "dab": ("welle-cli",),
    "sensors433": ("rtl_433",),
    "aprs": ("direwolf",),
    "pagers": ("multimon-ng",),
    # Not decoders, but checked the same way: by the programs the Network tab runs, once the packages are in.
    "nettools": NETWORK_TAB_TOOLS,
}


# Existing radio features use their own installation markers. Keep binary
# faults separate so a missing watchdog cannot trigger a package reinstall.
RADIO_TOOLS = {
    **DECODER_TOOLS,
    "sdr": ("rtl_fm", "rtl_sdr", "rtl_power", "rtl_biast"),
    "adsb": ("readsb",),
}


def _decoder_library_ready(tool: str) -> bool:
    """Exercise the distro libraries without loading user packages or site hooks."""
    if not os.path.isfile(DECODER_LIBRARIES[tool]):
        return False
    checks = {
        "ephem": "import ephem; observer = ephem.Observer(); observer.date = '2000/1/5'; "
                 "ephem.Sun(observer); result = observer.date.tuple()[2]",
        "numpy": "import numpy as np; result = np.abs(np.array([3+4j]))[0]",
        "scipy.signal": "from scipy.signal import lfilter; result = lfilter([1., 1.], [1.], [2., 3.])[-1]",
    }
    probe = ("import sys; sys.path.append('/usr/lib/python3/dist-packages'); "
             + checks[tool] + "; sys.exit(0 if result == 5 else 1)")
    code, _, _ = _run_text(["/usr/bin/python3", "-I", "-S", "-B", "-c", probe], cwd="/", timeout=20)
    return code == 0


METEOR_PIPELINE = Path("/usr/share/satdump/pipelines/Meteor-M.json")


def meteor_data_missing(binary: str | None) -> bool:
    """Check the Debian pipeline without running SatDump or opening a receiver."""
    if binary != "/usr/bin/satdump":
        return False  # Custom builds can use a private resource directory.
    try:
        with open(METEOR_PIPELINE, "rb", opener=lambda p, flags: os.open(p, flags | os.O_NONBLOCK)) as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return True
            # SatDump accepts comments, so its pipeline file is not strict JSON.
            return b'"meteor_m2-x_lrpt"' not in stream.read(1024 * 1024)
    except OSError:
        return True


def _missing_decoder_tools(key: str) -> list[str]:
    """Check the actual programs used by each optional decoder."""
    missing = []
    for tool in RADIO_TOOLS[key]:
        if tool == "satdump-data":
            if meteor_data_missing(shutil.which("satdump")):
                missing.append(tool)
        elif tool in DECODER_LIBRARIES:
            if not _decoder_library_ready(tool):
                missing.append(tool)
        elif not shutil.which(RTL_BIAST if tool == "rtl_biast" else tool):
            missing.append(tool)
    return missing


def _radio_repairs(key: str, missing: Iterable[str], installing: Iterable[str] = ()) -> list[str]:
    """Repair the owning package. Never adopt shared system tools for removal."""
    missing = set(missing)
    if key == "wxsat":
        owners = {"satdump": "satdump", "satdump-data": "satdump-data", "ephem": "python3-ephem", "nice": "coreutils", "timeout": "coreutils"}
        return list(dict.fromkeys(pkg for tool, pkg in owners.items() if tool in missing and pkg not in installing))
    if key == "nettools":
        # Each of these programs has a package of its own name, so only the broken one is put back.
        return [tool for tool in NETWORK_TAB_TOOLS if tool in missing and tool not in installing]
    packages = list(feature_row(key)["apt"]) if missing and not installing else []
    return packages


def required_unavailable(key: str, unavailable: Iterable[str]) -> list[str]:
    """The unavailable packages a feature cannot go without, leaving out those it reports and skips."""
    return [pkg for pkg in unavailable if pkg not in SKIPPABLE_PACKAGES.get(key, ())]


def packages_not_needed(key: str, state: Mapping[str, Any]) -> set[str]:
    """Packages whose absence does not make a feature incomplete on this system."""
    absent = state.get("unavailable", ())
    needless = set(OPTIONAL_PACKAGES.get(key, ())) | {p for p in SKIPPABLE_PACKAGES.get(key, ()) if p in absent}
    if key == "media" and native_player_in_use(state):
        needless.add(QT_PLAYER)
    return needless


def native_player_in_use(state: Mapping[str, Any]) -> bool:
    """True when Media was put in with GStreamer: its switch is on, GStreamer is here and Qt's player is not."""
    installed = state.get("installed", ())
    return "media-on" in state.get("present", ()) and QT_PLAYER not in installed and all(p in installed for p in NATIVE_PLAYER)


def install_state(environ: Mapping[str, str] | None = None, euid: int | None = None,
                  run: Callable[..., tuple[int, str, str]] = _run_text) -> dict[str, Any]:
    """What is installed now, for the planner and for --features. Read only and safe without root; what cannot
    be read without root is left as 'not known' (None)."""
    euid = os.geteuid() if euid is None else euid
    who = invoking_user(environ, euid)
    known = [*all_feature_packages(), *NATIVE_PLAYER]
    installed = {p for p in known if package_installed(p, run)}
    lists = package_lists_present()
    unavailable = ({p for p in known if p not in installed and not package_available(p, run)}
                   if lists else set())
    present = set()
    if stat.S_ISREG(_optional_app_mode(Path(INSTALLED_PATH))):
        present.add("exe")
    if stat.S_ISREG(_optional_app_mode(Path(COMPLETION_PATH))):
        present.add("completion")
    if stat.S_ISREG(_optional_app_mode(Path(RAILS_BOOT_SERVICE_PATH))):
        present.add("rails-unit")
    if stat.S_ISREG(_optional_app_mode(Path(SYSTEM_DESKTOP_PATH))):
        present.add("desktop-entry")
    if _file_is(COMPANION_UDEV_PATH, COMPANION_UDEV_RULES):
        present.add("udev")
    if _file_is(GPS_SPEED_DROPIN_PATH, GPS_SPEED_DROPIN):
        present.add("gps-speed")
    if stat.S_ISREG(_optional_app_mode(Path(SDR_RECOVERY_DROPIN_PATH))):
        present.add("sdr-recovery")
    if adsb_feed_present():
        present.add("adsb-feed")
    source = app_source(source_repo())
    old_checkout = False
    if who:
        old_checkout = checkout_state(ops_checkout_path(who.pw_dir), who.pw_name, run, euid=euid) == "ours"
        apps = Path(who.pw_dir) / ".local" / "share" / "applications"
        for marker, (_, name, _) in zip(("gui-shortcut", "console-shortcut"), OPS_SHORTCUTS):
            if _user_marker_present(apps / name):
                present.add(marker)
        if _user_marker_present(Path(who.pw_dir) / ".config" / "autostart" / "aiov2_ctl.desktop"):
            present.add("autostart")
    if source:
        present.add("app-files")
    pictures = load_wiki_pictures(source) if source else {}
    if who:
        if _user_marker_present(Path(wiki_home(who.pw_dir)) / "enabled"):
            present.add("wiki-on")
        if pictures and _wiki_cache_ready(pictures, source, who, euid, run):
            present.add("wiki-pictures")
        if _user_marker_present(Path(ghost_home(who.pw_dir)) / "enabled"):
            present.add("ghost-on")
        if _user_marker_present(Path(iga_home(who.pw_dir)) / "enabled"):
            present.add("browser-on")
        if _user_marker_present(apps / IGA_LAUNCHER_FILE):
            present.add("browser-launcher")
        if _user_marker_present(Path(media_home(who.pw_dir)) / "enabled"):
            present.add("media-on")
        if _user_marker_present(Path(terminal_home(who.pw_dir)) / "enabled"):
            present.add("terminal-on")
        if local_ai_present(who.pw_dir):
            present.add("local-ai")
        if _user_marker_present(Path(together_home(who.pw_dir)) / "enabled"):
            present.add("together-on")
        if _user_marker_present(Path(wifi_active_home(who.pw_dir)) / "enabled"):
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
    missing_radio_tools = {}
    for key, tools in RADIO_TOOLS.items():
        if all(pkg in installed for pkg in required_unavailable(key, feature_row(key)["apt"])):
            missing_tools = _missing_decoder_tools(key)
            if key not in DECODER_TOOLS:
                missing_radio_tools[key] = missing_tools
                continue
            present.update(f"{key}-{tool}" for tool in tools if tool not in missing_tools)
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
        "rail_package": rail_package_needed() and not package_installed(RAIL_PACKAGE, run)
                        and (not lists or package_available(RAIL_PACKAGE, run)),
        "sudoers_listening": listening,
        "missing_radio_tools": missing_radio_tools,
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
    "together": ("together-on",),
    "localai": ("local-ai",),
    "wifi-active": ("wifi-active-on",),
    "gpsspeed": ("gps-speed",),
    "sdr": ("sdr-recovery",),
    **{key: tuple(f"{key}-{tool}" for tool in tools) for key, tools in DECODER_TOOLS.items()},
    "listening": ("sudoers-listening",),
    "flipper": ("udev",),
    "autostart": ("autostart",),
}


def feature_installed(key: str, state: Mapping[str, Any]) -> Literal["yes", "partly", "no"]:
    """'yes', 'partly' or 'no': whether a feature looks installed, from the state alone."""
    f = feature_row(key)
    optional = packages_not_needed(key, state)
    packages = [pkg in state.get("installed", ()) for pkg in f["apt"] if pkg not in optional]
    markers = FEATURE_MARKERS.get(key, ())
    marks = [m in state.get("present", ()) for m in markers]
    if (packages or marks) and all(packages + marks):
        return "yes"
    # A package on its own proves nothing (git and PyQt are on most machines), and nor do the app's files, which
    # come with every checkout. Where a feature writes something of its own, only that counts as a start.
    own = [m in state.get("present", ()) for m in markers if m != "app-files"]
    return "partly" if any(own if own else packages) else "no"


def feature_runtime_ready(key: str, state: Mapping[str, Any]) -> bool:
    """Runtime prerequisites present, separate from all the installer's convenience/housekeeping files."""
    if state.get("missing_radio_tools", {}).get(key):
        return False
    feature = feature_row(key)
    packages = [pkg in state.get("installed", ()) for pkg in feature["apt"]
                if pkg not in packages_not_needed(key, state)]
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

PlannerRun = Callable[..., tuple[int, str, str]]
PlannerCall = Callable[..., int]
PlannerAsk = Callable[[str], str]
PlannerSay = Callable[[str], object]
PlannerFacts = Mapping[str, object]
PlannerPath = str | Path
PickerLine = tuple[str, bool]


class PlannerState(TypedDict, total=False):
    user: str | None
    home: str | None
    app_source: str | None
    old_checkout: bool
    wiki_pictures: dict[str, int]
    remote: str | None
    installed: _planner.Collection[str]
    unavailable: _planner.Collection[str]
    no_package_lists: bool
    sudoers_listening: bool | None
    present: _planner.Collection[str]


# Steps carry action-specific fields as well as their common metadata.
PlanValue = str | bool | int | tuple[str, ...] | None


class PlanStep(TypedDict):
    id: str
    feature: str
    kind: str
    detail: str
    root: bool
    undo: str
    packages: _planner.NotRequired[tuple[str, ...]]
    optional: _planner.NotRequired[tuple[str, ...]]
    package: _planner.NotRequired[str]
    disables: _planner.NotRequired[tuple[str, ...]]
    enables: _planner.NotRequired[tuple[str, ...]]
    start: _planner.NotRequired[str]
    path: _planner.NotRequired[str]
    launcher_missing: _planner.NotRequired[bool]
    source: _planner.NotRequired[str | None]
    url: _planner.NotRequired[str]
    launcher: _planner.NotRequired[str]
    blocks: _planner.NotRequired[bool]
    skips: _planner.NotRequired[bool]
    shared_with: _planner.NotRequired[tuple[str, ...]]
    housekeeping: _planner.NotRequired[bool]
    listening: _planner.NotRequired[bool]
    starts_at_login: _planner.NotRequired[bool]
    requires: _planner.NotRequired[tuple[str, ...]]


class WikiPicture(TypedDict):
    bytes: int
    sha256: str


WikiPictures = dict[str, WikiPicture]


class AptVersions(TypedDict):
    installed: str | None
    candidate: str | None


AptPolicy = dict[str, AptVersions]
AptState = Literal["ok", "upgradable", "missing", "unavailable"]


class AptPackage(AptVersions):
    name: str
    state: AptState


class FeaturePackages(TypedDict):
    key: str
    title: str
    packages: list[AptPackage]
    missing: list[str]
    upgradable: list[str]
    unavailable: list[str]


class AptLists(TypedDict):
    present: bool
    age: int | None


class PackagesReport(TypedDict):
    version: int
    available: bool
    error: str
    lists: AptLists
    features: list[FeaturePackages]


class FeatureUpdatePlan(TypedDict):
    repair: _planner.NotRequired[list[str]]
    upgrade: list[str]
    install: list[str]
    unavailable: list[str]


AptUpgrade = TypedDict("AptUpgrade", {"name": str, "from": str, "to": str})


class AptInstall(TypedDict):
    name: str
    to: str


class AptChanges(TypedDict):
    upgrade: list[AptUpgrade]
    install: list[AptInstall]
    remove: list[str]


class AptTransaction(TypedDict):
    argv: list[str]
    changes: AptChanges


class PackagePreview(TypedDict):
    version: int
    token: str
    transactions: list[AptTransaction]
    unavailable: list[str]
    risk: bool
    errors: list[str]
    notes: list[str]
    downloads: NotRequired[dict[str, int]]
    misfits: NotRequired[dict[str, str]]
    big_downloads: NotRequired[list[dict[str, str]]]


class SystemUpgrade(AptUpgrade):
    restart: bool


class SystemUpdatesReport(TypedDict):
    version: int
    available: bool
    error: str
    lists: AptLists
    count: int
    packages: list[SystemUpgrade]
    restart: list[str]
    full: dict[str, list[str]] | None
    reboot_required: bool
    on_battery: bool | None


class FeaturesReport(TypedDict):
    version: int
    root: str | None
    unfinished: bool
    pending: Literal["", "program", "installer"]
    features: list[dict[str, str | bool | int | list[str] | None]]


def _step(
        feature_key: str, name: str, kind: str, detail: str, root: bool, undo: str, **extra: PlanValue) -> PlanStep:
    step = {"id": f"{feature_key}.{name}", "feature": feature_key, "kind": kind, "detail": detail, "root": root,
            "undo": undo}
    if extra:
        step.update(extra)
    return step


def _apt_step(key: str, state: PlannerState) -> list[PlanStep]:
    f = feature_row(key)
    if not f["apt"]:
        return []
    if key == "media" and native_player_in_use(state):
        return [_native_player_step(state)]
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
                   packages=tuple(f["apt"]),
                   optional=(*OPTIONAL_PACKAGES.get(key, ()), *SKIPPABLE_PACKAGES.get(key, ())))]
    for pkg in need:
        if pkg in state.get("unavailable", ()):
            if pkg in SKIPPABLE_PACKAGES.get(key, ()):
                text = f"{pkg} is not in this system's package sources, so it is skipped. The rest still goes in."
            elif pkg in OPTIONAL_PACKAGES.get(key, ()):
                if pkg in PACKAGE_HINTS:
                    text = f"{pkg} is not in this system's package sources. {PACKAGE_HINTS[pkg]}"
                else:
                    text = (f"{pkg} is not in this system's package sources. The console installs what it lacks "
                            f"itself the first time you run it, as you, not as root.")
            else:
                text = f"{feature_row(key)['title']} is not available on this system: {not_in_sources(pkg)}"
            steps.append(_step(key, f"apt-missing-{pkg}", "note", text, False, ""))
    return steps


def _native_player_step(state: PlannerState) -> PlanStep:
    packages = (*NATIVE_PLAYER, *(p for p in feature_row("media")["apt"] if p != QT_PLAYER))
    need = [p for p in packages if p not in state.get("installed", ())]
    return _step("media", "apt", "apt", "Play through GStreamer, because Qt's own player does not fit this system. "
                 + (f"Install the package{'s' if len(need) > 1 else ''} {', '.join(need)}." if need else
                    "Its packages are already here."), True, "Remove with: sudo apt remove " + " ".join(need or packages),
                 packages=packages, optional=())


def _hold_step(key: str) -> list[PlanStep]:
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
WIKI_DIR = str(Path("docs") / "wiki")
PROJECT_REPO = "hackergadgets/aiov2_ctl"
WIKI_PICTURE_LIMIT = 4 << 20          # no single picture is anywhere near this
_WIKI_PICTURE_PATH = re.compile(r"img/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_.-]+\.webp")


@lru_cache(maxsize=64)
def _feature_home(home: PlannerPath, name: str) -> str:
    """Cache only lexical paths. File status and selections can change between plans."""
    return str(Path(home, ".local", "share", "aiov2_ctl", name))


def wiki_home(home: PlannerPath) -> str:
    """Where a user's wiki switch and downloaded pictures are kept."""
    return _feature_home(home, "wiki")


def repo_slug(url: str | None) -> str | None:
    """'OWNER/NAME' from a GitHub address, however it is spelled, or None."""
    m = re.search(r"github\.com[:/]+([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?\s*$", url or "")
    return f"{m.group(1)}/{m.group(2)}" if m else None


def ghost_home(home: PlannerPath) -> str:
    """Where a user's Ghost hunt switch and saved sessions are kept: only on the device, only for that user."""
    return _feature_home(home, "ghost")


def media_home(home: PlannerPath) -> str:
    """Where a user's Media tab switch is kept: only on the device, only for that user."""
    return _feature_home(home, "media")


def terminal_home(home: PlannerPath) -> str:
    """Where a user's Terminal tab switch is kept: only on the device, only for that user."""
    return _feature_home(home, "terminal")


def together_home(home: PlannerPath) -> str:
    """Where a user's Together tab switch and private file are kept: only on the device, only for that user."""
    return _feature_home(home, "together")


def wifi_active_home(home: PlannerPath) -> str:
    """Where the operator's Wi-Fi+ switch and private captures live: only on the device, only for that user."""
    return _feature_home(home, "wifi-active")


WIFI_ACTIVE_NOTICE = (
    "Authorised use only. These are active Wi-Fi testing tools for the owner of this device. Use them ONLY "
    "on networks you own or have explicit written authorisation to test. In the app, every transmit is "
    "single-target and behind a per-run authorisation; there is no broadcast or mass option."
)


def _wifi_active_steps(key: str, state: PlannerState) -> list[PlanStep]:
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


def _ghost_steps(key: str, state: PlannerState) -> list[PlanStep]:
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


def _media_steps(key: str, state: PlannerState) -> list[PlanStep]:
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


def _terminal_steps(key: str, state: PlannerState) -> list[PlanStep]:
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


LOCAL_AI_MODEL = ("qwen2.5-1.5b-instruct-q4_k_m.gguf", 1117320736)      # ops_agent/chat_setup.py holds the checksums
LOCAL_AI_ENGINE_BYTES = 79441646


def local_ai_home(home: PlannerPath) -> str:
    return str(Path(home) / ".local" / "share" / "aiov2_ctl")


def local_ai_present(home: PlannerPath) -> bool:
    """Whether the model and its engine are both in place, by looking only."""
    root = Path(local_ai_home(home))
    try:
        model = (root / "models" / LOCAL_AI_MODEL[0]).lstat()
        return (stat.S_ISREG(model.st_mode) and model.st_size == LOCAL_AI_MODEL[1]
                and any((root / "chat-runtime").glob("lib/python3*/site-packages/llama_cpp/__init__.py")))
    except OSError:
        return False


def _local_ai_steps(key: str, state: PlannerState) -> list[PlanStep]:
    user, home, source = state.get("user"), state.get("home"), state.get("app_source")
    if not user or not home:
        return [_step(key, "no-user", "note", NO_USER_MESSAGE.replace("the ops app", "Local AI"), False, "",
                      blocks=True)]
    if not source:
        return [_step(key, "no-files", "note",
                      "Local AI is set up by this tool's git checkout, and this install is not running from one. "
                      "Install git and run install.sh, and choose it again.", False, "", skips=True)]
    here, folder = "local-ai" in state.get("present", ()), local_ai_home(home)
    return [_step(key, "model", "local-ai",
                  f"The Qwen2.5 1.5B model and its engine are already in {folder}." if here else
                  f"Download the Qwen2.5 1.5B model ({LOCAL_AI_MODEL[1] / 1e9:.1f} GB, from its makers on Hugging Face) "
                  f"and the source of its engine, llama-cpp-python ({LOCAL_AI_ENGINE_BYTES / 1e6:.0f} MB, from PyPI), "
                  f"into {folder}, as {user}. Both are checked against fixed checksums. The engine is then built here, "
                  f"which takes about six minutes on a CM5 and longer on a CM4. Nothing about you is sent, and your questions stay on the uConsole.",
                  False, f"Remove {folder}/chat-runtime and {folder}/models/{LOCAL_AI_MODEL[0]}", path=folder,
                  source=source, bytes=0 if here else LOCAL_AI_MODEL[1] + LOCAL_AI_ENGINE_BYTES)]


# ---- big downloads: each one is a question of its own

BIG_DOWNLOAD = 100 * 10 ** 6


class BigDownload(TypedDict):
    key: str
    title: str
    bytes: int


def size_words(count: int) -> str:
    return f"{count / 1e9:.1f} GB" if count >= 1e9 else f"{count / 1e6:.0f} MB"


def big_downloads(plan: _planner.Sequence[PlanStep], preview: Mapping[str, Any] | None = None) -> list[BigDownload]:
    """Every feature in a plan that would download BIG_DOWNLOAD or more, packages and files together."""
    sizes: dict[str, int] = dict((preview or {}).get("downloads") or {})
    for step in plan:
        size = step.get("bytes")
        if isinstance(size, int) and size:
            sizes[step["feature"]] = sizes.get(step["feature"], 0) + size
    return [{"key": key, "title": feature_row(key)["title"], "bytes": sizes[key]}
            for key in dict.fromkeys(step["feature"] for step in plan) if sizes.get(key, 0) >= BIG_DOWNLOAD]


def big_download_question(item: BigDownload) -> str:
    return (f"{item['title']} is a big download: about {size_words(item['bytes'])}. It can use up a mobile data "
            f"allowance and take a long time on a slow connection.")


def refused_downloads(items: Iterable[BigDownload], allowed: _planner.Collection[str], yes: bool, interactive: bool,
                      ask: PlannerAsk, say: PlannerSay) -> list[str]:
    """Ask about each big download by itself. Returns what was not agreed to, with everything that needs it.
    --yes covers the usual set, which is all a plain install brings, and never an extra."""
    refused: list[str] = []
    for item in items:
        key = item["key"]
        if key in allowed:
            continue
        if yes and feature_row(key)["default"]:
            say(big_download_question(item))
        elif not interactive or not _confirm(ask, f"\n{big_download_question(item)}\nDownload it? [y/N]: "):
            refused.append(key)
    if refused:
        say("Left out, because a big download needs its own yes: "
            + ", ".join(feature_row(k)["title"] for k in refused)
            + f".\nTo agree to it in a script, add: --allow-download {','.join(refused)}")
        for key in feature_keys():                          # the registry lists a feature after what it needs
            if key not in refused and set(refused) & set(feature_row(key)["needs"]):
                refused.append(key)
    return refused


def update_download(key: str, preview: Mapping[str, Any]) -> list[BigDownload]:
    """The same question for updating one feature's packages: one item when it is big, else none."""
    size = sum((preview.get("downloads") or {}).values())
    return [{"key": key, "title": f"Updating {feature_row(key)['title']}", "bytes": size}] if size >= BIG_DOWNLOAD else []


def without_downloads(plan: _planner.Sequence[PlanStep], refused: _planner.Collection[str]) -> list[PlanStep]:
    """The plan with a refused feature's work replaced by one line that says so. Whatever needs it is left out too."""
    out, said = [], set()
    for step in plan:
        key = step["feature"]
        if key not in refused:
            out.append(step)
        elif key not in said:
            said.add(key)
            out.append(_step(key, "download-refused", "note",
                             f"{feature_row(key)['title']} was left out, because its big download was not agreed to. Add "
                             f"it with: sudo aiov2_ctl --install --only {key}", False, "", skips=True))
    return out


def _together_steps(key: str, state: PlannerState) -> list[PlanStep]:
    """The one step for the Together tab: an empty switch file, written as the user. Nothing is installed."""
    user, home = state.get("user"), state.get("home")
    if not user or not home:
        return [_step(key, "no-user", "note", NO_USER_MESSAGE.replace("the ops app", "the Together tab"), False,
                      "", blocks=True)]
    folder = together_home(home)
    return [_step(key, "on", "together-on",
                  f"Switch on the Together tab in the ops app for {user}: an empty file, {folder}/enabled, the "
                  f"folder 0700. It reads places, weather and world moments from to.gether.earth while you use it. "
                  f"It installs no packages and switches no rail. Your position is sent only when you press Find "
                  f"me, rounded to about a kilometre. Sending signals has its own switch in the tab, off to begin "
                  f"with.",
                  False, f"Remove {folder}/enabled", path=folder)]


IGA_LAUNCHER_FILE = "iga-browser.desktop"


def iga_home(home: PlannerPath) -> str:
    """Where a user's IGA browser switch, bookmarks, history (only if asked for) and browser profile are kept."""
    return _feature_home(home, "iga")


def _browser_steps(key: str, state: PlannerState) -> list[PlanStep]:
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
                  launcher_missing="browser-launcher" not in state.get("present", ()),
                  source=state.get("app_source"))]


def wiki_pictures_url(remote: str | None = None) -> str:
    """Where the wiki's pictures are served from: the wiki of the repository this was installed from, or the
    main repository's when that is not known. Each one is checked against the list in the checkout either way."""
    slug = repo_slug(remote)
    if not slug or slug.lower() == PROJECT_REPO:           # however its name was typed
        slug = PROJECT_REPO
    return f"https://raw.githubusercontent.com/wiki/{slug}/"


def good_wiki_pictures(data: object) -> WikiPictures:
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


def load_wiki_pictures(source: PlannerPath | None) -> WikiPictures:
    """The list of the wiki's pictures kept in the checkout, or {} when there is none."""
    try:
        if source is None:
            return {}
        with (Path(source) / WIKI_DIR / "pictures.json").open(encoding="utf-8") as f:
            return good_wiki_pictures(json.load(f))
    except (OSError, ValueError, TypeError):
        return {}


def _wiki_picture_matches(target: PlannerPath, info: WikiPicture) -> bool:
    """A previous version can leave a different WebP of exactly the expected length."""
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            cached = os.fstat(fd)
            if not stat.S_ISREG(cached.st_mode) or cached.st_size != info["bytes"]:
                return False
            with os.fdopen(fd, "rb", closefd=False) as f:
                return hashlib.sha256(f.read(info["bytes"] + 1)).hexdigest() == info["sha256"]
        finally:
            os.close(fd)
    except OSError:
        return False


def wiki_pictures_missing(pictures: WikiPictures, folder: PlannerPath) -> list[str]:
    """List missing, unreadable or mismatched pictures without fetching anything."""
    return [path for path, info in sorted(pictures.items())
            if not _wiki_picture_matches(Path(folder) / path, info)]


def _wiki_manifest_stamp(pictures: WikiPictures) -> str:
    """The user worker must have checked the same manifest as the planner."""
    return hashlib.sha256(json.dumps(pictures, sort_keys=True).encode()).hexdigest()


def _wiki_cache_ready(pictures: WikiPictures, source: PlannerPath, who: pwd.struct_passwd,
                      euid: int, run: PlannerRun) -> bool:
    """Keep the privileged planner out of user-controlled files, even during repair."""
    folder = wiki_home(who.pw_dir)
    if euid != 0:
        return not wiki_pictures_missing(pictures, folder)
    try:
        if not Path(folder).is_dir():
            return False
    except (OSError, ValueError):
        return False
    cmd = ["/usr/bin/python3", CONTROLLER_PATH, "--wiki-pictures", "check", source, folder]
    rc, out, _ = run(as_user(who.pw_name, cmd, euid=euid), cwd="/", timeout=60)
    return rc == 0 and out.strip() == _wiki_manifest_stamp(pictures)


def fetch_wiki_pictures(
        pictures: WikiPictures, folder: PlannerPath, base_url: str, get: Callable[[str], bytes] | None = None) -> tuple[list[str], list[str], list[tuple[str, str]]]:
    """Download the listed pictures that are not already here. Each is checked against its size and SHA-256
    before it is put in place, so a wrong or cut-off file is never kept. Returns (fetched, already, failed);
    failed is [(path, why)]."""
    import hashlib

    def over_the_network(url: str) -> bytes:
        import urllib.request
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.read(WIKI_PICTURE_LIMIT + 1)
    get = get or over_the_network
    fetched, already, failed = [], [], []
    for path, info in sorted(pictures.items()):
        target = Path(folder) / path
        if _wiki_picture_matches(target, info):
            already.append(path)
            continue
        try:
            data = get(base_url + path)
        except Exception as exc:
            failed.append((path, str(exc) or type(exc).__name__))
            continue
        if len(data) != info["bytes"] or hashlib.sha256(data).hexdigest() != info["sha256"]:
            failed.append((path, "what came back is not the listed picture"))
            continue
        try:
            _atomic_write(target, data, binary=True, strict_sync=True)
        except OSError as exc:
            failed.append((path, f"could not save picture: {exc.strerror or type(exc).__name__}"))
            continue
        fetched.append(path)
    return fetched, already, failed


def wiki_pictures_command(args: Iterable[str] | None) -> int:
    """Verify the local cache or fetch missing pictures as the owning user."""
    args = list(args or ())
    check = len(args) == 3 and args[0] == "check"
    if not check and (len(args) != 4 or args[0] != "fetch"):
        print("Usage: aiov2_ctl --wiki-pictures check CHECKOUT FOLDER | fetch CHECKOUT FOLDER URL")
        return 2
    if os.geteuid() == 0:
        print("Run this as yourself, not as root: the pictures go in your own folder.")
        return 1
    if not check and not args[3].startswith(("https://", "file://")):
        print("The address must start with https:// (or file:// for a copy on this machine).")
        return 2
    pictures = load_wiki_pictures(args[1])
    if not pictures:
        print(f"No list of pictures in {Path(args[1]) / WIKI_DIR}.")
        return 1
    if check:
        missing = wiki_pictures_missing(pictures, args[2])
        if missing:
            print(f"{len(missing)} missing or invalid.")
            return 1
        print(_wiki_manifest_stamp(pictures))
        return 0
    fetched, already, failed = fetch_wiki_pictures(pictures, args[2], args[3])
    print(f"{len(fetched)} downloaded, {len(already)} already here, {len(failed)} failed.")
    for path, why in failed[:5]:
        print(f"  {path}: {why}")
    return 1 if failed else 0


def _wiki_steps(key: str, state: PlannerState) -> list[PlanStep]:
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
                      f"pages are already here, in {Path(source) / WIKI_DIR}, and are read offline.",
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


def _ops_steps(key: str, selected: _planner.Collection[str], state: PlannerState) -> list[PlanStep]:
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
        steps.append(_step(key, "fonts", "fonts",
                           f"Put the app's own fonts in {home}/{FONTS_HOME}, as {user}, where they are not there yet.", False,
                           f"Remove {home}/{FONTS_HOME}", path=path))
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


def install_prerequisites(plan: _planner.Sequence[PlanStep]) -> list[PlanStep]:
    """Attach a step graph and keep prerequisites ahead of their dependants.

    Independent feature branches keep running. Each feature needs its parents, and activation/setup also
    needs its own packages. Package-only features carry the parent prerequisites on their apt step.
    service-off is safety cleanup: it must still run after a partly failed apt operation added a service.
    core.meta also stays independent so a failed install can retain its diagnostic journal.
    """
    anchors = {}
    for step in plan:
        relevant = (step["kind"] in ("apt", "launchers", "udev", "gps-speed") or step["kind"].endswith("-on")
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
    # The first remaining step is usually ready. Only search ahead for
    # forward dependencies, preserving the original first-ready tie break.
    ordered, finished = [], set()
    annotated.reverse()
    while annotated:
        if finished.issuperset(annotated[-1]["requires"]):
            ready = annotated.pop()
        else:
            for index in range(len(annotated) - 2, -1, -1):
                if finished.issuperset(annotated[index]["requires"]):
                    ready = annotated.pop(index)
                    break
            else:
                raise InstallError("The install plan has a missing or circular prerequisite; nothing was installed.")
        ordered.append(ready)
        finished.add(ready["id"])
    return ordered


def install_plan(
        selected_keys: Iterable[str], facts: PlannerFacts | None, state: PlannerState | None) -> list[PlanStep]:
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
        if key == "core" and state.get("rail_package"):
            plan.append(_step(key, "rail-tool", "apt", f"Install the package {RAIL_PACKAGE}, because nothing here can "
                              "switch the power rails yet.", True, f"Remove with: sudo apt remove {RAIL_PACKAGE}",
                              packages=(RAIL_PACKAGE,), optional=(RAIL_PACKAGE,)))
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
                              + (", and passive listening." if listening else "; no listening rules.")
                              + f" The code they load is copied to {ROOT_CODE_DIR}, where only root can change it.", True,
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
        elif key == "together":
            plan += _together_steps(key, state)
        elif key == "localai":
            plan += _local_ai_steps(key, state)
        elif key == "wifi-active":
            plan += _wifi_active_steps(key, state)
        elif key == "sdr":
            plan.append(_step(key, "recovery", "systemd",
                              f"Write the readsb recovery ({SDR_RECOVERY_DROPIN_PATH}) and the once-a-minute "
                              f"check ({SDR_WATCHDOG_TIMER}), kept enabled as install always has. It acts only "
                              f"while the SDR rail is on and readsb is running without a tuner; it never "
                              f"switches on a rail that is off. {ADSB_FEED_PLAN}", True,
                              f"sudo systemctl disable --now {SDR_WATCHDOG_TIMER}; remove "
                              f"{SDR_RECOVERY_DROPIN_PATH}", enables=(SDR_WATCHDOG_TIMER,)))
        elif key == "adsb":
            plan.append(_step(key, "feed", "systemd", ADSB_FEED_PLAN, True, "sudo aiov2_ctl --uninstall --only sdr"))
        elif key == "gpsspeed":
            plan.append(_step(key, "speed", "gps-speed",
                              f"Write {GPS_SPEED_DROPIN_PATH} so gpsd stays at the receiver's speed, and restart gpsd "
                              f"if it is running.", True,
                              f"Remove {GPS_SPEED_DROPIN_PATH}, then: sudo systemctl daemon-reload"))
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


def format_plan(plan: Iterable[PlanStep], selected: Iterable[str]) -> str:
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


def format_features(state: PlannerState, facts: PlannerFacts, show_hidden: bool = False,
                    recorded: Iterable[str] = ()) -> str:
    lines = [f"{'feature':<10} {'default':<8} {'installed':<10} what it is, and what it needs", "-" * 78]
    for tier in TIER_ORDER:
        group = [f for f in FEATURES if feature_tier(f) == tier
                 and (show_hidden or _offer_feature(f, state, facts, recorded))]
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


def features_report(
        state: PlannerState, meta: Mapping[str, object] | None, facts: PlannerFacts, how: str | None = None,
        unfinished: bool | str = False, policy: AptPolicy | None = None, show_hidden: bool = False) -> FeaturesReport:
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
        if not show_hidden and not _offer_feature(f, state, facts, recorded):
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


# These are build prerequisites only. Downloading the model and compiling the
# recogniser run separately under the desktop account, never in this root process.
SPEECH_BUILD_TOOLS = {"cmake": "cmake", "make": "make", "gcc": "gcc", "g++": "g++"}


def _missing_speech_packages() -> list[str]:
    return [pkg for tool, pkg in SPEECH_BUILD_TOOLS.items() if not shutil.which("/usr/bin/" + tool)]


def _speech_package_preview() -> PackagePreview:
    missing = _missing_speech_packages()
    # Include headers, linker and the standard C/C++ development libraries.
    packages = missing + (["build-essential"] if any(p != "cmake" for p in missing) else [])
    return _build_package_preview(packages, missing)


# Optional prerequisites only. Never build or run the decoder as root.
HFDL_BUILD_PACKAGES = ("build-essential", "cmake", "pkg-config", "libglib2.0-dev", "libconfig++-dev",
                       "libliquid-dev", "libfftw3-dev", "libsoapysdr-dev", "soapysdr-module-rtlsdr", "zlib1g-dev")
HFDL_BUILD_HEADERS = {
    "libglib2.0-dev": "glib-2.0/glib.h", "libconfig++-dev": "libconfig.h++",
    "libliquid-dev": "liquid/liquid.h", "libfftw3-dev": "fftw3.h",
    "libsoapysdr-dev": "SoapySDR/Device.h", "zlib1g-dev": "zlib.h",
}


VDL2_BUILD_HEADERS = {"zlib1g-dev": "zlib.h", "libglib2.0-dev": "glib-2.0/glib.h",
                      "librtlsdr-dev": "rtl-sdr.h"}
VDL2_BUILD_PACKAGES = ("build-essential", "cmake", "pkg-config", *VDL2_BUILD_HEADERS)


ACARS_BUILD_HEADERS = {"zlib1g-dev": "zlib.h", "librtlsdr-dev": "rtl-sdr.h", "libsndfile1-dev": "sndfile.h"}
ACARS_BUILD_PACKAGES = ("build-essential", "cmake", "pkg-config", *ACARS_BUILD_HEADERS)


AIS_BUILD_HEADERS = {"librtlsdr-dev": "rtl-sdr.h"}
AIS_BUILD_PACKAGES = ("build-essential", "cmake", "pkg-config", *AIS_BUILD_HEADERS)


def _missing_air_packages(packages: tuple[str, ...], headers: Mapping[str, str]) -> list[str]:
    """Check native build inputs without loading a plugin or opening the receiver."""
    installed = {pkg for pkg in packages if package_installed(pkg)}
    missing = [pkg for pkg in packages if pkg not in installed]
    for pkg, header in headers.items():
        if pkg in installed and not (Path("/usr/include") / header).is_file():
            missing.append(pkg)
    if "cmake" in installed and not shutil.which("/usr/bin/cmake"):
        missing.append("cmake")
    if "build-essential" in installed:
        missing.extend(tool for tool in ("make", "gcc", "g++") if not shutil.which("/usr/bin/" + tool))
    if "pkg-config" in installed and not shutil.which("/usr/bin/pkg-config"):
        # On newer Debian releases pkg-config is a transitional package.
        if package_installed("pkgconf"):
            missing.append("pkgconf")
            if not shutil.which("/usr/bin/pkgconf"):
                missing.append("pkgconf-bin")
        else:
            missing.append("pkg-config")
    return missing


def _missing_ais_packages() -> list[str]:
    return _missing_air_packages(AIS_BUILD_PACKAGES, AIS_BUILD_HEADERS)


def _ais_package_preview() -> PackagePreview:
    missing = _missing_ais_packages()
    return _build_package_preview(missing, missing)


def _missing_acars_packages() -> list[str]:
    return _missing_air_packages(ACARS_BUILD_PACKAGES, ACARS_BUILD_HEADERS)


def _acars_package_preview() -> PackagePreview:
    missing = _missing_acars_packages()
    return _build_package_preview(missing, missing)


def _missing_vdl2_packages() -> list[str]:
    return _missing_air_packages(VDL2_BUILD_PACKAGES, VDL2_BUILD_HEADERS)


def _vdl2_package_preview() -> PackagePreview:
    missing = _missing_vdl2_packages()
    return _build_package_preview(missing, missing)


def _missing_hfdl_packages() -> list[str]:
    missing = _missing_air_packages(HFDL_BUILD_PACKAGES, HFDL_BUILD_HEADERS)
    module = "soapysdr-module-rtlsdr"
    pattern = "*/SoapySDR/modules*/librtlsdrSupport.so"
    if any(path.is_file() for path in Path("/usr/lib").glob(pattern)):
        return missing
    if module in missing:
        # A previous install may have only the versioned plugin, without
        # Debian's wrapper. Installing the wrapper will not restore a lost
        # file from a dependency that dpkg still considers installed.
        code, owners, _ = _run_text(["dpkg-query", "-S", "/usr/lib/" + pattern], timeout=30)
        if code == 0:
            for line in owners.splitlines():
                provider = re.match(r"(soapysdr[0-9]+[.][0-9]+-module-rtlsdr)(?::[a-z0-9-]+)?: /usr/lib/", line)
                if provider and provider[1] not in missing and package_installed(provider[1]):
                    missing.append(provider[1])
    else:
        # The unversioned Debian package may only depend on the actual plugin.
        code, depends, _ = _run_text(["dpkg-query", "-W", "-f=${Depends}", module], timeout=30)
        provider = re.search(r"(?:^|,\s*)(soapysdr[0-9]+\.[0-9]+-module-rtlsdr)(?=[ ,:]|$)", depends)
        missing.append(provider[1] if code == 0 and provider else module)
    return missing


def _hfdl_package_preview() -> PackagePreview:
    missing = _missing_hfdl_packages()
    return _build_package_preview(missing, missing)


# The existing weather pipeline uses rtl_fm and SoX for raw audio to WAV.
# Check the distribution tools without opening a receiver or running a build.
RS41_BUILD_PACKAGES = ("build-essential", "make", "gcc", "rtl-sdr", "sox", "libsox-fmt-base")
RS41_BUILD_TOOLS = {"make": "make", "gcc": "gcc", "rtl-sdr": "rtl_fm", "sox": "sox"}


def _missing_rs41_packages() -> list[str]:
    return [pkg for pkg in RS41_BUILD_PACKAGES if not package_installed(pkg)
            or (pkg in RS41_BUILD_TOOLS and not shutil.which("/usr/bin/" + RS41_BUILD_TOOLS[pkg]))]


def _rs41_package_preview() -> PackagePreview:
    missing = _missing_rs41_packages()
    return _build_package_preview(missing, missing)


def _build_package_preview(packages: list[str], missing: list[str]) -> PackagePreview:
    commands = []
    if missing:
        args = apt_install_argv(packages)
        flags = ["--no-remove", "--no-install-recommends"]
        if any(package_installed(pkg) for pkg in missing):
            flags.append("--reinstall")
        commands.append([*args[:2], *flags, *args[2:]])
    return package_preview(commands)


def speech_packages_command(args: list[str]) -> int:
    return _build_packages_command(args, "speech", _speech_package_preview, _missing_speech_packages)


def _build_packages_command(args: list[str], name: str, preview: Callable[[], PackagePreview],
                            missing_packages: Callable[[], list[str]]) -> int:
    if args == ["--preview"]:
        report = preview()
        how = elevation(_run_text(["sudo", "-n", "true"], timeout=10)[0] == 0, shutil.which("pkexec"))
        print(json.dumps(dict(report, root=how)))
        return int(bool(report["errors"]))
    if len(args) != 1 or not re.fullmatch(r"--approve-plan=[0-9a-f]{64}", args[0]):
        print(f"Preview the {name} build packages first with --features {name}-build --preview")
        return 2
    if os.geteuid() != 0:
        print("Installing the reviewed build packages requires root.")
        return 1
    lock = None
    try:
        lock = acquire_privileged_lock()
        report = preview()
        if not approve_preview(report, args[0][15:], False, input, print):
            return 1
        for transaction in report["transactions"]:
            recheck_transaction(transaction["argv"], transaction["changes"])
            if _apt_call(transaction["argv"]):
                print("Build package installation failed. Review a fresh preview.")
                return 1
        missing = missing_packages()
        if missing:
            print("Build tools still missing: " + ", ".join(missing))
            return 1
        return 0
    except (AlreadyRunning, InstallError, OSError) as exc:
        print(str(exc))
        return 1
    finally:
        release_lock(lock)


def features_command(args: Iterable[str] | None = ()) -> int:
    args = list(args or ())
    if args[:1] == ["ais-build"]:
        return _build_packages_command(args[1:], "ais", _ais_package_preview, _missing_ais_packages)
    if args[:1] == ["acars-build"]:
        return _build_packages_command(args[1:], "acars", _acars_package_preview, _missing_acars_packages)
    if args[:1] == ["vdl2-build"]:
        return _build_packages_command(args[1:], "vdl2", _vdl2_package_preview, _missing_vdl2_packages)
    if args[:1] == ["rs41-build"]:
        return _build_packages_command(args[1:], "rs41", _rs41_package_preview, _missing_rs41_packages)
    if args[:1] == ["hfdl-build"]:
        return _build_packages_command(args[1:], "hfdl", _hfdl_package_preview, _missing_hfdl_packages)
    if args[:1] == ["speech-build"]:
        return speech_packages_command(args[1:])
    if args[:1] == ["bootstrap-git"]:
        return bootstrap_git(args[1:])
    if args[:1] == ["preview"]:
        if len(args) != 3 or args[1] not in ("add", "update") or args[2] not in feature_keys():
            print("Usage: aiov2_ctl --features preview add|update FEATURE")
            return 2
        what, key = args[1:]
        if what == "add":
            state = install_state()
            plan, report, _ = fitting_plan(install_plan([key], hardware_facts(), state), state, [key])
            report["big_downloads"] = [{"key": item["key"], "question": big_download_question(item)}
                                       for item in big_downloads(plan, report)]
        else:
            policy = read_policy(_update_packages(key))
            if policy is None:
                print(NOT_AVAILABLE)
                return 1
            report = update_package_preview(_update_with_dependencies(key, policy))
            required = required_unavailable(key, report["unavailable"])
            if key in RADIO_TOOLS and required:
                report["errors"].append("Required decoder packages unavailable: " + ", ".join(required))
            report["big_downloads"] = [{"key": item["key"], "question": big_download_question(item)}
                                       for item in update_download(key, report)]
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
    state = install_state()
    print(format_features(state, hardware_facts(), show_hidden=show_hidden,
                          recorded=set(recorded_features(load_install_meta(), state)) & {"flipper"}))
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
# What this installer itself is written in and fetched with. Putting one on a system that has none is an ordinary
# install; changing or removing one that is there still needs its own yes, like everything in the list above.
OWN_PREREQUISITES = ("git", "python3-pyqt6", "python3-pyqt6.sip")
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


def parse_apt_policy(text: str | None) -> AptPolicy:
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


def package_state(pkg: str, policy: AptPolicy) -> AptState:
    """'ok', 'upgradable', 'missing' (not installed, can be), 'unavailable' (not installed, nowhere to get it)."""
    info = policy.get(pkg) or {"installed": None, "candidate": None}
    if info["installed"]:
        return "upgradable" if info["candidate"] and info["candidate"] != info["installed"] else "ok"
    return "missing" if info["candidate"] else "unavailable"


def _native_player_here(policy: AptPolicy) -> bool:
    """Media plays through GStreamer here, so Qt's player is neither missing nor offered."""
    if (policy.get(QT_PLAYER) or {}).get("installed"):
        return False
    who = invoking_user()
    return bool(who and _user_marker_present(Path(media_home(who.pw_dir)) / "enabled")
                and all(package_installed(p) for p in NATIVE_PLAYER))


def feature_packages(key: str, policy: AptPolicy) -> FeaturePackages:
    """One feature's packages as data: each with its versions and state, and which are missing or upgradable."""
    f = feature_row(key)
    rows = []
    for pkg in f["apt"]:
        if pkg == QT_PLAYER and package_state(pkg, policy) != "ok" and _native_player_here(policy):
            continue
        info = policy.get(pkg) or {"installed": None, "candidate": None}
        rows.append({"name": pkg, "installed": info["installed"], "candidate": info["candidate"],
                     "state": package_state(pkg, policy)})
    return {"key": key, "title": f["title"], "packages": rows,
            "missing": [r["name"] for r in rows if r["state"] == "missing"],
            "upgradable": [r["name"] for r in rows if r["state"] == "upgradable"],
            "unavailable": [r["name"] for r in rows if r["state"] == "unavailable"]}


def _apt_list_mtime(path: str) -> float:
    return Path(path).stat().st_mtime


def lists_info(
        listdir: Callable[[PlannerPath], Iterable[str]] = _apt_list_names,
        getmtime: Callable[[str], float] = _apt_list_mtime, now: float | None = None,
        path: PlannerPath = APT_LISTS_DIR) -> AptLists:
    """{'present': bool, 'age': seconds since the package lists were last fetched, or None}."""
    now = time.time() if now is None else now
    try:
        names = [n for n in listdir(path) if _apt_index(n)]
        newest = max((getmtime(str(Path(path) / n)) for n in names), default=None)
    except OSError:
        return {"present": False, "age": None}
    if newest is None:
        return {"present": False, "age": None}
    return {"present": True, "age": max(0, int(now - newest))}


def age_text(seconds: float | None) -> str:
    if seconds is None:
        return "never fetched"
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = seconds // size
            return f"{n} {word}{'' if n == 1 else 's'} old"
    return "just fetched"


LISTS_KEEP_SECONDS = 86400          # older than this, the versions in a plan may no longer be there to fetch
LISTS_UPDATE = ("apt-get", "-o", "APT::Update::Error-Mode=any", "update")


def fetch_lists_for(plan: _planner.Sequence[PlanStep], state: PlannerState, say: PlannerSay = print,
                    lists: AptLists | None = None, call: PlannerCall | None = None) -> bool:
    """Fetch the package lists before a plan is worked out, when it has packages to install and the lists are
    missing or old. True when they were fetched, so that what is installable has to be read again. Needs root."""
    installed = state.get("installed", ())
    if not any(step["kind"] == "apt" and any(p not in installed for p in step["packages"]) for step in plan):
        return False
    lists = lists_info() if lists is None else lists
    if lists["present"] and lists["age"] < LISTS_KEEP_SECONDS:
        return False
    say("\nFetching the package lists first, to see what can be installed. Nothing is installed yet.")
    if _apt_call(list(LISTS_UPDATE), call) == 0:
        return True
    say("The package lists could not be fetched. Check the network connection.")
    return False


def lists_text(lists: AptLists) -> str:
    if not lists["present"]:
        return "The package lists have never been fetched. Refresh them with: sudo aiov2_ctl --features refresh"
    text = f"Package lists: {age_text(lists['age'])}, so what is shown is as of then."
    if lists["age"] >= 7 * 86400:
        text += " Refresh them with: sudo aiov2_ctl --features refresh (this contacts the package servers)."
    return text


def read_policy(packages: _planner.Collection[str], run: PlannerRun = _run_text) -> AptPolicy | None:
    """What apt-cache knows of the packages, or None when there is no apt-cache or it fails. Reads only the lists
    on this machine: no network."""
    if not packages:
        return {}
    rc, out, _ = run(["apt-cache", "policy", *packages], timeout=120)
    if rc != 0 and not out:
        return None
    return parse_apt_policy(out)


def _package_keys(meta: object = None) -> list[str]:
    """Package reports need no device detection. Include companion permissions only if selected."""
    recorded = meta.get("features") if isinstance(meta, dict) else None
    return [key for key in feature_keys() if key != "flipper" or (isinstance(recorded, list) and key in recorded)]


def packages_report(policy: AptPolicy | None, lists: AptLists, keys: Iterable[str] | None = None) -> PackagesReport:
    """--features packages as data. `policy` None means not available."""
    if keys is None:
        keys = _package_keys()
    if policy is None:
        return {"version": 1, "available": False, "error": NOT_AVAILABLE, "lists": lists, "features": []}
    return {"version": 1, "available": True, "error": "", "lists": lists,
            "features": [feature_packages(k, policy) for k in keys]}


def format_packages(report: PackagesReport) -> str:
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


def feature_update_plan(key: str, policy: AptPolicy) -> FeatureUpdatePlan:
    """{'upgrade': [...], 'install': [...], 'unavailable': [...]} for one feature's packages."""
    f = feature_packages(key, policy)
    plan: FeatureUpdatePlan = {"upgrade": f["upgradable"], "install": f["missing"], "unavailable": f["unavailable"]}
    if key in RADIO_TOOLS and not required_unavailable(key, plan["unavailable"]):
        repairs = _radio_repairs(key, _missing_decoder_tools(key), installing=plan["install"] + plan["upgrade"])
        if repairs:
            plan["repair"] = repairs
    return plan


def _update_scope(key: str) -> list[str]:
    """Radio updates maintain their receiver prerequisites, never unrelated features or services."""
    if key not in RADIO_TOOLS:
        return [key]
    return [module for module in resolve_features([key]) if module in RADIO_TOOLS]


def _update_packages(key: str) -> list[str]:
    return list(dict.fromkeys(pkg for module in _update_scope(key) for pkg in feature_row(module)["apt"]))


def _update_with_dependencies(key: str, policy: AptPolicy) -> FeatureUpdatePlan:
    plan = feature_update_plan(key, policy)
    for parent in _update_scope(key):
        if parent == key:
            continue
        packages = feature_packages(parent, policy)
        plan["install"].extend(packages["missing"])
        plan["unavailable"].extend(packages["unavailable"])
        # A healthy shared receiver is not an invitation to upgrade it.
        if not packages["missing"] and not packages["unavailable"]:
            lost = _missing_decoder_tools(parent)
            if lost:
                plan.setdefault("repair", []).extend(_radio_repairs(parent, lost))
    return plan


def feature_simulation(argv: _planner.Sequence[str], run: PlannerRun = _run_text) -> AptChanges:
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


def transaction_rows(changes: AptChanges) -> set[tuple[str, str, str, str]]:
    return {(kind, row["name"], row.get("from", ""), row["to"]) if isinstance(row, dict)
            else (kind, row, "", "") for kind, rows in changes.items() for row in rows}


PACKAGES_CUT_OFF = ("A package install was cut off. Put it right with: sudo aiov2_ctl --repair\n"
                    "Or by hand, in this order: sudo dpkg --configure -a, then sudo apt-get -f install")
MEND_CONFIGURE = ("dpkg", "--force-confdef", "--force-confold", "--configure", "-a")
MEND_INSTALL = ("apt-get", "-f", "install", "-y", "-o", "Dpkg::Options::=--force-confdef",
                "-o", "Dpkg::Options::=--force-confold")


def package_trouble(run: PlannerRun = _run_text) -> list[str]:
    """What is wrong with the package system itself, in its own words. Empty when it is in order."""
    trouble = []
    for cmd in (["dpkg", "--audit"], ["apt-get", "-s", "check"]):
        rc, out, err = run(cmd, timeout=60)
        if rc or (cmd[0] == "dpkg" and out.strip()):
            trouble.append(err.strip() or out.strip() or "Package manager check failed.")
    try:
        if any(name.isdecimal() for name in os.listdir("/var/lib/dpkg/updates")):
            trouble.append("dpkg has unfinished updates.")
    except OSError as exc:
        if not isinstance(exc, PermissionError):
            trouble.append(str(exc))
    return trouble


def mend_packages(yes: bool, interactive: bool, dry_run: bool, ask: PlannerAsk, say: PlannerSay,
                  run: PlannerRun = _run_text, call: PlannerCall | None = None) -> bool:
    """Finish a package install that was cut off. True when the package system is in order afterwards (or it is only
    a dry run). Asks first, unless `yes`, and never lets apt remove anything without a yes of its own."""
    trouble = package_trouble(run)
    if not trouble:
        return True
    say("A package install was cut off, so apt cannot install anything until it is put right:")
    for line in "\n".join(trouble).splitlines()[:12]:
        say("  " + line)
    say("Repair runs these two, in this order:\n  dpkg --configure -a\n  apt-get -f install")
    if dry_run:
        return True
    if charger_on_battery():
        say("Running on battery. Connect external power first.")
        return False
    if not yes and not (interactive and _confirm(ask, "Run them now? [y/N]: ")):
        say("Left as it is.")
        return False
    _apt_call(list(MEND_CONFIGURE), call)               # a package that never unpacked fails here; the next one fetches it
    try:
        going = feature_simulation(MEND_INSTALL, run)["remove"]
    except InstallError as exc:
        say(f"apt cannot work out how to put it right: {exc}")
        return False
    if going:
        say("apt would remove these to put it right: " + ", ".join(going))
        if not interactive or not _confirm(ask, "Remove them? [y/N]: "):
            say("Nothing was removed. Look at it yourself with: sudo apt-get -f install")
            return False
    _apt_call(list(MEND_INSTALL), call)
    left = package_trouble(run)
    if left:
        say("The package system is still not in order:\n  " + "\n  ".join("\n".join(left).splitlines()[:12]))
        return False
    say("The package system is in order again.\n")
    return True


def install_readiness(destinations: Iterable[str], run: PlannerRun = _run_text) -> tuple[list[str], list[str]]:
    errors, notes = package_trouble(run), []
    if errors:
        errors.append(PACKAGES_CUT_OFF)
    battery = charger_on_battery()
    if battery:
        errors.append("Running on battery. Connect external power before installing.")
    elif battery is None:
        notes.append("External power state is unavailable.")
    for directory in dict.fromkeys(destinations):
        path = Path(directory)
        try:
            # The parent of a relative path ends at '.', not an empty name that repeats forever.
            while not path.exists() and path.parent != path:
                path = path.parent
            if not path.is_dir() or os.statvfs(path).f_flag & os.ST_RDONLY:
                errors.append(f"{directory}: destination is not a writable filesystem.")
            elif os.geteuid() == 0 and not os.access(path, os.W_OK | os.X_OK):
                errors.append(f"{directory}: destination is not writable.")
            elif shutil.disk_usage(path).free < 128 * 1024**2:
                errors.append(f"{directory}: less than 128 MiB of working space remains.")
        except OSError as exc:
            errors.append(f"{directory}: {exc}")
    return errors, notes


def package_space(transactions: Iterable[AptTransaction], run: PlannerRun,
                  each: list[int] | None = None) -> tuple[list[str], list[str]]:
    """Budget the full unpacked size plus archives, counting shared dependencies only once. `each` is given the
    download size of every transaction, with a shared dependency counted in the first one that brings it."""
    transactions = list(transactions)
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
    if each is not None:
        counted: set[str] = set()
        for t in transactions:
            mine = {name + "=" + new for kind, name, old, new in transaction_rows(t["changes"]) if kind != "remove"}
            each.append(sum(sizes[v][0] for v in mine - counted))
            counted |= mine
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


def protected_change(kind: str, name: str) -> bool:
    """True for a change that needs its own approval: any removal, a kernel, firmware or bootloader, and a protected
    package, unless it is one of the installer's own prerequisites going onto a system that does not have it."""
    base = name.split(":")[0]
    if kind == "remove" or needs_restart(base):
        return True
    return base in PROTECTED_PACKAGES and not (kind == "install" and base in OWN_PREREQUISITES)


def python_swap(rows: Iterable[tuple[str, str, str, str]]) -> str:
    """'Python 3.13 with 3.14' when a transaction would move the system to another Python, else ''.

    A stable Debian never does. A rolling system that is behind, as Kali images are, can: everything installed for
    the old Python goes with it, so a feature that asks for this is left out like one that would remove packages."""
    for kind, name, old, new in rows:
        if kind == "upgrade" and name.partition(":")[0] in ("python3", "python3-minimal"):
            was, now = (re.match(r"(?:\d+:)?(\d+\.\d+)", text or "") for text in (old, new))
            if was and now and was[1] != now[1]:
                return f"Python {was[1]} with {now[1]}"
    return ""


def package_preview(
        commands: Iterable[list[str]], unavailable: Iterable[str] = (), destinations: Iterable[str] = (),
        run: PlannerRun = _run_text, owners: _planner.Sequence[str] = ()) -> PackagePreview:
    """The approval identifies requested commands, exact versions, dependencies and unavailable packages."""
    errors, notes = install_readiness(("/var/lib/dpkg", "/var/cache/apt/archives", *destinations), run)
    transactions = []
    risky = False
    whose, each, downloads = [], [], {}
    misfits: dict[str, str] = {}
    for index, argv in enumerate(commands):
        try:
            changes = feature_simulation(argv, run)
        except InstallError as exc:
            errors.append(str(exc))
            if index < len(owners):
                misfits.setdefault(owners[index], "")
            continue
        gone = sorted(name for kind, name, _, _ in transaction_rows(changes) if kind == "remove")
        if gone and index < len(owners):
            misfits[owners[index]] = ", ".join(gone)
        elif index < len(owners) and (swap := python_swap(transaction_rows(changes))):
            misfits.setdefault(owners[index], swap)
        transactions.append({"argv": argv, "changes": changes})
        whose.append(owners[index] if index < len(owners) else "")
        notes.append("Requested: " + " ".join(argv))
        for kind, name, old, new in sorted(transaction_rows(changes)):
            risky |= protected_change(kind, name)
            if "--reinstall" in argv and old and old == new:
                notes.append(f"Reinstall {name} {new}")
            else:
                notes.append(f"{kind.capitalize()} {name}" + (f" {old} →" if old else "") + (f" {new}" if new else ""))
    space_errors, budget = package_space(transactions, run, each)
    for key, size in zip(whose, each):
        downloads[key] = downloads.get(key, 0) + size       # "" when nobody said whose it is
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
    return {"version": 1, "token": digest, "transactions": transactions, "unavailable": unavailable, "risk": risky, "errors": errors, "notes": notes,
            "downloads": downloads, "misfits": misfits}


def plan_package_preview(plan: _planner.Sequence[PlanStep], state: PlannerState) -> PackagePreview:
    commands, unavailable, owners = [], set(), []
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
            key = step["feature"]
            if key in RADIO_TOOLS:
                if key in DECODER_TOOLS:
                    lost = ([t for t in RADIO_TOOLS[key] if f"{key}-{t}" not in state.get("present", ())]
                            if not missing else _missing_decoder_tools(key))
                else:
                    lost = state.get("missing_radio_tools", {}).get(key, ())
                repairs = _radio_repairs(key, lost, installing=missing)
                if repairs and not set(absent).intersection(required_unavailable(key, missing)):
                    commands.append(_decoder_repair_argv(repairs))
                    owners.append(key)
            unavailable.update(p for p in missing if p in absent)
            wanted = [p for p in missing if p not in absent]
            if wanted:
                commands.append(apt_install_argv(wanted))
                owners.append(step["feature"])
    dirs = ["/usr/local/bin", "/usr/local/share", "/etc/systemd/system", "/etc/sudoers.d",
            str(Path(COMPLETION_PATH).parent)]
    kinds = {step["kind"] for step in plan}
    if "udev" in kinds:
        dirs.append(str(Path(COMPANION_UDEV_PATH).parent))
    if "desktop-entry" in kinds:
        dirs.append(str(Path(SYSTEM_DESKTOP_PATH).parent))
    if state.get("home"):
        home = Path(state["home"])
        dirs += [str(home / ".config"), str(home / ".local" / "share")]
    preview = package_preview(commands, unavailable, dirs, owners=owners)
    preview["notes"].extend(prerequisite_notes)
    if (commands or unavailable) and state.get("no_package_lists"):
        # This can be the very first run, before aiov2_ctl is installed: name only what the system already has.
        preview["errors"].append("This system has not fetched its package lists yet. Check the network connection, run "
                                 "sudo apt-get update, and try again.")
    return preview


def held_back(preview: Mapping[str, Any], asked: Iterable[str]) -> dict[str, str]:
    """{feature: the packages it would remove, the Python it would swap, or ''} for the optional features to leave out so that the rest can go in.

    On a system that is behind its package sources, as Kali often is, one feature's packages may only fit by taking
    others away. That used to stop the whole install. What needs a feature that is left out goes with it. Nothing is
    left out when that is all that was asked for: the plan is then shown and approved, or refused, as it stands."""
    held = {key: why for key, why in (preview.get("misfits") or {}).items() if key and not feature_row(key)["required"]}
    for key in feature_keys():                                  # the registry lists a feature after what it needs
        if key not in held and set(held) & set(feature_row(key)["needs"]):
            held[key] = ""
    rest = {key for key in asked if key not in held and not feature_row(key)["required"]}
    return held if rest else {}


def without_misfits(plan: _planner.Sequence[PlanStep], held: Mapping[str, str]) -> list[PlanStep]:
    """The plan with each feature that does not fit replaced by one line that says so."""
    out, said = [], set()
    for step in plan:
        key = step["feature"]
        if key not in held:
            out.append(step)
        elif key not in said:
            said.add(key)
            verb = "replace" if held[key].startswith("Python ") else "remove"      # package names are lower case
            why = f"They would {verb} {held[key]}." if held[key] else "The package system cannot fit them in."
            if set(held) & set(feature_row(key)["needs"]):
                why = "It needs " + ", ".join(feature_row(k)["title"] for k in feature_row(key)["needs"] if k in held) + "."
            out.append(_step(key, "packages-do-not-fit", "note",
                             f"{feature_row(key)['title']} was left out, because its packages do not fit this system as "
                             f"it is now. {why} The rest still goes in. When the system is up to date, add it with: "
                             f"sudo aiov2_ctl --install --only {key}", False, "", skips=True))
    return out


def fitting_plan(plan: list[PlanStep], state: PlannerState, asked: Iterable[str]) -> tuple[list[PlanStep], PackagePreview, dict[str, str]]:
    """(plan, its package preview, what was left out). The window, --install and --apply all come through here, so an
    approval given in one is for the same packages in the next."""
    preview = plan_package_preview(plan, state)
    if "core" in (preview.get("misfits") or {}):                # only the rail tool brings a package to it
        plan = [_step("core", "rail-tool", "note", f"{RAIL_PACKAGE} does not fit this system as it is now, so the power "
                      f"rails cannot be switched yet. When the system is up to date: sudo apt install {RAIL_PACKAGE}",
                      False, "") if step["id"] == "core.rail-tool" else step for step in plan]
        preview = plan_package_preview(plan, state)
    absent = state.get("unavailable", ())
    if ("media" in (preview.get("misfits") or {}) or QT_PLAYER in absent) and not set(NATIVE_PLAYER) & set(absent):
        native = [_native_player_step(state) | {"requires": step.get("requires", ())} if step["id"] == "media.apt" else step
                  for step in plan if step["id"] != f"media.apt-missing-{QT_PLAYER}"]
        other = plan_package_preview(native, state)
        if "media" not in (other.get("misfits") or {}):
            plan, preview = native, other
    held = held_back(preview, asked)
    if held:
        plan = without_misfits(plan, held)
        preview = plan_package_preview(plan, state)
    return plan, preview, held


def approve_preview(
        report: PackagePreview, token: str | None, interactive: bool, ask: PlannerAsk, say: PlannerSay) -> bool:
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


def recheck_transaction(argv: _planner.Sequence[str], expected: AptChanges, run: PlannerRun = _run_text) -> None:
    current = feature_simulation(argv, run)
    # Earlier approved steps may already have satisfied dependencies.
    if not transaction_rows(current) <= transaction_rows(expected):
        raise InstallError("Package resolution changed since the preview. Review a new preview before continuing.")


def apt_upgrade_only_argv(packages: Iterable[str]) -> list[str]:
    """Upgrade packages that are installed and nothing else, without ever stopping to ask."""
    argv = apt_install_argv(packages)
    return [argv[0], argv[1], "--only-upgrade", *argv[2:]]


def apt_remove_argv(packages: Iterable[str]) -> list[str]:
    """Remove packages, keeping their settings files (not purge) and nothing else with them (not autoremove)."""
    return ["apt-get", "remove", "-y", "-o", "Dpkg::Options::=--force-confdef",
            "-o", "Dpkg::Options::=--force-confold", *packages]


def apt_upgrade_argv(full: bool = False) -> list[str]:
    return ["apt-get", "full-upgrade" if full else "upgrade", "-y", "-o", "Dpkg::Options::=--force-confdef",
            "-o", "Dpkg::Options::=--force-confold"]


def _apt_call(argv: list[str], call: PlannerCall | None = None) -> int:
    call = install_call if call is None else call
    try:
        return call(argv, env=apt_quiet_env(), stdin=subprocess.DEVNULL)
    except OSError as exc:
        print(f"Could not run {argv[0]}: {exc}")
        return 127


def packages_to_remove(
        selected: _planner.Collection[str], kept: Iterable[str], installed: _planner.Collection[str]) -> list[str]:
    """Which packages --uninstall --packages removes: those the removed features list, that are installed, that no
    feature staying installed lists and that are not protected."""
    keep = {*PROTECTED_PACKAGES, "fontconfig"}         # every desktop program looks its fonts up with fontconfig
    for key in kept:
        if key not in selected:
            keep.update(feature_row(key)["apt"])
    gone = []
    for key in selected:
        for pkg in feature_row(key)["apt"]:
            if pkg in installed and pkg not in keep and pkg not in gone:
                gone.append(pkg)
    return gone


def listed_features(meta: object) -> list[str]:
    """The features this installer wrote down as installed. Empty with no record: what is merely in place may be
    the person's own."""
    listed = meta.get("features") if isinstance(meta, dict) else None
    return [k for k in feature_keys() if k in listed] if isinstance(listed, list) else []


def removed_besides(packages: _planner.Collection[str], look: Callable[[list[str]], AptChanges] | None = None) -> list[str]:
    """What apt would take away along with these packages, from a rehearsal that changes nothing. Raises
    InstallError when apt cannot rehearse it."""
    changes = (look or feature_simulation)(apt_remove_argv(packages))
    return sorted({name.split(":")[0] for name in changes["remove"]} - set(packages))


def _confirm(ask: PlannerAsk, question: str) -> bool:
    try:
        answer = ask(question)
    except EOFError:
        answer = ""
    return answer.strip().lower() in ("y", "yes")


def bootstrap_git(args: Iterable[str]) -> int:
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


def update_package_preview(plan: FeatureUpdatePlan, run: PlannerRun = _run_text) -> PackagePreview:
    commands = []
    if plan["upgrade"]:
        commands.append(apt_upgrade_only_argv(plan["upgrade"]))
    if plan["install"]:
        commands.append(apt_install_argv(plan["install"]))
    if plan.get("repair"):
        commands.append(_decoder_repair_argv(plan["repair"]))
    return package_preview(commands, plan["unavailable"], run=run)


def packages_command(
        args: Iterable[str], run: PlannerRun = _run_text, lists: AptLists | None = None,
        euid: int | None = None, ask: PlannerAsk = input, isatty: bool | None = None,
        call: PlannerCall | None = None, say: PlannerSay = print) -> int:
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
        keys = names or _package_keys(load_install_meta())
        pkgs = []
        for k in keys:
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
        policy = read_policy(_update_packages(key), run)
        if policy is None:
            say(NOT_AVAILABLE)
            return 1
        plan = _update_with_dependencies(key, policy)
        title = feature_row(key)["title"]
        required = required_unavailable(key, plan["unavailable"])
        if key in RADIO_TOOLS and required:
            say("Required decoder packages unavailable: " + ", ".join(required))
            return 1
        if plan.get("repair"):
            say("Restore missing decoder tools: " + ", ".join(plan["repair"]))
        if not plan["upgrade"] and not plan["install"] and not plan.get("repair"):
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
        if not yes:
            for item in update_download(key, report):
                if not _confirm(ask, big_download_question(item) + "\nDownload it? [y/N]: "):
                    say("Nothing was changed.")
                    return 0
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
        if not code and key in RADIO_TOOLS:
            missing_tools = [tool for module in _update_scope(key) for tool in _missing_decoder_tools(module)]
            if missing_tools:
                say("Missing decoder tools: " + ", ".join(missing_tools))
                return 1
        say(f"{title}: packages updated." if code == 0 else f"{title}: apt did not finish (exit {code}).")
        return 0 if code == 0 else 1
    finally:
        release_lock(lock)


def parse_sim_upgrade(text: str | None) -> AptChanges:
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


def needs_restart(name: str) -> bool:
    """True for a kernel, firmware or bootloader package: it only takes effect after a restart."""
    return bool(_RESTART_NAME.search(name)) or name in KERNEL_PACKAGES


def system_updates_report(
        sim_upgrade: str | None, sim_full: str | None, lists: AptLists, reboot_required: bool = False,
        on_battery: bool | None = None) -> SystemUpdatesReport:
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


def format_system_updates(rep: SystemUpdatesReport) -> str:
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


def _simulate(full: bool, run: PlannerRun = _run_text) -> str | None:
    rc, out, _ = run(["apt-get", "-s", "full-upgrade" if full else "upgrade"], timeout=180)
    return out if rc == 0 else None


def read_system_updates(
        run: PlannerRun = _run_text, lists: AptLists | None = None,
        exists: Callable[[str], bool] = _installer_target_exists, on_battery: bool | None = None,
        fresh: bool = False) -> SystemUpdatesReport:
    lists = lists_info() if lists is None else lists
    if run is _run_text and not fresh:                  # two half minute questions, asked together and remembered
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(2) as pool:
            sim, full = pool.map(lambda whole: remembered_apt_answer("full-upgrade" if whole else "upgrade",
                                                                     lambda: _simulate(whole)), (False, True))
    else:
        sim = _simulate(False, run)
        full = _simulate(True, run) if sim is not None else None
    return system_updates_report(sim, full if sim is not None else None, lists,
                                 exists(REBOOT_REQUIRED_PATH), on_battery)


def charger_on_battery(ac_online: bool | None = None) -> bool | None:
    """True when running on battery, False on the charger, None when the charger cannot be read."""
    ac = Telemetry.ac_online() if ac_online is None else ac_online
    return None if ac is None else not ac


def system_updates_command(
        args: Iterable[str], run: PlannerRun = _run_text, lists: AptLists | None = None,
        euid: int | None = None, ask: PlannerAsk = input, isatty: bool | None = None,
        call: PlannerCall | None = None, exists: Callable[[str], bool] = _installer_target_exists,
        battery: Callable[[], bool | None] = charger_on_battery, say: PlannerSay = print) -> int:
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
    rep = read_system_updates(run, lists, exists, on_battery, fresh=True)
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


def restart_line(reboot_required: bool, flagged: _planner.Collection[str]) -> str:
    """The last line of an apply, which the app reads: it always starts 'Restart needed: yes' or ': no'."""
    if reboot_required or flagged:
        why = ", ".join(flagged) if flagged else "the system says so"
        return f"Restart needed: yes ({why})."
    return "Restart needed: no."



# ---- the picker: choosing features on a terminal ---------------------------------------------------------------
# FeaturePicker and picker_lines are pure. The two front ends (a full screen, and plain numbered lines for a
# terminal that cannot do one) only read keys and draw what picker_lines returns.

PICKER_KEYS_HELP = "Up/Down move   Space tick or untick   A everything   U the usual set   N only what is needed   Enter go on   Q quit"


# Named sets for the pickers. A group only ever adds ticks to what is ticked already. Permissions for companion
# devices and anything that starts at login stay individual choices, so no group includes them, and a hidden
# feature is never part of one. Full kit is every other feature on offer.
GROUP_LEFT_OUT = ("flipper", "autostart")
FEATURE_GROUPS: tuple[tuple[str, str, tuple[str, ...] | None], ...] = (
    ("full", "Full kit", None),
    ("desktop", "Desktop", ("tray", "app", "console", "wiki", "wikipics", "terminal")),
    ("maps", "Maps & GPS", ("app", "gps", "gpsspeed")),
    ("media", "Media", ("app", "media")),
    ("receivers", "Receiver tools", ("sdr", "adsb", "wxsat", "dab", "iqfiles", "wxalerts", "aprs", "sensors433", "pagers")),
    ("security", "Security tools", SECURITY_FEATURES),
)


def feature_group(name: str, offered: Iterable[str]) -> tuple[str, list[str]]:
    """A group's title and which of the `offered` features belong to it, in the order offered."""
    for key, title, members in FEATURE_GROUPS:
        if key == name:
            return title, [k for k in offered
                           if k not in GROUP_LEFT_OUT and not feature_row(k).get("hidden")
                           and (members is None or k in members)]
    raise InstallError(f"Unknown feature group: {name}")


class FeaturePicker:
    """Which features are ticked, and where the cursor is. Ticking one ticks what it needs; unticking one unticks
    whatever cannot work without it; a required feature stays ticked."""

    def __init__(self, ticked: Iterable[str] | None = None, state: PlannerState | None = None,
                 facts: PlannerFacts | None = None) -> None:
        self.ticked = set(resolve_features(default_features() if ticked is None else ticked))
        self.keys = by_tier([key for key in installable_keys(state)
                             if _offer_feature(feature_row(key), state, facts, self.ticked)])
        self.cursor = 0
        self.message = ""

    def selected(self) -> list[str]:
        return [k for k in self.keys if k in self.ticked]

    def current(self) -> str:
        return self.keys[self.cursor]

    def move(self, delta: int) -> None:
        self.cursor = max(0, min(len(self.keys) - 1, self.cursor + delta))
        self.message = ""

    def toggle(self, key: str | None = None) -> None:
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

    def choose(self, keys: Iterable[str], message: str = "") -> None:
        self.ticked = set(resolve_features(keys))
        self.message = message

    def add_group(self, name: str) -> None:
        """Tick a named group and what it needs, on top of what is ticked already. Nothing is unticked."""
        title, keys = feature_group(name, self.keys)
        before = set(self.ticked)
        self.choose(before | set(keys))
        added = [feature_row(k)["title"] for k in self.keys if k in self.ticked - before]
        self.message = (f"{title} added: {', '.join(added)}." if added
                        else f"Everything in {title} is already ticked.")

    def press(self, key: str) -> Literal["accept", "cancel"] | None:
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


def picker_row_note(key: str, state: PlannerState, facts: PlannerFacts) -> str:
    """The few words at the end of a feature's row: whether it is installed and whether its hardware was found."""
    row = feature_row(key)
    words = {"yes": "installed", "partly": "partly installed", "no": ""}[feature_installed(key, state)]
    notes = [words] if words else []
    if row["hardware"] and facts.get(row["hardware"]) is False:
        notes.append(HARDWARE_TITLES[row["hardware"]] + " not found")
    return ", ".join(notes)


def picker_lines(
        picker: FeaturePicker, state: PlannerState, facts: PlannerFacts, numbered: bool = False) -> list[PickerLine]:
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


def wrap_for_screen(lines: Iterable[PickerLine], width: int) -> list[PickerLine]:
    """picker_lines folded to a screen `width` wide, keeping which row is the cursor's."""
    import textwrap
    out = []
    for text, cursor in lines:
        # A feature's row that is too long carries on under its title, not under its tick box.
        hang = "     " if text.startswith((" [", "  ")) and "] " in text[:12] else ""
        parts = textwrap.wrap(text, max(20, width - 1), subsequent_indent=hang) or [""]
        out += [(part, cursor) for part in parts]
    return out


def pick_on_screen(picker: FeaturePicker, state: PlannerState, facts: PlannerFacts) -> list[str] | None:
    """The full-screen picker. Returns the chosen keys, or None if the user quit. Raises if the terminal cannot
    do a full screen, so the caller can fall back to plain lines."""
    import curses

    names = {curses.KEY_UP: "up", curses.KEY_DOWN: "down", curses.KEY_HOME: "home", curses.KEY_END: "end",
             curses.KEY_ENTER: "enter", 10: "enter", 13: "enter", 27: "escape", ord(" "): "space"}

    def loop(screen: curses.window) -> list[str] | None:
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


def pick_by_lines(
        picker: FeaturePicker, state: PlannerState, facts: PlannerFacts, ask: PlannerAsk = input,
        say: PlannerSay = print) -> list[str] | None:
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


PickerScreen = Callable[[FeaturePicker, PlannerState, PlannerFacts], list[str] | None]


def pick_features(
        picker: FeaturePicker, state: PlannerState, facts: PlannerFacts, ask: PlannerAsk = input,
        say: PlannerSay = print, screen: PickerScreen = pick_on_screen,
        environ: Mapping[str, str] | None = None) -> list[str] | None:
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

InstallStep = dict[str, Any]
InstallContext = dict[str, Any]
InstallStatus = Literal["done", "already", "failed", "note", "skipped", "blocked"]
InstallAction = Callable[[InstallStep, InstallContext], tuple[InstallStatus, str]]
InstallOutcome = tuple[InstallStep, str, str]
InstallerSay = Callable[[str], object]
InstallExecutor = Callable[[list[InstallStep], InstallContext, InstallerSay], list[InstallOutcome]]
InstallerRun = Callable[..., tuple[int, str, str]]
InstallerProcess = Callable[[list[str], str | None], bool]
UnitProbe = Callable[[str], bool | None]


def source_checkout(this_file: str | Path, installed_path: str | Path, git_root: str | Path | None,
                    recorded: str | Path | None) -> str | None:
    """The checkout to install from, or None to install the running file itself. The file being run always
    wins: its own git checkout if it is in one, else itself. Only the installed copy running itself falls back
    to the checkout an earlier install recorded. (A downloaded newer file used to be passed over for that older
    checkout, and the install reported success having put the old program back.)"""
    if git_root:
        return str(git_root)
    if recorded and Path(this_file) == Path(installed_path):
        return str(recorded)
    return None


InstallSource = tuple[str, str | None, dict[str, object]]


def without_credentials(url: object) -> object:
    """A git address with any user name, password or token taken out. The plain user of an ssh address stays, since
    the address does not work without it."""
    if not isinstance(url, str) or "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    host, slash, path = rest.partition("/")
    login, at, name = host.rpartition("@")
    if at and scheme.lower() in ("ssh", "git+ssh"):
        host = login.partition(":")[0] + "@" + name
    else:
        host = name
        path = re.split(r"[?#]", path, maxsplit=1)[0]
    return f"{scheme}://{host}{slash}{path}"


def install_record_text(meta: Mapping[str, Any]) -> str:
    """The install record as it is written. Anybody on the system can read it, so no address in it keeps a token."""
    record = dict(meta)
    if "remote" in record:
        record["remote"] = without_credentials(record["remote"])
    return json.dumps(record, indent=2)


class CoreCopyContext(TypedDict):
    source: InstallSource


def install_source(staged: str | Path | None = None) -> InstallSource:
    """(source file, icons folder or None, metadata) for this run: the git checkout this is run from when there
    is one, else just this file; the installed copy run by itself uses the checkout a previous install recorded.

    With `staged` the files come from that root-owned staged tree (an update installing only the reviewed
    commit) instead of the live checkout, while the metadata still records the real checkout, since that is
    where later update checks look."""
    if staged:
        _, _, meta = install_source()
        tree = Path(staged)
        simg = tree / "img"
        return str(tree / "aiov2_ctl.py"), (str(simg) if _directory_exists(simg) else None), meta
    stored = load_install_meta() or {}
    recorded = stored.get("repo_path")
    installed = _update_checkout_path(INSTALLED_PATH)
    repo = source_checkout(CONTROLLER_PATH, installed, get_git_root(), _checkout_directory(recorded))
    meta = dict(stored)
    if not repo and Path(CONTROLLER_PATH) != installed:
        # Run from a loose file (a download, a copy): the old record no longer says where this came from.
        for key in ("repo_path", "branch"):
            meta.pop(key, None)
    if repo and _checkout_file(Path(repo) / "aiov2_ctl.py"):
        repo = str(_update_checkout_path(repo))
        meta["repo_path"] = repo
        try:
            meta["remote"] = checked_output(
                ["git", "remote", "get-url", "origin"], cwd=repo,
                timeout=10).strip()
        except Exception:
            # The same refusal as in get_git_root: read the address from the checkout's own file.
            try:
                url = origin_from_config((Path(repo) / ".git" / "config").read_text())
            except OSError:
                url = None
            if url:
                meta["remote"] = url
        meta["branch"] = get_git_branch(repo) or "main"
        root = Path(repo)
        return str(root / "aiov2_ctl.py"), str(root / "img"), meta
    # A wheel ships the same icons under ops_gui, without a Git checkout.
    packaged = Path(CONTROLLER_PATH).parent / "ops_gui" / "_assets" / "img"
    return CONTROLLER_PATH, (str(packaged) if _directory_exists(packaged) else None), meta


def _fsync_dir(path: str | Path, *, strict: bool = False) -> None:
    """Keep optional files best effort. Recovery records must report uncertain durability."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        if strict:
            raise


def _ensure_publish_dir(directory: str | Path) -> None:
    """Persist each newly created directory entry before relying on a file inside it."""
    path = Path(directory)
    if path.is_dir():
        return
    if path.parent == path:
        raise NotADirectoryError(directory)
    _ensure_publish_dir(path.parent)
    path.mkdir(exist_ok=True)
    _fsync_dir(path.parent, strict=True)


def _atomic_write(path: str | Path, data: str | bytes, mode: int = 0o644, binary: bool = False,
                  strict_sync: bool = False, expected_original: bytes | None = None,
                  before_replace: Callable[[], None] | None = None) -> None:
    """Write data to path atomically: a unique sibling temp in the same folder, flushed and fsynced, chmod'd,
    then renamed over the destination. A rename on one filesystem is atomic, so a reader (or an interruption)
    only ever sees the whole old file or the whole new one, never a half-written one. A failed temp is removed
    before rename. A later sync error leaves the new file visible with durability unconfirmed."""
    target = Path(path)
    directory = str(target.parent)
    if strict_sync:
        _ensure_publish_dir(directory)
    else:
        os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=target.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb" if binary else "w") as f:
            os.fchmod(f.fileno(), mode)
            if f.write(data) != len(data):
                raise OSError("incomplete staged file write")
            f.flush()
            os.fsync(f.fileno())
        if expected_original is not None:
            # An editor need not take our directory lock. Check again after staging and syncing.
            current = os.stat(path, follow_symlinks=False)
            if (not stat.S_ISREG(current.st_mode) or stat.S_IMODE(current.st_mode) != mode
                    or current.st_size != len(expected_original)):
                raise OSError(f"{path} changed during update, review it and retry")
            with open(path, "rb") as source:
                if source.read(len(expected_original) + 1) != expected_original:
                    raise OSError(f"{path} changed during update, review it and retry")
        if before_replace is not None:
            before_replace()
        os.replace(tmp, path)
        if strict_sync:
            _fsync_dir(directory, strict=True)
        else:
            _fsync_dir(directory)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _backup_path(path: str | Path) -> str:
    """Where the one kept previous copy of a file lives."""
    return os.fspath(path) + BACKUP_SUFFIX


def _recovery_copy(source: Path, *, backing_up: bool) -> tuple[bytes, int] | None:
    """Read bytes and mode from the same regular file, never through a final link."""
    try:
        info = source.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        if backing_up:
            raise OSError(f"cannot back up non-regular file: {source}")
        return None
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        current = os.fstat(fd)
        if not stat.S_ISREG(current.st_mode) or not os.path.samestat(info, current):
            raise OSError(f"{source} changed while opening it for recovery")
        return f.read(), current.st_mode & 0o777


def _keep_previous(path: str | Path) -> bool:
    """A new installation needs no backup. An upgrade must secure its rollback copy first."""
    copy = _recovery_copy(Path(path), backing_up=True)
    if copy is None:
        return False
    data, mode = copy
    if Path(path) == Path(INSTALLED_PATH) and not _valid_controller(data):
        # A repair must not destroy the last usable rollback copy.
        _atomic_write(os.fspath(path) + ".corrupt", data, mode=0o600, binary=True, strict_sync=True)
        return False
    _atomic_write(_backup_path(path), data, mode=mode, binary=True, strict_sync=True)
    return True


def _valid_controller(data: bytes) -> bool:
    """Check syntax without importing or executing the staged program."""
    try:
        if not data.strip():
            return False
        compile(data, "aiov2_ctl.py", "exec", dont_inherit=True)
        return True
    except (ValueError, SyntaxError, RecursionError):
        return False


def restore_previous(path: str | Path) -> bool:
    """Put the one kept previous copy of a file back in place, atomically. Only ever called when a person asks
    for it explicitly (never during an install or at boot). Returns True when a copy was restored, False when
    there is none to restore."""
    copy = _recovery_copy(Path(_backup_path(path)), backing_up=False)
    if copy is None:
        return False
    data, mode = copy
    if Path(path) == Path(INSTALLED_PATH) and not _valid_controller(data):
        return False
    is_config = Path(path) in (Path(CONFIG_PATH), Path(USER_CONFIG_PATH))
    if is_config:
        try:
            from .config import _decode_config
            _decode_config(data)
        except (ValueError, RecursionError):
            return False
    _atomic_write(path, data, mode=mode, binary=True, strict_sync=True)
    return True


RESTORE_TARGETS = {
    "controller": (lambda: INSTALLED_PATH, "the controller"),
    "config": (lambda: CONFIG_PATH, "the system config"),
}
RESTORE_USAGE = ("Usage: sudo aiov2_ctl --restore-previous controller|config\n"
                 "       Puts back the one previous copy kept beside the file before a save or install replaced\n"
                 "       it. This is only ever done when you ask for it.")


def restore_command(args: Iterable[str] | None, euid: int | None = None,
                    say: Callable[[str], object] = print) -> int:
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
    # Manual recovery is never one of the nested installs supervised by --update-install.
    # Take the same lock before inspecting the backup, even if a parent left a lock marker.
    try:
        lock = acquire_privileged_lock(environ={})
    except AlreadyRunning as exc:
        say(str(exc))
        return 1
    except OSError as exc:
        say(f"Could not lock the installer for restoration: {exc}. Nothing was restored.")
        return 1
    try:
        if not Path(_backup_path(path)).is_file():
            say(f"There is no kept previous copy of {label} to restore.")
            return 1
        if not restore_previous(path):
            say(f"The previous copy of {label} is missing or damaged.")
            return 1
    except OSError as exc:
        say(f"Could not confirm restoration of {label}: {exc}. Check the current file before retrying.")
        return 1
    finally:
        release_lock(lock)
    say(f"Put back the previous copy of {label}. Restart the app to use it.")
    return 0


def _write_system_file(path: str | Path, text: str, mode: int = 0o644) -> bool:
    """Write a file root owns, in a folder root owns, atomically: a temp in the same folder, flushed and renamed
    into place, so an interruption leaves the old file whole rather than half written. True when it changed."""
    target = Path(path)
    metadata = target == Path(INSTALL_META_PATH)
    # Compare and chmod the same descriptor. Replace a link atomically just like
    # any other non-matching entry, even when its referent has matching bytes.
    try:
        regular = stat.S_ISREG(target.lstat().st_mode)
    except FileNotFoundError:
        regular = False
    if regular:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd) as f:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError(f"{target} changed while opening it for installation")
            if f.read() == text:
                os.fchmod(fd, mode)
                if metadata:
                    _fsync_dir(str(target.parent), strict=True)
                return False
    _atomic_write(path, text, mode, strict_sync=metadata)
    return True


def apt_install_argv(packages: Iterable[str]) -> list[str]:
    """The command that installs packages without ever stopping to ask. `-y` answers apt's own question, but
    not the package tool's when a package brings a settings file and one is already there (left by an earlier
    install, or edited): that one waits for a key, and a run with --yes, or one inside the installer window,
    waited for ever. The two options tell it to keep the file that is there and carry on."""
    packages = list(packages)
    # SatDump recommendations can displace the kit's existing VOLK utilities.
    decoder = "satdump-data" in packages or any(p in packages for key, tools in DECODER_TOOLS.items()
                  if set(tools).difference(DECODER_LIBRARIES) for p in feature_row(key)["apt"])
    options = ["--no-install-recommends", "--no-remove"] if decoder else []
    if not decoder and set(packages).intersection({"python3-numpy", "python3-scipy"}):
        options = ["--no-remove"]
    return ["apt-get", "install", "-y", "-o", "Dpkg::Options::=--force-confdef",
            "-o", "Dpkg::Options::=--force-confold", *options, *packages]


def apt_quiet_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment for it: no package's own set-up questions either."""
    return dict(os.environ if environ is None else environ, DEBIAN_FRONTEND="noninteractive")


def _decoder_repair_argv(packages: Iterable[str]) -> list[str]:
    argv = apt_install_argv(packages)
    protect = [] if "--no-remove" in argv else ["--no-remove"]
    return [*argv[:2], "--reinstall", *protect, *argv[2:]]


def _apt_ready(step: InstallStep, status: InstallStatus, message: str) -> tuple[InstallStatus, str]:
    key = step.get("feature", "")
    if key in RADIO_TOOLS:
        missing = _missing_decoder_tools(key)
        if missing:
            return "failed", "Missing decoder tools: " + ", ".join(missing)
    return status, message


def _act_apt(step: InstallStep, ctx: InstallContext) -> tuple[InstallStatus, str]:
    missing = [p for p in step["packages"] if not package_installed(p)]
    key = step.get("feature", "")
    lost = _missing_decoder_tools(key) if key in RADIO_TOOLS else []
    repairs = _radio_repairs(key, lost, installing=missing) if lost else []
    if repairs and any(not package_available(p) for p in required_unavailable(key, missing)):
        repairs = []                    # the feature cannot go in here, so there is nothing of it to repair
    if repairs:
        if "coreutils" in repairs and "approved_transactions" not in ctx:
            return "failed", "Review a coreutils repair for missing tools: " + ", ".join(lost)
        argv = _decoder_repair_argv(repairs)
        if "approved_transactions" in ctx:
            repair = next((t for t in ctx["approved_transactions"] if t["argv"] == argv), None)
            if repair is None:
                return "failed", "Repair needed since preview. Review a fresh preview."
            try:
                recheck_transaction(argv, repair["changes"])
            except InstallError as exc:
                return "failed", str(exc)
        if install_call(argv, env=apt_quiet_env(), stdin=subprocess.DEVNULL):
            return "failed", "Package repair failed for " + ", ".join(lost)
    if not missing:
        return _apt_ready(step, "done" if repairs else "already", "")
    if not ctx.get("apt_updated"):
        ctx["apt_updated"] = True
        if _apt_call(["apt-get", "-o", "APT::Update::Error-Mode=any", "update"]):
            ctx["apt_updated"] = False
            return "failed", "Package list refresh failed; package availability is unknown."
    absent = [p for p in missing if not package_available(p)]
    wanted = [p for p in missing if p not in absent]
    env = apt_quiet_env()
    failed = []
    if wanted and "approved_transactions" in ctx:
        allowed = next((t for t in ctx["approved_transactions"] if "--reinstall" not in t["argv"]
                        and set(wanted) <= set(t["argv"][len(apt_install_argv([])):])), None)
        if allowed is None:
            return "failed", "Packages changed since preview; review again."
        try:
            recheck_transaction(apt_install_argv(wanted), allowed["changes"])
        except InstallError as exc:
            return "failed", str(exc)
    if wanted and install_call(apt_install_argv(wanted), env=env, stdin=subprocess.DEVNULL) != 0:
        if "approved_transactions" in ctx:
            return "failed", "The approved apt command failed. Review a fresh preview before retrying."
        # One at a time, so one broken package does not keep the others out.
        for pkg in wanted:
            if not package_installed(pkg) and install_call(apt_install_argv([pkg]), env=env,
                                                               stdin=subprocess.DEVNULL) != 0:
                failed.append(pkg)
    ctx.setdefault("added", set()).update(p for p in wanted if p not in failed)
    hard = [p for p in absent if p not in step.get("optional", ())]
    soft = [p for p in absent if p in step.get("optional", ())]
    words = []
    if failed:
        words.append(f"could not install {', '.join(failed)}. Try: sudo apt install {' '.join(failed)}")
    for pkg in hard:
        words.append(f"not available on this system: {not_in_sources(pkg)}")
    for pkg in soft:
        if pkg in PACKAGE_HINTS:
            words.append(f"{pkg} not in the package sources. {PACKAGE_HINTS[pkg]}")
        elif pkg in SKIPPABLE_PACKAGES.get(key, ()):
            words.append(f"{pkg} not in the package sources, skipped")
        else:
            words.append(f"{pkg} not in the package sources: the console installs it on first run, as you")
    if failed:
        return "failed", "; ".join(words)
    if hard:
        # The lists were just fetched and do not hold it: nothing went wrong, this system does not have it. The
        # feature is reported as not installed and the rest of the install is a success.
        return "skipped", "; ".join(words)
    return _apt_ready(step, "done" if wanted else "note", "; ".join(words))


def _act_service_off(step: InstallStep, ctx: InstallContext) -> tuple[InstallStatus, str]:
    if step["package"] not in ctx.get("added", ()):
        return "already", ""
    # Only newly added services reach this point. Keep the opt-in default
    # even when the preference is malformed, and report any failed cleanup.
    enabled = read_boot_flag(load_config(), "mesh_on_boot") if step["feature"] == "mesh" else False
    if enabled:
        return "note", "you have set the mesh to start at boot, so that was kept"
    status = call_command(["systemctl", "disable", "--now", *step["disables"]],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if status != 0:
        return "failed", "could not disable the new service. Check its running and boot state"
    if enabled is None:
        return "note", "invalid mesh_on_boot setting. The new service was disabled. Set mesh_on_boot to true or false"
    return "note", f"not started and will not start at boot. Start it with: {step['start']}"


def _act_core_copy(step: Mapping[str, object],
                   ctx: CoreCopyContext) -> tuple[Literal["already", "failed", "done"], str]:
    src = ctx["source"][0]
    # A retry may run from the installed path or an alias of it. Matching
    # path names alone prove neither valid contents nor a durable rename.
    try:
        source = Path(src)
        if not source.is_file():
            return "failed", "the new program could not be read, so nothing was changed: expected a regular file"
        data = source.read_bytes()
    except (OSError, ValueError) as exc:
        return "failed", f"the new program could not be read, so nothing was changed: {exc}"
    if not _valid_controller(data):
        return "failed", "the staged controller is empty or has invalid Python syntax"
    target = Path(INSTALLED_PATH)
    try:
        same = target.is_file() and target.read_bytes() == data
    except OSError as exc:
        return "failed", f"could not confirm the installed program: {exc}"
    if not same:
        try:
            if source.resolve() == target.resolve():
                return "failed", "the installed program changed during the check, please retry"
        except (OSError, RuntimeError) as exc:
            return "failed", f"could not confirm the controller paths: {exc}"
    directory = str(target.parent)
    if same:
        # A retry after a post-rename sync error must confirm the visible entry.
        _fsync_dir(directory, strict=True)
        ensure_sudo_path_link(INSTALLED_PATH)
        return "already", ""
    # Stage the new program in the destination folder, check it landed whole, keep the working copy to fall
    # back to by hand, then rename over the installed program. The rename is atomic, so an interruption leaves
    # the old program whole and runnable, never half written.
    _ensure_publish_dir(directory)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=target.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), 0o755)
            os.fsync(f.fileno())
        with open(tmp, "rb") as f:
            if f.read() != data:
                raise OSError("the staged copy does not match the program being installed")
        # One previous validated copy of the controller, and of the system config, kept before the swap. Only
        # done on a real version change (not when the bytes are identical), and never restored on its own.
        _keep_previous(INSTALLED_PATH)
        if _read_config(CONFIG_PATH) is not None:
            _keep_previous(CONFIG_PATH)
        os.replace(tmp, INSTALLED_PATH)
        _fsync_dir(directory, strict=True)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    ensure_sudo_path_link(INSTALLED_PATH)
    return "done", ""


def _act_core_completion(step: InstallStep, ctx: InstallContext) -> tuple[InstallStatus, str]:
    from .cli import BASH_COMPLETION
    return ("done" if _write_system_file(COMPLETION_PATH, BASH_COMPLETION) else "already"), ""


def verify_unit(text: str, kind: str = "service") -> tuple[bool, str]:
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


def unit_is_enabled(name: str, is_enabled: UnitProbe | None = None) -> bool | None:
    """True when systemd reports the unit enabled. Read only: asks is-enabled, never is-active, so it does not
    start anything while checking."""
    if is_enabled is not None:
        return is_enabled(name)
    return GpioController._service_enabled(name)


def enable_unit(name: str, now: bool = False, run: Callable[[list[str]], int] | None = None,
                is_enabled: UnitProbe | None = None) -> tuple[bool, str]:
    """Enable a systemd unit and check it really took. Returns (ok, detail). daemon-reload and enable both have
    their exit codes checked, and then the unit's own enablement state is read back, so a silently failed enable
    is not reported as success (#267). On failure the detail names the journal command to look at. Never starts
    a service to check: the readback is is-enabled, not is-active."""
    run = call_command if run is None else run
    reload_rc = run(["systemctl", "daemon-reload"])
    enable_rc = run(["systemctl", "enable", "--now", name] if now else ["systemctl", "enable", name])
    if not unit_is_enabled(name, is_enabled) or reload_rc != 0 or enable_rc != 0:
        return False, (f"the unit was written but systemd did not enable it. "
                       f"Look at why with: journalctl -xeu {name}")
    return True, ""


def _act_core_rails_boot(step: InstallStep, ctx: InstallContext) -> tuple[InstallStatus, str]:
    ok, reason = verify_unit(RAILS_BOOT_SERVICE_UNIT, kind="service")
    if not ok:
        return "failed", f"the boot service was not written ({reason}); the one in place was left as it was"
    changed = _write_system_file(RAILS_BOOT_SERVICE_PATH, RAILS_BOOT_SERVICE_UNIT)
    ok, detail = enable_unit(RAILS_BOOT_SERVICE)
    if not ok:
        return "failed", detail
    return ("done" if changed else "already"), ""


def _act_core_sudoers(step: InstallStep, ctx: InstallContext) -> tuple[InstallStatus, str]:
    before = None
    try:
        with open(SUDOERS_PATH) as f:
            before = f.read()
    except OSError:
        pass
    # The commands these rules allow run as root, so the code they load is put where only root can change it.
    copied = False
    if os.geteuid() == 0:
        try:
            copied = install_root_code(Path(ctx["source"][0]).parent)
        except OSError as exc:
            return "failed", f"the code root may load could not be put in place: {exc}"
    # Exact, validated rules for the invoking user only (see build_sudoers).
    if setup_sudoers(listening=step.get("listening", True)) != 0:
        return "failed", "the rules were not written. Run 'sudo aiov2_ctl --setup-sudoers' from your own account"
    return ("already" if _file_is(SUDOERS_PATH, before) and not copied else "done"), ""


def _act_core_meta(step: InstallStep, ctx: InstallContext) -> tuple[InstallStatus, str]:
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
    text = install_record_text(meta)
    return ("done" if _write_system_file(INSTALL_META_PATH, text) else "already"), ""


def _act_tray_assets(step: InstallStep, ctx: InstallContext) -> tuple[InstallStatus, str]:
    img = ctx["source"][1]
    if not img or not _directory_exists(Path(img)):
        return "note", "no icons beside this file (it was not run from a git checkout), so the tray uses a stock icon"
    import filecmp
    there = Path(ASSET_BASE) / Path(os.path.normpath(img)).name
    if _directory_exists(there):
        cmp = filecmp.dircmp(img, there)
        if not cmp.left_only and not cmp.diff_files and not cmp.funny_files:
            return "already", ""
    shutil.copytree(img, there, symlinks=True, dirs_exist_ok=True)
    return "done", ""


def _act_tray_desktop_entry(step: InstallStep, ctx: InstallContext) -> tuple[InstallStatus, str]:
    return ("done" if _write_system_file(SYSTEM_DESKTOP_PATH, SYSTEM_DESKTOP_ENTRY) else "already"), ""


def _act_tray_installer_entry(step: InstallStep, ctx: InstallContext) -> tuple[InstallStatus, str]:
    return ("done" if _write_system_file(INSTALLER_DESKTOP_PATH, INSTALLER_DESKTOP_ENTRY) else "already"), ""


def _act_flipper_udev(step: InstallStep, ctx: InstallContext) -> tuple[InstallStatus, str]:
    if _file_is(COMPANION_UDEV_PATH, COMPANION_UDEV_RULES):
        return "already", ""
    ensure_companion_udev_rules()
    return "done", "replug the device for the rule to apply"


def _gpsd_reread() -> bool:
    """Have systemd read gpsd's files again. gpsd is only restarted when it is already running."""
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    return (call_command(["systemctl", "daemon-reload"], **quiet) == 0
            and call_command(["systemctl", "try-restart", "gpsd.service"], **quiet) == 0)


def _act_gps_speed(step: InstallStep, ctx: InstallContext) -> tuple[InstallStatus, str]:
    if _file_is(GPS_SPEED_DROPIN_PATH, GPS_SPEED_DROPIN):
        return "already", ""
    ok, reason = verify_unit(GPS_SPEED_DROPIN, kind="dropin")
    if not ok:
        return "failed", f"the gpsd setting was not written ({reason})"
    _write_system_file(GPS_SPEED_DROPIN_PATH, GPS_SPEED_DROPIN)
    return "done", "" if _gpsd_reread() else "it applies when gpsd next starts"


def _act_sdr_recovery(step: InstallStep, ctx: InstallContext) -> tuple[InstallStatus, str]:
    units = (
        (SDR_RECOVERY_DROPIN_PATH, SDR_RECOVERY_DROPIN, "dropin"),
        (f"/etc/systemd/system/{SDR_WATCHDOG_SERVICE}", SDR_WATCHDOG_SERVICE_UNIT, "service"),
        (f"/etc/systemd/system/{SDR_WATCHDOG_TIMER}", SDR_WATCHDOG_TIMER_UNIT, "timer"),
    )
    # Check every unit is whole before writing any of them, so a bad one never half-replaces the set in place.
    for path, content, kind in units:
        ok, reason = verify_unit(content, kind=kind)
        if not ok:
            return "failed", f"the recovery unit {Path(path).name} was not written ({reason})"
    changed = False
    for path, content, kind in units:
        changed = _write_system_file(path, content) or changed
    ok, detail = enable_unit(SDR_WATCHDOG_TIMER, now=True)
    if not ok:
        return "failed", detail
    status, words = sync_adsb_feed()
    return ("done" if changed and status == "already" else status), words


def _act_adsb_feed(step: InstallStep, ctx: InstallContext) -> tuple[InstallStatus, str]:
    return sync_adsb_feed()


def _act_old_folder(step: InstallStep, ctx: InstallContext, run: InstallerRun = _run_text,
                    closer: Callable[[str, InstallerProcess], tuple[int, bool]] | None = None,
                    asking: Callable[[str, InstallerProcess], bool] | None = None) -> tuple[InstallStatus, str]:
    """Clear away the folder the ops app used to be cloned into, under the same rule an uninstall uses: only
    when it holds nothing of the user's. An app running from it that asked for this install keeps its folder:
    it goes at the next install, once the app has been started again from its new place."""
    return _remove_ops_folder(step["path"], ctx, run, closer, keep_if_asked=True, asking=asking)


def _act_feature_switch_on(step: InstallStep, ctx: InstallContext, run: InstallerRun, tab_name: str,
                           *, private: bool = False) -> tuple[InstallStatus, str]:
    user = ctx.get("user")
    if not user:
        return "failed", NO_USER_MESSAGE
    path = step["path"]
    if stat.S_ISREG(_optional_app_mode(Path(path) / "enabled")):
        return "already", ""
    # Keep the filesystem work under the target uid, including when run by sudo.
    script = ("from pathlib import Path\n"
              "import sys\n"
              "folder = Path(sys.argv[1])\n"
              "folder.mkdir(parents=True, exist_ok=True)\n")
    if private:
        script += "folder.chmod(0o700)\n"
    script += "(folder / 'enabled').write_bytes(b'')\n"
    rc, _, err = run(as_user(user, ["/usr/bin/python3", "-I", "-c", script, path]), cwd="/", timeout=30)
    if rc != 0:
        return "failed", (err.strip().splitlines() or ["the switch could not be written"])[-1]
    return "done", f"restart the ops app to see the {tab_name} tab"


def _act_wiki_on(step: InstallStep, ctx: InstallContext,
                 run: InstallerRun = _run_text) -> tuple[InstallStatus, str]:
    return _act_feature_switch_on(step, ctx, run, "Wiki")


def _act_ghost_on(step: InstallStep, ctx: InstallContext,
                  run: InstallerRun = _run_text) -> tuple[InstallStatus, str]:
    return _act_feature_switch_on(step, ctx, run, "Ghost hunt", private=True)


def _act_media_on(step: InstallStep, ctx: InstallContext,
                  run: InstallerRun = _run_text) -> tuple[InstallStatus, str]:
    return _act_feature_switch_on(step, ctx, run, "Media")


def _act_terminal_on(step: InstallStep, ctx: InstallContext,
                     run: InstallerRun = _run_text) -> tuple[InstallStatus, str]:
    return _act_feature_switch_on(step, ctx, run, "Terminal")


def _act_together_on(step: InstallStep, ctx: InstallContext,
                     run: InstallerRun = _run_text) -> tuple[InstallStatus, str]:
    return _act_feature_switch_on(step, ctx, run, "Together", private=True)


def _act_browser_on(step: InstallStep, ctx: InstallContext,
                    run: InstallerRun = _run_text) -> tuple[InstallStatus, str]:
    """The IGA switch file (folder 0700) and its start-menu entry, both as the user, never as root."""
    user = ctx.get("user")
    if not user:
        return "failed", NO_USER_MESSAGE
    source = step.get("source")
    if not source or not app_source(source):
        return "failed", "cannot locate the Ops app to install the IGA start-menu entry"
    status, detail = _act_feature_switch_on(step, ctx, run, "IGA", private=True)
    if status == "failed":
        return status, detail
    rc, _, err = run(as_user(user, ["/usr/bin/python3", "-m", "ops_gui", "--install-iga-launcher"]),
                     cwd=source, timeout=120)
    if rc != 0:
        last = err.strip().splitlines()
        reason = "could not write the IGA start-menu entry" + (f": {last[-1].strip()}" if last else "")
        if status == "done":
            # Roll back only a switch created by this attempt. Leave existing profiles alone.
            marker = str(Path(step["path"]) / "enabled")
            cleanup, why = _un_user_file({"paths": (marker,)}, ctx, run)
            if cleanup == "failed":
                return "failed", f"{reason}. Could not switch the tab back off: {why}"
            return "failed", f"{reason}. The tab is off."
        return "failed", f"{reason}. The existing tab is still on."
    if status == "already" and step.get("launcher_missing"):
        return "done", "restored the IGA start-menu entry"
    return status, detail


def _act_wifi_active_sudoers(step: InstallStep, ctx: InstallContext) -> tuple[InstallStatus, str]:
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


def _act_wifi_active_on(step: InstallStep, ctx: InstallContext,
                        run: InstallerRun = _run_text) -> tuple[InstallStatus, str]:
    """The Wi-Fi+ switch file, folder 0700, written as the user, never as root (modelled on _act_ghost_on)."""
    return _act_feature_switch_on(step, ctx, run, "Wi-Fi+", private=True)


def _act_wiki_pictures(step: InstallStep, ctx: InstallContext,
                       run: InstallerRun = _run_text) -> tuple[InstallStatus, str]:
    user = ctx.get("user")
    if not user:
        return "failed", NO_USER_MESSAGE
    # A failed fetch may have left an older picture of exactly the expected size.
    # Let the user's worker verify the hashes even on retry. Never open user files as root.
    rc, out, err = run(as_user(user, ["/usr/bin/python3", CONTROLLER_PATH, "--wiki-pictures", "fetch",
                                      step["source"], step["path"], step["url"]]), cwd="/", timeout=1800)
    said = [line.strip() for line in (out + "\n" + err).splitlines() if line.strip()]
    if rc != 0:
        # Keep the counts even when three or more individual failures follow.
        if said and re.fullmatch(r"\d+ downloaded, \d+ already here, \d+ failed\.", said[0]):
            return "failed", "; ".join(said[:6])
        return "failed", "; ".join(said[-3:]) or "the pictures could not be downloaded"
    if said and re.fullmatch(r"0 downloaded, \d+ already here, 0 failed\.", said[0]):
        return "already", ""
    return "done", (said[0] if said else "")


def _act_local_ai(step: InstallStep, ctx: InstallContext,
                  run: InstallerRun = _run_text) -> tuple[InstallStatus, str]:
    """The download and the build, as the user. It checks what is there first, so a repeat costs nothing."""
    user = ctx.get("user")
    if not user:
        return "failed", NO_USER_MESSAGE
    rc, out, err = run(as_user(user, ["/usr/bin/python3", "-m", "ops_agent.chat_setup", "install"]),
                       cwd=step["source"], timeout=4 * 3600)
    if rc:
        why = ([line.strip() for line in err.splitlines() if line.strip()] or ["it could not be set up"])[-1]
        return ("skipped" if rc == 3 else "failed"), why     # 3: this uConsole has too little memory or space
    return ("already" if "Already installed." in out else "done"), ""


def _shortcut_texts(home: str | Path, launcher: str | None = None) -> list[bytes | None]:
    texts = []
    selected = (OPS_SHORTCUTS[0 if launcher == "app" else 1],) if launcher else OPS_SHORTCUTS
    for _, name, _ in selected:
        try:
            fd = os.open(Path(home) / ".local" / "share" / "applications" / name,
                         os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                texts.append(os.read(fd, 1 << 16))
            finally:
                os.close(fd)
        except OSError:
            texts.append(None)
    return texts


def _act_launchers(step: InstallStep, ctx: InstallContext,
                   run: InstallerRun = _run_text) -> tuple[InstallStatus, str]:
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


FONTS_HOME = ".local/share/fonts/aiov2_ctl"
FONT_SCRIPT = r"""
changed=0
directory="$HOME/$2"
for font in "$1"/tools/fonts/*.ttf "$1"/tools/fonts/*.otf; do
    [ -f "$font" ] || continue
    name=${font##*/}
    [ ! -e "$directory/$name" ] || continue
    family=$(fc-scan --format '%{family}' "$font") || exit 1
    [ -n "$family" ] || exit 1
    installed=$(fc-list "$family") || exit 1
    [ -z "$installed" ] || continue
    mkdir -p "$directory" && install -m 644 "$font" "$directory/$name" || exit 1
    changed=1
done
[ "$changed" -eq 1 ] || exit 0
if [ -f "$1/tools/fonts/OFL.txt" ] && [ ! -e "$directory/OFL.txt" ]; then
    install -m 644 "$1/tools/fonts/OFL.txt" "$directory/OFL.txt" || exit 1
fi
fc-cache -f "$directory" || exit 1
echo installed
"""


def _act_fonts(step: InstallStep, ctx: InstallContext,
               run: InstallerRun = _run_text) -> tuple[InstallStatus, str]:
    """Copy the fonts that come with the app, as the user. The app works without them, so a miss is only a note."""
    if not ctx.get("user"):
        return "failed", NO_USER_MESSAGE
    rc, out, err = run(as_user(ctx["user"], ["sh", "-c", FONT_SCRIPT, "install-fonts", step["path"], FONTS_HOME]),
                       cwd="/", timeout=120)
    if rc:
        last = [line for line in err.strip().splitlines() if line.strip()]
        return "note", "the app's own fonts were not installed" + (f": {last[-1].strip()}" if last else "")
    return ("done" if "installed" in out else "already"), ""


PHONE_MODULES = {
    "link": "2da73abfa8deae9d0e25f0b256466048d10a5942d8a3d631baf389399e998a8b",
    "charge": "5c655e011f482a159140d58fb0129e118d1a0adacb1f87ae663641b3c7bc31f7",
}


PHONE_DIR = "/usr/local/share/aiov2_ctl/phone"


def _act_phone_services(step: InstallStep, ctx: InstallContext,
                        run: InstallerRun = _run_text) -> tuple[InstallStatus, str]:
    """Install verified standalone scripts. Never run Python from a writable checkout as a root service."""
    import hashlib
    import json
    settings = str(Path(ctx["home"]) / ".config" / "ops_gui" / "settings.json")
    arg = json.dumps(settings.replace("%", "%%").replace("$", "$$"), ensure_ascii=False)
    files = {}
    for name, digest in PHONE_MODULES.items():
        module = "phone_" + name + ".py"
        with (Path(step["path"]) / "ops_agent" / module).open(encoding="utf-8") as stream:
            text = stream.read()
        if hashlib.sha256(text.encode()).hexdigest() != digest:
            return "failed", f"{module} does not match this controller. Update the checkout and controller together."
        script = str(Path(PHONE_DIR) / module)
        files[script] = text
        files[f"/etc/systemd/system/aiov2-phone-{name}.service"] = (
            f"[Unit]\nDescription=Ops phone {name} service\nAfter=NetworkManager.service bluetooth.service\n"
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


def _act_autostart(step: InstallStep, ctx: InstallContext,
                   run: InstallerRun = _run_text) -> tuple[InstallStatus, str]:
    user = ctx.get("user")
    if not user:
        return "failed", NO_USER_MESSAGE
    rc, out, err = run(as_user(user, ["/usr/bin/python3", INSTALLED_PATH, "--autostart"]), cwd="/", timeout=60)
    if rc != 0:
        return "failed", (err or out).strip() or "the autostart entry could not be written"
    return ("already" if "already" in out.lower() else "done"), ""


def _act_note(step: InstallStep, ctx: InstallContext) -> tuple[InstallStatus, str]:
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
    "gpsspeed.speed": _act_gps_speed,
    "sdr.recovery": _act_sdr_recovery,
    "adsb.feed": _act_adsb_feed,
    "autostart.entry": _act_autostart,
}
INSTALL_ACTIONS_BY_KIND = {
    "apt": _act_apt,
    "service-off": _act_service_off,
    "old-folder": _act_old_folder,
    "launchers": _act_launchers,
    "fonts": _act_fonts,
    "phone-services": _act_phone_services,
    "wiki-on": _act_wiki_on,
    "ghost-on": _act_ghost_on,
    "browser-on": _act_browser_on,
    "media-on": _act_media_on,
    "terminal-on": _act_terminal_on,
    "together-on": _act_together_on,
    "wifi-active-on": _act_wifi_active_on,
    "wifi-active-sudoers": _act_wifi_active_sudoers,
    "wiki-pictures": _act_wiki_pictures,
    "local-ai": _act_local_ai,
    "note": _act_note,
}


def step_action(step: InstallStep) -> InstallAction | None:
    return INSTALL_ACTIONS.get(step["id"]) or INSTALL_ACTIONS_BY_KIND.get(step["kind"])


def run_install(plan: Sequence[InstallStep], ctx: InstallContext, say: InstallerSay = print,
                action_for: Callable[[InstallStep], InstallAction | None] = step_action) -> list[InstallOutcome]:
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


def feature_results(selected: Iterable[str], outcomes: Collection[InstallOutcome]) -> list[tuple[str, str, str]]:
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


def format_results(rows: Iterable[tuple[str, str, str]]) -> str:
    lines = ["", "Result", "------"]
    for key, status, words in rows:
        if status in ("failed", "blocked", "not installed"):
            lines.append(f"  {key:<10} {status}: {words}")
        else:
            lines.append(f"  {key:<10} {status}" + (f" ({words})" if words else ""))
    return "\n".join(lines)


# ---- the install record (#261 journal, #266 result record) ---------------------------------------------------
# install.json keeps a journal: the revision going in, the features this run was asked for, each step's
# outcome, and whether the whole install finished. installed_by (the fingerprint the update check reads) is
# written only once a full install finishes with nothing failed, so an interrupted or part-failed install is
# correctly seen as still needing to be run. install-result.json records how the last privileged run ended,
# so the app reports it from fact rather than from the words the installer printed.

InstallOutcomes = Iterable[tuple[dict[str, Any], str, str]]
UpdateState = Literal["", "program", "installer"]


class InstallJournal(TypedDict):
    revision: str | None
    requested: list[str]
    steps: list[dict[str, Any]]
    completed: bool


class InstallResult(TypedDict):
    version: int
    phase: str
    outcome: Literal["ok", "partial", "failed"]
    changed: list[str]
    failed: list[str]
    left: list[str]
    restart: bool
    features: list[str]
    started: float
    finished: float


def build_install_journal(revision: str | None, requested: Iterable[str],
                          outcomes: InstallOutcomes, completed: bool) -> InstallJournal:
    """The journal written into install.json. `outcomes` is run_install's [(step, status, words)]."""
    steps = [dict({"id": s["id"], "feature": s.get("feature"), "status": st},
                  **({"blocked_by": list(s.get("blocked_by", ()))} if st == "blocked" else {}))
             for s, st, w in outcomes if s["kind"] != "note" or st in ("failed", "blocked")]
    return {"revision": revision, "requested": list(requested), "steps": steps, "completed": bool(completed)}


def unfinished_steps(meta: object) -> list[str]:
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


def build_install_result(phase: str, changed: Iterable[str], failed: Collection[str], left: Collection[str],
                         restart: bool, features: Iterable[str], started: float, finished: float) -> InstallResult:
    """The versioned record of how a privileged install/update/uninstall run ended (#266). outcome is 'ok'
    (everything asked for went in), 'partial' (nothing failed, but something could not be installed here) or
    'failed' (something failed)."""
    outcome = "failed" if failed else ("partial" if left else "ok")
    return {"version": INSTALL_RESULT_VERSION, "phase": phase, "outcome": outcome,
            "changed": list(changed), "failed": list(failed), "left": list(left),
            "restart": bool(restart), "features": list(features),
            "started": started, "finished": finished}


def write_install_result(record: InstallResult, path: str | Path | None = None) -> bool:
    """Write the result record atomically. Never fatal: a record that cannot be written just means the app
    falls back to reading the terminal output, as it did before."""
    try:
        _atomic_write(path or INSTALL_RESULT_PATH, json.dumps(record, indent=2), 0o644, strict_sync=True)
        return True
    except OSError:
        return False


def load_install_result(path: str | Path | None = None) -> dict[str, Any] | None:
    """The last install result record, or None when there is none or it is not a record this version knows."""
    try:
        limit = 1024 * 1024
        fd = os.open(path or INSTALL_RESULT_PATH, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                return None
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            return None
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != INSTALL_RESULT_VERSION:
        return None
    return data


def _move_made(repo: str | Path, commit: str) -> bool:
    """False when the checkout has not reached `commit`, so an install from it does not finish the update to it."""
    return _run_text(["git", "-c", "safe.directory=*", "merge-base", "--is-ancestor", commit, "HEAD"],
                     cwd=repo, timeout=60)[0] != 1


def _finalize_install_meta(ctx: dict[str, Any], outcomes: InstallOutcomes,
                           completed: bool) -> dict[str, Any]:
    """Checkpoint the full install journal, recording installed_by only on completion."""
    meta = dict(ctx.get("meta") or (ctx.get("source") or (None, None, {}))[2] or load_install_meta() or {})
    if ctx.get("features") is not None:
        meta["features"] = list(ctx["features"])
    meta["journal"] = build_install_journal(ctx.get("stamp"), ctx.get("requested") or [], outcomes, completed)
    if completed and ctx.get("stamp"):
        if meta.get("installed_by") != ctx["stamp"]:
            meta.pop("release", None)
        meta["installed_by"] = ctx["stamp"]
        repo = _checkout_directory(meta.get("repo_path"))
        mark = read_update_mark(repo)
        if mark and mark["id"] != meta.get("finished_update") and _move_made(repo, mark["commit"]):
            meta["finished_update"] = mark["id"]
            meta["release"] = mark["release"]
    _write_system_file(INSTALL_META_PATH, install_record_text(meta))
    return meta


def _stage_ready(staged: str | None, say: InstallerSay) -> bool:
    if staged and (not is_trusted_dir(staged) or not _checkout_file(Path(staged) / "aiov2_ctl.py", staged=True)):
        say("The staged copy is missing, untrusted or lacks a regular controller file. Nothing was installed.")
        return False
    return True


def _mend_packages_locked(opts: Mapping[str, Any], interactive: bool, ask: Callable[[str], str], say: InstallerSay) -> bool:
    """The package half of a repair, with nobody else installing at the same time."""
    if opts["dry_run"]:
        return mend_packages(False, False, True, ask, say)
    try:
        lock = acquire_privileged_lock()
    except AlreadyRunning as exc:
        say(str(exc))
        return False
    try:
        return mend_packages(opts["yes"], interactive, False, ask, say)
    finally:
        release_lock(lock)


def is_whole_install(opts: Mapping[str, Any], first: bool, new_machine: bool) -> bool:
    """True when this run settles everything wanted here, so it is recorded as finished. Naming features with --only
    adds to what is there, except on a new machine: there the names are all of it. The step inside an update that only
    copies the program is never the whole of it."""
    if opts["only"] is not None and not opts["whole"]:
        return new_machine and not os.environ.get(PRIV_LOCK_ENV)
    return first or not opts.get("pick")


def install_command(args: Sequence[str], facts: dict[str, Any] | None = None, state: dict[str, Any] | None = None,
                    execute: InstallExecutor = run_install, ask: Callable[[str], str] = input,
                    isatty: bool | None = None, euid: int | None = None, say: InstallerSay = print,
                    pick: Callable[[FeaturePicker, dict[str, Any], dict[str, Any]], list[str] | None] = pick_features,
                    known: list[str] | None = None) -> int:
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

    # Reject an unusable update before package checks can mask the source error.
    staged = opts.get("source") if execute is run_install else None
    if not _stage_ready(staged, say):
        return 1
    read_here = state is None
    if opts.get("repair") and read_here and execute is run_install and not _mend_packages_locked(opts, interactive, ask, say):
        return 1
    meta = (load_install_meta() or {}) if known is None else {"features": known}
    facts = hardware_facts() if facts is None else facts
    state = install_state(euid=euid) if state is None else state
    # Re-running either wrapper honours recorded choices and legacy feature markers.
    fresh_bootstrap = opts.get("bootstrap") and not recorded_features(meta, state) and not features_in_place(state)
    # The first time, with a person there and nothing chosen on the command line, they choose from the list.
    first = nothing_chosen_yet(meta)
    if (first and interactive and not opts["yes"] and not opts["dry_run"] and opts["only"] is None and not opts["all"]
            and not opts["without"] and not opts.get("repair")):
        opts["pick"] = True
        selected, _ = plain_selection(meta, state)
    elif (not fresh_bootstrap and opts["only"] is None and not opts["all"]
            and not opts["without"] and not opts.get("repair")):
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
        selected = pick(FeaturePicker(selected, state, facts), state, facts)
        if selected is None:
            say("Nothing was chosen and nothing was changed.")
            return 0
        if first and execute is run_install and not opts["dry_run"] and apply_changes(selected, recorded_features(meta, state))["remove"]:
            # Something the original put here was unticked. That is taken away first, then the rest goes in.
            return apply_command(["--keep", ",".join(selected), "--whole"])
    plan = install_plan(selected, facts, state)
    if read_here and execute is run_install and not opts["dry_run"]:
        try:
            lock = acquire_privileged_lock()
        except AlreadyRunning as exc:
            say(str(exc))
            return 1
        try:
            fetched = fetch_lists_for(plan, state, say)
        finally:
            release_lock(lock)
        if fetched:
            state = install_state(euid=euid)
            plan = install_plan(selected, facts, state)
    preview = None
    held: dict[str, str] = {}
    if execute is run_install:
        plan, preview, held = fitting_plan(plan, state, opts["only"] or selected)
    say(format_plan(plan, selected))
    if preview is not None:
        if opts["dry_run"]:
            for line in preview["notes"] + preview["errors"]:
                say(line)
            say("Approval token: --approve-plan=" + preview["token"])
    refused: list[str] = []
    downloads = big_downloads(plan, preview)
    if opts["dry_run"]:
        for item in downloads:
            say(big_download_question(item) + f" It asks for its own yes, or --allow-download {item['key']}.")
    else:
        refused = refused_downloads(downloads, opts.get("allow_download", ()), opts["yes"], interactive, ask, say)
    if any(feature_row(key)["required"] for key in refused):
        say("Everything else needs that, so nothing was changed.")
        return 1
    if refused:
        plan = without_downloads(plan, refused)
        if preview is not None:
            preview = plan_package_preview(plan, state)
    if preview is not None and not opts["dry_run"] and \
            not approve_preview(preview, opts.get("approve_plan"), interactive, ask, say):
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
    keep = set(recorded_features(meta, state)) | (set(selected) - set(refused) - set(held))
    # Even --all can omit a recorded hidden feature. A partial selection must never
    # replace the full recovery journal or advance its completion fingerprint.
    full_install = is_whole_install(opts, first, first and not features_in_place(state)) and keep.issubset(selected)
    ctx = {"user": state.get("user"), "home": state.get("home"), "source": None, "added": set(),
           "features": [k for k in feature_keys() if k in keep],
           "requested": list(selected), "full_install": full_install}
    # The operator may have spent some time reviewing the package preview.
    if not _stage_ready(staged, say):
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
            if not _stage_ready(staged, say):
                return 1
            # A competing install may have changed the selection or checkpoint while
            # we were reviewing the plan. Package resolution alone cannot detect that.
            if known is None and (load_install_meta() or {}) != meta:
                say("The install record changed during review. Review a fresh plan before continuing.")
                return 1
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
            ctx["stamp"] = file_stamp(CONTROLLER_PATH)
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
        # The supervisor first copies core, then runs the full installer. If that second process
        # stops early, the first must not leave an apparent success for the whole update.
        # Standalone targeted installs still need their own result for Settings.
        if execute is run_install and (full_install or not os.environ.get(PRIV_LOCK_ENV)):
            restart = any(st == "done" and (s["id"] == "core.copy" or s.get("feature") in ("app", "console"))
                          for s, st, _ in outcomes)
            # On a staged update the first process already replaced core. The app imports
            # its Python modules from the updated checkout even if every launcher is unchanged.
            if staged and full_install and "app" in selected:
                restart = True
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
            record = build_install_result(phase, changed, failed, left, restart,
                                          ctx["features"], started, time.time())
            if not write_install_result(record):
                say("Could not confirm saving the install result. Check the installed features.")
        journal = meta.get("journal")
        if failed:
            say(f"\nInstall finished, but not everything went in: {', '.join(failed)}. Run it again once that is sorted.")
        elif not full_install and isinstance(journal, dict) and journal.get("completed") is False:
            say("\nSelected steps finished. The earlier installation is still incomplete. "
                "Review pending work with aiov2_ctl --repair --dry-run.")
        else:
            say("\nInstall complete.")
        say("Open a new shell for bash completion to activate.")
        if opts["show_mesh_status"]:
            print_mesh_on_boot_status_hint("Meshtastic boot config status:")
            if notice := meshtastic_repo_notice():
                say(notice)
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
    "together-on": "the Together tab's switch",
    "local-ai": "the Local AI model or its engine",
    "wifi-active-on": "the Wi-Fi+ tab's switch",
    "wiki-pictures": "the wiki's pictures",
    "sdr-recovery": "the readsb recovery",
    **{f"{key}-{tool}": (f"the {tool} library" if tool in DECODER_LIBRARIES else f"the {tool} executable")
       for key, tools in DECODER_TOOLS.items() for tool in tools},
    "wxsat-satdump-data": "the Meteor-M pipeline from satdump-data",
    "sudoers-listening": "the rules for listening without a password",
    "udev": "the Flipper rule",
    "gps-speed": "the gpsd speed setting",
    "autostart": "the tray's login entry",
}


def feature_missing(key: str, state: Mapping[str, Any]) -> list[str]:
    """What a feature should have and does not, in words. Empty when it looks complete."""
    f = feature_row(key)
    optional = packages_not_needed(key, state)
    absent = state.get("unavailable", ())
    gone = [f"the package {p}" + (" (not in this system's package sources)" if p in absent else "")
            for p in f["apt"] if p not in optional and p not in state.get("installed", ())]
    if key in DECODER_TOOLS and gone:
        return gone  # executable checks are only made once the package is installed
    gone += [f"the {tool} executable" for tool in state.get("missing_radio_tools", {}).get(key, ())]
    gone += [MARKER_WORDS[m] for m in FEATURE_MARKERS.get(key, ()) if m not in state.get("present", ())]
    return gone


def features_in_place(state: Mapping[str, Any]) -> list[str]:
    """The features that look installed, for a machine set up before installs were recorded. A package on its
    own proves nothing (git and iw are on most machines), so a feature counts only by something this tool wrote
    for it. The app and the console count by their own shortcut, since they share their files. The features that
    are only a package (GPS, mesh, aircraft) count when the package is here and this tool is too."""
    present = state.get("present", ())
    found = []
    for key in feature_keys():
        own = [m for m in FEATURE_MARKERS.get(key, ()) if m != "app-files"]
        # An independently installed decoder is not consent to manage it or add SDR recovery.
        if key not in DECODER_TOOLS and own and any(m in present for m in own):
            found.append(key)
    if found:
        for key in feature_keys():
            f = feature_row(key)
            # Kali comes with many security tools, and an operator may have the radio programs already.
            # Having them is not a wish for this tool to manage them.
            if key in CHOSEN_TOOLS:
                continue
            wanted = [p for p in f["apt"] if p not in OPTIONAL_PACKAGES.get(key, ())]
            if key not in FEATURE_MARKERS and wanted and all(p in state.get("installed", ()) for p in wanted):
                found.append(key)
    return [k for k in feature_keys() if k in found]


def recorded_features(meta: Mapping[str, Any] | None, state: Mapping[str, Any]) -> list[str]:
    """What has been installed: the list the installer keeps, or what is in place when there is no list yet."""
    listed = (meta or {}).get("features")
    if isinstance(listed, list):
        return [k for k in feature_keys() if k in listed]
    # A feature told by its package alone counts only with what it needs: readsb is not a wish for the SDR programs.
    found = features_in_place(state)
    return [k for k in found if k in FEATURE_MARKERS or set(resolve_features([k])) <= set(found)]


def nothing_chosen_yet(meta: Mapping[str, Any] | None) -> bool:
    """True on a new machine and on one the original set up: nobody has chosen features here before."""
    return not isinstance((meta or {}).get("features"), list)


def plain_selection(meta: Mapping[str, Any] | None, state: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """What `--install` with no choice installs, and which usual features that leaves alone.

    With a record of what is installed it keeps to that, so an update never brings back something that was
    removed. A machine set up by a version from before installs were recorded keeps to what it has too: more is
    the person's own choice. A new machine gets the usual set."""
    listed = (meta or {}).get("features")
    here = [k for k in feature_keys() if k in listed] if isinstance(listed, list) and listed else recorded_features({}, state)
    chosen = set(resolve_features(here or default_features()))
    left = [k for k in default_features() if k not in chosen]
    return [k for k in feature_keys() if k in chosen], left


def file_stamp(path: str | Path) -> str | None:
    """A fingerprint of a program file, or None when it cannot be read."""
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def update_state(meta: object, installed_stamp: str | None, source_stamp: str | None = None) -> UpdateState:
    """What is left of an update: '' (nothing), 'program' or 'installer'.

    'program': the checkout holds a different aiov2_ctl from the installed one. The new code was pulled, by
    `git pull` in the checkout or by anything else that is not --update, and never put in place. Everything
    that follows the copy has not happened either: the new installer has not run, and what it keeps up to date
    (the wiki's pictures, for one) is stale.
    'installer': the installed program still needs a complete install. Its installer may have stopped
    part way through, or an older updater may have copied it without running the new install steps.

    No record or no installed program means nothing is installed, not that an update is half done."""
    if not isinstance(meta, dict) or not installed_stamp:
        return ""
    if source_stamp and source_stamp != installed_stamp:
        return "program"
    journal = meta.get("journal")
    if isinstance(journal, dict) and journal.get("completed") is False:
        return "installer"
    return "installer" if meta.get("installed_by") != installed_stamp else ""


def update_unfinished(meta: object, installed_stamp: str | None, source_stamp: str | None = None) -> bool:
    """True when an update has something left to do (see update_state)."""
    return bool(update_state(meta, installed_stamp, source_stamp))


def source_stamp(meta: dict[str, Any] | None) -> str | None:
    """The fingerprint of aiov2_ctl in the checkout this was installed from, or None when there is none."""
    try:
        return file_stamp(_update_checkout_path(meta["repo_path"]) / "aiov2_ctl.py")
    except (KeyError, TypeError):
        return None


# The updater leaves this note in the checkout's .git folder before it moves anything, and takes it away at the end. An
# install that finishes writes the note's id in its record, so finishing by hand counts too. No clock is compared:
# a uConsole that has been off can wake up in the past.
UPDATE_MARK = "aiov2_ctl-update.json"


def read_update_mark(repo: str | Path | None) -> dict[str, str]:
    """The note of an update that began in this checkout, or {}."""
    if not repo:
        return {}
    try:
        fd = os.open(Path(repo) / ".git" / UPDATE_MARK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(4097) if stat.S_ISREG(os.fstat(fd).st_mode) else b""
        mark = json.loads(raw.decode("utf-8")) if len(raw) <= 4096 else {}
    except (OSError, ValueError):
        return {}
    if not isinstance(mark, dict) or not all(isinstance(mark.get(k), str) for k in ("id", "commit", "release")):
        return {}
    good = (re.fullmatch(r"[0-9a-f]{32}", mark["id"]) and _COMMIT_RE.fullmatch(mark["commit"])
            and re.fullmatch(r"(v[0-9A-Za-z.+-]{1,60})?", mark["release"]))
    return {k: mark[k] for k in ("id", "commit", "release")} if good else {}


def write_update_mark(repo: str | Path, commit: str, release: str = "") -> None:
    """Note that this checkout is about to move to `commit`. An update still goes ahead where it cannot be written."""
    try:
        _atomic_write(Path(repo) / ".git" / UPDATE_MARK,
                      json.dumps({"id": os.urandom(16).hex(), "commit": commit, "release": release}))
    except OSError:
        pass


def clear_update_mark(repo: str | Path) -> None:
    try:
        os.unlink(Path(repo) / ".git" / UPDATE_MARK)
    except OSError:
        pass


def pending_update() -> UpdateState:
    """'' , 'program' or 'installer' for this computer, now. An update that began and never recorded its end counts as
    'program', even where the two releases have the same aiov2_ctl."""
    meta = load_install_meta()
    state = update_state(meta, file_stamp(INSTALLED_PATH), source_stamp(meta))
    if state or not isinstance(meta, dict):
        return state
    mark = read_update_mark(_checkout_directory(meta.get("repo_path")))
    return "program" if mark and mark["id"] != meta.get("finished_update") else ""


def update_is_unfinished() -> bool:
    return bool(pending_update())


UNFINISHED_NOTICE = ("aiov2_ctl was updated, but the new version's installer has not finished, so some of it is "
                     "not set up.\nFinish the update with: sudo aiov2_ctl --install")
PENDING_NOTICE = ("An update was started or pulled, but not all of it was put in place."
                  "\nPut it in place with: aiov2_ctl --update")
# Commands a person runs to look at things, where the notice is worth a line.
NOTICE_ARGS = (None, "--status", "--help", "-h", "--doctor", "--features", "--check-update", "--channel")


def unfinished_notice_for(arg: str | None, rest: Collection[str], isatty: bool,
                          unfinished: Callable[[], UpdateState | bool]) -> str:
    """The notice, or '' when this command should stay quiet: not a terminal, a command a program reads, or
    nothing to say."""
    if not isatty or arg not in NOTICE_ARGS or "--json" in rest:
        return ""
    state = unfinished()
    if state == "program":
        return PENDING_NOTICE
    return UNFINISHED_NOTICE if state else ""


def update_install_steps(python3: str, installed: str, source: str | None = None) -> list[list[str]]:
    """The two installs an update is made of. The first is the installed (old) program copying the new one into
    place; the second is the new program running its own installer, which keeps to the features already
    installed. Both run the root-owned installed copy, never the checkout. With `source` both install only from
    that root-owned staged tree, never from the live checkout."""
    staged = ["--source", source] if source else []
    return [[python3, installed, "--install", "--only", "core", "--yes", *staged],
            [python3, installed, "--install", "--yes", "--show-mesh-status", *staged]]


def update_commands(python3: str, installed: str, two_steps: bool, lead: Sequence[str] = ("sudo",),
                    commit: str | None = None) -> list[list[str]]:
    """What an update runs as root once the new code is pulled: one command, so root is asked for once. With
    two_steps it is --update-install, which runs both installs; without, it is the new program's installer
    alone (finishing an update an older updater left half done). `commit` pins the reviewed revision so the
    root half installs only from a tree exported from it."""
    pin = ["--commit", commit] if commit else []
    if two_steps:
        return [[*lead, python3, installed, "--update-install", *pin]]
    return [[*lead, *update_install_steps(python3, installed)[1]]]


def root_lead(isatty: bool, sudo_without_password: Callable[[], bool],
              pkexec_path: str | None) -> list[str] | None:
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


InstallerLock = tuple[Literal["held"], int] | tuple[Literal["inherited"], None]


class AlreadyRunning(Exception):
    """Raised when a privileged or checkout lock is held by another aiov2_ctl process."""


def privileged_lock_path() -> str:
    """The shared privileged lock, in a root-owned runtime folder so every user and root queue on the same
    file. Falls back to a temp file only when there is no runtime folder (a dev box)."""
    for base in (Path("/run"), Path("/var/run")):
        try:
            if base.is_dir():
                folder = base / "aiov2_ctl"
                folder.mkdir(mode=0o755, parents=True, exist_ok=True)
                return str(folder / "privileged.lock")
        except OSError:
            pass
    return str(Path(tempfile.gettempdir()) / f"aiov2_ctl-privileged-{os.getuid()}.lock")


def _update_checkout_path(repo: str | Path) -> Path:
    """Keep the same lock name even for missing checkouts and symlink loops."""
    try:
        return Path(repo).resolve(strict=False)
    except (OSError, RuntimeError):
        # Older pathlib raises on loops even in non-strict mode.
        return Path(os.path.realpath(repo))


def checkout_lock_path(repo: str | Path) -> str:
    """A per-checkout lock, taken while an update changes that git checkout."""
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", str(_update_checkout_path(repo))).strip("_") or "checkout"
    return str(Path(_lock_dir()) / f"aiov2_ctl-checkout-{name}.lock")


def _take_flock(path: str | Path, wait: float, busy_message: str) -> int:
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


def acquire_privileged_lock(wait: float = 0.0, environ: Mapping[str, str] | None = None,
                            path: str | Path | None = None) -> InstallerLock:
    """Take the one privileged lock, or raise AlreadyRunning. A supervisor that already holds it marks the
    environment it passes down (PRIV_LOCK_ENV), so a nested install returns a token that owns nothing and
    shares the lock rather than deadlocking behind its own parent. Returns an opaque token for release."""
    env = os.environ if environ is None else environ
    if env.get(PRIV_LOCK_ENV):
        return ("inherited", None)
    return ("held", _take_flock(path or privileged_lock_path(), wait, _LOCK_BUSY_HINT))


def acquire_checkout_lock(repo: str | Path, wait: float = 0.0,
                          path: str | Path | None = None) -> tuple[Literal["held"], int]:
    """Take the lock for one checkout, or raise AlreadyRunning. Returns a token for release."""
    busy = ("Another aiov2_ctl update is already working on this checkout. Wait for it to finish, or see what "
            "is happening with: aiov2_ctl --status")
    return ("held", _take_flock(path or checkout_lock_path(repo), wait, busy))


def release_lock(token: InstallerLock | None) -> None:
    """Drop a lock taken by acquire_privileged_lock or acquire_checkout_lock. An inherited token owns nothing."""
    if token and token[0] == "held" and token[1] is not None:
        try:
            os.close(token[1])      # closing the descriptor drops the flock
        except OSError:
            pass


def mark_privileged_lock_held(held: bool = True,
                              environ: MutableMapping[str, str] | None = None) -> str | None:
    """Tell the nested installs a supervisor spawns that the privileged lock is already held, so they share it
    instead of queueing behind the supervisor that is waiting on them. Returns the previous value to restore."""
    env = os.environ if environ is None else environ
    previous = env.get(PRIV_LOCK_ENV)
    if held:
        env[PRIV_LOCK_ENV] = "1"
    else:
        env.pop(PRIV_LOCK_ENV, None)
    return previous


def restore_privileged_lock_mark(previous: str | None,
                                 environ: MutableMapping[str, str] | None = None) -> None:
    """Put PRIV_LOCK_ENV back to what it was before a supervisor marked it held."""
    env = os.environ if environ is None else environ
    if previous is None:
        env.pop(PRIV_LOCK_ENV, None)
    else:
        env[PRIV_LOCK_ENV] = previous


def _arg_value(args: Iterable[str] | None, flag: str) -> str:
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


def resolve_verified_commit(repo: str | Path, ref: str, require_signed: bool,
                            run: InstallerRun = _run_text) -> tuple[str, str]:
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


def git_committed_blob(repo: str | Path, sha: str, path: str, run: InstallerRun = _run_text) -> str:
    """The object id git records for `path` in commit `sha`, or '' when it is not in that commit. Read only, and
    staging runs it as root inside the user's checkout, so safe.directory keeps git from refusing the owner."""
    rc, out, _ = run(["git", "-c", "safe.directory=*", "rev-parse", "--verify", "--quiet", f"{sha}:{path}"],
                     cwd=repo, timeout=30)
    return (out or "").strip() if rc == 0 else ""


def git_blob_id(path: str | Path) -> str:
    """git's own blob object id for a file (sha1 of 'blob <len>\\0' then the bytes), or '' when unreadable.
    Lets us check a staged file against what a commit records without trusting the staging folder to be a
    checkout."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return ""
    h = hashlib.sha1()
    h.update(b"blob %d\0" % len(data))
    h.update(data)
    return h.hexdigest()


def stage_commit(repo: str, sha: str, dest: str, archive: Callable[[str, str, str], int] | None = None,
                 extract: Callable[[str, str], int] | None = None, run: InstallerRun = _run_text) -> str:
    """Lay the tree of commit `sha` out in `dest` (an existing, root-owned folder) using `git archive`, so
    nothing from the live worktree (staged or unstaged edits, untracked files) can get in. Then check the
    controller in `dest` is byte-for-byte the blob the commit records. Returns '' on success or a reason to
    abort on, so the caller stops before anything is installed."""
    archive = archive or _git_archive
    extract = extract or _untar
    staging = Path(dest)
    archive_path = staging / ".aiov2_ctl-stage.tar"
    tar_path = str(archive_path)
    try:
        if archive(repo, sha, tar_path) != 0:
            return f"Could not export commit {sha[:12]} from the checkout."
        if extract(tar_path, dest) != 0:
            return "Could not lay out the staged copy of the update."
    except OSError as exc:
        return f"Could not stage the update: {exc}"
    finally:
        try:
            archive_path.unlink()
        except OSError:
            pass
    want = git_committed_blob(repo, sha, "aiov2_ctl.py", run)
    got = git_blob_id(staging / "aiov2_ctl.py")
    if not want or want != got:
        return "The staged controller does not match the reviewed commit, so nothing was installed."
    return ""


def _git_archive(repo: str, sha: str, tar_path: str) -> int:
    with Path(tar_path).open("wb") as fh:
        return call_command(["git", "-c", "safe.directory=*", "archive", "--format=tar", sha], cwd=repo,
                               stdout=fh, stderr=subprocess.DEVNULL)


def _untar(tar_path: str, dest: str) -> int:
    return call_command(["tar", "-xf", tar_path, "-C", dest], stderr=subprocess.DEVNULL)


def staging_base() -> str | None:
    """A root-owned folder to stage an update inside, or None. It must not be world-writable (so /tmp will not
    do), because the staged tree it holds is what a privileged install reads."""
    for base in (Path("/run"), Path("/var/run")):
        try:
            if base.is_dir():
                folder = base / "aiov2_ctl"
                folder.mkdir(mode=0o755, exist_ok=True)
                return str(folder)
        except OSError:
            continue
    return None


def is_trusted_dir(path: str | Path) -> bool:
    """True when a directory and its parent can only be changed by root. The staged tree root installs from
    must pass this, so a user cannot point a privileged install at a tree they can still edit."""
    try:
        if not path:  # Path("") would select the working directory.
            return False
        st = Path(path).stat()
        parent = _update_checkout_path(path).parent.stat()
    except OSError:
        return False
    unsafe = stat.S_IWGRP | stat.S_IWOTH
    return (stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & unsafe
            and parent.st_uid == 0 and not parent.st_mode & unsafe)


def _checkout_directory(value: object) -> str | None:
    """Only resolve absolute saved paths. An empty value would select the current working directory."""
    if not isinstance(value, (str, Path)) or not Path(value).is_absolute():
        return None
    try:
        directory = Path(value).resolve(strict=True)
        return str(directory) if directory.is_dir() else None
    except (OSError, RuntimeError, ValueError):
        return None


def update_install_command(run: Callable[[list[str]], int] = install_call, say: InstallerSay = print,
                           euid: int | None = None, trusted: bool | None = None, args: Sequence[str] = (),
                           repo: str | None = None, stage: Callable[[str, str, str], str] = stage_commit) -> int:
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
            meta = load_install_meta() if repo is None else {"repo_path": repo}
            checkout = _checkout_directory(meta.get("repo_path")) if isinstance(meta, dict) else None
            if not checkout:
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

        python3 = "/usr/bin/python3"  # Ignore virtual environments on PATH.
        steps = update_install_steps(python3, INSTALLED_PATH, source)
        for i, cmd in enumerate(steps, 1):
            say(f"\nStep {i} of {len(steps)}: "
                + ("putting the new program in place" if i == 1 else "running the new version's installer") + "\n")
            sys.stdout.flush()
            if run(cmd) != 0:
                say("\nThe update stopped here. Finish it with: aiov2_ctl --finish-update")
                return 1
        return 0
    finally:
        restore_privileged_lock_mark(previous_mark)
        release_lock(lock)
        if staged_dir:
            shutil.rmtree(staged_dir, ignore_errors=True)


def finish_update(two_steps: bool, run: Callable[[list[str]], int] = install_call, trusted: bool | None = None,
                  say: InstallerSay = print, lead: Sequence[str] | None = None, commit: str | None = None,
                  choose: bool = False) -> int:
    """Run the root half of an update. Returns an exit code. `commit` pins the reviewed revision so the root
    half installs only from a tree exported from it. `choose` lets the person at the terminal pick the features."""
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
    python3 = "/usr/bin/python3"  # Ignore virtual environments on PATH.
    sys.stdout.flush()
    for cmd in update_commands(python3, INSTALLED_PATH, two_steps, lead, commit):
        if choose and not two_steps:
            cmd = [word for word in cmd if word != "--yes"]
        if run(cmd) != 0:
            say("\nThe update stopped here. Finish it with: aiov2_ctl --finish-update")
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


def channel_of(branch: str | None) -> str | None:
    """'stable' or 'beta' for a branch, or None for a branch that is not a channel (someone's own work)."""
    for name, b in CHANNELS:
        if b == branch:
            return name
    return None


def channel_branch(name: str) -> str | None:
    return dict(CHANNELS).get(name)


def update_branch(meta: Mapping[str, Any] | None, checkout_branch: str | None) -> str:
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


def signed_updates_required() -> bool:
    """A user preference can tighten but never disable the system policy."""
    return bool(load_system_config().get("require_signed_updates") or load_config().get("require_signed_updates"))


def fetch_update_target(repo: str | Path, branch: str, timeout: float = 30, run: InstallerRun = _run_text) -> str:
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


def _release_tag(repo: str | Path, branch: str, commit: str) -> str:
    """The release tag that made `commit` the update target, or '' when the target is only the branch tip."""
    pattern = _RELEASE_PATTERNS.get(branch)
    if not pattern:
        return ""
    rc, out, _ = _run_text(["git", "for-each-ref", f"--points-at={commit}", "--format=%(refname)",
                            RELEASE_REFS + "/"], cwd=repo, timeout=5)
    if rc:
        raise OSError("git could not read the release tags")
    names = (ref.removeprefix(RELEASE_REFS + "/") for ref in out.splitlines())
    found = [(tuple(map(int, match.groups())), name) for name in names if (match := pattern.fullmatch(name))]
    return max(found)[1] if found else ""


_ANY_RELEASE = re.compile(r"v[0-9]+(\.[0-9]+)+(-[0-9A-Za-z.]+)?")


def _releases(repo: str | Path, *where: str) -> list[str]:
    """The names of the releases this checkout knows, newest first, from the tags already fetched. `where` narrows it
    the way git for-each-ref does. [] when git cannot say."""
    try:
        out = _git_bytes(repo, "for-each-ref", "--sort=-creatordate", "--format=%(refname)", *where,
                         RELEASE_REFS + "/", "refs/tags/v*", timeout=2)
    except OSError:
        return []
    names = [ref.rsplit("/", 1)[-1] for ref in out.decode("utf-8", "replace").splitlines()]
    return list(dict.fromkeys(name for name in names if _ANY_RELEASE.fullmatch(name)))


def release_name(repo: str | Path, branch: str | None, commit: str) -> str:
    """The release `commit` was published as, this channel's name for it first, or ''."""
    names = _releases(repo, f"--points-at={commit}")
    pattern = _RELEASE_PATTERNS.get(branch or "")
    return next((n for n in names if pattern and pattern.fullmatch(n)), names[0] if names else "")


def running_release() -> str:
    """The release this program came from: its name, or how far past one it is, or '' when that is not known. Reads
    the recorded checkout, and only believes it when it holds this very program. Never uses the network."""
    meta = load_install_meta()
    if not isinstance(meta, dict):
        return ""
    stamp, repo = file_stamp(CONTROLLER_PATH), _checkout_directory(meta.get("repo_path"))
    if repo and stamp and file_stamp(Path(repo) / "aiov2_ctl.py") == stamp:
        name = release_name(repo, get_git_branch(repo), "HEAD")
        if name:
            return name
        for name in _releases(repo, "--merged=HEAD")[:1]:
            for ref in (f"{RELEASE_REFS}/{name}", f"refs/tags/{name}"):
                try:
                    count = int(_git_bytes(repo, "rev-list", "--count", f"{ref}..HEAD", timeout=2))
                except (OSError, ValueError):
                    continue
                return f"{count} change{'s' if count != 1 else ''} after {name}"
    release = meta.get("release")
    known = stamp and meta.get("installed_by") == stamp and isinstance(release, str) and _ANY_RELEASE.fullmatch(release)
    return release if known else ""


def _refuse_release(tag: str, commit: str, reason: str) -> bool:
    save_release_check("refused", tag, commit, reason)
    print(f"\nRefused: {tag or commit[:12]} was not installed. {reason}\n"
          "Nothing was changed: the installed version carries on.")
    return False


def release_matches(repo: str | Path, branch: str, commit: str) -> bool:
    """Compare the reviewed commit with the release's own checksums, before the checkout moves. The result is
    kept for --update-status. A release with no checksums goes on with a note."""
    try:
        tag = _release_tag(repo, branch, commit)
    except OSError as exc:
        return _refuse_release("", commit, f"It could not be checked ({exc}).")
    outcome, reason = check_release(repo, tag, commit, web_url_from_origin(origin_url(repo)))
    if outcome == "refused":
        return _refuse_release(tag, commit, reason)
    save_release_check(outcome, tag, commit, reason)
    print(f"\nRelease check: {reason}")
    return True


def release_starts(repo: str | Path, branch: str, commit: str) -> bool:
    """Try the new aiov2_ctl, as this user, before the checkout moves. Called only once the update is agreed to,
    since it runs the new code."""
    print("\nChecking that the new version starts…")
    reason = new_version_problem(repo, commit)
    if not reason:
        return True
    try:
        tag = _release_tag(repo, branch, commit)
    except OSError:
        tag = ""
    return _refuse_release(tag, commit, reason)


def remote_heads(text: str | None) -> set[str]:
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


class CommitRecord(TypedDict):
    sha: str
    parents: list[str]
    date: str
    subject: str
    body: str


def changelog_records(text: str | None) -> list[CommitRecord]:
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


def change_title(record: CommitRecord) -> str:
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


def change_titles(records: Iterable[CommitRecord], limit: int = 5) -> list[str]:
    """Up to `limit` readable titles for the waiting changes, newest first, then 'and N more' when there are
    more. Merge boilerplate is left out, so when titles cannot be had this is shorter than the change count."""
    titles = [t for t in (change_title(r) for r in records) if t]
    shown = titles[:limit]
    if len(titles) > limit:
        shown.append(f"and {len(titles) - limit} more")
    return shown


def changelog_lines(records: Iterable[CommitRecord]) -> list[str]:
    """The waiting changes as '<short sha> <title>' lines for the channel report, merge boilerplate left out."""
    return [f"{r['sha'][:9]} {t}" for r in records if (t := change_title(r))]


def pretty_date(iso: str | None) -> str:
    """A git ISO date as a plain '28 Nov 2026', or '' when it cannot be read."""
    import datetime as _dt
    try:
        d = _dt.datetime.fromisoformat((iso or "").strip())
    except (ValueError, TypeError):
        return ""
    return f"{d.day} {d.strftime('%b %Y')}"


MANY_CHANGES = 50           # past this a count says nothing, so the line only says that an update is ready


def update_summary_line(count: int, latest: str = "", release: str = "") -> str:
    """One calm line: the release that is ready when its name is known, else how many changes are waiting, and the
    date of the newest."""
    if count <= 0:
        return "Up to date."
    if release or count > MANY_CHANGES:
        line = "An update is ready" + (f": {release}." if release else ".")
    else:
        line = f"{count} update{'s' if count != 1 else ''} waiting."
    if latest:
        line += f" Newest {latest}."
    return line


class ChannelEntry(TypedDict):
    name: str
    branch: str
    available: bool
    current: bool


class ChannelReport(TypedDict):
    target: str | None
    version: int
    channel: str | None
    branch: str | None
    channels: list[ChannelEntry]
    incoming: list[str] | None
    latest: str
    link: str | None
    root: str | None
    error: str


def channel_report(branch: str | None, heads: Collection[str] | None, incoming: Iterable[str] | None,
                   how: str | None, error: str = "", latest: str = "", link: str | None = None,
                   target: str | None = None) -> ChannelReport:
    """The channels as data, for the ops app. `heads` is the branches the repository has, or None when it could
    not be reached; `incoming` is the waiting changes, one line each, or None when not known."""
    return {
        "version": 1,
        "channel": channel_of(branch),
        "target": target,
        "branch": branch,
        "channels": [{"name": name, "branch": b, "available": heads is not None and b in heads,
                      "current": b == branch} for name, b in CHANNELS],
        "incoming": None if incoming is None else list(incoming),
        "latest": latest or "",
        "link": link,
        "root": how,
        "error": error,
    }


def format_channel(report: ChannelReport) -> str:
    name = report["channel"]
    lines = [f"Channel: {name} (branch {report['branch']})" if name
             else f"Channel: none. This checkout is on its own branch, {report['branch']}."]
    if report["error"]:
        lines.append(report["error"])
    elif report["incoming"] is not None:
        n = len(report["incoming"])
        ready = "An update is ready. " if n > MANY_CHANGES else f"{n} change{'s' if n != 1 else ''} waiting. "
        lines.append("Up to date." if n == 0 else ready + "Install with: aiov2_ctl --update")
    for ch in report["channels"]:
        if ch["current"]:
            continue
        if ch["available"]:
            lines.append(f"Switch to {ch['name']} with: aiov2_ctl --channel {ch['name']}")
        elif not report["error"]:
            lines.append(f"This repository has no {ch['name']} channel.")
    return "\n".join(lines)


def switch_problem(name: str, current: str, heads: Collection[str] | None, dirty: bool) -> str:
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


def switch_summary(name: str, incoming: Sequence[str], leaving: int) -> str:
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


def _update_source() -> tuple[str, str] | tuple[None, None]:
    """(repo, branch) to update from, or (None, None) after saying why not."""
    meta = load_install_meta()
    if not isinstance(meta, dict) or "repo_path" not in meta:
        print("No install metadata found.")
        print("Reinstall from the original git checkout.")
        return None, None
    repo = _checkout_directory(meta["repo_path"])
    if not repo:
        print("Source repo not found or invalid.")
        print("Reinstall required.")
        return None, None
    return repo, update_branch(meta, get_git_branch(repo))


def origin_url(repo: str | Path) -> str | None:
    """The address of the remote called origin in a checkout, or None."""
    try:
        return origin_from_config((Path(repo) / ".git" / "config").read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return None


def repo_changes_link(repo: str | Path, branch: str, run: InstallerRun = _run_text) -> str | None:
    """A link to view the incoming changes on the web, or None when origin is not a GitHub remote."""
    web = web_url_from_origin(origin_url(repo))
    if not web:
        return None
    rc, out, _ = run(["git", "rev-parse", "HEAD"], cwd=repo, timeout=20)
    base = out.strip() if rc == 0 else ""
    return compare_link(web, base, branch)


def _channel_review(repo: str | Path, branch: str,
                 run: InstallerRun = _run_text) -> tuple[set[str] | None, list[str] | None, str, str | None, str, str | None]:
    """(heads or None, incoming lines or None, newest date, web link, error, reviewed commit) from the repository. Fetches;
    changes no file. The incoming lines are the readable changes, newest first, merge boilerplate left out."""
    rc, out, _ = run(["git", "ls-remote", "--heads", "origin"], cwd=repo, timeout=30)
    if rc != 0:
        return None, None, "", None, "The repository could not be reached just now.", None
    heads = remote_heads(out)
    if branch not in heads:
        return heads, None, "", None, "", None
    try:
        target = fetch_update_target(repo, branch, timeout=120, run=run)
    except RuntimeError as exc:
        return heads, None, "", None, str(exc), None
    rc, out, _ = run([*CHANGELOG_LOG, f"HEAD..{target}"], cwd=repo, timeout=60)
    if rc != 0:
        return heads, None, "", None, "", None
    records = changelog_records(out)
    latest = pretty_date(records[0]["date"]) if records else ""
    return heads, changelog_lines(records), latest, repo_changes_link(repo, target, run), "", target


def channel_look(repo: str | Path, branch: str,
                 run: InstallerRun = _run_text) -> tuple[set[str] | None, list[str] | None, str, str | None, str]:
    """Return the channel summary without the installer pin."""
    return _channel_review(repo, branch, run)[:5]


def channel_command(args: Iterable[str] | None = ()) -> int:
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
        heads, incoming, latest, link, error, target = _channel_review(repo, branch)
        how = None
        if rest:
            how = elevation(_run_text(["sudo", "-n", "true"], timeout=10)[0] == 0, shutil.which("pkexec"))
        report = channel_report(branch, heads, incoming, how, error, latest=latest, link=link, target=target)
        print(json.dumps(report, indent=1) if rest else format_channel(report))
        return 0
    if len(rest) != 1 or rest[0].startswith("-"):
        print(CHANNEL_USAGE)
        return 2
    return switch_channel(rest[0], confirmed=yes)


def switch_channel(name: str, confirmed: bool = False) -> int:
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


def _switch_channel_locked(repo: str, current: str, name: str, confirmed: bool) -> int:
    rc, out, _ = _run_text(["git", "ls-remote", "--heads", "origin"], cwd=repo, timeout=30)
    heads = remote_heads(out) if rc == 0 else None
    mend_checkout(repo)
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
    if not release_matches(repo, target, commit):
        return 1

    if not confirmed:
        if not sys.stdin.isatty():
            print("\nNot interactive. Re-run with --yes to switch and install as root.")
            return 1
        resp = input("\nThis will run that version's code as root to install it. Continue? [y/N]: ")
        if resp.strip().lower() not in ("y", "yes"):
            print("Left on the channel it was on.")
            return 0
    if not release_starts(repo, target, commit):
        return 1

    def back(why: str) -> int:
        if not run_cmd(["git", "checkout", "--quiet", current], cwd=repo):
            print(f"\n{why} The checkout could not be put back on {current} either. Run: aiov2_ctl --update")
            return 1
        clear_update_mark(repo)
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
    write_update_mark(repo, commit, release_name(repo, target, commit))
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
        clear_update_mark(repo)
        print(f"\nNow on the {name} channel.")
    return code


# ---- the tray's offer to finish an update ---------------------------------------------------------------------
FINISH_ASKED_PATH = str(Path(os.path.expanduser("~/.config")) / "aiov2_ctl" / "finish_asked")
FINISH_PROMPT = ("aiov2_ctl was updated, and the new version has more to set up: the ops app, its console and "
                 "the installer's menu entries.\n\nFinish now opens the installer. It shows what it will do and "
                 "asks before it changes anything.")


def finish_prompt_due(unfinished: bool, stamp: str | None, asked: str | None) -> bool:
    """True when the tray should offer to finish the update: it is unfinished, and this version has not asked
    yet (Later is remembered, so the box does not come back at every login; the menu item stays)."""
    return bool(unfinished and stamp and (asked or "").strip() != stamp)


# ---- an update, for a script or an agent ---------------------------------------------------------------------
# --update-status says where an update stands in fixed keys, without the network and without changing anything.
# --finish-update finishes one that is part done without asking on a terminal. Both are for a run with nobody
# at the keyboard: a script over SSH, or an agent looking after the device.

UPDATE_STATUS_VERSION = 1
UPDATE_NEXT = {"program": "aiov2_ctl --update --yes", "installer": "aiov2_ctl --finish-update --yes"}
UPDATE_STATE_TEXT = {
    "current": "nothing is waiting; the installed version is fully set up.",
    "program": "an update was started or pulled, and has not all been put in place.",
    "installer": "the installed version's installer has not finished, so some of it is not set up.",
}
STALE_TITLES = {"tray": "the tray", "app": "the Ops app"}


def update_report(state: str, branch: str | None, channel: str | None, root: str | None, busy: bool,
                  installer_open: bool, last: object, stale: Iterable[str] = (),
                  release_check: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Where an update stands, as data. state is 'current', 'program' or 'installer' (see update_state); next is
    the one command that moves it on, or '' when there is nothing to do or it has to wait for another install."""
    keep = ("phase", "outcome", "failed", "left", "restart", "finished")
    name = state if state in UPDATE_NEXT else "current"
    return {"version": UPDATE_STATUS_VERSION, "state": name, "branch": branch, "channel": channel,
            "root": root, "busy": bool(busy), "installer_open": bool(installer_open),
            "stale": [s for s in stale if s in STALE_TITLES],
            "last": {k: last.get(k) for k in keep} if isinstance(last, dict) else None,
            "release_check": dict(release_check) if release_check else None,
            "next": "" if busy else UPDATE_NEXT.get(name, "")}


def privileged_lock_busy(path: str | Path | None = None) -> bool:
    """True while another aiov2_ctl holds the privileged lock. Looks only: the lock is let go at once."""
    try:
        fd = os.open(path or privileged_lock_path(), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def installer_window_open(run: Callable[..., tuple[int, str, str]] = _run_text) -> bool:
    """True while an installer window is open on this computer."""
    try:
        return run(["pgrep", "-f", f"{re.escape(INSTALLED_PATH)} --(carry-on|installer)"], timeout=5)[0] == 0
    except (OSError, subprocess.SubprocessError):
        return False


def stale_programs(newest: float | None, pids: Mapping[str, Iterable[int]],
                   started: Callable[[int], float | None]) -> list[str]:
    """Which of the tray and the Ops app were started before the code they run was last changed, so they are
    still the old version."""
    if not newest:
        return []
    out = []
    for name in STALE_TITLES:
        times = [t for t in (started(pid) for pid in pids.get(name, ())) if t]
        if times and min(times) < newest:
            out.append(name)
    return out


def _running_pids(pattern: str, run: Callable[..., tuple[int, str, str]] = _run_text) -> list[int]:
    try:
        rc, out, _ = run(["pgrep", "-f", pattern], timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    return [int(p) for p in out.split() if p.isdigit()] if rc == 0 else []


def _mtime(path: str | Path) -> float | None:
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


def gather_update_report() -> dict[str, Any]:
    meta = load_install_meta()
    repo = _checkout_directory(meta["repo_path"]) if isinstance(meta, dict) and "repo_path" in meta else None
    branch = update_branch(meta, get_git_branch(repo)) if repo else None
    try:
        sudo_free = _run_text(["sudo", "-n", "true"], timeout=10)[0] == 0
    except (OSError, subprocess.SubprocessError):
        sudo_free = False
    program = _mtime(INSTALLED_PATH)
    checkout = _mtime(Path(repo) / ".git" / "logs" / "HEAD") if repo else None
    pids = {"tray": _running_pids(f"{re.escape(INSTALLED_PATH)} --gui"),
            "app": _running_pids("python3 -m ops_gui( |$)")}
    stale = [name for name, newest in (("tray", program), ("app", max(program or 0, checkout or 0) or None))
             if stale_programs(newest, {name: pids[name]}, lambda pid: _mtime(f"/proc/{pid}"))]
    return update_report(pending_update(), branch, channel_of(branch) if branch else None,
                         elevation(sudo_free, shutil.which("pkexec")), privileged_lock_busy(),
                         installer_window_open(), load_install_result(), stale, load_release_check())


def update_status_lines(report: Mapping[str, Any]) -> list[str]:
    lines = ["Update: " + UPDATE_STATE_TEXT[report["state"]]]
    if report.get("branch"):
        channel = report.get("channel")
        lines.append(f"Follows: {channel + ' channel, ' if channel else ''}branch {report['branch']}")
    root = report.get("root")
    lines.append("Root: " + {"sudo": "sudo works here without a password.",
                             "pkexec": "the desktop's password box will ask."}.get(
                                 root, "there is no way to get root from here without a terminal."))
    if report.get("busy"):
        lines.append("Another install is running now. Wait for it, then look again.")
    if report.get("installer_open"):
        lines.append("An installer window is open on the screen.")
    last = report.get("last")
    if last:
        lines.append(f"Last run: {last.get('phase')}, {last.get('outcome')}.")
    if report.get("release_check"):
        lines.append(release_check_line(report["release_check"]))
    if report.get("stale"):
        names = " and ".join(STALE_TITLES[s] for s in report["stale"])
        lines.append(f"Still running the old version: {names}. Close and open again to use the new one.")
    if report.get("next"):
        lines.append("Next: " + report["next"])
    return lines


def update_status_command(args: Sequence[str] = ()) -> int:
    """aiov2_ctl --update-status [--json]. Reads only. Exit code 0 whatever the state: the state is the answer."""
    extra = [a for a in args if a != "--json"]
    if extra:
        print("Usage: aiov2_ctl --update-status [--json]")
        return 2
    report = gather_update_report()
    if "--json" in args:
        print(json.dumps(report, indent=1))
    else:
        print("\n".join(update_status_lines(report)))
    return 0


def finish_update_command(args: Sequence[str] = (), ask: Callable[[str], str] = input) -> int:
    """aiov2_ctl --finish-update [--yes]. Finishes an update that is part done, and does nothing when there is
    none. With --yes it never asks, so it can run with nobody at the keyboard."""
    extra = [a for a in args if a != "--yes"]
    if extra:
        print("Usage: aiov2_ctl --finish-update [--yes]")
        return 2
    yes = "--yes" in args
    if os.geteuid() == 0:
        print("Run this as yourself, not with sudo: it asks for root itself.")
        return 1
    state = pending_update()
    if not state:
        print("Nothing to finish: the installed version is fully set up.")
        return 0
    if privileged_lock_busy():
        print("Another install is running now. Wait for it, then look with: aiov2_ctl --update-status")
        return 1
    if state == "program":
        # The checkout holds new code. That goes in by the checked path only, which needs the network.
        return update_self(confirmed=yes)
    choose = not yes and sys.stdin.isatty() and nothing_chosen_yet(load_install_meta())
    if not yes and not choose:
        if not sys.stdin.isatty():
            print("Finish the update with: aiov2_ctl --finish-update --yes")
            return 1
        if ask("Run the installer now, as root, to finish the update? [y/N]: ").strip().lower() not in ("y", "yes"):
            print("Left as it is.")
            return 0
    code = finish_update(two_steps=False, choose=choose)
    if code:
        return code
    if choose and pending_update():
        print("\nLeft as it is. Choose and finish later with: aiov2_ctl --finish-update")
        return 0
    if pending_update():
        print("\nThe installer ran, but the update still reads as unfinished. See: aiov2_ctl --update-status")
        return 1
    print("\nUpdate finished.")
    report = gather_update_report()
    if report["stale"]:
        print(update_status_lines({"state": "current", "stale": report["stale"]})[-1])
    return 0


def repair_selection(state: Mapping[str, Any], meta: Mapping[str, Any] | None = None) -> list[str]:
    """The features to repair: every one that was installed, with what they need."""
    found = recorded_features(meta, state)
    return resolve_features(found) if found else []


def format_repair(selected: Iterable[str], state: Mapping[str, Any], meta: Mapping[str, Any] | None = None) -> str:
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
    "       --packages also removes the apt packages of features this installer recorded, when nothing staying\n"
    "       installed uses them (never a protected one). It stops if other packages would go too."
)
SUDO_LINK_DIRS = ("/usr/bin", "/usr/sbin")


def parse_uninstall_args(args: Iterable[str]) -> dict[str, list[str] | bool | None]:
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


def uninstall_selection(only: Iterable[str] | None = None) -> list[str]:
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


def _unstep(feature_key: str, name: str, kind: str, detail: str, root: bool, **extra: Any) -> dict[str, Any]:
    step = {"id": f"un.{feature_key}.{name}", "feature": feature_key, "kind": kind, "detail": detail, "root": root}
    if extra:
        step.update(extra)
    return step


# What the app keeps in the home folder that it can make or fetch again.
APP_TREES = (FONTS_HOME, ".cache/aiov2_ctl", ".cache/ops_gui")


def uninstall_plan(selected: Iterable[str], state: Mapping[str, Any],
                   purge_browser_profile: bool = False) -> list[dict[str, Any]]:
    """The steps that remove a selection, as plain data. Pure: reads nothing and changes nothing."""
    state = state or {}
    selected = list(selected)
    user, home = state.get("user"), state.get("home")
    apps = str(Path(home) / ".local" / "share" / "applications") if home else None
    plan = []
    for key in selected:
        if key == "autostart":
            if home:
                plan.append(_unstep(key, "entry", "user-file",
                                    f"Remove the tray's login entry, as {user}.", False,
                                    paths=(str(Path(home) / ".config" / "autostart" / "aiov2_ctl.desktop"),)))
            else:
                plan.append(_unstep(key, "no-user", "note", NO_USER_MESSAGE.replace("the ops app", "the tray"),
                                    False, blocks=True))
        elif key == "localai":
            if not home:
                plan.append(_unstep(key, "no-user", "note", NO_USER_MESSAGE.replace("the ops app", "Local AI"),
                                    False, blocks=True))
            else:
                folder = local_ai_home(home)
                plan.append(_unstep(key, "model", "local-ai-gone",
                                    f"Remove the Qwen2.5 1.5B model and its engine from {folder}, as {user}. Any other "
                                    f"model you put there stays, but needs the engine to run.", False, path=folder))
        elif key in ("wiki", "wikipics"):
            if not home:
                plan.append(_unstep(key, "no-user", "note", NO_USER_MESSAGE.replace("the ops app", "the wiki"),
                                    False, blocks=True))
            elif key == "wiki":
                plan.append(_unstep(key, "off", "user-file",
                                    f"Switch off the Wiki tab in the ops app, as {user}. The pages stay in "
                                    f"the checkout.", False,
                                    paths=(str(Path(wiki_home(home)) / "enabled"),)))
            else:
                gone = str(Path(wiki_home(home)) / "img")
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
                                    paths=(str(Path(ghost_home(home)) / "enabled"),)))
        elif key == "browser":
            if not home:
                plan.append(_unstep(key, "no-user", "note",
                                    NO_USER_MESSAGE.replace("the ops app", "the IGA browser"), False, blocks=True))
            else:
                plan.append(_unstep(key, "off", "user-file",
                                    f"Switch off the IGA tab in the ops app and remove its start-menu entry, as "
                                    f"{user}. Your bookmarks and browser data stay in {iga_home(home)} until you "
                                    f"delete them.", False,
                                    paths=(str(Path(iga_home(home)) / "enabled"),
                                           str(Path(apps) / IGA_LAUNCHER_FILE))))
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
                                    paths=(str(Path(media_home(home)) / "enabled"),)))
        elif key == "terminal":
            if not home:
                plan.append(_unstep(key, "no-user", "note",
                                    NO_USER_MESSAGE.replace("the ops app", "the Terminal tab"), False, blocks=True))
            else:
                plan.append(_unstep(key, "off", "user-file",
                                    f"Switch off the Terminal tab in the ops app, as {user}. The package stays "
                                    f"installed, remove it with apt if you want it gone.", False,
                                    paths=(str(Path(terminal_home(home)) / "enabled"),)))
        elif key == "together":
            if not home:
                plan.append(_unstep(key, "no-user", "note",
                                    NO_USER_MESSAGE.replace("the ops app", "the Together tab"), False, blocks=True))
            else:
                plan.append(_unstep(key, "off", "user-file",
                                    f"Switch off the Together tab in the ops app, as {user}. The last place you "
                                    f"looked up stays in {together_home(home)} until you delete it.", False,
                                    paths=(str(Path(together_home(home)) / "enabled"),)))
        elif key == "wifi-active":
            if not home:
                plan.append(_unstep(key, "no-user", "note",
                                    NO_USER_MESSAGE.replace("the ops app", "the Wi-Fi+ tab"), False, blocks=True))
            else:
                plan.append(_unstep(key, "off", "user-file",
                                    f"Switch off the Wi-Fi+ tab in the ops app, as {user}. Your captures and "
                                    f"per-run logs stay in {wifi_active_home(home)} until you delete them. The "
                                    f"packages stay installed; remove them with apt if you want them gone.",
                                    False, paths=(str(Path(wifi_active_home(home)) / "enabled"),)))
                plan.append(_unstep(key, "sudoers", "wifi-active-sudoers-off",
                                    f"Remove the scoped sudoers rule ({WIFI_ACTIVE_SUDOERS_PATH}): the "
                                    f"active-radio command will ask for a password again.", True))
        elif key == "gpsspeed":
            plan.append(_unstep(key, "speed", "gps-speed",
                                f"Remove {GPS_SPEED_DROPIN_PATH}. gpsd goes back to finding the speed itself.", True))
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
            if "adsb-feed" in state.get("present", ()):
                plan.append(_unstep(key, "adsb-feed", "adsb-feed",
                                    f"Stop and remove {ADSB_FEED_SERVICE}, which reads the dongle for readsb. This "
                                    f"readsb cannot read it itself, so aircraft reception ends.", True))
            plan.append(_unstep(key, "recovery", "units",
                                f"Switch off the once-a-minute SDR check ({SDR_WATCHDOG_TIMER}) and remove it "
                                f"and the readsb recovery. The SDR rail and readsb are left as they are.", True,
                                units=(SDR_WATCHDOG_TIMER,),
                                paths=(f"/etc/systemd/system/{SDR_WATCHDOG_TIMER}",
                                       f"/etc/systemd/system/{SDR_WATCHDOG_SERVICE}", SDR_RECOVERY_DROPIN_PATH),
                                folders=(str(Path(SDR_RECOVERY_DROPIN_PATH).parent),)))
        elif key in ("app", "console"):
            which = "gui" if key == "app" else "console"
            name = next(n for k, n, _ in OPS_SHORTCUTS if k == which)
            title = next(t for k, _, t in OPS_SHORTCUTS if k == which)
            if not home:
                plan.append(_unstep(key, "no-user", "note", NO_USER_MESSAGE, False, blocks=True))
                continue
            plan.append(_unstep(key, "shortcut", "user-file",
                                f"Remove the start-menu shortcut '{title}', as {user}.", False,
                                paths=(str(Path(apps) / name),)))
            if key == "app":
                units = tuple(f"aiov2-phone-{name}.service" for name in PHONE_MODULES)
                plan.append(_unstep(key, "phone-services", "units", "Remove optional phone services.", True,
                                    units=units, paths=tuple("/etc/systemd/system/" + unit for unit in units)
                                    + tuple(str(Path(PHONE_DIR) / f"phone_{name}.py") for name in PHONE_MODULES),
                                    folders=(PHONE_DIR,)))
                plan.append(_unstep(key, "caches", "user-trees",
                                    f"Remove the app's own fonts and the pictures it can make or fetch again, as {user}: "
                                    + ", ".join(str(Path(home) / tree) for tree in APP_TREES) + ".", False,
                                    trees=tuple(str(Path(home) / tree) for tree in APP_TREES)))
                plan.append(_unstep(key, "startup", "user-file",
                                    f"Remove the file that opens the app in full screen at login, as {user}, if "
                                    f"Settings > General put one there.", False,
                                    paths=(str(Path(home) / ".config" / "autostart" / OPS_STARTUP_FILE),)))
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
                                paths=(SYSTEM_DESKTOP_PATH, INSTALLER_DESKTOP_PATH), trees=(str(Path(ASSET_BASE) / "img"),)))
        elif key == "core":
            plan.append(_unstep(key, "firmware-gpio", "firmware-gpio",
                                "Remove the managed GPIO settings from config.txt, keeping the original backup.", True))
            plan.append(_unstep(key, "sudoers", "files",
                                f"Remove {SUDOERS_PATH}, and root's own copy of the code in {ROOT_CODE_DIR}: rails and "
                                "services will ask for a password again.", True,
                                paths=(SUDOERS_PATH,), trees=(ROOT_CODE_DIR,)))
            plan.append(_unstep(key, "rails-boot", "units",
                                f"Switch off and remove {RAILS_BOOT_SERVICE}. Rails are no longer set at boot; "
                                f"none is switched now.", True,
                                units=(RAILS_BOOT_SERVICE,), paths=(RAILS_BOOT_SERVICE_PATH,),
                                requires=("un.core.firmware-gpio",)))
            plan.append(_unstep(key, "files", "files",
                                f"Remove bash completion and the note of where this was installed from.", True,
                                paths=(COMPLETION_PATH, INSTALL_META_PATH, INSTALL_RESULT_PATH),
                                requires=("un.core.rails-boot",)))
            plan.append(_unstep(key, "exe", "exe",
                                f"Remove the program {INSTALLED_PATH} and any link to it where sudo looks. "
                                f"Your saved rail settings in {CONFIG_PATH} are left.", True,
                                requires=("un.core.rails-boot", "un.core.files")))
        elif key in PACKAGE_UNITS:
            pkg, units, _ = PACKAGE_UNITS[key]
            plan.append(_unstep(key, "kept", "note",
                                f"Nothing of this tool's to remove. The {pkg} package and its service "
                                f"({', '.join(units)}) are left exactly as they are.", False))
    return plan


def uninstall_packages_left(selected: Sequence[str]) -> list[str]:
    seen = []
    for key in reversed(selected):
        for pkg in feature_row(key)["apt"]:
            if pkg not in seen:
                seen.append(pkg)
    return seen


def format_uninstall_plan(plan: Iterable[Mapping[str, Any]], selected: Sequence[str],
                          removing: Sequence[str] | None = None) -> str:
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
            lines.append("These are left alone, being protected, used by a feature that stays, not installed, or not put "
                         "there by this installer as far as its record says: "
                         + ", ".join(kept) + ".")
    elif packages:
        lines.append("No package is removed. These stay installed, since other things may use them: "
                     + ", ".join(packages) + ".")
    lines.append("No rail is switched and no radio service is stopped or started.")
    if "autostart" in selected and "core" in selected:
        lines.append("The tray's login entry is not part of the usual set, so installing again does not bring it "
                     "back. Afterwards, run: aiov2_ctl --autostart")
    return "\n".join(lines)


InstallerProcess = tuple[int, int, int, list[str], str]
InstallerProcessTest = Callable[[Sequence[str], str], bool]
InstallerCloser = Callable[[str, InstallerProcessTest], tuple[int, bool]]
InstallerTextRunner = Callable[..., tuple[int, str, str]]


def process_table(proc: str | Path = "/proc") -> list[InstallerProcess]:
    """[(pid, uid, parent, argv, cwd)] for each process that can be read. Reads only."""
    rows = []
    try:
        names = os.listdir(proc)
    except OSError:
        return rows
    for name in names:
        if not name.isdigit():
            continue
        base = Path(proc) / name
        try:
            uid = base.stat().st_uid
            argv = [a.decode("utf-8", "replace") for a in (base / "cmdline").read_bytes().split(b"\0") if a]
            # A Linux task name may contain a closing parenthesis or non-UTF-8 bytes.
            parent = int((base / "stat").read_bytes().rsplit(b")", 1)[1].split()[1])
            cwd = os.readlink(base / "cwd")
        except (OSError, ValueError, IndexError):
            continue
        rows.append((int(name), uid, parent, argv, cwd))
    return rows


def _python_entry(argv: Sequence[str]) -> tuple[str, str] | None:
    """Identify the interpreter's entry point without searching a script's arguments."""
    if not argv or not re.fullmatch(r"python(?:3(?:\.\d+)?t?)?", Path(argv[0]).name):
        return None
    args = iter(argv[1:])
    for arg in args:
        if arg == "-m":
            return "module", next(args, "")
        if arg == "--":
            return "file", next(args, "")
        if arg in ("-X", "-W", "--check-hash-based-pycs"):
            next(args, None)
        elif not arg.startswith("-"):
            return "file", arg
        elif not re.fullmatch(r"-(?:[bBdEiIOPqsSuvx]+|[XW].+)", arg):
            return None
    return None


def is_tray_process(argv: Sequence[str], cwd: str) -> bool:
    if not argv or "--gui" not in argv:
        return False
    return argv[0] == INSTALLED_PATH or _python_entry(argv) == ("file", INSTALLED_PATH)


def runs_ops_from(path: str, which: str | None = None) -> InstallerProcessTest:
    """A test for process_table rows: the ops app or the ops console, started in `path`. Not a shell or an
    editor that merely has the folder open. `which` narrows it to the app ('gui') or the console."""
    def test(argv: Sequence[str], cwd: str) -> bool:
        if cwd != path:
            return False
        entry = _python_entry(argv)
        if not entry:
            return False
        kind, name = entry
        app = entry == ("module", "ops_gui")
        console = kind == "file" and Path(cwd) / name == Path(path) / "ops.py"
        return {"gui": app, "console": console}.get(which, app or console)
    return test


def processes_to_close(table: Sequence[InstallerProcess], uid: int, own_pid: int,
                       wanted: InstallerProcessTest) -> tuple[list[int], bool]:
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


def close_processes(pids: Iterable[int], kill: Callable[[int, int], None] = os.kill,
                    alive: Callable[[int], bool] | None = None, sleep: Callable[[float], None] = time.sleep,
                    wait: float = 3.0) -> int:
    """Ask each to finish (SIGTERM, never SIGKILL) and wait a moment for them. Returns how many went."""
    alive = alive or (lambda pid: _installer_target_exists(f"/proc/{pid}"))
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


def _close_users(user: str, wanted: InstallerProcessTest, table: Sequence[InstallerProcess] | None = None,
                 close: Callable[[list[int]], int] = close_processes) -> tuple[int, bool]:
    """(how many closed, asked) for the user's processes `wanted` picks."""
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        return 0, False
    pids, asked = processes_to_close(process_table() if table is None else table, uid, os.getpid(), wanted)
    return (close(pids) if pids else 0), asked


def _un_close_tray(step: Mapping[str, Any], ctx: Mapping[str, Any], table: Sequence[InstallerProcess] | None = None,
                   close: Callable[[list[int]], int] = close_processes) -> tuple[str, str]:
    user = ctx.get("user")
    if not user:
        return "already", ""
    closed, asked = _close_users(user, is_tray_process, table, close)
    if asked:
        return "note", "the tray asked for this, so it is still open: quit it yourself"
    return ("done" if closed else "already"), ""


def _remove_paths(paths: Iterable[str]) -> bool:
    """Remove each file that is there. True if any was."""
    removed = False
    for path in paths:
        try:
            os.remove(path)
            removed = True
        except FileNotFoundError:
            pass
    return removed


def _uninstall_entry_exists(path: str | Path) -> bool:
    """A dangling link is still an entry that uninstall can remove."""
    if not path:
        return False
    try:
        Path(path).lstat()
    except (OSError, ValueError):
        return False
    return True


def _un_files(step: Mapping[str, Any], ctx: Mapping[str, Any]) -> tuple[str, str]:
    removed = _remove_paths(step.get("paths", ()))
    for tree in step.get("trees", ()):
        if stat.S_ISDIR(_optional_app_mode(Path(tree), follow=False)):
            shutil.rmtree(tree)
            removed = True
    return ("done" if removed else "already"), ""


def _un_user_file(step: Mapping[str, Any], ctx: Mapping[str, Any],
                  run: InstallerTextRunner = _run_text) -> tuple[str, str]:
    user = ctx.get("user")
    if not user:
        return "failed", NO_USER_MESSAGE
    there = [p for p in step["paths"] if _uninstall_entry_exists(p)]
    if not there:
        return "already", ""
    rc, _, err = run(as_user(user, ["rm", "-f", "--", *there]), cwd="/", timeout=30)
    if rc != 0:
        return "failed", (err.strip().splitlines() or ["could not be removed"])[-1]
    return "done", ""


def _un_browser_profile(step: Mapping[str, Any], ctx: Mapping[str, Any],
                        run: InstallerTextRunner = _run_text) -> tuple[str, str]:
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


def _un_wiki_pictures(step: Mapping[str, Any], ctx: Mapping[str, Any],
                      run: InstallerTextRunner = _run_text) -> tuple[str, str]:
    user, home = ctx.get("user"), ctx.get("home")
    if not user or not home:
        return "failed", NO_USER_MESSAGE
    if step["path"] != str(Path(wiki_home(home)) / "img"):
        return "failed", f"{step['path']} is not where the wiki's pictures go; nothing was removed"
    if not _uninstall_entry_exists(step["path"]):
        return "already", ""
    rc, _, err = run(as_user(user, ["rm", "-rf", "--", step["path"]]), cwd="/", timeout=60)
    if rc != 0:
        return "failed", (err.strip().splitlines() or ["could not be removed"])[-1]
    return "done", ""


def _un_local_ai(step: Mapping[str, Any], ctx: Mapping[str, Any],
                 run: InstallerTextRunner = _run_text) -> tuple[str, str]:
    user, home = ctx.get("user"), ctx.get("home")
    if not user or not home:
        return "failed", NO_USER_MESSAGE
    root = Path(local_ai_home(home))
    if step["path"] != str(root):
        return "failed", f"{step['path']} is not where Local AI goes; nothing was removed"
    gone = [str(p) for p in (root / "chat-runtime", root / "models" / LOCAL_AI_MODEL[0]) if _uninstall_entry_exists(p)]
    if not gone:
        return "already", ""
    rc, _, err = run(as_user(user, ["rm", "-rf", "--", *gone]), cwd="/", timeout=120)
    return ("failed", (err.strip().splitlines() or ["could not be removed"])[-1]) if rc else ("done", "")


def _un_user_trees(step: Mapping[str, Any], ctx: Mapping[str, Any],
                   run: InstallerTextRunner = _run_text) -> tuple[str, str]:
    """Remove folders of this tool's own from the home folder, as the user."""
    user, home = ctx.get("user"), ctx.get("home")
    if not user or not home:
        return "failed", NO_USER_MESSAGE
    if not {*step["trees"]} <= {str(Path(home) / tree) for tree in APP_TREES}:
        return "failed", "that is not one of this tool's folders; nothing was removed"
    there = [p for p in step["trees"] if _uninstall_entry_exists(p)]
    if not there:
        return "already", ""
    rc, _, err = run(as_user(user, ["rm", "-rf", "--", *there]), cwd="/", timeout=120)
    return ("failed", (err.strip().splitlines() or ["could not be removed"])[-1]) if rc else ("done", "")


def _remove_empty(folders: Iterable[str]) -> None:
    """Remove each folder that has nothing left in it."""
    for folder in folders:
        try:
            os.rmdir(folder)
        except OSError:
            pass


def _remove_empty_home_folders(ctx: Mapping[str, Any], run: InstallerTextRunner = _run_text) -> None:
    """The app's folders in the home folder that have nothing left in them, as the user. Whatever holds a file stays."""
    user, home = ctx.get("user"), ctx.get("home")
    folder = Path(home or "/nonexistent") / ".local/share/aiov2_ctl"
    if user and folder.is_dir() and not folder.is_symlink():
        run(as_user(user, ["find", str(folder), "-depth", "-type", "d", "-empty", "-delete"]), cwd="/", timeout=60)


def _un_units(step: Mapping[str, Any], ctx: Mapping[str, Any]) -> tuple[str, str]:
    there = [p for p in step["paths"] if _uninstall_entry_exists(p)]
    if not there:
        _remove_empty(step.get("folders", ()))
        return "already", ""
    for unit in step.get("units", ()):
        status = call_command(["systemctl", "disable", "--now", unit],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if status and unit == RAILS_BOOT_SERVICE:
            return "failed", f"Could not disable {unit}. Kept its unit file and controller for retry."
    _remove_paths(there)
    _remove_empty(step.get("folders", ()))
    call_command(["systemctl", "daemon-reload"])
    return "done", ""


def _un_udev(step: Mapping[str, Any], ctx: Mapping[str, Any]) -> tuple[str, str]:
    if not _uninstall_entry_exists(COMPANION_UDEV_PATH):
        return "already", ""
    if not _file_is(COMPANION_UDEV_PATH, COMPANION_UDEV_RULES):
        return "note", f"{COMPANION_UDEV_PATH} is not as this tool wrote it, so it was left alone"
    os.remove(COMPANION_UDEV_PATH)
    call_command(["udevadm", "control", "--reload-rules"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return "done", ""


def _un_adsb_feed(step: Mapping[str, Any], ctx: Mapping[str, Any]) -> tuple[str, str]:
    return ("done" if remove_adsb_feed(restart=False) else "already"), ""


def _un_gps_speed(step: Mapping[str, Any], ctx: Mapping[str, Any]) -> tuple[str, str]:
    if not _uninstall_entry_exists(GPS_SPEED_DROPIN_PATH):
        return "already", ""
    if not _file_is(GPS_SPEED_DROPIN_PATH, GPS_SPEED_DROPIN):
        return "note", f"{GPS_SPEED_DROPIN_PATH} is not as this tool wrote it, so it was left alone"
    os.remove(GPS_SPEED_DROPIN_PATH)
    try:
        Path(GPS_SPEED_DROPIN_PATH).parent.rmdir()        # only goes when nothing else is in it
    except OSError:
        pass
    return "done", "" if _gpsd_reread() else "it applies when gpsd next starts"


def _un_sudoers_quiet(step: Mapping[str, Any], ctx: Mapping[str, Any]) -> tuple[str, str]:
    if not _uninstall_entry_exists(SUDOERS_PATH):
        return "already", ""
    with open(SUDOERS_PATH) as f:
        if "--wifi-listen" not in f.read():
            return "already", ""
    if setup_sudoers(listening=False) != 0:
        return "failed", "the rules could not be rewritten; they are as they were"
    return "done", ""


def _un_wifi_active_sudoers(step: Mapping[str, Any], ctx: Mapping[str, Any]) -> tuple[str, str]:
    if not _uninstall_entry_exists(WIFI_ACTIVE_SUDOERS_PATH):
        return "already", ""
    if setup_wifi_active_sudoers(remove=True) != 0:
        return "failed", "the scoped rule could not be removed"
    return "done", ""


def _un_firmware_gpio(step: Mapping[str, Any], ctx: Mapping[str, Any]) -> tuple[str, str]:
    if not sync_firmware_gpio_config(remove=True):
        return "failed", "could not remove the managed firmware GPIO settings"
    if not set_fan_curve("normal"):
        return "failed", "could not remove the fan settings this program added"
    if not set_battery_size(None):
        return "failed", "could not remove the battery size this program added"
    if not set_ethernet_overlay(False):
        return "failed", "could not remove the Ethernet overlay this program added"
    return "done", ""


def _un_exe(step: Mapping[str, Any], ctx: Mapping[str, Any]) -> tuple[str, str]:
    removed = False
    target = Path(INSTALLED_PATH)
    for folder in SUDO_LINK_DIRS:
        link = Path(folder) / target.name
        if _controller_link(link, target):
            link.unlink(missing_ok=True)
            removed = True
    # List and unlink relative to the same real directory. Never follow
    # __pycache__ into a different installation, even if replaced mid-cleanup.
    cache = target.parent / "__pycache__"
    try:
        fd = os.open(cache, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except (FileNotFoundError, NotADirectoryError):
        pass
    else:
        try:
            for entry in compiled_copies(INSTALLED_PATH, listdir=lambda _: os.listdir(fd)):
                try:
                    os.unlink(Path(entry).name, dir_fd=fd)
                    removed = True
                except FileNotFoundError:
                    pass
        finally:
            os.close(fd)
        try:
            cache.rmdir()
        except OSError:
            pass
    # Take the one kept previous copy with it: an uninstall removes what this tool wrote, backup included.
    removed = _remove_paths((_backup_path(INSTALLED_PATH),)) or removed
    return ("done" if _remove_paths((INSTALLED_PATH,)) or removed else "already"), ""


def compiled_copies(path: str, listdir: Callable[[str], list[str]] = os.listdir) -> list[str]:
    """The copies Python compiled of the program at `path` and left in __pycache__ beside it."""
    cache = str(Path(path).parent / "__pycache__")
    # CPython emits both dotted and undotted tags for extensionless files.
    # A shared prefix alone could select bytecode belonging to another script.
    pattern = re.compile(re.escape(Path(path).name) + r"\.?cpython-[0-9]+t?(?:\.opt-[a-zA-Z0-9]+)?\.pyc")
    try:
        names = listdir(cache)
    except OSError:
        return []
    return [str(Path(cache) / n) for n in sorted(names) if pattern.fullmatch(n)]


def checkout_holds_nothing(path: str, user: str, run: InstallerTextRunner = _run_text) -> tuple[bool, str]:
    """(True, '') when the ops checkout has nothing of the user's in it, else (False, why)."""
    def git(*args: str) -> tuple[int, str, str]:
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


def _user_asked(user: str, wanted: InstallerProcessTest, table: Sequence[InstallerProcess] | None = None) -> bool:
    """True when one of the user's processes that `wanted` picks is what started this run. Closes nothing."""
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        return False
    return processes_to_close(process_table() if table is None else table, uid, os.getpid(), wanted)[1]


def _remove_ops_folder(path: str, ctx: Mapping[str, Any], run: InstallerTextRunner = _run_text,
                       closer: InstallerCloser | None = None, keep_if_asked: bool = False,
                       asking: Callable[[str, InstallerProcessTest], bool] | None = None) -> tuple[str, str]:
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


def _un_checkout(step: Mapping[str, Any], ctx: Mapping[str, Any], run: InstallerTextRunner = _run_text,
                 closer: InstallerCloser | None = None) -> tuple[str, str]:
    return _remove_ops_folder(step["path"], ctx, run, closer)


def _un_close_ops(step: Mapping[str, Any], ctx: Mapping[str, Any],
                  closer: InstallerCloser | None = None) -> tuple[str, str]:
    user = ctx.get("user")
    if not user:
        return "already", ""
    closed, asked = (closer or _close_users)(user, runs_ops_from(step["path"], step.get("which")))
    if asked:
        return "note", "it asked for this, so it is still open: close it yourself"
    return ("done" if closed else "already"), ""


def _un_note(step: Mapping[str, Any], ctx: Mapping[str, Any]) -> tuple[str, str]:
    return ("failed" if step.get("blocks") else "note"), ("" if not step.get("blocks") else step["detail"])


UNINSTALL_ACTIONS = {
    "files": _un_files,
    "user-file": _un_user_file,
    "user-trees": _un_user_trees,
    "units": _un_units,
    "udev": _un_udev,
    "gps-speed": _un_gps_speed,
    "adsb-feed": _un_adsb_feed,
    "sudoers-quiet": _un_sudoers_quiet,
    "wifi-active-sudoers-off": _un_wifi_active_sudoers,
    "firmware-gpio": _un_firmware_gpio,
    "exe": _un_exe,
    "close-tray": _un_close_tray,
    "close-ops": _un_close_ops,
    "wiki-pictures-gone": _un_wiki_pictures,
    "local-ai-gone": _un_local_ai,
    "browser-profile-gone": _un_browser_profile,
    "checkout": _un_checkout,
    "note": _un_note,
}


def uninstall_action(step: Mapping[str, Any]) -> Callable[..., tuple[str, str]] | None:
    return UNINSTALL_ACTIONS.get(step["kind"])


def uninstall_results(selected: Iterable[str],
                      outcomes: Sequence[tuple[Mapping[str, Any], str, str]]) -> list[tuple[str, str, str]]:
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


def forget_features(removed: Iterable[str], state: Mapping[str, Any]) -> None:
    """Take features out of the installer's record, so repair does not put them back."""
    meta = load_install_meta() or {}
    kept = [k for k in recorded_features(meta, state) if k not in removed]
    meta["features"] = kept
    _write_system_file(INSTALL_META_PATH, install_record_text(meta))


def _removal_agreed(packages: list[str], may_ask: bool, ask: Callable[[str], str], say: Callable[[str], None],
                    look: Callable[[list[str]], AptChanges] | None = None) -> bool:
    """False when removing these packages would take others with them and nobody agreed to that."""
    try:
        others = removed_besides(packages, look)
    except InstallError as exc:
        say(f"\nNo package was removed: apt could not say what else would go. {exc}")
        return False
    if not others:
        return True
    say("\nRemoving " + ", ".join(packages) + " would also remove these, which are not part of this tool: "
        + ", ".join(others))
    if may_ask and _confirm(ask, "Remove those too? [y/N]: "):
        return True
    say("No package was removed. To do it yourself: sudo apt-get remove " + " ".join(packages))
    return False


def uninstall_command(args: Iterable[str], state: Mapping[str, Any] | None = None,
                      execute: Callable[..., list[tuple[Mapping[str, Any], str, str]]] = run_install,
                      ask: Callable[[str], str] = input, isatty: bool | None = None, euid: int | None = None,
                      say: Callable[[str], None] = print,
                      forget: Callable[[list[str], Mapping[str, Any]], None] = forget_features,
                      meta: Mapping[str, Any] | None = None, remove_call: Callable[..., int] | None = None,
                      look: Callable[[list[str]], AptChanges] | None = None) -> int:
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
    reviewed_meta = load_install_meta() if meta is None else meta
    state = install_state(euid=euid) if state is None else state
    plan = uninstall_plan(selected, state, opts.get("purge_browser_profile", False))
    kept = recorded_features(reviewed_meta, state)
    # Only what this installer put in: a feature it never recorded may use programs the person installed.
    ours = listed_features(reviewed_meta)
    removing = (packages_to_remove([k for k in selected if k in ours], kept, state.get("installed", ()))
                if opts["packages"] else None)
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
        if execute is run_install and meta is None and load_install_meta() != reviewed_meta:
            say("The install record changed during review. Review a fresh plan before removing anything.")
            return 1
        say("")
        ctx = {"user": state.get("user"), "home": state.get("home")}
        started = time.time()
        outcomes = execute(plan, ctx, say, uninstall_action) if execute is run_install else execute(plan, ctx, say)
        if execute is run_install and "core" in selected:
            _remove_empty_home_folders(ctx)
        rows = uninstall_results(selected, outcomes)
        say(format_results(rows))
        failed = [key for key, status, _ in rows if status == "failed"]
        if removing:
            # Only the packages of features that really went, and still none that a staying feature uses.
            gone = packages_to_remove([k for k in selected if k in ours and k not in failed], kept + failed,
                                      state.get("installed", ()))
            if gone and not _removal_agreed(gone, interactive and not opts["yes"], ask, say, look):
                failed.append("packages")
            elif gone:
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
            record = build_install_result("remove", changed, failed, [], restart, selected, started, time.time())
            if not write_install_result(record):
                say("Could not confirm saving the removal result. Check the installed features.")
        return 1 if failed else 0
    finally:
        release_lock(lock)


# ---- apply: make what is installed exactly a list -----------------------------------------------------------------

APPLY_USAGE = (
    "Usage: sudo aiov2_ctl --apply --keep LIST [--dry-run] [--yes]\n"
    "       Makes the installed features exactly LIST (feature keys separated by commas, and whatever they\n"
    "       need): installed features not in it are removed, then LIST is installed or brought up to date.\n"
    "       A download of 100 MB or more asks for its own yes. --allow-download LIST agrees to them beforehand."
)


def parse_apply_args(args: Iterable[str]) -> dict[str, list[str] | bool | str | None]:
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
        elif arg == "--allow-download":
            if i + 1 >= len(args):
                raise InstallError("--allow-download needs a list of features.\n" + APPLY_USAGE)
            opts["allow_download"] = opts.get("allow_download", []) + _key_list(args[i + 1])
            i += 1
        elif arg == "--purge-browser-profile":
            opts["purge_browser_profile"] = True
        elif arg == "--whole":
            opts["whole"] = True      # finishing an update: recorded as a complete install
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


def apply_changes(keep: Iterable[str], recorded: Sequence[str]) -> dict[str, list[str]]:
    """{'remove': [...], 'install': [...]} to make the installed features exactly `keep` and what it needs.
    Removal is last installed first; only features that are installed are ever removed."""
    wanted = set(resolve_features(list(keep)))
    gone = [k for k in recorded if k not in wanted]
    remove = [k for k in uninstall_selection(gone) if k in recorded] if gone else []
    return {"remove": remove, "install": [k for k in feature_keys() if k in wanted]}


def apply_command(args: Iterable[str], state: Mapping[str, Any] | None = None, meta: Mapping[str, Any] | None = None,
                  remove: Callable[[list[str]], int] | None = None,
                  install: Callable[[list[str]], int] | None = None, say: Callable[[str], None] = print) -> int:
    """aiov2_ctl --apply. Returns an exit code. The removing and the installing are the ordinary commands."""
    remove = uninstall_command if remove is None else remove
    install = install_command if install is None else install
    try:
        opts = parse_apply_args(args)
        if not opts["dry_run"] and (install is install_command or remove is uninstall_command) and os.geteuid() != 0:
            say("Applying a feature selection requires sudo. Use --dry-run to preview the changes.")
            return 1
        state = install_state() if state is None else state
        meta = (load_install_meta() or {}) if meta is None else meta
        changes = apply_changes(opts["keep"], recorded_features(meta, state))
    except InstallError as exc:
        say(str(exc))
        return 2
    flags = (["--dry-run"] if opts["dry_run"] else []) + (["--yes"] if opts["yes"] else [])
    approved = opts.get("approve_plan")
    if changes["remove"] and install is install_command and not opts["dry_run"]:
        plan, preview, held = fitting_plan(install_plan(changes["install"], hardware_facts(), state), state,
                                           changes["install"])
        # Settled here, before anything is removed, so that a no cannot stop the change half way.
        downloads = big_downloads(plan, preview)
        refused = refused_downloads(downloads, opts.get("allow_download", ()), opts["yes"], sys.stdin.isatty(), input, say)
        if any(feature_row(key)["required"] for key in refused):
            say("Everything else needs that, so nothing was changed.")
            return 1
        if refused:
            changes["install"] = [key for key in changes["install"] if key not in refused]
            preview = fitting_plan(install_plan(changes["install"], hardware_facts(), state), state,
                                   changes["install"])[1]
        opts["allow_download"] = [item["key"] for item in downloads if item["key"] not in refused]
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
    if opts.get("allow_download"):
        flags += ["--allow-download", ",".join(opts["allow_download"])]
    if opts.get("whole"):
        flags.append("--whole")
    return install(["--only", ",".join(changes["install"]), *flags])


# ---- the graphical installer ------------------------------------------------------------------------------------
# A window over the same pieces: FeaturePicker for the ticks, install_plan for the plan, and this same program run
# as root for the work. The window itself never runs as root. Everything it decides is in the pure helpers here;
# the window only shows them.

def elevation(sudo_without_password: bool, pkexec_path: str | None) -> Literal["sudo", "pkexec"] | None:
    """How the window gets root for the install: 'sudo' when sudo needs no password, 'pkexec' when the desktop
    can ask for one, else None (the user is shown the command to run in a terminal)."""
    if sudo_without_password:
        return "sudo"
    return "pkexec" if pkexec_path else None


def installer_arguments(mode: str, keys: Iterable[str] = ()) -> list[str]:
    """What follows the program's name for a run from the window."""
    if mode == "repair":
        return ["--repair", "--yes"]
    if mode == "finish":
        return ["--apply", "--keep", ",".join(keys), "--whole", "--yes"]      # whole: recorded as complete
    return ["--apply", "--keep", ",".join(keys), "--yes"]


def installer_argv(how: str, program: str, mode: str, keys: Iterable[str] = (), python: str = "/usr/bin/python3",
                   pkexec: str = "pkexec") -> list[str]:
    """The full command the window runs as root. -u so the output arrives line by line."""
    lead = ["sudo", "-n"] if how == "sudo" else [pkexec]
    return [*lead, python, "-u", program, *installer_arguments(mode, keys)]


def installer_command_text(mode: str, keys: Iterable[str] = ()) -> str:
    """The same thing as a person would type it, for when the window cannot get root itself."""
    if mode == "finish":
        return "aiov2_ctl --finish-update"
    return "sudo aiov2_ctl " + " ".join(installer_arguments(mode, keys)[:-1])


def installer_rows(picker: FeaturePicker, state: Mapping[str, Any],
                   facts: Mapping[str, Any]) -> list[dict[str, str | bool]]:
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


def installer_summary(picker: FeaturePicker, state: Mapping[str, Any], recorded: Sequence[str] = ()) -> str:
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


CARRY_ON_CHOICE = ("What you already had is ticked. Leave it like that to update only that, or tick anything else you "
                   "want. Nothing is installed until you press Install.")
INSTALLER_STEPS = ("Choose", "Review", "Install", "Done", "Extras")
INSTALLER_KEY_PADDING = 56          # clear space either side of a key's words, in total, on a full key
INSTALLER_SMALL_KEY_PADDING = 40    # and on a small one, such as "Show details"
INSTALLER_TALL_KEY_SCALE = 2


def installer_key_padding(button: Any) -> int:
    return INSTALLER_SMALL_KEY_PADDING if button.property("aceCompact") else INSTALLER_KEY_PADDING


def installer_step_states(current: int) -> list[str]:
    """'done', 'now' or 'todo' for each step along the top of the installer window."""
    return ["done" if i < current else "now" if i == current else "todo" for i in range(len(INSTALLER_STEPS))]


_APT_STEP = re.compile(r"^(?:Preparing to unpack|Unpacking|Setting up) (\S+)", re.M)


def install_progress(text: str, finished: bool = False) -> tuple[int, str]:
    """How far an install has got, read from what it has printed so far: a percentage and a line saying what
    it is doing. The installer prints no count of its own, so this goes by the landmarks in its output. It is
    a guide for the bar, never proof that anything worked: the result line and the exit code say that."""
    if finished:
        return 100, "Finished."
    percent, stage = 5, "Asking for root."
    if text.strip():
        percent, stage = 12, "Refreshing the package lists."
    if "Reading package lists" in text:
        percent, stage = 25, "Working out what to change."
    if "This will install" in text or "This will repair" in text or "This will remove" in text:
        percent, stage = 35, "Installing packages and files."
    packages = _APT_STEP.findall(text)
    if packages:
        percent = max(percent, min(78, 35 + 2 * len(packages)))
        stage = "Installing packages: " + packages[-1].split(":")[0].rstrip(".") + "."
    if "No package changes." in text:
        percent, stage = max(percent, 78), "Writing settings."
    if "Installed /etc/sudoers" in text:
        percent, stage = max(percent, 88), "Writing settings."
    if re.search(r"^Result\s*$", text, re.M):
        percent, stage = max(percent, 95), "Checking what went in."
    return percent, stage


def installer_plan_summary(count: int, removing: bool, notes: Iterable[str] | None = None,
                           errors: Iterable[str] | None = None) -> str:
    """The few lines shown on the Review step in place of the whole plan, which stays one press away."""
    lines = [f"{count} feature{'s' if count != 1 else ''} ticked." + (" Some are being removed." if removing else "")]
    if notes is None and errors is None:
        return lines[0] + " Checking packages..."
    errors = [e for e in (errors or ()) if e.strip()]
    if errors:
        return "\n".join([lines[0], "This cannot go ahead yet:", *errors])
    lines += [n for n in (notes or ()) if n.strip() and not n.startswith("Approval token")]
    lines.append("Nothing has been changed yet.")
    return "\n".join(lines)


def installer_finished_text(mode: str, exit_code: int) -> str:
    if mode == "finish":
        return ("Your update is installed. Your settings were kept." if exit_code == 0 else
                "The update is not finished. Your settings are as they were. To finish it, run this in a terminal:  "
                + UPDATE_NEXT["installer"])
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
QLabel#step { font-size: 11pt; padding: 4px 14px 4px 0px; color: gray; }
QLabel#step[state="now"] { font-weight: bold; color: palette(window-text); border-bottom: 3px solid palette(highlight); }
QLabel#step[state="done"] { color: palette(window-text); }
QProgressBar { min-height: 26px; text-align: center; }
QPushButton#next { min-width: 220px; font-weight: bold; }
QPushButton[aceCompact="true"] { padding: 3px 12px; font-size: 9pt; }
QPushButton[aceTone="back"], QPushButton[aceTone="plain"] { color: palette(window-text); }
QPushButton[aceTone="go"] { background: palette(highlight); color: palette(highlighted-text); }
QPushButton[aceTone="done"] { background: #2fa866; color: white; }
QPushButton[aceTone="caution"] { background: #e95420; color: white; }
"""

# With the Ops app's look on the window, its own sheet does the colours, the font and the buttons: only the
# sizes that are the installer's own are kept.
INSTALLER_THEMED_STYLE = """
QLabel#heading { font-size: 24px; font-weight: bold; }
QCheckBox { spacing: 12px; }
QLabel#step { padding: 4px 14px 4px 0px; color: gray; }
QLabel#step[state="now"] { font-weight: bold; color: palette(window-text); border-bottom: 3px solid palette(highlight); }
QLabel#step[state="done"] { color: palette(window-text); }
QProgressBar { min-height: 26px; text-align: center; }
QPushButton#next { min-width: 220px; }
"""


def installer_themed_style(module: Callable[[str], object] | None = None) -> str:
    """The installer's own rules once the app's look is on it. The app's sheet draws the tick boxes (the Ace
    switches when depth controls are on), so no rule here may size them: one that did squeezed the switch
    into a small square."""
    from .status import _ops_gui_module
    look = (module or _ops_gui_module)("look")
    try:
        return look.installer_sheet() if look is not None else INSTALLER_THEMED_STYLE
    except Exception:
        return INSTALLER_THEMED_STYLE


def apply_installer_look(app: object, system_font: bool | None = None, remember: bool = False,
                         module: Callable[[str], Any] | None = None) -> tuple[bool, bool, bool]:
    """The saved look with the installer's own font choice: (themed, switch offered, system font in use).
    The switch is offered only while the app is on its own pixel font. `system_font` None keeps what was
    chosen last time."""
    from .status import _ops_gui_module
    look = (module or _ops_gui_module)("look")
    if look is None:
        return False, False, False
    try:
        if not hasattr(look, "apply_installer"):          # an older app beside a newer controller
            look.apply_saved(app)
            return True, False, False
        _, offered, used = look.apply_installer(app, system_font=system_font)
        if remember and offered:
            try:
                look.save_installer_font(bool(system_font))
            except Exception:
                pass                                       # the choice still holds for this window
        return True, offered, used
    except Exception:
        return False, False, False


if TYPE_CHECKING:
    from PyQt6.QtGui import QCloseEvent
    from PyQt6.QtWidgets import QWidget


def build_installer_window(state: Mapping[str, Any] | None = None, facts: Mapping[str, Any] | None = None,
                           how: str | None = None, program: str | None = None) -> "QWidget":
    """The installer window, built but not shown. Needs a QApplication. Kept apart from run_installer so it can
    be driven by hand on a real screen."""
    from PyQt6.QtCore import QEvent, QProcess, QSize, Qt, QTimer
    from PyQt6.QtWidgets import (QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit,
                                 QProgressBar, QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget)

    state = install_state() if state is None else state
    facts = hardware_facts() if facts is None else facts
    if how is None:
        how = elevation(_run_text(["sudo", "-n", "true"], timeout=10)[0] == 0, shutil.which("pkexec"))
    program = program or CONTROLLER_PATH

    from PyQt6.QtCore import pyqtSignal

    class TextPanel(QScrollArea):
        """A label in a panel of its own. Long text scrolls in here and never pushes the buttons off the screen."""

        def __init__(self, label: QLabel, limit: int | None = None) -> None:
            super().__init__()
            self.limit = limit                          # its tallest, or None to take the room there is
            self.setWidgetResizable(True)
            self.setFrameShape(QFrame.Shape.NoFrame)
            self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            self.setWidget(label)
            label.installEventFilter(self)
            self.fit()

        def fit(self) -> None:
            label = self.widget()
            tall = label.heightForWidth(max(1, self.viewport().width())) if label.text() else 0
            # The D-pad and arrow keys stop here only when there is something to scroll.
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if tall > self.viewport().height() + 2
                                else Qt.FocusPolicy.NoFocus)
            if self.limit is not None and self.maximumHeight() != min(tall, self.limit):
                self.setFixedHeight(min(tall, self.limit))

        def eventFilter(self, watched: Any, event: Any) -> bool:
            if event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Resize, QEvent.Type.FontChange):
                QTimer.singleShot(0, self.fit)
            return super().eventFilter(watched, event)

        def resizeEvent(self, event: Any) -> None:
            super().resizeEvent(event)
            self.fit()

        def minimumSizeHint(self) -> QSize:
            return QSize(0, 0)

    class InstallerWindow(QWidget):
        preview_finished = pyqtSignal(int, dict)

        def __init__(self) -> None:
            super().__init__()
            self.setWindowTitle("AIO v2 installer")
            self.setStyleSheet(INSTALLER_STYLE)
            self.state, self.facts, self.how, self.program = state, facts, how, program
            self.preview_generation = 0
            self.preview_finished.connect(self.show_preview)
            self.picker = FeaturePicker(recorded_features(load_install_meta() or {}, state) or None, state, facts)
            self.mode = "install"
            self.process = None
            self.finishing = False                 # finishing the original's update, which nobody has chosen for yet
            self.carry_check: Callable[[], str] | None = None
            self.carry_done: Callable[[bool], None] | None = None
            self.boxes, self.notes = {}, {}
            self.stack = QStackedWidget()
            outer = QVBoxLayout(self)
            outer.setContentsMargins(18, 14, 18, 14)
            # The steps along the top: where you are, what is behind you and what is still to come.
            strip = QHBoxLayout()
            self.step_labels = []
            for number, name in enumerate(INSTALLER_STEPS, 1):
                label = QLabel(f"{number} {name}")
                label.setObjectName("step")
                strip.addWidget(label)
                self.step_labels.append(label)
            strip.addStretch(1)
            # Only shown when the app's own pixel font is in use: see offer_font_switch.
            self.focus_placed = False
            self.font_switch = QCheckBox("System font")
            self.font_switch.setToolTip("Use the desktop's own font in this window")
            self.font_switch.hide()
            self.font_changed: Callable[[bool], None] | None = None
            self.font_switch.toggled.connect(lambda on: self.font_changed(on) if self.font_changed else None)
            strip.addWidget(self.font_switch)
            outer.addLayout(strip)
            outer.addWidget(self.stack)
            self.stack.addWidget(self.choose_page())
            self.stack.addWidget(self.plan_page())
            self.stack.addWidget(self.run_page())
            from .extras import build_extras_page
            self.extras_page = build_extras_page(self.how, self.program, self.leave_extras, self.close, style=self.tone)
            self.stack.addWidget(self.extras_page)
            self.show_ticks()
            self.show_step(0)

        def show_step(self, current: int) -> None:
            self.step = current
            for label, state in zip(self.step_labels, installer_step_states(current)):
                label.setProperty("state", state)
                label.style().unpolish(label)
                label.style().polish(label)

        def set_details(self, text: QWidget, fill: QWidget, button: QPushButton, shown: bool, what: str) -> None:
            """Open or fold away a long text, keeping the page's other parts where they are."""
            text.setVisible(shown)
            fill.setVisible(not shown)
            button.setText(("Hide " if shown else "Show ") + what)
            self.pad(button)

        def offer_font_switch(self, on: bool, changed: Callable[[bool], None]) -> None:
            """Show the system font switch, set as it was left, and call `changed` when it is flipped."""
            self.font_changed = None
            self.font_switch.setChecked(on)
            self.font_changed = changed
            self.font_switch.show()

        def tone(self, button: QPushButton, tone: str) -> None:
            """Say what a key does in its colour: 'go' moves on, 'back' goes back, 'plain' only chooses, 'done'
            is the finish and 'caution' removes things. A plain style sheet reads the same property."""
            button.setProperty("aceTone", tone)
            button.style().unpolish(button)
            button.style().polish(button)
            button.update()

        def pad(self, button: QPushButton) -> None:
            """Room either side of a key's words, whatever the words are."""
            button.ensurePolished()
            words = button.text().replace("&&", "&")
            # A full-height key draws its words at about twice the size of the font it is given.
            scale = INSTALLER_TALL_KEY_SCALE if button.property("installerTall") else 1
            button.setMinimumWidth(button.fontMetrics().horizontalAdvance(words) * scale
                                   + installer_key_padding(button))

        def pad_all(self) -> None:
            for button in self.findChildren(QPushButton):
                self.pad(button)

        def showEvent(self, event: Any) -> None:
            self.pad_all()                 # the fonts are only settled once the window's own style is on
            super().showEvent(event)
            if not self.focus_placed:      # once: a window that comes back keeps the focus where it was
                self.focus_placed = True
                self.place_focus()

        def place_focus(self) -> None:
            """Next on the list. Back on the plan, so a stray press of A never starts an install."""
            page = self.stack.currentIndex()
            if page < 2:
                (self.back_button if page else self.next_button).setFocus()

        # -- page 1: choose
        def choose_page(self) -> QWidget:
            page = QWidget()
            col = QVBoxLayout(page)
            self.choose_head = QLabel("Choose what to install")
            self.choose_head.setObjectName("heading")
            col.addWidget(self.choose_head)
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
            self.message_panel = TextPanel(self.message, 84)
            col.addWidget(self.message_panel)
            groups = QHBoxLayout()
            groups.addWidget(QLabel("Add a group:"))
            for name, title, _members in FEATURE_GROUPS:
                b = QPushButton(title.replace("&", "&&"))
                self.tone(b, "plain")
                b.setToolTip(f"Tick {title} as well. Nothing already ticked is changed.")
                b.clicked.connect(lambda _=False, name=name: self.add_group(name))
                groups.addWidget(b)
            groups.addStretch(1)
            col.addLayout(groups)
            keys = QHBoxLayout()
            for text, name in (("The usual set", "u"), ("Everything", "a"), ("Only what is needed", "n")):
                b = QPushButton(text)
                self.tone(b, "plain")
                b.clicked.connect(lambda _=False, name=name: self.preset(name))
                keys.addWidget(b)
            keys.addStretch(1)
            self.repair_button = QPushButton("Repair what is installed")
            self.tone(self.repair_button, "plain")
            self.repair_button.clicked.connect(lambda: self.show_plan("repair"))
            keys.addWidget(self.repair_button)
            self.next_button = QPushButton("Next: see the plan")
            self.next_button.setObjectName("next")
            self.tone(self.next_button, "go")
            self.next_button.setDefault(True)
            self.next_button.clicked.connect(lambda: self.show_plan("finish" if self.finishing else "install"))
            keys.addWidget(self.next_button)
            col.addLayout(keys)
            return page

        def toggle(self, key: str) -> None:
            self.picker.toggle(key)
            self.show_ticks()

        def preset(self, name: str) -> None:
            self.picker.press(name)
            self.show_ticks()

        def add_group(self, name: str) -> None:
            self.picker.add_group(name)
            self.show_ticks()

        def show_ticks(self) -> None:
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
        def plan_page(self) -> QWidget:
            page = QWidget()
            col = QVBoxLayout(page)
            self.plan_head = QLabel()
            self.plan_head.setObjectName("heading")
            col.addWidget(self.plan_head)
            self.plan_summary = QLabel()
            self.plan_summary.setObjectName("message")
            self.plan_summary.setWordWrap(True)
            self.summary_panel = TextPanel(self.plan_summary)
            col.addWidget(self.summary_panel, 1)
            row = QHBoxLayout()
            self.plan_toggle = QPushButton()
            self.plan_toggle.setProperty("aceCompact", True)
            self.tone(self.plan_toggle, "plain")
            self.plan_toggle.clicked.connect(lambda: self.set_details(
                self.plan_text, self.plan_fill, self.plan_toggle, not self.plan_text.isVisibleTo(page), "the full plan"))
            row.addWidget(self.plan_toggle)
            row.addStretch(1)
            col.addLayout(row)
            self.plan_text = QPlainTextEdit()
            self.plan_text.setReadOnly(True)
            col.addWidget(self.plan_text, 2)
            self.plan_fill = QWidget()
            col.addWidget(self.plan_fill)
            self.set_details(self.plan_text, self.plan_fill, self.plan_toggle, False, "the full plan")
            self.purge_browser_profile = QCheckBox("Also delete IGA history, bookmarks and saved logins")
            self.purge_browser_profile.setToolTip("Close IGA and the Ops app first. This cannot be undone.")
            col.addWidget(self.purge_browser_profile)
            self.how_label = QLabel()
            self.how_label.setObjectName("message")
            self.how_label.setWordWrap(True)
            col.addWidget(self.how_label)
            keys = QHBoxLayout()
            back = QPushButton("Back")
            self.tone(back, "back")
            back.setProperty("installerTall", True)
            back.clicked.connect(lambda: (self.stack.setCurrentIndex(0), self.show_step(0), self.place_focus()))
            self.back_button = back
            keys.addWidget(back)
            keys.addStretch(1)
            self.go_button = QPushButton("Install")
            self.go_button.setObjectName("next")
            self.tone(self.go_button, "go")
            self.go_button.setProperty("installerTall", True)
            self.go_button.clicked.connect(self.start)
            keys.addWidget(self.go_button)
            col.addLayout(keys)
            return page

        def show_plan(self, mode: str) -> None:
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
            self.plan, self.downloads = plan, []
            self.plan_head.setText("This is what repair will do" if mode == "repair" else "This is what will happen")
            self.plan_text.setPlainText((lead + chr(10) if lead else lead) + format_plan(plan, self.chosen))
            self.go_button.setText("Repair" if mode == "repair" else "Remove and install" if lead else "Install")
            self.go_button.setEnabled(False)
            self.approval = None
            self.removing = bool(lead) and mode != "repair"
            self.tone(self.go_button, "caution" if self.removing else "go")
            self.pad(self.go_button)
            self.plan_summary.setText(installer_plan_summary(len(self.chosen), self.removing))
            self.set_details(self.plan_text, self.plan_fill, self.plan_toggle, False, "the full plan")
            self.show_step(1)
            self.how_label.setText({
                "sudo": "Nothing has been changed yet. Pressing the button runs this as root with sudo.",
                "pkexec": "Nothing has been changed yet. Pressing the button asks for your password, then runs "
                          "this as root.",
                None: "This window cannot get root on this system. Run this in a terminal instead:  "
                      + installer_command_text(mode, self.chosen),
            }[self.how])
            self.stack.setCurrentIndex(1)
            self.place_focus()

            self.preview_generation += 1
            generation, state = self.preview_generation, self.state
            chosen, facts, how = self.chosen, self.facts, self.how
            self.plan_text.appendPlainText("Checking readiness and resolving packages…")

            def resolve() -> None:
                nonlocal plan, state
                try:
                    if mode == "finish" and self.carry_check is not None:
                        if problem := self.carry_check():
                            raise InstallError(problem)
                        self.carry_check = None                 # once is enough when the plan is made again
                    if state.get("no_package_lists"):
                        # A fresh system. Where root needs no password the lists are fetched here, else the message says how.
                        if how == "sudo" and not package_lists_present():
                            _apt_call(["sudo", "-n", *LISTS_UPDATE])
                        if package_lists_present():
                            state = install_state()
                            plan = install_plan(chosen, facts, state)
                    plan, report, _ = fitting_plan(plan, state, chosen)
                    report["plan"] = plan
                except Exception as exc:
                    report = {"errors": [str(exc)], "notes": []}
                self.preview_finished.emit(generation, report)
            threading.Thread(target=resolve, daemon=True).start()

        def show_preview(self, generation: int, report: Mapping[str, Any]) -> None:
            if generation != self.preview_generation:
                return
            self.plan_text.appendPlainText("\n".join(report["notes"] + report["errors"]))
            self.plan_summary.setText(installer_plan_summary(len(self.chosen), getattr(self, "removing", False),
                                                             report["notes"], report["errors"]))
            if report["errors"]:
                self.set_details(self.plan_text, self.plan_fill, self.plan_toggle, True, "the full plan")
            if not report["errors"]:
                self.approval = report["token"]
                self.plan = report.get("plan", self.plan)
                self.downloads = big_downloads(self.plan, report)
                self.go_button.setEnabled(self.how is not None)
                self.risky = bool(report.get("risk"))

        # -- finishing the original's update: the same pages, starting from what is here already
        def carry_on(self, check: Callable[[], str], done: Callable[[bool], None]) -> None:
            """Let the person choose, with only what the original had ticked. Nothing is installed until they press
            Install. `check` says why the download must not be installed, and `done` is told how it ended."""
            self.finishing, self.carry_check, self.carry_done = True, check, done
            self.picker.choose(plain_selection({}, self.state)[0], CARRY_ON_CHOICE)
            self.choose_head.setText("Your update is here. Choose what to install")
            self.repair_button.hide()
            self.show_ticks()

        # -- page 3: doing it
        def run_page(self) -> QWidget:
            page = QWidget()
            col = QVBoxLayout(page)
            self.run_head = QLabel()
            self.run_head.setObjectName("heading")
            col.addWidget(self.run_head)
            self.stage_label = QLabel()
            self.stage_label.setObjectName("message")
            self.stage_label.setWordWrap(True)
            col.addWidget(self.stage_label)
            self.bar = QProgressBar()
            self.bar.setRange(0, 100)
            self.bar.valueChanged.connect(self.bar_moved)
            col.addWidget(self.bar)
            row = QHBoxLayout()
            self.log_toggle = QPushButton()
            self.log_toggle.setProperty("aceCompact", True)
            self.tone(self.log_toggle, "plain")
            self.log_toggle.clicked.connect(lambda: self.set_details(
                self.log, self.log_fill, self.log_toggle, not self.log.isVisibleTo(page), "details"))
            row.addWidget(self.log_toggle)
            row.addStretch(1)
            col.addLayout(row)
            self.log = QPlainTextEdit()
            self.log.setReadOnly(True)
            col.addWidget(self.log, 1)
            self.log_fill = QWidget()
            col.addWidget(self.log_fill, 1)
            self.set_details(self.log, self.log_fill, self.log_toggle, False, "details")
            self.done_label = QLabel()
            self.done_label.setObjectName("message")
            self.done_label.setWordWrap(True)
            self.done_panel = TextPanel(self.done_label, 130)
            col.addWidget(self.done_panel)
            keys = QHBoxLayout()
            self.again_button = QPushButton("Back to the list")
            self.tone(self.again_button, "back")
            self.again_button.setProperty("installerTall", True)
            self.again_button.clicked.connect(self.back_to_list)
            keys.addWidget(self.again_button)
            keys.addStretch(1)
            self.extras_button = QPushButton("Extras from other people")
            self.tone(self.extras_button, "plain")
            self.extras_button.setProperty("installerTall", True)
            self.extras_button.setToolTip("Programs this project cannot carry, such as Kismet. Nothing is ticked for you")
            self.extras_button.clicked.connect(self.open_extras)
            keys.addWidget(self.extras_button)
            self.close_button = QPushButton("Done")
            self.close_button.setObjectName("next")
            self.tone(self.close_button, "go")
            self.close_button.setProperty("installerTall", True)
            self.close_button.clicked.connect(self.close)
            keys.addWidget(self.close_button)
            col.addLayout(keys)
            return page

        def agree_to_download(self, item: BigDownload) -> bool:
            """One question for each big download, with No as the usual answer."""
            box = QMessageBox(self)
            box.setWindowTitle("Big download")
            box.setText(big_download_question(item))
            box.setInformativeText("Do you want to download it?")
            yes = box.addButton(f"Download {size_words(item['bytes'])}", QMessageBox.ButtonRole.AcceptRole)
            no = box.addButton("Leave it out", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(no)
            box.setEscapeButton(no)
            box.exec()
            return box.clickedButton() is yes

        def leave_out(self, item: BigDownload) -> None:
            """Untick it, and show the plan again without it. Nothing has been changed yet."""
            if self.mode == "repair" or item["key"] not in self.picker.ticked:
                self.how_label.setText(f"{item['title']} was not downloaded, so nothing was changed.")
                return
            self.picker.toggle(item["key"])
            self.show_ticks()
            self.show_plan(self.mode)
            self.how_label.setText(f"{item['title']} was left out. " + self.how_label.text())

        def start(self) -> None:
            argv = installer_argv(self.how, self.program, self.mode, self.chosen)
            if not self.approval:
                return
            for item in self.downloads:
                if not self.agree_to_download(item):
                    self.leave_out(item)
                    return
            # Root refreshes old package lists first, which changes the token. The original never kept the lists fresh,
            # so finishing its update is held to it only for protected changes: root refuses those without one.
            if self.mode != "finish" or self.risky:
                argv.append("--approve-plan=" + self.approval)
            if self.downloads:
                argv += ["--allow-download", ",".join(item["key"] for item in self.downloads)]
            if self.purge_browser_profile.isChecked():
                argv.append("--purge-browser-profile")
            self.run_head.setText({"repair": "Repairing", "finish": "Finishing your update"}.get(self.mode, "Installing"))
            self.log.setPlainText("")
            self.done_label.setText("Working. This can take a few minutes when packages are downloaded.")
            self.again_button.setEnabled(False)
            self.close_button.setEnabled(False)
            self.extras_button.setEnabled(False)
            self.bar.setValue(0)
            self.set_details(self.log, self.log_fill, self.log_toggle, False, "details")
            self.show_progress("")
            self.show_step(2)
            self.stack.setCurrentIndex(2)
            self.process = QProcess(self)
            self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
            self.process.readyReadStandardOutput.connect(self.read_output)
            self.process.finished.connect(self.finished)
            self.process.errorOccurred.connect(self.failed_to_start)
            self.process.start(argv[0], argv[1:])

        def read_output(self) -> None:
            text = bytes(self.process.readAllStandardOutput()).decode("utf-8", "replace")
            self.log.moveCursor(self.log.textCursor().MoveOperation.End)
            self.log.insertPlainText(text)
            self.log.ensureCursorVisible()
            self.show_progress(self.log.toPlainText())

        def show_progress(self, text: str) -> None:
            percent, stage = install_progress(text)
            self.bar.setValue(max(self.bar.value(), percent))        # the bar never goes backwards
            self.stage_label.setText(stage)

        def bar_moved(self, percent: int) -> None:
            """Tell the look when the filled part has reached the figure in the middle, so it stays readable."""
            past = percent >= 50
            if bool(self.bar.property("past")) != past:
                self.bar.setProperty("past", past)
                self.bar.style().unpolish(self.bar)
                self.bar.style().polish(self.bar)

        def failed_to_start(self, error: QProcess.ProcessError) -> None:
            if error == QProcess.ProcessError.FailedToStart:
                self.finished(127)

        def finished(self, code: int, _status: QProcess.ExitStatus | None = None) -> None:
            ok = code == 0
            self.tone(self.close_button, "done" if ok else "go")
            self.run_head.setText("All done" if ok else "Finished, with problems")
            self.stage_label.setText("Finished." if ok else "It stopped before the end. The details say where.")
            if ok:
                self.bar.setValue(100)
            else:
                self.set_details(self.log, self.log_fill, self.log_toggle, True, "details")
            self.done_label.setText(installer_finished_text(self.mode, code))
            self.again_button.setEnabled(True)
            self.close_button.setEnabled(True)
            self.extras_button.setEnabled(True)
            self.close_button.setDefault(True)
            self.close_button.setFocus()
            self.show_step(3)
            if self.mode == "finish" and self.carry_done is not None:
                self.finishing = self.finishing and not ok
                self.carry_done(ok)

        def open_extras(self) -> None:
            """The last step, from Done or straight from the app."""
            self.before_extras = (self.stack.currentIndex(), self.step)
            self.stack.setCurrentIndex(3)
            self.show_step(4)
            self.extras_page.show_list()

        def leave_extras(self) -> None:
            page, step = self.before_extras
            self.stack.setCurrentIndex(page)
            self.show_step(step)
            if page < 2:
                self.place_focus()
            else:
                self.close_button.setFocus()

        def back_to_list(self) -> None:
            self.state = install_state()
            self.picker.message = ""
            self.show_ticks()
            self.stack.setCurrentIndex(0)
            self.show_step(0)
            self.place_focus()

        def closeEvent(self, event: "QCloseEvent") -> None:
            # An install that is under way is never cut off half done by closing the window.
            if self.extras_page.busy() or (self.process is not None
                                           and self.process.state() != QProcess.ProcessState.NotRunning):
                event.ignore()
                return
            super().closeEvent(event)

    return InstallerWindow()


def run_installer(extras: bool = False,
                  carry_on: tuple[Callable[[], str], Callable[[bool], None]] | None = None) -> int:
    """aiov2_ctl --installer, or with `extras` its last step on its own, or with `carry_on` (what to check first,
    what to call at the end) finishing the original's update. Returns an exit code."""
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
    from .common import UTF8_LOCALE_WARNING, ensure_utf8_locale
    if not ensure_utf8_locale():
        print(UTF8_LOCALE_WARNING)
    app = QApplication(sys.argv[:1])
    themed, offered, system_font = apply_installer_look(app)
    window = build_installer_window()
    if themed:
        window.setStyleSheet(installer_themed_style())

        def switch_font(on: bool) -> None:
            apply_installer_look(app, on, remember=True)
            window.setStyleSheet(installer_themed_style())
            window.pad_all()
        if offered:
            window.offer_font_switch(system_font, switch_font)
    room = app.primaryScreen().availableGeometry()
    window.resize(min(900, room.width()), min(620, room.height() - 40))        # 40 for the title bar
    window.show()
    if extras:
        window.open_extras()
    if carry_on:
        window.carry_on(*carry_on)
    return app.exec()


def desktop_running(environ: Mapping[str, str] | None = None) -> bool:
    """True when this process has a display to open a window on."""
    env = os.environ if environ is None else environ
    return bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))


def install_self() -> int:
    """Kept for callers of the old name: the same as `aiov2_ctl --install` with whatever followed it."""
    return install_command(sys.argv[2:])


SUDOERS_PATH = "/etc/sudoers.d/aiov2_ctl"
_USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
_SUDOERS_SERVICES = ("meshtasticd", "meshtasticd.service", "readsb", "readsb.service")


def build_sudoers(user: str, listening: bool = True) -> str:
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


def setup_sudoers(remove: bool = False, listening: bool = True) -> int:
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
        if call_command([visudo, "-cf", tmp], stdout=subprocess.DEVNULL) != 0:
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


def build_wifi_active_sudoers(user: str) -> str:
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
        "# Stop has a line of its own: sudo-rs refuses a wildcard, and stopping must always work.",
        f"{user} ALL=(root) NOPASSWD: {INSTALLED_PATH} --wifi-active stop",
        f"{user} ALL=(root) NOPASSWD: {INSTALLED_PATH} --wifi-active *",
        "",
    ])


def setup_wifi_active_sudoers(remove: bool = False) -> int:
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
        if call_command([visudo, "-cf", tmp], stdout=subprocess.DEVNULL) != 0:
            print("Generated rule failed validation. Nothing written.")
            return 1
        os.replace(tmp, WIFI_ACTIVE_SUDOERS_PATH)
        tmp = None
    finally:
        if tmp and os.path.exists(tmp):
            os.remove(tmp)
    print(f"Installed {WIFI_ACTIVE_SUDOERS_PATH} for user '{user}'.")
    return 0


def _wifi_active_sudoers_present(run: Callable[..., tuple[int, str, str]] = _run_text) -> bool:
    """Whether the scoped --wifi-active rule is in place. Read directly as root, else asked of sudo -l."""
    if os.geteuid() == 0:
        try:
            with open(WIFI_ACTIVE_SUDOERS_PATH) as f:
                return "--wifi-active" in f.read()
        except OSError:
            return False
    rc, out, _ = run(["sudo", "-n", "-l"], timeout=20)
    return rc == 0 and "--wifi-active" in out


def update_self(confirmed: bool = False, expected_target: str | None = None) -> int:
    from .cli import draw_header
    if os.geteuid() == 0:
        print("Do not run --update with sudo.")
        print("Run: aiov2_ctl --update")
        return 1

    draw_header("Updating aiov2_ctl")

    meta = load_install_meta()
    if not isinstance(meta, dict) or "repo_path" not in meta:
        print("No install metadata found.")
        print("Reinstall from the original git checkout.")
        return 1

    repo = _checkout_directory(meta["repo_path"])
    if not repo:
        print("Source repo not found or invalid.")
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


GIT_LOCKS = ("index.lock", "HEAD.lock", "ORIG_HEAD.lock")


def git_at_work(repo: str | Path, git_dir: str | Path, proc: str | Path = "/proc") -> bool:
    """True when a git program is running in this checkout, or one is running that cannot be looked at. One that has
    ended does not count, even while its parent has yet to notice."""
    inside = [os.path.realpath(repo), os.path.realpath(git_dir)]
    try:
        pids = [name for name in os.listdir(proc) if name.isdecimal()]
    except OSError:
        return True
    for pid in pids:
        try:
            name = (Path(proc) / pid / "comm").read_text().strip()
            if name != "git" and not name.startswith("git-"):
                continue
            where = os.readlink(Path(proc) / pid / "cwd")
        except (FileNotFoundError, ProcessLookupError):
            continue                                            # it ended while we looked
        except OSError:
            try:
                if (Path(proc) / pid / "stat").read_text().rpartition(")")[2].split()[0] in ("Z", "X"):
                    continue
            except (OSError, IndexError):
                pass
            return True
        if any(where == folder or where.startswith(folder + "/") for folder in inside):
            return True
    return False


def _tree_files(repo: str | Path, commit: str) -> dict[str, str]:
    """{path: git's id of what it holds} for every file of a commit."""
    rows = (row.split(b"\t", 1) for row in _git_bytes(repo, "ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0") if row)
    return {os.fsdecode(name): info.split()[2].decode("ascii") for info, name in rows}


def _on_disk(path: Path) -> bytes | None:
    """What a file holds as git would store it, or None when nothing is there. Raises OSError for a folder."""
    try:
        return os.fsencode(os.readlink(path)) if path.is_symlink() else path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None


def _half_moved(repo: str | Path, dirty: Iterable[str], old: Mapping[str, str], new: Mapping[str, str]) -> list[str]:
    """The files that are not explained by a move from `old` to `new` that was cut off: the person's own. Each file
    must hold what it held before or after the move, or nothing yet; one, the last being written, may be cut short."""
    own, short = [], 0
    staged = {}
    for row in _git_bytes(repo, "ls-files", "-s", "-z").split(b"\0"):
        if row:
            info, name = row.split(b"\t", 1)
            staged[os.fsdecode(name)] = info.split()[1].decode("ascii")
    for name in sorted({*dirty, *(new.keys() - old.keys())}):
        sides = (old.get(name), new.get(name))
        data = _on_disk(Path(repo) / name)
        if sides[0] == sides[1] or staged.get(name) not in (None, *sides):
            own.append(name)
        elif data and hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest() not in sides:
            if short or not sides[1] or not _git_bytes(repo, "cat-file", "blob", sides[1]).startswith(data):
                own.append(name)
            short = 1
    return own


class _CutMove(NamedTuple):
    own: list[str]              # changed files the move does not explain: the person's own
    explained: list[str]        # changed files that it does
    added: list[str]            # of those, the new ones it had begun to put there


def _cut_move(repo: str | Path, dirty: Sequence[str], target: str = "") -> _CutMove | None:
    """The move that explains the most of what is changed in the checkout, or None when nothing is. git does not list
    the new files a cut off move left, as it never got to record them, so they are looked for by name."""
    old = _tree_files(repo, "HEAD")
    names = [read_update_mark(repo).get("commit", ""), target]
    names += [f"refs/{where}/{branch}" for where in ("heads", "remotes/origin") for _, branch in CHANNELS]
    names += [f"{RELEASE_REFS}/{name}" for name in _releases(repo)[:10]]
    best, seen = None, set()
    for name in filter(None, names):
        try:
            commit = _git_bytes(repo, "rev-parse", "--verify", name + "^{commit}").strip().decode("ascii")
            if commit in seen:
                continue
            seen.add(commit)
            new = _tree_files(repo, commit)
            added = [n for n in sorted(new.keys() - old.keys()) if os.path.lexists(Path(repo) / n)]
            own = _half_moved(repo, dirty, old, new) if dirty or added else []
        except OSError:
            continue
        explained = sorted({*dirty, *added} - set(own))
        if (own or explained) and (best is None or (len(own), -len(explained)) < (len(best.own), -len(best.explained))):
            best = _CutMove(own, explained, [n for n in added if n in explained])
        if best and not best.own:
            break
    return best or (_CutMove(list(dirty), [], []) if dirty else None)


def _changed_files(repo: str | Path) -> list[str]:
    return [os.fsdecode(row[3:]) for row in _git_bytes(
        repo, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=no").split(b"\0") if row]


def checkout_half_moved(repo: str | Path) -> bool:
    """True when the checkout is a mix of two versions: some of its files were left by a move that was cut off."""
    try:
        move = _cut_move(repo, _changed_files(repo))
    except (OSError, ValueError):
        return False
    return bool(move and move.explained)


def _some(names: Sequence[str]) -> str:
    return ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def mend_checkout(repo: str | Path, target: str = "", say: Callable[[str], object] = print, wait: float = 10) -> bool:
    """Undo a move of the checkout that was cut off part way, so it can be made again. True when it did.

    git leaves its lock behind and a mix of old and new files. The lock is only removed when no git is running here:
    a fetch may still be tidying up behind itself (git 2.47 does), so git gets `wait` seconds to end.
    Files are only put back when every difference is explained by the move: a personal edit is never touched."""
    try:
        git_dir = Path(os.fsdecode(_git_bytes(repo, "rev-parse", "--absolute-git-dir")).rstrip("\n"))
        locks = [git_dir / name for name in GIT_LOCKS if (git_dir / name).exists()]
        locks += [p for p in (git_dir / "refs" / "heads").glob("*.lock")]
        dirty = _changed_files(repo)
        move = _cut_move(repo, dirty, target)
        if not locks and not move:
            return False
        end = time.monotonic() + wait
        while (busy := git_at_work(repo, git_dir)) and time.monotonic() < end:
            time.sleep(0.1)
        if busy:
            if locks:
                say("Another git program is working in the checkout. Wait for it to finish, then try again.")
            return False
        dirty = _changed_files(repo)                            # as it is now that no git is at work
        move = _cut_move(repo, dirty, target)
        for lock in locks:
            lock.unlink(missing_ok=True)
        if move and move.own:
            if locks or move.explained:
                say("An earlier update was cut off. These files are changed in a way the update does not explain, so "
                    "everything was left alone: " + _some(move.own))
            return False
        if dirty:
            with tempfile.TemporaryFile() as wanted:
                wanted.write(b"".join(os.fsencode(name) + b"\0" for name in dirty))
                wanted.seek(0)
                _git_bytes(repo, "restore", "--source=HEAD", "--staged", "--worktree", "--pathspec-from-file=-",
                           "--pathspec-file-nul", stdin=wanted, timeout=300)
        for name in move.added if move else ():
            (Path(repo) / name).unlink(missing_ok=True)
    except (OSError, ValueError):
        return False
    say("An earlier update was cut off while the files were being changed. The checkout was put back as it was.")
    return True


def _in_the_way(repo: str | Path, target: str) -> list[str]:
    """Files git does not know that have the name of one the move to `target` brings. git would refuse to move."""
    try:
        return sorted(name for name in _tree_files(repo, target).keys() - _tree_files(repo, "HEAD").keys()
                      if os.path.lexists(Path(repo) / name))
    except OSError:
        return []


def _clean_update_checkout(repo: str | Path, target: str = "") -> bool:
    """Ops runs from the checkout. A fast-forward can leave unrelated tracked edits in place. With `target`, what an
    interrupted move to it left behind is cleared first."""
    if target:
        mend_checkout(repo, target)
    rc, changed, _ = _run_text(["git", "status", "--porcelain", "--untracked-files=no"],
                               cwd=repo, timeout=30)
    if rc:
        print("Could not verify the checkout. Nothing was installed.")
        return False
    if changed.strip():
        print("The checkout has local changes, so nothing was installed. "
              "Put them aside (git stash -u, which takes new files too) or commit them, then run: aiov2_ctl --update")
        return False
    if target and (names := _in_the_way(repo, target)):
        print(f"The update brings files with the same names as yours, so nothing was installed: {_some(names)}. "
              "Move or rename yours, then run: aiov2_ctl --update")
        return False
    return True


def _update_self_locked(repo: str, branch: str, confirmed: bool, expected_target: str | None = None) -> int:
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
    release = release_name(repo, branch, target)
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
                if not _clean_update_checkout(repo, target):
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
                if not release_matches(repo, branch, commit):
                    return 1
            choose = not confirmed and not pulled and sys.stdin.isatty() and nothing_chosen_yet(load_install_meta())
            if not confirmed and not choose:
                if not sys.stdin.isatty():
                    print(f"Finish the update with: {later}")
                    return 1
                resp = input("\nRun the installer now, as root, to finish the update? [y/N]: ")
                if resp.strip().lower() not in ("y", "yes"):
                    print(f"Left as it is. Finish it later with: {later.replace(' --yes', '')}")
                    return 0
            if commit and not release_starts(repo, branch, commit):
                return 1
            report_and_disable_mesh_autostart_if_default("Meshtastic boot config status:")
            code = finish_update(two_steps=pulled, commit=commit, choose=choose)
            if code == 0:
                clear_update_mark(repo)
            return code
        forget_old_refusal(target)
        print("Already up to date.")
        if notice := meshtastic_repo_notice():
            print(notice)
        return 0

    print(update_summary_line(len(changelog_lines(records)), pretty_date(records[0]["date"]), release))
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
    if not release_matches(repo, branch, commit):
        return 1

    if not confirmed:
        if not sys.stdin.isatty():
            print("\nNot interactive. Re-run with --yes to apply these changes as root.")
            return 1
        resp = input("\nThis will run the new code as root to install it. Continue? [y/N]: ")
        if resp.strip().lower() not in ("y", "yes"):
            print("Update cancelled.")
            return 0
    if not release_starts(repo, branch, commit):
        return 1

    # Move the checkout to exactly that commit, with the objects already fetched, so there is no second
    # network step. A fast-forward only: if the checkout has gone its own way or carries local changes, refuse
    # and leave it exactly as it is. Never reset, clean or overwrite the user's checkout.
    if not _clean_update_checkout(repo, commit):
        return 1
    if _run_text(["git", "merge-base", "--is-ancestor", "HEAD", commit], cwd=repo, timeout=60)[0]:
        print("The checkout could not be fast-forwarded to the reviewed commit, so nothing was changed. "
              "It has local commits of its own. Sort those out, then run: aiov2_ctl --update")
        return 1
    print("\nMoving the checkout to the reviewed commit…\n")
    write_update_mark(repo, commit, release)
    if not run_cmd(["git", "merge", "--ff-only", commit], cwd=repo):
        # The note stays: the move may have stopped half way, and until it is made the update is not finished.
        print("The checkout could not be moved to the reviewed commit, so nothing was installed. "
              "git's own message is above. Sort that out, then run: aiov2_ctl --update")
        return 1

    rc, head, _ = _run_text(["git", "rev-parse", "--verify", "HEAD^{commit}"], cwd=repo, timeout=5)
    if rc or head.strip() != commit:
        print("Could not confirm the reviewed commit in the checkout. Nothing was installed.")
        return 1
    if not _clean_update_checkout(repo):
        return 1

    print("\nReinstalling updated version…\n")

    report_and_disable_mesh_autostart_if_default("Meshtastic boot config status:")

    # Root is only used for the install; the user has just reviewed the changes.
    code = finish_update(two_steps=True, commit=commit)
    if code == 0:
        clear_update_mark(repo)
    return code


def check_update_interactive() -> int:
    """Check for updates, show diff, and prompt user to update."""
    from .cli import draw_header
    draw_header("Checking for updates")

    meta = load_install_meta()
    if not isinstance(meta, dict) or "repo_path" not in meta:
        print("No install metadata found.")
        print("Reinstall from the original git checkout.")
        return 1

    repo = _checkout_directory(meta["repo_path"])
    if not repo:
        print("Source repo not found or invalid.")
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
        records = changelog_records(checked_output(
            [*CHANGELOG_LOG, f"HEAD..{target}"], cwd=repo, timeout=10))
    except Exception:
        print("Could not determine update status.")
        return 1

    if not records:
        print("Already up to date.")
        return 0

    print(update_summary_line(len(changelog_lines(records)), pretty_date(records[0]["date"]),
                              release_name(repo, branch, target)))
    titles = change_titles(records)
    if titles:
        print("\nWhat is in this update:")
        for title in titles:
            print(f"  {title}")
    link = repo_changes_link(repo, target)
    if link:
        print(f"\nView the changes in the repository:\n  {link}")

    try:
        response = input("\nUpdate now? [Y/n]: ").strip().lower()
    except EOFError:                                            # nobody is there to answer
        response = "n"

    if response in ("", "y", "yes"):
        print("\nStarting update...\n")
        return update_self(confirmed=True, expected_target=target)
    else:
        print("\nUpdate cancelled.")
        return 0


def check_update_available(repo: str) -> bool:
    """Quick check if updates are available (used by GUI)."""
    try:
        branch = update_branch(load_install_meta(), get_git_branch(repo) if repo else None)

        if not repo:
            return False
        target = fetch_update_target(repo, branch, timeout=5)
        incoming = checked_output(
            ["git", "rev-list", "--max-count=1", f"HEAD..{target}"],
            cwd=repo, timeout=5,
        )
        return bool(incoming.strip())
    except Exception:
        return False
