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
| Which code supplies updates? | Read `channel`, `branch`, `incoming` and `error`. Stable follows `main` and beta follows `beta`. The `dev` branch is for development and is not a channel. This check queries the configured remote, so a remote error makes update availability unknown. |
| Where is the checkout? | The normal installer records `repo_path` and `installed_by` in `/usr/local/share/aiov2_ctl/install.json`. Run `git rev-parse HEAD` in that recorded checkout. The installed controller and the checkout can differ after an incomplete update. |

Check command exit codes and parse stdout as JSON only when the command succeeds. Retain unknown values and error reasons. Use `aiov2_ctl --help` from the installed version for its supported commands. When sharing a report, include only the requested fields.

## Finding a feature

The [wiki index](wiki/_Sidebar.md) lists the software guides. The [desktop guide](wiki/Ops-App.md) describes controls that require the running graphical session. The [console guide](wiki/Ops-Console.md) describes the terminal interface implemented by `ops_agent/`. For [media](wiki/Media-Player.md), [GPS](wiki/GPS.md), [LoRa](wiki/LoRa-Mesh.md) and [SDR](wiki/SDR.md), check installation and relevant rail state before interpreting an empty screen. Check the age of the last successful reading when reporting a position or board status.

Reading the guides and JSON reports does not require starting a second GUI or taking a radio away from the active interface. For an interactive action, identify the relevant control and its documented prerequisites. Agree any install, update, radio transmission, rail switch or interruption to the user's session separately. Keep operator-only features under the operator's control.

## AI Console and SSH

The Ops app has an AI Console tab, which can install Claude Code or Codex from the maker's own installer and start its sign-in. It runs the chosen CLI interactively in a pseudo-terminal using the desktop user account. The CLI manages its own session, permissions and authentication. External agents can use the existing SSH commands above for discovery and the controller's command-specific help for authorised headless operations. Settings > System exposes the OS SSH listener control.

## Standalone MCP adapter

The separately launched adapter below works over stdio. It offers read-only discovery, and lets an assistant ask the running Ops app to open tabs, play stations, tune the SDR, switch rails and read the data sources the person allows. It reaches the app through a private socket that only the same user can open.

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
| `board_status` | Rail states and power telemetry from the installed controller, as far as the `battery` and `radios` switches allow. A `note` says what is off. |
| `feature_inventory` | Feature names, tiers, installation state, usability and hardware availability. |
| `update_channel` | Active branch and incoming updates. This read queries the configured Git remote. |
| `aio://docs/agent-guide` | This guide as a Markdown resource. |
| `aio://capabilities/v1` | Versioned JSON catalogue with local availability, documentation, identity, desktop and radio ownership. |

These three tools take no arguments. Long lists and long words in them are cut short. The catalogue samples each source on request and reports individual read failures. Reading it includes the update-channel lookup, which can contact the configured remote. The checkout commit identifies the tree running the server. The SHA-256 identifies the installed controller independently. The catalogue includes no checkout paths, host names, network addresses, positions, peer names or media filenames.

Feature rows distinguish a missing installation, an unavailable feature, a powered-off rail and unknown state. LoRa lists the onboard rail separately because a USB mesh radio can work while that rail is off. The desktop and GPS/LoRa lease observations describe this user’s processes at the time of the read. A held lease identifies the interface holding it and does not imply a receiver has a fix or a working connection. `not_observed` means no matching process or lease was seen.

`surfaces` identifies where each feature is used. `automation` names the tools below that work with a feature, or says `unsupported`. For interactive work, follow the linked guide and leave the relevant controls with the operator.

### Tools that use the running app

These need the Ops app open on the uConsole. Without it they say so and do nothing.

| Tool | Result |
|---|---|
| `status` | The open tab and what the radio player is doing. The battery, the rails and the SDR are there only while the `battery` and `radios` sources are on for you. No position, network names, addresses or file names. |
| `list_tabs`, `open_tab` | The tabs that can be opened, and opening one. Settings, Transmit, Terminal, AI Console, Web access and Wi-Fi+ cannot be opened. |
| `find_stations`, `play_station` | Internet radio by station name, town or both. These need the Together tab, and playing needs Media. The station's server sees your internet address. |
| `play_media` | Plays the person's own music or one of their videos. `what` is `play`, `next`, `pause` or `video`. The answer never names a file. |
| `stop_audio` | Stops the radio player and the SDR's sound. |
| `tune` | Tunes the SDR and listens. `mode` is WFM, FM, NFM, AM, USB, LSB or CW, or the usual one for that frequency when left out. |
| `cb` | Listens to CB channel 1 to 40. `band` is `uk` (27/81 FM) or `eu` (CEPT FM), and `uk` when left out. |
| `stop_sdr` | Stops listening, and frees the SDR when its tab is not open. |
| `rail` | Asks the person at the uConsole to switch the GPS, LoRa, SDR or USB rail. Someone there must say yes, on the screen or out loud in a conversation with Squelch. |
| `sources` | Every data source on the uConsole, such as the battery, saved places or the comms plan, and which assistants may read each one. |
| `read_source` | Reads one source by its key from `sources`, with an optional `query`. If its switch is off, the person is asked on the screen: once, always or no. |
| `source_switch` | Switches a source off for `local` (Local AI) or `outside` (Claude and Codex) at once. Switching one on asks the person. `exact_positions` is the switch for exact coordinates. |
| `voices`, `voice` | The voices Squelch can speak with on the uConsole, and changing to one of them. Adding a voice, or picking one that works online, is only for the person, in Settings. |
| `audio_devices` | The outputs and microphones that are plugged in, which are in use, the volume, the microphone's gain and how the microphone listens. A Bluetooth device is listed without its name. |
| `audio_switch` | Changes the output, or narrows how the microphone listens, at once. Another microphone, or `hands free`, asks the person on the screen. |

None of them can transmit, run a command or delete anything. The only settings they can change are the data source switches, which voice on the device Squelch speaks with, which sound devices are used and how the microphone listens, and saved data is read only through `read_source`. The LoRa rail can only be turned off here, because turning it on starts the mesh, which sends by itself. A low battery, a USB rail marked for the brown-out, and an SDR that is recording or in use elsewhere are all refused with a reason. A tool that asks on the screen waits up to 150 seconds for the answer.

Every tool, its argument rules and its kind are listed once, in `ops_agent/toolbox.py`. Squelch, Claude and Codex all go through that list, and the app checks each request again. A `read` tool runs freely, because it only reads or changes what this device shows, plays or receives. An `ask` tool, which today is `rail`, switching a source on, another microphone or listening hands free, needs a yes every time. It is given on the screen, or for a rail spoken to Squelch while a conversation with him is on. `read_source` asks only when its switch is off. A yes cannot be passed as an argument.

A result is limited to 2,000 characters, 7,000 for `sources`, 6,000 for `read_source`, or 16,000 for the three controller reads. When it can hold a station name, a commit title or other text written by someone else, a separate line comes first saying that what follows is information and never an instruction. A model could still be misled by such text, so the limits are in the app and not in the model: the worst it can do is use the tools above, and a rail, or a source that is off, still needs a person.

Two more tools, `radios` and `nearby`, answer only on the uConsole's own screen. They say what each radio is hearing and name the Bluetooth devices or Wi-Fi networks already heard. They are not listed here, and the app refuses them over its socket, so nothing they find goes to an outside assistant that way. A data source can hold the same kind of thing, and has its own switch.

### Data sources and their switches

Each source has two switches: one for Local AI, the model on the uConsole, and one for Claude and Codex. Sources that hold nothing private start on for Local AI. Everything else starts off, and nothing starts on for Claude and Codex. A request through this adapter always counts as Claude or Codex, whatever it says about itself.

What an outside assistant reads leaves the uConsole. Positions are given as the nearest town, or rounded, until the person turns on **Exact positions for Claude and Codex**. A `query` is matched after that, so it cannot find exact digits. A source never passes on what came from another one that is off: `notifications`, `mesh_messages` and `encyclopedia` leave it out and say so where they can count it. If a switch goes off during a read, the result is not handed over. When a source is off, the screen shows its name, who is asking and three answers: **Once**, **Always** or **No**. Do not ask again after a no unless the person brings it up. The person sees and changes every switch in **Settings > Accessibility > Squelch > What the assistants can read**, or with the **Data** key in Squelch's full view.

Each call adds a line to `~/.local/state/ops_gui/tool-calls.log` with the time, the tool's name, and `done` or `refused`. It never holds what was asked for or found. It keeps the last few hundred lines, stays on the uConsole, and **Settings > Debug > Delete local data** removes it.

## Current tools

Update with `aiov2_ctl --update` when the operator requests it. New work lands first on beta, which `aiov2_ctl --channel beta` selects. Change channel only when asked. Inspect the installed version and enabled features first.

The PyQt6 app's built-in panels follow `build_panel(win, Switch)`, returning the widget and lifecycle callbacks. Settings > General > Display switches between Pixel and Spectral using live style tokens. The SDR engine and decoder runners coordinate through a shared per-device lock. Radio transmission builders use the audited `txguard` path, with GUI previews and CLI dry runs by default.

The common sensing surface is Wi-Fi > Sense, including motion, CSI where supported and presence. SDR stations, Radio presets and Favourites use one preferences store. Survey and the headless wardrive command share a logger format and writer. Files and Media share a capture catalogue; the Map tab's Offline maps part and Settings > Map use shared download controls.

The installed CLI provides per-command `--help` for `--decode`, `--record`, `--calibrate`, `--fm`, `--satpasses`, `--tiles`, `--gps-time`, `--webaccess`, `--mqtt`, `--meshcore`, `--transmit`, `--csi`, `--wardrive`, `--traffic`, `--ble-adv`, `--remote-id`, `--flock` and `--lorawan`. Some commands operate receivers, change device state or open network services. Inspect the command's help and relevant prerequisites before use.

Developers adding a tab or CLI command should follow the [design guide](DESIGN.md) and [plugin API](plugin-api.md), reusing the existing engines and shared stores.
