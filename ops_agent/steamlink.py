"""Steam Link / game streaming detection and the stronger Wi-Fi nudge.

Pure helpers: every input is injected (process names, UDP sockets, rail and card state) so tests need no kit.
The game side (Proton, Steam setup) lives in the ace-os repo, docs/python-and-gaming.md; this module only
detects streaming and decides whether to suggest powering the stronger USB-rail Wi-Fi card.
"""

STREAM_PROCESSES = ("steamlink", "steam-link", "streaming_client", "streaming_clien", "steamremoteplay")
# Steam Remote Play / In-Home Streaming UDP ports.
STREAM_UDP_PORTS = frozenset({27031, 27036})


def process_streaming(names):
    """True when any running process name looks like Steam Link or a Steam streaming client."""
    for name in names or ():
        low = str(name or "").strip().lower()
        if low in STREAM_PROCESSES:
            return True
    return False


def udp_streaming(ports):
    """True when any open UDP local port is a Steam streaming port."""
    for port in ports or ():
        try:
            if int(port) in STREAM_UDP_PORTS:
                return True
        except (TypeError, ValueError):
            continue
    return False


def streaming_active(process_names=(), udp_ports=()):
    return process_streaming(process_names) or udp_streaming(udp_ports)


def parse_proc_udp(text, connected_only=False):
    """Local ports from the text of /proc/net/udp (or udp6)."""
    ports = []
    for line in (text or "").splitlines()[1:]:
        parts = line.split()
        # A listening discovery socket can belong to idle desktop Steam.
        if connected_only and (len(parts) < 4 or parts[3] != "01"):
            continue
        if len(parts) > 1 and ":" in parts[1]:
            try:
                ports.append(int(parts[1].rsplit(":", 1)[1], 16))
            except ValueError:
                pass
    return ports


def should_suggest_wifi(streaming, strong_card_present, rail_on):
    """Suggest powering the stronger Wi-Fi only when streaming, the card is fitted, and its rail is off."""
    return bool(streaming and strong_card_present and not rail_on)


def read_process_names(proc="/proc"):
    """Read process names, disambiguating only the native Pi client's generic shell name."""
    import os
    data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    native = os.path.join(data, "SteamLink", "bin", "shell")
    names = []
    try:
        for pid in os.listdir(proc):
            if pid.isdigit():
                try:
                    with open(os.path.join(proc, pid, "comm"), errors="replace") as fh:
                        name = fh.read().strip()
                    # The Pi launcher ends with exec shell. Compare file identities
                    # without reading command lines or returning executable paths.
                    if name == "shell" and os.path.isabs(native) and os.path.isfile(native):
                        try:
                            if os.path.samefile(native, os.path.join(proc, pid, "exe")):
                                name = "steamlink"
                        except OSError:
                            pass  # process exited or the executable is inaccessible
                    names.append(name)
                except OSError:
                    pass
    except OSError:
        return []
    return names


def read_udp_ports(paths=("/proc/net/udp", "/proc/net/udp6")):
    ports = []
    for path in paths:
        try:
            with open(path) as fh:
                ports.extend(parse_proc_udp(fh.read(), connected_only=True))
        except OSError:
            pass
    return ports
