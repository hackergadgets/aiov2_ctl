# aiov2_ctl

Power, radio and field tools for the HackerGadgets AIO v2 board in the uConsole. The MIT-licensed project includes the `aiov2_ctl` command, a system tray controller, the full-screen PyQt6 Ops app and a terminal Ops console.

The app is receive-first. The onboard RTL-SDR is a receiver. The separate radio transmission tools use one gated, audited path through `ops_agent/txguard.py`. The Transmit tab previews a dry run. A real CLI send requires suitable transmit hardware, explicit `--yes` and a successful guard check. Ordinary mesh messaging and explicitly authorised network operations have their own controls.

Original code and AIO v2 hardware by **Vileer (Vileer / Hacker Gadgets)**, with subsequent MIT-licensed contributions.

## Features

- **Hardware and power:** control the GPS, LoRa, SDR and USB rails through `pinctrl` or gpiod, set boot states, view battery and power telemetry, run health checks and use the Power tab's optional iPhone USB charge control and Bluetooth tether keeper.
- **Radio:** spectrum and waterfall, tuning, demodulated audio, antenna aids, oscillator calibration, I/Q and audio recordings, FM Radio presets and satellite pass predictions. SDR, Radio and receiver backends coordinate access to the shared dongle.
- **Decoders:** operational cards for sensors, AIS, APRS, ADS-B, NAVTEX, HFDL, DAB and SAME; recording-based EPIRB and TETRA decoding; receive-only sub-GHz survey and saved remote classification. Other cards report tool readiness. External decoder tools and suitable antennas are needed.
- **Wi-Fi and Bluetooth:** Wi-Fi scans, channel survey, monitor-mode listening and one wardrive export system. Wi-Fi > Sense combines signal variation, supported CSI input and presence visualisations. Bluetooth scan rows include device names and decoded advertisements.
- **Network:** wired link status, authorised diagnostics, optional passive traffic monitoring and MQTT bridge status. Optional paired HTTPS web access serves read-only kit status.
- **GPS and maps:** position, tracks, cached maps, shared Map and Offline maps download controls, and optional GPS time discipline.
- **Mesh and companions:** Meshtastic, optional MeshCore, Flipper Zero and passive ESP32 Marauder scans.
- **Saved items and media:** one saved-items store for SDR stations, Radio presets and Favourites, and a shared capture catalogue for Files and Media. Local music and video, notes and capture management. A global now-playing drawer controls Media and FM Radio across tabs, with video picture-in-picture.
- **Desktop:** app launcher and apt/Flathub Store with Greenlight (Xbox cloud and home streaming), Moonlight, Steam and Steam Link suggestions, interactive terminal, AI Console for an installed Claude Code or Codex CLI, offline Wiki and IGA browser. Pixel and Spectral skins, optional depth controls, themed I/O edge glow, guided introduction and section tours, and a borderless status bar. Credits beside Help offers rolling credits on Play.
- **Performance:** cached theme assets and tab painting, deferred recolouring, cached decoder tool discovery and less idle work.

Availability depends on installed features, enabled settings, connected hardware and external tools. See the [Ops app guide](docs/wiki/Ops-App.md) and [wiki index](docs/wiki/_Sidebar.md) for controls and requirements.

## Install and update

Use a uConsole with the HackerGadgets **AIO v2** board, Debian or Raspberry Pi OS (Bookworm or Trixie), or a Debian-derived distribution such as Kali, Python 3.11 or later and either `pinctrl` or the supported gpiod tools. Kali maps to Debian 13 for Meshtastic packages. HackerGadgets-only packages are skipped when their repository is unavailable. The original AIO v1 has no supported GPIO profile. The tray needs a desktop with system tray support.

Install prerequisites through apt if needed, then run the installer as your normal desktop user:

```sh
curl -fsSLO https://raw.githubusercontent.com/AceMedia/aiov2_ctl/main/install.sh
sh install.sh
```

The installer uses a checkout (normally `~/aiov2_ctl-ace`) and asks for root when installing. The app and console run as your own user. A checkout is needed for the full app and automatic updates.

The features described here are on the beta channel. To select it and update:

```sh
aiov2_ctl --channel beta
aiov2_ctl --update
```

Stable follows main; beta follows beta. Updates show incoming changes and ask before installing, and preserve your installed feature selection. Use `aiov2_ctl --channel stable` to return to stable and `aiov2_ctl --channel --json` to inspect the current channel.

```sh
aiov2_ctl --features
aiov2_ctl --install --dry-run
aiov2_ctl --installer
```

The installer window is also available from the application menu or tray. Open **uConsole Ops** from the application menu for the full app. Use Settings > General > Display for Depth controls and Edge glow, or the section header **?** for a guided tour. Enable Apps in Settings > General to browse installed programs and the Store. The AI Console appears when Claude Code or Codex is on PATH at startup. See [Installation](docs/wiki/Installation.md), [Updates and Channels](docs/wiki/Updates-and-Channels.md) and [Uninstall](docs/wiki/Uninstall.md) for feature selection and maintenance.

### Install with pip

The controller, the Ops app and the Ops console are also published as the `aiov2-ctl` package on PyPI (and piwheels, for the Pi). pip installs only the Python side; the system step (apt packages, systemd units, udev and sudo rules, the `/usr/local/bin/aiov2_ctl` command, desktop files) is run afterwards by `aiov2-ctl-setup`, which hands over to the same installer as `install.sh`.

On the uConsole, keep Qt from apt and let the venv see it:

```sh
sudo apt install python3-venv python3-pyqt6
python3 -m venv --system-site-packages ~/.local/share/aiov2_ctl/venv
~/.local/share/aiov2_ctl/venv/bin/pip install aiov2-ctl
~/.local/share/aiov2_ctl/venv/bin/aiov2-ctl-setup            # or --dry-run to see the plan first
```

`sh install.sh --pip` does those four steps for you. Elsewhere, such as a desktop venv for trying the app, `pip install "aiov2-ctl[qt]"` brings PyQt6 from pip as well. The other extras are `radio` (Meshtastic, serial, MQTT and satellite libraries), `media` (tags and the terminal) and `all`.

The package installs these commands: `uconsole-ops` (the app, the same as `python3 -m ops_gui`), `uconsole-ops-console` (the console, the same as `ops.py`), `aiov2_ctl` and `aiov2-ctl` (the controller) and `aiov2-ctl-setup` (the system step; `--user-only` writes just the start-menu entries and fonts). A pip install has no checkout, so `aiov2_ctl --update` and the offline wiki are not available: upgrade with `pip install -U aiov2-ctl` and run `aiov2-ctl-setup` again.

## Command line

```sh
aiov2_ctl --status
aiov2_ctl --status --json
aiov2_ctl --doctor
aiov2_ctl --power
aiov2_ctl GPS on
aiov2_ctl --boot-rails-status
aiov2_ctl --gui
```

Use `aiov2_ctl --help` for the full command list. Each of the following commands has its own help, for example `aiov2_ctl --decode --help`.

| Commands | Purpose |
|---|---|
| `--decode` | Receive and classify a supported radio mode. |
| `--record`, `--calibrate`, `--fm` | Capture I/Q or audio, measure oscillator correction and listen to FM. |
| `--satpasses`, `--tiles`, `--gps-time` | Predict passes, manage offline tiles and work with GPS time. |
| `--webaccess`, `--mqtt`, `--meshcore` | Phone status access, MQTT bridge and MeshCore operations. |
| `--csi`, `--wardrive`, `--traffic` | CSI sensing, GPS-tagged survey logging and passive traffic summaries. |
| `--ble-adv`, `--remote-id`, `--flock` | Decode Bluetooth advertisements, receive drone Remote ID and classify possible Flock sightings. |
| `--transmit` | Build and validate frames or request a guarded send; defaults to a dry run. |

See [CLI Usage](docs/wiki/CLI-Usage.md) for rail, boot, power, companion and network commands. Stop other receiver applications before taking the SDR. Use active network checks only on networks you own or have permission to assess. Keep captures and logs private.

## Development

| Path | Purpose |
|---|---|
| `aiov2_ctl.py` | Controller, installer and CLI dispatch. |
| `ops_gui/` | PyQt6 app and panels. |
| `ops_agent/` | Shared engines, CLI handlers and terminal interface. |
| `ops.py` | Ops console entry point. |
| `tests/` | Tests for the controller, app and engines. |
| `docs/wiki/` | Guides also available from the in-app Wiki. |

See [Contributing](CONTRIBUTING.md), the [agent guide](docs/agent-guide.md), [plugin API](docs/plugin-api.md) and [design guide](docs/DESIGN.md).

```sh
python3 -m unittest discover -s tests
```

See [Changelog](CHANGELOG.md) for release history and [Credits](CREDITS.md) for contributors and upstream work.
