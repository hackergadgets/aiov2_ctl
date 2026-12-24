"""What has really been seen working, and what has only passed its tests. One table, plain data, no Qt.

PROVEN is for a feature that has been watched working on a uConsole with a real signal or device. BENCH is for one that
passes its tests with recordings or pretend devices and has not been seen on the real thing yet. When there is a doubt it is
BENCH. To move a feature up, change its word here and say in the note what was seen."""
from collections import namedtuple

PROVEN, BENCH = "proven", "bench"
WORDS = {PROVEN: "Proven in use", BENCH: "Bench tested"}
MEANING = ("Proven in use: seen working on a uConsole with a real signal or device. Bench tested: passes its tests with "
           "recordings or pretend devices, and has not been seen on the real thing yet.")

Entry = namedtuple("Entry", "title state note")

TABLE = {
    # ---- the board and the app
    "rails": Entry("Power rails and battery readings", PROVEN, "Switched and read on the AIO v2 board."),
    "kit_test": Entry("Kit test", PROVEN, "Run on a uConsole."),
    "install": Entry("Installer and updates", PROVEN, "Installed and updated on a uConsole."),
    "fan": Entry("Fan control", BENCH, "Needs a check with a fan fitted."),
    "light_sleep": Entry("Light sleep", BENCH, "Needs a longer check on battery."),

    # ---- Wi-Fi, Bluetooth and the network
    "wifi_scan": Entry("Wi-Fi scan", PROVEN, "Real networks found."),
    "bt_scan": Entry("Bluetooth scan", PROVEN, "Real devices found."),
    "wifi_listen": Entry("Passive Wi-Fi survey", BENCH, "Needs a walk outdoors with the internal card."),
    "wardrive": Entry("Survey walk", BENCH, "Needs a walk outdoors with a GPS position."),
    "drones": Entry("Drones nearby (Remote ID)", BENCH, "Needs a real drone in the air."),
    "flock": Entry("Flock camera watch", BENCH, "Needs a real camera nearby."),
    "trackers": Entry("Tracker watch", BENCH, "Needs real trackers away from their owner."),
    "tracker_ring": Entry("Ringing a tracker", BENCH, "Needs a real tracker that can be rung."),
    "auracast": Entry("Auracast broadcasts", BENCH, "Needs a real broadcast."),
    "room_check": Entry("Room check", BENCH, "Needs a check in a room with known devices."),
    "netscan": Entry("Network scan", BENCH, "Needs a check on more than one network."),
    "csi": Entry("Movement sensing over Wi-Fi (CSI)", BENCH, "Needs two ESP32 boards."),
    "rf_fingerprint": Entry("RF fingerprint of a place", BENCH, "Needs visits to more than one place."),
    "kismet": Entry("Kismet", BENCH, "Another project's program, opened from here."),

    # ---- GPS
    "gps": Entry("GPS position", PROVEN, "Real position from the board's receiver."),
    "gpstime": Entry("Clock from GPS", BENCH, "Needs a check against a known clock."),
    "gps_server": Entry("GPS time server", BENCH, "Needs a second device to take the time."),
    "compass": Entry("Compass back to a place", BENCH, "Needs a walk outdoors."),
    "coverage": Entry("Covered ground", BENCH, "Needs a walk outdoors."),

    # ---- the mesh
    "mesh": Entry("Meshtastic messages", PROVEN, "Real messages on the mesh."),
    "mesh_replies": Entry("Kit alerts and quick replies", BENCH, "Needs two nodes."),
    "meshcore": Entry("MeshCore and the handover", BENCH, "Needs a MeshCore node nearby."),
    "lorawan": Entry("LoRaWAN listener", BENCH, "Needs a LoRaWAN device nearby."),

    # ---- the software radio
    "sdr": Entry("SDR waterfall", PROVEN, "Real signals on the board's receiver."),
    "fm": Entry("FM radio with RDS", PROVEN, "Real stations, with their names."),
    "record": Entry("SDR recording", PROVEN, "Recorded from the receiver."),
    "dab_scan": Entry("DAB scan", PROVEN, "Real stations found."),
    "calibrate": Entry("Calibrate (ppm)", BENCH, "Needs a check against a known carrier."),
    "morse": Entry("Morse decode", BENCH, "Needs a real Morse signal."),
    "vor": Entry("VOR bearing", BENCH, "Needs a real beacon."),
    "fox": Entry("Fox hunt", BENCH, "Needs a real transmitter to walk to."),
    "antenna_ab": Entry("Antenna A/B test", BENCH, "Needs two antennas outdoors."),
    "occupancy": Entry("Spectrum occupancy", BENCH, "Needs a long sweep, and one on the move."),
    "satellites": Entry("Satellite passes", BENCH, "Needs a real pass heard."),
    "wmbus": Entry("Wireless M-Bus meters", BENCH, "Needs a real meter."),
    "ft8": Entry("FT8, FT4 and WSPR", BENCH, "Another project's program. Needs a real short wave signal."),
    "sstv": Entry("SSTV receive", BENCH, "Another project's program. Needs a real picture."),

    # ---- every card on the Decoders tab, by its own key
    "sensors": Entry("433 and 868 MHz sensors", BENCH, "Needs a real sensor nearby."),
    "ais": Entry("AIS ships", BENCH, "Needs ships in range."),
    "aprs": Entry("APRS", BENCH, "Needs a real packet."),
    "adsb": Entry("ADS-B aircraft", BENCH, "Needs aircraft overhead."),
    "wxsat": Entry("Weather satellites", BENCH, "Needs a real Meteor pass."),
    "acars": Entry("ACARS", BENCH, "Needs aircraft in range."),
    "vdl2": Entry("VDL Mode 2", BENCH, "Needs aircraft in range."),
    "sonde": Entry("Radiosondes", BENCH, "Needs a real weather balloon."),
    "pager": Entry("Pagers", BENCH, "Needs a real pager signal."),
    "hfdl": Entry("HFDL", BENCH, "Needs a real short wave signal."),
    "navtex": Entry("NAVTEX", BENCH, "Needs a real 518 kHz broadcast."),
    "dab": Entry("DAB radio", BENCH, "The scan has found real stations. Playing one still needs a check."),
    "epirb": Entry("406 MHz beacons", BENCH, "Read from recordings only."),
    "same": Entry("SAME weather alerts", BENCH, "A United States service. Needs a real alert."),
    "tetra": Entry("TETRA", BENCH, "Needs a real carrier."),
    "p25dmr": Entry("P25 and DMR", BENCH, "Needs a real system in range."),
    "subghz": Entry("Sub-GHz survey", BENCH, "Needs real remotes."),
    "remotes": Entry("Garage and gate remotes", BENCH, "Needs real remotes."),

    # ---- media, Together and Squelch
    "media": Entry("Music and video", PROVEN, "Local files played."),
    "together": Entry("Together", PROVEN, "Used by hand."),
    "squelch": Entry("Squelch: voice and conversation", PROVEN, "Talked to by voice, and he answered."),
    "microphone": Entry("Microphone", BENCH, "Needs a check of the level meter and the gain with the uConsole's own microphone."),
    "speaker": Entry("Speaker", BENCH, "Needs a check of switching between two outputs."),
    "local_ai": Entry("Local AI", BENCH, "Needs a longer check of its answers and speed."),
    "library": Entry("Offline library and Kiwix books", BENCH, "Needs a check with large books."),

    # ---- things you plug in or pair
    "flipper": Entry("Flipper Zero", BENCH, "The newer pages need a check with a Flipper."),
    "marauder": Entry("ESP32 Marauder", BENCH, "The newer pages need a check with a board."),
    "iphone": Entry("iPhone charging and tether", BENCH, "Needs a check with an iPhone."),
    "webaccess": Entry("Phone web access", BENCH, "Needs a check with a phone."),
    "modem": Entry("4G modem", BENCH, "Needs a check with a modem and a SIM."),
    "steam": Entry("Steam Link", BENCH, "Needs a check with a game."),
    "mqtt": Entry("MQTT and Home Assistant", BENCH, "Needs a check with a real broker."),
}

# Other names for the same thing: the Tool index's own keys.
SAME_AS = {
    "wifi": "wifi_scan", "bluetooth": "bt_scan", "lora": "mesh", "power": "rails", "radio": "fm", "rds": "fm",
    "sat": "wxsat", "pagers": "pager", "remoteid": "drones", "tools-room": "room_check", "web-access": "webaccess",
}


def entry(key):
    """The entry for a feature, a decoder card or a Tool index row, or None when nothing is claimed about it."""
    key = str(key or "").removeprefix("decoder:")
    return TABLE.get(SAME_AS.get(key, key))


def mark(key):
    """The words for a feature, such as "Bench tested", or '' when nothing is claimed about it."""
    found = entry(key)
    return WORDS[found.state] if found else ""
