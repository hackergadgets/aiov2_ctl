"""A blitted depth key face may differ from painting in place by at most 1 per channel.

paint_depth_face caches the whole pixel-key face as a premultiplied image per size, state, travel step, label,
icon, font, theme tokens, look, contrast, variant and device pixel ratio, then blits it. Compositing
the finished face once instead of layer by layer rounds translucent edges differently, so a channel
may move by 1. Nothing else may change: the hard limit is 1 for every channel of every pixel, no pixel
may turn from transparent to visible or back, and a cap moved by a pixel or a colour off by 2 fails.
"""
import numpy as np
import pytest

from PyQt6.QtCore import QRectF, QSize
from PyQt6.QtGui import QColor, QFont, QImage, QPainter

from ops_gui import ace_controls, style

from tests.test_ace_paint_cache import STATES, TARGETS, _cases, _icon


@pytest.fixture
def app():
    ace_controls.clear_caches()
    yield
    ace_controls.clear_caches()
    style.set_contrast(False)
    style.set_spectral(None)


def _render(rect, kwargs, target, cached, nudge=(0, 0)):
    fmt, fill, dpr, (dx, dy) = target
    image = QImage(QSize(int(rect.width()) + 10, int(rect.height()) + 10) * dpr, fmt)
    image.setDevicePixelRatio(dpr)
    image.fill(fill)
    painter = QPainter(image)
    painter.setFont(QFont("sans-serif", 11))
    saved = ace_controls.FACE_CACHE
    ace_controls.FACE_CACHE = cached
    try:
        ace_controls.paint_depth_face(painter, rect.translated(dx + nudge[0], dy + nudge[1]), **kwargs)
    finally:
        ace_controls.FACE_CACHE = saved
    painter.end()
    return image


def _channels(image):
    """Stored bytes as (h, w, 4) uint8; ARGB32 stays unpremultiplied, as the target keeps it."""
    width, height = image.width(), image.height()
    data = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), np.uint8)
    return data.reshape(height, image.bytesPerLine())[:, :width * 4].reshape(height, width, 4).astype(int)


def _difference(reference, blitted):
    """None if blitted is within 1 per channel and keeps the alpha coverage, else why not."""
    a, b = _channels(reference), _channels(blitted)
    worst = int(np.abs(a - b).max())
    if worst > 1:
        y, x = np.argwhere(np.abs(a - b).max(axis=2) > 1)[0]
        return f"channel diff {worst} at {x},{y}: {a[y, x].tolist()} vs {b[y, x].tolist()}"
    if reference.hasAlphaChannel():
        alpha_a, alpha_b = a[..., 3], b[..., 3]
        if np.any((alpha_a == 0) & (alpha_b > 1)) or np.any((alpha_b == 0) & (alpha_a > 1)):
            return "alpha coverage changed"
        box = [np.argwhere(alpha > 1) for alpha in (alpha_a, alpha_b)]
        if any(len(found) for found in box) and not (
                len(box[0]) and len(box[1]) and (box[0].min(0) == box[1].min(0)).all()
                and (box[0].max(0) == box[1].max(0)).all()):
            return "coverage bounding box changed"
    return None


def _max_diff(reference, blitted):
    return int(np.abs(_channels(reference) - _channels(blitted)).max())


def _check(jobs):
    bad, worst = [], 0
    for rect, kwargs, target in jobs:
        direct = _render(rect, kwargs, target, False)
        for attempt in ("first", "again"):
            blitted = _render(rect, kwargs, target, True)
            why = _difference(direct, blitted)
            worst = max(worst, _max_diff(direct, blitted))
            if why:
                bad.append((kwargs, target[0].name, target[2], attempt, why))
    return bad, worst


@pytest.mark.parametrize("contrast", [False, True])
@pytest.mark.parametrize("look", [None, "orbiter", "cyber", "terminal"])
@pytest.mark.parametrize("mode", ["dark", "light"])
def test_blitted_face_within_one_per_channel(app, monkeypatch, look, mode, contrast):
    style.set_contrast(contrast)
    style.set_spectral(look)
    monkeypatch.setattr(style, "_MODE", mode)
    icon = _icon()
    jobs = [(rect, dict(base, **state, shift=shift), target)
            for rect, base, shifts in _cases(icon) for state in STATES for shift in shifts
            for target in TARGETS]
    bad, worst = _check(jobs)
    assert not bad, bad[:5]
    assert worst <= 1
    # Pixel keys are blitted; the smooth looks paint in place (see paint_depth_face).
    assert bool(ace_controls._face_cache) == (look is None)


@pytest.mark.parametrize("variant", ["pixel", "vector", "soft", "wireframe"])
def test_explicit_variant_within_one(app, monkeypatch, variant):
    icon = _icon()
    jobs = [(rect, dict(base, **state, shift=shift, variant=variant), target)
            for rect, base, shifts in _cases(icon)
            for state in (dict(), dict(pressed=True), dict(enabled=False, focused=True))
            for shift in shifts[:2] + shifts[-1:] for target in TARGETS[1:]]
    bad, _ = _check(jobs)
    assert not bad, bad[:5]


def test_regressions_are_caught(app):
    """The tolerance is 1 and no wider: a 1px cap offset or a colour off by 2 must fail."""
    icon = _icon()
    for rect, base, _ in _cases(icon)[:1] + _cases(icon)[5:6] + _cases(icon)[8:9]:
        for target in TARGETS:
            direct = _render(rect, base, target, False)
            assert _difference(direct, _render(rect, base, target, True)) is None
            for nudge in ((1, 0), (0, 1)):
                assert _difference(direct, _render(rect, base, target, True, nudge)), (base, nudge)
    # A moved cap alone: the keyway stays, only the cap travels one pixel too far.
    rect, base, _ = _cases(icon)[0]
    direct = _render(rect, dict(base, shift=2), TARGETS[1], False)
    assert _difference(direct, _render(rect, dict(base, shift=3), TARGETS[1], True))
    # One channel of one pixel off by 2 fails; off by 1 passes.
    direct = _render(rect, base, TARGETS[1], False)
    blitted = _render(rect, base, TARGETS[1], True)
    assert _difference(direct, blitted) is None
    colour = blitted.pixelColor(70, 30)
    for step, fails in ((1, False), (2, True)):
        changed = QImage(blitted)
        changed.setPixelColor(70, 30, QColor(min(255, colour.red() + step) if colour.red() < 254
                                             else colour.red() - step, colour.green(), colour.blue(),
                                             colour.alpha()))
        assert bool(_difference(direct, changed)) == fails


def test_switching_theme_look_and_accent_never_reuses_stale_face(app, monkeypatch):
    icon = _icon()
    rect, base, _ = _cases(icon)[1]
    seen = set()
    for look in (None, "orbiter", None, "terminal"):
        style.set_spectral(look)
        for mode in ("dark", "light"):
            monkeypatch.setattr(style, "_MODE", mode)
            for accent in (None, "#ff2266"):
                if accent:
                    monkeypatch.setitem(style.TOKENS[mode], "accent", accent)
                for contrast in (False, True):
                    monkeypatch.setattr(style, "HIGH_CONTRAST", contrast)
                    for state in (dict(), dict(pressed=True)):
                        kwargs = dict(base, **state)
                        warm = _render(rect, kwargs, TARGETS[1], True)
                        assert _difference(_render(rect, kwargs, TARGETS[1], False), warm) is None
                        seen.add(warm.bits().asstring(warm.sizeInBytes()))
    assert len(seen) > 8


def test_face_cache_is_bounded_by_memory(app, monkeypatch):
    monkeypatch.setattr(ace_controls, "FACE_CACHE_BYTES", 2 * 1024 * 1024)
    image = QImage(400, 80, QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(image)
    for width in range(60, 400):
        for shift in range(0, 7):
            ace_controls.paint_depth_face(painter, QRectF(0, 0, width, 67), text="Key", shift=shift)
    painter.end()
    held = sum(face.sizeInBytes() for face in ace_controls._face_cache.values())
    assert held == ace_controls._face_bytes[0] <= ace_controls.FACE_CACHE_BYTES
    assert len(ace_controls._face_cache) > 10


def test_buttons_in_a_window_blit_within_one(app, monkeypatch):
    """A real button paints through the window's redirection offset, not at the image origin."""
    from PyQt6.QtWidgets import QWidget
    monkeypatch.setattr(style, "DEPTH_CONTROLS", True)
    parent = QWidget()
    parent.resize(260, 120)
    parent.setStyleSheet("background: #2a3140;")
    buttons = []
    for x, y, w, h, text in ((13, 7, 150, 67, "Scan"), (171, 80, 70, 20, "Sat"), (180, 9, 32, 34, "?")):
        button = ace_controls.DepthButton(text, parent)
        button.setGeometry(x, y, w, h)
        buttons.append(button)
    buttons[1].setEnabled(False)
    buttons[0].setDown(True)
    shots = []
    for cached in (False, True, True):
        monkeypatch.setattr(ace_controls, "FACE_CACHE", cached)
        shots.append(parent.grab().toImage())
    assert _difference(shots[0], shots[1]) is None
    assert _difference(shots[0], shots[2]) is None
    assert ace_controls._face_cache
    parent.deleteLater()


def test_unblittable_painters_paint_in_place(app):
    rect = QRectF(0.5, 0, 150, 67)
    image = QImage(170, 80, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    ace_controls.paint_depth_face(painter, rect, text="Scan")
    painter.setOpacity(0.5)
    ace_controls.paint_depth_face(painter, QRectF(0, 0, 150, 67), text="Scan")
    painter.setOpacity(1)
    painter.scale(1.5, 1.5)
    ace_controls.paint_depth_face(painter, QRectF(0, 0, 50, 30), text="Scan")
    painter.end()
    assert not ace_controls._face_cache


def test_straight_alpha_avoids_a_second_rounding_pass(app):
    rect = QRectF(0, 0, 120, 42)
    args = dict(variant="pixel", enabled=False, text="Scan", shift=0)
    direct = _render(rect, args, TARGETS[0], False)
    cached = _render(rect, args, TARGETS[0], True)
    assert _max_diff(direct, cached) == 0
    assert not ace_controls._face_cache
    _render(rect, args, TARGETS[1], True)
    assert ace_controls._face_cache
