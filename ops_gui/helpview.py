"""
The Help tab as a picture: keycap chips for keys, drawn symbols for the uConsole's D-pad, face buttons and trackball,
a small icon beside each tab shortcut, and LED rows for the companions. Everything is drawn with QPainter from bitmaps
and the feature colour tokens, with no smoothing, so it follows the theme and the colour you pick.

The bitmaps and the row lists at the top are plain data, so they can be tested without a screen.
"""

from . import data

# '.' clear, '#' ink (the text colour), 'o' fill (the feature colour), letters are parts that light up as a variant.
DPAD = [
    "................",
    ".....######.....",
    ".....#uuuu#.....",
    ".....#uuuu#.....",
    ".....#uuuu#.....",
    ".#####....#####.",
    ".#llll....rrrr#.",
    ".#llll.##.rrrr#.",
    ".#llll.##.rrrr#.",
    ".#llll....rrrr#.",
    ".#####....#####.",
    ".....#dddd#.....",
    ".....#dddd#.....",
    ".....#dddd#.....",
    ".....######.....",
    "................",
]
DISC = [
    "................",
    ".....######.....",
    "...##oooooo##...",
    "..#oooooooooo#..",
    "..#oooooooooo#..",
    ".#oooooooooooo#.",
    ".#oooooooooooo#.",
    ".#oooooooooooo#.",
    ".#oooooooooooo#.",
    ".#oooooooooooo#.",
    ".#oooooooooooo#.",
    "..#oooooooooo#..",
    "..#oooooooooo#..",
    "...##oooooo##...",
    ".....######.....",
    "................",
]
LETTERS = {
    "A": [".####.", "##..##", "##..##", "######", "##..##", "##..##", "##..##"],
    "B": ["#####.", "##..##", "##..##", "#####.", "##..##", "##..##", "#####."],
    "X": ["##..##", "##..##", ".####.", "..##..", ".####.", "##..##", "##..##"],
    "Y": ["##..##", "##..##", ".####.", "..##..", "..##..", "..##..", "..##.."],
}
TRACKBALL = [
    "................",
    ".....######.....",
    "....#......#....",
    "...#..####..#...",
    "...#.######.#...",
    "...#.######.#...",
    "...#..####..#...",
    "....#......#....",
    ".....######.....",
    "................",
    ".##############.",
    ".#llll#mm#rrrr#.",
    ".#llll#mm#rrrr#.",
    ".##############.",
    "................",
    "................",
]
ARROW_RIGHT = [
    "................", "................", "................", "........#.......",
    "........##......", "........###.....", "..##########....", "..###########...",
    "..###########...", "..##########....", "........###.....", "........##......",
    "........#.......", "................", "................", "................",
]
TAB_ICONS = {
    "Home": [
        "................", ".......##.......", "......####......", ".....##..##.....",
        "....##....##....", "...##......##...", "..##........##..", ".##############.",
        "...#........#...", "...#..oooo..#...", "...#..o..o..#...", "...#..o..o..#...",
        "...#..o..o..#...", "...##########...", "................", "................"],
    "Shortcuts": (["................"] + (["..###.ooo.###..."] * 3 + ["................"]) * 3 + ["................"] * 3),
    "Everything": [
        "................", ".#..............", ".#...........oo.", ".#..........o...",
        ".#.........o....", ".#....oo..o.....", ".#...o..oo......", ".#..o...........",
        ".#.o............", ".#o.............", ".#..............", ".#..............",
        ".##############.", "................", "................", "................"],
    "Wi-Fi": [
        "................", "................", "....########....", "..###......###..",
        ".##..........##.", ".....######.....", "...###....###...", "...#........#...",
        "......####......", ".....##..##.....", "................", ".......oo.......",
        ".......oo.......", "................", "................", "................"],
    "Bluetooth": [
        "................", ".......#........", ".......##.......", ".......#.#......",
        "....#..#..#.....", ".....#.#.#......", "......###.......", "......###.......",
        ".....#.#.#......", "....#..#..#.....", ".......#.#......", ".......##.......",
        ".......#........", "................", "................", "................"],
    "Network": [
        "................", ".....######.....", ".....#oooo#.....", ".....#oooo#.....",
        ".....######.....", ".......##.......", ".......##.......", "...##########...",
        "...#........#...", "...#........#...", ".#####....#####.", ".#...#....#...#.",
        ".#...#....#...#.", ".#####....#####.", "................", "................"],
    "Marauder": [
        "................", "..############..", "..#..........#..", "..#....oo....#..",
        "..#....oo....#..", "..#..oooooo..#..", "..#..oooooo..#..", "..#....oo....#..",
        "..#....oo....#..", "...#........#...", "...#........#...", "....#......#....",
        ".....#....#.....", "......#..#......", ".......##.......", "................"],
    "GPS": [
        "................", ".....######.....", "...##......##...", "..#....oo....#..",
        "..#....oo....#..", ".#.....oo.....#.", ".#.....oo.....#.", ".#.....oo.....#.",
        ".#.....##.....#.", ".#.....##.....#.", ".#.....##.....#.", "..#....##....#..",
        "..#....##....#..", "...##......##...", ".....######.....", "................"],
    "LoRa": [
        "................", "................", "................", ".##############.",
        ".##..........##.", ".#.##......##.#.", ".#...##..##...#.", ".#.....oo.....#.",
        ".#.....oo.....#.", ".#............#.", ".#............#.", ".#............#.",
        ".##############.", "................", "................", "................"],
    "SDR": [
        "................", "....######......", "...#......#.....", "..#..oooo..#....",
        ".#..oooooo..#...", ".#..oooooo..#...", ".#..oooooo..#...", ".#..oooooo..#...",
        "..#..oooo..#....", "...#......##....", "....######.##...", "...........###..",
        "............###.", ".............##.", "................", "................"],
    "Flipper": [
        "................", "................", "................", ".##############.",
        "#..............#", "#.#######......#", "#.#ooooo#..##..#", "#.#ooooo#.####.#",
        "#.#ooooo#.####.#", "#.#######..##..#", "#..............#", ".##############.",
        "................", "................", "................", "................"],
    "Tools": [                                        # a spanner
        "................", "..........###...", ".........##.....", "........##....#.",
        "........##...##.", "........#######.", ".......######...", "......####......",
        ".....####.......", "....####........", "...####.........", "..o###..........",
        ".ooo#...........", ".oo.............", "................", "................"],
    "Settings": [
        "................", "......####......", "..##..####..##..", "..############..",
        "...##########...", "...###....###...", ".####......####.", ".####..oo..####.",
        ".####..oo..####.", ".####......####.", "...###....###...", "...##########...",
        "..############..", "..##..####..##..", "......####......", "................"],
    "Help": [
        "................", ".....######.....", "....##....##....", "....##....##....",
        "..........##....", ".........##.....", "........##......", ".......##.......",
        ".......##.......", ".......##.......", "................", ".......oo.......",
        ".......oo.......", "................", "................", "................"],
}

# the rows of each card: (keys, what it does). A key list may hold "+" or "/" between keys.
# These come from the one action catalogue in data.py so the keys and the words
# they explain cannot drift away from the shortcut bindings or the status hints.
GENERAL_KEYS = data.action_help_rows("general")
KEYS = data.action_help_rows("key")
RAILS = data.action_help_rows("rail")
# (symbol, variant, what it does): symbol is dpad, face, trackball
BUTTONS = [
    ("dpad", "lr", "move the highlight; along the tabs"),
    ("dpad", "ud", "move the highlight; up to the tabs"),
    ("face", "A", "press what is highlighted"),
    ("face", "B", "back one level"),
    ("face", "X", "refresh"),
    ("face", "Y", "full screen"),
    ("trackball", "rm", "press to click, right for menu"),
]
TIP = "In the drawer, WINDOW opens your system terminal and SWITCH TO CONSOLE opens the ops console."
PAD_NOTE = ("Right-click a control for its menu where available. Blank areas do nothing. Esc or B goes back. "
            "A B X Y: gamepad mode on the back switch. In keyboard mode they send j k u i.")

# The hardware and tabs directory: a read-only list of the tabs that can be missing, what each one is for and
# how to switch it on. It names the existing controls (the rail keys on the Rails card, a plug) rather than
# doing anything itself. (name, what it is and how to get it). Each tab here has an icon in TAB_ICONS.
DIRECTORY = [
    ("Bluetooth", "the internal card, on the USB rail (U)"),
    ("Network", "wired network, when a cable is in"),
    ("GPS", "a fix and your track; GPS rail (G)"),
    ("LoRa", "off-grid mesh messages; LoRa rail (M)"),
    ("SDR", "listen across the radio bands; SDR rail (D)"),
    ("Marauder", "the Wi-Fi tool; when its ESP32 is in"),
    ("Flipper", "its live screen; plug one in over USB"),
]
DIRECTORY_NOTE = ("Home and Shortcuts can be hidden. Settings is the last tab by default. "
                  "The optional tabs switch on in Settings.")


TAB_PURPOSE = {
    "Home": "Check the board and switch its power rails.",
    "Shortcuts": "Open favourite tabs. Choose Edit to arrange the grid.",
    "Everything": "Record a session across active receivers, bookmark events and review the timeline.",
    "Wi-Fi": "See nearby wireless networks and survey results.",
    "Bluetooth": "See nearby Bluetooth devices.",
    "Network": "Inspect the wired network connection.",
    "Power": "Check battery, power draw and rail settings.",
    "GPS": "See your position, record tracks and save waypoints.",
    "LoRa": "Read mesh messages and see nearby nodes.",
    "SDR": "Tune radio stations and view the waterfall.",
    "Radio": "Listen to FM stations with a retro tuner.",
    "Decoders": "See which receive-only decoders are ready to run.",
    "Map": "See aircraft, ships and APRS stations on a map.",
    "Transmit": "Build and preview frames for the gated builders. Nothing is sent.",
    "Marauder": "View the connected ESP32 companion.",
    "Flipper": "View the connected Flipper and its display.",
    "Apps": "Launch installed apps.",
    "Tools": "Use the stopwatch, antenna calculator, password generator and checks.",
    "Settings": "Change AIO, accessibility and system settings.",
    "Credits": "Meet the contributors and play the credits roll.",
    "Help": "Find shortcuts, tab descriptions and companion status.",
    "Wiki": "Read the offline AIO guides.",
    "Library": "Read your own books, PDFs and Kiwix files with no network.",
    "Ghost hunt": "Review and record changes across sensors.",
    "Together": "Look up and compare places, and see world moments, from to.gether.earth.",
    "IGA": "Browse the web.",
    "Media": "Play local music and videos.",
    "Terminal": "Open shells in separate terminal tabs.",
    "Wi-Fi+": "View the operator controls for Wi-Fi+.",
    "Satellites": "See upcoming satellite passes and tune to a downlink.",
    "Occupancy": "Sweep a band for hours and see what was busy, and when.",
    "Favourites": "Open your saved frequencies, channels and places.",
    "Files": "Browse your saved captures and notes, and jot a quick note.",
    "Comms plan": "Keep your PACE plan, check-ins, contacts and repeaters private on this device, and listen to useful channels.",
    "Windows": "See the open windows and what they cost, and switch to or close one.",
    "Offline maps": "Save map tiles for an area so the Map works without a signal.",
    "Web access": "Open a paired phone status page. Display changes and rail switching each need separate permission on the kit.",
    "Tool index": "A searchable index of every tool and tab with its one-line purpose, so you can find any feature by name or by a name another gadget uses.",
}


# Extra guidance for the spotlight tour and the corresponding Settings control.
TOUR_GUIDANCE = {
    "Vitals": "Check CPU usage, temperature, memory and disk space at a glance.",
    "Live features": "The live features view shows current activity. Select a tile to open its tab.",
    "Depth controls": "Raised buttons and recessed inputs in the selected skin.",
    "Optional tab": "Switch on this optional tab in Settings.",
    "Replay": "Skip at any time. Run the tour again from Settings.",
}


def tab_guidance(name, index):
    purpose = TAB_PURPOSE[name]
    keys = f"{data.action(f'tab-{index + 1}').keys[0]} to open · " if 0 <= index < 9 else ""
    if name == "Media":
        keys += "Esc to leave fullscreen"
    else:
        keys += "↑↓ to move · Enter to select"
    return purpose, keys


def directory_rows():
    """[(name, text, icon)] for the hardware and tabs directory: each tab that can be missing, what it is
    and the control that brings it in. Pure data, so it reads the same with or without a screen."""
    return [(name, text, tab_icon(name)) for name, text in DIRECTORY]


def variant(rows, hot=""):
    """The bitmap with the parts named in `hot` lit (fill colour) and the other lettered parts clear."""
    letters = set("udlrm")
    return ["".join(("o" if c in hot else ".") if c in letters else c for c in row) for row in rows]


def face(letter):
    """A round pixel button with its letter stamped on it in ink."""
    rows = [list(r) for r in DISC]
    for y, line in enumerate(LETTERS[letter.upper()]):
        for x, c in enumerate(line):
            if c == "#":
                rows[4 + y][5 + x] = "#"
    return ["".join(r) for r in rows]


def arrow(direction):
    right = ARROW_RIGHT
    if direction == "right":
        return list(right)
    if direction == "left":
        return [r[::-1] for r in right]
    down = ["".join(col) for col in zip(*right)]
    return down if direction == "down" else down[::-1]

TAB_ICONS["Power"] = [                                 # a lightning bolt
    "................",
    "........#####...",
    ".......#ooo#....",
    "......#ooo#.....",
    ".....#ooo#......",
    "....#ooo#.......",
    "...#ooo######...",
    "...#ooooooooo#..",
    "...######ooo#...",
    ".......#ooo#....",
    "......#ooo#.....",
    ".....#oo#.......",
    "....#o#.........",
    "....##..........",
    "................",
    "................",
]

TAB_ICONS["Apps"] = [                                  # a rocket
    ".......##.......",
    "......####......",
    ".....##oo##.....",
    ".....#oooo#.....",
    ".....#o##o#.....",
    ".....#o##o#.....",
    ".....#oooo#.....",
    "....##oooo##....",
    "...###oooo###...",
    "..####oooo####..",
    "..##.######.##..",
    "..#...####...#..",
    "......#..#......",
    ".....##..##.....",
    "................",
    "................",
]

TAB_ICONS["Credits"] = [                               # a group of contributors
    "................",
    ".......##.......",
    "......#oo#......",
    "..##..#oo#..##..",
    ".#oo#..##..#oo#.",
    ".#oo#......#oo#.",
    "..##..####..##..",
    ".....#oooo#.....",
    ".###.#oooo#.###.",
    "#ooo##oooo##ooo#",
    "#ooo##oooo##ooo#",
    "#ooo##oooo##ooo#",
    "####.######.####",
    "................",
    "................",
    "................",
]


TAB_ICONS["Wiki"] = [                                  # a page of text
    "................",
    "..############..",
    "..#oooooooooo#..",
    "..#o########o#..",
    "..#oooooooooo#..",
    "..#o######ooo#..",
    "..#oooooooooo#..",
    "..#o########o#..",
    "..#oooooooooo#..",
    "..#o#####oooo#..",
    "..#oooooooooo#..",
    "..#o########o#..",
    "..#oooooooooo#..",
    "..############..",
    "................",
    "................",
]


TAB_ICONS["Library"] = [                               # books on a shelf
    "................",
    ".###..###.......",
    ".#o#..#o#.###...",
    ".#o####o#.#o##..",
    ".#o##o#o#.#oo#..",
    ".#o##o#o#..#o#..",
    ".#o##o#o#..#o##.",
    ".#o##o#o#..#oo#.",
    ".#o##o#o#...#o#.",
    ".#o##o#o#...#o#.",
    ".#o##o#o#...#oo#",
    ".########....###",
    "################",
    "oooooooooooooooo",
    "################",
    "................",
]


TAB_ICONS["IGA"] = [                                   # a browser window with a compass, for IGA
    "................",
    "################",
    "#o.o.o##########",
    "################",
    "#..............#",
    "#......oo......#",
    "#.....o##o.....#",
    "#....o#..#o....#",
    "#....o#..#o....#",
    "#.....o##o.....#",
    "#......oo......#",
    "#..............#",
    "################",
    "................",
    "................",
    "................",
]


TAB_ICONS["Media"] = [                                 # a screen with a play triangle, for the media player
    "................",
    ".##############.",
    ".#oooooooooooo#.",
    ".#oooooooooooo#.",
    ".#oo#ooooooooo#.",
    ".#oo##oooooooo#.",
    ".#oo###ooooooo#.",
    ".#oo####oooooo#.",
    ".#oo###ooooooo#.",
    ".#oo##oooooooo#.",
    ".#oo#ooooooooo#.",
    ".#oooooooooooo#.",
    ".#oooooooooooo#.",
    ".##############.",
    "................",
    "................",
]


TAB_ICONS["Terminal"] = [                              # a screen with a prompt and cursor, for the terminal
    "................",
    ".##############.",
    ".#oooooooooooo#.",
    ".#o##ooooooooo#.",
    ".#ooo##ooooooo#.",
    ".#ooooo##ooooo#.",
    ".#ooo##ooooooo#.",
    ".#o##ooooooooo#.",
    ".#oooooooooooo#.",
    ".#ooo#######oo#.",
    ".#oooooooooooo#.",
    ".#oooooooooooo#.",
    ".#oooooooooooo#.",
    ".##############.",
    "................",
    "................",
]


TAB_ICONS["Radio"] = [                                 # a radio set with an aerial, for the retro FM tuner
    "...........#....",
    "..........#.....",
    ".........#......",
    ".##############.",
    ".#oooooooooooo#.",
    ".#o##ooooooo#o#.",
    ".#o##ooooooo#o#.",
    ".#o##ooooo###o#.",
    ".#o##oooooo#oo#.",
    ".#o##ooooooooo#.",
    ".#oooooooooooo#.",
    ".##############.",
    "................",
    "................",
    "................",
    "................",
]


TAB_ICONS["Decoders"] = [                              # concentric signal rings round a decoded dot
    "................",
    "......####......",
    "....##....##....",
    "...#..####..#...",
    "..#..#....#..#..",
    "..#.#..##..#.#..",
    ".#.#..#..#..#.#.",
    ".#.#.#.oo.#.#.#.",
    ".#.#.#.oo.#.#.#.",
    ".#.#..#..#..#.#.",
    "..#.#..##..#.#..",
    "..#..#....#..#..",
    "...#..####..#...",
    "....##....##....",
    "......####......",
    "................",
]


TAB_ICONS["Transmit"] = [                              # an antenna mast radiating, for the gated transmit area
    "................",
    ".......##.......",
    "......####......",
    ".......##.......",
    "..o....##....o..",
    "...o...##...o...",
    "o...o..##..o...o",
    ".o...o.##.o...o.",
    "..o...####...o..",
    ".......##.......",
    "......#..#......",
    "......#..#......",
    ".....#....#.....",
    ".....#....#.....",
    "....#......#....",
    "................",
]


TAB_ICONS["Together"] = [                              # a globe with two people's marks on it
    "................",
    ".....######.....",
    "...##..#...##...",
    "..#...#.#....#..",
    "..#..#...#...#..",
    ".#..oo....#...#.",
    ".#..oo....#...#.",
    ".##############.",
    ".#...#....oo..#.",
    ".#...#....oo..#.",
    "..#..#...#...#..",
    "..#...#.#....#..",
    "...##..#...##...",
    ".....######.....",
    "................",
    "................",
]


TAB_ICONS["Ghost hunt"] = [                            # a bedsheet ghost, for the optional for-fun tab
    "................",
    ".....######.....",
    "....#......#....",
    "...#........#...",
    "...#.oo..oo.#...",
    "...#.oo..oo.#...",
    "...#........#...",
    "...#...oo...#...",
    "...#........#...",
    "...#........#...",
    "...#........#...",
    "...#........#...",
    "...#.##..##.#...",
    "...##..##..##...",
    "................",
    "................",
]


TAB_ICONS["Occupancy"] = [                         # a time by frequency heatmap
    "................",
    "................",
    ".##############.",
    ".#............#.",
    ".#.oo.....o...#.",
    ".#.oo....ooo..#.",
    ".#.o.....o.o..#.",
    ".#.oo...oo.o..#.",
    ".#..o....o....#.",
    ".#.ooo..ooo.o.#.",
    ".#..o....o..o.#.",
    ".#............#.",
    ".##############.",
    "..#..#..#..#....",
    "................",
    "................",
]


TAB_ICONS["Comms plan"] = [                        # a handset beside a list, for the comms plan
    "................",
    "...#............",
    "...#............",
    "...#............",
    ".#####..#######.",
    ".#...#..........",
    ".#.o.#..#######.",
    ".#...#..........",
    ".#####..#######.",
    ".#o.o#..........",
    ".#...#..#######.",
    ".#o.o#..........",
    ".#...#..#######.",
    ".#####..........",
    "................",
    "................",
]


TAB_ICONS["Satellites"] = [                        # an orbiting satellite over a dish, for satellite passes
    "................",
    "............ooo.",
    "...........o....",
    "..........o.....",
    "....#.....o.....",
    "...###....o.....",
    "..#####.........",
    ".###o###........",
    "..#####.........",
    "...###..........",
    "....#...........",
    "...###..........",
    "..#####.........",
    ".#######........",
    "................",
    "................",
]


TAB_ICONS["Favourites"] = [                        # a filled star, for saved frequencies and places
    "................",
    "................",
    ".......##.......",
    "......#oo#......",
    "....###oo###....",
    "...#oooooooo#...",
    "....#oooooo#....",
    ".....#oooo#.....",
    "....##oooo##....",
    "...##o#..#o##...",
    "..##.#....#.##..",
    ".#...........#..",
    "................",
    "................",
    "................",
    "................",
]


TAB_ICONS["Windows"] = [                           # two windows, one over the other
    "................",
    ".#########......",
    ".#ooooooo#......",
    ".#########......",
    ".#.......#......",
    ".#...#########..",
    ".#...#ooooooo#..",
    ".#...#########..",
    ".#####.......#..",
    ".....#.......#..",
    ".....#.......#..",
    ".....#.......#..",
    ".....#########..",
    "................",
    "................",
    "................",
]


TAB_ICONS["Files"] = [                             # a stack of pages, for saved files and notes
    "................",
    "...#######......",
    "...#ooooo##.....",
    "...#ooooo#o#....",
    "...#ooooo####...",
    "...#oooooooo#...",
    "...#o####ooo#...",
    "...#oooooooo#...",
    "...#o####ooo#...",
    "...#oooooooo#...",
    "...#o####ooo#...",
    "...#oooooooo#...",
    "...#oooooooo#...",
    "...########o#...",
    "................",
    "................",
]


TAB_ICONS["Offline maps"] = [                      # a folded, gridded map, for the offline tile saver
    "................",
    ".############...",
    ".#oo#ooo#ooo#...",
    ".#oo#ooo#ooo#...",
    ".#oo#o#####o#...",
    ".#oo#o#ooo#o#...",
    ".####o#ooo#o#...",
    ".#ooooo#ooo#....",
    ".#ooo##ooooo#...",
    ".#ooo#ooo###o#..",
    ".#####ooo#ooo#..",
    ".#ooooooo#ooo#..",
    ".#oo#####ooooo..",
    ".############...",
    "................",
    "................",
]


TAB_ICONS["Web access"] = [                        # a browser window over a padlock, for phone web access
    "................",
    "....########....",
    "....#oooooo#....",
    "....#o####o#....",
    "....#oooooo#....",
    "....#o####o#....",
    "....#oooooo#....",
    "....########....",
    "......####......",
    ".....#oooo#.....",
    "....##oooo##....",
    "...#oo####oo#...",
    "...#oooooooo#...",
    "...##########...",
    "................",
    "................",
]


TAB_ICONS["Tool index"] = [                        # a magnifier over a list, for the searchable tool index
    "................",
    ".....######.....",
    "....##oooo##....",
    "...#oo####oo#...",
    "...#o#oooo#o#...",
    "...#o#oooo#o#...",
    "...#oo####oo#...",
    "....##oooo#.....",
    ".....####o##....",
    ".........#o##...",
    "..........#o##..",
    "...........#o#..",
    "............##..",
    "................",
    "................",
    "................",
]


def tab_icon(name):
    return TAB_ICONS.get(name, TAB_ICONS["Home"])


def symbol(kind, which):
    if kind == "dpad":
        return variant(DPAD, "lr" if which == "lr" else "ud")
    if kind == "face":
        return face(which)
    return variant(TRACKBALL, which)


def chip_width(label):
    return max(24, 8 * len(label) + 12)


CARD_NAME = "WI-FI + BT CARD"


def key_rows(names, console=False):
    """Show the actions available in the current app context."""
    ctx = data.action_context(names, "Flipper" in (names or ()), console=console)
    return [(list(a.keys), a.label) for a in data.ACTIONS if a.group == "key" and a.is_available(ctx)]


def rail_rows(snapshot):
    """List the rail actions with the live state of each rail toggle."""
    rails = (snapshot or {}).get("rails") or {}
    rows = []
    for action in data.ACTIONS:
        if action.group != "rail":
            continue
        state = rails.get(action.arg) if action.id.startswith("rail-") else None
        rows.append((list(action.keys), action.label, state.upper() if state in ("on", "off") else ""))
    return rows


def companion_rows(comp_result, snapshot, pad_text, flip_shown=False, card=None):
    """[(name, state, kind)] with kind present, waiting or absent: the three fixed rows, the internal Wi-Fi and
    Bluetooth card when `card` says whether it is there (True or False), then any other device."""
    # aiov2_ctl calls the list "devices"; "companions" is what this page was first written against
    items = (comp_result.get("devices") or comp_result.get("companions")) if isinstance(comp_result, dict) else None
    items = [d for d in (items or []) if isinstance(d, dict)]
    flip = next((d for d in items if d.get("kind") == "flipper" or "flipper" in str(d.get("label") or d.get("name") or "").lower()), None)
    rows = []
    if flip or flip_shown:
        rows.append(("FLIPPER", ((flip or {}).get("tty") or "").replace("/dev/", "") or "found", "present"))
    pad = (pad_text or "").strip()
    if pad and "waiting" not in pad.lower():
        rows.append(("GAMEPAD", pad.replace("Gamepad: ", "")[:34], "present"))
    else:
        rows.append(("GAMEPAD", "waiting for a button", "waiting"))
    usb = ((snapshot or {}).get("rails") or {}).get("USB")
    rows.append(("USB RAIL", "on" if usb == "on" else "off", "present" if usb == "on" else "absent"))
    if card is not None:                       # the card is powered by the USB rail: off with it, on with it
        rows.append((CARD_NAME, "ready", "present") if card else
                    (CARD_NAME, "not found yet", "waiting") if usb == "on" else
                    (CARD_NAME, "off with the USB rail", "absent"))
    for d in items:
        if d is flip:
            continue
        label = str(d.get("label") or d.get("name") or "device")
        rows.append((label.upper()[:18], str(d.get("tty", "")).replace("/dev/", "") or "found", "present"))
    return rows


def build(win, card):
    """The Help page widget and a refresh(names, comp_result, snapshot, pad_text) function. Qt is imported here."""
    from PyQt6.QtCore import QPoint, QRect, Qt
    from PyQt6.QtGui import QColor, QImage, QPainter, QPixmap
    from PyQt6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QSizePolicy, QVBoxLayout,
                                 QPushButton, QWidget)
    from . import skin, style

    cache = {}

    def tokens():
        return style.TOKENS["dark" if getattr(win, "theme", "dark") == "dark" else "light"]

    def pixmap(rows, scale=1):
        t = tokens()
        key = ("".join(rows), t["text"], t["accent"], scale)
        if key not in cache:
            img = QImage(16, 16, QImage.Format.Format_ARGB32)
            img.fill(0)
            for y, row in enumerate(rows):
                for x, c in enumerate(row):
                    if c in "#o":
                        img.setPixelColor(x, y, QColor(t["text"] if c == "#" else t["accent"]))
            pm = QPixmap.fromImage(img)
            if scale > 1:
                pm = pm.scaled(16 * scale, 16 * scale, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
            cache[key] = pm
        return cache[key]

    def font():
        return style.pixel_font(16)

    class Row(QWidget):
        """Keys on the left, a gap, then what they do. Drawn in one go so the baselines and spacing always match."""

        def __init__(self, keys=(), icon=None, text="", keycol=136, height=28, symbol_rows=None, numeric=False,
                     state=""):
            super().__init__()
            self.keys, self.icon, self.text, self.keycol = list(keys), icon, text, keycol
            self.setAccessibleName(" ".join((*keys, text, state)))
            self.state = state                                  # ON or OFF at the right-hand end, or nothing
            self.symbol_rows, self.numeric = symbol_rows, numeric
            self.setFixedHeight(height)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            t, f = tokens(), font()
            p.setFont(f)
            h = self.height()
            x = 0
            if self.symbol_rows is not None:
                pm = pixmap(self.symbol_rows, 2)
                p.drawPixmap(x, (h - pm.height()) // 2, pm)
            for k in self.keys:
                if k in ("+", "/"):
                    p.setPen(QColor(t["muted"]))
                    p.drawText(QRect(x, 0, 20, h), Qt.AlignmentFlag.AlignCenter, k)
                    x += 20
                    continue
                w, ch = chip_width(k), 24
                y = (h - ch) // 2
                border, face_c = QColor(t["border"]), QColor(t["row"])
                p.fillRect(x + 1, y, w - 2, 1, border)
                p.fillRect(x + 1, y + ch - 1, w - 2, 1, border)
                p.fillRect(x, y + 1, 1, ch - 2, border)
                p.fillRect(x + w - 1, y + 1, 1, ch - 2, border)
                p.fillRect(x + 1, y + 1, w - 2, ch - 5, face_c.lighter(125))
                p.fillRect(x + 1, y + ch - 4, w - 2, 3, face_c.darker(160))
                p.fillRect(x + 1, y + 1, w - 2, 1, face_c.lighter(160))
                p.fillRect(x + 1, y + 1, 1, ch - 5, face_c.lighter(160))
                p.setPen(QColor(t["accent"] if self.numeric else t["text"]))
                p.drawText(QRect(x, y, w, ch - 3), Qt.AlignmentFlag.AlignCenter, k)
                x += w + 4
            x = max(x + 8, self.keycol + 12) if self.keys else (36 if self.symbol_rows is not None else x)
            if self.icon is not None:
                pm = pixmap(self.icon, 1)
                p.drawPixmap(x, (h - 16) // 2, pm)
                x += 24
            p.setPen(QColor(t["text"]))
            p.drawText(QRect(x, 0, self.width() - x, h), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text)
            if self.state:
                p.setPen(QColor(style.good_colour(getattr(win, "theme", "dark")) if self.state == "ON"
                                else t["muted"]))
                p.drawText(QRect(0, 0, self.width() - 4, h),
                           Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, self.state)
            p.end()

    class Status(QWidget):
        """An LED, a capital name, a dotted leader and the state on the right."""

        def __init__(self, name, state, kind):
            super().__init__()
            self.name, self.state, self.kind = name, state, kind
            self.setAccessibleName(f"{name} {state}")
            self.setFixedHeight(28)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            t, h = tokens(), self.height()
            p.setFont(font())
            colour = {"present": style.good_colour(getattr(win, "theme", "dark")), "waiting": t["accent2"],
                      "absent": t["muted"]}[self.kind]
            y = (h - 10) // 2
            if self.kind == "absent":
                p.fillRect(0, y, 10, 10, QColor(t["muted"]))
                p.fillRect(2, y + 2, 6, 6, QColor(t["card"]))
            else:
                p.fillRect(0, y, 10, 10, QColor("#111111"))
                p.fillRect(1, y + 1, 8, 8, QColor(colour))
                p.fillRect(1, y + 1, 2, 2, QColor(colour).lighter(160))
            p.setPen(QColor(t["text"]))
            p.drawText(QRect(20, 0, 160, h), Qt.AlignmentFlag.AlignVCenter, self.name)
            state_w = 9 * len(self.state)
            p.setPen(QColor(t["muted"]))
            p.drawText(QRect(0, 0, self.width(), h), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, self.state)
            lead_from, lead_to = 20 + 9 * len(self.name) + 8, self.width() - state_w - 8
            for x in range(lead_from, max(lead_from, lead_to), 6):
                p.fillRect(x, h // 2 + 6, 2, 2, QColor(t["border"]))
            p.end()

    page = QWidget()
    grid = QGridLayout(page)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setSpacing(8)
    tabs_box, tabs_l = card("Tabs")
    keys_box, keys_l = card("Keys")
    rails_box, rails_l = card("Rails")
    buttons_box, buttons_l = card("uConsole buttons")
    comp_box, comp_l = card("Companions")
    tab_rows, comp_rows, key_widgets, rail_widgets = [], [], [], []
    for kind, which, text in BUTTONS:
        buttons_l.addWidget(Row((), None, text, height=32, symbol_rows=symbol(kind, which)))
    note = QLabel(PAD_NOTE)
    note.setWordWrap(True)
    note.setStyleSheet(f"font-size: 10pt; color: {tokens()['accent2']};")
    buttons_l.addWidget(note)
    buttons_l.addStretch(1)
    grid.addWidget(tabs_box, 0, 0, 2, 1)
    grid.addWidget(keys_box, 0, 1)
    grid.addWidget(rails_box, 1, 1)
    grid.addWidget(buttons_box, 0, 2)
    grid.addWidget(comp_box, 1, 2)
    dir_box, dir_l = card("Tab descriptions")
    directory = dict(DIRECTORY)
    for name, purpose in TAB_PURPOSE.items():
        text = f"{name}: {purpose}"
        row = Row((), tab_icon(name), text, keycol=36)
        if name in ("Wi-Fi+", "Flipper", "Marauder"):
            row.setProperty("requiresVisibleTab", name)
        if name in directory:
            row.setToolTip(directory[name])
            row.setAccessibleDescription(directory[name])
        dir_l.addWidget(row)
    dir_note = QLabel(DIRECTORY_NOTE)
    dir_note.setWordWrap(True)
    dir_note.setStyleSheet(f"font-size: 10pt; color: {tokens()['accent2']};")
    dir_l.addWidget(dir_note)
    dir_l.addStretch(1)
    tip_row = QHBoxLayout()
    tip_tag = QLabel("TIP")
    tip_tag.setObjectName("tag")
    tip_label = QLabel(TIP)
    tip_label.setStyleSheet("font-size: 11pt;")
    tip_row.addWidget(tip_tag)
    tip_row.addWidget(tip_label, 1)
    grid.addWidget(dir_box, 2, 0, 1, 3)
    grid.addLayout(tip_row, 3, 0, 1, 3)
    for col, stretch in enumerate((3, 4, 4)):
        grid.setColumnStretch(col, stretch)
    grid.setRowStretch(0, 5)
    grid.setRowStretch(1, 3)
    state = {"names": None, "keys": None, "rails": None}

    def clear(layout, widgets):
        for w in widgets:
            layout.removeWidget(w)
            w.deleteLater()
        widgets.clear()
        while layout.count() and layout.itemAt(layout.count() - 1).spacerItem():      # the closing stretch
            layout.takeAt(layout.count() - 1)

    search = QLineEdit()
    search.setPlaceholderText("Filter Help")
    search.setAccessibleName("Filter Help")
    search.setClearButtonEnabled(True)
    index = QPushButton("Tool index")
    index.hide()

    def open_index():
        names = getattr(win, "names", ())
        if "Tool index" in names:
            win.goto(names.index("Tool index"))
            win.pages["Tool index"].find_tool(search.text())

    index.clicked.connect(open_index)
    empty = QLabel("No matching Help entries.")
    empty.hide()

    def filter_help():
        terms = search.text().casefold().split()
        any_match = False
        for box, category in ((tabs_box, "tabs"), (keys_box, "keys"), (rails_box, "rails"),
                              (buttons_box, "uConsole buttons"), (comp_box, "companions"),
                              (dir_box, "tab descriptions")):
            matches = False
            for row in box.findChildren(Row) + box.findChildren(Status):
                required = row.property("requiresVisibleTab")
                visible = (not required or required in (state["names"] or ())) and data.action_matches(
                    search.text(), category, row.accessibleName(), row.accessibleDescription(),
                    row.accessibleName().replace(" + ", "+"))
                row.setVisible(visible)
                matches |= visible
            box.setVisible(matches or not terms)
            any_match |= matches
        note.setVisible(not terms)
        dir_note.setVisible(not terms)
        tip_match = all(term in TIP.casefold() for term in terms)
        tip_tag.setVisible(tip_match)
        tip_label.setVisible(tip_match)
        empty.setVisible(bool(terms) and not (any_match or tip_match))

    search.textChanged.connect(filter_help)

    def refresh(names, comp_result, snapshot, pad_text):
        if state["names"] != tuple(names):
            state["names"] = tuple(names)
            index.setVisible("Tool index" in names)
            clear(tabs_l, tab_rows)
            ctx = data.action_context(names)
            for a in data.ACTIONS:
                if a.group != "tab" or not a.is_available(ctx):
                    continue
                name = names[a.arg]
                r = Row(list(a.keys), tab_icon(name), a.display_label(ctx), keycol=36, numeric=True)
                tabs_l.addWidget(r)
                tab_rows.append(r)
            for keys, text in GENERAL_KEYS:
                r = Row(keys, None, text, keycol=112)
                tabs_l.addWidget(r)
                tab_rows.append(r)
            tabs_l.addStretch(1)
        wanted = key_rows(names, bool(getattr(win, "console_available", lambda: False)()))
        if state["keys"] != wanted:                              # a key for a tab that is not there is left out
            state["keys"] = wanted
            clear(keys_l, key_widgets)
            for keys, text in wanted:
                r = Row(keys, None, text, keycol=84)
                keys_l.addWidget(r)
                key_widgets.append(r)
            keys_l.addStretch(1)
        wanted = rail_rows(snapshot)
        if state["rails"] != wanted:                             # each rail's key says whether it is on now
            state["rails"] = wanted
            clear(rails_l, rail_widgets)
            for keys, text, on in wanted:
                r = Row(keys, None, text, keycol=100, state=on)
                rails_l.addWidget(r)
                rail_widgets.append(r)
            rails_l.addStretch(1)
        clear(comp_l, comp_rows)
        has_card = getattr(win, "bt_available", None)
        for name, st, kind in companion_rows(comp_result, snapshot, pad_text, flip_shown="Flipper" in names,
                                             card=has_card() if callable(has_card) else None):
            r = Status(name, st, kind)
            comp_l.addWidget(r)
            comp_rows.append(r)
        comp_l.addStretch(1)
        filter_help()
        page.update()

    area = QScrollArea()                       # the directory makes the page taller than the screen can be
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidget(page)
    panel = QWidget()
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(0, 0, 0, 0)
    filters = QHBoxLayout()
    filters.addWidget(search, 1)
    filters.addWidget(index)
    layout.addLayout(filters)
    layout.addWidget(empty)
    layout.addWidget(area, 1)
    return panel, refresh
