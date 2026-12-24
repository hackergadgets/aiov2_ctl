"""Clear spoken requests give the right action, doubtful ones give none, and nothing about sending ever gives one."""
import pytest

from ops_agent.squelch_words import number, parse


@pytest.mark.parametrize("said,want", [
    ("tune to 98.8", ("tune", {"mhz": 98.8})),
    ("tune to 98.8 FM", ("tune", {"mhz": 98.8, "mode": "WFM"})),
    ("Tune to 145.5 FM.", ("tune", {"mhz": 145.5, "mode": "FM"})),
    ("um, could you tune to ninety eight point eight please", ("tune", {"mhz": 98.8})),
    ("tune to one forty five point five", ("tune", {"mhz": 145.5})),
    ("tune to one hundred and four point four", ("tune", {"mhz": 104.4})),
    ("Tune 2 98.8", ("tune", {"mhz": 98.8})),
    ("june to 98.8", ("tune", {"mhz": 98.8})),
    ("tune to 7,100 kilohertz", ("tune", {"mhz": 7.1})),
    ("tune to 118.1MHz AM", ("tune", {"mhz": 118.1, "mode": "AM"})),
    ("tune to 103", ("tune", {"mhz": 103.0})),
    ("CB channel nineteen", ("cb", {"channel": 19})),
    ("see be channel 4", ("cb", {"channel": 4})),
    ("c b channel for", ("cb", {"channel": 4})),
    ("put on UK CB channel one nine", ("cb", {"channel": 19, "band": "uk"})),
    ("cb channel 9 eu", ("cb", {"channel": 9, "band": "eu"})),
    ("play BBC Radio Sheffield", ("play_station", {"query": "bbc radio sheffield"})),
    ("Squelch, put on Heart FM for me", ("play_station", {"query": "heart fm"})),
    ("find some jazz stations", ("find_stations", {"query": "jazz"})),
    ("stop", ("stop_audio", {})), ("stop the music", ("stop_audio", {})), ("stop the cb", ("stop_sdr", {})),
    ("open the map", ("open_tab", {"tab": "Map"})), ("show me the wi-fi page", ("open_tab", {"tab": "Wi-Fi"})),
    ("turn on GPS", ("rail", {"name": "GPS", "on": True})), ("switch the g p s off", ("rail", {"name": "GPS", "on": False})),
    ("play some music", ("play_media", {"what": "play"})), ("play media", ("play_media", {"what": "play"})),
    ("play one of my videos", ("play_media", {"what": "video"})), ("Can you play a video?", ("play_media", {"what": "video"})),
    ("It's top.", ("stop_audio", {})), ("stop the video", ("stop_audio", {})), ("tune to channel 19 please", ("cb", {"channel": 19})),
    ("next track", ("play_media", {"what": "next"})), ("skip this song", ("play_media", {"what": "next"})),
    ("pause the music", ("play_media", {"what": "pause"})), ("turn the radio off", ("stop_audio", {})),
    ("turn off laura", ("rail", {"name": "LORA", "on": False})),
    ("what are you doing?", ("status", {})), ("how's the battery", ("status", {})), ("what tabs are there", ("list_tabs", {})),
])
def test_clear_requests(said, want):
    assert parse(said) == want


@pytest.mark.parametrize("said", [
    "", "   ", None, "hello", "tune", "tune to", "tune to 145", "tune two ninety eight point eight", "tune to 9999.5",
    "tune to 145 5 megahertz", "tune to 98.8 and turn on gps", "tune to 98.8 or 99.1", "channel nineteen", "cb channel 41", "cb channel 0",
    "cb channel 4.5", "play it", "play a game", "play 145", "listen to the police", "open the door", "turn on the lights",
    "should i turn on gps", "don't turn on GPS", "never open the map", "turn on gps " * 30, "find the police station", "find weather stations",
])
def test_doubtful_requests_are_left_alone(said):
    assert parse(said) is None


@pytest.mark.parametrize("said", [
    "transmit on 145.5", "tune to 145.5 and transmit", "broadcast on 98.8", "tx on cb channel 19", "key up on cb channel 19", "send a beacon",
    "say hello on cb channel 19", "call cq", "jam channel 19", "replay that signal", "stop transmitting", "talk on channel 19",
    "speak on cb channel nineteen", "open the transmit tab", "play transmission", "start transmitting", "reply on 145.5",
])
def test_nothing_about_sending_gives_an_action(said):
    assert parse(said, ("Transmit",)) is None


def test_local_ai_opens_by_its_name_and_its_old_one():
    for said in ("open local AI", "Open Local A.I.", "open local chat", "show me the local AI tab"):
        assert parse(said) == ("open_tab", {"tab": "Local AI"})


def test_names_on_the_screen_can_be_opened():
    assert parse("open weather radar") is None
    assert parse("open weather radar", ("Weather radar",)) == ("open_tab", {"tab": "Weather radar"})


def test_numbers():
    assert [number(w) for w in ("ninety eight point eight", "one nine", "twenty seven decimal seven eight", "ate", "point five", "ninety ten", "4 45")] == \
        ["98.8", "19", "27.78", "8", None, None, None]


@pytest.mark.parametrize(("said", "want"), [
    ("Can you turn on the SDR and tune to channel 19 please?", [("rail", {"name": "SDR", "on": True}), ("cb", {"channel": 19})]),
    ("Can you stop the music and play one of my videos?", [("stop_audio", {}), ("play_media", {"what": "video"})]),
    ("tune to 98.8", [("tune", {"mhz": 98.8})]), ("open the map and play some music", []), ("stop the music and dance", []),
    ("turn on GPS and send a message", []), ("tune to 98.8 and then 99.1 and then stop", []), (None, []), ("", [])])
def test_two_clear_requests_in_one_breath(said, want):
    from ops_agent.squelch_words import parse_all
    assert parse_all(said) == want
