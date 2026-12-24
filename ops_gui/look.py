"""
The saved look, for windows that are not the Ops app itself: the tray's panels and the installer window.

Those run in their own processes, so none of the app's styling reaches them and they used to come up in the
desktop's stock grey whatever theme, colour and skin the person had chosen. This reads the same saved settings
the app reads and builds the same stylesheet, palette and font from them.

Nothing here is saved or changed: it only reads the settings. The pixel skin's corner images are written to a
folder of their own, so a panel opening never rewrites the images the running app is drawing with.
"""
import os

DARK_ROLES = (("Window", "#1e1e1e"), ("WindowText", "#e0e0e0"), ("Base", "#252525"), ("AlternateBase", "#2c2c2c"),
              ("Text", "#e0e0e0"), ("Button", "#333333"), ("ButtonText", "#e0e0e0"), ("Highlight", "#3d7ab8"),
              ("HighlightedText", "#ffffff"), ("ToolTipBase", "#333333"), ("ToolTipText", "#e0e0e0"))


def panel_skin_dir():
    """Where panels outside the app keep their corner images: beside the app's, never the same folder."""
    return os.path.join(os.path.expanduser("~"), ".cache", "ops_gui", "skin-panels")


def prepare(settings, system_dark=False):
    """Put the saved accent, contrast, font, skin and depth in force for this process, the way the app does when
    it opens, and return the theme: 'dark' or 'light'."""
    from . import data, pixel, style
    settings = settings if isinstance(settings, dict) else {}
    accent = style.set_feature(settings.get("accent"))
    pixel.set_accent(accent, style.TOKENS["dark"]["accent2"])
    style.set_contrast(settings.get("high_contrast"))
    pixel.set_contrast(settings.get("high_contrast"))
    style.set_font(settings.get("font"))
    look = settings.get(style.SPECTRAL_KEY)
    style.set_spectral(None if look == "ace_controls" else look)       # a retired look falls back to the pixel skin
    pixel.set_spectral(style.SPECTRAL)
    style.set_depth_controls(settings.get(style.DEPTH_KEY, False))
    return data.resolve_theme(settings.get("theme"), system_dark)


def sheet_for(mode):
    """The stylesheet for the look now in force, with the pixel corners when they can be drawn."""
    from . import skin, style
    try:
        solid = style.HIGH_CONTRAST
        built = skin.build(mode, style.TOKENS[mode], panel_skin_dir(), alpha=255 if solid else None,
                           variant="-hc" if solid else "")
    except Exception:
        built = None                                                   # plain rounded boxes, still themed
    return style.stylesheet(mode, built)


def palette_for(mode, base):
    """The app's palette for this theme, starting from `base` (the style's standard palette)."""
    from PyQt6.QtGui import QColor, QPalette
    from . import style
    pal = QPalette(base)
    spectral = style.spectral_palette()
    if spectral:
        for role, colour in spectral.items():
            pal.setColor(getattr(QPalette.ColorRole, role), QColor(colour))
    elif mode == "dark":
        for role, colour in DARK_ROLES:
            pal.setColor(getattr(QPalette.ColorRole, role), QColor(colour))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(style.TOKENS[mode]["muted"]))
    return pal


def font_for():
    from PyQt6.QtGui import QFont
    from . import style
    font = QFont()
    font.setFamilies(style.families())
    font.setPointSize(style.BASE_POINT_SIZE)
    return font


def installer_sheet():
    """The few rules that are the installer window's own, on top of the app's sheet: its text in the app's
    font and a larger heading. Nothing here sizes the tick boxes, so with depth controls on they are the Ace
    switches at their full size, as in the app."""
    from . import style
    if style.SPECTRAL or style.FONT_OVERRIDE:
        font, heading = f'font-family: "{style.families()[0]}";', "font-size: 24px;"
    else:
        font, heading = 'font-family: "Spleen 8x16"; font-size: 16px;', 'font-family: "Spleen 8x16"; font-size: 32px;'
    t = style.TOKENS[style.theme()]
    return (f"QLabel {{ {font} }}\nQLabel#heading {{ {heading} font-weight: bold; }}\n"
            "QCheckBox { spacing: 12px; }\n"
            f"QPushButton {{ min-width: 104px; {font} }}\n"
            "QPushButton#next { min-width: 240px; }\n"
            f"QPushButton[aceCompact=\"true\"] {{ min-width: 0px; {font} }}\n"
            f"QLabel#step {{ color: {t['muted']}; padding: 4px 18px 6px 0px; border-bottom: 3px solid transparent; }}\n"
            f"QLabel#step[state=\"done\"] {{ color: {t['text']}; }}\n"
            f"QLabel#step[state=\"now\"] {{ color: {t['accent']}; border-bottom: 3px solid {t['accent']}; }}\n"
            f"QProgressBar {{ min-height: 26px; border: 2px solid {t['muted']}; border-radius: 0px; "
            f"background: {t['bg']}; color: {t['text']}; text-align: center; {font} }}\n"
            # Past half way the figure in the middle is on the filled part, so it takes a colour that reads there.
            f"QProgressBar[past=\"true\"] {{ color: {style.readable_text(t['accent'])}; }}\n"
            f"QProgressBar::chunk {{ background: {t['accent']}; }}\n" + _tone_rules(t))


def _tone_rules(t):
    """What each installer key does, in colour, for looks whose keys are drawn by the sheet. The Ace keys read
    the same property and paint themselves, so with depth controls on there is nothing to add."""
    from . import style
    if style.DEPTH_CONTROLS:
        return ""
    rules = ""
    for tone, colour in (("go", t["accent"]), ("done", "#1f7f4b"), ("caution", t["accent2"])):
        rules += (f"QPushButton[aceTone=\"{tone}\"]:enabled {{ border-image: none; background: {colour}; "
                  f"border: 2px solid {colour}; color: {style.readable_text(colour)}; }}\n"
                  f"QPushButton[aceTone=\"{tone}\"]:enabled:hover, QPushButton[aceTone=\"{tone}\"]:enabled:focus "
                  f"{{ border: 2px solid {t['text']}; }}\n")
    return rules


INSTALLER_FONT_KEY = "installer_system_font"      # the installer's own choice; the app's font setting is not touched


def system_font_family():
    """The desktop's own font, whatever this process has set for itself."""
    from PyQt6.QtGui import QFontDatabase
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont).family()


def font_choice_offered(settings):
    """Whether the installer should offer its system font switch: only while the app is on its own pixel font.
    Someone who has already picked a font in Settings, or a look that brings its own, has nothing to switch."""
    settings = settings if isinstance(settings, dict) else {}
    from . import style
    look = settings.get(style.SPECTRAL_KEY)
    family = str(settings.get("font") or "").strip()
    return not family and not (look and look != "ace_controls")


def apply_installer(app, settings=None, system_font=None):
    """The saved look for the installer, with its own font choice on top. Returns (theme, switch offered,
    system font in use)."""
    from . import data, style
    settings = data.load_settings() if settings is None else settings
    offered = font_choice_offered(settings)
    wanted = bool(settings.get(INSTALLER_FONT_KEY)) if system_font is None else bool(system_font)
    family = system_font_family() if offered and wanted else None      # read before our own font goes on
    mode = prepare(settings, _system_dark(app))
    if family:
        style.set_font(family)
    # Once per process: replacing the style, or clearing the sheet, under a window that is already showing can
    # crash Qt on Debian 12 and 13 (see style.apply_app_sheet), and flipping the font switch comes back here.
    with style.restyling():
        if not app.property("aioInstallerStyle"):
            app.setStyle("Fusion")
            app.setProperty("aioInstallerStyle", True)
        app.setFont(font_for())
        style.apply_app_sheet(app, sheet_for(mode))
        app.setPalette(palette_for(mode, app.style().standardPalette()))
    return mode, offered, bool(family)


def save_installer_font(system_font):
    """Remember the installer's font choice beside the app's settings, leaving every other setting as it is."""
    from . import data
    settings = dict(data.load_settings() or {})
    settings[INSTALLER_FONT_KEY] = bool(system_font)
    data.save_settings(settings)


def _system_dark(app):
    try:
        return app.palette().base().color().lightness() < 128
    except Exception:
        return False


def apply_saved(app, settings=None):
    """Give a whole process the saved look: for a program whose only job is its window (the installer).
    Returns the theme, 'dark' or 'light'."""
    from . import data, style
    mode = prepare(data.load_settings() if settings is None else settings, _system_dark(app))
    with style.restyling():
        app.setStyle("Fusion")
        app.setFont(font_for())
        app.setStyleSheet(sheet_for(mode))
        app.setPalette(palette_for(mode, app.style().standardPalette()))
    return mode


def style_panel(panel, app, settings=None):
    """Give one top-level panel the saved look and leave the rest of the process alone: for the tray, whose
    menu and icon stay the desktop's own. Returns the theme, 'dark' or 'light'."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QStyleFactory, QWidget
    from . import data, style
    mode = prepare(data.load_settings() if settings is None else settings, _system_dark(app))
    fusion = QStyleFactory.create("Fusion")
    if fusion is not None:
        fusion.setParent(panel)                                        # lives and dies with the panel
        panel.setStyle(fusion)
        for child in panel.findChildren(QWidget):
            child.setStyle(fusion)
    colours = style.TOKENS[mode]
    panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    panel.setObjectName("opsPanel")
    panel.setFont(font_for())
    panel.setPalette(palette_for(mode, (fusion or app.style()).standardPalette()))
    panel.setStyleSheet(sheet_for(mode) + f"\n#opsPanel {{ background-color: {colours['card']}; "
                                          f"color: {colours['text']}; border: 2px solid {colours['accent']}; }}")
    return mode
