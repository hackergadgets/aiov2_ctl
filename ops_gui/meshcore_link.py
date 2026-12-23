"""
MeshCore in the LoRa tab: MeshCore's engine (ops_agent.meshcore_engine) dressed in the shape the mesh hub, the
LoRa worker and the LoRa tab already use for Meshtastic (active, connection_status, connect, close, snapshot,
refresh_nodes, send_message, get_status).

Nothing here touches Qt. connect() and close() run the MeshSwitch, so they are called from a worker thread only,
never the Qt event thread. Sending goes through the engine, which refuses until allow_sending is set: the tab sets
it from its own Allow sending switch, and it starts off.
"""
import copy
import threading
from datetime import datetime

from ops_agent import lora, meshcore_engine

MESHCORE_FLAG = "meshcore"           # settings key: True puts MeshCore on the radio, otherwise Meshtastic
ENGINE_FLAG = "meshcore_engine"      # Settings gate (#468): True offers MeshCore as a choice at all
SEND_FLAG = "meshcore_send"          # Settings gate: True lets the MeshCore engine transmit (else listen only)
PUBLIC = "mc:public"


def _flag_on(win, key):
    flag = getattr(win, "flag", None)
    try:
        return callable(flag) and flag(key) is True
    except Exception:
        return False


def meshcore_offered(win):
    """Whether MeshCore is offered as a mesh engine at all (the meshcore_engine Settings gate, #468).
    Off keeps the LoRa tab on Meshtastic only, so nothing changes until it is switched on."""
    return _flag_on(win, ENGINE_FLAG)


def meshcore_send_allowed(win):
    """Whether the MeshCore engine may transmit (the meshcore_send Settings gate). Off is listen only."""
    return _flag_on(win, SEND_FLAG)


def use_meshcore(win):
    """Whether the reader chose MeshCore. Needs both the engine gate (meshcore_engine, so MeshCore is offered)
    and the in-tab selection (MESHCORE_FLAG). Off (Meshtastic) unless both are set to True."""
    return meshcore_offered(win) and _flag_on(win, MESHCORE_FLAG)


OUTSIDE_OWNERS = {"meshcore": "MeshCore", "reticulum": "Reticulum", "none": "nothing managed by this app"}


def radio_owner(run=None):
    """Who the controller says the LoRa radio belongs to: 'meshtastic', 'meshcore', 'reticulum' or 'none'.
    Read only. 'meshtastic' whenever it cannot be told (an older controller, or no answer), which is how the
    app behaved before the setting existed."""
    import re
    import subprocess
    try:
        r = (run or subprocess.run)(["aiov2_ctl", "--lora-owner", "status"], text=True, capture_output=True,
                                    timeout=10)
        m = re.match(r"LoRa radio belongs to: .*\((meshtastic|meshcore|reticulum|none)\)\s*$",
                     (r.stdout or "").splitlines()[0] if r.stdout else "")
    except Exception:
        return "meshtastic"
    return m.group(1) if m else "meshtastic"


def outside_owner_hint(owner):
    """What the LoRa tab says in place of a Meshtastic view when the radio belongs to something else, or ""."""
    if owner not in OUTSIDE_OWNERS:
        return ""
    return (f"The LoRa radio is set to belong to {OUTSIDE_OWNERS[owner]}, so Meshtastic is left off. "
            "Change it in Settings, LoRa, Radio owner, or run: aiov2_ctl --lora-owner meshtastic")


def owner_text(mesh):
    """The radio owner line for the LoRa tab."""
    return "Radio owned by: " + {"meshcore": "MeshCore", "meshtastic": "Meshtastic"}.get(mesh, "nobody")


def length_reason(text):
    """Why a MeshCore message cannot go, or "" when it fits in one message."""
    try:
        meshcore_engine.text_ok(text)
    except ValueError:
        if (text or "").strip():
            return f"Too long for MeshCore ({len(text.strip().encode('utf-8'))} of {meshcore_engine.MAX_TEXT} bytes)."
    return ""


def _clock(t):
    try:
        return datetime.fromtimestamp(float(t)).strftime("%H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def node_info(nodes):
    """MeshCore peers as the node records the LoRa tab reads (user.longName, lastHeard, snr, hopsAway, position)."""
    out = {}
    for n in nodes or []:
        if not isinstance(n, dict) or not n.get("id"):
            continue
        info = {"user": {"longName": str(n.get("name") or n["id"]), "role": n.get("kind")},
                "lastHeard": n.get("last"), "snr": n.get("snr"), "hopsAway": n.get("hops")}
        if n.get("lat") is not None and n.get("lon") is not None:
            info["position"] = {"latitude": n["lat"], "longitude": n["lon"]}
        out[str(n["id"])] = info
    return out


def activities(messages, nodes=None, pending=None):
    """Heard messages, oldest first, as the activity entries the Messages view and notifications read."""
    names = {k: v["user"]["longName"] for k, v in (nodes or {}).items()}
    out = []
    for m in messages or []:
        sender = str(m.get("from") or "")
        out.append({"kind": "text", "time": _clock(m.get("t")), "stamp": m.get("t"), "channel": m.get("thread"),
                    "from": names.get("mc:" + sender) or names.get(sender) or sender or "Unknown",
                    "from_id": sender, "summary": m.get("text", ""), "rx_snr": m.get("snr"),
                    "packet_id": m.get("id"), "sent": False})
    for p in pending or []:
        out.append({"kind": "text", "time": "", "channel": p.get("thread"), "from": "Me", "summary": p.get("text", ""),
                    "packet_id": p.get("id"), "sent": True, "delivery": {"state": p.get("status", "sending")}})
    return out


def channels(threads, selected):
    """The "Send on" list: MeshCore channels, public first, the selected one always present."""
    out = [{"index": PUBLIC, "name": "Public", "primary": True}]
    for t in threads or []:
        if isinstance(t, dict) and t.get("id") and t["id"] != PUBLIC and t.get("kind") != "dm":
            out.append({"index": t["id"], "name": t.get("name") or t["id"]})
    if selected not in [c["index"] for c in out]:
        out.append({"index": selected, "name": selected})
    return out


class MeshCoreLink:
    """One MeshCore session through a MeshSwitch, looking like the Meshtastic engine to the hub and the tab."""

    mesh = "meshcore"

    def __init__(self, switch):
        self.switch = switch
        self.engine = None
        self.connection_status = "Not started"
        self.selected = PUBLIC
        self.allow_sending = False
        self.sent = []                        # our own sends this session, shown in the feed
        self._lock = threading.Lock()
        # What Home, the radar and the other pages read between polls, under the Meshtastic engine's names.
        self.lock = threading.Lock()
        self.node_info, self.last_rx_time, self.proximity_radius_km = {}, None, 1.0

    # --- lifecycle (worker thread only) ---------------------------------------------------------------------
    @property
    def active(self):
        e = self.engine
        return bool(e is not None and e.active and self.switch.engine is e)

    def connect(self):
        self.switch._meshcore_used = True
        ok, message = self.switch.switch("meshcore")
        self.engine = self.switch.engine if ok else None
        self.connection_status = "Connected" if ok else message
        if self.engine is not None:
            self.engine.allow_sending = self.allow_sending
        return ok

    def close(self):
        """Let go of the radio, but only if it is still this session's: an old link closed late must not stop a
        newer one. meshtasticd is left stopped; the Meshtastic path starts it again (prepare_meshtastic)."""
        e, self.engine = self.engine, None
        if e is None:
            return
        with self.switch.mutex:
            if self.switch.engine is e:
                self.switch._stop_meshcore()
                self.switch.mesh = "off"
            else:
                e.close()
        self.connection_status = "Stopped"

    def _on_lost(self):
        self.close()

    def refresh_nodes(self):
        """The engine's own thread polls the radio; nothing to do here."""

    # --- what the tab reads ---------------------------------------------------------------------------------
    def set_allow_sending(self, on):
        self.allow_sending = bool(on)
        if self.engine is not None:
            self.engine.allow_sending = self.allow_sending

    def snapshot(self):
        e = self.engine
        nodes = node_info(e.nodes() if e is not None else [])
        with self._lock:
            sent = list(self.sent)
        messages = list(e.messages) if e is not None else []
        acts = activities(messages, nodes, sent)
        with self.lock:
            self.node_info = nodes
            self.last_rx_time = max((t for t in [m.get("t") for m in messages] +
                                     [n["lastHeard"] for n in nodes.values()] if t is not None), default=None)
        return {"mesh": self.mesh, "active": self.active, "connection_status": self.connection_status,
                "activities": acts, "chat": acts, "node_info": nodes, "self_id": None,
                "selected_channel": self.selected,
                "configured_channels": channels(e.threads_list() if e is not None else [], self.selected),
                "active_channels": [], "node_series": {}, "recent_alerts": [], "last_tx_status": "",
                "proximity_radius_km": self.proximity_radius_km}

    def held_readings(self, *, include_nodes=True):
        """What the last poll left here, for the pages that must not touch the radio."""
        with self.lock:
            return {"active": self.active, "connection_status": self.connection_status,
                    "last_rx_time": self.last_rx_time, "self_id": None, "last_tx_time": None,
                    "node_info": copy.deepcopy(self.node_info) if include_nodes else {}, "recent_alerts": []}

    stale_nodes = lora.LoRa.stale_nodes      # it only reads node_info, which has the same shape here

    def get_status(self):
        return f"MeshCore: {self.connection_status}" + ("" if self.active else " (not on the air)")

    def send_message(self, text, channel_index=None, want_ack=False, **_):
        """Queue one message; False (never an exception) when it cannot go, so the worker always answers."""
        e = self.engine
        if e is None:
            return False
        e.allow_sending = self.allow_sending
        try:
            pid = e.send_message(text, channel_index if channel_index is not None else self.selected)
        except (PermissionError, ValueError):
            return False
        with self._lock:
            self.sent.append({"id": pid, "thread": channel_index or self.selected,
                              "text": meshcore_engine.text_ok(text), "status": "sent"})
            del self.sent[:-50]
        return True

    def set_selected_channel(self, channel):
        if channel:
            self.selected = str(channel)

    def update_proximity(self, *_):
        pass

    def adjust_proximity_radius(self, step):
        radii = lora.PROXIMITY_RADII_KM
        at = radii.index(self.proximity_radius_km) + step
        self.proximity_radius_km = radii[max(0, min(len(radii) - 1, at))]
        return self.proximity_radius_km

    def jump_to_best_channel(self):
        self.selected = PUBLIC

    def toggle_auto_follow_channel(self):
        pass

    def toggle_channel_lock(self):
        pass


def prepare_meshtastic(switch):
    """Before the Meshtastic path: if MeshCore has had the radio, hand it back and start meshtasticd again.
    A switch that never ran MeshCore is left alone, so with MeshCore off nothing changes."""
    if switch is not None and (switch.mesh == "meshcore" or getattr(switch, "_meshcore_used", False)):
        ok, _ = switch.switch("meshtastic")
        if ok:
            switch._meshcore_used = False
        return ok
    return True
