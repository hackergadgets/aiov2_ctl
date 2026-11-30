import json
import os
from datetime import datetime


PREFERENCES_DIR = os.path.expanduser("~/.config/ops-agent")
PREFERENCES_PATH = os.path.join(PREFERENCES_DIR, "preferences.json")
EXPORTS_DIR = os.path.join(PREFERENCES_DIR, "exports")


# Preference groups we read as nested dicts. A key holding the wrong kind of
# value (ui set to null, say) is dropped on load so a .get(..., {}) default
# stands in rather than None reaching .get(). Unknown keys are kept untouched.
_DICT_KEYS = ("ui", "lora")


def coerce_preferences(data):
    """Return a clean copy: nested preference groups forced to dicts, a bad
    individual value dropped, every other key kept. Not a dict in, empty out."""
    if not isinstance(data, dict):
        return {}
    clean = {}
    for key, value in data.items():
        if key in _DICT_KEYS and not isinstance(value, dict):
            continue
        clean[key] = value
    return clean


def _last_good_path():
    return PREFERENCES_PATH + ".last-good"


def _corrupt_path():
    return PREFERENCES_PATH + ".corrupt"


def _keep_last_good():
    try:
        import shutil
        shutil.copy2(PREFERENCES_PATH, _last_good_path())
    except OSError:
        pass


def load_preferences():
    try:
        with open(PREFERENCES_PATH, "r", encoding="utf-8") as handle:
            raw = handle.read()
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        # Will not parse: keep the damaged original aside and recover from the
        # last-good copy rather than emptying it, so the next save does not
        # overwrite what could be salvaged.
        try:
            with open(_corrupt_path(), "w", encoding="utf-8") as handle:
                handle.write(raw)
        except OSError:
            pass
        try:
            with open(_last_good_path(), "r", encoding="utf-8") as handle:
                return coerce_preferences(json.load(handle))
        except (OSError, json.JSONDecodeError):
            return {}
    _keep_last_good()
    return coerce_preferences(data)


def save_preferences(data):
    if not isinstance(data, dict):
        return False
    try:
        os.makedirs(PREFERENCES_DIR, exist_ok=True)
        tmp = PREFERENCES_PATH + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp, PREFERENCES_PATH)
        _keep_last_good()
        return True
    except OSError:
        return False


def _private_new_file(folder, stem, suffix=".json", tries=1000):
    """Open a new file in `folder` that no one else can read (0600), never one that already exists: the first
    free name of stem+suffix, stem-1+suffix, ... Returns (path, file descriptor)."""
    for n in range(tries):
        path = os.path.join(folder, f"{stem}-{n}{suffix}" if n else f"{stem}{suffix}")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        os.fchmod(fd, 0o600)
        return path, fd
    raise FileExistsError(folder)


def export_telemetry_snapshot(snapshot, local_position=None, folder=None):
    """Write the mesh snapshot to a new JSON file, private to this user, and return its path (None on failure).
    The folder is made 0700 if it is created here; an existing folder is left as it is."""
    if not isinstance(snapshot, dict):
        return None

    payload = {
        "exported_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        "local_position": local_position if isinstance(local_position, dict) else None,
        "telemetry": snapshot,
    }
    folder = folder or EXPORTS_DIR
    stem = f"mesh-telemetry-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"

    try:
        if not os.path.isdir(folder):
            os.makedirs(folder, mode=0o700, exist_ok=True)
            os.chmod(folder, 0o700)
        path, fd = _private_new_file(folder, stem)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
    except OSError:
        return None

    return path
