"""The depth key paint caches must not change a single pixel.

paint_depth_face memoises its geometry (staircase, circle and rounded contours, the keyway rim, frame
and floor paths, the cap floor mask, face and bevel), its colours (keyed on the theme token values),
the fitted label font and metrics and the tinted icon. Every key below is painted with the caches warm
(a first and a repeated paint) and with every memo bypassed, onto transparent, premultiplied and opaque
targets, at an offset and at device pixel ratio 2, and the images must match exactly.
"""
import pytest

from PyQt6.QtCore import QRectF, QSize
from PyQt6.QtGui import QColor, QFont, QIcon, QImage, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication

from ops_gui import ace_controls, style


@pytest.fixture
def app(monkeypatch):
    # The memos below stay exact. The whole-face blit (within 1 per channel) is test_ace_face_cache.
    monkeypatch.setattr(ace_controls, "FACE_CACHE", False)
    app = QApplication.instance()
    ace_controls.clear_caches()
    yield app
    ace_controls.clear_caches()
    style.set_contrast(False)
    style.set_spectral(None)


def _icon():
    pixmap = QPixmap(16, 16)
    pixmap.fill(QColor(0, 0, 0, 0))
    painter = QPainter(pixmap)
    painter.fillRect(3, 2, 10, 12, QColor("white"))
    painter.fillRect(6, 5, 4, 3, QColor(0, 0, 0, 0))
    painter.end()
    return QIcon(pixmap)


def _cases(icon):
    """(rect, kwargs, shifts): wide, mid, compact and status bar keys, cassette shoulders, round keys.

    The shifts cover every animation step a key reaches (DepthButton rounds travel to whole pixels),
    plus None for the resting or fully held position."""
    font = QFont("monospace")
    font.setPixelSize(16)
    return [
        (QRectF(0, 0, 150, 67), dict(text="Scan"), (0, 1, 2, 3, 4, 5, 6, None)),
        (QRectF(0, 0, 150, 67), dict(text="Menu", menu=True, icon=icon, icon_size=QSize(16, 16)),
         (0, 2, None)),
        (QRectF(0, 0, 130, 44), dict(text="Tune", font=font), (0, 1, 2, 3, None)),
        (QRectF(0, 0, 120, 34), dict(text="A long compact label"), (0, 1, 2, None)),
        (QRectF(0, 0, 70, 20), dict(text="Sat"), (0, 1, None)),
        (QRectF(0, 0, 90, 67), dict(text="|<", shoulder="first"), (0, 3, 6, None)),
        (QRectF(0, 0, 90, 67), dict(text="Play", shoulder="middle"), (0, 3, None)),
        (QRectF(0, 0, 90, 67), dict(text=">|", shoulder="last"), (0, 3, None)),
        (QRectF(0, 0, 32, 34), dict(icon=icon, circle=True), (0, 1, 2, 3, 4, None)),
        (QRectF(0, 0, 32, 34), dict(text="?", circle=True), (0, 2, None)),
    ]


# normal, held/checked, keyboard focus, disabled, disabled while checked
STATES = [dict(), dict(pressed=True), dict(focused=True), dict(enabled=False),
          dict(pressed=True, enabled=False)]

# (format, fill, device pixel ratio, offset)
TARGETS = [(QImage.Format.Format_ARGB32, QColor(0, 0, 0, 0), 1, (0, 0)),
           (QImage.Format.Format_ARGB32_Premultiplied, QColor("#1d2330"), 1, (5, 3)),
           (QImage.Format.Format_RGB32, QColor("#e8e4da"), 1, (2, 7)),
           (QImage.Format.Format_ARGB32_Premultiplied, QColor(40, 90, 160, 128), 2, (1, 2))]


def _render(rect, kwargs, target):
    fmt, fill, dpr, (dx, dy) = target
    image = QImage(QSize(int(rect.width()) + 10, int(rect.height()) + 10) * dpr, fmt)
    image.setDevicePixelRatio(dpr)
    image.fill(fill)
    painter = QPainter(image)
    painter.setFont(QFont("sans-serif", 11))
    ace_controls.paint_depth_face(painter, rect.translated(dx, dy), **kwargs)
    painter.end()
    return image


def _uncached(monkeypatch):
    real = ace_controls._lru
    monkeypatch.setattr(ace_controls, "_lru", lambda cache, key, build, size: build())
    return lambda: monkeypatch.setattr(ace_controls, "_lru", real)


def _matrix(monkeypatch, jobs):
    """Paint every job uncached, then twice through the caches, and list any job that differs."""
    restore = _uncached(monkeypatch)
    direct = [_render(*job) for job in jobs]
    restore()
    first = [_render(*job) for job in jobs]
    again = [_render(*job) for job in jobs]
    return [(job[1], job[2][0].name, job[2][2], name)
            for job, reference, a, b in zip(jobs, direct, first, again)
            for name, image in (("first", a), ("again", b)) if image != reference]


@pytest.mark.parametrize("look", [None, "orbiter", "cyber", "terminal"])
@pytest.mark.parametrize("mode", ["dark", "light"])
def test_cached_paint_is_pixel_identical(app, monkeypatch, look, mode):
    style.set_spectral(look)
    monkeypatch.setattr(style, "_MODE", mode)
    icon = _icon()
    jobs = [(rect, dict(base, **state, shift=shift), target)
            for rect, base, shifts in _cases(icon) for state in STATES for shift in shifts
            for target in TARGETS]
    assert not _matrix(monkeypatch, jobs)
    assert ace_controls._path_cache and ace_controls._fit_cache


@pytest.mark.parametrize("variant", ["pixel", "vector", "soft", "wireframe"])
def test_cached_paint_high_contrast_and_explicit_variant(app, monkeypatch, variant):
    style.set_contrast(True)
    icon = _icon()
    jobs = []
    for mode in ("dark", "light"):
        monkeypatch.setattr(style, "_MODE", mode)
        for rect, base, shifts in _cases(icon):
            for state in (dict(), dict(pressed=True), dict(enabled=False, focused=True)):
                for shift in shifts[:2] + shifts[-1:]:
                    jobs.append((rect, dict(base, **state, shift=shift, variant=variant), TARGETS[1]))
        assert not _matrix(monkeypatch, jobs), mode
        jobs.clear()


def test_switching_theme_look_and_accent_never_reuses_stale_paint(app, monkeypatch):
    """Caches are keyed on the token values, so every switch paints as a cold start would."""
    icon = _icon()
    rect, base, _ = _cases(icon)[1]
    sequence = [(look, mode, accent) for look in (None, "orbiter", None, "terminal")
                for mode in ("dark", "light") for accent in (None, "#ff2266")]
    seen = set()
    for look, mode, accent in sequence:
        style.set_spectral(look)
        monkeypatch.setattr(style, "_MODE", mode)
        if accent:
            monkeypatch.setitem(style.TOKENS[mode], "accent", accent)
        for state in (dict(), dict(pressed=True, shift=None)):
            warm = _render(rect, dict(base, **state), TARGETS[1])
            restore = _uncached(monkeypatch)
            cold = _render(rect, dict(base, **state), TARGETS[1])
            restore()
            assert warm == cold, (look, mode, accent, state)
            seen.add(warm.bits().asstring(warm.sizeInBytes()))
    assert len(seen) > 8


def test_caches_are_bounded(app):
    for width in range(40, 700):
        ace_controls.shape(QRectF(0, 0, width, 30), 2)
    assert len(ace_controls._path_cache) <= ace_controls.PATH_CACHE_SIZE
    image = QImage(400, 80, QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(image)
    for width in range(60, 400):
        ace_controls.paint_depth_face(painter, QRectF(0, 0, width, 67), text=str(width))
    painter.end()
    assert len(ace_controls._fit_cache) <= 256
    assert len(ace_controls._path_cache) <= ace_controls.PATH_CACHE_SIZE


def test_cached_geometry_is_a_private_copy(app):
    rect = QRectF(0, 0, 40, 30)
    mutated = ace_controls.shape(rect, 2)
    mutated.addRect(QRectF(100, 100, 5, 5))
    assert ace_controls.shape(rect, 2) == ace_controls._shape(rect, 2, None, ace_controls.CAP_CORNER)
    circle = ace_controls.circle_shape(rect, "pixel")
    circle.translate(3, 3)
    assert ace_controls.circle_shape(rect, "pixel") == ace_controls._circle_shape(rect, "pixel")
    rounded = ace_controls.rounded_shape(rect, 8, "first")
    rounded.translate(1, 0)
    assert ace_controls.rounded_shape(rect, 8, "first") == ace_controls._rounded_shape(rect, 8, "first")


def test_qrect_and_qrectf_staircases_stay_distinct(app):
    from PyQt6.QtCore import QRect
    whole = ace_controls.shape(QRect(0, 0, 40, 30), 2)
    real = ace_controls.shape(QRectF(0, 0, 40, 30), 2)
    assert whole == ace_controls._shape(QRect(0, 0, 40, 30), 2, None, ace_controls.CAP_CORNER)
    assert whole != real
