"""Pure click helpers for a one-button trackball. No Qt here, so the dev box can unit-test it and the Qt
layer (app.py, foldertabs.py) just calls in. Everything is total: bad input falls back to the safe,
unchanged-today answer rather than raising."""


def classify_click(duration_ms, long_ms, enabled):
    """Classify one trackball button press as a "left" or "right" click.

    With the Accessibility option on (`enabled`) a press held for at least `long_ms` is a right click;
    a quicker press is a left click. With it off it is always a left click, so today's behaviour stands.
    Guards None, non-numbers and negatives -> "left"."""
    if not enabled:
        return "left"
    try:
        held = float(duration_ms)
        threshold = float(long_ms)
    except (TypeError, ValueError):
        return "left"
    if held < 0 or threshold < 0:
        return "left"
    return "right" if held >= threshold else "left"


def drop_index(centers, x):
    """The insertion index a tab dragged with the right button would drop at.

    `centers` is the centre x of each tab in bar order; `x` is the pointer. The tab drops before the first
    tab whose centre the pointer has not yet passed, and after the last tab when the pointer is past them all,
    so the result is in 0..len(centers). Pure, so app/foldertabs feed it tab geometry and tests check it."""
    if not centers:
        return 0
    try:
        px = float(x)
    except (TypeError, ValueError):
        return 0
    for i, c in enumerate(centers):
        try:
            if px < float(c):
                return i
        except (TypeError, ValueError):
            continue
    return len(centers)
