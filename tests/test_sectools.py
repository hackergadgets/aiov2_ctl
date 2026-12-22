"""The security tool catalogue: presets are filled in, checked, quoted and typed, and never run."""
import json
import re
import shlex
import stat

import pytest

from ops_agent import sectools as st

ADDRESSES = json.dumps([
    {"ifname": "lo", "addr_info": [{"family": "inet", "local": "127.0.0.1", "prefixlen": 8}]},
    {"ifname": "eth0", "addr_info": [{"family": "inet", "local": "10.1.2.3", "prefixlen": 24},
                                     {"family": "inet6", "local": "fe80::1", "prefixlen": 64}]},
    {"ifname": "wlan0", "addr_info": [{"family": "inet", "local": "192.168.7.20", "prefixlen": 24}]},
    {"ifname": "wwan0", "addr_info": [{"family": "inet", "local": "8.8.8.9", "prefixlen": 24}]},
    {"ifname": "big0", "addr_info": [{"family": "inet", "local": "10.9.0.1", "prefixlen": 8}]},
    {"ifname": "wlan1mon", "addr_info": []},
])
ROUTES = json.dumps([{"dst": "default", "gateway": "192.168.7.1", "dev": "wlan0"},
                     {"dst": "192.168.7.0/24", "dev": "wlan0"}])
GOOD = {"network": "192.168.7.0/24", "address": "192.168.7.1", "interface": "eth0", "wireless": "wlan0",
        "url": "http://192.168.7.1", "domain": "example.org", "wordlist": "/w/list.txt", "hashes": "/w/hashes",
        "capture": "/w/a b.pcap"}


def anything_is_a_file(_path):
    return True


def test_catalogue_is_sound():
    assert len(st.BY_KEY) == len(st.TOOLS)
    assert [feature for _k, _t, feature in st.GROUPS] == ["nettools", "webtools", "passtools", "wirelesstools"]
    assert {tool.group for tool in st.TOOLS} == set(st.FEATURE_OF)
    for preset in st.PRESETS:
        tool = st.BY_KEY[preset.tool]
        at = 1 if preset.command[0] == "sudo" else 0
        assert preset.command[at] in tool.programs
        assert set(st.fields_of(preset)) <= set(st.FIELDS)


def test_no_preset_knocks_anything_off_the_air():
    banned = re.compile(r"aireplay|deauth|disassoc|mdk\d|beacon|flood|jam|bettercap|wifite|reaver|bully|hcxdumptool")
    for preset in st.PRESETS:
        assert not banned.search(" ".join((preset.title, *preset.command)).lower()), preset
        assert not st.BY_KEY[preset.tool].note, "a help only tool has a preset"
    for key in ("aireplay-ng", "hcxdumptool", "reaver", "bully", "wifite", "bettercap"):
        assert st.BY_KEY[key].note == st.HELP_ONLY


@pytest.mark.parametrize("preset", st.PRESETS, ids=lambda p: p.title)
def test_every_preset_is_one_line_with_no_way_to_press_enter(preset):
    text = st.typed_text(preset, GOOD, isfile=anything_is_a_file)
    assert text.isprintable() and text == text.strip() and "{" not in text
    assert len(shlex.split(text)) == len(preset.command)


@pytest.mark.parametrize("field", list(st.FIELDS))
@pytest.mark.parametrize("bad", ["a\nb", "a\rb", "a\x1b[A", "a\tb", "a\u2028b", "", "-oN", "x; reboot", "$(id)",
                                 "`id`"])
def test_bad_values_are_refused_or_made_harmless(field, bad):
    value, wrong = st.check_field(field, bad, isfile=anything_is_a_file, home="/home/x")
    if field in st.FILE_FIELDS and not wrong:
        assert value.startswith("/home/x/")             # a path can hold odd characters, and is quoted
        preset = next(p for p in st.PRESETS if field in st.fields_of(p))
        words = shlex.split(st.typed_text(preset, dict(GOOD, **{field: value}), isfile=anything_is_a_file))
        assert value in words and len(words) == len(preset.command)
    else:
        assert not value and wrong


def test_typed_text_checks_the_values_again():
    preset = next(p for p in st.PRESETS if p.title == "Who is on my network")
    assert st.typed_text(preset, {"network": "192.168.7.20/24"}) == "nmap -sn 192.168.7.0/24"
    for values in ({}, {"network": "192.168.7.0/24\n"[:-1] + "\nreboot"}, {"network": "1.2.3.0/24; id"}):
        with pytest.raises(ValueError):
            st.typed_text(preset, values)
    with pytest.raises(ValueError):
        st.typed_text(st.Preset("nmap", "x", ("nmap", "a\nb")))


def test_a_value_is_never_read_as_a_field():
    preset = st.Preset("john", "x", ("john", "{hashes}", "{wordlist}"))
    text = st.typed_text(preset, {"hashes": "/w/{wordlist}", "wordlist": "/w/l"}, isfile=anything_is_a_file)
    assert shlex.split(text) == ["john", "/w/{wordlist}", "/w/l"]


@pytest.mark.parametrize("field, value, want", [
    ("network", "10.0.0.5/24", "10.0.0.0/24"), ("network", "10.0.0.0/8", ""), ("network", "0.0.0.0/0", ""),
    ("network", "10.0.0.5", "10.0.0.5/32"), ("network", "fd00::/64", ""),
    ("address", "printer.local", "printer.local"), ("address", "192.168.1.300", ""),
    ("interface", "wlan0", "wlan0"), ("interface", "a" * 16, ""),
    ("url", "https://example.org:8443/a/?id=1", "https://example.org:8443/a/?id=1"), ("url", "http://x/", "http://x"),
    ("url", "example.org", ""), ("url", "file:///etc/passwd", ""), ("url", "http://x:99999", ""),
    ("url", "http://[", ""),
    ("domain", "example.org", "example.org"), ("domain", "localhost", ""), ("nonsense", "x", ""),
])
def test_check_field(field, value, want):
    got, wrong = st.check_field(field, value)
    assert got == want and bool(wrong) == (not want)


def test_a_file_must_be_there():
    assert st.check_field("capture", "~/a.pcap", isfile=lambda p: p == "/h/a.pcap", home="/h") == ("/h/a.pcap", "")
    assert "no file" in st.check_field("capture", "gone", isfile=lambda _p: False, home="/h")[1]


def test_suggestions_come_from_the_kit_with_the_default_route_first():
    assert st.interfaces(ADDRESSES, ROUTES) == ["wlan0", "eth0", "wwan0", "big0", "wlan1mon"]
    assert st.wireless_interfaces(ADDRESSES) == ["wlan0", "wlan1mon"]
    assert st.gateways(ROUTES) == ["192.168.7.1"]
    assert st.networks(ADDRESSES, ROUTES) == ["192.168.7.0/24", "10.1.2.0/24"]      # not the public or the /8 one
    assert st.suggestions("url", ADDRESSES, ROUTES) == ["http://192.168.7.1"]
    assert st.suggestions("domain", ADDRESSES, ROUTES) == []
    assert st.suggestions("wordlist", isfile=lambda p: p == st.WORDLISTS[2]) == [st.WORDLISTS[2]]


@pytest.mark.parametrize("text", ["", "not json", "{}", "[1, null]", None, '[{"ifname": 3, "addr_info": [4]}]',
                                  '[{"dst": "default", "gateway": 5, "dev": [1]}]'])
def test_unreadable_command_output_gives_no_suggestions(text):
    for field in ("network", "address", "interface", "wireless", "url"):
        assert st.suggestions(field, text, text) == []


def test_what_was_typed_before_comes_first_and_is_checked_again():
    recent = {"network": ["172.16.4.0/24", "192.168.7.0/24", "x; id", 7]}
    assert st.suggestions("network", ADDRESSES, ROUTES, recent) == ["172.16.4.0/24", "192.168.7.0/24", "10.1.2.0/24"]
    assert st.suggestions("network", recent={"network": "text"}) == []


def test_remember_keeps_the_last_few_and_the_file_is_private(tmp_path):
    recent = {}
    for n in range(8):
        recent = st.remember(recent, "address", f"10.0.0.{n}")
    recent = st.remember(recent, "address", "10.0.0.5")
    assert recent["address"] == ["10.0.0.5", "10.0.0.7", "10.0.0.6", "10.0.0.4", "10.0.0.3"]
    path = tmp_path / "ops_gui" / "sectools.json"
    assert st.save_recent(str(path), recent) and st.load_recent(str(path)) == recent
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert st.save_recent(str(path), {}) and not path.exists() and st.load_recent(str(path)) == {}


def test_installed_looks_past_the_persons_own_path():
    def which(name, path):
        return "/usr/sbin/arp-scan" if name == "arp-scan" and "/usr/sbin" in path.split(":") else None

    here = st.installed_tools("/usr/bin", which)
    assert here == {"arp-scan": ("arp-scan", "/usr/sbin/arp-scan")}
    assert st.missing_feature(st.BY_KEY["arp-scan"], here) == ""
    assert st.missing_feature(st.BY_KEY["nmap"], here) == "nettools"
    assert st.missing_feature(st.BY_KEY["ip"], here) == ""             # part of the system: nothing to add


def test_the_full_path_is_typed_only_when_it_is_needed():
    iw = next(p for p in st.PRESETS if p.command == ("iw", "dev"))
    arp = next(p for p in st.PRESETS if p.tool == "arp-scan")
    assert st.typed_text(iw, program=("iw", "/usr/sbin/iw"), path="/usr/bin") == "/usr/sbin/iw dev"
    assert st.typed_text(iw, program=("iw", "/usr/sbin/iw"), path="/usr/bin:/usr/sbin") == "iw dev"
    assert st.typed_text(arp, GOOD, ("arp-scan", "/usr/sbin/arp-scan"), "/usr/bin").startswith("sudo arp-scan ")


def test_search_finds_a_tool_by_its_preset():
    assert [t.key for _k, _t, tools in st.grouped("who is on my network") for t in tools] == ["nmap"]
    assert [key for key, _title, _tools in st.grouped()] == [key for key, _t, _f in st.GROUPS]
    assert st.grouped("zzz") == []


def test_help_only_ever_asks_for_help():
    for tool in st.TOOLS:
        assert tool.help is None or tool.help in (("--help",), ("-h",), ("help",))
        argv = st.help_argv(tool, (tool.key, "/usr/bin/" + tool.key), "/bin/bash")
        assert argv[-1] == (tool.help[0] if tool.help else tool.key)
