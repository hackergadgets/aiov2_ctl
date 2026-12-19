from typing import TypedDict
import sys
import subprocess
from .common import call_command
from .config import load_config, read_boot_flag, save_config


def apply_mesh_on_boot(enabled: bool, update_config: bool = True, announce: bool = True) -> bool:
    from .gpio import GpioController
    if update_config:
        config = load_config()
        config["mesh_on_boot"] = bool(enabled)
        if not save_config(config):
            if announce:
                print("Could not save the Meshtastic boot setting.", file=sys.stderr)
            return False

    action = ["enable"] if enabled else ["disable", "--now"]
    status = call_command(
        ["sudo", "-n", "systemctl", *action, "meshtasticd"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    # Read the service's state back rather than trust the call: a sudo -n that could not get root, or a systemd
    # that refused, would otherwise be announced as a change that never happened (#267).
    observed = GpioController._service_enabled("meshtasticd")
    took = status == 0 and observed is bool(enabled)
    if announce:
        if observed is None:
            print("Could not verify Meshtastic autostart. Check systemctl is-enabled meshtasticd.")
        elif took and enabled:
            print("Meshtastic will start on boot.")
        elif took:
            print("Meshtastic will not start on boot (LORA controls startup).")
        else:
            print(f"Meshtastic autostart was not changed (needs root, or systemd refused). "
                  f"Try: sudo systemctl {' '.join(action)} meshtasticd")
    return took

def disable_mesh_autostart_if_default(announce: bool = True) -> bool:
    from .gpio import GpioController
    config = load_config()
    enabled = read_boot_flag(config, "mesh_on_boot")
    if enabled is None:
        if announce:
            print("Invalid mesh_on_boot setting. Leaving Meshtastic unchanged.", file=sys.stderr)
        return False
    if enabled:
        return False
    if not GpioController._service_enabled("meshtasticd"):
        return False
    # Only report it as disabled if reading the state back confirms it (#267): a sudo -n with no root leaves it
    # enabled, and claiming otherwise would be wrong.
    return apply_mesh_on_boot(False, update_config=False, announce=announce)


class MeshBootStatus(TypedDict):
    """An invalid preference and an unavailable systemd reading are independent."""

    config_enabled: bool | None
    service_enabled: bool | None


def get_mesh_on_boot_status() -> MeshBootStatus:
    from .gpio import GpioController
    config = load_config()
    config_enabled = read_boot_flag(config, "mesh_on_boot")
    service_enabled = GpioController._service_enabled("meshtasticd")
    return {
        "config_enabled": config_enabled,
        "service_enabled": service_enabled,
    }

def format_mesh_on_boot_status(status: MeshBootStatus) -> str:
    config_state = "on" if status["config_enabled"] else "off"
    service_state = "enabled" if status["service_enabled"] else "disabled"
    if status["service_enabled"] is None:
        service_state = "unknown"
    if status["config_enabled"] is None:
        config_state = "invalid"
        mode = "set mesh_on_boot to true or false"
    elif status["config_enabled"]:
        mode = "override enabled"
    else:
        mode = "default (LORA controls startup)"
    return f"Meshtastic autostart: {service_state} | mesh_on_boot: {config_state} ({mode})"

def print_mesh_on_boot_status() -> None:
    print(format_mesh_on_boot_status(get_mesh_on_boot_status()))

def report_and_disable_mesh_autostart_if_default(context_label: str | None = None) -> bool:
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

def print_mesh_on_boot_status_hint(context_label: str | None = None) -> None:
    if context_label:
        print(f"\n{context_label}")
    else:
        print("\nMeshtastic boot config status:")
    print_mesh_on_boot_status()
    print("Override: aiov2_ctl --mesh-on-boot")


# ==============================
# How often the tray asks systemd about a service
# ==============================
# The tray used to ask "is readsb running?" on every one second tick. Each
# ask is a new process (and, when the answer was no, a sudo line in the
# journal), all to redraw a status line that changes a few times a day.
# Ten seconds is plenty for a status line.
SERVICE_CHECK_INTERVAL_S = 10


def service_check_due(rail_on: bool, visible: bool, last_asked: float | None, now: float,
                      forced: bool = False, interval: float = SERVICE_CHECK_INTERVAL_S) -> bool:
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
