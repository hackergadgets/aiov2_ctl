import json
import os
import sys
import tempfile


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


def load_install_meta():
    try:
        with open(INSTALL_META_PATH) as f:
            return json.load(f)
    except Exception:
        return None

def load_config():
    config = {}
    for path in (CONFIG_PATH, USER_CONFIG_PATH):
        try:
            with open(path) as f:
                config.update(json.load(f))
        except Exception:
            continue
    return config


def load_system_config():
    try:
        with open(CONFIG_PATH) as f:
            return json.load(f)
    except Exception:
        return {}

def _atomic_write_json(path, config):
    """Write config to path atomically: a unique sibling temp, flushed and fsynced,
    then renamed over the destination. The old file survives a crash or a full disk,
    and a failed temp is removed. Keeps the destination's permissions if it exists."""
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=os.path.basename(path) + ".", suffix=".tmp")
    try:
        try:
            mode = os.stat(path).st_mode
        except FileNotFoundError:
            mode = None
        with os.fdopen(fd, "w") as f:
            json.dump(config, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_config(config):
    try:
        _atomic_write_json(CONFIG_PATH, config)
        return True
    except PermissionError:
        pass
    except OSError:
        return False

    print(
        f"Warning: could not write {CONFIG_PATH} (permission denied).\n"
        f"Saved to {USER_CONFIG_PATH} instead. The boot service only reads the "
        "system config, so boot settings saved this way will NOT apply at boot. "
        "Re-run with sudo to fix.",
        file=sys.stderr,
    )
    try:
        _atomic_write_json(USER_CONFIG_PATH, config)
        return True
    except OSError:
        return False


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

    config = load_config()
    rails = _rails_on_boot_from_config(config)
    rails[feature] = bool(enabled)
    config["rails_on_boot"] = rails
    save_config(config)
    return True


def print_rails_on_boot_status():
    rails = get_rails_on_boot_config(system_only=True)
    print("GPIO rails on boot:")
    for feature in GPIO_MAP:
        state = "ON" if rails.get(feature, False) else "OFF"
        print(f"  {feature:<5}: {state}")


def read_boot_rail_config():
    """Validate the system rail settings before any writes. A missing file uses the installation defaults."""
    try:
        with open(CONFIG_PATH) as f:
            config = json.load(f)
    except FileNotFoundError:
        config = {}
    if not isinstance(config, dict):
        raise ValueError("system config must be a JSON object")
    rails = config.get("rails_on_boot", {})
    if not isinstance(rails, dict):
        raise ValueError("rails_on_boot must be a JSON object")
    if set(rails) - GPIO_MAP.keys():
        raise ValueError("rails_on_boot contains an unknown rail")
    if any(type(state) is not bool for state in rails.values()):
        raise ValueError("rail states must be JSON booleans")
    return _rails_on_boot_from_config(config)


# ==============================
# Configuration
# ==============================
GPIO_MAP = {
    "GPS": 27,
    "LORA": 16,
    "SDR": 7,
    "USB": 23,
}

# If pinctrl reports level "--" (not driven), fall back to a boot default.
# Keep this per-pin; do NOT infer state using "no pu" globally.
BOOT_DEFAULTS = {
    7: True,
    16: False,
    23: False,
    27: False,
}

FEATURE_META = {
    "GPS":  {"device": "/dev/ttyAMA0", "type": "serial"},
    "LORA": {"type": "spi"},
    "SDR":  {"type": "usb"},
    "USB":  {"type": "usb"},
}

BATTERY_SUPPLY = "axp20x-battery"
AC_SUPPLY = "axp22x-ac"
