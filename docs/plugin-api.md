# AIO tool plugin API

The v1 API is for developers extending AIO with a tool or panel. It accepts a manifest and explicitly registered Python functions. An application integrator chooses which trusted modules to import and register. The API does not discover files, load directories, install downloads or run anything at registration time.

The supported interface supplies read-only readings and pixel drawing functions. It has no operation to switch a rail, tune a receiver or send. Python plugins still run in AIO's process with its permissions. This API is not a security boundary. Only run code you trust.

## Define and register a tool

`Manifest` needs a unique lower-case ID, a name and a plain-text `really` caption that says what the tool measures. List every reading it needs in `reads`. The available names and their units are in `ops_gui.plugins.READINGS`. V1 exposes only counts and an SDR noise floor. It does not pass interfaces, addresses, device IDs, location or an object that controls the hardware.

```python
from ops_gui.plugins import Manifest, Panel, Registry

manifest = Manifest(
    id="satellite-count",
    name="Satellites",
    really="Counts the satellites reported by the running GPS receiver.",
    reads=("gps_satellites",),
)

def draw(readings, drawing):
    count = readings["gps_satellites"]
    return Panel("Waiting for GPS" if count is None else f"{count} satellites")

registry = Registry()
registry.register(manifest, draw=draw)

with registry.open("satellite-count") as tool:
    frame = tool.render({"gps_satellites": 8}, theme="dark")

assert frame.panel.readout == "8 satellites"
assert frame.really == "Really: Counts the satellites reported by the running GPS receiver."
```

## Lifecycle and rendering

- Registration validates the manifest and handlers. It runs none of the tool's callbacks.
- Opening a session calls the optional `start()` callback. A display host renders while the tool is enabled and closes the session when the tool is disabled or removed. The optional `stop()` runs once on close.
- The host passes in measurements it already has. An absent reading is `None`. A tool must handle that state without asking the host to power on hardware or make a new measurement.
- `draw(readings, drawing)` gets an immutable map with just the declared readings and an immutable copy of the current palette. `Drawing.spark_columns` and `Drawing.nearest_size` reuse the app's pixel geometry. A tool can return plot coordinates in `Panel.columns`. The host adds the required `Really:` caption to every frame.
- A callback failure raises `PluginError` with the plugin ID and lifecycle phase. A display host can report the failing tool and stop its session without interrupting the built-in tools.

Start the app with `ops_gui.app.main(plugin_registry=registry)` to show explicitly registered tools under Settings > Features. Enable, disable or move a tool up or down from that panel. The choices are saved for the next visit. Enabled tools run while the panel is visible and stop when you leave it.

## Built-in panels and CLI extensions

For a built-in tool needing a Qt panel or hardware control, use the native house pattern `build_panel(win, Switch)`. Return the widget and its activation and deactivation callbacks. Register it in the app's page mapping and tab visibility rules, and wire its lifecycle to selection and shutdown. Keep backend work in `ops_agent/` and read the live `style.TOKENS` palette so Pixel and Spectral both work.

The built-in tool APIs share the SDR receiver lock, the Wi-Fi Sense system, the saved-items store and the capture catalogue. The v1 plugin Registry exposes its declared readings and drawing functions. New radio transmission builders must call `txguard.send()`. Built-in CLI flags dispatch from `aiov2_ctl.py` to the relevant `ops_agent/cli_*.py` handler, which supplies command help and uses the shared engine. See the [design guide](DESIGN.md) for the integration steps.
