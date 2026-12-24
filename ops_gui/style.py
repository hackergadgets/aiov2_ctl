"""
One stylesheet for the whole native app, light and dark.

Pure text, so it can be tested without a screen. Colours live in TOKENS and nowhere else.
"""
import gc
import re
from contextlib import contextmanager

FONT_FAMILIES = ["Inter", "Cantarell", "Noto Sans", "DejaVu Sans"]
BASE_POINT_SIZE = 12

TOKENS = {
    "dark": {
        "bg": "#0f1114", "panel": "#171a1f", "card": "#1f2329", "row": "#252a31", "border": "#2f343c",
        "text": "#e6e8eb", "muted": "#8b93a1", "tab_off": "#0a0c0e", "tab_hover": "#262b32",
        "toast_info": "#3fe0d0", "toast_good": "#62e06b", "toast_warn": "#ffd23f", "toast_hot": "#ff6a69",
        "btn": "#262b32", "accent": "#d70a53", "accent2": "#e95420", "field": "#101216",
    },
    "light": {
        "bg": "#e4e8ee", "panel": "#f5f6f8", "card": "#ffffff", "row": "#f8f9fb", "border": "#d5d9e0",
        "text": "#1b1f24", "muted": "#4f5663", "tab_off": "#d3d8e0", "tab_hover": "#eceff3",
        "toast_info": "#006d65", "toast_good": "#206c24", "toast_warn": "#714c00", "toast_hot": "#a22523",
        "btn": "#ffffff", "accent": "#d70a53", "accent2": "#e95420", "field": "#ffffff",
    },
}

# ---- what a person can change about the look, besides the theme and the feature colour
# High contrast: pure black and white, solid edges, nothing see-through. Only the surfaces and the text change;
# the feature colour stays the person's own.
CONTRAST_TOKENS = {
    "dark": {"bg": "#000000", "panel": "#000000", "card": "#000000", "row": "#000000", "border": "#ffffff",
             "text": "#ffffff", "muted": "#d6d6d6", "tab_off": "#000000", "tab_hover": "#2a2a2a",
             "btn": "#000000", "field": "#000000"},
    "light": {"bg": "#ffffff", "panel": "#ffffff", "card": "#ffffff", "row": "#ffffff", "border": "#000000",
              "text": "#000000", "muted": "#2b2b2b", "tab_off": "#ffffff", "tab_hover": "#dcdcdc",
              "btn": "#ffffff", "field": "#ffffff"},
}
BASE_TOKENS = {mode: dict(values) for mode, values in TOKENS.items()}
HIGH_CONTRAST = False
BACKGROUNDS = ("gradient", "plain", "black")        # the dotted gradient, the theme's one flat colour, solid black
FONT_OVERRIDE = None                                # a font family chosen in Settings, in place of the app's own
_SPLEEN = re.compile(r'"Spleen \d+x\d+"')


def set_contrast(on):
    """Switch high contrast on or off in the tokens of both themes. Returns whether it is now on."""
    global HIGH_CONTRAST
    HIGH_CONTRAST = bool(on)
    _refresh_tokens()
    return HIGH_CONTRAST


# Live skin selection and independent depth rendering.
DEPTH_CONTROLS = False
DEPTH_KEY = "depth_controls"
_MODE = "dark"


def theme():
    return _MODE


def set_depth_controls(on):
    global DEPTH_CONTROLS
    DEPTH_CONTROLS = bool(on)
    if not DEPTH_CONTROLS:
        from . import ace_controls
        ace_controls.uninstall()
    return DEPTH_CONTROLS


def depth_overlay(sheet, mode):
    global _MODE
    _MODE = "light" if mode == "light" else "dark"
    if not DEPTH_CONTROLS:
        return sheet
    from . import ace_controls, ace_inputs
    ace_controls.install()
    return sheet + ace_controls.STYLESHEET + ace_inputs.stylesheet()


SPECTRAL = None
SPECTRAL_KEY = "spectral_look"                      # the saved preference: a look id, absent or "" for off


def spectral_choice(value):
    """A saved value as a look id, or None for off. Unknown ids are treated as off, never as a crash."""
    from . import spectral_style
    value = (value or "").strip().lower() if isinstance(value, str) else None
    return value if value in spectral_style.look_ids() else None


def spectral_on():
    return SPECTRAL is not None


def set_spectral(look_id):
    """Turn Spectral mode on with this look, or off with None. Returns the look now in force (or None)."""
    global SPECTRAL
    SPECTRAL = spectral_choice(look_id)
    _refresh_tokens()
    return SPECTRAL


def _refresh_tokens():
    """Rebuild TOKENS from the pixel skin's own (with the feature colour) or Spectral's, then high contrast."""
    from . import spectral_style
    for mode in TOKENS:
        TOKENS[mode].clear()
        if SPECTRAL:
            TOKENS[mode].update(spectral_style.tokens(SPECTRAL))
            MUTED[mode] = TOKENS[mode]["muted"]
        else:
            TOKENS[mode].update(BASE_TOKENS[mode])
            MUTED[mode] = BASE_MUTED[mode]
        if HIGH_CONTRAST:
            TOKENS[mode].update(CONTRAST_TOKENS[mode])


def spectral_palette():
    """QPalette role -> colour for Spectral mode, or None when it is off (the pixel skin keeps its own)."""
    if not SPECTRAL:
        return None
    from . import spectral_style
    return spectral_style.palette_colours(SPECTRAL)


def switch(app, look_id, mode="dark", skin=None, save=True):
    """The one call: move the running app to Spectral (look_id) or back to the pixel skin (None), without a
    restart, and save the choice the way the other appearance settings are saved. `skin` is the pixel corner
    images for `mode` (see skin.py), used when going back. Returns the look now showing, or None."""
    from . import pixel, spectral_style
    look_id = set_spectral(look_id)
    pixel.set_spectral(look_id)
    if callable(skin):              # made from the tokens now in force, not the ones of the look being left
        skin = skin(mode) if not look_id else None
    if look_id:
        spectral_style.apply(app, True, look_id, mode=mode)
    else:
        # The pixel sheet goes straight on in place of the one saved on the way in: restoring that one first
        # and then replacing it restyled every widget twice.
        spectral_style.apply(app, False, sheet=stylesheet(mode, skin) if app is not None else None)
        if app is not None:
            from PyQt6.QtGui import QFont
            font = QFont()
            font.setFamilies(families())
            font.setPointSize(BASE_POINT_SIZE)
            with restyling():
                app.setFont(font)
    if save:
        save_spectral(look_id)
    return look_id


def save_spectral(look_id, path=None):
    from . import data
    values = data.load_settings(path) if path else data.load_settings()
    look_id = spectral_choice(look_id)
    if look_id:
        values[SPECTRAL_KEY] = look_id
    else:
        values.pop(SPECTRAL_KEY, None)
    if path:
        data.save_settings(values, path)
    else:
        data.save_settings(values)


def background(choice):
    return choice if choice in BACKGROUNDS else BACKGROUNDS[0]


def background_fill(choice, mode):
    """The one colour the window is filled with, or None for the dotted gradient."""
    choice = background(choice)
    if choice == "black":
        return "#000000"
    if choice == "plain" or HIGH_CONTRAST:             # high contrast has no gradient: it is flat by definition
        return TOKENS["dark" if mode == "dark" else "light"]["bg"]
    return None


def set_font(family):
    """Use this font family everywhere the app would use its own; an empty one goes back to the app's own."""
    global FONT_OVERRIDE
    family = (family or "").replace('"', "").replace(";", "").strip()
    FONT_OVERRIDE = family or None
    return FONT_OVERRIDE


def families():
    if SPECTRAL:
        from . import spectral_style
        return ([FONT_OVERRIDE] if FONT_OVERRIDE else []) + list(spectral_style.SANS)
    return ([FONT_OVERRIDE] if FONT_OVERRIDE else []) + FONT_FAMILIES


def with_font(sheet):
    """A style sheet with the app's pixel font swapped for the chosen one, when one is chosen."""
    return _SPLEEN.sub(f'"{FONT_OVERRIDE}"', sheet) if FONT_OVERRIDE and sheet else sheet


PIXEL_FAMILY = {16: "Spleen 8x16", 24: "Spleen 12x24", 32: "Spleen 16x32", 64: "Spleen 32x64"}
_PT = re.compile(r"font-size:\s*(\d+(?:\.\d+)?)pt")


def pixel_size_for_pt(pt):
    """The Spleen size that stands in for a point size: only 16, 24, 32 and 64 are crisp."""
    return 64 if pt >= 30 else 32 if pt >= 18 else 24 if pt >= 14 else 16


def pixel_font(px):
    """A Spleen font drawn with no smoothing and no hinting, exactly as the Home screen draws it."""
    from PyQt6.QtGui import QFont
    if FONT_OVERRIDE:                                   # a chosen font is an ordinary one: smoothed as usual
        f = QFont(FONT_OVERRIDE)
        f.setPixelSize(px)
        return f
    f = QFont(PIXEL_FAMILY.get(px, "Spleen 12x24"))
    f.setPixelSize(px)
    f.setStyleStrategy(QFont.StyleStrategy.NoAntialias)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


_SPLEEN_FONT = re.compile(r'font-family:\s*"Spleen \d+x\d+"\s*;?')
_SPLEEN_PX = re.compile(r'font-size:\s*\d+px\s*;?')


def _strip_spleen(sheet):
    """A label's inline sheet with the baked pixel-font family and px size taken out, so another skin's own
    font can show through. Any colour or other declaration in the sheet is left as it was."""
    out = _SPLEEN_FONT.sub("", sheet or "")
    out = _SPLEEN_PX.sub("", out)
    return out.strip()


def crisp_fonts(root):
    """Give every widget under `root` that asks for the pixel font in its style sheet the unsmoothed font,
    and the tab bars theirs. Qt smooths text by default, which makes the pixel font look soft."""
    from PyQt6.QtWidgets import QLabel, QTabBar, QWidget
    if SPECTRAL:                                        # Spectral mode sets its own fonts in its sheet, so the
        # pixel-font overrides a live switch from the pixel skin baked into label sheets (pixelise_sheet) are
        # taken back out, keeping the original under "spleenSheet" so switching back to the pixel skin restores it.
        for lab in root.findChildren(QLabel):
            sheet = lab.styleSheet()
            if "Spleen" in sheet:
                if not lab.property("spleenSheet"):
                    lab.setProperty("spleenSheet", sheet)
                stripped = _strip_spleen(sheet)
                if stripped != sheet:
                    lab.setStyleSheet(stripped)
        return
    for lab in root.findChildren(QLabel):               # back on the pixel skin: put any stripped sheet back
        saved = lab.property("spleenSheet")
        if saved:
            if lab.styleSheet() != saved:
                lab.setStyleSheet(saved)
            lab.setProperty("spleenSheet", None)
    for w in root.findChildren(QWidget):
        if w.property("readingActive"):
            continue
        own = w.property("pixelSheet")                  # its sheet as written, before any chosen font went in
        sheet = own if own else w.styleSheet()
        if "Spleen" in sheet:
            if not own:
                w.setProperty("pixelSheet", sheet)
            shown = with_font(sheet)
            if shown != w.styleSheet():
                w.setStyleSheet(shown)
        m = re.search(r"font-size:\s*(\d+)px", sheet) if "Spleen" in sheet else None
        if m and int(m.group(1)) in PIXEL_FAMILY:
            w.setFont(pixel_font(int(m.group(1))))
    from PyQt6.QtWidgets import QAbstractItemView, QCheckBox, QComboBox, QHeaderView, QLineEdit, QPushButton
    for kind in (QPushButton, QComboBox, QLineEdit, QCheckBox, QAbstractItemView, QHeaderView):
        for w in root.findChildren(kind):
            if w.objectName() != "iconbtn":
                w.setFont(pixel_font(16))
    from PyQt6.QtWidgets import QAbstractItemView, QCheckBox, QComboBox, QHeaderView, QLineEdit, QPushButton
    for kind in (QPushButton, QComboBox, QLineEdit, QCheckBox, QAbstractItemView, QHeaderView):
        for w in root.findChildren(kind):
            if w.objectName() != "iconbtn":
                w.setFont(pixel_font(16))
    from PyQt6.QtWidgets import QLabel
    for lab in root.findChildren(QLabel):
        if lab.objectName() == "tag":                       # a section tag, like RACK and VITALS on the Home screen
            lab.setFont(pixel_font(16))
        if lab.objectName() == "title":                    # card headlines: Spleen with a second strike, so they stand out
            f = pixel_font(24 if lab.font().pixelSize() < 0 or True else 16)
            f.setBold(True)
            lab.setFont(f)
    for bar in root.findChildren(QTabBar):
        sub = bar.parent() is not None and bar.parent().objectName() == "subtabs"
        roomy = sub and bool(bar.parent().property("roomy"))       # the Settings and Tools inner tabs
        bar.setFont(pixel_font(16 if sub and not roomy else 24))


def pixelise_sheet(sheet, force=False):
    """Turn a heading's inline style into the pixel font: anything bold or 14pt and up, or any style if `force`.
    Body text (small and not bold) is left alone. Spleen has one weight, so bold is dropped.
    Under Spectral the pixel font is never forced: Spectral sets its own type in its sheet."""
    if SPECTRAL:
        return sheet
    m = _PT.search(sheet or "")
    if not m or "Spleen" in sheet:
        return sheet
    pt = float(m.group(1))
    if not (force or "bold" in sheet or pt >= 14):
        return sheet
    px = pixel_size_for_pt(pt)
    out = _PT.sub(f'font-family: "{PIXEL_FAMILY[px]}"; font-size: {px}px', sheet, count=1)
    return with_font(out.replace("font-weight: bold;", "").replace("font-weight: bold", ""))


# The grey of helper text, written into dozens of style sheets as the dark theme's value. On the light theme's
# white cards that grey is too faint to read (about 2.7 to 1), so it is swapped for a darker one there.
BASE_MUTED = {"dark": "#9e9e9e", "light": "#5f6368"}
MUTED = dict(BASE_MUTED)
GOOD = {"dark": "#62e06b", "light": "#1f8f2e"}       # "on" and "present": bright on dark, deep on light


def _muted_colours():
    """Helper greys that may still be in an inline sheet after a change of look."""
    from . import spectral_style
    return (*BASE_MUTED.values(), *(look["muted"] for look in spectral_style.LOOKS))


def muted_sheet(sheet, mode):
    """Set the helper-text grey for the active look, whichever look the sheet had before."""
    want = MUTED["light" if mode == "light" else "dark"]
    out = sheet or ""
    for colour in _muted_colours():
        if colour != want:
            out = out.replace(colour, want)
    return out


def good_colour(mode):
    return GOOD["light" if mode == "light" else "dark"]


def is_caption(sheet, text):
    """A short muted heading such as 'Nodes heard' that should also be in the pixel font."""
    m = _PT.search(sheet or "")
    muted = any(colour[1:] in (sheet or "") for colour in _muted_colours())
    return bool(m) and float(m.group(1)) >= 13 and muted and len(text or "") <= 24


def set_feature(hex_colour):
    """Make this the feature colour (borders, the open tab, pressed buttons, highlights) in every theme. Returns the
    colour actually used: a very dark pick is lightened so the interface stays readable."""
    from . import colour
    hx = colour.readable(colour.valid_hex(hex_colour) or colour.DEFAULT)
    for mode in ("dark", "light"):
        BASE_TOKENS[mode]["accent"] = hx                # kept for when Spectral mode goes off again
        BASE_TOKENS[mode]["accent2"] = colour.secondary(hx)
        if not SPECTRAL:                                # Spectral keeps its own accents
            TOKENS[mode]["accent"] = hx
            TOKENS[mode]["accent2"] = colour.secondary(hx)
    return hx


def readable_text(hex_colour):
    """Black or white, whichever reads better on `hex_colour` (for selected text on the feature colour)."""
    try:
        r, g, b = (int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5))
    except (TypeError, ValueError, IndexError):
        return "#ffffff"

    def lin(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    lum = 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
    return "#000000" if (lum + 0.05) / 0.05 > 1.05 / (lum + 0.05) else "#ffffff"


def stylesheet(mode, skin=None):
    """The stylesheet for a theme. With `skin` (name -> image path, see skin.py) cards, buttons, fields and tabs
    get the pixel cut corners; without it they fall back to plain rounded boxes. In Spectral mode it is
    Spectral's sheet whatever the theme, so every caller that rebuilds the sheet keeps the mode."""
    return depth_overlay(_base_sheet(mode, skin), mode)


# Built sheets, keyed by everything that goes into them, so switching back to a look rebuilds nothing.
_SHEET_CACHE = {}


def _base_sheet(mode, skin):
    mode = "dark" if mode == "dark" else "light"
    key = (SPECTRAL, mode, tuple(sorted(TOKENS[mode].items())),
           tuple(sorted(skin.items())) if skin else None, FONT_OVERRIDE)
    sheet = _SHEET_CACHE.get(key)
    if sheet is None:
        if SPECTRAL:
            from . import spectral_style
            sheet = spectral_style._cached_sheet(SPECTRAL, 1.0, mode)
        else:
            sheet = _pixel_stylesheet(mode, skin)
        if len(_SHEET_CACHE) >= 32:
            _SHEET_CACHE.pop(next(iter(_SHEET_CACHE)))
        _SHEET_CACHE[key] = sheet
    return sheet


@contextmanager
def restyling():
    """Python collects no garbage while Qt goes through every widget of the app: for a new sheet, font or palette.

    Qt makes a list of the widgets first and then tells each one, and what a widget does then can make Python collect.
    A closed page that was only waiting to be collected would be destroyed while still on that list, and Qt would go on
    to use it: a segmentation fault, on every version of Qt. The page is collected afterwards instead."""
    running = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if running:
            gc.enable()


def apply_app_sheet(app, sheet):
    """Put `sheet` on the whole app, doing nothing when it is already there. Returns whether it changed.

    Direct replacement keeps the existing Qt stylesheet style alive. On Debian 12 and 13 (Qt 6.4 and 6.8),
    temporarily clearing it during a depth-control switch can crash inside setStyleSheet.
    Keep the faster clear-first path on other recent Qt runtimes for deeply nested pages."""
    if app is None:
        return False
    sheet = sheet or ""
    current = app.styleSheet()
    if current == sheet:
        return False
    if current and sheet:
        from PyQt6.QtCore import qVersion
        version = tuple(map(int, qVersion().split(".")[:2]))
        if version >= (6, 5) and version != (6, 8):
            with restyling():
                app.setStyleSheet("")
    with restyling():
        app.setStyleSheet(sheet)
    return True


def _pixel_stylesheet(mode, skin):
    t = TOKENS["dark" if mode == "dark" else "light"]
    toast_levels = ("info", "good", "warn", "hot")
    toast_rules = []
    for level in toast_levels:
        token = f"toast_{level}"
        frame = f"background: {t['panel']}; border: 2px solid {t[token]};"
        if skin:
            from . import skin as skinmod
            if token in skin:
                frame = "background: transparent; " + skinmod.border_image(token, skin)
        toast_rules.append(f"QFrame#toast_{level} {{ {frame} }}")
        toast_rules.append(f"QFrame#toast_{level} QLabel#toastTitle {{ color: {t[token]}; }}")
    toast_css = "\n".join(toast_rules)
    if skin:
        from . import skin as skinmod
        def img(name):
            return "background: transparent; " + skinmod.border_image(name, skin)
        card, row, tile = img("card"), img("row"), img("tile")
        button, hover, press = img("button"), img("button_hover"), img("button_press")
        field, pane, drawer = img("field"), img("pane"), img("drawer")
        tab_off, tab_hover, tab_on = img("tab_off"), img("tab_hover"), img("tab_on")
        button_pad, field_pad = "padding: 0px 8px;", "padding: 0px 6px;"
        # left padding is bigger than the right: Qt puts a fixed gap between the icon and the text that the
        # right padding does not need to repeat, so matching the two literally would leave more space after the
        # icon than before it.
        tab_pad = "padding: 0px 6px 0px 7px; margin: 6px -4px 0px 0px;"
        # No tab overlaps the pane: both are glass, and where two sheets of glass overlap they look more solid
        # than either. The selected tab ends exactly where the pane starts, and the pane leaves its top border
        # out under it (foldertabs.py), so the two are one surface with no line between them.
        tab_on_pad = "padding: 6px 6px 0px 7px; margin: 0px -4px 0px 0px;"
    else:
        card = f"background: {t['card']}; border: 1px solid {t['border']}; border-radius: 12px;"
        row = card
        tile = f"background: {t['row']}; border: 1px solid {t['border']}; border-radius: 10px;"
        button = f"background: {t['btn']}; border: 1px solid {t['border']}; border-radius: 8px;"
        hover = f"background: {t['tab_hover']}; border: 1px solid {t['accent']}; border-radius: 8px;"
        press = f"background: {t['accent']}; border: 1px solid {t['accent']}; border-radius: 8px;"
        field = f"background: {t['field']}; border: 1px solid {t['border']}; border-radius: 8px;"
        pane = (f"border: 1px solid {t['border']}; border-radius: 0px 12px 12px 12px; background: {t['panel']};")
        drawer = f"background: {t['panel']}; border: 2px solid {t['accent']};"
        tab_off = (f"background: {t['tab_off']}; border: 1px solid {t['border']}; border-bottom: none; "
                   "border-top-left-radius: 10px; border-top-right-radius: 10px;")
        tab_hover = f"background: {t['tab_hover']};"
        tab_on = (f"background: {t['panel']}; border-top: 3px solid {t['accent']}; "
                  f"border-left-color: {t['border']}; border-right-color: {t['border']};")
        button_pad, field_pad = "padding: 6px 14px;", "padding: 6px 12px;"
        tab_pad = "padding: 8px 10px; margin-right: 4px; margin-top: 9px;"
        tab_on_pad = "padding-top: 14px; padding-bottom: 13px; margin-top: 0px; margin-bottom: -2px;"
    no_img = "border-image: none;" if skin else ""
    pixel_tab = 'font-family: "Spleen 12x24"; font-size: 24px;'
    pixel_sub = 'font-family: "Spleen 8x16"; font-size: 16px;'
    return with_font(f"""
* {{ outline: none; }}
#window {{ background: transparent; }}
QLabel {{ background: transparent; color: {t['text']}; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
#card {{ {card} }}
#tile {{ {tile} }}
#row {{ {row} }}
#plain {{ background: transparent; border: none; }}
#drawer {{ {drawer} }}
#drawer QPlainTextEdit, #drawer QLineEdit {{ background: {t['field']}; }}

QTabWidget::pane {{ {pane} top: 0px; }}
QTabWidget[bare="true"]::pane {{ border: none; {no_img} background: transparent; padding: 0px; margin: 0px; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{ {tab_off} color: {t['muted']}; {tab_pad} {pixel_tab} }}
QTabBar::tab:hover {{ {tab_hover} color: {t['text']}; }}
QTabBar::tab:selected {{ {tab_on} color: {t['text']}; {tab_on_pad} }}
QTabBar::tab:last {{ margin-right: 0px; }}
QTabBar::scroller {{ width: 72px; }}
#subtabs QTabBar::tab {{ {pixel_sub} padding: 0px 16px 0px 10px; margin: 4px -6px 0px 0px; }}
#subtabs QTabBar::tab:selected {{ padding: 3px 16px 1px 10px; margin: 0px -6px -2px 0px; }}
#subtabs[roomy="true"] QTabBar::tab {{ {pixel_tab} padding: 1px 16px 1px 10px; margin: 4px -6px 0px 0px; }}
#subtabs[roomy="true"] QTabBar::tab:selected {{ padding: 4px 16px 2px 10px; margin: 0px -6px -2px 0px; }}
#igatabs QTabBar::tab {{ {pixel_sub} padding: 0px 14px 0px 10px; margin: 4px -4px 0px 0px; }}
#igatabs QTabBar::tab:selected {{ padding: 0px 14px 0px 10px; margin: 0px -4px -2px 0px; }}
#igatabs QTabBar::tab:last {{ margin-right: 0px; }}
QFrame#igapanel {{ {no_img} background: {t['panel']}; border: none; border-bottom: 1px solid {t['border']};
    border-radius: 0px; }}

#statusbar {{ border: none; background: transparent; }}
#statusFoot, #statusSnapshot {{ color: {t['muted']}; font-family: "Spleen 8x16"; font-size: 16px; }}
#statusStats {{ color: {t['text']}; font-family: "Spleen 8x16"; font-size: 16px; }}
#toastTitle {{ font-family: "Spleen 12x24"; font-size: 24px; }}
#toastBody {{ color: {t['text']}; font-family: "Spleen 8x16"; font-size: 16px; }}
{toast_css}
QTableWidget::item {{ border-bottom: 1px dotted {t['border']}; padding: 0px 4px; }}
QTableWidget::item:selected {{ background: {t['accent']}; color: #ffffff; }}
#tag {{ background: {t['accent']}; border: none; {no_img} color: #ffffff; padding: 0px 6px; margin: 0px 0px 4px 0px; font-family: "Spleen 8x16"; font-size: 16px; }}
QHeaderView::section {{ color: {t['accent2']}; }}
QTabWidget#subtabs::pane {{ {'border-image: none;' if skin else ''} border: none; background: transparent; top: -1px; }}
QPushButton:focus, QComboBox:focus, QLineEdit:focus, QTableWidget:focus {{ border: 2px solid {t['accent2']}; }}
QPushButton, QComboBox, QLineEdit {{ min-height: 28px; }}
QPushButton#iconbtn {{ min-height: 0px; }}
QPushButton, QComboBox, QLineEdit, QCheckBox, QHeaderView::section, QTableWidget, QListWidget {{ font-family: "Spleen 8x16"; font-size: 16px; }}
QPushButton, QComboBox, QLineEdit {{ min-height: 28px; }}
QPushButton#iconbtn {{ min-height: 0px; }}
QPushButton, QComboBox, QLineEdit, QCheckBox, QHeaderView::section, QTableWidget, QListWidget {{ font-family: "Spleen 8x16"; font-size: 16px; }}

QPushButton {{ {button} color: {t['text']}; {button_pad} }}
QPushButton:hover {{ {hover} }}
QPushButton:pressed {{ {press} color: {readable_text(t['accent'])}; }}
QPushButton:checked {{ {press} color: {readable_text(t['accent'])}; }}
QPushButton:disabled {{ color: {t['muted']}; }}
QPushButton#iconbtn {{ background: transparent; border: none; {no_img} padding: 0px; }}
QPushButton#iconbtn:hover {{ background: {t['tab_hover']}; border: none; {no_img} }}

QCheckBox {{ color: {t['text']}; spacing: 10px; }}
QCheckBox::indicator {{ width: 22px; height: 22px; border: 2px solid {t['muted']}; border-radius: 0px;
                        background: {t['field']}; }}
QCheckBox::indicator:checked {{ background: {t['accent']}; border-color: {t['accent']}; }}

QLineEdit, QComboBox, QAbstractSpinBox {{ {field} color: {t['text']}; {field_pad} }}
QLineEdit#rowfield {{ min-height: 0px; padding-top: 0px; padding-bottom: 0px; }}
QLineEdit#tabfield, QLineEdit#tabfield:focus {{ font-family: "Spleen 12x24"; font-size: 24px;
    border: none; {no_img} background: {t['field']}; min-height: 0px;
    padding: 0px 4px; selection-background-color: {t['accent']}; selection-color: {readable_text(t['accent'])}; }}
QComboBox QAbstractItemView {{ background: {t['card']}; color: {t['text']};
                               selection-background-color: {t['accent']}; border: 1px solid {t['border']}; }}
QPlainTextEdit, QTextBrowser, QTableWidget, QListWidget {{ {field} color: {t['text']};
                                placeholder-text-color: {t['muted']}; padding: 0px; }}
QListWidget::item:selected {{ background: {t['accent']}; color: {readable_text(t['accent'])}; }}
QHeaderView::section {{ background: {t['card']}; color: {t['muted']}; border: none; padding: 3px 6px; }}

QScrollBar:vertical {{ background: transparent; width: 12px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {t['border']}; border-radius: 0px; min-height: 36px; }}
QScrollBar::handle:vertical:hover {{ background: {t['muted']}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0px; width: 0px; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QToolTip {{ background: {t['card']}; color: {t['text']}; border: 1px solid {t['border']}; padding: 4px; }}
QMessageBox {{ background: {t['card']}; }}
QMenu {{ background: {t['card']}; border: 1px solid {t['border']}; color: {t['text']};
        padding: 4px; font-family: "Spleen 8x16"; font-size: 16px; }}
QMenu::item {{ background: transparent; padding: 6px 18px; }}
QMenu::item:selected {{ background: {t['accent']}; color: {readable_text(t['accent'])}; }}
QMenu::item:disabled {{ color: {t['muted']}; }}
QMenu::separator {{ height: 1px; background: {t['border']}; margin: 4px 6px; }}
#setting {{ background: transparent; border: none; {no_img} border-bottom: 1px dotted {t['border']}; }}
""")


# The crisp Spleen pixel sizes (docs/DESIGN.md). Spleen is only sharp at these; anything between is blurry.
SPLEEN_SIZES = (12, 16, 24, 32, 64)
# Runtime trimmings the pixel look never uses: the surfaces are flat, so a drop shadow or blur is drift.
RUNTIME_EFFECTS = ("QGraphicsDropShadowEffect", "QGraphicsBlurEffect", "QGraphicsColorizeEffect",
                   "QGraphicsOpacityEffect", "setGraphicsEffect")


def lint_pixel_look(name, text):
    """Names of pixel-look rule breaks in one source file's text, the mechanical ones from docs/DESIGN.md:
    no rounded corners (a skin border-image carries the diagonal cut, never a radius or a rounded shape),
    Spleen only at its crisp sizes, and no runtime graphics effects. Pure text, so it is tested without a
    screen. This file is the one place the rounded box is allowed, as the fallback when there is no skin, so
    the test leaves style.py out of the scan."""
    problems = []
    for m in re.finditer(r"border-radius:\s*(\d+)px", text):
        if int(m.group(1)) != 0:
            problems.append(f"{name}: border-radius {m.group(1)}px (use a skin border-image, not a radius)")
    if "drawRoundedRect" in text:
        problems.append(f"{name}: drawRoundedRect (paint a chamfered shape, not a rounded one)")
    for m in re.finditer(r"font-size:\s*(\d+)px", text):
        px = int(m.group(1))
        if px not in SPLEEN_SIZES and "Spleen" in text[max(0, m.start() - 600):m.end() + 600]:
            problems.append(f"{name}: Spleen font-size {px}px off the ladder {SPLEEN_SIZES}")
    for effect in RUNTIME_EFFECTS:
        if effect in text:
            problems.append(f"{name}: {effect} (the pixel look uses no runtime effects)")
    return problems


def check(sheet):
    """Names of problems in a stylesheet: unbalanced braces or colours that are not hex."""
    problems = []
    if sheet.count("{") != sheet.count("}"):
        problems.append("unbalanced braces")
    for value in re.findall(r"#[0-9A-Za-z]+(?=[;\s}])", sheet):
        if value.startswith("#") and re.fullmatch(r"#[0-9a-fA-F]{3,8}", value) is None and \
                not re.fullmatch(r"#[A-Za-z]+", value):
            problems.append(f"bad colour {value}")
    return problems
