# Design guide: the Ops app

The native PyQt6 app (`ops_gui`) has two skins. Pixel uses chamfered corners, Spleen headings and the app's feature colour. Spectral provides Orbiter, Cyber and Terminal looks through `spectral_style.py`. Settings > General > Display switches them live, with both skins sharing the same panels and tab lifecycle.

## Where things are

| What | File | Change this to... |
|---|---|---|
| Colours for every widget | `ops_gui/style.py` `TOKENS` | recolour the whole app, dark and light |
| The stylesheet | `ops_gui/style.py` `stylesheet()` | change spacing, hover and the tab shapes |
| Cut corner images | `ops_gui/skin.py` `SPECS` | change the corner size, which corners are cut, or the fill and line colours of a shape |
| Home screen palette and layout | `ops_gui/pixel.py` `PALETTES`, `layout()` | move or resize blocks on the Home tab |
| Home screen drawing | `ops_gui/home_panel.py` | change how a block looks |
| Pixel font for headings | `ops_gui/style.py` `pixelise_sheet()` | change which headings use it |
| Terminal drawer | `ops_gui/drawer.py` | the activity log. The shell is in `terminal.py` |

## Live styling

`style.set_spectral()` updates the active token dictionaries for both themes, and `style.switch()` applies the stylesheet. `app.py` repaints pages and persists the chosen look. Read `style.TOKENS[theme]` and semantic functions such as `style.good_colour(theme)` at refresh or paint time. Avoid caching palette values at module import. Use the standard object names and stylesheet for widgets, and refresh custom-painted surfaces on a skin change.

## Pixel styling rules

- **Fonts.** Spleen is only crisp at 12, 16, 24, 32 and 64 pixels (the packages are `fonts-spleen`). Use 24 for
  anything you read at arm's length, 32 for values, 64 for the clock and battery, and 16 only for small titles and
  units. Never anything between those sizes. Tabs are 24, sub tabs 16. Headings (bold, or 14pt and up in an inline
  style) are converted automatically by `pixelise_titles()` in `app.py`; plain body text stays in the normal font.
- **Corners.** Cards, rows, tiles, buttons, fields, tabs and the tab pane get their cut corners from images drawn in
  `skin.py` and stretched by the stylesheet (`border-image`). Give a new widget an object name like `card` or `row`
  and it picks the look up. The Home screen draws the same shape itself (`panel()` in `home_panel.py`).
- **Crisp text.** Qt smooths text by default, which makes the pixel font look soft. `style.crisp_fonts(root)` gives every
  widget that asks for Spleen in its style sheet, and every tab bar, an unsmoothed font like the Home screen's. Call it on
  any new page you add (the app already does for the built in pages).
- **Pixel corners.** In Pixel mode, shapes use the diagonal cut (top left and bottom right), including tabs, lists, chips and
  the slide switches. Dividers in the status bar are orange slashes. If you add a widget with its own style sheet, use a
  skin image (`border-image`) instead of `border-radius`. A shape painted straight into a view (the SDR readout and meter
  frames, `sdr_panel.chamfer_points()`) cuts the same corners the same way, so it matches `sense.label_chip` without a
  skin image; it is a pure function so the geometry is tested without a screen.
- **Label chips in a painted view.** A name that is painted straight onto a picture rather than laid out as a widget (the
  radar and the two flat Sense views, `ops_gui/sense.py`) still gets the pixel look: 16px Spleen caption in a chamfered
  chip drawn with `label_chip()` (the same top-left/bottom-right cut, by polygon not skin image because it moves). Never
  write one name over another: measure each chip and lay them out with `radar.place_labels()`, which pushes colliding
  chips apart and, where a crowded view leaves no room, collapses a sender to a small numbered tag listed by number,
  sure and stronger senders keeping their name first.
- **Cheap to draw.** Static things (frames, labels, backgrounds) are drawn once into a pixmap. Dynamic things repaint
  only their own rectangle, and only when their text changed. Animations use a timer that stops when nothing is
  moving. Keep drawing work bounded; Spectral supplies its own stylesheet and painted visuals.
- **Colour means something.** Green is fine, yellow needs a look, red needs attention, cyan is a live value, orange is
  a label. Temperature runs blue to green to red (`temp_colour()` in `pixel.py`).
- **Honest empty states.** A list or table with nothing in it says why in a centred `#9e9e9e` caption rather than
  sitting blank and looking broken (the Channels bars and the walk-map trace already do). Tell "nothing here yet" apart
  from "could not be read", and, where a view fills once something is turned on, tell "off, start it" apart from "on,
  listening, nothing yet". Keep the wording as a pure function so it is tested without a screen; the placeholder is swapped
  for the rows the moment they arrive.

## Common jobs

- **Add a rack row on Home:** add the name to `RACK_NAMES` and a row to `rack_rows()` in `pixel.py`, then change the
  `6` in `layout()` (rack rows) so the rows divide the panel.
- **Add a vital:** add it to `vital_rows()` and `SPARK_RANGES` in `pixel.py`; `layout()` divides the panel by the
  number of rows.
- **Add a ticker message:** add a tuple to `ticker_messages()`; warnings are marked pinned.
- **Add a tab:** follow the house panel pattern below. Register its name in `data.tab_names()`, widget in `app.py`'s `pages` mapping and icon in `data.TAB_ICONS`. Add any default-off preference and Settings control, optional tab visibility and selection/close lifecycle wiring in `app.py`. Update the tool index and wiki where applicable.
- **Test a change:** every pure function has a test in `tests/`. Run `python3 -m unittest discover -s tests`.
  To see it, launch `python3 -m ops_gui --tab Home` on the uConsole.

## Panel and engine architecture

The house panel pattern is `build_panel(win, Switch)`, returning `(widget, activate, deactivate)`. Keep pure functions testable without Qt, and import Qt in the builder where practical. Activate refreshes readiness and starts the required timers; deactivate stops timers and any receiver or worker owned by the panel. Callbacks must tolerate repeated activation and deactivation. Web access follows an explicit access window with its own expiry.

Keep radio processing, storage and external-tool handling in `ops_agent/`. The SDR engine and standalone receiver runners share the per-device lock associated with `sensors433._lock_path()`. Release it after the radio subprocess has been reaped. Transmit builders go through `ops_agent.txguard.send()` with validation, bounded bursts, a callsign gate for amateur bands, single-target checks and audit logging. The Transmit GUI previews; the CLI defaults to dry run.

Reuse the existing implementations:

- `sense.py` is the Wi-Fi Sense page including its CSI source and presence scope.
- `ops_agent.favourites` owns the saved-items store behind SDR stations, Radio presets and Favourites.
- `ops_agent.wardrive16` owns the shared survey log format and writer.
- `ops_agent.files_store.FilesStore` supplies the capture catalogue to Files and Media.
- `ops_agent.bleadv` and `btnames` supply advert labels and name tables for Bluetooth.
- `tiles_panel.build_download_controls()` serves the Offline maps part of the Map tab and Settings > Map using the same tile cache.
- `data.MERGED_TABS` lists old tabs that are now part of another one. `win.open_tab()` still takes the old name and opens that part.

Headless commands belong in the appropriate `ops_agent/cli_*.py` family. Register the flag in the controller help and dispatch through `_ops_agent_cli()` in `aiov2_ctl.py`. Follow the family's argument convention and reuse `cli_common`, existing engines and injectable dependencies. Provide per-command help, plain errors and JSON output where appropriate.

See the [agent guide](agent-guide.md) and [plugin API](plugin-api.md).
