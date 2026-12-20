from ops_agent import steamlink as s
from ops_gui import steamlink_hint as h


def test_process_detection():
    assert s.process_streaming(["bash", "steamlink"])
    assert not s.process_streaming(["bash", None, "not-steamlink", "steamlink-helper"])
    assert s.process_streaming(["streaming_clien"])


def test_udp_detection_and_parse():
    text = "  sl  local_address rem\n   0: 00000000:6997 00000000:0000 07\n"
    assert s.parse_proc_udp(text) == [0x6997]
    assert s.udp_streaming([27031]) and not s.udp_streaming(["x", 53])


def test_decision():
    assert s.should_suggest_wifi(True, True, False)
    assert not s.should_suggest_wifi(False, True, False)
    assert not s.should_suggest_wifi(True, False, False)
    assert not s.should_suggest_wifi(True, True, True)


class N:
    def __init__(self):
        self.offers, self.withdrawn = [], []

    def offer(self, *a, **k):
        self.offers.append(k.get("key"))
        return True

    def withdraw(self, key):
        self.withdrawn.append(key)


class W:
    def __init__(self, on):
        self.notifier, self.settings = N(), {h.SETTING: on}


def test_hint_off_by_default_and_offers():
    w = W(False)
    assert not h.check(w, True, False, ["steamlink"], [])
    assert w.notifier.offers == []
    w = W(True)
    assert h.check(w, True, False, ["steamlink"], [])
    assert w.notifier.offers == [h.KEY]
    assert not h.check(w, True, True, ["steamlink"], [])
    assert w.notifier.withdrawn == [h.KEY]


def test_only_learn_the_internal_card_from_a_powered_inventory():
    w = W(True)
    w.set_flag = w.settings.__setitem__
    w.snap = {"rails": {"USB": "on"}}
    h.remember_card(w, {"radios": [{"kind": "external-usb"}]})
    assert not w.settings.get("steamlink_card_seen")
    h.remember_card(w, {"radios": [{"kind": "internal-usb"}]})
    w.snap["rails"]["USB"] = "off"
    h.remember_card(w, {"radios": []})
    assert w.settings["steamlink_card_seen"]
    w.snap["rails"]["USB"] = "on"
    h.remember_card(w, {"radios": [{"kind": "onboard"}]})
    assert not w.settings["steamlink_card_seen"]


def test_no_duplicate_offers_and_withdraw_on_stop_or_disable():
    w = W(True)
    for _ in range(2):
        assert h.check(w, True, False, ["streaming_clien"], [])
    assert w.notifier.offers == [h.KEY]
    assert not h.check(w, True, False, ["steamlink-helper"], [])
    assert w.notifier.withdrawn == [h.KEY]
    assert h.check(w, True, False, ["steamlink"], [])
    assert w.notifier.offers == [h.KEY, h.KEY]
    w.settings.clear()
    assert not h.check(w, True, False, ["steamlink"], [])
    assert w.notifier.withdrawn == [h.KEY, h.KEY]


def test_idle_discovery_socket_does_not_trigger_hint(tmp_path):
    udp = tmp_path / "udp"
    udp.write_text("sl local remote st\n0: 00000000:699C 00000000:0000 07\n")
    assert not s.streaming_active(["steam"], s.read_udp_ports([udp]))
    udp.write_text("sl local remote st\n0: 0100007F:6997 0200007F:6997 01\n")
    assert s.streaming_active([], s.read_udp_ports([udp]))


def test_hint_retries_after_notifications_are_enabled():
    from ops_gui import notify
    w = W(True)
    settings = {"notifications": {"steamlink": False}}
    attempts = []

    def offer(source, *args, **kwargs):
        attempts.append(source)
        return notify.offer_allowed(notify.config(settings), source)

    w.notifier.offer = offer
    assert not h.check(w, True, False, ["steamlink"], [])
    assert not w._steamlink_offered
    settings.clear()
    assert not notify.offer_allowed(notify.config(settings), "rails")
    assert h.check(w, True, False, ["steamlink"], [])
    assert attempts == ["steamlink", "steamlink"]


def test_native_shell_identity_and_withdrawal(tmp_path, monkeypatch):
    home = tmp_path / "private"
    monkeypatch.setenv("XDG_DATA_HOME", str(home))
    client = home / "SteamLink/bin/shell"
    client.parent.mkdir(parents=True)
    client.touch()
    proc = tmp_path / "proc"
    task = proc / "42"
    task.mkdir(parents=True)
    (task / "comm").write_text("shell\n")
    exe = task / "exe"
    exe.symlink_to(client)
    other = tmp_path / "unrelated/SteamLink/bin/shell"
    other.parent.mkdir(parents=True)
    other.touch()
    win = W(True)
    assert s.read_process_names(proc) == ["steamlink"]
    assert h.check(win, True, False, s.read_process_names(proc), [])
    exe.unlink()
    exe.symlink_to(other)
    assert s.read_process_names(proc) == ["shell"]
    assert not h.check(win, True, False, s.read_process_names(proc), [])
    assert win.notifier.withdrawn == [h.KEY]
    other.unlink()
    assert not s.process_streaming(s.read_process_names(proc))


def test_native_shell_default_location_and_exact_name(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    native = tmp_path / ".local/share/SteamLink/bin/shell"
    native.parent.mkdir(parents=True)
    native.touch()
    task = tmp_path / "proc/88"
    task.mkdir(parents=True)
    (task / "exe").symlink_to(native)
    (task / "comm").write_text("shell-helper")
    assert not s.process_streaming(s.read_process_names(task.parent))
    (task / "comm").write_text("shell")
    assert s.process_streaming(s.read_process_names(task.parent))
    native.unlink()
    assert not s.process_streaming(s.read_process_names(task.parent))


def test_muting_an_active_hint_withdraws_and_skips_detection(monkeypatch):
    def unexpected_probe():
        raise AssertionError("muted hints must not poll processes or sockets")

    monkeypatch.setattr(s, "read_process_names", unexpected_probe)
    monkeypatch.setattr(s, "read_udp_ports", unexpected_probe)
    for key in ("steamlink", "toasts"):
        win = W(True)
        assert h.check(win, True, False, ["steamlink"], [])
        win.settings["notifications"] = {key: False}
        assert not h.check(win, True, False)
        assert win.notifier.withdrawn == [h.KEY]
        win.settings["notifications"][key] = True
        assert h.check(win, True, False, ["steamlink"], [])
        assert win.notifier.offers == [h.KEY, h.KEY]


def test_rails_action_requires_visible_home_and_never_opens_it_automatically():
    from unittest.mock import Mock

    w = W(True)
    w.names = ["Apps", "Settings"]
    w.notifier = Mock()
    open_rails = Mock()

    def check():
        return h.check(w, True, False, ["steamlink"], [], open_rails)

    assert check()
    actions = w.notifier.offer.call_args.args[3]
    assert [label for label, _ in actions] == ["Dismiss"]
    actions[0][1]()
    w.names.append("Home")
    assert check()
    w.notifier.offer.assert_called_once()  # changing tabs must not repeat a dismissed offer
    assert not h.check(w, True, False, [], [], open_rails)
    assert check()
    actions = w.notifier.offer.call_args.args[3]
    assert [label for label, _ in actions] == ["Open rails", "Dismiss"]
    open_rails.assert_not_called()
    actions[0][1]()
    open_rails.assert_called_once_with()
    w.notifier.reset_mock()
    w.names.remove("Home")
    check()
    w.notifier.withdraw.assert_called_once_with(h.KEY)
    w.notifier.offer.assert_not_called()


def test_wifi_offer_expires_when_power_readings_stall(monkeypatch):
    import time

    win = W(True)
    win.refresh_seconds = 5
    win._edge_snapshot_time = 100
    clock = [100]
    monkeypatch.setattr(time, 'monotonic', lambda: clock[0])
    assert h.check(win, True, False, ['steamlink'], [])
    clock[0] = 111
    assert not h.check(win, True, False, ['steamlink'], [])
    assert win.notifier.withdrawn == [h.KEY]
    win._edge_snapshot_time = 111
    assert h.check(win, True, False, ['steamlink'], [])
    assert win.notifier.offers == [h.KEY, h.KEY]


def test_late_inventory_cannot_erase_card_or_trigger_offer(monkeypatch):
    import time

    win = W(True)
    win.set_flag = win.settings.__setitem__
    win.refresh_seconds = 15
    win.snap = {'rails': {'USB': 'on'}}
    win._edge_snapshot_time = 100
    monkeypatch.setattr(time, 'monotonic', lambda: 125)
    h.remember_card(win, {'radios': [{'kind': 'internal-usb'}]})
    assert win.settings['steamlink_card_seen']
    for stamp in (94, 130, -float('inf')):
        win._edge_snapshot_time = stamp
        h.remember_card(win, {'radios': [{'kind': 'onboard'}]})
        assert win.settings['steamlink_card_seen']
        assert not h.check(win, True, False, ['steamlink'], [])
    assert not win.notifier.offers
