"""Pure click helpers for a one-button trackball. No Qt here, so the dev box can unit-test it and the Qt
layer (app.py, foldertabs.py) just calls in. Everything is total: bad input falls back to the safe,
unchanged-today answer rather than raising."""


def uconsole_trackball_present(input_class="/sys/class/input"):
    """The stock keyboard firmware reports pressing the ball itself as a middle mouse button."""
    from pathlib import Path
    for name in Path(input_class).glob("event*/device/name"):
        try:
            if name.read_text().strip().casefold() == "clockworkpi uconsole mouse":
                return True
        except OSError:
            continue
    return False


def dispatch_trackball_left(widget, event):
    """Deliver the built-in ball's middle-button event as an ordinary Qt left-button event."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtWidgets import QApplication

    kind = event.type()
    if not widget.isWidgetType():
        return False
    middle, left = Qt.MouseButton.MiddleButton, Qt.MouseButton.LeftButton
    if event.button() != middle and not (event.buttons() & middle):
        return False
    button = left if event.button() == middle else event.button()
    buttons = event.buttons()
    if buttons & middle:
        buttons = (buttons & ~middle) | left
    translated = QMouseEvent(kind, event.position(), event.scenePosition(), event.globalPosition(),
                             button, buttons, event.modifiers(), event.pointingDevice())
    QApplication.sendEvent(widget, translated)
    return True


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


def is_trackball_drag(dx, dy, slop=8):
    """True when the pointer has moved far enough from the press point to count as a drag rather than a click.

    The Qt layer holds a trackball press back to see whether it is a quick click or a long press; this says when
    the movement in between has instead become a drag (Manhattan distance from the press point >= `slop`), so the
    held-back press is replayed as a real left drag. Guards None, non-numbers and a bad slop -> not a drag, so a
    dodgy reading stays a click rather than running away as a drag."""
    try:
        moved = abs(float(dx)) + abs(float(dy))
        limit = float(slop)
    except (TypeError, ValueError):
        return False
    if limit < 0:
        return False
    return moved >= limit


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

    Items go in one order everywhere: the main action first, then navigation (show this somewhere, open a
    tab), then the "Copy ..." items last. An item is only listed when it would really do something, so a
    target with nothing to offer gives an empty list and no menu shows.

    Kinds:
      "main_tab"   open the pointed tab or move it in the normal layout.
      "rail"       a power-rail / antenna card (the Home rack): turn on or off, open its tab when it
                   has one and is on, measure its draw when that is offered (on battery), and read its info.
      "finding"    a Wi-Fi defensive finding card: look closer (the passive drill-down), show the subject
                   in the Networks table, and copy its address, all only when it names a subject.
      "ghost_tool" a Ghost hunt tile: stop the tool (every shown tile is on) and, unless it is already the
                   main tile, make it the main one.
      "wifi_net"   a row of the Wi-Fi Networks table: sense it (when Sense can watch it), show only it,
                   copy its address, copy its name (not for a hidden network).
      "wifi_saved" a saved-scan row: show that scan, copy its file path.
      "survey_ap"  a Survey access-point row: sense it (when Sense can watch it), copy its address and name.
      "survey_dev" a Survey device row: copy its address and the network it is on.
      "survey_probe" a Survey probing-device row: copy its address and the names it asked for.
      "bt_dev"     a Bluetooth device row: mark it as mine / not mine (only when it can be remembered), and
                   copy its address and name.
      "net_host"   a Network neighbour row: check its ports (when that is offered), copy its address, MAC
                   and name.
      "lora_node"  a LoRa node row: show its details or go back to activity, show it on the radar (when it
                   and this node both have a position), copy its node id and its position.
      "home_wifi"  the Home rack's Wi-Fi row: scan for networks, open the Wi-Fi tab.
      "home_app"   the Home rack's Flipper or Bluetooth row: open its tab.
      "flipper_file" a Flipper SD-card row: a folder opens; a file copies to the uConsole (when copy is
                   offered); either copies its path.
      "flipper_app"  a Flipper app row: open it on the Flipper (asks first), copy its name.
      "flipper_pin"  a Flipper GPIO header row: read that pin.
      "waypoint"     a saved GPS waypoint row: copy its position.
      "now_playing"  the player tab: control the selected source, switch sources or open the drawer.
      "app_tile"     an Apps-grid tile: open it.
      "power_finding" a Power tools finding row: copy the finding, copy the full report.
      "sdr_spectrum" the SDR spectrum/waterfall at a frequency: tune there (receive only), copy the frequency.
                   The widget offers this only over the live graph, never the antenna-aid strip or with no radio.
      "everything_chart" the Everything timeline: bookmark the moment (when there are readings), follow the
                   newest again (when scrubbed), and, for a finished saved session, map/summary and the CSV,
                   GPX and GeoJSON exports.
      "walk_mark"  a mark on the Everything walk map: list every mark when several sit together, copy its
                   address (or all N when marks sit together) and copy where the uConsole was when it heard it
                   strongest (not where the device is). A track point offers nothing.
      "lora_radar" a dot on the LoRa radar: show its details on the Mesh tab, copy its position (when known).
      "lora_messages" the LoRa Messages view: reply on the Mesh tab (navigates only), copy the selection (when
                   something is selected).
      "gps_card"   the GPS fix/coords card: save a waypoint and copy the coordinates, only when there is a fix.
      "wiki_page"  a local wiki article: open it or copy its title.
      "toast"      a notification toast: dismiss it (non-sticky only) and open Notification settings.
    """
    s = state if isinstance(state, dict) else {}
    items = []
    if kind == "main_tab":
        for key, label in (("open", "Open tab"), ("left", "Move left"), ("right", "Move right")):
            if s.get(key):
                items.append((key, label))
    elif kind == "rail":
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
            items.append(("show", "Show in Networks"))
            items.append(("copy_addr", "Copy address"))
    elif kind == "ghost_tool":
        items.append(("stop", "Stop tool"))
        if not s.get("is_main"):
            items.append(("main", "Make main tile"))
        # a tool's own settings (the SPIRIT BOX sweep's rate, direction and linger), worded by the tool
        items.extend((str(i), str(label)) for i, label in s.get("extra") or ())
    elif kind == "wifi_net":
        if s.get("can_sense"):
            items.append(("sense", "Sense this network"))
        if s.get("can_filter"):
            items.append(("filter", "Show only this network"))
        if s.get("addr"):
            items.append(("copy_addr", "Copy address"))
        if s.get("name"):                                # omitted for a hidden network
            items.append(("copy_name", "Copy name"))
    elif kind == "wifi_saved":
        items.append(("show", "Show this scan"))
        if s.get("path"):
            items.append(("copy_path", "Copy file path"))
    elif kind == "survey_ap":
        if s.get("can_sense"):
            items.append(("sense", "Sense this network"))
        if s.get("addr"):
            items.append(("copy_addr", "Copy address"))
        if s.get("name"):
            items.append(("copy_name", "Copy name"))
    elif kind == "survey_dev":
        if s.get("addr"):
            items.append(("copy_addr", "Copy address"))
        if s.get("net"):
            items.append(("copy_net", "Copy network name"))
    elif kind == "survey_probe":
        if s.get("addr"):
            items.append(("copy_addr", "Copy address"))
        if s.get("asked"):
            items.append(("copy_asked", "Copy names it asked for"))
    elif kind == "bt_dev":
        if s.get("can_mine"):
            items.append(("mine", "Not mine" if s.get("is_mine") else "Mark as mine"))
        if s.get("addr"):
            items.append(("copy_addr", "Copy address"))
        if s.get("name"):
            items.append(("copy_name", "Copy name"))
    elif kind == "net_host":
        if s.get("can_probe"):
            items.append(("ports", "Check ports..."))
        if s.get("addr"):
            items.append(("copy_addr", "Copy address"))
        if s.get("mac"):
            items.append(("copy_mac", "Copy MAC"))
        if s.get("name"):
            items.append(("copy_name", "Copy name"))
    elif kind == "lora_node":
        items.append(("details", "Back to activity" if s.get("picked") else "Show details"))
        if s.get("can_radar"):
            items.append(("radar", "Show on radar"))
        if s.get("id"):
            items.append(("copy_id", "Copy node ID"))
        if s.get("pos"):
            items.append(("copy_pos", "Copy position"))
    elif kind == "home_wifi":
        items.append(("scan", "Scan for networks"))
        if s.get("has_tab"):
            items.append(("open", "Open Wi-Fi tab"))
    elif kind == "home_app":
        items.append(("open", "Open tab"))
    elif kind == "flipper_file":
        if s.get("is_dir"):
            items.append(("open", "Open folder"))
        elif s.get("can_copy"):
            items.append(("copy", "Copy to uConsole"))
        if s.get("path"):
            items.append(("copy_path", "Copy path"))
    elif kind == "flipper_app":
        items.append(("open", "Open on the Flipper..."))
        if s.get("name"):
            items.append(("copy_name", "Copy name"))
    elif kind == "flipper_pin":
        items.append(("read", "Read this pin"))
    elif kind == "waypoint":
        items.append(("copy", "Copy position"))
    elif kind == "now_playing":
        source = s.get("source")
        if source in ("Media", "Radio", "SDR"):
            named = source if source == "SDR" else source.lower()
            if s.get("toggle"):
                items.append(("toggle", ("Pause " if s.get("playing") else "Play ") + named))
            if s.get("stop_playback") and not s.get("stopped"):
                items.append(("stop_playback", "Stop " + named))
            if s.get("play_next"):
                items.append(("play_next", "Next station" if source == "Radio" else "Next item"))
            if s.get("switch"):
                other = s["switch"] if isinstance(s["switch"], str) else "Media" if source == "Radio" else "Radio"
                items.append(("switch", "Switch to " + other))
        items.append(("drawer", "Close now playing" if s.get("expanded") else "Open now playing"))
    elif kind == "app_tile":
        items.append(("open", "Open"))
    elif kind == "power_finding":
        if s.get("text"):
            items.append(("copy", "Copy finding"))
        items.append(("copy_report", "Copy full report"))
    elif kind == "sdr_spectrum":
        items.append(("tune", "Tune here"))
        items.append(("copy_freq", "Copy frequency"))
        items.append(("calibrate", "Calibrate now"))      # #461: one-shot ppm calibrate on the strongest carrier
        if s.get("fps"):
            items.append(("fps", s["fps"]))
        if s.get("report"):
            items.append(("fps_report", "Waterfall FPS report"))
    elif kind == "everything_chart":
        if s.get("can_bookmark"):
            items.append(("bookmark", "Bookmark here"))
        if s.get("scrubbed"):
            items.append(("follow", "Follow newest"))
        if s.get("saved"):
            items.append(("map", "Summary" if s.get("mapping") else "Map"))
            items.append(("csv", "Export CSV"))
            items.append(("gpx", "Export GPX"))
            items.append(("geojson", "Export GeoJSON"))
    elif kind == "walk_mark":
        n = s.get("count") or 0
        if n > 1:
            items.append(("list", f"List all {n} marks..."))
            items.append(("copy_addr", f"Copy these {n} addresses"))
        elif n == 1:
            items.append(("copy_addr", "Copy address"))
        if n:
            items.append(("copy_here", "Copy where the uConsole was"))
    elif kind == "lora_radar":
        if s.get("id"):
            items.append(("details", "Show details"))
            if s.get("pos"):
                items.append(("copy_pos", "Copy position"))
    elif kind == "lora_messages":
        items.append(("reply", "Reply on the Mesh tab"))
        if s.get("has_selection"):
            items.append(("copy_sel", "Copy selection"))
    elif kind == "gps_card":
        if s.get("enabled"):
            items.append(("save", "Save waypoint"))
            items.append(("copy", "Copy coordinates"))
    elif kind == "wiki_page":
        items.extend([("open", "Open article"), ("copy", "Copy title")])
    elif kind == "toast":
        if not s.get("sticky"):
            items.append(("dismiss", "Dismiss"))
        items.append(("settings", "Notification settings"))
    return items
