# AIO v2 uConsole - agentic and MCP assessment

**19 December 2026 | Local source review**

## Executive assessment

Vileer (Vileer / Hacker Gadgets) created the original code and AIO v2 hardware. AIO already has the foundations of an SSH-operated instrument. Its standalone MCP discovery adapter exposes three read-only tools and a versioned capability resource. There is no in-app MCP server. A shared headless or in-app MCP service is a future option. The controller has a substantially broader headless interface, including structured diagnostics, radio decoding, recording, calibration, sensing, map downloads and guarded administrative operations. Much of that work shares the actual engines used by the Ops desktop and terminal console. The next significant improvement is to connect these existing surfaces through a common typed operation catalogue and reliable session owner. The main shortcomings are incomplete capability coverage, inconsistent output and error contracts, foreground-only operations, incomplete MQTT integration and limited coordination with an active desktop. SSH stdio is already a practical transport for external AI agents and carries no additional listening port.

This review concerns the local source tree. Installed packages, permissions and hardware behaviour on a particular uConsole need independent verification. No device connection or RF operation was performed.

## 1. Existing architecture and agentic character

| Layer | Role | Remote suitability |
|---|---|---|
| `aiov2_ctl.py` | Installed board controller, telemetry, GPIO, feature installer/updater, system diagnostics, network and companion operations; delegates specialist commands | Strong for bounded SSH commands; mixed legacy contracts |
| `ops_agent/` | Python engines for SDR, GPS, mesh, decoders, capture, sensing, protocol bridges, storage and the interactive terminal UI | Substantial reusable logic; requires an explicit lifecycle for live engines |
| `ops_gui/` | PyQt6 desktop app, panels, preferences, discovery, reports, radio coordination | Rich operator controls; display/event loop needed for live widget actions |
| `tools/aio-mcp.py` | External AI client discovery adapter | Ready for read-only SSH stdio |
| `tools/aio_capabilities.py` | Capability, identity and ownership observations | Useful v1 discovery foundation |

The name `ops_agent` describes operational engines and the terminal UI. There is no general autonomous LLM planner, tool-execution loop or conversational agent service in that package. A specialised AI integration exists in `ops_gui/claude_assist.py`: opt-in Ask Claude for a defensive Wi-Fi drill-down, using a whitelist of dossier fields, the owner's API key and an external Anthropic request. It returns explanatory text. It has no MCP client, arbitrary command interface or device-control tool loop. It could remain a useful specialised reasoning feature while external agents operate the broader system.

The AI Console tab is always there. With neither Claude Code nor Codex installed, it offers to install one. Start a CLI from its card to launch an interactive pseudo-terminal session as the desktop user. The CLI handles its own authentication, permissions, tool execution and MCP configuration. Stop ends the session. External agents can use the controller over authorised SSH, subject to command prerequisites and hardware ownership.

The architectural seams are already helpful. `ops_gui/registry.py`, `docs/plugin-api.md` and `docs/DESIGN.md` describe panel registration and lifecycle callbacks. `ops_agent/cli_*.py` reuse engines and stores instead of scripting GUI clicks. Examples include the SDR/decoder lock, shared recorder/media store, GPS and satellite prediction, survey logger, map cache and transmit guard. These are the natural integration points for typed external operations.

## 2. Standalone MCP discovery adapter

Source: `tools/aio-mcp.py:1-170`, `tools/aio_capabilities.py`, `docs/agent-guide.md`, `llms.txt`, `tests/test_mcp_system.py`.

### Protocol and transport

A small standard-library Python JSON-RPC 2.0 server reads newline-delimited messages from stdin and writes one JSON response per line to stdout, flushing each reply. It supports protocol versions 2025-11-25, 2025-06-18, 2025-03-26 and 2024-11-05. It advertises server name `aio-uconsole`, version 1.0, and tools/resources capabilities. Supported methods are `initialize`, `ping`, `tools/list`, `tools/call`, `resources/list` and `resources/read`. Notifications without IDs are ignored, including initialisation notifications. There is a 1 MiB input-line limit. Calls are synchronous; each invokes an installed controller command with a 45-second timeout and checked process exit. A catalogue request samples all three sequentially, so discovery can itself take considerable time.

There is no HTTP/SSE/Streamable HTTP or socket listener for MCP. Authentication and transport encryption are supplied by SSH; the server has no token exchange or application-level identity/role system. It runs with the SSH user's permissions and environment. The fixed command allowlist, empty input schemas, explicit URI allowlist and field projection form a genuine read-only surface. It cannot dispatch arbitrary shell commands or read arbitrary resource paths. An ordinary SSH account may independently have much broader permissions than this server.

### Complete current MCP catalogue

The table and the read-only description here cover the three discovery tools. The adapter now also has tools that use the running Ops app. They receive only, and the app asks on its screen before switching a rail. The [agent guide](agent-guide.md) lists them.

| Name / URI | Downstream implementation | Returned data |
|---|---|---|
| `board_status` | `aiov2_ctl --status --json` | rails, power, gauge_ignored, gauge_warning |
| `feature_inventory` | `aiov2_ctl --features --json` | version, unfinished and feature rows, projected to key/title/tier/installed/usable/hardware_found/hardware |
| `update_channel` | `aiov2_ctl --channel --json` | version, channel, branch, incoming, error; contacts configured Git remote |
| `aio://docs/agent-guide` | reads bundled Markdown | SSH instructions, prerequisites, guide references |
| `aio://capabilities/v1` | three tool reads plus catalogue functions | versioned JSON, availability, identity, session and tool definitions |

All tools take an empty object, carry `readOnlyHint: true` and return JSON serialised inside a text content block. A controller failure produces MCP `isError: true`; protocol/parameter failures produce JSON-RPC errors. The actual `tools/list` payload supplies input schemas but omits output schemas. The separate capability resource provides approximate output shapes. There is no `structuredContent`, native prompts catalogue, event subscription, async task protocol or direct GUI/ops_agent operation exposed. The three tools reach the controller's existing reporting paths, including indirect inventory/hardware checks and power telemetry; they do not tune, start decoding, switch rails, update, transmit or call a running Ops UI.

### Connecting now

Use the device owner's existing SSH host alias, ordinary user account, verified host key and key-based authentication. The checkout must exist on the device and its installed `aiov2_ctl` must be on the SSH PATH. The already-documented client configuration is:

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

For a custom client, launch that process and send each of the following messages on a separate line, waiting for replies after requests:

```json
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"remote-agent","version":"1"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
{"jsonrpc":"2.0","id":3,"method":"resources/list"}
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"board_status","arguments":{}}}
{"jsonrpc":"2.0","id":5,"method":"resources/read","params":{"uri":"aio://capabilities/v1"}}
```

Parse the outer JSON-RPC result, then parse the tool content text or JSON resource text. Keep stdout clean of shell banners and allocate no PTY. EOF ends the session. No local GUI is required.

### Documentation and installation

The README links the agent guide, `llms.txt` explicitly advertises MCP, and the guide contains the SSH client configuration and discovery catalogue. The CLI and console wiki cover the underlying interfaces. Normal `install.sh` retains a Git checkout (typically `~/aiov2_ctl-ace`) and installs the controller. Install metadata in `/usr/local/share/aiov2_ctl/install.json` records the checkout and installer identity. MCP is bundled as source in that checkout; there is no dedicated MCP install feature, independent installed executable, service, auto-start or client registration in the inspected installer. A single-file fallback install lacks the bundled server/engine files. Documentation and an available source entry point are already present, so improve distribution and discoverability of that entry point.

Existing `tests/test_mcp_system.py` covers handshake, tool/resource discovery, failed reads, capability distinctions, lease observations and rejection of arbitrary calls/resources. It also covers SSH service/socket activation logic in system settings. These are static observations of test coverage.

## 3. Capability manifest and discovery

`tools/aio_capabilities.py` supplies an explicit feature registry of 17 entries: core, tray, app, console, wiki, wikipics, ghost, browser, media, terminal, gps, mesh, sdr, adsb, listening, flipper and autostart. Each entry associates supported interfaces and a wiki guide. GPS, mesh, SDR/ADS-B and listening are mapped to GPS, LORA, SDR and USB rails respectively.

For each feature, `feature_rows()` merges the live controller inventory with rail state. Rows include id, title, surfaces, guide, installed, availability, required hardware, hardware detection, onboard rail and rail state. Availability can be `unknown`, `not_installed`, `rail_off`, `unavailable` or `ready`. Mesh has special handling because the onboard LoRa rail is separate from a USB device. Every listed feature has `automation: unsupported` today. The server also explicitly labels system settings, installation, rail changes and transmission operator-only.

Identity is obtained from the checkout Git commit and SHA-256 of the installed controller resolved via PATH, including whether it matches the current checkout controller file. This is valuable for partial updates, where a new checkout and old installed binary can otherwise yield contradictory answers. Commit identity alone cannot detect all working-tree modifications or verify that installed engines match the controller.

Session discovery uses /proc and the current UID. It matches GUI `python -m ops_gui` and console `ops.py` processes, and inspects advisory FLOCK write locks for GPS and LoRa in `/tmp/aiov2-radios-UID/`. It validates lock-file type and UID, returning GUI, console, other/unknown or not_observed ownership. These observations are separate from hardware status, and do not imply a usable fix, mesh connection or permission to take control. SDR, network, Flipper, external services and per-operation jobs are absent from ownership reporting.

`capability_report()` lives in the MCP server, calls all three tools, timestamps successful source reads, records individual errors and produces a version-1 result with tool input/output schema descriptions, network-use and freshness metadata. It contains no hostnames, paths, addresses or location by design (the guide describes this). The controller also has its own more extensive feature inventory and package/repair logic. The GUI uses its own panel registry, feature switches and tool index. The catalogue is currently consumed by MCP; the CLI and GUI do not use it as the authoritative operation registry. There is no existing `--capabilities --json` wrapper or unauthenticated network endpoint.

The key gap is semantic coverage: current rows describe installed features rather than individual executable operations. The CLI already exposes many automated operations, but the capability resource marks all feature automation unsupported and omits most newer optional functionality. This is accurate for MCP actuation but ambiguous for SSH consumers. Extend the existing catalogue with per-operation identifiers, transport/surface availability, argument and result schemas, access class, required dependencies, rail and lock requirements, settings gates, timeout, cancellation, network usage and side effects. Derive MCP and CLI help from those records where practical.

## 4. Complete headless controller surface

The following inventory follows `aiov2_ctl.py:16839-17145` (main dispatch), the controller's HELP_TEXT and individual handlers. Commands use the installed `aiov2_ctl` executable. JSON denotes supported successful outputs, with exceptions noted. Display-dependent launchers and foreground sessions are included for completeness.

### Diagnostics, configuration and maintenance

| Command / subcommands | Output and agent considerations |
|---|---|
| no arguments; `--help` / `-h` | Human-readable GPIO states/help |
| `--status [--json]` | Board/power object; fresh hardware read by default; `--max-age SECONDS` opts into reuse of the shared hardware snapshot (other consumers commonly use two seconds) |
| `--home [--json]` | Structured Home facts (rails, power, CPU, temperature, connectivity, GPS and observed services). Reuses GUI reporting code without opening Qt |
| `--battery [--json]` | Battery object, estimated runtime and rail draw |
| `--power-report [--json]` | CPU, thermal/throttling, battery, radio and service diagnostics |
| `--power`, `--watch` | Continuous human-readable power/rail monitoring, terminate to finish |
| `--battery-guard status/check [--json]; on/off; shed on/off; calibrate` | Read diagnostics have JSON; mutating actions and calibration need specific handling |
| `--brownout-check [--json]`; `--usb-rail-check [--json]` | Read-only diagnostics; USB rail marker clear/mark mutate configuration |
| `--doctor` | Text health checks, RTC, kernel, EEPROM, ALSA, storage, boot-rail journal, battery and groups/services. No JSON argument passed by dispatcher |
| `--fixes [--json]`, `--count`, `apply [--only NAME...] [--yes]` | Inventory of fixes and status; apply is privileged and confirmation-gated, with battery safeguards |
| `--crash list/show N/latest [--json]; clear --yes` | JSON list or redacted traceback object for reads; clear deletes reports/log/session data |
| `--report [--save FILE] [--issue-url]` | Redacted human-readable diagnostics report; optional save or prefilled issue URL |
| `--app status/restart/log [-n 200]` | Text; status/log can work without display. Restart spawns the GUI, discards child stdout/stderr and reports launch rather than readiness; requires valid desktop environment |
| `--power-profile status/performance/balanced/battery` | Text; changing runs privileged, lasts until reboot |
| `--power-auto status [--json]; on/off/apply/set battery=PROFILE charging=PROFILE` | Status structure, mutations text; automatic application runs while appropriate UI/tray runs |
| `--benchmark cpu/memory/disk/all/history [--json] [--dir FOLDER]` | Structured reports/history; actual benchmark consumes resources and records history |
| `--measure FEATURE [--seconds N] [--interval S] [--settle S]` | Text power-delta experiment, changes rail while measuring |
| `GPS\|LORA\|SDR\|USB on/off` | Hardware state changes, text; USB on guarded against brownout. Verify resulting status |
| `--boot-rail FEATURE on/off/status`; `--boot-rails-status`; `--apply-boot-rails` | Text, persistent boot settings or apply; privileged writes |
| `--mesh-on-boot [on/off/status]`; `--mesh-off-boot` | Text service/autostart configuration |
| `--boot-device status/sd/nvme/toggle` | Text EEPROM boot priority, privileged changes |
| `--sdr-recovery prestart/poststop/check`; `--fix-sdr`; `--sdr-biastee on/off/status`; `--wifi-monitor on/off/status` | Text hardware/service recovery and configuration, privilege and active owner matter |
| `--radio-silence on/off/status [--json]` | Radio shutdown and restore, status supports JSON; may disrupt SSH if using affected link |
| `--sync-rtc` | Privileged write of system time to RTC |
| `--features [--json]`; `packages [FEATURE] [--json]`; `update FEATURE [--yes]`; `refresh [--yes]` | Structured inventory/package reads; package update/refresh require privilege and may contact repositories |
| `--system-updates [--json]`; `apply [--full] [--on-battery] [--yes]` | Structured pending package read, privileged installs with battery policy |
| `--install [--pick] [--all/--only LIST/--without LIST] [--dry-run] [--yes]`; `--repair`; `--apply --keep LIST [--dry-run] [--yes]` | Installer plans and progress chiefly text; modifies system and features; interactive picker is unsuitable for non-PTY SSH |
| `--uninstall [--only LIST] [--packages] [--dry-run] [--yes]`; `--restore-previous` | Text privileged maintenance, confirmation and rollback prerequisites |
| `--channel [--json]`; `--channel stable/beta [--yes]` | Structured current channel/incoming updates; switching changes installed code and invokes installation |
| `--update [--yes]`; `--check-update`; `--update-install` | Text; update as ordinary user, fetch and confirmation, then privileged install. check-update interactive; update-install internal privileged stage |
| `--wiki-pictures`; `--add-apps`; `--remove-apps`; `--setup-sudoers [--remove]` | Feature/system maintenance, human output; sudoers changes are especially sensitive |
| `--gui`; `--installer`; `--autostart`; `--no-autostart` | GUI/tray and installer need desktop. Autostart writes login configuration |

Source handlers of particular relevance: `shared_status` and `status_max_age` (~2383), `doctor_command` (~7890), `_ops_agent_cli` (~8139), `home_command` (~8266), `app_command` (~8337), `features_command` (~10240), `channel_command` (~12813), `update_self` (~14288) and `power_auto_command` (~15610).

### Network, sensing and attached companions

| Command | Format and behaviour |
|---|---|
| `--wifi radios/scan [--iface IF] [--json] [--save]` | JSON radio/network inventory, optional capture |
| `--net status/neighbors/listen/sweep/ports [--json]` | Structured wired network observations; listen needs root; sweep/ports are active checks requiring explicit confirmation and local scope |
| `--assess posture/devices/link/explain [--json]` | Defensive assessment; devices --yes adds confirmed sweep/port checks; link samples selected BSSID |
| `--wifi-listen [--iface IF] [--channel N] [--seconds N] [--only MAC|-] [--restore] [--json]` | Passive monitor capture; root and interface ownership; streamed readings |
| `--wifi-survey [--iface IF] [--band 2g/5g/all] [--seconds N] [--pcap] [--json]` | Passive survey and optional packet capture; root/monitor ownership |
| `--bt-scan [--adapter hciN] [--seconds N] [--json]` | Passive BLE scan, privilege and adapter requirements; streamed observations |
| `--companions [--json]` | Detection of connected Flipper/ESP32 companions |
| `--flipper status [--json]; screen [--live] [--seconds N] [--png FILE]; info; ls; apps; open; put; get; mkdir; install; gpio list/read/set; clock [set --yes]` | USB serial CLI, explicit port possible. Status JSON, other operations predominantly text/binary file artifacts. Transfers restrict destinations and verify checksums; GPIO writes gated; screen live is interactive |
| `--marauder info/help/scan/list/channel/stop/modes [--json]` | Passive scanning and capture over USB serial; modes supports JSON, scan streams/saves; firmware commands restricted |
| `--wifi-active status [--json]; stop; <mode>` | Optional explicitly installed operator-only active assessment surface. Modes recon, handshake, pmkid, deauth, wps, evil-ap, eap; explicit target/authorisation and root protections; exclude from default autonomous access |

Source: controller handlers at ~3794, 4146, 4540, 4980, 5289, 5868, 6186, 15785 and 16536. For network monitors treat each command's stream semantics separately from a single JSON document, and avoid interface changes on the live SSH uplink.

### Specialist CLI engines

The controller imports the appropriate `ops_agent.cli_*` module and calls its main function with arguments; it searches alongside the controller and the recorded source/app directory. A lone-file install returns an error if the module is missing. The same ordinary SSH user's preferences, captures and device groups are important.

| Command | Engine and result |
|---|---|
| `--decode KIND [--seconds N] [--json]` | `cli_decode.py`: JSON array of received readings; 20 seconds default, 1-3600 whole seconds; shared per-device lock. Implemented live kinds: sensors (rtl_433), ais, aprs, adsb, rds, vor, navtex, hfdl, dab, same, epirb, morse, p25, subghz-survey. Registered fox-hunt, tetra and dmr return explicit unsupported batch errors (interactive bearing aid or recording-based decode required). An empty array can be a valid quiet receiver result. Several drivers use external executables and fixed default frequency choices |
| `--record [--iq/--audio] --mhz F [--seconds N] [--json]` | `cli_sdr.py`: I/Q default or audio recorded using shared SDR/recorder to media store, JSON metadata/path, default 10 seconds, max 3600. Results may be retrieved via SSH/SFTP |
| `--calibrate [--mhz F] [--json]` | Same engine, FM pilot ppm measurement (98 MHz default), persists correction; JSON old/new measurement |
| `--fm --mhz F [--seconds N] [--json]` | FM receive/audio, station, radiotext, signal dB in JSON; default 15 seconds, max 3600. Audio on the device depends on available audio stack; station telemetry can be returned remotely |
| `--satpasses [--hours N] [--json]` | `cli_geo.py`: GPS fix and satellite pass predictions, JSON; default 24 hours, max 168, may require orbital data/network |
| `--tiles status/download --bbox W,S,E,N [--zoom A-B] [--json]` | Shared offline tile cache, structured coverage/download result; respects provider policy, default zoom 10-15 |
| `--gps-time [--apply] [--json]` | Chrony synchronisation status; apply writes GPS configuration with privileges |
| `--webaccess start/stop/status [--window SECS] [--json]` | `cli_link.py`: foreground read-only phone service, status and output limitations below |
| `--mqtt start/stop/status/set [--host H --port P --topic T --username U --password PW] [--json]` | Configured broker settings and connection check, masked password in report; persistent publisher needs further integration |
| `--meshcore engine meshtastic/meshcore/off; status [--json]` | Shared MeshSwitch; start MeshCore holds foreground until stopped, sending stays disabled. Meshtastic service switching and radio ownership can change |
| `--csi check/status/run [--minutes N] [--json]` | `cli_sense.py`: supported CSI hardware/driver check, state or bounded capture; run requires sudoers rule |
| `--wardrive [--ble/--wifi] [--seconds N] [--json]` | One passive scanner (default Wi-Fi); shared survey writer and GPS, WiGLE CSV and result metadata |
| `--traffic --iface IF --subnet CIDR [--authorise CIDR] [--seconds N] [--json]` | Passive capture of authorised own-network traffic, structured capture state |
| `--ble-adv [--seconds N] [--json]` | BLE advertisement classifications array |
| `--remote-id [--seconds N] [--json]` | Receives drone Remote ID BLE broadcasts, record array |
| `--flock [--ble/--wifi] [--seconds N] [--json]` | Watches camera signature indications, default both sources, JSON hits |
| `--transmit fm/fsk/afsk/rds/signalling/remote [mode args] [--callsign CS] [--gain G] [--json]` | `cli_tx.py`: dry run by default, --yes required for real send and --dry-run prevails. Shared txguard/backend. Mode-specific previews and outcome object. Keep real transmission outside baseline autonomy |

### Agent usability and reliability

The newer modules use `cli_common.py` for help layout, flag/duration parsing and usage errors. Most accept --json after the specific command and print a single structured result on success. Decode, link and sensing have useful differentiated exit codes (0 success, 2 usage, 3 missing tool, 4 busy, 5 operation error in decode/link; inspect each sensing handler for semantics). SDR, geo and transmit use 0 success, 2 usage and 1 operational failure, often printing failure text to stdout by default. Legacy commands vary between text reports, streamed readings, explicit return codes and implicit success. JSON is a successful-output mode rather than a consistent request and response envelope. A failed hardware availability check, an empty set of observations, a refused action and a failed SSH subprocess should be distinguished.

Bounded commands are convenient for stateless agents, although device and process cleanup and duration limits need to be verified for failure and disconnect. Long-running commands can wait for Ctrl-C, and sudo or confirmation prompts can stall noninteractive execution. Some controller reads contact networks; --channel can return a JSON error field while the process itself succeeds. Always interpret command-specific result and exit status together.

The SDR lock shared by SDR/decoder engines prevents silent competition for the receiver; locks and busy errors are valuable existing primitives. GUI and console have shared GPS/LoRa leases and a private handoff protocol. Install/update uses checkout and privileged install locks with consistent acquisition ordering, plus staged update/install and trust checks. These mechanisms cover different scopes, and a GUI lease is not a universal remote-operation lock. Cross-surface contention, stale state, task interruption, process-local stop commands and privileged identity changes remain operational concerns. Reuse these existing locks and expose their status instead of introducing incompatible remote locks.

## 5. Other remote-control surfaces

### SSH and the console

The documented approach is SSH as the same ordinary user as the desktop. For simple discovery, for example:

```sh
ssh -T -o BatchMode=yes MY-UCONSOLE 'aiov2_ctl --status --json'
ssh -T -o BatchMode=yes MY-UCONSOLE 'aiov2_ctl --home --json'
ssh -T -o BatchMode=yes MY-UCONSOLE 'aiov2_ctl --features --json'
```

These are example commands, not performed during the review. The device settings implementation `ops_gui/system_settings.py` handles OpenSSH service/socket activation. No bespoke SSH server is needed. Group membership, hardware rail states, tools, same-user stores and narrowly scoped sudo permissions are prerequisites. Use noninteractive SSH and explicit timeouts when orchestrating bounded operations. Do not take over the radio without coordination or assume a failed SSH connection means a command did not execute.

The terminal UI (`ops.py` -> `ops_agent/main.py`, `ui.py`) can run on an SSH PTY, with `--no-prompts` to keep existing rail states on entry and exit. It offers live GPS, SDR, LoRa, Flipper, Wi-Fi and status controls. Its key-driven interactive text interface is useful for a human fallback. An agent would need a PTY and terminal parsing; it is a poor stable API. It takes leases and must not compete with the running GUI. GUI-to-console handoff is designed for the desktop, including terminal launch and readiness exchange. An unattended SSH session should not automatically invoke that path.

The GUI and tray need a graphical desktop, Qt and access to the actual session's DISPLAY or WAYLAND_DISPLAY and runtime environment. Merely reaching the machine over SSH is insufficient to restart the right desktop successfully. Some modules are importable without Qt and are already used in CLI reporting. The single-instance Qt socket allows the same user to raise the existing window; it is not a general RPC service. Avoid spawning a second GUI or trying to synthesise clicks for operations that already have backend methods.

### Phone web access

`ops_agent/webaccess.py`, `ops_gui/webaccess_panel.py`, `cli_link.py`, `docs/wiki/Web-Access.md`.

Opt-in, fail-closed read-only HTTPS on selected adapter addresses, default port 8443. Ethernet/Bluetooth link are default, Wi-Fi must be selected; virtual, monitor and loopback interfaces are excluded. The default access window is 30 minutes, capped at 12 hours. It provides a phone page and `GET /api/status` for battery, rails, GPS and recent decoder events, sanitised through known fields. Pairing uses a six-digit short-lived code; `POST /pair/start` and `/pair/finish` issue a device cookie. Password login uses `POST /login`, PBKDF2 hashes, constant-time verification and retry limits. Cookie is HttpOnly/SameSite Strict and Secure under HTTPS. TLS uses a local CA and selected-address certificates, with a certificate download/trust flow. Pairing and password login are the only POST operations; there are no hardware action endpoints.

An authorised agent could use an HTTPS client with validated CA, paired cookie and password for JSON status. The existing MCP status tool over SSH is considerably easier for a trusted SSH agent. The phone API is useful for a secondary read-only observer.

Critical CLI lifecycle issues directly visible in `run_webaccess()`: the foreground start collects URL/code, waits until the window closes, closes the listener and only then returns those details to main for printing. An SSH agent therefore cannot use that emitted code during the active session without another pairing mechanism. Status and stop instantiate fresh process-local WebAccess objects; they cannot observe or terminate a separate running GUI/CLI listener. Status reports idle and stop reports off based on their own instance. Fix these using real session ownership and immediate readiness signalling.

### Rig control

`ops_agent/rigctld.py`, `ops_gui/sdr_extras.py:173+`, `ops_gui/sdr_panel.py:4938+`.

A Hamlib rigctld-compatible text TCP subset with default 127.0.0.1:4532 (Gqrx-compatible port 7356 also defined). It is off until explicitly started, GUI setting `sdr_rigctl` turns it on and port is configurable. The SDR panel creates RigctlServer with RigBridge, queues operations from the network thread into the Qt thread and refreshes receiver snapshots. The server limits concurrent clients to four and serialises backend calls.

Supported reads/setters include f/F frequency, m/M mode/passband, l levels (strength, raw strength, squelch, AF, RF), L SQL/AF, u/U RECORD/RDS/DSP, p RDS PI/PS/radiotext, status and state probes (dump_state, chk_vfo, powerstat and related compatibility commands), q disconnect. The module accepts long aliases and returns Hamlib text and RPRT status codes. Backend callbacks determine what is actually available; an acknowledgement from the queue should be followed by readback when tuning. There is no PTT/transmit support and no protocol TLS or client authentication.

An agent can connect through an authorised SSH tunnel to the loopback listener when the GUI has enabled it:

```sh
ssh -N -L 14532:127.0.0.1:4532 MY-UCONSOLE
```

Use a Hamlib NET rigctl-compatible client or send text requests to localhost:14532. For example `f` reads the receiver frequency and `m` reads mode/passband. The tunnel preserves the existing loopback exposure. This already enables remote cooperation with the live GUI receiver, without a second SDR engine. The generic RigctlServer is screen-independent but the current production backend is integrated into the SDR panel; no headless rigctl controller start command or service is wired in main dispatch.

### MQTT / Home Assistant

`ops_agent/mqtt_bridge.py`, `cli_link.py:318+`, `ops_gui/settings_sections.py`, `ops_gui/net_panel.py`.

The bridge implements outbound MQTT 3.1.1 publish-only telemetry, using paho-mqtt if available or a built-in TCP client. It handles CONNECT, QoS 0 PUBLISH, keepalive and disconnect. Home Assistant discovery config, state and retained availability use configurable prefixes and client ID. Supported sources are battery, rails, GPS, 433 MHz sensors and mesh nodes, with independent allow switches all off by default. GPS coordinates need a further opt-in. There is no subscription or remote command channel. Config is stored atomically in `~/.config/ops-agent/mqtt_bridge.json` with mode 0600, broker username/password and default port 1883. No TLS transport setup is implemented in either client. Password is masked on CLI status, though supplying it on a command line has process/history exposure.

The bridge engine has publish methods and tests, and GUI settings/readout exist. Repository-wide call-site inspection found no production caller of publish_battery, publish_rails, publish_gps, publish_sensor433 or publish_mesh_node outside the bridge itself. The CLI start saves enabled=true, starts a bridge to test broker connectivity, stops it and returns; it can leave enabled=true after a failed connection. Stop saves false and attempts an offline announcement through its own temporary bridge. The GUI flag and store enabled value are separate. Therefore persistent telemetry integration is incomplete in this checkout despite the engine, GUI settings and CLI presence. Agents can in principle subscribe to a properly connected broker; confirm a running publisher and actual freshness first. Finish the lifecycle and source wiring before adding command topics.

### Other sockets, services and artifacts

- GPS engine `ops_agent/gps.py` uses gpsd TCP, and Home uses localhost:2947. Existing gpsd JSON can be a useful position read when the service is active and access is authorised. Observe leases and service configuration; do not start a second serial owner.
- Meshtastic service/engine and MeshCore libraries manage their own radio links. These are valuable native integrations; no unified remotely callable mesh snapshot/send API is exposed by MCP.
- DAB's welle-cli web endpoint is local-only on port 7979 and used internally for multiplex JSON/slideshow. Other decoder programs have their own process-specific interfaces. These are implementation dependencies rather than a documented general AIO API.
- `ops_agent/handoff.py` is a private AF_UNIX readiness/ownership exchange with protected endpoint, peer credential validation, ticket and bounded handshake. It coordinates actual cleanup before releasing GPS/LoRa leases and recovers ownership on failure. This is a useful design precedent for shared local service control.
- `ops_gui/single_instance.py` is a per-user Qt local socket for raising the primary window. Other Qt local sockets handle desktop saver or browser-window lifecycle. No generic operation dispatch exists on them.
- CSI uses sockets and privileged programs internally. They do not constitute a general external tool server.
- Captures, recordings, survey CSV, crash reports and preference/history stores support SSH/SFTP-based retrieval. Use existing capture catalogue and documented artifact paths, with relative IDs and privacy-aware export in any future API.

## 6. Ranked recommendations

### P0 - Make existing discovery accurate and machine-actionable

1. Promote `aio_capabilities.py` to the shared operation catalogue. Keep the versioned MCP resource and extend it; add a controller `--capabilities --json` entry point using the same implementation. Include exact command signatures, schemas, defaults/limits, side effects, privilege requirements, availability, lock owner, display dependency, flags and whether the operation is offered via MCP or SSH. Include newer commands and optional engines. Preserve current v1 compatibility or version the extended contract. Integrate with the existing CLI common help and GUI tool index where appropriate.
2. Make MCP output truly structured using `outputSchema` and `structuredContent` for clients that support them, retaining text for existing clients. Add explicit timestamps/source freshness and a standard error shape. Separate cheap local discovery from Git remote checks (an opt-in network probe or cached result). Detect dirty checkout and installed engine revision as well as controller SHA. Add per-feature probe states for installed/dependency/permission/rail/lease/active session.
3. Document and package the existing MCP entry point predictably (for example an installed user-level launcher resolved to the recorded checkout). Add an SSH setup and troubleshooting section with PATH, metadata, permissions, headless examples and a generated catalogue. Keep stdio as default; HTTP transport would add complexity without solving the initial SSH use case. Extend current MCP tests for schema validation, malformed/oversize requests, subprocess stdout purity and partial timeout/error reporting.

**Acceptance:** A newly connected agent can discover exactly which operations it may call locally or over SSH, tell a missing dependency from a busy radio or disabled feature, and identify the running installed revision without opening the GUI.

### P0 - Standardise CLI contracts and non-interactive behaviour

4. Extend `cli_common.py` across legacy commands. Implement uniform JSON for doctor, app status/log, boot rails, radio/recovery status, report, profile and maintenance plan/result. Keep human output as the default and maintain compatibility with existing JSON consumers. Define stable error codes for invalid args, missing dependencies, busy, permission denied, confirmation required, timeout, cancelled, partial success and unavailable. Ensure JSON mode keeps diagnostic logs on stderr and structured failure data machine readable.
5. Formalise bounded execution and cancellation: explicit maximum runtimes, exit status, cleanup in finally/signal handling, no password prompts under noninteractive mode, graceful cancellation on SSH disconnect according to operation policy. Prefer sudo -n for agent-approved privileged paths. Distinguish successful empty capture from receiver unavailability. Document complete JSON vs NDJSON/stream output.
6. Make state-changing results report observed final state, whether anything changed and whether a task was only queued. For example app restart should verify launch readiness; update should expose incoming plan, commit identity, phases and rollback state while preserving existing update locking and trust checks. Make dry-run and confirmation semantics consistent.

**Acceptance:** A caller can parse every supported noninteractive command without screen scraping, receives a machine-readable failure for a busy receiver, and can retry a state-changing action without ambiguity.

### P1 - Add a stable headless session owner and cooperative GUI access

7. Build a same-user service (for example a systemd user unit with a protected Unix socket) on top of `ops_agent` engines. Use existing SDR device locks, GPS/LoRa leases, handoff and cleanup conventions. Expose job lifecycle start/status/cancel/results, ownership, progress, timestamps, bounded retention and artifact IDs. Allow intentional jobs to survive an SSH reconnect with explicit expiry. Use peer credentials and a restrictive socket directory. Keep existing one-shot commands viable for simple operations.
8. Introduce an explicit GUI cooperation path. An agent can either ask the active owner for an operation/readback on its engine thread or receive a busy response with the owner identified. Never silently steal live radios. Reuse RigBridge/queue and handoff patterns. Make rigctl optionally run under the headless owner using the same backend interface, preserving loopback defaults.
9. Fix web access readiness/status/stop using the actual service instance. Emit readiness and approved pairing details while the window is open via a suitable private channel, make status inspect the active listener and expiry, and make stop reach that owner. Preserve adapter restrictions, TLS and pairing/security controls. Configure service lifetime explicitly.
10. Complete MQTT publisher lifecycle using the existing engine and real telemetry feeds, unified settings gates, per-device identities, timestamps, reconnect/backoff, retained offline/LWT and TLS support. Prefer credentials via protected store/stdin. Keep publish-only and source/privacy gates. Provide an independent broker connectivity test and an actual running-state query.

**Acceptance:** Start a receive-only capture from SSH, close the client, reconnect to the same job, retrieve progress/artifacts, cancel safely and confirm ownership is released; repeat while GUI has the receiver and observe an explicit cooperative result or busy response.

### P1 - Consider a shared headless or in-app MCP service

11. As a future option, build typed MCP adapters over the shared catalogue and existing CLI/engine API. Decide whether to extend the standalone discovery adapter or expose operations through a shared headless owner usable by the app. There is currently no in-app MCP service. First tranche: home/battery/doctor/crash summaries, app and service status, boot-rail and lock status, GPS fix and receiver snapshots, local cache and capture catalogue. Next tranche: bounded authorised decode, FM tune/metadata, recordings, satellite passes, passive sensing and tile downloads. For longer operations return a job ID and state, expose polling/cancellation and selected artifact metadata rather than large binary content. Keep existing three discovery tools and resources.
12. Distinguish observational, resource-consuming and state-changing operations in the catalogue and policy. Use narrow typed arguments, validated limits and fixed backend calls. Allow only operator-approved actions by configuration. Default to ordinary-user receive-only scope and keep real RF transmit, active Wi-Fi, installation, permission changes, boot device and destructive actions operator-controlled. Existing txguard and confirmation gates remain applicable through every entry point. Add audit records of caller/operation, requested parameters with secrets redacted, outcome, job ID and session ownership.

**Acceptance:** Through one SSH stdio MCP connection a client can discover, request and consume a bounded receive-only operation, poll the job if needed, understand a busy/permission result and retrieve the artifact. No arbitrary shell tool is necessary.

### P2 - Deployment, access control and device verification

13. Treat SSH as the primary authentication boundary. For MCP-only accounts, provide a documented restricted key/forced-command or equivalent narrowly scoped launcher, disable unnecessary forwarding in that profile, and separate broader operator SSH access. Scope privileges per action, avoid running MCP as root and avoid blanket passwordless sudo. If additional network MCP is later justified, use a protected local endpoint or TLS with explicit authentication, authorisation, rate limiting and per-device audit. Keep the phone and MQTT surfaces independently constrained.
14. Test a real uConsole over SSH in a controlled receive-only session: ordinary-user tools/status, missing module/install, rail off, external USB, GUI busy, SDR lock, GPS/LoRa lease, timeout, cancellation, reconnect, crash recovery, malformed inputs, failed broker and expired web pairing. Compare GUI state with API readbacks, capture output and verify no unintended rail/service change. Test on the actual installed stable and beta channels separately and confirm installed hash/commit. Exercise administrative changes under explicit operator approval.

## 7. Immediate practical operating model

Today an external agent can use the standalone MCP adapter for read-only inventory and status discovery and SSH commands for explicitly scoped headless work. A local operator can launch Claude Code or Codex in AI Console when its CLI is installed. For example, first establish the installed channel and controller identity, read rails and features, inspect relevant ownership, then select a bounded command supported by the installed version. Prefer passive reads and existing live engine interfaces. When a capture is requested, check prerequisites and busy state, run it with a bounded duration and parse its JSON result. Fetch files via the same authenticated SSH connection if needed. For live GUI tuning use its existing loopback rigctl listener through SSH when explicitly enabled. Leave GUI-only features to the current desktop operator.

This model already provides useful agentic operation and can be extended without replacing existing engines. The principal design decision is to make the same operation contracts available from CLI, MCP and a future live session owner, retaining their existing hardware safeguards and explicit action boundaries.

## Source index

All source references are relative to the reviewed repository.

- `tools/aio-mcp.py`, `tools/aio_capabilities.py`, `tests/test_mcp_system.py`, `llms.txt`, `docs/agent-guide.md`, `README.md`, `install.sh`.
- `aiov2_ctl.py` main dispatch, HELP_TEXT, controller handlers and installer metadata.
- `ops_agent/cli_common.py`, `cli_decode.py`, `cli_sdr.py`, `cli_geo.py`, `cli_link.py`, `cli_sense.py`, `cli_tx.py`.
- `ops_agent/handoff.py`, `sdr.py`, `sensors433.py`, `gps.py`, `lora.py`, `meshcore_engine.py`, `txguard.py`, `main.py`, `ui.py`, `rigctld.py`, `webaccess.py`, `mqtt_bridge.py`, `dab.py`.
- `ops_gui/app.py`, `registry.py`, `single_instance.py`, `sdr_extras.py`, `sdr_panel.py`, `webaccess_panel.py`, `net_panel.py`, `settings_sections.py`, `system_settings.py`, `claude_assist.py`, `ai_console.py`, `terminal.py`, `tool_index.py`, `reports.py`.
- `docs/wiki/CLI-Usage.md`, `Ops-Console.md`, `Ops-App.md`, `Web-Access.md`, `docs/DESIGN.md`, `docs/plugin-api.md`.
