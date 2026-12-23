"""Explicit, one-off kit setup. Only fixed controller actions may be selected by a layout."""
from contextlib import contextmanager
import os
import subprocess

from ops_agent import handoff, meshcore_engine, sensors433, txguard
from . import data

# A LoRa rail-on already starts meshtasticd in the controller. It cannot be a rail-only option.
OPTIONS = {
    "aircraft": ("aircraft", "receiver"),
    "mesh-only": ("mesh",),
    "walk-survey": ("gps",),
    "low-power": ("battery",),
}
DESCRIPTIONS = {
    "aircraft": "Power SDR and start readsb. The service will use the receiver.",
    "receiver": "Power the SDR rail only.",
    "mesh": "Power LoRa and start meshtasticd. Your configured mesh may transmit.",
    "gps": "Power GPS. Leave gpsd and the survey controls unchanged.",
    "battery": "Apply the Battery profile. Lower CPU speed and enable Wi-Fi power saving where available.",
}
TARGETS = {"aircraft": ("SDR", "readsb.service"), "receiver": ("SDR", None),
           "mesh": ("LORA", "meshtasticd.service"), "gps": ("GPS", None)}


class Refused(RuntimeError):
    pass


def _run(args, timeout=8):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                                stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refused("Controller or service check unavailable. Check Power before retrying.") from exc
    if result.returncode:
        raise Refused(f"{' '.join(args)} failed. Check the controller and permissions.")
    return result.stdout.strip()


def _status():
    result = data.fetch_snapshot(max_age=0)
    snap = result.status
    if (result.error or not isinstance(snap, dict) or snap.get("board_profile") != "v2"
            or not isinstance(snap.get("rails"), dict)):
        raise Refused("A fresh status with the supported v2 board profile is required.")
    guard = snap.get("battery_guard") or {}
    if (not isinstance(guard, dict) or not isinstance(snap.get("firmware_power"), dict)
            or guard.get("reading") is not True or guard.get("warning") != "ok"
            or guard.get("under_floor") is not False
            or (snap.get("firmware_power") or {}).get("undervoltage_now") is not False):
        raise Refused("Power readings are unsafe or unavailable. Check Power.")
    return snap


def _service(unit):
    state = _run(["systemctl", "show", "-p", "LoadState", "-p", "ActiveState", "-p", "SubState", unit]).splitlines()
    # Both supported units are daemons. An active (exited) unit is not running.
    if len(state) == 3:
        for value, substate in (("active", "running"), ("inactive", "dead")):
            if set(state) == {"LoadState=loaded", "ActiveState=" + value, "SubState=" + substate}:
                return value
    raise Refused(f"{unit} is missing, changing state or failed. Check Services.")


@contextmanager
def _reserve(rail):
    from contextlib import ExitStack
    import fcntl
    with ExitStack() as stack:
        if not stack.enter_context(handoff.radio_operation(rail)):
            raise Refused("A radio handover is in progress.")
        if rail in ("GPS", "LORA") and handoff.mode_owner() is None:
            owner = handoff.RadioOwner("kit-mode")
            try:
                owner.acquire()
            except handoff.HandoffError as exc:
                raise Refused("The Ops app has the radios. Apply this mode in its Settings, or close the app first.") from exc
            stack.callback(owner.release)
        if rail in ("SDR", "LORA"):
            lock = meshcore_engine.RadioLock(sensors433._lock_path() if rail == "SDR" else None)
            if not lock.take():
                raise Refused(f"{rail} is busy or unavailable.")
            stack.callback(lock.drop)
        if rail == "LORA":
            # Lock the existing directory even before the first silence marker is created.
            try:
                fd = os.open(os.path.dirname(txguard.RADIO_SILENCE_PATH),
                             os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                stack.callback(os.close, fd)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise Refused("Radio silence lock unavailable. Leave mesh setup to the controller.") from exc
            if txguard.radio_silenced():
                raise Refused("Radio silence is active or cannot be verified.")
        yield


def _idle(rail):
    if rail == "LORA" and txguard.radio_silenced():
        raise Refused("Radio silence is active or cannot be verified.")
    if rail != "SDR":
        return
    names = _run(["ps", "-eo", "comm="])
    if not names:
        raise Refused("Could not check radio users.")
    if (sensors433.detect_conflicts(names)
            or set(names.splitlines()) & {"satdump", "rtl_433", "rtl_power", "welle-cli", "dablin"}):
        raise Refused("Something is using the SDR and was left running. Free it with aiov2_ctl --sdr-owner app, or stop it on the SDR tab.")


def apply(action):
    """Never switch a rail off, stop a service, change boot settings or retry uncertain writes."""
    if action == "battery":
        with _reserve("SDR"):
            _status()
            _idle("SDR")
            _run(["sudo", "-n", "aiov2_ctl", "--power-profile", "battery"], timeout=40)
            if "Profile: battery" not in _run(["aiov2_ctl", "--power-profile", "status"]).splitlines():
                raise Refused("Could not verify the Battery profile.")
        return
    rail, service = TARGETS[action]
    with _reserve(rail):
        status = _status()
        if rail == "LORA" and status.get("kit_mode_silence_lock") is not True:
            raise Refused("Update the controller before applying Mesh only.")
        state = status["rails"].get(rail)
        if state not in ("on", "off"):
            raise Refused(f"Unknown {rail} rail state.")
        running = service and _service(service) == "active"
        if running and state != "on":
            raise Refused(f"{service} is active with the rail off. Check Services.")
        if state == "off":
            _idle(rail)
            _run(["aiov2_ctl", rail, "on"], timeout=45)
            if _status()["rails"].get(rail) != "on":
                raise Refused(f"Could not verify {rail} power.")
        if service:
            if not running and not (rail == "LORA" and state == "off"):
                _idle(rail)
                if _status()["rails"].get(rail) != "on" or _service(service) != "inactive":
                    raise Refused("Rail or service state changed. Check Power.")
                _run(["sudo", "-n", "systemctl", "start", service], timeout=45)
            if _service(service) != "active" or _status()["rails"].get(rail) != "on":
                raise Refused(f"Could not verify {service} and {rail} power.")
