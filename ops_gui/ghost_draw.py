"""
Where the Ghost hunt dashboard's shapes go, and in which colours: plain numbers in, plain numbers out.

Nothing here imports Qt, reads a radio or keeps anything. ghost.build() asks these functions where a tile, a
lamp, a needle, a radar wedge, a log line or a hatching line belongs and then only draws them, so the whole
look is tested without a screen.

The look, in one place:
  * every instrument is drawn in a dark "well", like the glass of a real piece of kit, in every theme (the
    light theme's wells are dark too), with colours built from the feature colour through screensaver.ramp;
  * a reading that has just jumped is shown by a THICKER BORDER and a lamp snapping to white, never by a
    warning colour; good, warn and hot are kept for REC, errors and real warnings;
  * a reading that is not sure, or not live, is shown by HATCHING over its face;
  * nothing moves unless a real number moved: the needle's tremble comes from the spread of the last few
    readings, the peak tick from the highest recent reading, and the radar only sweeps while there are blips.
    A silent room shows calm instruments.
"""
import math

from . import screensaver as ss

FLUX = 5                        # the Flux lamps: five, stepping from the feature colour's partner to the feature colour
LAMPS = 10
BORDER, BORDER_FLARE = 1, 4     # pixels: a tile's border, and its border while its reading has just jumped
HATCH_STEP = 16                 # pixels between hatching lines
GAP = 8                         # pixels between tiles
MAIN_SHARE = 0.6                # of the dashboard's width the main tile takes
SWEEP_SECONDS = 4.0             # one turn of the radar sweep
SWEEP_STEPS, SWEEP_STEP_DEGREES = 4, 11.0     # the fading wedge behind the sweep line
NEEDLE_FROM, NEEDLE_SPAN = 210.0, 240.0       # degrees: where the arc starts (anticlockwise from 3 o'clock), its sweep
RADAR_MOST = 12                 # blips drawn per source, strongest first
SECTORS = ("wifi", "bt", "mesh", "gps")       # each source keeps its own quarter of the radar
PEAK_HOLD, PEAK_FALL = 2.0, 0.15              # a peak mark stays this long (s), then falls this much a second
JITTER_MOST = 1.0               # degrees: the most the needle trembles
SLOTS = 60                      # readings across a trace or a timeline: a minute at one a second
SCAN_STEP = 3                   # pixels between scanlines


# ---- colours
def heat_ramp(pal):
    """The colours a reading climbs through inside a well, quietest first: from the well's own dark up through
    the feature colour and its partner (screensaver.ramp) to a pale tip."""
    whole = ss.ramp(pal["screen"], pal["accent"], pal["accent2"], 30)
    per = 30 // 6
    pale = ss.mix(pal["accent2"], "#ffffff", 0.6)
    return whole[1:1 + 2 * per + 1] + [ss.mix(pal["accent2"], pale, i / per) for i in range(1, per + 1)]


def heat(k, ramp):
    """The colour for a reading of k (0 to 1) on a ramp."""
    if not ramp:
        return "#808080"
    k = 0.0 if k != k else max(0.0, min(1.0, k))
    return ramp[min(len(ramp) - 1, int(k * len(ramp)))]


def colours(pal, contrast=False):
    """Everything the tab is painted with, from one theme palette. The tile itself follows the theme; the well
    an instrument sits in is the palette's own dark 'screen' in every theme, so lamp colours read the same on
    light as on dark. `contrast` is high contrast: solid fills, stronger lines, no scanlines, no fades."""
    well = ss.mix(pal["screen"], "#000000", 0.5)       # the light theme's own screen is not dark enough for a red lamp
    return {"bg": pal["bg"], "panel": pal["panel"], "line": pal["line"], "text": pal["text"], "dim": pal["dim"],
            "label": pal["label"], "accent": pal["accent"], "accent2": pal["accent2"], "hot": pal["hot"],
            "well": well, "ink": "#ffffff" if contrast else ss.mix(well, "#ffffff", 0.92),
            "faint": ss.mix(well, "#ffffff", 0.8 if contrast else 0.55),
            "grid": ss.mix(well, "#ffffff", 0.6 if contrast else 0.22),
            "unlit": ss.mix(well, "#ffffff", 0.06),          # an unlit lamp: barely there, and outlined when drawn
            "ramp": heat_ramp(pal), "solid": bool(contrast)}


# ---- the fixed-face cache: an instrument's fixed artwork (its rings, grid, labels and the like) is drawn once
# into a small picture, kept by size, layout and theme, and the moving marks are drawn live over it. These pure
# helpers decide the key and keep the cache from growing without bound; the pictures themselves are Qt, so they
# live in ghost.build, which only asks here what a cached face is filed under.
FACE_CACHE_MOST = 48            # cached face pictures kept at once, oldest dropped past this


def theme_token(c):
    """A small hashable identity of a theme's colours, so a cached fixed face is reused only within the same
    theme, feature colour and contrast. Only the colours a fixed face is painted with are in it; the moving
    marks are drawn live and never cached."""
    return (c.get("bg"), c.get("panel"), c.get("well"), c.get("grid"), c.get("faint"),
            c.get("accent"), c.get("accent2"), bool(c.get("solid")))


def face_cache_key(kind, w, h, small, token):
    """What a cached fixed-face picture is filed under: the instrument kind, its size, whether it is the small
    version, and the theme token. A fixed face depends on exactly these; anything that moves is drawn live over
    the picture and never cached."""
    return (str(kind), int(w), int(h), bool(small), token)


def prune_cache(cache, most=FACE_CACHE_MOST):
    """Drop the oldest cached face pictures once there are more than `most`, so the cache cannot grow without
    bound as tiles are resized or the theme changes. Returns the same dict, mutated."""
    while len(cache) > max(1, int(most)):
        cache.pop(next(iter(cache)))
    return cache


# ---- tiles
def tiles(minis, width, height, expanded=False, gap=GAP):
    """Where the tiles go: {"main": (x, y, w, h), "minis": [(x, y, w, h), ...]}. One main tile on the left and
    the others stacked in a column on the right; with no others, or when the main tile is expanded, it takes
    the whole space."""
    width, height = max(0, int(width)), max(0, int(height))
    if expanded or minis <= 0:
        return {"main": (0, 0, width, height), "minis": []}
    main_w = int(width * MAIN_SHARE)
    x = main_w + gap
    each = (height - gap * (minis - 1)) // minis
    return {"main": (0, 0, main_w, height),
            "minis": [(x, i * (each + gap), width - x, each) for i in range(minis)]}


def tile_at(layout, x, y):
    """What is under a tap: "main", the number of a mini tile, or None."""
    for i, (rx, ry, rw, rh) in enumerate(layout.get("minis", ())):
        if rx <= x < rx + rw and ry <= y < ry + rh:
            return i
    rx, ry, rw, rh = layout["main"]
    return "main" if rx <= x < rx + rw and ry <= y < ry + rh else None


# ---- tap-through panel layouts: EQUAL (a grid of same-size panels), FOCUS (one big + the rest as minis,
# today's look) and SOLO (one big panel at a time). The geometry is all here and tested without a screen;
# ghost.build only draws the rects these return and reads which tool a tap landed on.
def grid_shape(n):
    """Columns and rows for a near-square grid of `n` cells, filled row by row (wider than tall when it must
    choose): 1->1x1, 2->2x1, 3->2x2, 4->2x2, 5->3x2, 6->3x2, 9->3x3."""
    n = max(1, int(n))
    cols = int(math.ceil(math.sqrt(n)))
    rows = int(math.ceil(n / cols))
    return cols, rows


def equal_rects(n, width, height, gap=GAP):
    """`n` equal-size cells in a near-square grid that fills the whole area, row by row. A short last row is
    centred under the rows above it. Returns [(x, y, w, h)] in order; cells never overlap and the grid reaches
    the right and bottom edges (rounding is swept into the final cell of each row and the final row)."""
    width, height = max(0, int(width)), max(0, int(height))
    n = max(0, int(n))
    if n <= 0 or width <= 0 or height <= 0:
        return []
    cols, rows = grid_shape(n)
    out = []
    for i in range(n):
        row, col = divmod(i, cols)
        in_row = cols if row < rows - 1 else n - cols * (rows - 1)        # the last row may hold fewer cells
        # top and bottom: the row's band of the height, the final row reaching the bottom edge
        y0 = round(row * (height - gap * (rows - 1)) / rows) + row * gap
        y1 = height if row == rows - 1 else round((row + 1) * (height - gap * (rows - 1)) / rows) + row * gap
        # left and right: cells share the width; a short last row is centred, a full row reaches the right edge
        row_w = width - gap * (in_row - 1)                               # pixels of panel (gaps removed)
        start = 0 if in_row == cols else max(0, (width - (row_w + gap * (in_row - 1))) // 2)
        x0 = start + round(col * row_w / in_row) + col * gap
        x1 = (start + row_w + gap * (in_row - 1)) if (col == in_row - 1 and in_row == cols) \
            else start + round((col + 1) * row_w / in_row) + col * gap
        out.append((int(x0), int(y0), int(max(1, x1 - x0)), int(max(1, y1 - y0))))
    return out


def panel_layout(mode, active, width, height, main=None, gap=GAP):
    """Where the active panels go for a layout mode. `active` is the tool ids in order and `main` is the big /
    solo panel (the first active when it is not one of them). Returns
    {"mode", "main", "placed": [(id, (x, y, w, h), big), ...]} with the big/main panel first; `big` is True for
    a panel drawn as a large (main) face, False for a small (mini) face.
      * solo:  only `main`, filling the whole board.
      * equal: every active panel, same size, in a near-square grid (all drawn large).
      * focus: `main` large on the left, the rest as small tiles down the right - today's look."""
    active = [i for i in (active or ())]
    mode = mode if mode in ("focus", "equal", "solo") else "focus"
    if not active:
        return {"mode": mode, "main": main, "placed": []}
    if main not in active:
        main = active[0]
    width, height = max(0, int(width)), max(0, int(height))
    if mode == "solo":
        placed = [(main, (0, 0, width, height), True)]
    elif mode == "equal":
        rects = equal_rects(len(active), width, height, gap)
        placed = [(active[i], rects[i], True) for i in range(len(active))]
    else:                                                       # focus
        others = [i for i in active if i != main]
        lay = tiles(len(others), width, height, False, gap)
        placed = [(main, lay["main"], True)]
        placed += [(others[i], lay["minis"][i], False) for i in range(min(len(others), len(lay["minis"])))]
    return {"mode": mode, "main": main, "placed": placed}


def placed_at(placed, x, y):
    """The tool id of the panel under (x, y) in a panel_layout's `placed`, or None. Topmost (last drawn) wins
    where rects touch, though panel_layout never overlaps them."""
    for tool_id, (rx, ry, rw, rh), _big in reversed(list(placed or ())):
        if rx <= x < rx + rw and ry <= y < ry + rh:
            return tool_id
    return None


CHIP = 24                       # the square number chip at a tile's top-left, and the digit inside it
BADGE_H = 20                    # a state / JUMPED badge chip: 16px text in a chip this tall
BADGE_PAD = 6                   # padding either side of a badge chip's text
BADGE_ROW = 18                  # a mini tile's grown bottom row: the badge chip on the left, the heat strip filling the rest
HATCH_BAND = 12                 # the 'not live' hatching is a band this tall inside a well's top edge, never across the face
MINI_CAPTION_LINES = 3          # a mini tile's 'Really:' caption is always this many lines, so the text never jumps
MINI_ROOMY = 116                # a mini tile at least this tall has the usual rows; a shorter one (the 1280x480
#                                 screen with four minis) is laid out tight: one 24px row, then what caption fits
NOTE_PITCH = 18                 # a line of an instrument's note (16px words)
NOTE_GAP = 4                    # between the well and the note under it
NOTE_PAD = 8                    # the note's left and right margin inside the tile
MIN_WELL = 88                   # a note never takes a well below this many pixels
COMPACT_WELL = 180              # a main tile whose well is shorter than this is laid out compact (no split)
HEAT_CELLS = 60                 # a mini tile's heat strip is one cell a second over the last minute
HEAT_STRIP = 6                  # pixels tall


def note_lines(want, room, keep=MIN_WELL, pitch=NOTE_PITCH):
    """How many of the `want` lines of an instrument's note a tile shows when the well and the note share
    `room` pixels: as many as it wants while the well keeps `keep` pixels, and none at all rather than a well
    too short to draw in. A note cut short this way is ended '...' by the caller and kept whole in the tile's
    tooltip and accessible description."""
    return max(0, min(int(want), (int(room) - NOTE_GAP - int(keep)) // int(pitch)))


def main_layout(x, y, w, h, readout_chars=0, marked=False, full_face=False, pad=12, note=0):
    """Where a main tile's parts go: the head line (24), one grown dark well the instrument sits in, the
    instrument's note (16) wrapped under the well across the whole tile, and the 'Really:' caption block (16).
    There is no separate readout row any more: unless the face is the data (`full_face`), the well is split
    into a left square face and a right reading column, and the big readout, the 'says' phrase and the strip
    chart live in that column (see `well_split` and `reading_column`). `marked` leaves a line under the head
    for the REPLAY mark. `note` is how many lines the note wants; "note" in the result is (x, y, w, lines
    given). A tile whose well comes out shorter than COMPACT_WELL is `compact`: it has no room for the split,
    so it is laid out like a full face (the readout rides the head) and its face draws its small form."""
    lines = 4 if h >= 380 else 3
    cap_y = y + h - pad - lines * 18
    inner = w - 2 * pad
    top = y + pad + 32 + (20 if marked else 0)
    room = max(0, cap_y - 8 - top)
    given = note_lines(note, room)
    well_h = room - (given * NOTE_PITCH + NOTE_GAP if given else 0)
    compact = well_h < COMPACT_WELL
    full_face = bool(full_face) or compact
    well = (x + pad, top, inner, well_h)
    out = {"head": (x + pad, y + pad, inner), "mark": (x + pad, y + pad + 30),
           "well": well, "caption": (x + pad, cap_y, inner, lines), "full_face": bool(full_face),
           "compact": compact, "note": (x + NOTE_PAD, top + well_h + NOTE_GAP, max(0, w - 2 * NOTE_PAD), given)}
    if not full_face:
        face, reading = well_split(*well)
        out["face"], out["reading"] = face, reading
        out["column"] = reading_column(*reading, readout_chars)
    return out


def well_split(wx, wy, ww, wh, gap=12, pad=10):
    """A main well split into a left square face (the bigger round faces go here) and a right reading column.
    Returns (face, reading), each (x, y, w, h)."""
    side = max(0, min(wh - 2 * pad, int(ww * 0.52)))
    face = (wx + pad, wy + (wh - side) // 2, side, side)
    rx = wx + pad + side + gap
    return face, (rx, wy + pad, max(0, wx + ww - pad - rx), max(0, wh - 2 * pad))


def reading_column(rx, ry, rw, rh, readout_chars=0):
    """Where the right reading column's parts go: the big readout (64, dropping to 32 when it will not fit),
    the 'says' phrase (16) under it, and a ~60 s strip chart filling the rest with room for its axis words."""
    big = 64 if rh >= 150 and readout_chars * 32 <= rw else 32
    says_y = ry + big + 4
    chart_y = says_y + 18 + 8
    chart_h = max(0, ry + rh - 18 - chart_y)             # the last 18 is the axis words under the chart
    return {"readout": (rx, ry, rw, big), "says": (rx, says_y, rw, 16),
            "chart": (rx, chart_y, rw, chart_h)}


def strip_chart(values, x, y, w, h, slots=SLOTS, times=None):
    """A ~minute strip chart as the points of a line (newest at the right), the same mapping as `trace_points`
    but kept separate so the main tile's chart can read differently from a mini face if it ever needs to."""
    return trace_points(values, x, y, w, h, slots, times)


def value_y(value, y, h):
    """Where a reading of 0 to 1 sits inside a chart `h` tall (0 along the bottom), for the dashed peak tick."""
    return round(y + h - 1 - max(0.0, min(1.0, value)) * (h - 2))


def mini_layout(x, y, w, h, pad=8):
    """Where a small tile's parts go now: a top row of the number chip, the name (24) and the real number (32,
    right), a 'Really:' caption fixed at three lines, and a six-pixel heat strip of the last minute along the
    bottom. No small instrument face: the strip is the glance."""
    nx = x + pad + CHIP + 8
    nw = max(0, x + w - pad - nx)
    if h < MINI_ROOMY:                                    # tight: a 24px top row, the caption lines that fit, the strip
        top = y + 2
        strip = (x + pad, y + h - 1 - HEAT_STRIP, max(0, w - 2 * pad), HEAT_STRIP)
        cap_y = top + 26
        lines = max(0, (strip[1] - 2 - cap_y) // 18)
        return {"chip": (x + pad, top, CHIP, CHIP), "name": (nx, top, nw), "readout": (nx, top, nw),
                "caption": (x + pad, cap_y, max(0, w - 2 * pad), lines), "strip": strip, "tight": True,
                "readout_px": 24}
    strip = (x + pad, y + h - 4 - HEAT_STRIP, max(0, w - 2 * pad), HEAT_STRIP)
    cap_y = y + pad + 32                                  # just under the name/readout top row (24 / 32 tall)
    lines = caption_lines(h)
    return {"chip": (x + pad, y + pad, CHIP, CHIP), "name": (nx, y + pad + 4, nw),
            "readout": (nx, y + pad, nw), "caption": (x + pad, cap_y, max(0, w - 2 * pad), lines),
            "strip": strip, "tight": False, "readout_px": 32}


def caption_lines(h):
    """How many caption rows a tile reserves for its 'Really:' block, so a longer caption is never cut: at
    least three, and one more for every spare 18 pixels of height. Replaces the old fixed three lines."""
    return max(3, (int(h) - 40 - 14) // 18)


def heat_cells(values, x, y, w, h, ramp, unlit, slots=HEAT_CELLS):
    """A heat strip: one cell for each of the last `slots` seconds, newest at the right, each coloured by its
    reading on the ramp. Seconds with no reading yet are `unlit`, at the left. [(x, y, w, h, colour)]."""
    vals = list(values or ())[-slots:]
    pad = slots - len(vals)
    out = []
    for i in range(slots):
        cx = round(x + i * w / slots)
        cw = max(1, round(x + (i + 1) * w / slots) - cx)
        colour = unlit if i < pad else heat(vals[i - pad], ramp)
        out.append((cx, int(y), cw, int(h), colour))
    return out


# ---- the number chip and the keyboard/pointer cursor
def chip_digit(slot):
    """The digit shown in a tile's number chip: the main tile is 1, the minis 2, 3, 4, 5 in order."""
    return str(slot + 1)


def cursor_brackets(x, y, w, h, inset=3, arm=14, width=3):
    """Four L-shaped corner brackets marking the tile under the pointer or keyboard cursor, inset from the
    edge so it never reads like the 4-pixel accent flare border. [(x1, y1, x2, y2, width)], two legs a corner."""
    x, y, w, h = int(x) + inset, int(y) + inset, int(w) - 2 * inset, int(h) - 2 * inset
    arm = max(2, min(arm, w // 2, h // 2))
    out = []
    for cx, cy, sx, sy in ((x, y, 1, 1), (x + w, y, -1, 1), (x, y + h, 1, -1), (x + w, y + h, -1, -1)):
        out.append((cx, cy, cx + sx * arm, cy, width))      # the horizontal leg
        out.append((cx, cy, cx, cy + sy * arm, width))      # the vertical leg
    return out


# ---- the TOOLS board: a full-board grid, one card for each tool, replacing the side drawer
TOOLS_SHORT = 400               # a TOOLS board shorter than this (the 1280x480 screen) uses its short form


def tools_grid(w, h, n=9, cols=3, gap=8, pad=8, header=52, least=96):
    """Where the TOOLS overlay's parts go: a header strip, then a grid of cards (one for each tool). The cards
    are about 416x150 on the real screen. {"header": (x, y, w, h), "cards": [(x, y, w, h), ...]}. `least` is
    the shortest a card may be."""
    rows = (n + cols - 1) // cols
    top = pad + header
    each_w = (w - 2 * pad - gap * (cols - 1)) // cols
    each_h = max(least, (h - top - pad - gap * (rows - 1)) // max(1, rows))
    return {"header": (pad, pad, w - 2 * pad, header - 8),
            "cards": [(pad + (i % cols) * (each_w + gap), top + (i // cols) * (each_h + gap), each_w, each_h)
                      for i in range(n)]}


def tool_card(x, y, w, h, pad=12):
    """Where one TOOLS card's parts go: the number chip, the name and the on/off switch across the top, a
    square live face on the left below them, and on the right a column of text: the reads line and under it
    the needs chip, each wrapped to the column ("text" is (x, y, w, lines that fit)). The switch sits in the
    top row so the words have the whole column. A card too short for a face (the 1280x480 screen) has none,
    and its words have the whole width."""
    roomy = h >= 120
    if not roomy:
        pad = 3
    sw, sh = (56, 28) if roomy else (48, 24)
    switch = (x + w - pad - sw, y + pad - (2 if roomy else 0), sw, sh)
    chip = (x + pad, y + pad, CHIP, CHIP)
    nx = x + pad + CHIP + 8
    name = (nx, y + pad + (2 if roomy else 0), max(0, switch[0] - 8 - nx))
    fy = y + pad + CHIP + (8 if roomy else 1)
    body = max(0, y + h - pad - fy)
    face_side = min(96, body) if body >= 60 else 0
    face = (x + pad, fy, face_side, face_side)
    rx = x + pad + (face_side + 12 if face_side else 0)
    rw = max(0, x + w - pad - rx)
    return {"chip": chip, "name": name, "face": face,
            "reads": (rx, fy, rw), "needs": (rx, fy + 26, rw), "text": (rx, fy, rw, body // 18),
            "switch": switch, "switch_label": (rx, y + h - pad - 24, max(0, switch[0] - 8 - rx))}


def card_rows(reads, needs, lines, chars=10 ** 6):
    """The rows of a TOOLS card's text column: the reads rows then the needs rows, as [(text, "reads" |
    "needs")], and whether anything had to be cut to fit `lines` rows. When they do not all fit the needs
    chip keeps one row and the reads line the rest, each ended '...' inside `chars` characters (the whole of
    both is in the card's tooltip)."""
    reads, needs = list(reads), list(needs)
    lines = max(0, int(lines))
    if len(reads) + len(needs) <= lines:
        return [(t, "reads") for t in reads] + [(t, "needs") for t in needs], False
    keep_needs = 1 if lines >= 2 and needs else 0
    keep_reads = max(0, lines - keep_needs)

    def cut(rows, keep):
        if keep <= 0:
            return []
        if len(rows) <= keep:
            return rows
        return rows[:keep - 1] + [rows[keep - 1][:max(1, int(chars) - 3)].rstrip(". ") + "..."]
    return ([(t, "reads") for t in cut(reads, keep_reads)] +
            [(t, "needs") for t in cut(needs, keep_needs)]), True


def text_rows(y, bottom, px, gap=4):
    """The tops of the rows of `px`-tall words that fit from `y` down to `bottom`, each `gap` clear of the
    last, so two rows never touch."""
    out, top = [], int(y)
    while top + px <= bottom:
        out.append(top)
        top += px + gap
    return out


def switch_knob(x, y, w, h, on):
    """The sliding knob inside a pixel on/off switch: a square at the right when on, the left when off."""
    side = int(h)
    kx = int(x) + (int(w) - side if on else 0)
    return (kx, int(y), side, side)


def pips(count, most, x, y, step=16, size=10):
    """The on-count pips beside the TOOLS header: `most` little squares, the first `count` filled.
    [(x, y, size, filled)]."""
    return [(int(x) + i * step, int(y), size, i < count) for i in range(most)]


def border(flared):
    """A tile's border in pixels: thicker for a moment after its reading jumped."""
    return BORDER_FLARE if flared else BORDER


def hatch(x, y, w, h, step=HATCH_STEP):
    """Diagonal lines [(x1, y1, x2, y2)] across a box, for a reading that is not sure or not live."""
    out = []
    if w <= 0 or h <= 0 or step <= 0:
        return out
    for d in range(step, w + h, step):
        x1, y1 = (x + d, y) if d <= w else (x + w, y + d - w)
        x2, y2 = (x, y + d) if d <= h else (x + d - h, y + h)
        out.append((x1, y1, x2, y2))
    return out


def scanlines(y, h, step=SCAN_STEP):
    """The rows a scanline falls on across a well. They are drawn once into a small picture and laid over the
    well; high contrast leaves them out."""
    return list(range(y + step - 1, y + h, step)) if step > 0 else []


# ---- the three-step onboarding and the atmosphere layer (ITEMS 5 and 6). Pure geometry; the drawing in
# ghost.build lays colour over it, and leaves the atmosphere out in high contrast.
def step_pips(current, total, x, y, gap=20, size=10):
    """The intro's step indicator: `total` little squares along the top, the one at `current` filled.
    [(x, y, size, filled)]."""
    total = max(1, int(total))
    return [(int(x) + i * gap, int(y), int(size), i == int(current)) for i in range(total)]


def group_layout(w, h, counts, gap=10, header=30):
    """Step 2's columns: one per availability group, each a header and a stack of cards down it. `counts` is
    the number of cards in each group. Returns [(header_rect, [card_rect, ...])] in the same order, each rect
    (x, y, w, h) relative to the (w, h) area."""
    w, h = max(0, int(w)), max(0, int(h))
    n = max(1, len(counts))
    col_w = (w - gap * (n - 1)) // n
    top = header + gap
    out = []
    for i, k in enumerate(counts):
        cx = i * (col_w + gap)
        head = (cx, 0, col_w, header)
        k = max(0, int(k))
        each = max(44, min(84, (h - top - gap * (k - 1)) // k)) if k else 0
        cards = [(cx, top + j * (each + gap), col_w, each) for j in range(k)]
        out.append((head, cards))
    return out


INTRO_SHORT = 300               # an intro shorter than this (the 1280x480 screen) uses its short forms
INTRO_ROW = 18                  # the least a one-line card can be and still hold a 16px row


def intro_title_y(h, top=30):
    """Where a step's 24px title sits: at `top`, or tucked up under the pips on a short intro."""
    return top - 8 if h < INTRO_SHORT else top


def group_rows(w, h, counts, gap=10, header=20, row_gap=2):
    """Step 2's columns on a short intro: the same groups, but each card is one row (its name, then what it
    really reads, on a single line) so every card is in view above the Next button. Same shape as
    group_layout. Every column uses the same row height, set by the longest group."""
    w, h = max(0, int(w)), max(0, int(h))
    n = max(1, len(counts))
    col_w = (w - gap * (n - 1)) // n
    most = max([max(0, int(k)) for k in counts] or [0])
    each = max(INTRO_ROW, min(28, (h - header - row_gap * most) // most)) if most else 0
    out = []
    for i, k in enumerate(counts):
        cx = i * (col_w + gap)
        rows = [(cx, header + row_gap + j * (each + row_gap), col_w, each) for j in range(max(0, int(k)))]
        out.append(((cx, 0, col_w, header), rows))
    return out


def keys_layout(h, n, top=30):
    """Step 3's key guide: the title, a row for each of the `n` keys, and the closing line, all inside a height
    of `h`. The rows are 44px apart when there is room and close up on a short intro so the last one and the
    closing line are still in view. {"title": y, "rows": [y, ...], "chip": the key chip's height, "foot": y}."""
    h, n = max(0, int(h)), max(1, int(n))
    short = h < INTRO_SHORT
    title = intro_title_y(h, top)
    first = title + (30 if short else 56)
    foot_gap = 4 if short else 20
    pitch = max(INTRO_ROW + 2, min(44, (h - first - foot_gap - 18) // n))
    return {"title": title, "rows": [first + i * pitch for i in range(n)], "chip": min(28, pitch - 4),
            "foot": first + n * pitch + foot_gap}


def vignette_steps(w, h, steps=5, band_frac=0.34, alpha=30):
    """A stepped corner vignette: nested translucent squares anchored in each of the four board corners, so the
    very corners darken most where the layers stack. Pure geometry; the drawing fills these once into a cached
    picture (not per frame) and leaves them out in high contrast. Returns [(x, y, w, h, alpha)]."""
    w, h = max(0, int(w)), max(0, int(h))
    steps = max(1, int(steps))
    band = int(min(w, h) * band_frac)
    out = []
    if band <= 0:
        return out
    for i in range(steps):
        side = max(1, band - band * i // steps)             # largest first, shrinking in toward the corner
        for cx, cy, sx, sy in ((0, 0, 1, 1), (w, 0, -1, 1), (0, h, 1, -1), (w, h, -1, -1)):
            x = cx if sx > 0 else cx - side
            y = cy if sy > 0 else cy - side
            out.append((int(x), int(y), int(side), int(side), int(alpha)))
    return out


def bevel_edges(x, y, w, h, width=1, inset=2):
    """A soft bevel just inside a tile's bezel: a dark line along the top and left, a light line along the
    bottom and right. Returns (dark_rects, light_rects), each [(x, y, w, h)]. Left out in high contrast."""
    x, y, w, h = int(x) + inset, int(y) + inset, int(w) - 2 * inset, int(h) - 2 * inset
    width = int(width)
    if w <= 2 * width or h <= 2 * width:
        return [], []
    dark = [(x, y, w, width), (x, y, width, h)]
    light = [(x, y + h - width, w, width), (x + w - width, y, width, h)]
    return dark, light


def screws(x, y, w, h, inset=8, radius=3):
    """The four little screws at a main tile's corners: [(cx, cy, radius)]. Left out in high contrast."""
    x, y, w, h = int(x), int(y), int(w), int(h)
    inset, radius = int(inset), int(radius)
    return [(x + inset, y + inset, radius), (x + w - inset, y + inset, radius),
            (x + inset, y + h - inset, radius), (x + w - inset, y + h - inset, radius)]


# ---- words
def flow(text, first_chars, chars):
    """`text` word-wrapped into rows, NEVER ellipsised: row 0 is at most `first_chars` wide (it sits beside the
    REALLY chip), every later row at most `chars`. A word longer than the current row's width is split across
    rows rather than cut. The caller reserves enough lines to hold every row; nothing is ever dropped."""
    first_chars, chars = max(1, int(first_chars)), max(1, int(chars))
    out, line = [], ""

    def limit():
        return first_chars if not out else chars
    for word in str(text).split():
        while len(word) > limit():
            if line:
                out.append(line)
                line = ""
            lim = limit()
            out.append(word[:lim])
            word = word[lim:]
        if not line:
            line = word
        elif len(line) + 1 + len(word) <= limit():
            line += " " + word
        else:
            out.append(line)
            line = word
    if line:
        out.append(line)
    return out


def wrap(text, chars, lines):
    """`text` as at most `lines` lines of at most `chars` characters, broken at spaces; what does not fit ends
    in '...'. A word longer than a line is cut."""
    chars = max(4, int(chars))
    out, line = [], ""
    for word in str(text).split():
        while len(word) > chars:
            if line:
                out.append(line)
                line = ""
            out.append(word[:chars])
            word = word[chars:]
        if not line:
            line = word
        elif len(line) + 1 + len(word) <= chars:
            line += " " + word
        else:
            out.append(line)
            line = word
    if line:
        out.append(line)
    if len(out) > lines > 0:
        out = out[:lines]
        out[-1] = out[-1][:chars - 3].rstrip() + "..."
    return out[:max(0, lines)]


def clock_text(seconds):
    """'01:42', or '1:02:03' past an hour."""
    s = max(0, int(seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


# ---- what moves, and only because a number did
def peak_step(peak, value, now, hold=PEAK_HOLD, fall=PEAK_FALL):
    """The peak mark after one more reading: (value, when). It jumps up with the reading, stays for `hold`
    seconds, then falls steadily back to the reading. `peak` is the last answer, or None."""
    if peak is None or value >= peak[0]:
        return (value, now)
    held = now - peak[1]
    if held <= hold:
        return peak
    return (max(value, peak[0] - fall * (held - hold)), now - hold)


def jitter(values, beat, most=JITTER_MOST):
    """How far the needle trembles, in degrees, this time: at most `most` either way, and only as much as the
    last few real readings were spread. Steady readings give none at all; it is never random."""
    recent = [v for v in (values or ())[-6:] if isinstance(v, (int, float))]
    if len(recent) < 2:
        return 0.0
    mean = sum(recent) / len(recent)
    spread = math.sqrt(sum((v - mean) ** 2 for v in recent) / len(recent))
    if spread < 1e-9:
        return 0.0
    return min(most, 30.0 * spread) * (1 if beat % 2 else -1)


# ---- lamps
def lamps(value, count=LAMPS):
    """How many of a row of lamps are lit for a reading of 0 to 1."""
    return ss.lit(value, 1.0, count)


def lamp_boxes(x, y, w, h, count=LAMPS, gap=4):
    """The boxes of a row of lamps, left to right."""
    each = max(2, (w - gap * (count - 1)) // count)
    return [(x + i * (each + gap), y, each, h) for i in range(count)]


def flux_lit(value):
    """How many of the five Flux lamps are lit: none at rest, all five only when the scale is full."""
    value = 0.0 if value != value else max(0.0, min(1.0, value))
    return min(FLUX, int(value * FLUX + 0.5))


def flux_lamps(value, peak=0.0, flared=False):
    """Each Flux lamp's state, lowest first: "on"; "white" for the top lamp when the scale is pegged, and for
    the highest lit lamp for a moment after the reading jumped (the snap); "trail" for lamps the reading has
    just fallen back from (up to the peak mark); "off"."""
    lit, held = flux_lit(value), flux_lit(max(value, peak or 0.0))
    out = []
    for i in range(FLUX):
        if i < lit:
            out.append("white" if (i == FLUX - 1 and lit == FLUX) or (flared and i == lit - 1) else "on")
        else:
            out.append("trail" if i < held else "off")
    return out


def flux_colour(i, accent, accent2):
    """A Flux lamp's own colour: the feature colour's partner at the bottom, the feature colour at the top."""
    return ss.mix(accent2, accent, i / (FLUX - 1))


def flux_text(value):
    """'3/5': the lamps as words, so the state reads without colour."""
    return f"{flux_lit(value)}/{FLUX}"


def flux_thresholds(full_db, count=FLUX):
    """The real dB change each Flux lamp stands for, lowest first: lamp i lights once the average change reaches
    (i+1)/count of `full_db`. Honest labelling, so the lamps are not just a pretty row."""
    full_db = float(full_db) if full_db == full_db else 0.0
    return [round((i + 1) / count * full_db, 1) for i in range(count)]


def flux_db_label(db, full_db, count=FLUX):
    """The honest threshold line under the Flux lamps: 'NOW 2.3 dB  LAMPS AT 1.2 2.4 3.6 4.8 6.0 dB'."""
    now = f"{float(db):.1f}" if db == db else "--"
    steps = " ".join(f"{t:g}" for t in flux_thresholds(full_db, count))
    return f"NOW {now} dB   LAMPS AT {steps} dB"


# ---- the arc needle
def needle_angle(value):
    """The needle's angle in degrees, anticlockwise from 3 o'clock: far left at 0, far right at 1."""
    value = 0.0 if value != value else max(0.0, min(1.0, value))
    return NEEDLE_FROM - NEEDLE_SPAN * value


def on_arc(cx, cy, radius, value, nudge=0.0):
    """The point on the arc for a reading (screen coordinates: y grows downwards); `nudge` turns it a few
    degrees more, for the tremble."""
    a = math.radians(needle_angle(value) - nudge)
    return round(cx + radius * math.cos(a)), round(cy - radius * math.sin(a))


def afterimage(values, most=3):
    """The previous up-to-`most` REAL readings to ghost behind a needle, newest first. The current (last)
    reading is left out, and an unchanged repeat is skipped so each ghost sits at a distinct place. Real past
    values only; no motion is invented."""
    vals = [v for v in (values or ()) if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if len(vals) < 2:
        return []
    current = vals[-1]
    out = []
    for v in reversed(vals[:-1]):
        v = max(0.0, min(1.0, float(v)))
        if abs(v - (out[-1] if out else current)) < 1e-9:
            continue
        out.append(v)
        if len(out) >= most:
            break
    return out


def arc_ticks(cx, cy, radius, count=LAMPS, length=12):
    """The tick marks round the arc: [(x1, y1, x2, y2, k)], k the reading each one stands for."""
    out = []
    for i in range(count + 1):
        k = i / count
        out.append(on_arc(cx, cy, radius, k) + on_arc(cx, cy, radius - length, k) + (k,))
    return out


# ---- the radar
SWEEP_QUANTUM = 18.0            # the sweep steps rather than glides: 360/18 = 20 steps a turn
BLIP_SHAPES = {"wifi": "square", "bt": "diamond", "mesh": "triangle", "gps": "plus"}   # a shape per source


def blip_shape(source):
    """The shape a source's blips are drawn with: Wi-Fi a square, Bluetooth a diamond, mesh a triangle, GPS a
    plus. So a source reads by shape, not only by its quarter of the radar."""
    return BLIP_SHAPES.get(source, "square")


def sweep_angle(t, period=SWEEP_SECONDS):
    """Where the radar's sweep line is at time t, in degrees clockwise from the top."""
    return (t % period) / period * 360.0


def step_angle(angle, step=SWEEP_QUANTUM):
    """An angle snapped down to the nearest `step` degrees, so the sweep steps round in ~18-degree jumps rather
    than gliding smoothly."""
    if step <= 0:
        return angle % 360.0
    return (math.floor((angle % 360.0) / step) * step) % 360.0


def sweep_trail(angle, steps=SWEEP_STEPS, each=SWEEP_STEP_DEGREES):
    """The fading wedge behind the sweep line: [(start, span, strength)], degrees clockwise from the top, the
    step just behind the line first and strongest."""
    return [((angle - (i + 1) * each) % 360.0, each, round(1.0 - i / steps, 3)) for i in range(steps)]


def pie(start, span):
    """A wedge given clockwise from the top, as the (start, span) a painter's pie wants: sixteenths of a
    degree, anticlockwise from 3 o'clock."""
    return round((90.0 - start - span) * 16), round(span * 16)


def glow(angle, sweep):
    """How bright a blip is, 0.35 to 1: brightest just after the sweep has passed it, fading until it comes
    round. With the sweep at rest (None) every blip is at full."""
    if sweep is None:
        return 1.0
    return 1.0 - 0.65 * ((sweep - angle) % 360.0) / 360.0


def blips(heard, cx, cy, radius, most=RADAR_MOST):
    """The radar's blips from {source: [strength 0 to 1, ...]}: [(x, y, strength, angle, source)]. Each source has
    its own quarter; within it the blips are spread evenly, stronger ones nearer the middle. A blip's bearing
    is arbitrary and says nothing about where anything is: the radios give a strength, never a bearing or a
    range."""
    out = []
    for q, key in enumerate(SECTORS):
        bars = [k for k in (heard or {}).get(key) or () if isinstance(k, (int, float)) and not isinstance(k, bool)]
        bars = bars[:most]
        for j, k in enumerate(bars):
            k = max(0.0, min(1.0, float(k)))
            angle = q * 90.0 + (j + 0.5) / len(bars) * 90.0
            r = radius * (0.12 + 0.8 * (1.0 - k))
            a = math.radians(angle)
            out.append((round(cx + r * math.sin(a)), round(cy - r * math.cos(a)), k, angle, key))
    return out


def sweep_end(cx, cy, radius, angle):
    a = math.radians(angle)
    return round(cx + radius * math.sin(a)), round(cy - radius * math.cos(a))


# ---- the in and out timeline, and the traces
def timeline(pairs, x, y, w, h, full, slots=SLOTS, times=None):
    """The ARRIVALS tick timeline: [(x, y, w, h, "in" | "out")] for a minute of (newly heard, no longer heard)
    pairs, newest at the right. A tick above the middle line is newly heard, one below is no longer heard; a
    second in which neither happened has no tick at all."""
    pairs = list(pairs or ())[-slots:]
    step = max(2, w // slots)
    half = h // 2
    out = []
    for i, (came, went) in enumerate(pairs):
        bx = (x + w - step + round(w * times[i] / max(1, slots - 1)) if times
              else x + w - (len(pairs) - i) * step)
        for n, way in ((came, "in"), (went, "out")):
            if n and n > 0:
                tall = max(2, min(half - 1, round(half * min(1.0, n / full))))
                out.append((bx, y + half - tall if way == "in" else y + half + 1, step - 1, tall, way))
    return out


def trace_points(values, x, y, w, h, slots=SLOTS, times=None):
    """A minute of readings (0 to 1) as the points of a line, newest at the right edge, a flat reading along
    the bottom."""
    values = list(values or ())[-slots:]
    step = w / max(1, slots - 1)
    start = x + w - step * (len(values) - 1)
    positions = ([x + w + step * offset for offset in times[-slots:]] if times
                 else [start + i * step for i in range(len(values))])
    return [(round(at), round(y + h - 1 - max(0.0, min(1.0, value)) * (h - 2)))
            for at, value in zip(positions, values)]


def fill_to_baseline(points, baseline_y):
    """A trace's points closed down to a baseline into a filled polygon: the points, then back along the
    baseline. For DISTURBANCE, which fills its trace down to the learned calm level. [] for no points."""
    points = list(points or ())
    if not points:
        return []
    return points + [(points[-1][0], int(baseline_y)), (points[0][0], int(baseline_y))]


# ---- the ARRIVALS split-flap readout
def flap_cards(text, x, y, w, h, gap=4):
    """A row of split-flap cards, one per character of `text`, centred in `w`: [(cx, y, cw, h, char)]. Each
    card is drawn as a little flap with a mid-line; the characters are the real came / went figures."""
    text = str(text)
    n = max(1, len(text))
    cw = max(6, (int(w) - gap * (n - 1)) // n)
    total = n * cw + (n - 1) * gap
    sx = int(x) + (int(w) - total) // 2
    return [(sx + i * (cw + gap), int(y), cw, int(h), ch) for i, ch in enumerate(text)]


# ---- the VISITORS age axis
def age_axis(ages, x, y, w, h, window=SLOTS, most=64):
    """The newly-heard devices plotted against how recently first heard: [(px, top, strength 0 to 1)]. 'Now'
    (0 s) is at the right, `window` s ago at the left; the mark's `strength` (its freshness) also sets how tall
    it is drawn. Real first-heard ages only; no device is named or placed."""
    window = max(1e-6, float(window))
    out = []
    for a in list(ages or ())[:most]:
        if not isinstance(a, (int, float)) or isinstance(a, bool):
            continue
        a = max(0.0, min(window, float(a)))
        fresh = 1.0 - a / window
        px = int(x) + round(fresh * (int(w) - 1))
        top = int(y) + int(h) - max(1, round(fresh * (int(h) - 1)))
        out.append((px, top, round(fresh, 3)))
    return out


# ---- the first-heard log
def log_rows(ages, rows):
    """The VISITORS log: one line for each device first heard in the last minute, newest first, as (words,
    freshness 0 to 1). No device is named. With none, one calm line says so."""
    rows = max(1, rows)
    ages = sorted(a for a in ages or () if isinstance(a, (int, float)))
    if not ages:
        return [("NOTHING NEW IN THE LAST MINUTE", 0.0)]
    out = [(f"FIRST HEARD {int(a):>2} S AGO", max(0.0, 1.0 - a / 60.0)) for a in ages[:rows]]
    if len(ages) > rows:
        out[-1] = (f"AND {len(ages) - rows + 1} MORE", 0.0)
    return out


# ---- the SPIRIT BOX level meter
def vu_bar(value, x, y, w, h, segments=20, gap=2):
    """A segmented VU / level bar for a reading of 0 to 1, left to right: [(x, y, w, h, k, lit)], with k the
    fraction each segment stands for (its colour on the heat ramp) and lit whether the reading reaches it."""
    segments = max(1, int(segments))
    value = 0.0 if value != value else max(0.0, min(1.0, float(value)))
    lit_n = int(value * segments + 1e-9)
    each = max(1, (int(w) - gap * (segments - 1)) // segments)
    out = []
    for i in range(segments):
        out.append((int(x) + i * (each + gap), int(y), each, int(h), round((i + 1) / segments, 3), i < lit_n))
    return out


# ---- the list dial
def dial(index, count, x, w):
    """The SPIRIT BOX's dial: one tick for each word on the list, [(x, picked)], with the tick the noise landed
    on marked. `index` None marks none."""
    step = w / max(1, count)
    return [(round(x + (i + 0.5) * step), i == index) for i in range(count)]


# ---- the sky
def sky_xy(az, el, radius):
    """A satellite on a round sky: straight up in the middle, the horizon on the rim, north at the top."""
    r = (90.0 - max(0.0, min(90.0, el))) / 90.0 * radius
    a = math.radians(az)
    return r * math.sin(a), -r * math.cos(a)


def strength_bars(sats, x, y, w, h, full=50.0, gap=4):
    """COLD SPOTS' replay fallback: per-satellite strength bars, left to right, for a session that kept no sky
    positions (a replay never does). [(bx, by, bw, bh, strength 0 to 1)], each bar as tall as its strength.
    Strengths only; no place in the sky."""
    rows = [s for s in sats or () if isinstance(s, (list, tuple)) and len(s) == 3
            and isinstance(s[2], (int, float)) and not isinstance(s[2], bool)]
    n = len(rows)
    if n == 0 or w <= 0 or h <= 0:
        return []
    each = max(1, (int(w) - gap * (n - 1)) // n)
    out = []
    for i, s in enumerate(rows):
        k = max(0.0, min(1.0, float(s[2]) / full)) if full else 0.0
        bh = max(1, int(round(k * (int(h) - 1))))
        out.append((int(x) + i * (each + gap), int(y) + int(h) - bh, each, bh, round(k, 3)))
    return out


def sky_positions_known(sats):
    """Whether the sky holds any real place for its satellites. False for a replayed session (positions are
    never recorded), which is when COLD SPOTS falls back to plain strength bars."""
    return any(isinstance(s, (list, tuple)) and len(s) == 3
               and isinstance(s[0], (int, float)) and not isinstance(s[0], bool)
               and isinstance(s[1], (int, float)) and not isinstance(s[1], bool)
               for s in sats or ())


def sky_points(sats, cx, cy, radius, full=50.0):
    """[(x, y, strength 0 to 1, placed)] for a list of [az, el, dB-Hz]. A satellite whose place in the sky is
    not known (a replayed session never holds it) is put on a ring in the order given, and `placed` is False."""
    rows = [s for s in sats or () if isinstance(s, (list, tuple)) and len(s) == 3
            and isinstance(s[2], (int, float)) and not isinstance(s[2], bool)]
    out = []
    for i, (az, el, ss_) in enumerate(rows):
        k = max(0.0, min(1.0, float(ss_) / full))
        if isinstance(az, (int, float)) and isinstance(el, (int, float)):
            dx, dy = sky_xy(float(az), float(el), radius)
            out.append((round(cx + dx), round(cy + dy), k, True))
        else:
            dx, dy = sky_xy(360.0 * i / len(rows), 30.0, radius)
            out.append((round(cx + dx), round(cy + dy), k, False))
    return out


# ---- the stillness ring
STILL_FULL_SECONDS = 60.0       # the ring is full here: 60 s sits inside the 70 s remembered history, so it can
#                                 actually complete (the old 120 s scale never passed ~58% and never read "sure")
STILL_SEGMENTS = 12             # the ring is twelve segments
STILL_GAP_DEG = 6.0             # with a six-degree gap between neighbours
STILL_PER_SEGMENT = STILL_FULL_SECONDS / STILL_SEGMENTS   # five seconds a segment


def still_value(seconds, full=STILL_FULL_SECONDS):
    """How full the stillness ring is for `seconds` of stillness, 0 to 1. Full at `full` seconds; because that
    is inside the remembered history the ring can complete, unlike the old 120 s scale."""
    if full <= 0 or seconds != seconds:
        return 0.0
    return max(0.0, min(1.0, float(seconds) / float(full)))


def still_lit(value, count=STILL_SEGMENTS):
    """How many of the ring's segments are lit for a fill of 0 to 1."""
    value = 0.0 if value != value else max(0.0, min(1.0, value))
    return min(int(count), int(value * count + 1e-9))


def still_newest(value, count=STILL_SEGMENTS):
    """The index of the frontier (newest-lit) segment, or None when none is lit. This is the one outlined when
    the elapsed time is history-capped (unsure)."""
    lit = still_lit(value, count)
    return lit - 1 if lit > 0 else None


def ring_segments(value, count=STILL_SEGMENTS, gap=STILL_GAP_DEG):
    """Each segment of the stillness ring as a painter's pie, the first at the top, clockwise: [(start, span,
    lit)] in the (start, span) a pie wants (sixteenths of a degree, anticlockwise from 3 o'clock). A `gap`-degree
    gap sits between neighbours; `lit` says whether the fill has reached that segment."""
    count = max(1, int(count))
    lit = still_lit(value, count)
    each = 360.0 / count
    return [pie(i * each + gap / 2.0, each - gap) + (i < lit,) for i in range(count)]


def dial_span(value):
    """How far round the stillness clock's ring is filled, in degrees."""
    value = 0.0 if value != value else max(0.0, min(1.0, value))
    return 360.0 * value


def ring_marks(cx, cy, radius, count=4, length=8):
    """Marks round the stillness ring, the first at the top: [(x1, y1, x2, y2)]."""
    out = []
    for i in range(count):
        a = math.radians(360.0 * i / count)
        out.append((round(cx + radius * math.sin(a)), round(cy - radius * math.cos(a)),
                    round(cx + (radius + length) * math.sin(a)), round(cy - (radius + length) * math.cos(a))))
    return out


# ---- the first screen
INTRO_BEATS = (0.2, 0.9, 1.6)       # seconds at which each of the three sentences starts to appear
INTRO_FADE = 0.4                    # each one comes up over this long, in three steps
INTRO_FLICKER = (1.0, 0.3, 1.0, 0.5, 1.0)     # the last sentence catches like a lamp: five steps of 0.12 s, then steady
INTRO_CARDS = (2.4, 3.0)            # the cards underneath come up between these


def intro_stage(elapsed, plain=False):
    """What the first screen shows `elapsed` seconds after it opened: {"hero": [0 to 1 for each of the three
    sentences], "cards": 0 to 1, "done": whether it has finished moving}. A short beat: the sentences arrive one
    at a time, the last one catching like a lamp, then the cards. `plain` (high contrast) shows everything at
    once, with no fade and no flicker."""
    if plain or elapsed >= INTRO_CARDS[1]:
        return {"hero": [1.0, 1.0, 1.0], "cards": 1.0, "done": True}
    hero = []
    for i, start in enumerate(INTRO_BEATS):
        t = elapsed - start
        if t < 0:
            hero.append(0.0)
        elif i == 2 and t < 0.12 * len(INTRO_FLICKER):
            hero.append(INTRO_FLICKER[int(t / 0.12)])
        else:
            hero.append(min(1.0, (int(t / (INTRO_FADE / 3)) + 1) / 3))
    cards = 0.0 if elapsed < INTRO_CARDS[0] else min(1.0, (int((elapsed - INTRO_CARDS[0]) / 0.2) + 1) / 3)
    return {"hero": hero, "cards": cards, "done": False}


def intro_layout(w, h, cards, cols=3, gap=8):
    """Where the first screen's parts go: the dark well with the three sentences (stacked when there is height
    for it, else on one line), a heading, a grid of cards (one for each tool) and a last line."""
    stacked = h >= 470 or w < 58 * 16 + 40
    px = 32 if w >= 23 * 16 + 40 else 24
    if stacked:
        well_h = 3 * (px + 8) + 16
        hero = [(0, 12 + i * (px + 8), w, px) for i in range(3)]
    else:
        well_h = px + 28
        third = w // 3
        hero = [(i * third, 14, third, px) for i in range(3)]
    title_y = well_h + 12
    top = title_y + 24
    rows = (cards + cols - 1) // cols
    foot_y = h - 20
    each_h = max(40, min(76, (foot_y - 6 - top - gap * (rows - 1)) // max(1, rows)))
    each_w = (w - gap * (cols - 1)) // cols
    return {"well": (0, 0, w, well_h), "hero": hero, "title": (0, title_y, w),
            "cards": [((i % cols) * (each_w + gap), top + (i // cols) * (each_h + gap), each_w, each_h)
                      for i in range(cards)],
            "foot": (0, foot_y, w)}



