from ops_agent import steamlink as s
from ops_gui import steamlink_hint as h


def test_process_detection():
    assert s.process_streaming(["bash", "steamlink"])
    assert not s.process_streaming(["bash", None])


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
