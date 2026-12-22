"""An ASCII reef for the screensaver: a clownfish that lives in an anemone, a crab on the sand, a jellyfish
drifting over, weed and bubbles, all made of text characters and simulated on every frame.

The look and the behaviour follow ASCII Reef by a0s (github.com/a0s/ascii-reef), a macOS screen saver. This is a
fresh version in plain Python, flat rather than modelled in three dimensions. The outline of the fish, where its
bars, fins and eye sit, and the characters it is shaded with are adapted from the original, which is:

    MIT License, Copyright (c) 2026 a0s

The full notice is in CREDITS.md.

Everything above paint() is plain Python with its own random numbers, so a reef started from the same seed always
plays the same way and can be tested without a screen. Lengths across are in character cells and heights in rows.
A cell is twice as tall as it is wide, so one row counts as two cells wherever a distance or a shape is worked out.
"""
import math
import random

COLS, ROWS = 160, 45                    # the grid the scene is designed for: 8x16 characters on 1280x720
SHADES = 6                              # brightness steps each colour comes in
MAX_STEP = 0.1                          # the longest stretch simulated in one go; a longer gap is split up

# What a colour is for. Each is a name from the app's palette, so the reef follows the theme.
ROLES = ("sand", "body", "bar", "fin", "eye", "arm", "crab", "jelly", "heart", "weed", "water", "fan")
SAND, BODY, BAR, FIN, EYE, ARM, CRAB, JELLY, HEART, WEED, WATER, FAN = (i * SHADES for i in range(len(ROLES)))
EMPTY = (" ", 0)

BODY_RAMP = "-=+#@&%8BQ"               # dark to light
ARM_FINE = 60                           # an arm has moved once it has turned a sixtieth of a radian
ARM_RAMP = "800ooii;:"                 # the lit side of an arm across to the shaded one
CRAB_RAMP = "+x#%@@"

# Half the height of the fish along its length, from the nose to the root of the tail, for a body one long.
PROFILE = ((0.0, 0.0), (0.02, 0.074), (0.06, 0.124), (0.12, 0.168), (0.20, 0.206), (0.30, 0.236), (0.42, 0.248),
           (0.55, 0.236), (0.68, 0.194), (0.80, 0.132), (0.90, 0.086), (1.0, 0.070))
FISH_LENGTH = 46.0
SCARE, CALM = 34.0, 42.0                # the crab's claws go up when the fish is this close, and down past that


def clamp(value, lo, hi):
    return lo if value < lo else hi if value > hi else value


def ease(value, target, rate, dt):
    """`value` moved towards `target`, the same whatever the frame rate."""
    return target + (value - target) * math.exp(-rate * dt)


def distance(ax, ay, bx, by):
    """How far apart two places are, in cells, with a row counted as two."""
    return math.hypot(ax - bx, (ay - by) * 2)


def half_height(s):
    """Half the height of the fish at `s` along it: 0 at the nose, 1 at the root of the tail."""
    if s <= 0:
        return 0.0
    for (s0, h0), (s1, h1) in zip(PROFILE, PROFILE[1:]):
        if s < s1:
            return h0 + (h1 - h0) * (s - s0) / (s1 - s0)
    return PROFILE[-1][1]


HEIGHTS = tuple(half_height(i / 100) for i in range(101))


def back_fin(s):
    """How far the fin on the back stands up from the body: two lobes with a notch between them."""
    if not 0.24 < s < 0.83:
        return 0.0
    u = (s - 0.24) / 0.57
    one = 0.12 * math.sin(math.pi * u / 0.52) ** 0.55 if u < 0.52 else 0.0
    two = 0.15 * math.sin(math.pi * (u - 0.42) / 0.58) ** 0.6 if 0.42 < u < 1 else 0.0
    return max(one, two, 0.03)


def belly_fin(s):
    """How far the fins underneath hang down: one below the belly and one below the root of the tail."""
    if 0.60 < s < 0.86:
        return 0.03 + 0.10 * math.sin(math.pi * (s - 0.60) / 0.26) ** 0.6
    return max(0.0, 0.13 * (1 - abs((s - 0.46) / 0.12)))


BACK_FIN = tuple(back_fin(i / 100) for i in range(101))
BELLY_FIN = tuple(belly_fin(i / 100) for i in range(101))


def slope_char(dx, dy):
    """The stroke that runs in a direction: dx in cells, dy in rows, down being positive."""
    dy *= 2
    if abs(dy) < abs(dx) * 0.45:
        return "-"
    if abs(dx) < abs(dy) * 0.4:
        return "|"
    return "\\" if (dx > 0) == (dy > 0) else "/"


def grid_size(width, height):
    """(columns, rows, character height in pixels) for a screen: always one of the pixel font's crisp sizes,
    and near the size the scene is designed for, so a bigger screen gets bigger characters and not more work."""
    px = 32 if height >= 1300 else 24 if height >= 1000 else 16
    return max(20, -(-width // (px // 2))), max(12, -(-height // px)), px


# ---- the scene -------------------------------------------------------------------------------------------------
class Grid:
    """A character and an ink for every cell. An ink is a role plus a brightness, as one small number."""

    def __init__(self, cols, rows, cells=None):
        self.cols, self.rows = cols, rows
        self.cells = list(cells) if cells is not None else [EMPTY] * (cols * rows)

    def put(self, x, y, char, ink):
        x, y = int(x), int(y)
        if 0 <= x < self.cols and 0 <= y < self.rows:
            self.cells[y * self.cols + x] = (char, ink)

    def text(self):
        """The scene as lines of plain text."""
        return ["".join(c for c, _ in self.cells[r * self.cols:(r + 1) * self.cols]) for r in range(self.rows)]

    def line(self, x0, y0, x1, y1, ink, char=None):
        """A stroke from one place to another, drawn with the character that leans the same way."""
        dx, dy = x1 - x0, y1 - y0
        steps = max(1, int(max(abs(dx), abs(dy)) + 0.5))
        char = char or slope_char(dx, dy)
        for i in range(steps + 1):
            self.put(x0 + dx * i / steps, y0 + dy * i / steps, char, ink)


class Reef:
    """Everything that moves, and where it is. Made by new_reef(), moved on by step(), drawn by render()."""


def new_reef(cols=COLS, rows=ROWS, seed=None):
    """A reef laid out for a grid of this size. The same seed gives the same reef and the same life in it."""
    reef = Reef()
    rng = reef.rng = random.Random(seed)
    reef.cols, reef.rows, reef.t = cols, rows, 0.0
    k = reef.scale = clamp(min(cols / COLS, rows / ROWS), 0.35, 2.0)
    reef.sand = rows * 0.80                              # the row the sand begins at
    side = rng.choice((-1, 1))
    reef.home = (cols * (0.5 + side * rng.uniform(0.13, 0.19)), rows * 0.86)

    # The arms of the anemone: where each is rooted across the base (-1 to 1), its length, thickness and lean.
    arms = []
    for i in range(17):
        u = (i + 0.5) / 17 * 2 - 1
        arms.append({"u": u + rng.uniform(-0.05, 0.05), "length": k * (17.5 - 6.0 * u * u + rng.uniform(-2.5, 2.0)),
                     "width": k * rng.uniform(4.4, 6.0), "phase": rng.uniform(0, 6.28), "speed": rng.uniform(0.45, 0.8),
                     "lean": u * 1.15 + rng.uniform(-0.1, 0.1), "push": 0.0, "front": i % 3 == 1})
    reef.arms = sorted(arms, key=lambda a: (a["front"], -abs(a["u"])))

    reef.weed = []
    for centre, count in ((cols * (0.5 - side * 0.40), 6), (cols * (0.5 + side * 0.45), 4)):
        for i in range(count):
            reef.weed.append({"x": centre + (i - count / 2) * 3.4 * k + rng.uniform(-1, 1),
                              "y": reef.sand + rng.uniform(0.5, 3.5) * k, "height": int(k * rng.uniform(9, 21)),
                              "phase": rng.uniform(0, 6.28), "speed": rng.uniform(0.5, 0.8)})
    reef.vents = [(rng.uniform(0.1, 0.9) * cols, reef.sand + rng.uniform(1, 4) * k) for _ in range(3)]
    reef.vent_wait = [rng.uniform(0.5, 6) for _ in reef.vents]
    reef.motes = [{"x": rng.uniform(0, cols), "y": rng.uniform(0, reef.sand), "phase": rng.uniform(0, 6.28),
                   "drift": rng.uniform(0.3, 1.1), "char": rng.choice("..+*")} for _ in range(max(6, cols // 5))]
    reef.bubbles = []

    reef.fish = {"x": cols * (0.5 - side * 0.12), "y": rows * 0.42, "vx": 0.0, "vy": 0.0, "facing": float(-side),
                 "turn": -side, "size": 1.0, "phase": 0.0, "effort": 0.5, "mood": "cruise", "left": 6.0,
                 "tx": cols * (0.5 - side * 0.2), "ty": rows * 0.35, "tsize": 1.0, "legs": 0, "breath": 3.0}
    reef.crab = {"x": cols * (0.5 - side * 0.16), "y": rows * 0.915, "tx": cols * (0.5 - side * 0.16), "raise": 0.0,
                 "scared": False, "walk": 0.0, "speed": 0.0, "wait": rng.uniform(3, 7), "pick": 0.0}
    reef.jelly = {"x": cols * rng.uniform(0.3, 0.7), "y": rows * 0.22, "way": rng.choice((-1, 1)), "phase": 0.0,
                  "rise": 0.0, "wait": 0.0}
    reef.floor = paint_floor(reef)
    return reef


def fish_length(reef):
    return FISH_LENGTH * reef.scale * reef.fish["size"]


def lowest(reef, x, length):
    """As low as the fish may be at `x`: its belly over the sand, and over the crab where the crab is."""
    low = reef.sand - length * 0.10
    crab = reef.crab
    near = clamp(1.4 - abs(x - crab["x"]) / (length * 0.6), 0.0, 1.0)
    return low - near * 3.0 * reef.scale


# ---- moving on -------------------------------------------------------------------------------------------------
def step(reef, dt):
    """Move the whole reef on by `dt` seconds."""
    dt = clamp(dt, 0.0, 1.0)
    while dt > 1e-9:
        part = min(dt, MAX_STEP)
        reef.t += part
        step_fish(reef, part)
        step_crab(reef, part)
        step_jelly(reef, part)
        step_arms(reef, part)
        step_bubbles(reef, part)
        dt -= part


def choose(reef):
    """Where the fish goes next: about the reef, home to its anemone, up to the glass, or down to see the crab."""
    rng, fish, k = reef.rng, reef.fish, reef.scale
    fish["legs"] += 1
    roll = rng.random()
    if fish["mood"] == "cruise" and fish["legs"] > 1 and roll < 0.34:
        mood = "home"
        fish["tx"], fish["ty"] = reef.home[0] + rng.uniform(-3, 3) * k, reef.home[1] - rng.uniform(13, 15) * k
        fish["tsize"], fish["left"] = 0.92, rng.uniform(9, 14)
    elif fish["mood"] == "cruise" and roll < 0.52:
        mood = "crab"
        side = 1 if fish["x"] > reef.crab["x"] else -1
        fish["tx"], fish["ty"] = reef.crab["x"] + side * 9 * k, reef.rows * 0.63
        fish["tsize"], fish["left"] = 0.95, rng.uniform(7, 10)
    elif fish["mood"] == "cruise" and roll < 0.68:
        mood = "glass"
        fish["tx"], fish["ty"] = reef.cols * rng.uniform(0.38, 0.62), reef.rows * rng.uniform(0.36, 0.44)
        fish["tsize"], fish["left"] = 1.45, rng.uniform(7, 10)
    else:
        mood = "cruise"
        across = rng.uniform(0.17, 0.42)
        fish["tx"] = reef.cols * (0.5 + (across if fish["x"] < reef.cols / 2 else -across))
        fish["ty"], fish["tsize"] = reef.rows * rng.uniform(0.2, 0.62), rng.uniform(0.8, 1.1)
        fish["left"] = rng.uniform(6, 11)
    fish["mood"] = mood


def step_fish(reef, dt):
    fish, k = reef.fish, reef.scale
    fish["left"] -= dt
    dx, dy = fish["tx"] - fish["x"], fish["ty"] - fish["y"]
    away = math.hypot(dx, dy * 2)
    if fish["left"] <= 0 or (fish["mood"] == "cruise" and away < 6 * k):
        choose(reef)
        dx, dy = fish["tx"] - fish["x"], fish["ty"] - fish["y"]
        away = math.hypot(dx, dy * 2)
    # Swim for the target, slowing as it is reached, and only as fast as the way it is facing allows.
    pace = min(17.0 * k, away * 0.75) * (0.35 + 0.65 * abs(fish["facing"]))
    unit = max(away, 1e-6)
    fish["vx"] = ease(fish["vx"], dx / unit * pace, 1.5, dt)
    fish["vy"] = ease(fish["vy"], dy / unit * pace * 0.8 + 0.35 * k * math.sin(reef.t * 1.3), 1.5, dt)
    fish["x"] += fish["vx"] * dt
    fish["y"] += fish["vy"] * dt
    fish["size"] = ease(fish["size"], fish["tsize"], 0.55, dt)
    if abs(dx) > 7 * k:
        fish["turn"] = 1 if dx > 0 else -1
    fish["facing"] = clamp(fish["facing"] + clamp(fish["turn"] - fish["facing"], -1.9 * dt, 1.9 * dt), -1.0, 1.0)
    fish["effort"] = ease(fish["effort"], clamp(math.hypot(fish["vx"], fish["vy"] * 2) / (15 * k), 0.15, 1.0), 2.0, dt)
    fish["phase"] = (fish["phase"] + dt * (2.5 + 8.0 * fish["effort"])) % (200 * math.pi)
    # Keep all of it in the picture and off the sand.
    length = fish_length(reef)
    half, tall = min(length * 0.68, reef.cols * 0.5), min(length * 0.20, reef.rows * 0.4)
    fish["x"] = clamp(fish["x"], half, reef.cols - half)
    fish["y"] = clamp(fish["y"], tall, max(tall, lowest(reef, fish["x"], length)))
    fish["breath"] -= dt
    if fish["breath"] <= 0:
        fish["breath"] = reef.rng.uniform(3, 9)
        for _ in range(reef.rng.randint(1, 3)):
            add_bubble(reef, fish["x"] + fish["facing"] * length * 0.52, fish["y"])


def step_crab(reef, dt):
    crab, rng, k = reef.crab, reef.rng, reef.scale
    fish = reef.fish
    near = distance(crab["x"], crab["y"], fish["x"], fish["y"])
    crab["scared"] = near < (CALM if crab["scared"] else SCARE) * k
    crab["raise"] = ease(crab["raise"], 1.0 if crab["scared"] else 0.0, 4.0 if crab["scared"] else 1.4, dt)
    crab["wait"] -= dt
    if crab["wait"] <= 0 and not crab["scared"]:
        crab["wait"] = rng.uniform(8, 16)
        spot = crab["x"] + rng.choice((-1, 1)) * rng.uniform(16, 45) * k
        crab["tx"] = clamp(spot, reef.cols * 0.14, reef.cols * 0.86)
    dx = crab["tx"] - crab["x"]
    wanted = 0.0 if crab["scared"] or abs(dx) < 0.4 else math.copysign(min(15.0 * k, abs(dx) * 3), dx)
    crab["speed"] = ease(crab["speed"], wanted, 6.0, dt)
    crab["x"] = clamp(crab["x"] + crab["speed"] * dt, reef.cols * 0.1, reef.cols * 0.9)
    crab["walk"] += crab["speed"] * dt * 0.55 / k
    crab["pick"] += dt


def step_jelly(reef, dt):
    jelly, rng, k = reef.jelly, reef.rng, reef.scale
    if jelly["wait"] > 0:
        jelly["wait"] -= dt
        return
    before = jelly["phase"]
    jelly["phase"] += dt * 1.9
    push = max(0.0, math.sin(jelly["phase"]))            # it climbs as the bell closes and sinks between
    jelly["rise"] = ease(jelly["rise"], push * 2.6 * k, 3.0, dt)
    pull = (jelly["y"] - reef.rows * 0.22) * 0.05        # and never strays far from its own depth
    jelly["y"] += (0.82 * k - jelly["rise"] - pull) * dt
    jelly["x"] += jelly["way"] * (0.8 + 1.5 * push) * k * dt
    if int(before / 60) != int(jelly["phase"] / 60) and rng.random() < 0.3:
        jelly["way"] = -jelly["way"]
    margin = 16 * k
    if (jelly["way"] > 0 and jelly["x"] > reef.cols + margin) or (jelly["way"] < 0 and jelly["x"] < -margin):
        jelly["wait"] = rng.uniform(5, 20)
        jelly["way"] = rng.choice((-1, 1))
        jelly["x"] = -margin if jelly["way"] > 0 else reef.cols + margin
        jelly["y"] = reef.rows * rng.uniform(0.16, 0.36)


def step_arms(reef, dt):
    """The arms lean out of the way of the fish and come back once it has gone."""
    fish, k = reef.fish, reef.scale
    for arm in reef.arms:
        tip_x = reef.home[0] + arm["u"] * 13 * k + arm["lean"] * arm["length"]
        gap = tip_x - fish["x"]
        away = distance(tip_x, reef.home[1] - arm["length"] * 0.8, fish["x"], fish["y"])
        near = clamp(1.3 - away / (26 * k), 0.0, 1.0)
        arm["push"] = ease(arm["push"], math.copysign(near * 0.55, gap), 2.2, dt)


def add_bubble(reef, x, y):
    if len(reef.bubbles) < 60:
        reef.bubbles.append({"x": x + reef.rng.uniform(-1, 1), "y": y, "phase": reef.rng.uniform(0, 6.28),
                             "speed": reef.rng.uniform(3.5, 6.0) * reef.scale, "age": 0.0})


def step_bubbles(reef, dt):
    rng = reef.rng
    for i, (x, y) in enumerate(reef.vents):
        reef.vent_wait[i] -= dt
        if reef.vent_wait[i] <= 0:
            add_bubble(reef, x, y)
            reef.vent_wait[i] = rng.uniform(0.25, 0.7) if rng.random() < 0.8 else rng.uniform(4, 10)
    for bubble in reef.bubbles:
        bubble["age"] += dt
        bubble["y"] -= bubble["speed"] * min(1.0, 0.3 + bubble["age"]) * dt
    reef.bubbles = [b for b in reef.bubbles if b["y"] > -1]
    for mote in reef.motes:
        mote["x"] = (mote["x"] - mote["drift"] * dt) % reef.cols


# ---- drawing into the grid -------------------------------------------------------------------------------------
def paint_floor(reef):
    """The sand and the sea fans, which never move: worked out once and copied under every frame."""
    grid = Grid(reef.cols, reef.rows)
    rng, k = random.Random(reef.rng.random()), reef.scale
    a, b = rng.uniform(0, 6.28), rng.uniform(0, 6.28)
    for x in range(reef.cols):
        swell = math.sin(x / (21 * k) + a) * 0.9 + math.sin(x / (8.5 * k) + b) * 0.35
        top = int(reef.sand + swell * k)
        for y in range(max(0, top), reef.rows):
            deep = (y - top) / max(1, reef.rows - top)
            ripple = math.sin(x / (13 * k) + (y - top) * 1.7 + a) + math.sin(x / 5.0 - y * 0.9 + b) * 0.35
            if y == top:
                grid.put(x, y, ":" if ripple > -0.4 else ".", SAND + 4)
            elif ripple > 0.75:
                grid.put(x, y, ":", SAND + 3 + (rng.random() < 0.2))
            elif (x + y) % 2 == 0 or ripple > 0.2:
                grid.put(x, y, ".", SAND + (3 if deep < 0.5 else 2))
    away = -1 if reef.home[0] > reef.cols / 2 else 1
    for x, y, tall in ((reef.cols * (0.5 + away * 0.24), reef.sand + 1.5 * k, 8.5),
                       (reef.cols * (0.5 - away * 0.34), reef.sand + 1.0 * k, 7.0)):
        sea_fan(grid, rng, x, y, 0.0, tall * k * 0.45, 0)
    return grid


def sea_fan(grid, rng, x, y, lean, length, depth):
    """A branching red fan, each branch forking into two shorter ones."""
    x1, y1 = x + math.sin(lean) * length * 2, y - math.cos(lean) * length
    grid.line(x, y, x1, y1, FAN + 2 + min(depth, 2))
    if depth == 3 or length < 1.0:
        grid.put(x1, y1, rng.choice("o*"), FAN + 5)
        return
    for way in (-1, 1):
        bend, shorter = way * rng.uniform(0.35, 0.6), rng.uniform(0.6, 0.78)
        sea_fan(grid, rng, x1, y1, lean * 0.8 + bend, length * shorter, depth + 1)


def draw_water(reef, grid):
    """Shafts of light slanting down from the surface, and specks drifting by."""
    t, k = reef.t, reef.scale
    deep = reef.rows * 0.52
    for i, (centre, width) in enumerate(((0.10, 9), (0.33, 6), (0.62, 11), (0.88, 7))):
        x0 = (centre + 0.03 * math.sin(t * 0.07 + i * 2)) * reef.cols + deep * 0.5
        glow = 0.5 + 0.5 * math.sin(t * 0.23 + i * 1.9)
        reach = int(deep * (0.55 + 0.45 * glow))
        for y in range(reach):
            shade = 3.4 * glow * (1 - y / reach)
            if shade < 0.5:
                break
            for j in range(0, int(width * k), 3):
                if (y * 5 + j * 7 + i) % 11 < 6:
                    grid.put(x0 - y * 0.55 + j, y, "/", WATER + int(clamp(shade, 0, 3)))
    for mote in reef.motes:
        shine = 0.5 + 0.5 * math.sin(t * 0.9 + mote["phase"])
        if shine > 0.25:
            grid.put(mote["x"], mote["y"] + math.sin(t * 0.3 + mote["phase"]), mote["char"], WATER + int(1 + 3 * shine))


def draw_weed(reef, grid):
    t = reef.t
    for strand in reef.weed:
        tall = max(3, strand["height"])
        before = strand["x"]
        for i in range(tall):
            up = i / tall
            x = strand["x"] + math.sin(t * strand["speed"] + strand["phase"] - i * 0.28) * 2.6 * up * reef.scale
            y = strand["y"] - i
            ink = WEED + int(2 + 3 * up)
            grid.put(x, y, slope_char(x - before, -0.6) if i else "|", ink)
            if i % 2 and i < tall - 1:                   # a leaf to alternate sides
                left = (i // 2) % 2
                grid.put(x + (-1 if left else 1), y, "(" if left else ")", ink - 1)
            before = x


def draw_jelly(reef, grid):
    """A moon jellyfish: a bell that closes and springs back, with the arms and tentacles trailing behind."""
    jelly, k = reef.jelly, reef.scale
    if jelly["wait"] > 0:
        return
    shut = max(0.0, math.sin(jelly["phase"] + 0.5))
    wide, tall = (12.5 - 3.2 * shut) * k, (6.0 + 1.0 * shut) * k
    cx, cy = jelly["x"], jelly["y"]
    # The tentacles hang from the rim and swing after the bell, each bend travelling down them.
    for i in range(9):
        u = (i - 4) / 4
        x, before = cx + u * wide * 0.86, None
        length = int((9 + 3.5 * math.cos(i * 2.1)) * k)
        for j in range(length):
            down = j / max(1, length)
            bend = math.sin(jelly["phase"] - j * 0.42 + i * 0.5) * 1.5 * down - jelly["way"] * down * down * 5
            now = x + bend * k + u * -1.5 * down
            char = slope_char(now - before, 0.55) if before is not None else "|"
            grid.put(now, cy + 1 + j, char, JELLY + int(4 - 3.4 * down))
            before = now
    for i in (-1, 0, 1):                                 # the frilled arms in the middle are shorter
        for j in range(int(6 * k)):
            now = cx + i * 3 * k + math.sin(jelly["phase"] - j * 0.6 + i) * 0.9 - jelly["way"] * (j / 6) ** 2
            grid.put(now, cy + 1 + j, "{" if (j + i) % 2 else "}", HEART + max(1, 4 - j // 2))
    for y in range(int(cy - tall), int(cy) + 1):
        up = clamp((cy - y) / tall, 0.0, 1.0)
        half = wide * math.sqrt(max(0.0, 1 - up * up)) if up < 1 else 0.0
        above = wide * math.sqrt(max(0.0, 1 - min(1.0, up + 1 / tall) ** 2))
        if half < 2 * k:                                 # no lone stroke on the crown
            continue
        for x in range(int(cx - half), int(cx + half) + 1):
            off = x - cx
            u = abs(off) / max(half, 1e-6)
            if abs(off) >= above - 0.3:                  # the outline: flat on top, steep at the sides
                char = "-" if half - above > 3.5 * k and u < 0.8 else ("/" if off < 0 else "\\") if up > 0.12 else "|"
                grid.put(x, y, char, JELLY + 5)
            elif 0.25 < up < 0.72 and abs(abs(off) - wide * 0.34) < 1.8 * k:
                grid.put(x, y, "0" if up > 0.45 else "~", HEART + 4)
            else:
                grid.put(x, y, "~" if (x + y) % 2 else "-" if up > 0.5 else ";", JELLY + (2 if u < 0.6 else 3))
    for x in range(int(cx - wide), int(cx + wide) + 1):
        grid.put(x, cy + 0.5, "~" if (x - int(cx)) % 2 else "u", JELLY + 4)


def draw_arm(reef, grid, arm):
    """One arm where it is now. It sways slowly, so it is only worked out again once it has moved enough to show."""
    t = reef.t
    sway = 0.20 * math.sin(t * arm["speed"] + arm["phase"]) + 0.08 * math.sin(t * 1.7 + arm["phase"] * 2)
    place = round(sway * ARM_FINE), round((arm["lean"] + arm["push"]) * ARM_FINE)
    if arm.get("place") != place:
        shape = Grid(reef.cols, reef.rows, ())
        shape.cells = {}
        shape_arm(reef, shape, arm, place[0] / ARM_FINE, place[1] / ARM_FINE)
        arm["place"], arm["cells"] = place, list(shape.cells.items())
    cells = grid.cells
    for i, cell in arm["cells"]:
        cells[i] = cell


def shape_arm(reef, grid, arm, sway, lean):
    """A tapering, rounded finger, lit from the left, leaning and swaying from its root."""
    k = reef.scale
    root_x, root_y = reef.home[0] + arm["u"] * 12.5 * k, reef.home[1]
    tall = max(3.0, arm["length"] * (1 - 0.18 * min(1.0, lean * lean)))
    rows = int(tall)
    before = root_x
    fade = 0 if arm["front"] else 1
    for i in range(rows + 1):
        up = i / rows
        x = root_x + (lean * 0.95 * up ** 1.5 + sway * up * up) * arm["length"] * 1.15
        width = arm["width"] * (1.0 - 0.35 * up)
        y = int(root_y) - i
        shade = 1.3 + 4.2 * up - fade
        if i == rows:                                    # the rounded tip
            reach = max(1, int(width * 0.5))
            grid.put(x - reach / 2 - 0.5, y, "/", ARM + int(clamp(shade, 1, 5)))
            for j in range(reach):
                grid.put(x - reach / 2 + 0.5 + j, y, "-", ARM + int(clamp(shade, 1, 5)))
            grid.put(x + reach / 2 + 0.5, y, "\\", ARM + int(clamp(shade - 1, 1, 5)))
            break
        left, right = int(x - width / 2), int(x + width / 2)
        edge = slope_char(x - before, -0.62) if i else "|"
        if edge == "-":
            edge = "/" if x > before else "\\"
        for col in range(left, right + 1):
            across = (col - left) / max(1, right - left)
            if col == left or col == right:
                grid.put(col, y, edge, ARM + int(clamp(shade - across * 1.6, 1, 5)))
            else:
                dim = across * 5 + (1 - up) * 3.4
                grid.put(col, y, ARM_RAMP[int(clamp(dim, 0, 8))], ARM + int(clamp(shade - across * 1.8, 0, 5)))
        before = x


def draw_fish(reef, grid):
    """The clownfish, worked out cell by cell from its outline, so it turns, swells and shades smoothly."""
    fish = reef.fish
    length = fish_length(reef)
    turn = fish["facing"]
    # Seen end on it would vanish: it is never thinner than its own body.
    wide = length * math.copysign(max(0.30, abs(turn)), turn or fish["turn"])
    phase = fish["phase"]
    wag = math.sin(phase)
    tail_len = 0.24 * (0.80 + 0.20 * wag)
    pitch = clamp(fish["vy"] * 0.030 / reef.scale, -0.20, 0.20) * -1
    oar = 0.5 + 0.5 * math.sin(phase * 0.55)
    cx, cy = fish["x"], fish["y"]
    ends = sorted((cx + wide * 0.5, cx - wide * 0.76))
    reach_y = int(length * 0.25) + 1
    cells, cols = grid.cells, grid.cols
    dorsal = slope_char(-turn * 0.3, 0.8)
    trail = "/" if wide > 0 else "\\"
    broad, right = abs(turn), wide > 0
    columns = []                                         # what is the same all the way down each column of cells
    for x in range(max(0, int(ends[0])), min(cols, int(ends[1]) + 1)):
        lx = (x + 0.5 - cx) / wide                       # 0.5 at the nose, -0.5 at the root of the tail
        s = 0.5 - lx
        if 0 <= s < 1.26:
            shift = 0.018 * math.sin(phase - s * 4.5) * s - lx * pitch
            at = min(100, int(s * 100))
            tall = HEIGHTS[at] if s <= 1 else 0.066 + 0.19 * min(1.0, (s - 1) / tail_len * 1.35)
            columns.append((x, s, shift, tall, tall + BACK_FIN[at], -tall - BELLY_FIN[at]))
    for y in range(max(0, int(cy) - reach_y), min(grid.rows, int(cy) + reach_y + 1)):
        ly0 = (cy - y - 0.5) * 2 / length
        base = y * cols
        for x, s, shift, tall, top, bottom in columns:
            ly = ly0 + shift
            if not bottom < ly < top:
                continue
            if s > 1.0:
                out = (s - 1.0) / tail_len
                if out < 1.0 - 0.25 * (ly / 0.26) ** 2:
                    steep = ly / tall
                    stroke = "-" if abs(steep) < 0.55 else "\\" if (steep > 0) == right else "/"
                    cells[base + x] = fin_cell(out, stroke)
            elif ly >= tall:
                cells[base + x] = fin_cell((ly - tall) / (top - tall), dorsal)
            elif ly <= -tall:
                cells[base + x] = fin_cell((ly + tall) / (bottom + tall), trail)
            else:
                cells[base + x] = fish_skin(s, ly, ly / tall, oar, broad, right)


def fin_cell(out, char):
    """A fin at `out` of the way to its edge: the body's colour at the root, then dark, then a pale rim."""
    if out < 0.5:
        return char, BODY + 3 + (out > 0.2)
    if out < 0.78:
        return char, FIN + 3
    return char, BAR + 4


def fish_skin(s, ly, v, oar, broad, right):
    """The character and ink of the skin at `s` along the fish and `v` up it (-1 at the belly, 1 at the back)."""
    ex, ey = s - 0.09, ly - 0.055
    eye = math.hypot(ex, ey)
    if eye < 0.022:
        return "@", EYE + 1
    if eye < 0.048:
        return "0", EYE + 5
    if s < 0.05 and abs(ly + 0.012 + 0.35 * s) < 0.012:
        return "_", FIN + 2
    # The fin on its side, rowing: a fan hinged behind the head.
    fx, fy = s - 0.33, ly + 0.05
    if broad > 0.5 and 0 < fx < 0.17 * (0.65 + 0.35 * oar):
        open_to = 0.03 + fx * (0.35 + 0.45 * oar)
        if abs(fy) < open_to:
            tilt = fy / open_to
            return ("-" if abs(tilt) < 0.45 else "\\" if (tilt > 0) == right else "/",
                    FIN + 4 if fx > 0.11 else BODY + 2)
    light = clamp(0.62 + 0.42 * v - 0.25 * abs(v) ** 5, 0.0, 1.0)
    one = abs(s - (0.222 - 0.030 * v)) - 0.046
    two = abs(s - (0.535 - 0.045 * (1 - v * v))) - (0.058 + 0.012 * v)
    three = abs(s - 0.885) - 0.030
    bar = min(one, two, three)
    if bar < 0:
        return BODY_RAMP[4 + int(light * 5)], BAR + 2 + int(light * 3.4)
    if bar < 0.013:
        return "|", FIN + 2
    return BODY_RAMP[3 + int(light * 6.4)], BODY + 2 + int(light * 3.4)


def draw_crab(reef, grid):
    """The crab: eight legs, a shaded shell, eyes on stalks and two claws that go up when the fish is close."""
    crab, k, t = reef.crab, reef.scale, reef.t
    x, up = crab["x"], crab["raise"]
    y = crab["y"] - up * 1.2 * k
    ground = crab["y"] + 3.0 * k
    for side in (-1, 1):
        for i in range(4):
            swing = math.sin(crab["walk"] * 2.2 + i * math.pi * 0.5 + (side > 0) * 1.6)
            lift = max(0.0, math.cos(crab["walk"] * 2.2 + i * math.pi * 0.5 + (side > 0) * 1.6))
            lift *= min(1.0, abs(crab["speed"]) / (4 * k))
            hip_x = x + side * (5.5 + i * 0.6) * k
            knee_x, knee_y = x + side * (10.5 + i * 2.5) * k + swing * k * 0.8, y - (1.6 - i * 0.5) * k
            foot_x = x + side * (12.0 + i * 3.6) * k + swing * 1.5 * k
            foot_y = ground - ((3 - i) * 0.35 + lift) * k
            grid.line(hip_x, y + 0.6 * k, knee_x, knee_y, CRAB + 2)
            grid.line(knee_x, knee_y, foot_x, foot_y, CRAB + 3)
    wide, tall = 9.0 * k, 2.6 * k
    for row in range(int(y - tall), int(y + tall) + 1):
        v = (row + 0.5 - y) / tall
        if abs(v) >= 1:
            continue
        half = wide * (1 - abs(v) ** 2.4) ** 0.5 if v < 0 else wide * (1 - v * v) ** 0.62
        for col in range(int(x - half), int(x + half) + 1):
            u = (col - x) / max(half, 1e-6)
            light = clamp(0.75 - 0.5 * v - 0.35 * u * u, 0, 0.999)
            char = "(" if col == int(x - half) else ")" if col == int(x + half) else CRAB_RAMP[int(light * 6)]
            grid.put(col, row, char, CRAB + 2 + int(light * 3.9))
    for side in (-1, 1):
        look = clamp((reef.fish["x"] - x) / (30 * k), -1, 1)
        top = y - tall - (1.2 + 0.6 * up) * k
        grid.line(x + side * 2.6 * k, y - tall, x + side * 3.0 * k, top + 1, CRAB + 3, "|")
        grid.put(x + side * 3.0 * k + look - 0.5, top, "0", EYE + 5)
        grid.put(x + side * 3.0 * k + look + 0.5, top, "0", EYE + 5)
        # At rest it picks at the sand, one claw and then the other. Alarmed, both go up and snap.
        pick = max(0.0, math.sin(crab["pick"] * 1.7 + (side > 0) * math.pi)) * (1 - up)
        elbow_x, elbow_y = x + side * (13 - 1.0 * up) * k, y - (0.4 + 2.2 * up) * k
        claw_x = x + side * (12.5 - 3.5 * pick + 2.0 * up) * k
        claw_y = y + (-1.6 + 2.6 * pick) * k * (1 - up) - 6.6 * k * up
        grid.line(x + side * 8 * k, y - 0.3 * k, elbow_x, elbow_y, CRAB + 3)
        grid.line(elbow_x, elbow_y, claw_x, claw_y + 1, CRAB + 3)
        snap = 0.5 + 0.5 * math.sin(t * 9 + side) if up > 0.5 else 0.25
        draw_claw(grid, claw_x, claw_y, side, snap, k)


def draw_claw(grid, x, y, side, gape, k):
    """One claw, pointing up: a rounded palm and two fingers with a gap that opens and shuts."""
    r = 2.6 * k
    for row in range(3 if k > 0.7 else 2):
        half = r * (1.0 if row == 0 else 0.8 if row == 1 else 0.4)
        for col in range(int(x - half), int(x + half) + 1):
            first, last = col == int(x - half), col == int(x + half)
            grid.put(col, y + row, "(" if first and row == 0 else ")" if last and row == 0 else
                     "\\" if first else "/" if last else "%" if row else "#", CRAB + 5 - row)
    opening = 0.6 + 1.6 * gape * k
    grid.put(x - opening - 1, y - 1, "/", CRAB + 5)
    grid.put(x - opening, y - 1, "%", CRAB + 4)
    grid.put(x + opening, y - 1, "%", CRAB + 4)
    grid.put(x + opening + 1, y - 1, "\\", CRAB + 5)
    grid.put(x - opening * 0.7, y - 2, "/" if side > 0 else "(", CRAB + 5)
    grid.put(x + opening * 0.7, y - 2, ")" if side > 0 else "\\", CRAB + 5)


def draw_bubbles(reef, grid):
    for bubble in reef.bubbles:
        age = bubble["age"]
        char = "." if age < 0.8 else "o" if age < 3.5 else "O"
        x = bubble["x"] + math.sin(reef.t * 2.2 + bubble["phase"]) * min(1.6, age * 0.6)
        grid.put(x, bubble["y"], char, WATER + (4 if age < 0.8 else 5))


def render(reef):
    """The scene as it is now, as a Grid, from the back to the front. Moves nothing."""
    grid = Grid(reef.cols, reef.rows, reef.floor.cells)
    draw_water(reef, grid)
    draw_jelly(reef, grid)
    draw_weed(reef, grid)
    # Its own arms close round the fish at home. At the glass it is in front of all of them.
    inside = reef.fish["size"] < 1.2
    for arm in reef.arms:
        if not (inside and arm["front"]):
            draw_arm(reef, grid, arm)
    draw_fish(reef, grid)
    if inside:
        for arm in reef.arms:
            if arm["front"]:
                draw_arm(reef, grid, arm)
    draw_crab(reef, grid)
    draw_bubbles(reef, grid)
    return grid


def changed_cells(old, new):
    """The places where two scenes differ. Most of a frame is what was there before, so only these are drawn."""
    if old is None or len(old) != len(new):
        return range(len(new))
    out, width = [], 80
    for at in range(0, len(new), width):                 # a stretch that is the same all along is passed over whole
        before, now = old[at:at + width], new[at:at + width]
        if before != now:
            out += [at + i for i, (a, b) in enumerate(zip(before, now)) if a != b]
    return out


def inks(pal, mix):
    """Every ink as '#rrggbb', from the app's palette: each role in SHADES steps up from the background."""
    colours = {"sand": pal["dim"], "body": pal["accent"], "bar": pal["text"], "fin": pal["accent2"],
               "eye": pal["text"], "arm": mix(pal["data"], pal["text"], 0.45), "crab": pal["label"],
               "jelly": mix(pal["dim"], pal["data"], 0.35), "heart": pal["accent2"], "weed": pal["good"],
               "water": pal["data"], "fan": pal["hot"]}
    faint = {"sand": 0.5, "water": 0.75, "fan": 0.6}
    return [mix(pal["bg"], colours[role], (0.16 + 0.84 * i / (SHADES - 1)) * faint.get(role, 1.0))
            for role in ROLES for i in range(SHADES)]


# ---- on the screen ---------------------------------------------------------------------------------------------
def paint(painter, reef, view, pal, mix, font, px):
    """Draw the reef with a QPainter in characters `px` tall. `view` is a dict kept between frames: it holds the
    picture so far and each character already drawn in each ink, so only the cells that changed cost anything."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QColor, QPainter, QPixmap

    cw = px // 2
    if "canvas" not in view:
        view["canvas"] = QPixmap(reef.cols * cw, reef.rows * px)
        view["canvas"].fill(QColor(pal["bg"]))
        view["cells"], view["glyphs"], view["inks"] = [EMPTY] * (reef.cols * reef.rows), {}, inks(pal, mix)
    glyphs, cells = view["glyphs"], render(reef).cells
    on = QPainter(view["canvas"])
    for i in changed_cells(view["cells"], cells):
        cell = cells[i]
        glyph = glyphs.get(cell)
        if glyph is None:
            glyph = glyphs[cell] = QPixmap(cw, px)
            glyph.fill(QColor(pal["bg"]))
            if cell[0] != " ":
                pen = QPainter(glyph)
                pen.setFont(font)
                pen.setPen(QColor(view["inks"][cell[1]]))
                pen.drawText(glyph.rect(), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextDontClip, cell[0])
                pen.end()
        row, col = divmod(i, reef.cols)
        on.drawPixmap(col * cw, row * px, glyph)
    on.end()
    view["cells"] = cells
    painter.drawPixmap(0, 0, view["canvas"])
