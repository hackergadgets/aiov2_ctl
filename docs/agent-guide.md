# Connecting an assistant to AIO

Use the owner's existing SSH access. Replace `MY-UCONSOLE` with their configured host alias. Run discovery as the ordinary device user. The output belongs to that device and may contain hardware or companion details.

```sh
ssh MY-UCONSOLE 'command -v aiov2_ctl'
ssh MY-UCONSOLE 'aiov2_ctl --status --json'
ssh MY-UCONSOLE 'aiov2_ctl --features --json'
ssh MY-UCONSOLE 'aiov2_ctl --channel --json'
```

| Question | Where to look |
|---|---|
| Which rails are on? | The status response contains `rails`, power telemetry and battery guard state. An off rail is a valid reading. |
| Which optional features exist here? | Inspect the feature report's `features`, `unfinished` and `pending` fields. Installed software and powered hardware are separate conditions. |
| Which code supplies updates? | Read `channel`, `branch`, `incoming` and `error`. Stable follows main. Beta follows beta. This check queries the configured remote, so a remote error makes update availability unknown. |
| Where is the checkout? | The normal installer records `repo_path` and `installed_by` in `/usr/local/share/aiov2_ctl/install.json`. Run `git rev-parse HEAD` in that recorded checkout. The installed controller and the checkout can differ after an incomplete update. |

Check command exit codes and parse stdout as JSON only when the command succeeds. Retain unknown values and error reasons. Use `aiov2_ctl --help` from the installed version for its supported commands. When sharing a report, include only the requested fields.

## Finding a feature

The [wiki index](wiki/_Sidebar.md) lists the software guides. The [desktop guide](wiki/Ops-App.md) describes controls that require the running graphical session. The [console guide](wiki/Ops-Console.md) describes the terminal interface implemented by `ops_agent/`. For [media](wiki/Media-Player.md), [GPS](wiki/GPS.md), [LoRa](wiki/LoRa-Mesh.md) and [SDR](wiki/SDR.md), check installation and relevant rail state before interpreting an empty screen. Check the age of the last successful reading when reporting a position or board status.

Reading the guides and JSON reports does not require starting a second GUI or taking a radio away from the active interface. For an interactive action, identify the relevant control and its documented prerequisites. Agree any install, update, radio transmission, rail switch or interruption to the user's session separately. Keep operator-only features under the operator's control.

## AI Console and SSH

The Ops app has an AI Console tab, which can install Claude Code or Codex from the maker's own installer and start its sign-in. It runs the chosen CLI interactively in a pseudo-terminal using the desktop user account. The CLI manages its own session, permissions and authentication. External agents can use the existing SSH commands above for discovery and the controller's command-specific help for authorised headless operations. Settings > System exposes the OS SSH listener control.

## Standalone MCP adapter

There is no in-app MCP server. The separately launched adapter below offers read-only discovery over stdio; a typed in-app or shared headless MCP service is a future option.

On the device, run `python3 tools/aio-mcp.py` from this checkout. The server uses Python’s standard library and the installed `aiov2_ctl`. A client can also start the server over an existing SSH connection. For clients that use a JSON server configuration, replace the host alias and checkout path with your own:

```json
{
  "mcpServers": {
    "uconsole": {
      "command": "ssh",
      "args": ["-T", "-o", "BatchMode=yes", "MY-UCONSOLE", "python3 ~/aiov2_ctl-ace/tools/aio-mcp.py"]
    }
  }
}
```

Verify your SSH host key and key-based login first. SSH must carry clean standard input and output without a terminal or shell banner. Each connection starts a stdio session and exiting the client closes it. The server opens no listening port.

| MCP interface | Result |
|---|---|
| `board_status` | Rail states and power telemetry from the installed controller. |
| `feature_inventory` | Feature names, tiers, installation state, usability and hardware availability. |
| `update_channel` | Active branch and incoming updates. This read queries the configured Git remote. |
| `aio://docs/agent-guide` | This guide as a Markdown resource. |

| `aio://capabilities/v1` | Versioned JSON catalogue with local availability, documentation, identity, desktop and radio ownership. |

All three tools take zero arguments. The catalogue samples each source on request and reports individual read failures. Reading it includes the update-channel lookup, which can contact the configured remote. The checkout commit identifies the tree running the server. The SHA-256 identifies the installed controller independently. The catalogue includes no checkout paths, host names, network addresses, positions, peer names or media filenames.

Feature rows distinguish a missing installation, an unavailable feature, a powered-off rail and unknown state. LoRa lists the onboard rail separately because a USB mesh radio can work while that rail is off. The desktop and GPS/LoRa lease observations describe this user’s processes at the time of the read. A held lease identifies the interface holding it and does not imply a receiver has a fix or a working connection. `not_observed` means no matching process or lease was seen.

`surfaces` identifies where each feature is used. GUI-only features and operator actions are labelled as unsupported for MCP automation. For interactive work, follow the linked guide and leave the relevant controls with the operator.

## Current beta tools

Select beta and update with `aiov2_ctl --channel beta` followed by `aiov2_ctl --update` when the operator requests an update. Inspect the installed version and enabled features first.

The PyQt6 app's built-in panels follow `build_panel(win, Switch)`, returning the widget and lifecycle callbacks. Settings > Display switches between Pixel and Spectral using live style tokens. The SDR engine and decoder runners coordinate through a shared per-device lock. Radio transmission builders use the audited `txguard` path, with GUI previews and CLI dry runs by default.

The common sensing surface is Wi-Fi > Sense, including motion, CSI where supported and presence. SDR stations, Radio presets and Favourites use one preferences store. Survey and the headless wardrive command share a logger format and writer. Files and Media share a capture catalogue; Map and Offline maps use shared download controls.

The installed CLI provides per-command `--help` for `--decode`, `--record`, `--calibrate`, `--fm`, `--satpasses`, `--tiles`, `--gps-time`, `--webaccess`, `--mqtt`, `--meshcore`, `--transmit`, `--csi`, `--wardrive`, `--traffic`, `--ble-adv`, `--remote-id` and `--flock`. Some commands operate receivers, change device state or open network services. Inspect the command's help and relevant prerequisites before use.

Developers adding a tab or CLI command should follow the [design guide](DESIGN.md) and [plugin API](plugin-api.md), reusing the existing engines and shared stores.
