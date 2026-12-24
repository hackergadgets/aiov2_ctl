"""
Spectral mode: the look of Stephen Paul's Spectral, as a Qt stylesheet for this app.

The design is Stephen's. Spectral's native window (native/qml/Theme.qml, Tile.qml, Chip.qml, SetRow.qml,
Corners.qml) draws glass panels with small rounded corners, amber focus rings with a faint wider glow, status
chips, rows with the name in small capitals and the value on the right, and on Orbiter amber HUD brackets on
a panel's corners. This module carries his three looks (Orbiter, Cyber, Terminal) with his names and values,
his type scale, and turns them into a stylesheet that covers the same object names as style.py, so the app
keeps every tab and ability and only the styling changes.

Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the
MIT licence.

Fonts: Spectral ships no font files; it names DejaVu Sans Mono and DejaVu Sans, which are free (Bitstream Vera
licence) and installed on Raspberry Pi OS. Spectral mode asks for the same, with free fallbacks.

Pure logic first (tokens, parsing, the sheet); the Qt part (apply, paint_corners) imports Qt only when called.
"""
import re

CREDIT = "Spectral mode: design by Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), MIT licence."

# ---- his three looks, verbatim from native/qml/Theme.qml
LOOKS = [{
    "id": "orbiter", "name": "Orbiter", "stars": True, "corners": True,
    "bg": "#03060d", "bgTop": "#02040a", "bgBottom": "#090e1c",
    "panel": "#060d16", "panel2": "#0a1620", "panel3": "#040a11",
    "line": "#1a3a46", "line2": "#10242c",
    "text": "#daeef0", "muted": "#688c9a", "labelInk": "#9ab8c4",
    "green": "#68ffe0", "green2": "#34b09e", "amber": "#ffb642", "red": "#ff5c5c",
    "cyan": "#7ad8ff", "blue": "#8f9dff", "onAccent": "#04120f",
    "headTop": "#0a111e", "headBottom": "#050a13", "foot": "#02050b",
    "tileTop": "#0b1721", "tileBottom": "#071018", "dialog": "#07111a", "selBg": "#14202a",
}, {
    "id": "cyber", "name": "Cyber", "stars": False, "corners": False,
    "bg": "#0b0b14", "bgTop": "#0b0b14", "bgBottom": "#0b0b14",
    "panel": "#11111d", "panel2": "#1a1a30", "panel3": "#0a0a16",
    "line": "#3c3c64", "line2": "#26263e",
    "text": "#e6e6ff", "muted": "#8f8fb8", "labelInk": "#b3b3d8",
    "green": "#05d9e8", "green2": "#1e9dab", "amber": "#ff3da6", "red": "#ff3b3b",
    "cyan": "#5ae6f2", "blue": "#b36bff", "onAccent": "#04141a",
    "headTop": "#17172e", "headBottom": "#0c0c18", "foot": "#0a0a14",
    "tileTop": "#18183a", "tileBottom": "#0e0e1e", "dialog": "#13131f", "selBg": "#1c1c42",
}, {
    "id": "terminal", "name": "Terminal", "stars": False, "corners": False,
    "bg": "#040807", "bgTop": "#040807", "bgBottom": "#040807",
    "panel": "#0a120f", "panel2": "#0e1a16", "panel3": "#06100c",
    "line": "#1b2d26", "line2": "#12201b",
    "text": "#d9f7e8", "muted": "#86a89a", "labelInk": "#a6c6b8",
    "green": "#3dff9a", "green2": "#1fae68", "amber": "#ffb21e", "red": "#ff4f4f",
    "cyan": "#3fd8ff", "blue": "#8b9dff", "onAccent": "#04140b",
    "headTop": "#0b1713", "headBottom": "#07100d", "foot": "#060c0a",
    "tileTop": "#0f1d18", "tileBottom": "#08110e", "dialog": "#0d1914", "selBg": "#16392b",
}]
DEFAULT_LOOK = "orbiter"
COLOUR_KEYS = tuple(k for k in LOOKS[0] if k not in ("id", "name", "stars", "corners"))

# His type scale, in pixels at scale 1 (Theme.qml: "tiny is the FLOOR").
TYPE = {"tiny": 12, "small": 13, "body": 14, "lead": 15, "title": 17, "big": 20, "display": 26, "giant": 42}
# His shapes, in pixels at scale 1: chip 4, row 5, tile 6, focus ring 8 and its glow 10; corner bracket 14 x 2.
RADIUS = {"chip": 4, "row": 5, "tile": 6, "ring": 8, "glow": 10}
BRACKET = (14, 2)
MONO = ["DejaVu Sans Mono", "Noto Sans Mono", "Liberation Mono", "monospace"]
SANS = ["DejaVu Sans", "Noto Sans", "Liberation Sans", "sans-serif"]

_LOOK_BLOCK = re.compile(r"\{([^{}]*)\}", re.S)
_PAIR = re.compile(r'(\w+)\s*:\s*("([^"]*)"|true|false)')
_TYPE_ROLE = re.compile(r"readonly property int (\w+):\s*px\((\d+(?:\.\d+)?)\)")
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def parse_theme_qml(text):
    """Read the looks and the type scale out of a Spectral Theme.qml, so a newer Spectral can be checked against
    (or loaded in place of) the copy above. Returns (looks, type_scale)."""
    looks = []
    start = text.find("looks:")
    body = text[start:] if start >= 0 else ""
    for block in _LOOK_BLOCK.findall(body):
        look = {}
        for key, raw, quoted in _PAIR.findall(block):
            look[key] = (raw == "true") if raw in ("true", "false") else quoted
        if "id" in look and "bg" in look:
            looks.append(look)
    scale = {name: float(n) if "." in n else int(n) for name, n in _TYPE_ROLE.findall(text)}
    return looks, scale


def look_ids():
    return [l["id"] for l in LOOKS]


def look(look_id=None):
    """A look by id; an unknown one falls back to Orbiter, as Spectral does, rather than to no colours."""
    for l in LOOKS:
        if l["id"] == look_id:
            return l
    return LOOKS[0]


def px(n, scale=1.0):
    """Whole screen pixels, so edges stay sharp (Theme.px)."""
    return int(round(n * scale))


def rgba(hex_colour, alpha):
    h = hex_colour.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r}, {g}, {b}, {alpha:.2f})"


def tokens(look_id=None):
    """Spectral's colours under the token names style.py uses, so code reading style.TOKENS keeps working."""
    p = look(look_id)
    return {
        "bg": p["bg"], "panel": p["panel"], "card": p["panel2"], "row": p["panel2"], "border": p["line"],
        "text": p["text"], "muted": p["muted"], "tab_off": p["panel3"], "tab_hover": p["selBg"],
        "toast_info": p["cyan"], "toast_good": p["green"], "toast_warn": p["amber"], "toast_hot": p["red"],
        "btn": p["panel2"], "accent": p["green"], "accent2": p["amber"], "field": p["panel3"],
    }


def _fam(names):
    return ", ".join(f'"{n}"' if " " in n else n for n in names)


def stylesheet(look_id=None, scale=1.0, *, palette=None, status_tokens=None):
    """The whole-app stylesheet for a Spectral look. Covers the object names style.stylesheet covers and clears
    any pixel border images, so swapping sheets is all it takes to move between the two skins."""
    p = palette if palette is not None else look(look_id)
    from .statusbar import legible
    status = status_tokens if status_tokens is not None else {"bg": p["bg"], "muted": p["muted"], "accent2": p["amber"]}
    foot_ink = legible(status["muted"], status["bg"])
    stats_ink = legible(status["accent2"], status["bg"])
    s = lambda n: px(n, scale)
    hair = max(1, int(scale))
    T = {k: s(v) for k, v in TYPE.items()}
    R = {k: s(v) for k, v in RADIUS.items()}
    mono, sans = _fam(MONO), _fam(SANS)
    glow = rgba(p["amber"], 0.22)
    tile_grad = (f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {p['tileTop']}, stop:1 {p['tileBottom']})")
    head_grad = (f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {p['headTop']}, stop:1 {p['headBottom']})")
    panel_box = (f"border-image: none; background: {tile_grad}; border: {hair}px solid {p['line']}; "
                 f"border-radius: {R['tile']}px;")
    row_box = (f"border-image: none; background: {p['panel2']}; border: {hair}px solid {p['line']}; "
               f"border-radius: {R['row']}px;")
    toasts = "\n".join(
        f"QFrame#toast_{lvl} {{ border-image: none; background: {p['dialog']}; border: {hair}px solid "
        f"{rgba(p[c], 0.55)}; border-radius: {R['tile']}px; }}\n"
        f"QFrame#toast_{lvl} QLabel#toastTitle {{ color: {p[c]}; }}"
        for lvl, c in (("info", "cyan"), ("good", "green"), ("warn", "amber"), ("hot", "red")))
    return f"""
/* {CREDIT if palette is None else "Ace Controls"} */
* {{ outline: none; font-family: {sans}; font-size: {T['body']}px; }}
#window {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {p['bgTop']}, stop:1 {p['bgBottom']}); }}
QWidget {{ color: {p['text']}; }}
QLabel {{ background: transparent; color: {p['text']}; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
#card {{ {panel_box} }}
#tile {{ {panel_box} }}
#row {{ {row_box} }}
#plain {{ border-image: none; background: transparent; border: none; }}
#drawer {{ border-image: none; background: {p['dialog']}; border: {s(2)}px solid {p['amber']}; border-radius: {R['tile']}px; }}
#drawer QPlainTextEdit, #drawer QLineEdit {{ background: {p['panel3']}; }}

QTabWidget::pane {{ border-image: none; background: {p['panel']}; border: {hair}px solid {p['line']};
    border-radius: {R['tile']}px; top: 0px; }}
QTabWidget[bare="true"]::pane {{ border: none; border-image: none; background: transparent; padding: 0px; margin: 0px; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{ border-image: none; background: {head_grad}; color: {p['muted']}; border: {hair}px solid {p['line']};
    border-bottom: none; border-top-left-radius: {R['tile']}px; border-top-right-radius: {R['tile']}px;
    padding: {s(6)}px {s(12)}px; margin: {s(6)}px {s(3)}px 0px 0px;
    font-family: {mono}; font-size: {T['lead']}px; font-weight: bold; }}
QTabBar::tab:hover {{ background: {p['selBg']}; color: {p['text']}; }}
QTabBar::tab:selected {{ background: {p['panel']}; color: {p['green']}; border: {s(2)}px solid {p['amber']};
    border-bottom: none; margin-top: 0px; padding-top: {s(9)}px; }}
QTabBar::tab:last {{ margin-right: 0px; }}
QTabBar::scroller {{ width: {s(72)}px; }}
#subtabs QTabBar::tab, #igatabs QTabBar::tab {{ font-size: {T['small']}px; padding: {s(4)}px {s(10)}px; margin: {s(4)}px {s(3)}px 0px 0px; }}
#subtabs QTabBar::tab:selected, #igatabs QTabBar::tab:selected {{ margin-top: 0px; padding-top: {s(6)}px; }}
#subtabs[roomy="true"] QTabBar::tab {{ font-size: {T['lead']}px; padding: {s(6)}px {s(14)}px; }}
#subtabs[roomy="true"] QTabBar::tab:selected {{ padding-top: {s(8)}px; }}
QTabWidget#subtabs::pane {{ border-image: none; border: none; background: transparent; top: -1px; }}
QFrame#igapanel {{ border-image: none; background: {p['panel']}; border: none; border-bottom: {hair}px solid {p['line']}; border-radius: 0px; }}

#statusbar {{ border-image: none; border: none; background: transparent; }}
#statusFoot, #statusSnapshot {{ color: {foot_ink}; font-family: {mono}; font-size: {T['tiny']}px; }}
#statusStats {{ color: {stats_ink}; font-family: {mono}; font-size: {T['tiny']}px; }}
#toastTitle {{ font-family: {mono}; font-size: {T['title']}px; font-weight: bold; }}
#toastBody {{ color: {p['text']}; font-size: {T['small']}px; }}
{toasts}

/* chips: plain, on, warn, bad (Chip.qml); set the property "kind" on a #tag or #chip label */
#tag, #chip {{ border-image: none; background: transparent; color: {p['muted']}; border: {hair}px solid {p['line']};
    border-radius: {R['chip']}px; padding: 0px {s(6)}px; min-height: {s(18)}px; font-family: {mono}; font-size: {T['small']}px; }}
#tag {{ color: {p['green']}; border-color: {rgba(p['green'], 0.55)}; }}
#chip[kind="on"] {{ color: {p['green']}; border-color: {rgba(p['green'], 0.55)}; }}
#chip[kind="warn"] {{ color: {p['amber']}; border-color: {rgba(p['amber'], 0.55)}; }}
#chip[kind="bad"] {{ color: {p['red']}; border-color: {rgba(p['red'], 0.55)}; }}

/* rows (SetRow.qml): the name (upper case it in code, QSS has no text-transform), the value in mono */
#setting {{ border-image: none; background: {p['panel2']}; border: {hair}px solid {p['line']}; border-radius: {R['row']}px; }}
#setting:hover, #row:hover {{ border-color: {p['green2']}; }}
#rowname {{ color: {p['labelInk']}; font-size: {T['tiny']}px; }}
#rowvalue {{ color: {p['text']}; font-family: {mono}; font-size: {T['lead']}px; }}

QPushButton {{ border-image: none; background: {p['panel2']}; color: {p['text']}; border: {hair}px solid {p['line']};
    border-radius: {R['row']}px; padding: {s(5)}px {s(12)}px; min-height: {s(26)}px; font-family: {mono}; font-size: {T['body']}px; }}
QPushButton:hover {{ border-color: {p['green2']}; background: {p['selBg']}; }}
QPushButton:pressed, QPushButton:checked {{ background: {p['green']}; color: {p['onAccent']}; border-color: {p['green']}; }}
QPushButton:disabled {{ color: {p['muted']}; border-color: {p['line2']}; }}
QPushButton#iconbtn {{ background: transparent; border: none; padding: 0px; min-height: 0px; }}
QPushButton#iconbtn:hover {{ background: {p['selBg']}; border: none; border-radius: {R['row']}px; }}

/* the focus ring: amber, 2px, rounded (Tile.qml, SetRow.qml) */
QPushButton:focus, QComboBox:focus, QLineEdit:focus, QAbstractSpinBox:focus, QTableWidget:focus, QListWidget:focus,
QPlainTextEdit:focus, QCheckBox:focus {{ border: {s(2)}px solid {p['amber']}; }}

QCheckBox {{ color: {p['text']}; spacing: {s(10)}px; }}
QCheckBox::indicator {{ width: {s(18)}px; height: {s(18)}px; border: {hair}px solid {p['line']};
    border-radius: {R['chip']}px; background: {p['panel3']}; }}
QCheckBox::indicator:checked {{ background: {p['green']}; border-color: {p['green']}; }}

QLineEdit, QComboBox, QAbstractSpinBox {{ border-image: none; background: {p['panel3']}; color: {p['text']};
    border: {hair}px solid {p['line']}; border-radius: {R['row']}px; padding: {s(4)}px {s(8)}px; min-height: {s(26)}px;
    font-family: {mono}; font-size: {T['lead']}px; selection-background-color: {p['green']}; selection-color: {p['onAccent']}; }}
QLineEdit#rowfield {{ min-height: 0px; padding-top: 0px; padding-bottom: 0px; }}
QLineEdit#tabfield, QLineEdit#tabfield:focus {{ border: none; background: {p['panel3']}; min-height: 0px; padding: 0px {s(4)}px; }}
QComboBox QAbstractItemView {{ background: {p['dialog']}; color: {p['text']}; border: {hair}px solid {p['line']};
    selection-background-color: {p['selBg']}; selection-color: {p['amber']}; }}
QPlainTextEdit, QTextBrowser, QTableWidget, QListWidget {{ border-image: none; background: {p['panel3']}; color: {p['text']};
    border: {hair}px solid {p['line']}; border-radius: {R['row']}px; padding: 0px; placeholder-text-color: {p['muted']};
    font-family: {mono}; font-size: {T['body']}px; }}
QTableWidget::item {{ border-bottom: {hair}px solid {p['line2']}; padding: 0px {s(4)}px; }}
QTableWidget::item:selected, QListWidget::item:selected {{ background: {p['selBg']}; color: {p['amber']}; }}
QHeaderView::section {{ background: {head_grad}; color: {p['labelInk']}; border: none;
    border-bottom: {hair}px solid {p['line']}; padding: {s(3)}px {s(6)}px; font-size: {T['tiny']}px; }}

QScrollBar:vertical {{ background: transparent; width: {s(10)}px; margin: {s(2)}px; }}
QScrollBar::handle:vertical {{ background: {p['line']}; border-radius: {s(4)}px; min-height: {s(36)}px; }}
QScrollBar::handle:vertical:hover {{ background: {p['green2']}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0px; width: 0px; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QToolTip {{ background: {p['dialog']}; color: {p['text']}; border: {hair}px solid {p['amber']}; border-radius: {R['chip']}px; padding: {s(4)}px; }}
QMessageBox, QDialog {{ background: {p['dialog']}; }}
QMenu {{ background: {p['dialog']}; border: {hair}px solid {p['line']}; color: {p['text']}; padding: {s(4)}px;
    font-family: {mono}; font-size: {T['body']}px; }}
QMenu::item {{ background: transparent; padding: {s(6)}px {s(18)}px; border-radius: {R['chip']}px; }}
QMenu::item:selected {{ background: {p['selBg']}; color: {p['amber']}; }}
QMenu::item:disabled {{ color: {p['muted']}; }}
QMenu::separator {{ height: {hair}px; background: {p['line']}; margin: {s(4)}px {s(6)}px; }}
"""


def palette_colours(look_id=None, *, palette=None):
    """QPalette role name -> colour, for the Fusion palette under the sheet."""
    p = palette if palette is not None else look(look_id)
    return {"Window": p["bg"], "WindowText": p["text"], "Base": p["panel3"], "AlternateBase": p["panel"],
            "Text": p["text"], "Button": p["panel2"], "ButtonText": p["text"], "Highlight": p["selBg"],
            "HighlightedText": p["amber"], "ToolTipBase": p["dialog"], "ToolTipText": p["text"],
            "PlaceholderText": p["muted"], "Link": p["cyan"]}


def bracket_rects(w, h, scale=1.0):
    """The eight bars of Corners.qml for a panel of w x h, as (x, y, bw, bh, opacity). Top pair full, bottom 0.6."""
    L, t = px(BRACKET[0], scale), px(BRACKET[1], scale)
    return [(0, 0, L, t, 1.0), (0, 0, t, L, 1.0), (w - L, 0, L, t, 1.0), (w - t, 0, t, L, 1.0),
            (0, h - t, L, t, 0.6), (0, h - L, t, L, 0.6), (w - L, h - t, L, t, 0.6), (w - t, h - L, t, L, 0.6)]


STAR_COUNT = 70


def star_points(w, h, count=STAR_COUNT):
    """Orbiter's still starfield for a w x h window (Main.qml): the same fixed scatter every time, as
    (x, y, size, opacity), size 2 for every fifth star and 1 for the rest."""
    stars = []
    for i in range(count):
        a = (i * 7919 + 104729) % 9973 / 9973
        b = (i * 4409 + 15485863) % 7919 / 7919
        stars.append((int(round(a * w)), int(round(b * h)), 2 if i % 5 == 0 else 1, 0.14 + (i % 4) * 0.07))
    return stars


def look_has(feature, look_id=None):
    """True when the look showing (or look_id) wants Orbiter's 'stars' or 'corners'. False in the app's own skin."""
    lid = look_id or current_look()
    return bool(lid) and bool(look(lid).get(feature))


_star_cache = {}


def starfield_pixmap(w, h, colour):
    """The starfield drawn once onto a transparent pixmap of w x h and kept, so a repaint is one blit. Keyed by
    size and colour; only the latest few are kept (a resize makes a new one)."""
    key = (int(w), int(h), str(colour))
    pm = _star_cache.get(key)
    if pm is not None:
        return pm
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QColor, QPainter, QPixmap
    pm = QPixmap(max(1, key[0]), max(1, key[1]))
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    for x, y, size, op in star_points(key[0], key[1]):
        c = QColor(colour)
        c.setAlphaF(op)
        p.fillRect(x, y, size, size, c)
    p.end()
    if len(_star_cache) >= 4:
        _star_cache.pop(next(iter(_star_cache)))
    _star_cache[key] = pm
    return pm


# ---- the Qt part

_state = {"on": False, "look": DEFAULT_LOOK, "saved_sheet": None, "saved_palette": None, "saved_font": None}


def is_on():
    return _state["on"]


def current_look():
    return _state["look"] if _state["on"] else None


def paint_corners(painter, rect, look_id=None, scale=1.0, colour=None):
    """Draw Orbiter's amber HUD brackets inside rect (call from a card's paintEvent). Nothing on flat looks.
    `colour` is the bracket colour (the caller passes style.TOKENS' accent2, so it follows the live tokens);
    without one it is the look's own amber."""
    p = look(look_id or _state["look"])
    if not p["corners"]:
        return
    from PyQt6.QtGui import QColor
    painter.save()
    for x, y, bw, bh, op in bracket_rects(rect.width(), rect.height(), scale):
        c = QColor(colour or p["amber"])
        c.setAlphaF(op)
        painter.fillRect(rect.x() + x, rect.y() + y, bw, bh, c)
    painter.restore()


_sheet_cache = {}


def _cached_sheet(look_id, scale, mode):
    from . import style
    live = style.TOKENS[mode] if style.SPECTRAL == look_id else tokens(look_id)
    status = {name: live[name] for name in ("bg", "muted", "accent2")}
    key = (look_id, scale, tuple(status.items()))
    if key not in _sheet_cache:
        _sheet_cache[key] = stylesheet(look_id, scale, status_tokens=status)
    return _sheet_cache[key]


def apply(app, on, look_id=None, scale=1.0, *, mode="dark", sheet=None):
    """Switch the running app to Spectral mode (on=True) or back to what it had before (on=False), without a
    restart. Saves the app's own sheet, palette and font on the way in and puts them back on the way out.
    `sheet`, going off, is the sheet to put on in place of the saved one (the caller's fresh build), so the
    app is restyled once rather than twice. Returns the look now showing, or None for the app's own skin."""
    from PyQt6.QtGui import QColor, QFont, QPalette
    from . import style
    if on:
        if not _state["on"]:
            _state["saved_sheet"] = app.styleSheet()
            _state["saved_palette"] = QPalette(app.palette())
            _state["saved_font"] = QFont(app.font())
        _state["on"], _state["look"] = True, look(look_id)["id"]
        font = QFont()
        font.setFamilies(SANS)
        font.setPixelSize(px(TYPE["body"], scale))
        with style.restyling():
            app.setFont(font)
        pal = QPalette(app.palette())
        for role, colour in palette_colours(_state["look"]).items():
            pal.setColor(getattr(QPalette.ColorRole, role), QColor(colour))
        with style.restyling():
            app.setPalette(pal)
        style.apply_app_sheet(app, style.depth_overlay(_cached_sheet(_state["look"], scale, mode), mode))
        return _state["look"]
    if _state["on"]:
        style.apply_app_sheet(app, _state["saved_sheet"] if sheet is None else sheet)
        if _state["saved_font"] is not None:
            with style.restyling():
                app.setFont(_state["saved_font"])
        if _state["saved_palette"] is not None:
            with style.restyling():
                app.setPalette(_state["saved_palette"])
    elif sheet is not None and app is not None:
        style.apply_app_sheet(app, sheet)
    _state["on"] = False
    return None
