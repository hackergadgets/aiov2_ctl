"""MeshCore in the LoRa tab (#468): the link the hub and tab use, with a fake MeshSwitch and engine."""
import threading

from ops_gui import mesh_hub, meshcore_link as ml


class FakeEngine:
    def __init__(self):
        self.active, self.allow_sending, self.closed, self.sent = True, False, False, []
        self.messages = [{"id": 1, "thread": "mc:public", "from": "abc", "text": "hello", "t": 1700000000,
                          "snr": 5.0}]

    def nodes(self):
        return [{"id": "mc:abc", "name": "Alice", "kind": "companion", "last": 1700000000, "snr": 5.0, "hops": 1,
                 "lat": 53.4, "lon": -1.5}]

    def threads_list(self):
        return [{"id": "mc:public", "name": "Public", "kind": "channel"}, {"id": "mc:ops", "name": "Ops",
                                                                            "kind": "channel"}]

    def send_message(self, text, channel_index=None):
        if not self.allow_sending:
            raise PermissionError("off")
        self.sent.append((text, channel_index))
        return "p1"

    def close(self):
        self.closed = True
        self.active = False


class FakeSwitch:
    def __init__(self, ok=True):
        self.ok, self.engine, self.mesh, self.calls = ok, None, "off", []
        self.mutex = threading.Lock()

    def switch(self, target):
        self.calls.append(target)
        if target == "meshcore" and self.ok:
            self.engine, self.mesh = FakeEngine(), "meshcore"
            return True, "on"
        self.mesh = target if target == "meshtastic" else "off"
        return target != "meshcore", "MeshCore did not start: no radio"

    def _stop_meshcore(self):
        if self.engine:
            self.engine.close()
        self.engine = None


def test_connect_snapshot_and_names():
    sw = FakeSwitch()
    link = ml.MeshCoreLink(sw)
    assert link.connect() and link.active
    snap = link.snapshot()
    assert snap["node_info"]["mc:abc"]["user"]["longName"] == "Alice"
    assert snap["node_info"]["mc:abc"]["position"] == {"latitude": 53.4, "longitude": -1.5}
    a = snap["activities"][0]
    assert a["from"] == "Alice" and a["summary"] == "hello" and a["kind"] == "text" and not a["sent"]
    assert [c["index"] for c in snap["configured_channels"]] == ["mc:public", "mc:ops"]
    assert "MeshCore" in link.get_status()


def test_failed_connect_keeps_reason():
    link = ml.MeshCoreLink(FakeSwitch(ok=False))
    assert not link.connect() and not link.active
    assert mesh_hub.engine_result(link)["hint"].endswith("no radio")


def test_sending_gated_by_allow_and_length():
    link = ml.MeshCoreLink(FakeSwitch())
    link.connect()
    assert link.send_message("hi") is False          # Allow sending is off
    link.set_allow_sending(True)
    assert link.send_message("hi") is True
    assert link.engine.sent == [("hi", "mc:public")]
    assert link.snapshot()["activities"][-1]["sent"]
    assert ml.length_reason("x" * 134).startswith("Too long")
    assert ml.length_reason("x" * 133) == "" and ml.length_reason("") == ""


def test_close_releases_only_its_own_engine():
    sw = FakeSwitch()
    old = ml.MeshCoreLink(sw)
    old.connect()
    new = ml.MeshCoreLink(sw)
    new.connect()                                    # the switch now holds the newer engine
    old.close()
    assert new.active and sw.mesh == "meshcore"
    new.close()
    assert sw.engine is None and sw.mesh == "off"


def test_prepare_meshtastic_only_after_meshcore():
    sw = FakeSwitch()
    assert ml.prepare_meshtastic(sw) and sw.calls == []     # MeshCore never used: nothing changes
    assert ml.prepare_meshtastic(None)
    link = ml.MeshCoreLink(sw)
    link.connect()
    link.close()
    ml.prepare_meshtastic(sw)
    assert sw.calls[-1] == "meshtastic"


def test_start_engine_meshcore_path():
    sw = FakeSwitch()
    result = mesh_hub.start_engine("on", None, sw, meshcore=True)
    assert result["lora"] is result["_engine"] and result["_engine"].mesh == "meshcore"
    # choice changed back: the MeshCore link is closed before the Meshtastic path runs
    link = result["_engine"]
    mesh_hub.start_engine("off", link, sw, meshcore=False)
    assert link.engine is None and "meshtastic" in sw.calls


def test_use_meshcore_flag():
    class W:
        def __init__(self, flags):
            self.flags = flags

        def flag(self, k):
            return self.flags.get(k)
    # Needs both the engine gate and the selection: either one off keeps Meshtastic.
    both = W({ml.ENGINE_FLAG: True, ml.MESHCORE_FLAG: True})
    assert ml.use_meshcore(both)
    assert not ml.use_meshcore(W({ml.MESHCORE_FLAG: True}))          # engine gate off
    assert not ml.use_meshcore(W({ml.ENGINE_FLAG: True}))            # not selected
    assert not ml.use_meshcore(W({}))
    assert not ml.use_meshcore(object())
    assert ml.meshcore_offered(W({ml.ENGINE_FLAG: True})) and not ml.meshcore_offered(W({}))
    assert ml.meshcore_send_allowed(W({ml.SEND_FLAG: True})) and not ml.meshcore_send_allowed(W({}))
    assert ml.owner_text("meshcore") == "Radio owned by: MeshCore" and ml.owner_text("off").endswith("nobody")


def test_conversation_choices():
    from ops_gui.lora_panel import conversation_choices

    snap = {"configured_channels": [{"index": 0, "name": "LongFast", "primary": True},
                                    {"index": 2, "name": "Ops"}],
            "chat": [{"kind": "text", "channel": 0}, {"kind": "checkin", "channel": 1},
                     {"kind": "telemetry", "channel": 3}, {"kind": "text", "channel": 1}]}
    assert conversation_choices(snap) == [(None, "All channels"), (0, "Channel 0"), (1, "Channel 1")]
    assert conversation_choices(snap, True) == [(None, "All channels"), (0, "0: LongFast (primary)"),
                                               (2, "2: Ops"), (1, "Channel 1")]
    assert conversation_choices(snap, selected=2)[-1] == (2, "2: Ops")
    assert conversation_choices({}) == [(None, "All channels")]


def test_meshcore_conversation_selection():
    from ops_gui.lora_panel import conversation_choices, conversation_selection, message_rows, chat_events

    link = ml.MeshCoreLink(FakeSwitch())
    link.connect()
    snap = link.snapshot()
    snap["chat"].append({"kind": "text", "channel": "mc:dm", "summary": "private"})
    choices = conversation_choices(snap, True)
    assert [channel for channel, _ in choices] == [None, "mc:public", "mc:ops", "mc:dm"]
    index = conversation_selection(choices, "mc:dm")
    assert [r["text"] for r in message_rows(chat_events(snap), choices[index][0])] == ["private"]
    assert conversation_selection(choices, "missing") == 0
    assert conversation_selection(choices, None) == 0
    assert conversation_selection(choices[::-1], "mc:dm") == 0


def test_conversation_sidebar_state():
    from ops_gui.lora_panel import conversation_sidebar_state

    assert conversation_sidebar_state() == (False, "Show conversations")
    assert conversation_sidebar_state(True) == (True, "Hide conversations")
    assert conversation_sidebar_state(False) == (False, "Show conversations")


def test_the_pages_fit_the_real_meshcore_session(monkeypatch):
    """Home, the radar and the other pages call the engine by Meshtastic's names. A mock has every name, so this
    uses the real link and engine; only the outside client library is stood in for."""
    from datetime import datetime
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QCheckBox
    from ops_agent.meshcore_engine import MeshCoreEngine
    from ops_gui import kit_alerts, lora_panel, radio_snapshot

    heard = datetime.fromtimestamp(1700000000)
    peer = SimpleNamespace(peer_id="abc", display_name="Alice", last_advert_time=heard, latitude=53.4, longitude=-1.5)
    engine = MeshCoreEngine(start_threads=False)
    engine.c, engine.active = SimpleNamespace(list_peers=lambda: [peer]), True
    link = ml.MeshCoreLink(SimpleNamespace(engine=engine))
    link.engine = engine
    win = SimpleNamespace(mesh_hub=SimpleNamespace(engine=link), snap={"rails": {"LORA": "on"}}, settings={}, theme="dark")
    assert radio_snapshot.capture(win, include=("mesh",))["mesh"]["data"]["node_info"] == {}      # before the first poll

    snap = link.snapshot()
    held = radio_snapshot.capture(win, include=("mesh",))["mesh"]
    assert held["state"] == "active" and held["data"]["node_info"] == snap["node_info"]
    assert held["data"]["last_rx_time"] == 1700000000
    assert radio_snapshot.capture(win, include=("mesh",), summary=True)["mesh"]["data"]["node_info"] == {}
    with link.lock:                                         # how Home counts the nodes for its tile
        assert len(link.node_info) == 1

    monkeypatch.setattr(kit_alerts, "load", lambda: kit_alerts.config({}))
    switch = type("Switch", (QCheckBox,), {"show_state": lambda self, on: self.setChecked(on)})
    panel, _, _ = lora_panel.build_panel(win, switch)
    try:
        page = panel.radar_page
        page.update_from(link, snap, None)
        assert "Alice" in page.alerts.toPlainText() and "1 km" in page.ring.text()
        page.adjust(1)
        page.update_from(link, link.snapshot(), None)
        assert "2 km" in page.ring.text()
        for _ in range(9):
            page.adjust(1)
        assert link.proximity_radius_km == 10.0
    finally:
        panel.deleteLater()

    engine.active = False                                   # the radio was lost
    assert radio_snapshot.capture(win, include=("mesh",))["mesh"]["state"] == "idle"
