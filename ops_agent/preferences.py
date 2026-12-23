import fcntl
import json
import math
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime

from .persistence import (atomic_write_bytes, atomic_write_text, ensure_directory, file_matches_text,
                          regular_file_opener, sync_directory)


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


def apply_lora_view(lora_prefs, engine, widget):
    """Lay a saved LoRa view (the "lora" preference group) back over a running engine and its widget. Pulled out
    of ui.OpsApp._apply_lora_preferences so the restore rules can be tested without Textual: the logic is
    unchanged. `engine` is the LoRa engine (or None) and `widget` the LoRa widget (or None); each is left alone if
    absent, and only the fields present in `lora_prefs` are touched. A bad radius or channel is dropped rather
    than applied, and an over-long saved history is trimmed to the newest the engine keeps."""
    lora_prefs = lora_prefs or {}
    if widget:
        view = lora_prefs.get("view_mode")
        if view in getattr(widget, "VIEW_MODES", ()):
            widget.view_mode = view
        selected_node_id = lora_prefs.get("selected_node_id")
        if selected_node_id:
            widget.selected_node_id = str(selected_node_id)
    if engine:
        selected_channel = lora_prefs.get("selected_channel")
        auto_follow_channel = lora_prefs.get("auto_follow_channel")
        channel_locked = lora_prefs.get("channel_locked")
        radius = lora_prefs.get("proximity_radius_km")
        try:
            radius = float(radius)
        except (TypeError, ValueError):
            radius = None
        with engine.lock:
            if selected_channel is not None:
                engine.selected_channel = engine._normalize_channel(selected_channel)
            if auto_follow_channel is not None:
                engine.auto_follow_channel = bool(auto_follow_channel)
            if channel_locked is not None:
                engine.channel_locked = bool(channel_locked)
            if radius is not None and radius > 0:
                engine.proximity_radius_km = radius
                engine.proximity_state = {}
            alerts = lora_prefs.get("recent_alerts")
            if isinstance(alerts, list):
                engine.recent_alerts = alerts[-engine.max_alerts:]
            checkins = lora_prefs.get("recent_checkins")
            if isinstance(checkins, list):
                engine.recent_checkins = checkins[-engine.max_checkins:]


def _last_good_path():
    return PREFERENCES_PATH + ".last-good"


def _corrupt_path():
    return PREFERENCES_PATH + ".corrupt"


def _valid_preferences(data):
    return isinstance(data, dict) and all(isinstance(data[k], dict) for k in _DICT_KEYS if k in data)


def _parse_preferences(raw):
    """Do not promote ambiguous keys or unrepresentable numbers to the recovery copy."""
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Repeated preference key")
        return result

    def finite(token):
        number = float(token)
        if not math.isfinite(number):
            raise ValueError("Non-finite preference")
        return number

    return json.loads(raw, object_pairs_hook=unique, parse_constant=finite, parse_float=finite)


def _keep_last_good(raw=None):
    """Best effort, without truncating an earlier valid recovery copy."""
    try:
        if raw is None:
            with open(PREFERENCES_PATH, "r", encoding="utf-8", opener=regular_file_opener) as handle:
                raw = handle.read()
        if not _valid_preferences(_parse_preferences(raw)):
            return False
        if file_matches_text(_last_good_path(), raw):
            return True
        atomic_write_text(_last_good_path(), raw)
        return True
    except (OSError, TypeError, ValueError, RecursionError):
        return False


def _recover_preferences():
    try:
        with open(_last_good_path(), "r", encoding="utf-8", opener=regular_file_opener) as handle:
            return coerce_preferences(_parse_preferences(handle.read()))
    except (OSError, ValueError, RecursionError):
        return {}


@contextmanager
def _preferences_lock(*, reading=False, replacing=False):
    # The parent stays stable when the JSON file is atomically replaced.
    folder = os.path.dirname(PREFERENCES_PATH) or "."
    if not reading:
        ensure_directory(folder)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        # Complete snapshots may stage independently. Merges and recovery updates
        # need an exclusive view. A busy reader can still display the primary.
        mode = fcntl.LOCK_SH if replacing else fcntl.LOCK_EX
        fcntl.flock(fd, mode | fcntl.LOCK_NB if reading else mode)
        yield
    finally:
        os.close(fd)


def load_preferences():
    # A reader may refresh the backup, but never during a writer's commit.
    try:
        with _preferences_lock(reading=True):
            return _load_preferences(refresh=True)
    except OSError:
        return _load_preferences(refresh=False)


def _load_preferences(*, refresh):
    try:
        with open(PREFERENCES_PATH, "rb", opener=regular_file_opener) as handle:
            raw_bytes = handle.read()
    except OSError:
        return _recover_preferences()
    try:
        raw = raw_bytes.decode("utf-8")
        data = _parse_preferences(raw)
    except (ValueError, RecursionError):
        data = None
    if _valid_preferences(data):
        if refresh:
            _keep_last_good(raw)
        return data
    # A damaged group need not cost the other settings or replace the last complete backup.
    if refresh:
        try:
            atomic_write_bytes(_corrupt_path(), raw_bytes)
        except OSError:
            pass
    return coerce_preferences(data) if isinstance(data, dict) else _recover_preferences()


def save_preferences(data):
    """True for durable primary preferences; recovery backup is best effort.

    False can mean directory sync failed after replacement: the visible new file is not rolled back, and
    the previous last-good copy is retained because power-loss durability could not be confirmed.
    """
    if not _valid_preferences(data):
        return False
    try:
        with _preferences_lock(replacing=True):
            _inspect_before_write()
            raw = _publish_preferences(data)
    except (OSError, TypeError, ValueError, RecursionError):
        return False
    try:
        with _preferences_lock():
            # Another snapshot may have won the race. Never put an older one back.
            if file_matches_text(PREFERENCES_PATH, raw):
                _keep_last_good(raw)
    except OSError:
        pass
    return True


def _publish_preferences(data):
    raw = json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n"
    atomic_write_text(PREFERENCES_PATH, raw)
    return raw


def _inspect_before_write():
    """Return (present, parsed data). Preserve damaged bytes before any replacement."""
    try:
        with open(PREFERENCES_PATH, "rb", opener=regular_file_opener) as handle:
            raw = handle.read()
    except FileNotFoundError:
        return False, None
    try:
        data = _parse_preferences(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        data = None
    if not _valid_preferences(data):
        atomic_write_bytes(_corrupt_path(), raw)
    return True, data


def _preferences_for_update():
    """A display fallback after a read error is not permission to overwrite the file."""
    present, data = _inspect_before_write()
    if _valid_preferences(data):
        return data
    try:
        with open(_last_good_path(), encoding="utf-8", opener=regular_file_opener) as handle:
            backup = _parse_preferences(handle.read())
    except FileNotFoundError:
        if present and not isinstance(data, dict):
            raise ValueError("no usable preferences to update")
        backup = {}
    if not _valid_preferences(backup):
        raise ValueError("invalid preferences recovery copy")
    if not isinstance(data, dict):
        return backup
    clean = coerce_preferences(data)
    # Repair only explicitly damaged groups. Absent keys may have been deleted.
    for key in _DICT_KEYS:
        if key in data and key not in clean and key in backup:
            clean[key] = backup[key]
    return clean


def update_preferences(changes):
    """Apply a small edit to the latest document, keeping other panels' settings."""
    if not _valid_preferences(changes):
        return False
    try:
        with _preferences_lock():
            data = _preferences_for_update()
            for key, value in changes.items():
                if key in _DICT_KEYS:
                    data.setdefault(key, {}).update(value)
                else:
                    data[key] = value
            _keep_last_good(_publish_preferences(data))
            return True
    except (OSError, TypeError, ValueError, RecursionError):
        return False


def _stage_private(folder, stem, text, suffix=".json", tries=1000):
    """Write `text` to a private temp file in `folder`, synced, then publish it under the first free name of
    stem+suffix, stem-1+suffix, ... in one atomic link, so a reader never sees the final name before the bytes
    are all on disk and an existing export is never overwritten. Returns the published path."""
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=f".{stem}{suffix}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        for n in range(tries):
            path = os.path.join(folder, f"{stem}-{n}{suffix}" if n else f"{stem}{suffix}")
            try:
                os.link(tmp, path)
            except FileExistsError:
                continue
            sync_directory(folder)
            return path
        raise FileExistsError(folder)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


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
    return export_private(f"mesh-telemetry-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}", payload, folder)


def export_private(stem, payload, folder=None):
    """Write `payload` as JSON to a new file only this user can read, and return its path (None on failure)."""
    folder = folder or EXPORTS_DIR
    try:
        if not os.path.isdir(folder):
            os.makedirs(folder, mode=0o700, exist_ok=True)
            os.chmod(folder, 0o700)
        text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
        return _stage_private(folder, stem, text)
    except OSError:
        return None
