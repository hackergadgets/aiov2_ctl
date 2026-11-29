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


def context_menu_items(kind, state):
    """The right-click context-menu items for a target, as a list of (id, label) pairs in menu order.

    Pure, so app.py and the panels hand it only a target `kind` and a plain `state` dict and the tests pin
    the wording and the conditions here, away from Qt. The widget under the cursor turns each id back into an
    action it already has (nothing here invents one); a kind with nothing to offer, or an unknown kind, gives
    an empty list, and then the window shows no menu at all. `state` is guarded: a missing or non-dict state
    reads as every flag off.

    Kinds:
      "rail"       a power-rail / antenna card (the Home rack): turn on or off, open its tab when it
                   has one and is on, measure its draw when that is offered (on battery), and read its info.
      "finding"    a Wi-Fi defensive finding card: look closer (the passive drill-down) when it names a
                   subject.
      "ghost_tool" a Ghost hunt tile: stop the tool (every shown tile is on) and, unless it is already the
                   main tile, make it the main one.
      "tab"        a top tab: move it left or right (the same reorder the right-drag does, for when a drag
                   is awkward), only where there is room to move that way.
    """
    s = state if isinstance(state, dict) else {}
    items = []
    if kind == "rail":
        on = bool(s.get("on"))
        items.append(("toggle", "Turn off" if on else "Turn on"))
        if on and s.get("has_tab"):
            items.append(("open", "Open tab"))
        if s.get("can_measure"):
            items.append(("measure", "Measure draw"))
        items.append(("info", "Info"))
    elif kind == "finding":
        if s.get("subject"):
            items.append(("drill", "Look closer"))
    elif kind == "ghost_tool":
        items.append(("stop", "Stop tool"))
        if not s.get("is_main"):
            items.append(("main", "Make main tile"))
    elif kind == "tab":
        if s.get("can_left"):
            items.append(("left", "Move left"))
        if s.get("can_right"):
            items.append(("right", "Move right"))
    return items
