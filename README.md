# aiov2_ctl

[![Stable release](https://img.shields.io/github/v/release/hackergadgets/aiov2_ctl?style=flat-square&labelColor=20151f&label=stable&color=ff799e)](https://github.com/hackergadgets/aiov2_ctl/releases/latest)
[![Beta release](https://img.shields.io/github/v/release/hackergadgets/aiov2_ctl?include_prereleases&style=flat-square&labelColor=20151f&label=newest%20build&color=e95420)](https://github.com/hackergadgets/aiov2_ctl/releases)
[![Tests](https://github.com/hackergadgets/aiov2_ctl/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/hackergadgets/aiov2_ctl/actions/workflows/tests.yml)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-ff799e?style=flat-square&labelColor=20151f)](LICENSE)
[![Debian 12 and 13](https://img.shields.io/badge/Debian-12%20%7C%2013-ff799e?style=flat-square&labelColor=20151f&logo=debian&logoColor=white)](https://github.com/hackergadgets/aiov2_ctl/wiki/OS-Compatibility-&-Requirements)
[![Python 3.11 or later](https://img.shields.io/badge/Python-3.11%2B-ff799e?style=flat-square&labelColor=20151f&logo=python&logoColor=white)](https://github.com/hackergadgets/aiov2_ctl/wiki/OS-Compatibility-&-Requirements)
[![PyPI](https://img.shields.io/pypi/v/aiov2-ctl?style=flat-square&labelColor=20151f&label=PyPI&color=ff799e)](https://pypi.org/project/aiov2-ctl/)
[![Wiki](https://img.shields.io/badge/docs-wiki-ff799e?style=flat-square&labelColor=20151f)](https://github.com/hackergadgets/aiov2_ctl/wiki)
[![Testers wanted](https://img.shields.io/github/issues/hackergadgets/aiov2_ctl/help%20wanted?style=flat-square&labelColor=20151f&label=testers%20wanted&color=2fa866)](https://github.com/hackergadgets/aiov2_ctl/issues/11)

Power, radio and field tools for the HackerGadgets AIO v2 board in the uConsole. You get the `aiov2_ctl` command, a system tray controller, a full-screen app and a terminal console, and you choose how much of it to install. A good part of it also works [without the board](#without-the-aio-board).

**[Install](#install)** · **[Coming from an older version](#coming-from-an-older-version)** · **[Features](#features)** · **[Command line](#command-line)** · **[Wiki](https://github.com/hackergadgets/aiov2_ctl/wiki)** · **[Help and bug reports](#help-and-bug-reports)** · **[Development](#development)**

[![Updating from the original aiov2_ctl: one press in the tray, then the installer opens and you choose what to add](https://github.com/hackergadgets/aiov2_ctl/wiki/img/clips/upgrade.webp)](https://github.com/hackergadgets/aiov2_ctl/wiki/Installation#coming-from-the-original-aiov2_ctl)

*Updating from the original: one press in the tray, then you choose what to add.*

## Install

You need a uConsole, ideally with the HackerGadgets **AIO v2** board, running Debian or Raspberry Pi OS (Bookworm or Trixie) or a system based on Debian such as Kali, with Python 3.11 or later. Run this as your normal desktop user:

```sh
curl -fsSLO https://raw.githubusercontent.com/hackergadgets/aiov2_ctl/main/install.sh
sh install.sh
```

A list opens and you choose what to install. It then shows its plan and asks before it changes anything. Anything that downloads 100 MB or more asks a second time.

| You want | Run |
|---|---|
| To choose from the list | `sh install.sh` |
| The smallest install: the command line and rails only | `sh install.sh --only core` |
| The command line, rails and tray | `sh install.sh --only core,tray` |
| To see the plan and change nothing | `sh install.sh --dry-run` |
| To change what is installed later | `aiov2_ctl --installer` |
| To take it off again | See [Uninstall](https://github.com/hackergadgets/aiov2_ctl/wiki/Uninstall) |

The installer keeps a checkout, normally in `~/aiov2_ctl-ace`, and asks for root only when it installs. The app and console run as your own user. Open **uConsole Ops** from the application menu for the full app, and press **?** in a section header for a guided tour. The full guide, with pictures, is [Installation](https://github.com/hackergadgets/aiov2_ctl/wiki/Installation).

The power rails need `pinctrl` or the supported gpiod tools. The GPIO map is for the AIO v2 only: the original AIO v1 has no supported profile, so check the board revision before you use the rail controls. [OS Compatibility and Requirements](https://github.com/hackergadgets/aiov2_ctl/wiki/OS-Compatibility-&-Requirements) has the details, Kali's included.

### Update

```sh
aiov2_ctl --update
```

Updates show what is coming, ask first, check a release against its own checksums, and keep the features you chose. The tray and the app offer them too.

| Channel | Branch | For | Switch to it |
|---|---|---|---|
| **Stable** | `main` | Most people. This is what you get above | `aiov2_ctl --channel stable` |
| **Beta** | `beta` | Changes first, with less testing behind them | `aiov2_ctl --channel beta` |

`aiov2_ctl --channel` says which one you are on. See [Updates and Channels](https://github.com/hackergadgets/aiov2_ctl/wiki/Updates-and-Channels).

### Coming from an older version

**From the original HackerGadgets version**

1. Press **Update available** in its tray once. A terminal opens, downloads this version and closes, and then nothing seems to happen.
2. Open **AIO v2 Controller** from the menu, or log in again. The installer opens with only what you already had ticked.
3. Leave it as it is, or tick more, then press **Next** and **Install**. Nothing is installed until then, and closing the window changes nothing.

Your rails on boot, Meshtastic at boot and login entry are kept. In a terminal or over SSH, `aiov2_ctl --finish-update` shows the same list. See [the full steps](https://github.com/hackergadgets/aiov2_ctl/wiki/Installation#coming-from-the-original-aiov2_ctl).

**From the AceMedia fork, `AceMedia/aiov2_ctl`:** the histories differ, so an update cannot move you across. Download `install.sh` again as shown above, then make a new checkout with it:

```sh
AIOV2_DIR=~/aiov2_ctl-main sh install.sh
```

See [Moving over from the fork](https://github.com/hackergadgets/aiov2_ctl/wiki/Updates-and-Channels#moving-over-from-the-fork).

## Features

Everything past the command line is optional, and what you see depends on the features you installed, your settings, your hardware and any outside tools. **Help > What works on my kit**, or `aiov2_ctl --what-works`, lists each feature as ready, only bench tested, still to set up, or missing a part. Bench tested means it has been tried with recordings or pretend devices, and not yet with a real signal or device on a uConsole. Nothing is switched on to look.

| Area | What it does | Read more |
|---|---|---|
| **Hardware and power** | Switch the GPS, LoRa, SDR and USB rails and set how they boot. Battery and power readings, health checks, iPhone USB charge control and a Bluetooth tether keeper | [Power & Telemetry](https://github.com/hackergadgets/aiov2_ctl/wiki/Power-&-Telemetry), [Power Tools](https://github.com/hackergadgets/aiov2_ctl/wiki/Power-Tools), [Health Check](https://github.com/hackergadgets/aiov2_ctl/wiki/Health-Check) |
| **Radio** | Spectrum and waterfall, tuning, audio, antenna aids, calibration, I/Q and audio recordings, a retro FM radio and satellite passes. Everything that uses the shared receiver takes turns | [SDR](https://github.com/hackergadgets/aiov2_ctl/wiki/SDR), [Radio](https://github.com/hackergadgets/aiov2_ctl/wiki/Radio), [Satellites](https://github.com/hackergadgets/aiov2_ctl/wiki/Satellites), [Occupancy](https://github.com/hackergadgets/aiov2_ctl/wiki/Occupancy) |
| **Decoders** | Sensors, AIS, APRS, ADS-B, NAVTEX, HFDL, DAB and SAME, EPIRB and TETRA from recordings, and a receive-only sub-GHz survey. These need outside programs and suitable antennas | [Decoders](https://github.com/hackergadgets/aiov2_ctl/wiki/Decoders) |
| **Wi-Fi and Bluetooth** | Scans, a channel survey, monitor-mode listening, one wardrive export, signal sensing and decoded Bluetooth advertisements | [Wi-Fi and Bluetooth](https://github.com/hackergadgets/aiov2_ctl/wiki/Wi-Fi-and-Bluetooth) |
| **Network** | Wired link status, diagnostics on networks you may test, passive traffic monitoring, an MQTT bridge and paired HTTPS access from a phone | [Network Assessment](https://github.com/hackergadgets/aiov2_ctl/wiki/Network-Assessment), [Web Access](https://github.com/hackergadgets/aiov2_ctl/wiki/Web-Access) |
| **GPS and maps** | Position, tracks, cached maps, saved areas for offline use and GPS time | [GPS](https://github.com/hackergadgets/aiov2_ctl/wiki/GPS), [Offline Maps](https://github.com/hackergadgets/aiov2_ctl/wiki/Offline-Maps), [Comms Plan](https://github.com/hackergadgets/aiov2_ctl/wiki/Comms-Plan) |
| **Mesh and companions** | Meshtastic, MeshCore, Flipper Zero and passive ESP32 Marauder scans | [LoRa Mesh](https://github.com/hackergadgets/aiov2_ctl/wiki/LoRa-Mesh), [MeshCore](https://github.com/hackergadgets/aiov2_ctl/wiki/MeshCore), [Companion Devices](https://github.com/hackergadgets/aiov2_ctl/wiki/Companion-Devices) |
| **Media and saved items** | Music and video, notes and captures, one store for stations and favourites, and a now-playing drawer on every tab | [Media Player](https://github.com/hackergadgets/aiov2_ctl/wiki/Media-Player), [Saved Items](https://github.com/hackergadgets/aiov2_ctl/wiki/Saved-Items) |
| **Desktop** | App launcher and store, terminal, an AI Console for Claude Code or Codex, open windows, Steam Link and the IGA browser | [Ops App](https://github.com/hackergadgets/aiov2_ctl/wiki/Ops-App), [Applications](https://github.com/hackergadgets/aiov2_ctl/wiki/Applications), [Open Windows](https://github.com/hackergadgets/aiov2_ctl/wiki/Open-Windows), [Steam Link](https://github.com/hackergadgets/aiov2_ctl/wiki/Steam-Link), [IGA Browser](https://github.com/hackergadgets/aiov2_ctl/wiki/IGA-Browser), [Ghost Hunt](https://github.com/hackergadgets/aiov2_ctl/wiki/Ghost-Hunt) for fun |
| **Assistants and reading** | [Squelch](#squelch), [Together, Library and a local encyclopedia](#together-library-and-the-local-encyclopedia) | [Squelch](https://github.com/hackergadgets/aiov2_ctl/wiki/Squelch), [Together](https://github.com/hackergadgets/aiov2_ctl/wiki/Together), [Library](https://github.com/hackergadgets/aiov2_ctl/wiki/Library) |
| **Looks** | Pixel and Spectral skins, edge glow, screensavers, and depth controls, which are off until you turn them on | [Spectral Skin](https://github.com/hackergadgets/aiov2_ctl/wiki/Spectral-Skin), [Settings](https://github.com/hackergadgets/aiov2_ctl/wiki/Settings) |
| **Tray and console** | The rails from the taskbar, and the same tools in a terminal | [GUI](https://github.com/hackergadgets/aiov2_ctl/wiki/GUI), [Ops Console](https://github.com/hackergadgets/aiov2_ctl/wiki/Ops-Console) |

### Squelch

Squelch is a small pixel face you can talk or type to. He opens tabs, tunes the SDR, plays radio stations and your own music, and can hold a conversation. He is off until you turn on **Show Squelch** in Settings > Accessibility. The microphone listens only after you ask it to, and speech is turned into text on the uConsole.

- Talk to him hands free, press a key to start and stop, or hold one with push to talk. **Settings > Audio** has the microphone, the output and their levels.
- He has a choice of voices. The usual one is offline, and others are downloaded only when you ask.
- Fixed rules answer common requests offline.
- **Local AI** is an optional model that runs on the uConsole, with no account and no internet. It is a download of about 1.2 GB and needs 4 GB of memory.
- **Claude** and **Codex** can answer the rest once you have signed in to one. Your words then go over the internet to that company, and Squelch asks before the first time.

You choose what the assistants can read. Every source on the uConsole, from the battery to your saved places, has one switch for Local AI and one for Claude and Codex. Anything private starts off. When an assistant wants a source that is off, the screen asks you: once, always or no. Squelch cannot transmit, and switching a power rail always asks you first. See [Squelch, Voice and Dictation](https://github.com/hackergadgets/aiov2_ctl/wiki/Squelch).

### Together, Library and the local encyclopedia

- **Together** is an optional tab for Shane's site [to.gether.earth](https://to.gether.earth): look up and compare places, see their weather, daylight and local time, and find radio stations and KiwiSDR receivers near them.
- **The local encyclopedia** remembers what you open there, so it can be read and searched later with no network. You can save a place for good, and add its Wikipedia summary.
- **Library** reads your own PDF, EPUB, text, Markdown and Kiwix books with no network, and opens each one where you left it.

See [Together](https://github.com/hackergadgets/aiov2_ctl/wiki/Together) and [Library](https://github.com/hackergadgets/aiov2_ctl/wiki/Library).

### Extras from other people

Some programs the app can use have other licences or come from other package sources, so we cannot ship them. The last step of the installer window, **Extras**, lists them: Kismet, the Kiwix reader, newer decoder programs and more, with who makes each, its licence and where it comes from. Nothing is ticked for you, and you see the exact commands before anything runs. From a terminal, use `aiov2_ctl --extras`. See [Installation](https://github.com/hackergadgets/aiov2_ctl/wiki/Installation#extras-from-other-people).

### Without the AIO board

You do not need the board for the app itself. On a plain uConsole the desktop side works: Media, Terminal, Apps, Files, Library, Together, Squelch, the AI Console, the wiki and more. Plug in a USB RTL-SDR and the SDR tab appears too. The GPS and LoRa tabs, and the power rail switches, are for the board. See [Without the AIO Board](https://github.com/hackergadgets/aiov2_ctl/wiki/Without-the-AIO-Board).

### Receiving and sending

The app is receive-first. The onboard RTL-SDR is a receiver. The separate radio transmission tools use one gated, audited path through `ops_agent/txguard.py`. The kit has no transmit radio of its own. The Transmit tab previews frames without sending them, and its HAM key works only with a transmit radio added, a callsign set and **Allow sending** on. A real CLI send requires suitable transmit hardware, explicit `--yes` and a successful guard check. Ordinary mesh messaging and explicitly authorised network operations have their own controls. See [Transmit](https://github.com/hackergadgets/aiov2_ctl/wiki/Transmit).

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
| `--lorawan` | Read the open headers of LoRaWAN frames on the LoRa radio. Receive only. Pauses Meshtastic with `--yes` and starts it again after. |
| `--transmit` | Build and validate frames or request a guarded send; defaults to a dry run. |

The controller discovers battery and mains supplies by their sysfs type, preferring the original battery when present. To choose them yourself, see [Board and power supply selection](#board-and-power-supply-selection). The confirmed GPIO mapping remains AIO v2; revised board pins require confirmation.

Run `aiov2_ctl --version` for the version, the release it came from and the SHA-256 fingerprint of the running controller. Stable and beta update checks prefer the newest reachable channel release tag (`vX.Y.Z` or `vX.Y.Z-beta.N` respectively), falling back to the branch head when that channel has no releases unless signed updates are required. Signed mode requires a signed annotated release tag and a signed commit.

See [CLI Usage](https://github.com/hackergadgets/aiov2_ctl/wiki/CLI-Usage) for rail, boot, power, companion and network commands. Stop other receiver applications before taking the SDR. Use active network checks only on networks you own or have permission to assess. Keep captures and logs private.

## Help and bug reports

- **Looking for something?** The [wiki](https://github.com/hackergadgets/aiov2_ctl/wiki) covers every tab, setting and command. The app carries the same pages, so you can read them with no network.
- **Something not working?** Try [Common Fixes](https://github.com/hackergadgets/aiov2_ctl/wiki/Common-Fixes) and [Troubleshooting](https://github.com/hackergadgets/aiov2_ctl/wiki/Troubleshooting), or run `aiov2_ctl --doctor`.
- **Found a bug?** [Open an issue](https://github.com/hackergadgets/aiov2_ctl/issues). The app prepares a report for you in **Settings > Debug**. See [Reporting Problems](https://github.com/hackergadgets/aiov2_ctl/wiki/Reporting-Problems).
- **Got a uConsole?** [Tell us how it runs on your kit](https://github.com/hackergadgets/aiov2_ctl/issues/11). [Help Test](https://github.com/hackergadgets/aiov2_ctl/wiki/Help-Test) lists what we most need tried.

### Desktop troubleshooting

- If PyQt6 is installed through apt but cannot be imported, check `which python3`. The PyGPSClient installer may put its virtualenv first on PATH. The tray retries with system Python automatically.
- On GNOME (including Ubuntu 24.04), install `gnome-shell-extension-appindicator` through apt, enable it in GNOME Extensions and sign out and back in if needed. Without a tray, the controller opens a fallback window. You can also launch **uConsole Ops** from the application menu.

## Development

| Path | Purpose |
|---|---|
| `aio_controller/` | Controller source modules and install assets. |
| `aiov2_ctl.py` | Generated standalone controller for downloads, installs and rollback. |
| `ops_gui/` | PyQt6 app and panels. |
| `ops_agent/` | Shared engines, CLI handlers and terminal interface. |
| `ops.py` | Ops console entry point. |
| `tests/` | Tests for the controller, app and engines. |
| `docs/wiki/` | Guides also available from the in-app Wiki. |

Work goes into `dev`, then to `beta` for people who want it early, and on to `main` once it is confirmed. See [Contributing](CONTRIBUTING.md), the [agent guide](docs/agent-guide.md), [plugin API](docs/plugin-api.md) and [design guide](docs/DESIGN.md).

```sh
python3 tools/build_controller.py  # after editing aio_controller/, include the rebuilt script in the same change
python3 -m unittest discover -s tests
```

### Install with pip

The package is on PyPI as [`aiov2-ctl`](https://pypi.org/project/aiov2-ctl/).
`sh install.sh --pip` puts it in a virtual environment of its own and then runs
its setup. It is updated less often than the checkout, which we recommend for most people.

To try a wheel of your own, build it with `python3 -m build` on a machine with
the Python build tools. From the source folder, use a virtual environment to
install the result.

```sh
python3 -m venv --system-site-packages ~/.local/share/aiov2_ctl/venv
. ~/.local/share/aiov2_ctl/venv/bin/activate
python -m pip install dist/aiov2_ctl-*.whl
aiov2-ctl-setup --dry-run
```

The venv can use Debian's PyQt6. For a separate desktop environment the
`qt` extra supplies PyQt6, and `browser` also supplies Qt WebEngine. Other
extras are `radio`, `media` and `all`. The commands are `aiov2_ctl`,
`aiov2-ctl`, `uconsole-ops`, `uconsole-ops-console` and `aiov2-ctl-setup`.

Run `aiov2-ctl-setup --user-only` for just the menu entries and fonts.
The system setup runs the standalone controller from the wheel with sudo
and isolated system Python, so use only a wheel you trust. Review the plan
first. Set `AIOV2_PIP_SPEC` to the absolute wheel path for `sh install.sh --pip`.
Use pip to update this installation. The Git updater, bundled offline wiki
and checkout-based installation steps require a full checkout.

### Board and power supply selection

The controller defaults to the original AIO v2 GPIO mapping. The system
configuration at `/usr/local/share/aiov2_ctl/config.json` accepts an optional
`"board_profile": "v2"` setting. The revised board profile and internal USB-C
rail still require a confirmed pinout before they can be enabled.

Battery and charger entries are discovered by their sysfs supply type.
If several supplies exist, the same system configuration can specify
`"battery_supply": "driver-battery"` and `"ac_supply": "driver-charger"`
using the actual entry names in `/sys/class/power_supply`. A supply marked
`scope=Device` belongs to a peripheral. The controller excludes it even if
named explicitly, and ignores batteries marked `present=0`. Older drivers
without those attributes remain supported. Without overrides,
the legacy battery is preferred when present and all detected mains and USB
chargers are checked. The input current limit comes from the first online
charger with a readable, non-negative limit, in sysfs name order. If none
reports a limit, it is shown as unavailable.

`--status` (including JSON) and `--measure` report the Pi firmware's
current and since-boot under-voltage flags when available. `--measure` checks
the original rail state and checks again after sampling the opposite state,
before restoring the rail. The since-boot flag is sticky, so a flag already
present before a measurement cannot be attributed to the rail being measured.

## Credits and licence

Original code and AIO v2 hardware by **Vileer (Vileer / Hacker Gadgets)**, with contributions from Shane Rounce, Jing Dong and others. [Credits](CREDITS.md) names everyone, and the upstream work this builds on. The [Changelog](CHANGELOG.md) has the release history.

Released under the [MIT licence](LICENSE).
