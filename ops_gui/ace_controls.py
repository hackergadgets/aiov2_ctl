"""Ace Controls depth keys and cassette transport controls."""

from collections import OrderedDict
from functools import lru_cache
from weakref import WeakKeyDictionary, WeakSet

from PyQt6 import sip
from PyQt6.QtCore import QEasingCurve, QEvent, QObject, QPointF, QRectF, QSize, Qt, QVariantAnimation
from PyQt6.QtGui import (QBrush, QColor, QFont, QFontDatabase, QFontMetrics, QFontMetricsF, QImage, QLinearGradient,
                         QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QRegion, QTransform)
from PyQt6.QtWidgets import (QAbstractButton, QAbstractSpinBox, QApplication, QCheckBox, QComboBox,
                             QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QToolButton,
                             QVBoxLayout)

from . import pixel, pixelicon, style


COMPACT_HEIGHT = 34
CIRCLE_SIZE = 32
CIRCLE_HEIGHT = 34
CIRCLE_SPACING = 4

# Help uses the same pixel icon treatment as the other toolbar keys.
QUESTION_GLYPH = (
    "..#####..",
    ".#######.",
    "###...###",
    "##.....##",
    ".......##",
    "......###",
    ".....###.",
    "....###..",
    "...###...",
    "...##....",
    "...##....",
    ".........",
    "...##....",
    "...##....",
)


# The sheet reserves space for the painted keys. The face itself is drawn in Qt.
STYLESHEET = """
QPushButton, QPushButton#row {
    background: transparent; border: none; border-image: none; padding: 0px 25px;
    min-height: 67px; font-family: sans-serif; font-weight: 600;
}
QPushButton#iconbtn {
    min-height: 0px; padding: 0px;
}
QPushButton#iconbtn[aceCircle="true"], QPushButton[aceCircle="true"][aceFixed="true"] {
    min-height: %dpx; padding: 0px;
}
QPushButton[aceCompact="true"], QPushButton#row[aceCompact="true"] {
    min-height: %dpx; padding: 0px 6px; border: none; border-image: none;
}
QPushButton[aceFixed="true"], QPushButton#row[aceFixed="true"] {
    min-height: 0px; padding: 0px 4px;
}
""" % (CIRCLE_HEIGHT, COMPACT_HEIGHT)


def mix(colour, other, amount):
    return QColor.fromRgbF(
        colour.redF() * amount + other.redF() * (1 - amount),
        colour.greenF() * amount + other.greenF() * (1 - amount),
        colour.blueF() * amount + other.blueF() * (1 - amount),
    )


# Corner points run from the top edge towards the left edge, in units of u.
CAP_CORNER = ((3, 0), (3, 1), (2, 1), (2, 2), (1, 2), (1, 4), (0, 4))
SOCKET_CORNER = CAP_CORNER
LIP_CORNER = ((5, 0), (5, 1), (3, 1), (3, 2), (2, 2), (2, 3),
              (1, 3), (1, 5), (0, 5))


@lru_cache(maxsize=9)
def corner_pixels(u, corner):
    return tuple((x * u, y * u) for x, y in corner)


# Geometry and derived paths, per exact rect and parameters. QPainterPath is implicitly shared,
# so handing out QPainterPath(cached) is cheap and a caller's edit detaches its own copy.
PATH_CACHE_SIZE = 512
_path_cache = OrderedDict()
_colour_cache = OrderedDict()
_fit_cache = OrderedDict()


def _rect_key(rect):
    return rect.x(), rect.y(), rect.width(), rect.height()


def _cached_path(key, build):
    return QPainterPath(_lru(_path_cache, key, build, PATH_CACHE_SIZE))


def shape(rect, u, shoulder=None, corner=CAP_CORNER):
    """Build an orthogonal staircase, with square joins between cassette keys."""
    # QRect and QRectF disagree on right()/bottom(), so the type is part of the key.
    return _cached_path(("shape", type(rect).__name__, _rect_key(rect), u, shoulder, corner),
                        lambda: _shape(rect, u, shoulder, corner))


def _shape(rect, u, shoulder, corner):
    points = corner_pixels(u, corner)
    # Narrow or fixed-height keys retain the staircase within their available area.
    sx = min(1, rect.width() / (2 * points[0][0]))
    sy = min(1, rect.height() / (2 * points[-1][1]))
    points = tuple((int(x * sx), int(y * sy)) for x, y in points)
    left = points if shoulder in (None, "first") else ((0, 0),)
    right = points if shoulder in (None, "last") else ((0, 0),)
    x, y, end, bottom = rect.left(), rect.top(), rect.right(), rect.bottom()
    polygon = (
        [QPointF(x + dx, y + dy) for dx, dy in reversed(left)]
        + [QPointF(end - dx, y + dy) for dx, dy in right]
        + [QPointF(end - dx, bottom - dy) for dx, dy in reversed(right)]
        + [QPointF(x + dx, bottom - dy) for dx, dy in left]
    )
    path = QPainterPath()
    path.addPolygon(QPolygonF(polygon))
    path.closeSubpath()
    return path


def depth_metrics(height):
    if height < 30:
        # Status bar keys have an explicit 20px height.
        return 1, 2, 3, 3
    if height <= COMPACT_HEIGHT:
        return 1, 4, 7, 2
    if height < 52:
        return 2, 8, min(19, height - 16), 3
    return 3, 12, 24, 4


# The keyway is neutral, independently of the selected cap accent.
KEYWAY_PALETTE = {
    "light": ("#090909", "#080808"),
    "dark": ("#282828", "#313131"),
}


def keyway_widths(frame):
    if frame.height() <= COMPACT_HEIGHT:
        rim, border = 1, 2
    elif frame.height() < 52:
        rim, border = 2, 4
    else:
        rim, border = 3, 5
    # Very narrow icon keys still need room for their cap.
    scale = min(1, max(0, (frame.width() - 1) / (2 * (rim + border))))
    return rim * scale, border * scale


def depth_rects(frame, u, depth, travel, shoulder=None):
    """Return the resting cap, stationary aperture and moving bevel."""
    rim, border = keyway_widths(frame)
    inset = rim + border
    overhang = depth
    socket = frame.adjusted(inset, overhang, -inset, -u)
    # The crown starts above the aperture and the resting face ends above its floor.
    cap = socket.adjusted(0, -overhang, 0, -depth)
    lip = cap.adjusted(0, 0, 0, depth)
    return cap, socket, lip


def round_key(rect, text=None, icon=None, object_name="", shoulder=None):
    return shoulder is None and (object_name == "iconbtn" or (
        (text == "?" or (not text and icon is not None and not icon.isNull()))
        and min(rect.width(), rect.height()) >= 0.8 * max(rect.width(), rect.height())))


def circle_frame(rect):
    width = max(0, min(CIRCLE_SIZE, rect.width(), rect.height() - 2))
    height = min(rect.height(), width + 2)
    return QRectF(rect.center().x() - width / 2, rect.center().y() - height / 2,
                  width, height)


def circle_keyway_widths(frame):
    rim = min(1, max(0, (frame.width() - 1) / 2))
    return rim, 0


def circle_metrics(frame):
    # Three pixels of depth fit above the floor, with a narrow lateral rim.
    u = 1
    depth = min(3, sum(circle_keyway_widths(frame)) + frame.height() - frame.width())
    return u, depth, depth + u, 1


def circle_shape(rect, variant):
    return _cached_path(("circle", type(rect).__name__, _rect_key(rect), variant == "pixel"),
                        lambda: _circle_shape(rect, variant))


def _circle_shape(rect, variant):
    path = QPainterPath()
    if variant != "pixel":
        path.addEllipse(rect)
    else:
        # The stepped ARC circle uses twenty horizontal bands.
        widths = (0.30, 0.50, 0.70, 0.80, 0.80, 0.90, 0.90, 1, 1, 1)
        path.setFillRule(Qt.FillRule.WindingFill)
        for i, width in enumerate(widths + widths[::-1]):
            top = round(rect.top() + rect.height() * i / 20)
            bottom = round(rect.top() + rect.height() * (i + 1) / 20)
            left = round(rect.center().x() - rect.width() * width / 2)
            right = round(rect.center().x() + rect.width() * width / 2)
            path.addRect(QRectF(left, top, right - left, bottom - top))
    return path


def circle_rects(frame, depth):
    inset = sum(circle_keyway_widths(frame))
    diameter = frame.width() - 2 * inset
    recess = QRectF(frame.left() + inset, frame.bottom() - inset - diameter,
                    diameter, diameter)
    return recess.translated(0, -depth), recess, QRectF(recess)


def circle_glyph_size(cap):
    return max(8, min(24, int(cap.width() * 0.55 + 0.5)))


def cap_colour():
    tokens = style.TOKENS[style.theme()]
    shade = min((QColor(tokens[name]) for name in ("bg", "text", "tab_off")),
                key=lambda colour: colour.lightness())
    return mix(QColor(tokens["accent"]), shade, 0.78)


# What a key does, said in colour: forward keys keep the accent, keys that go back or only choose are quiet,
# a finished key is green and a key that removes things is the second accent.
TONES = ("go", "back", "plain", "done", "caution")
TONE_PROPERTY = "aceTone"
DONE_GREEN = "#2fa866"


def tone_colour(tone):
    """The cap colour for a tone, or None for the ordinary accent cap."""
    if tone not in TONES or tone == "go":
        return None
    tokens = style.TOKENS[style.theme()]
    shade = min((QColor(tokens[name]) for name in ("bg", "text", "tab_off")),
                key=lambda colour: colour.lightness())
    base = {"back": tokens["muted"], "plain": tokens["muted"], "done": DONE_GREEN,
            "caution": tokens["accent2"]}[tone]
    return mix(QColor(base), shade, 0.62 if tone in ("back", "plain") else 0.78)


def _colour_key(colour):
    c = colour.rgba64()
    return colour.spec(), c.red(), c.green(), c.blue(), c.alpha()


def pixel_colours():
    # Keyed on the token values the colours derive from, so a theme or accent change misses.
    # The shared QColors are read-only by convention: callers copy before changing one.
    mode = style.theme()
    tokens = style.TOKENS[mode]
    key = ("pixel", mode, tokens["bg"], tokens["text"], tokens["tab_off"], tokens["accent"])

    def build():
        accent = cap_colour()
        black, white = QColor("black"), QColor("white")
        hi = mix(accent, white, 0.55)
        lo = mix(accent, black, 0.74)
        return accent, hi, lo, mix(accent, black, 0.53), QColor(KEYWAY_PALETTE[mode][0])
    return tuple(QColor(c) for c in _lru(_colour_cache, key, build, 64))


def _cap_tones(accent):
    mode = style.theme()

    def build():
        return (mix(accent, QColor("white"), 0.55), mix(accent, QColor("black"), 0.74),
                mix(accent, QColor("black"), 0.53), QColor(KEYWAY_PALETTE[mode][0]))
    return _lru(_colour_cache, ("cap", mode, _colour_key(accent)), build, 64)


def dither_brush(u=3):
    return _dither_brush(cap_colour().name(), u)


@lru_cache(maxsize=32)
def _dither_brush(face, u):
    accent = QColor(face)
    hi = mix(accent, QColor("white"), 0.55)
    dark = mix(accent, QColor("black"), 0.68)
    light = mix(accent, QColor("black"), 0.85)
    catch = mix(light, hi, 0.67)
    image = QImage(2 * u, 2 * u, QImage.Format.Format_RGB32)
    painter = QPainter(image)
    for x, y, colour in ((0, 0, dark), (u, 0, catch),
                         (0, u, light), (u, u, dark)):
        painter.fillRect(x, y, u, u, colour)
    painter.end()
    return QBrush(image)


@lru_cache(maxsize=32)
def bevel_dither(lip, line, u):
    image = QImage(2 * u, 2 * u, QImage.Format.Format_RGB32)
    image.fill(QColor(lip))
    painter = QPainter(image)
    painter.fillRect(u, 0, u, u, QColor(line))
    painter.fillRect(0, u, u, u, QColor(line))
    painter.end()
    return QBrush(image)


def rim_bands(height, u, rim, pressed):
    """Hard lighting boundaries in local rim coordinates."""
    if pressed:
        trim = 4 if u == 2 else max(0, 3 * u - 3)
        extent = height + trim
        boundaries = [max(0, extent * point - trim)
                      for point in (0.23, 0.48, 0.73, 0.91)] + [height]
        alphas = (0.15, 0.21, 0.28, 0.35, 0.58)
        light_colours = ("#585858", "#646464", "#717171", "#9e9e9e", "#9e9e9e")
        light_alphas = (1, 1, 1, 0.35, 0.58)
    else:
        boundaries = [min(5 * u, height), max(0, height - 4 * u),
                      height - rim, height]
        alphas = (0.59, 0.44, 0.32, 0.23)
        light_colours = ("#bcbcbc", "#b0b0b0", "#a5a5a5", "#9b9b9b")
        light_alphas = (1, 1, 1, 1)
    start = 0
    colours = light_colours if style.theme() == "light" else ("white",) * len(alphas)
    if style.theme() == "light":
        alphas = light_alphas
    for end, alpha, pigment in zip(boundaries, alphas, colours):
        end = max(start, end)
        colour = QColor(pigment)
        colour.setAlphaF(alpha)
        yield start, end, colour
        start = end


def active_variant():
    return {None: "pixel", "orbiter": "vector", "cyber": "soft",
            "terminal": "wireframe"}[style.SPECTRAL]


def rounded_shape(rect, radius, shoulder):
    return _cached_path(("rounded", type(rect).__name__, _rect_key(rect), radius, shoulder),
                        lambda: _rounded_shape(rect, radius, shoulder))


def _rounded_shape(rect, radius, shoulder):
    radius = min(radius, rect.width() / 2, rect.height() / 2)
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    # Interior cassette joins remain square.
    for side in ("first", "last"):
        if shoulder not in (None, side):
            x = rect.left() if side == "first" else rect.right() - radius
            join = QPainterPath()
            join.addRect(QRectF(x, rect.top(), radius, rect.height()))
            path = path.united(join)
    return path


def clear_caches():
    _path_cache.clear()
    _colour_cache.clear()
    _fit_cache.clear()
    _face_cache.clear()
    _face_bytes[0] = 0


def _lru(cache, key, build, size):
    """Bounded least-recently-used memo: the value for key, built once."""
    try:
        value = cache.pop(key)
    except KeyError:
        value = build()
        if len(cache) >= size:
            cache.popitem(last=False)
    cache[key] = value
    return value


def _families_key():
    # Installed families decide the bitmap label face. Keep the tuple of the last list seen and only
    # rebuild it when the list itself changes (a font registered later, or a test's stand-in list).
    families = QFontDatabase.families()
    if families != _families_memo[0]:
        _families_memo[:] = [families, tuple(families)]
    return _families_memo[1]


_families_memo = [None, ()]


# Whole pixel-key faces, painted once per look, state and travel step and then blitted. A blit can
# differ from painting in place by 1 per colour channel (translucent layers round once more), never more.
FACE_CACHE = True
FACE_CACHE_BYTES = 24 * 1024 * 1024
_face_cache = OrderedDict()
_face_bytes = [0]
_QPAINTER = QPainter


def _face_target(painter, rect):
    """The device pixel ratio when the face can be blitted here, else None (paint in place)."""
    # A QPainter subclass may watch or change the individual strokes: give it the strokes.
    if type(painter) is not _QPAINTER or (painter.opacity() != 1
            or painter.compositionMode() != QPainter.CompositionMode.CompositionMode_SourceOver):
        return None
    transform = painter.worldTransform()
    if transform.type().value > transform.TransformationType.TxTranslate.value:
        return None
    device = painter.device()
    if device is None or rect.width() <= 0 or rect.height() <= 0:
        return None
    # Qt on ARM rounds straight-alpha pixels twice when converting a cached
    # premultiplied face. Paint directly to preserve translucent edge colours.
    if isinstance(device, QImage) and device.format() == QImage.Format.Format_ARGB32:
        return None
    dpr = device.devicePixelRatioF()
    x, y = (rect.left() + transform.dx()) * dpr, (rect.top() + transform.dy()) * dpr
    return dpr if x == int(x) and y == int(y) else None


def _face_key(painter, rect, dpr, variant, args):
    # The rasteriser rounds gradients and half-pixel glyph positions in painter coordinates, so the
    # face is painted at the caller's own coordinates and the key carries them.
    mode = style.theme()
    font = args["font"] if args["font"] is not None else painter.font()
    icon = args["icon"]
    icon_size = args["icon_size"]
    transform = painter.worldTransform()
    return (rect.left(), rect.top(), transform.dx(), transform.dy(),
            rect.width(), rect.height(), dpr, int(painter.renderHints().value), variant, mode,
            tuple(sorted(style.TOKENS[mode].items())), style.HIGH_CONTRAST, style.SPECTRAL,
            style.FONT_OVERRIDE, tuple(style.families()), _families_key(), KEYWAY_PALETTE[mode],
            args["pressed"], args["text"], _font_key(font), args["enabled"], args["shift"],
            args["shoulder"], args["focused"], args["small_label"],
            None if icon is None else (icon.isNull(), icon.cacheKey()),
            None if icon_size is None else (icon_size.width(), icon_size.height()),
            bool(args["menu"]), args["circle"], args["tone"])


def _face_image(painter, rect, dpr, key, args):
    try:
        image = _face_cache.pop(key)
    except KeyError:
        image = QImage(QSize(int(-(-rect.width() * dpr // 1)), int(-(-rect.height() * dpr // 1))),
                       QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(dpr)
        image.fill(0)
        face = QPainter(image)
        face.setRenderHints(painter.renderHints())
        face.setFont(painter.font())
        transform = painter.worldTransform()
        origin = transform.map(rect.topLeft())
        face.setWorldTransform(transform * QTransform.fromTranslate(-origin.x(), -origin.y()))
        _paint_depth_face(face, rect, **args)
        face.end()
        size = image.sizeInBytes()
        if size > FACE_CACHE_BYTES // 8:
            return image
        _face_bytes[0] += size
        while _face_bytes[0] > FACE_CACHE_BYTES and _face_cache:
            _face_bytes[0] -= _face_cache.popitem(last=False)[1].sizeInBytes()
    _face_cache[key] = image
    return image


def paint_depth_face(painter, rect, *, variant=None, pressed=False, text=None,
                     font=None, enabled=True, shift=None, shoulder=None,
                     focused=False, icon=None, icon_size=None, menu=False, circle=None, tone=None, small_label=False):
    """Draw a depth key in an existing painter, with optional animated travel in pixels.

    With FACE_CACHE on, the whole face is painted once into a premultiplied image per everything that
    affects it (size, state, travel step, label, icon, font, theme tokens, look, contrast, variant and
    device pixel ratio) and blitted, as long as the painter allows a plain blit at a whole pixel."""
    args = dict(variant=variant or active_variant(), pressed=pressed, text=text, font=font,
                enabled=enabled, shift=shift, shoulder=shoulder, focused=focused, icon=icon,
                icon_size=icon_size, menu=menu, circle=circle, tone=tone if tone in TONES else None,
                small_label=small_label)
    rect = QRectF(rect)
    # Only the crisp pixel keys: the smooth looks stack several antialiased, translucent layers per
    # edge pixel, and compositing those once rather than one by one moves a channel by up to 4.
    dpr = _face_target(painter, rect) if FACE_CACHE and args["variant"] == "pixel" else None
    if dpr is None:
        _paint_depth_face(painter, rect, **args)
        return
    key = _face_key(painter, rect, dpr, args["variant"], args)
    painter.drawImage(rect.topLeft(), _face_image(painter, rect, dpr, key, args))


def _paint_depth_face(painter, rect, *, variant, pressed, text, font, enabled, shift, shoulder,
                      focused, icon, icon_size, menu, circle, tone=None, small_label=False):
    accent, _, _, _, socket = pixel_colours()
    accent = tone_colour(tone) or accent
    frame = QRectF(rect)
    if circle is None:
        circle = round_key(frame, text, icon, shoulder=shoulder)
    if circle:
        frame = circle_frame(frame)
        u, depth, travel, _ = circle_metrics(frame)
    else:
        u, depth, travel, _ = depth_metrics(frame.height())
    if shift is None:
        shift = travel if pressed and enabled else 0
    painter.save()
    painter.setClipRect(frame, Qt.ClipOperation.IntersectClip)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, variant != "pixel")
    if circle:
        painter.setClipPath(circle_shape(frame, variant), Qt.ClipOperation.IntersectClip)
        cap, recess, slab = circle_rects(frame, depth)
    else:
        cap, recess, slab = depth_rects(frame, u, depth, travel, shoulder)
    _paint_keyway(painter, frame, recess, variant=variant, u=u, travel=travel,
                  shift=shift, shoulder=shoulder, socket=socket, circle=circle)
    _paint_cap(painter, cap, recess, slab, variant=variant, u=u, depth=depth,
               shift=shift, held=pressed and enabled, accent=accent, text=text, font=font,
               enabled=enabled, shoulder=shoulder, focused=focused, icon=icon,
               icon_size=icon_size, menu=menu, circle=circle,
               fit_label=small_label or 30 <= frame.height() <= COMPACT_HEIGHT)
    painter.restore()


def _paint_keyway(painter, frame, recess, *, variant, u, travel, shift,
                  shoulder, socket, circle=False):
    """Paint one stationary rim and recess around the aperture."""
    rim_width, _ = circle_keyway_widths(frame) if circle else keyway_widths(frame)
    rim_frame = frame if circle else frame.adjusted(0, u, 0, 0)
    inner = rim_frame.adjusted(rim_width, rim_width, -rim_width, -rim_width)

    def contour(rect, corner=SOCKET_CORNER):
        if circle:
            return circle_shape(rect, variant)
        if variant == "pixel":
            return shape(rect, u, shoulder, corner)
        return rounded_shape(rect, 4 * u, shoulder)

    def build():
        recess_path = contour(recess)
        return (contour(rim_frame).subtracted(contour(inner)), recess_path,
                contour(inner) if circle else contour(inner).subtracted(recess_path),
                recess_path.translated(0, 1).subtracted(recess_path))

    paths = _lru(_path_cache, ("keyway", _rect_key(frame), _rect_key(recess), variant, u,
                               shoulder, bool(circle)), build, PATH_CACHE_SIZE)
    rim_path, recess_path, frame_path, floor_edge = (QPainterPath(path) for path in paths)
    painter.save()
    painter.setClipPath(rim_path, Qt.ClipOperation.IntersectClip)
    mode = style.theme()
    bands, frame_colour = _lru(_colour_cache, ("keyway", mode, rim_frame.height(), u, rim_width),
                               lambda: (tuple(rim_bands(rim_frame.height(), u, rim_width, False)),
                                        QColor(KEYWAY_PALETTE[mode][1])), 64)
    for top, bottom, colour in bands:
        painter.fillRect(QRectF(frame.left(), rim_frame.top() + top,
                                frame.width(), bottom - top), colour)
    painter.restore()
    painter.fillPath(frame_path, frame_colour)
    painter.fillPath(recess_path, socket)
    if shift > 0:
        # The pressed keyway front follows the aperture's lower contour.
        front = QColor("#9e9e9e" if style.theme() == "light" else "white")
        front.setAlphaF(min(1, shift / travel))
        painter.fillPath(floor_edge, front)


def paint_cassette(painter, rect, items, *, variant=None, font=None, focused=None):
    """Paint one shared keyway for ordered (label, pressed, enabled, shift) items.

    Shift is the travel in pixels, or None for the resting/fully held position.
    The equal-width key divisions match the Home hit areas.
    """
    items = list(items)
    if not items:
        return
    variant = variant or active_variant()
    frame = QRectF(rect)
    u, depth, travel, _ = depth_metrics(frame.height())
    cap, recess, slab = depth_rects(frame, u, depth, travel)
    accent, _, _, _, socket = pixel_colours()
    items = [(label, pressed, enabled,
              (travel if pressed and enabled else 0) if shift is None else shift)
             for label, pressed, enabled, shift in items]

    painter.save()
    painter.setClipRect(frame, Qt.ClipOperation.IntersectClip)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, variant != "pixel")
    _paint_keyway(painter, frame, recess, variant=variant, u=u, travel=travel,
                  shift=max(shift for _, _, _, shift in items),
                  shoulder=None, socket=socket)

    # Centre the narrow seat gaps on the same divisions as the hit areas.
    n = len(items)
    for i, (label, pressed, enabled, shift) in enumerate(items):
        left = cap.left() if i == 0 else frame.left() + int(frame.width() * i / n) + u / 2
        right = cap.right() if i == n - 1 else frame.left() + int(frame.width() * (i + 1) / n) - u / 2
        if right <= left:
            continue
        shoulder = None if n == 1 else "first" if i == 0 else "last" if i == n - 1 else "middle"
        position = i / max(1, n - 1)
        tint = QColor("black" if position <= 0.5 else "white")
        pigment = mix(accent, tint, 1 - 0.32 * abs(position - 0.5))
        layers = [QRectF(left, r.top(), right - left, r.height()) for r in (cap, recess, slab)]
        _paint_cap(painter, *layers, variant=variant, u=u, depth=depth, shift=shift,
                   held=pressed and enabled, accent=pigment, text=label, font=font,
                   enabled=enabled, shoulder=shoulder, fit_label=True, focused=i == focused)
    painter.restore()


def _paint_cap(painter, cap, recess, slab, *, variant, u, depth, shift, held,
               accent, text, font, enabled, shoulder, focused=False, icon=None,
               icon_size=None, menu=False, fit_label=False, circle=False):
    """Paint the moving layers inside a stationary keyway."""
    tokens = style.TOKENS[style.theme()]
    hi, lo, lip, socket = _cap_tones(accent)

    def contour(rect, corner=SOCKET_CORNER):
        if circle:
            return circle_shape(rect, variant)
        if variant == "pixel":
            return shape(rect, u, shoulder, corner)
        return rounded_shape(rect, 4 * u, shoulder)

    painter.save()
    if not enabled:
        painter.setOpacity(0.48)

    label = cap.adjusted(2, 0, -2, 0)
    if circle:
        # Centre the glyph on the moving crown.
        label = QRectF(cap)
    glyph_size = circle_glyph_size(cap) if circle else None
    label.translate(0, shift)
    cap.translate(0, shift)
    slab.translate(0, shift)
    # The floor and side clearance stay fixed while both moving layers sink. One block
    # (a dither cell, u) of the dark recess stays visible below the cap in every state,
    # on the pixel keys and, to match, on the smooth variants too.
    bevel_opacity = max(0, min(1, (depth + u - shift) / u))
    paths = _lru(_path_cache, ("cap", _rect_key(cap), _rect_key(recess), _rect_key(slab), variant,
                               u, shoulder, bool(circle)),
                 lambda: _cap_paths(cap, recess, slab, contour, variant, u, shoulder, circle),
                 PATH_CACHE_SIZE)
    floor_mask, face, slab_path = (QPainterPath(path) for path in paths)
    painter.setClipPath(floor_mask, Qt.ClipOperation.IntersectClip)
    _paint_cap_layers(painter, cap, slab, face, slab_path, variant=variant, u=u, held=held,
                      accent=accent, hi=hi, lo=lo, lip=lip, socket=socket, tokens=tokens,
                      bevel_opacity=bevel_opacity, shoulder=shoulder, focused=focused,
                      text=text, font=font, label=label, glyph_size=glyph_size, icon=icon,
                      icon_size=icon_size, enabled=enabled, menu=menu, fit_label=fit_label,
                      circle=circle)
    painter.restore()


def _cap_paths(cap, recess, slab, contour, variant, u, shoulder, circle):
    floor = recess.bottom() - u
    floor_mask = QPainterPath()
    floor_mask.setFillRule(Qt.FillRule.WindingFill)
    if circle:
        # The round floor stays fixed. The upper half is open for the proud cap.
        floor_mask = contour(recess.translated(0, -u))
        upper = QPainterPath()
        upper.addRect(QRectF(recess.left(), min(cap.top(), recess.top() - u),
                             recess.width(), recess.center().y() - min(cap.top(), recess.top() - u)))
        floor_mask = floor_mask.united(upper)
    elif variant == "pixel":
        # The floor mask has four fixed steps; the original cap still moves.
        for inset, rise in ((0, 4 * u), (u, 2 * u), (2 * u, u), (4 * u, 0)):
            left = inset if shoulder in (None, "first") else 0
            right = inset if shoulder in (None, "last") else 0
            height = floor - rise - cap.top()
            if height > 0 and cap.width() > left + right:
                floor_mask.addRect(QRectF(cap.left() + left, cap.top(),
                                          cap.width() - left - right, height))
    elif floor > cap.top():
        floor_mask.addRect(QRectF(cap.left(), cap.top(), cap.width(),
                                  floor - cap.top()))
    return floor_mask, contour(cap, CAP_CORNER).intersected(floor_mask), contour(slab, LIP_CORNER)


def _paint_cap_layers(painter, cap, slab, face, slab_path, *, variant, u, held, accent, hi, lo,
                      lip, socket, tokens, bevel_opacity, shoulder, focused, text, font, label,
                      glyph_size, icon, icon_size, enabled, menu, fit_label, circle):
    if bevel_opacity:
        painter.save()
        painter.setOpacity(painter.opacity() * bevel_opacity)
        if variant == "pixel":
            painter.setBrushOrigin(slab.bottomLeft())
            painter.fillPath(slab_path, bevel_dither(lip.name(), tokens["border"], u))
            shadow = QLinearGradient(cap.topLeft(), slab.bottomLeft())
            shadow.setColorAt(0, QColor(0, 0, 0, 0))
            shadow.setColorAt(1, QColor(0, 0, 0, 90))
            painter.fillPath(slab_path, shadow)
        elif variant == "wireframe":
            wire_face = mix(QColor(tokens["bg"]), accent, 0.90)
            painter.fillPath(slab_path, mix(wire_face, QColor("black"), 0.70))
            painter.setPen(QPen(mix(QColor(tokens["text"]), accent, 0.56), 1))
            painter.drawPath(slab_path)
        else:
            bevel = QLinearGradient(slab.topLeft(), slab.bottomLeft())
            bevel.setColorAt(0, lip)
            bevel.setColorAt(1, socket)
            painter.fillPath(slab_path, bevel)
        painter.restore()

    # Choose ink against the colour beneath the centred label, including the
    # darker cap tone, cassette tint and any pressed-face shading.
    ink_face = accent
    if variant == "pixel":
        painter.fillPath(face, accent)
        painter.save()
        painter.setClipPath(face, Qt.ClipOperation.IntersectClip)
        if held:
            painter.setBrushOrigin(cap.topLeft())
            painter.fillRect(QRectF(cap.left(), cap.top(), cap.width(), 2 * u),
                             _dither_brush(accent.name(), u))
            catch = QColor(hi)
            catch.setAlphaF(0.19)
            for offset, y, width, height in ((3 * u + 1, u - 1, 1, 3),
                                              (2 * u + 1, u + 1, u + 1, 1)):
                corners = []
                if shoulder in (None, "first"):
                    corners.append(cap.left() + offset)
                if shoulder in (None, "last"):
                    corners.append(cap.right() - offset - width)
                for x in corners:
                    painter.fillRect(QRectF(x, cap.top() + y, width, height), catch)
            shadow = QLinearGradient(cap.topLeft(), cap.bottomLeft())
            shadow.setColorAt(0, QColor(0, 0, 0, 0))
            shadow_colour = QColor(0, 0, 0, 90)
            shadow.setColorAt(1, shadow_colour)
            painter.fillPath(face, shadow)
            ink_face = mix(accent, shadow_colour, 1 - shadow_colour.alphaF() / 2)
        else:
            painter.fillRect(QRectF(cap.left(), cap.top(), cap.width(), 1), hi)
            painter.fillRect(QRectF(cap.left(), cap.bottom() - 2, cap.width(), 2), lo)
        painter.restore()
    elif variant == "wireframe":
        wire_face = mix(QColor(tokens["bg"]), accent, 0.90)
        edge = mix(QColor(tokens["text"]), accent, 0.56)
        ink_face = mix(wire_face, socket, 0.75) if held else wire_face
        painter.fillPath(face, ink_face)
        painter.setPen(QPen(edge, 1))
        painter.drawPath(face)
    else:
        gradient = QLinearGradient(cap.topLeft(), cap.bottomLeft())
        band = min(0.45, 2 * u / max(1, cap.height()))
        if variant == "soft":
            gradient.setColorAt(0, mix(accent, hi, 0.5) if not held else lo)
            gradient.setColorAt(0.5, accent)
            gradient.setColorAt(1, lo)
        else:
            gradient.setColorAt(0, mix(accent, QColor("black"), 0.55) if held else hi)
            gradient.setColorAt(band, accent)
            gradient.setColorAt(1 - band, accent)
            gradient.setColorAt(1, accent if held else lo)
        painter.fillPath(face, gradient)
    painter.setClipPath(face, Qt.ClipOperation.IntersectClip)
    label_ink = QColor(style.readable_text(ink_face.name()))
    if focused:
        painter.setPen(QPen(QColor(tokens["accent2"]), 1))
        painter.drawPath(face)

    text = text or ""
    font, metrics, metrics_f, font_key = _label_font(font if font is not None else painter.font(), text,
                                           label.width(), label.height(), glyph_size, circle,
                                           fit_label)
    if circle and text == "?" and (icon is None or icon.isNull()):
        icon = pixelicon.bitmap_icon(QUESTION_GLYPH, label_ink, 2)
        text = ""
    painter.setFont(font)
    if icon is not None and not icon.isNull():
        size = (QSize(glyph_size, glyph_size) if circle else
                (icon_size if icon_size is not None else QSize(16, 16)).boundedTo(label.size().toSize()))
        text_width = min(metrics.horizontalAdvance(text), max(0, int(label.width()) - size.width() - 4))
        pixmap = _tinted_icon(icon, size, enabled, circle, glyph_size, label_ink)
        size = pixmap.deviceIndependentSize()
        x = label.center().x() - (size.width() + (text_width + 4 if text else 0)) / 2
        y = label.center().y() - size.height() / 2
        if circle:
            painter.drawPixmap(QPointF(x, y), pixmap)
        else:
            painter.drawPixmap(int(x), int(y), pixmap)
        label.setLeft(x + size.width() + 4)
    if text:
        flags = int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextShowMnemonic)
        text = _elided(metrics, font_key, text, label.width())
        for dy, colour in (((0, label_ink),) if variant == "wireframe" else
                           ((-1, lip), (1, hi), (0, label_ink))):
            painter.setPen(colour)
            if circle:
                bounds = _tight_bounds(metrics_f, font_key, text)
                baseline = label.center() - bounds.center()
                painter.drawText(baseline + QPointF(0, dy), text)
            else:
                painter.drawText(label.translated(0, dy), flags, text)
    if menu:
        painter.setPen(label_ink)
        x, y = int(cap.right() - 8), int(cap.center().y())
        painter.drawLine(x - 3, y - 2, x, y + 1)
        painter.drawLine(x, y + 1, x + 3, y - 2)


def _tinted_icon(icon, size, enabled, circle, glyph_size, label_ink):
    """The icon in the label ink, per icon, size, mode and ink. A copy, so the cache stays intact."""
    def build():
        pixmap = icon.pixmap(QSize(32, 32) if circle else size,
                             icon.Mode.Normal if enabled else icon.Mode.Disabled)
        if circle:
            # The source bitmaps have different transparent margins. Size the ink itself.
            mask = pixmap.mask()
            if not mask.isNull():
                bounds = QRegion(mask).boundingRect()
                if not bounds.isEmpty():
                    pixmap = pixmap.copy(bounds)
            pixmap = pixmap.scaled(QSize(glyph_size, glyph_size) * pixmap.devicePixelRatio(),
                                   Qt.AspectRatioMode.KeepAspectRatio)
        # Preserve the icon's alpha mask and use the same ink as the cap label.
        pixmap = QPixmap(pixmap)
        tint = QPainter(pixmap)
        tint.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        tint.fillRect(pixmap.rect(), label_ink)
        tint.end()
        return pixmap
    app = QApplication.instance()
    key = ("icon", icon.cacheKey(), size.width(), size.height(), bool(enabled), bool(circle),
           glyph_size, _colour_key(label_ink), app.devicePixelRatio() if app is not None else 1)
    return QPixmap(_lru(_fit_cache, key, build, 256))


def _font_key(font):
    return (font.key(), font.toString(), tuple(font.families()), font.hintingPreference(),
            font.styleStrategy(), font.kerning(), font.pixelSize(), font.pointSizeF())


def _label_font(font, text, label_width, label_height, glyph_size, circle, fit_label):
    """The label font and its metrics, fitted to the cap, per font, label, size and look."""
    key = ("font", _font_key(font), text, label_width, label_height, glyph_size, bool(circle),
           bool(fit_label), style.FONT_OVERRIDE, style.SPECTRAL, tuple(style.families()),
           _families_key())
    font, metrics, metrics_f = _lru(_fit_cache, key, lambda: _fit_label_font(
        font, text, label_width, label_height, glyph_size, circle, fit_label), 256)
    return QFont(font), metrics, metrics_f, key


def _fit_label_font(font, text, label_width, label_height, glyph_size, circle, fit_label):
    font = QFont(font)
    # Cassette labels start at the caller's compact size, then shrink to fit.
    preferred_size = font.pixelSize() if font.pixelSize() > 0 else 16
    bitmap = not (style.FONT_OVERRIDE or style.SPECTRAL)
    if not bitmap:
        font.setFamilies(style.families())
        font.setStyleStrategy(QFont.StyleStrategy.PreferDefault)
        font.setWeight(QFont.Weight.DemiBold)
    else:
        # Use the largest crisp bitmap size with room for the engraved edges.
        size = glyph_size if circle else pixel.nearest_size(int(label_height * 0.9))
        available = QFontDatabase.families()
        family = pixel.font_family(size, available)
        if family:
            font.setFamily(family)
        font.setPixelSize(size)
        font.setStyleStrategy(QFont.StyleStrategy.NoAntialias)
        font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        font.setWeight(QFont.Weight.Bold)
    if circle:
        font.setPixelSize(glyph_size)
    elif text:
        # Keep native bitmap sizes where possible, then try a smaller legible
        # size before abbreviating the label.
        initial_size = preferred_size if fit_label or font.pixelSize() <= 0 else font.pixelSize()
        limit = max(1, min(initial_size, int(label_height)))
        sizes = list(range(limit, min(limit, 10) - 1, -1))
        if bitmap:
            native = sorted((size for size in pixel.SPLEEN if size <= limit), reverse=True)
            sizes = native + [size for size in sizes if size < min(pixel.SPLEEN)]
        for size in sizes:
            if bitmap:
                # Fixed-strike fonts cannot reliably render below their smallest strike.
                family = (pixel.font_family(size, available) if size >= min(pixel.SPLEEN)
                          else "monospace")
                if family:
                    font.setFamily(family)
            font.setPixelSize(size)
            metrics = QFontMetrics(font)
            if (max(metrics.horizontalAdvance(text), metrics.boundingRect(text).width()) <= label_width
                    and metrics.height() <= label_height):
                break
    return font, QFontMetrics(font), QFontMetricsF(font)


def _elided(metrics, font_key, text, width):
    def build():
        if metrics.horizontalAdvance(text) > width:
            return metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(0, int(width)))
        return text
    return _lru(_fit_cache, ("elide", font_key, text, width), build, 256)


def _tight_bounds(metrics_f, font_key, text):
    return QRectF(_lru(_fit_cache, ("tight", font_key, text),
                       lambda: metrics_f.tightBoundingRect(text), 256))


class DepthButton(QPushButton):
    """A native push button with the Ace Controls painted face."""

    def __init__(self, *args, variant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.variant = variant

    def paintEvent(self, event):
        if style.DEPTH_CONTROLS:
            self.paint_depth(self, self.variant)
        else:
            super().paintEvent(event)

    @staticmethod
    def depth_shift(button, travel, hover, update=None):
        """Animate the key travel, repainting its shared shell when supplied."""
        pressed = button.isDown() or button.isChecked()
        target = 1.0 if pressed else (hover / travel if button.underMouse() else 0.0)
        if not button.isEnabled():
            target = 0.0
        motion = getattr(button, "_ace_motion", None)
        if motion is None:
            motion = QVariantAnimation(button)
            motion.setStartValue(0.0)
            motion.setEndValue(0.0)
            motion.setDuration(120)
            motion.setEasingCurve(QEasingCurve.Type.OutCubic)
            motion.valueChanged.connect(update or button.update)
            button._ace_motion = motion
        if motion.endValue() != target:
            current = motion.currentValue()
            motion.stop()
            motion.setStartValue(current)
            motion.setEndValue(target)
            motion.start()
        return round(float(motion.currentValue() or 0) * travel)

    @staticmethod
    def paint_depth(button, variant=None):
        shoulder = getattr(button, "_ace_shoulder", None)
        circle = round_key(button.rect(), button.text(), button.icon(),
                           button.objectName(), shoulder)
        if circle:
            _, _, travel, hover = circle_metrics(circle_frame(QRectF(button.rect())))
        else:
            _, _, travel, hover = depth_metrics(button.height())
        pressed = button.isDown() or button.isChecked()
        shift = DepthButton.depth_shift(button, travel, hover)

        painter = QPainter(button)
        frame = QRectF(button.rect())
        if shoulder:
            # Expand only the inside edges. The widget clips the shared keyway
            # to its own hit area, leaving one unit between neighbouring caps.
            u = depth_metrics(button.height())[0]
            extra = max(0, sum(keyway_widths(frame)) - u / 2)
            frame.adjust(-extra if shoulder != "first" else 0, 0, extra if shoulder != "last" else 0, 0)
        paint_depth_face(painter, frame, variant=variant, pressed=pressed,
                         text=button.text(), font=button.font(), enabled=button.isEnabled(),
                         shift=shift, shoulder=shoulder, focused=button.hasFocus(),
                         icon=button.icon(), icon_size=button.iconSize(), menu=bool(button.menu()),
                         circle=circle, tone=button.property(TONE_PROPERTY),
                         small_label=bool(button.property("aceSmallLabel")))
        painter.end()


def _button_runs(layout):
    """Split an all-button row at each spacer, including stretches."""
    if not isinstance(layout, QHBoxLayout) or layout.property("aceCassette") is False:
        return []
    runs, run = [], []
    for index in range(layout.count()):
        item = layout.itemAt(index)
        if item.spacerItem() is not None:
            run = []
            continue
        b = item.widget()
        if not ((type(b) is QPushButton or isinstance(b, DepthButton)) and b.objectName() != "iconbtn"
                and not b.property("aceCircle") and (b.text() or not b.icon().isNull())):
            return []
        if not run:
            runs.append(run)
        run.append(b)
    return runs


def cassette_group(layout):
    """Return the buttons only when the entire row is a single strip."""
    runs = _button_runs(layout)
    return runs[0] if len(runs) == 1 and len(runs[0]) >= 2 else []


def transport_group(layout):
    """Find a contiguous set of actual playback or radio tuning controls."""
    if not isinstance(layout, QHBoxLayout):
        return []
    group = []
    for index in range(layout.count()):
        button = layout.itemAt(index).widget()
        if not isinstance(button, QPushButton):
            if group:
                break
            continue
        name = (button.accessibleName() or button.text()).lower().strip()
        if (name in ("play", "pause", "stop", "|<", ">|", "previous", "next")
                or name.startswith(("tune ", "seek "))
                or " tune" in name or " seek" in name or name == "★ save"):
            group.append(button)
        elif group:
            break
    return group if len(group) >= 2 else []


def layouts(layout):
    if layout is not None:
        yield layout
        for index in range(layout.count()):
            yield from layouts(layout.itemAt(index).layout())


def mixed_row(layout):
    """A horizontal row containing a form field or a checkable slide switch."""
    if not isinstance(layout, QHBoxLayout):
        return False
    for index in range(layout.count()):
        widget = layout.itemAt(index).widget()
        if isinstance(widget, (QComboBox, QLineEdit, QPlainTextEdit, QCheckBox, QAbstractSpinBox)):
            return True
        # The application's Switch is a checkable QAbstractButton, not a push button.
        if (isinstance(widget, QAbstractButton) and not isinstance(widget, (QPushButton, QToolButton))
                and widget.isCheckable()):
            return True
    return False


class SkinFilter(QObject):
    """Paint existing native buttons without changing ownership, focus or connections."""

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.rows = WeakKeyDictionary()
        self.cassettes = WeakKeyDictionary()
        self.circle_sizes = WeakKeyDictionary()
        self.buttons = WeakSet()
        self.compact_rows = WeakKeyDictionary()
        self.fixed_buttons = WeakSet()
        self.settled = WeakKeyDictionary()

    def register_rows(self, widget):
        for layout in layouts(widget.layout()):
            if layout in self.rows:
                continue
            if isinstance(layout, QHBoxLayout):
                buttons = [layout.itemAt(i).widget() for i in range(layout.count())]
                if (len(buttons) > 1 and all(isinstance(button, QPushButton) and
                        (button.objectName() == "iconbtn" or
                         button.accessibleName() == "Help for the current tab") for button in buttons)
                        and any(button.objectName() == "iconbtn" for button in buttons)):
                    self.rows[layout] = layout.spacing()
                    layout.setSpacing(CIRCLE_SPACING)
                    for button in buttons:
                        self.circle_sizes[button] = (button.minimumSize(), button.maximumSize())
                        button.setProperty("aceCircle", True)
                        button.setFixedSize(CIRCLE_SIZE, CIRCLE_HEIGHT)
                        if button.property("aceFixed"):
                            button.style().unpolish(button)
                            button.style().polish(button)
                        self.register_button(button)
                    continue
            if isinstance(layout, QVBoxLayout):
                # A tall stack cannot reserve the full primary-action height for
                # every key. Keep vertical gaps, unlike the horizontal cassette.
                run = []
                for index in range(layout.count() + 1):
                    item = layout.itemAt(index)
                    button = item.widget() if item is not None else None
                    if (type(button) is QPushButton or isinstance(button, DepthButton)) and button.text():
                        run.append(button)
                    else:
                        if len(run) >= 3:
                            for key in run:
                                self.register_button(key, layout)
                        run.clear()
            if isinstance(layout, QFormLayout) or mixed_row(layout) or (
                    isinstance(layout, QHBoxLayout) and any(
                        isinstance(layout.itemAt(i).widget(), QLabel) for i in range(layout.count()))):
                for index in range(layout.count()):
                    button = layout.itemAt(index).widget()
                    if isinstance(button, QPushButton):
                        self.register_button(button, layout)
            runs = _button_runs(layout)
            if any(len(run) >= 2 for run in runs):
                group = [button for run in runs for button in run]
                self.rows[layout] = layout.spacing()
                layout.setSpacing(0)
                # Large, standalone primary/cancel pairs keep their existing height.
                compact = (len(group) >= 3 or layout.property("aceCassette")
                           or any(b.property("aceCompact") or b.isCheckable() for b in group))
                for button in group:
                    self.cassettes[button] = layout
                    self.register_button(button, layout if compact else None)
                self.shape_row(layout)
                continue
            group = transport_group(layout)
            if not group:
                continue
            self.rows[layout] = layout.spacing()
            layout.setSpacing(0)
            for index, button in enumerate(group):
                button._ace_shoulder = ("first" if index == 0 else
                                        "last" if index == len(group) - 1 else "middle")
                self.register_button(button)

    def shape_row(self, layout):
        if sip.isdeleted(layout):
            return
        for run in _button_runs(layout):
            group = [b for b in run if self.cassettes.get(b) is layout]
            self.shape_group(layout, group)

    @staticmethod
    def shape_group(layout, group):
        visible = [b for b in group if not b.isHidden()]
        if layout.direction() == QHBoxLayout.Direction.RightToLeft:
            visible.reverse()
        for button in group:
            edge = None
            if len(visible) > 1 and button in visible:
                edge = "first" if button is visible[0] else "last" if button is visible[-1] else "middle"
            if edge != getattr(button, "_ace_shoulder", None):
                if edge is None:
                    del button._ace_shoulder
                else:
                    button._ace_shoulder = edge
                button.update()

    def register_button(self, button, row=None):
        new = button not in self.buttons
        self.buttons.add(button)
        if row is None and new and button.parentWidget() is not None:
            row = next((layout for layout in layouts(button.parentWidget().layout())
                        if layout.indexOf(button) >= 0 and mixed_row(layout)), None)
        if (row is not None and button not in self.compact_rows
                and button.objectName() != "iconbtn" and not button.property("aceCircle")
                and not (not button.text() and button.icon().isNull()
                         and "background:" in button.styleSheet())):
            item = row.itemAt(row.indexOf(button))
            self.compact_rows[button] = (row, item.alignment(), button.property("aceCompact"))
            button.setProperty("aceCompact", True)
            row.setAlignment(button, (item.alignment() & Qt.AlignmentFlag.AlignHorizontal_Mask)
                             | Qt.AlignmentFlag.AlignVCenter)
            button.style().unpolish(button)
            button.style().polish(button)
            button.updateGeometry()
        minimum = COMPACT_HEIGHT if button.property("aceCompact") else 67
        if button.maximumHeight() < minimum and not button.property("aceFixed"):
            button.setProperty("aceFixed", True)
            self.fixed_buttons.add(button)
            button.style().unpolish(button)
            button.style().polish(button)
            button.updateGeometry()
        self.settled[button] = button.maximumHeight()

    def eventFilter(self, obj, event):
        kind = event.type()
        if type(obj) is QPushButton or isinstance(obj, DepthButton):
            # Colour swatches carry their actual colour in their own sheet.
            swatch = not obj.text() and obj.icon().isNull() and "background:" in obj.styleSheet()
            if swatch:
                return False
            if kind == QEvent.Type.Show:
                self.register_button(obj)
            if kind in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
                layout = self.cassettes.get(obj)
                if layout is not None:
                    self.shape_row(layout)
            if kind == QEvent.Type.Paint:
                # Registration only needs repeating if the button's height cap moved since.
                if obj not in self.buttons or self.settled.get(obj) != obj.maximumHeight():
                    self.register_button(obj)
                if type(obj) is QPushButton:
                    DepthButton.paint_depth(obj)
                    return True
            if kind in (QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.EnabledChange):
                obj.update()
        if kind == QEvent.Type.Show and hasattr(obj, "layout"):
            self.register_rows(obj)
        return False

    def restore(self):
        self.app.removeEventFilter(self)
        for row, spacing in list(self.rows.items()):
            if not sip.isdeleted(row):
                row.setSpacing(spacing)
        for button in list(self.buttons):
            if sip.isdeleted(button):
                continue
            motion = getattr(button, "_ace_motion", None)
            if motion is not None:
                motion.stop()
                motion.deleteLater()
                del button._ace_motion
            if hasattr(button, "_ace_shoulder"):
                del button._ace_shoulder
            if button in self.fixed_buttons:
                button.setProperty("aceFixed", None)
            if button in self.compact_rows:
                row, alignment, compact = self.compact_rows[button]
                if not sip.isdeleted(row):
                    row.setAlignment(button, alignment)
                button.setProperty("aceCompact", compact)
            button.update()
        for button, (minimum, maximum) in list(self.circle_sizes.items()):
            if not sip.isdeleted(button):
                button.setProperty("aceCircle", None)
                button.setMinimumSize(minimum)
                button.setMaximumSize(maximum)
        self.compact_rows.clear()
        self.fixed_buttons.clear()
        self.circle_sizes.clear()
        self.cassettes.clear()
        self.rows.clear()
        self.buttons.clear()
        self.settled.clear()


_filter = None


def install():
    global _filter
    app = QApplication.instance()
    if app is None or _filter is not None:
        return
    _filter = SkinFilter(app)
    app.installEventFilter(_filter)
    for widget in app.allWidgets():
        _filter.register_rows(widget)
        if isinstance(widget, QPushButton):
            _filter.register_button(widget)
            widget.update()


def uninstall():
    global _filter
    if _filter is not None:
        _filter.restore()
        _filter.deleteLater()
        _filter = None
