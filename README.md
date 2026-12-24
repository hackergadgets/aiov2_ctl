# aiov2_ctl

Power, radio and field tools for the HackerGadgets AIO v2 board in the uConsole. A good part of it also works [without the board](#without-the-aio-board). The MIT-licensed project includes the `aiov2_ctl` command, a system tray controller, the full-screen PyQt6 Ops app and a terminal Ops console.

The app is receive-first. The onboard RTL-SDR is a receiver. The separate radio transmission tools use one gated, audited path through `ops_agent/txguard.py`. The kit has no transmit radio of its own. The Transmit tab previews frames without sending them, and its HAM key works only with a transmit radio added, a callsign set and **Allow sending** on. A real CLI send requires suitable transmit hardware, explicit `--yes` and a successful guard check. Ordinary mesh messaging and explicitly authorised network operations have their own controls.

Original code and AIO v2 hardware by **Vileer (Vileer / Hacker Gadgets)**, with subsequent MIT-licensed contributions.

Already have an older version? See [Coming from an older version](#coming-from-an-older-version).

## Features

- **Hardware and power:** control the GPS, LoRa, SDR and USB rails through `pinctrl` or gpiod, set boot states, view battery and power telemetry, run health checks and use the Power tab's optional iPhone USB charge control and Bluetooth tether keeper.
- **Radio:** spectrum and waterfall, tuning, demodulated audio, antenna aids, oscillator calibration, I/Q and audio recordings, FM Radio presets and satellite pass predictions. SDR, Radio and receiver backends coordinate access to the shared dongle.
- **Decoders:** operational cards for sensors, AIS, APRS, ADS-B, NAVTEX, HFDL, DAB and SAME; recording-based EPIRB and TETRA decoding; receive-only sub-GHz survey and saved remote classification. Other cards report tool readiness. External decoder tools and suitable antennas are needed.
- **Wi-Fi and Bluetooth:** Wi-Fi scans, channel survey, monitor-mode listening and one wardrive export system. Wi-Fi > Sense combines signal variation, supported CSI input and presence visualisations. Bluetooth scan rows include device names and decoded advertisements.
- **Network:** wired link status, authorised diagnostics, optional passive traffic monitoring and MQTT bridge status. Optional paired HTTPS web access serves read-only kit status.
- **GPS and maps:** position, tracks, cached maps, saving map areas for offline use from the Map tab, and optional GPS time discipline.
- **Mesh and companions:** Meshtastic, optional MeshCore, Flipper Zero and passive ESP32 Marauder scans.
- **Saved items and media:** one saved-items store for SDR stations, Radio presets and Favourites, and a shared capture catalogue for Files and Media. Local music and video, notes and capture management. A global now-playing drawer controls Media and FM Radio across tabs, with video picture-in-picture.
- **Desktop:** app launcher and apt/Flathub Store with Greenlight (Xbox cloud and home streaming), Moonlight, Steam and Steam Link suggestions, interactive terminal, an AI Console that installs, signs in to and runs Claude Code or Codex, offline Wiki and IGA browser. Pixel and Spectral skins, optional depth controls, themed I/O edge glow, guided introduction and section tours, and a borderless status bar. Credits beside Help offers rolling credits on Play.
- **Assistants and reading:** [Squelch](#squelch), a face you can talk or type to, [Together and a local encyclopedia](#together-library-and-the-local-encyclopedia), and an offline Library for PDF, EPUB, text, Markdown and Kiwix books.
- **Performance:** cached theme assets and tab painting, deferred recolouring, cached decoder tool discovery and less idle work.

### Squelch

Squelch is a small pixel face you can talk or type to. He opens tabs, tunes the SDR, plays radio stations and your own music, and can hold a conversation. He is off until you turn on **Show Squelch** in Settings > Accessibility. The microphone listens only after you ask it to, and speech is turned into text on the uConsole.

- Talk to him hands free, press a key to start and stop, or hold one with push to talk. **Settings > Audio** has the microphone, the output and their levels.
- He has a choice of voices. The usual one is offline, and others are downloaded only when you ask.
- Fixed rules answer common requests offline.
- **Local AI** is an optional model that runs on the uConsole, with no account and no internet. It is a download of about 1.2 GB and needs 4 GB of memory.
- **Claude** and **Codex** can answer the rest once you have signed in to one. Your words then go over the internet to that company, and Squelch asks before the first time.

You choose what the assistants can read. Every source on the uConsole, from the battery to your saved places, has one switch for Local AI and one for Claude and Codex. Anything private starts off. When an assistant wants a source that is off, the screen asks you: once, always or no. Squelch cannot transmit, and switching a power rail always asks you first. See [Squelch, Voice and Dictation](docs/wiki/Squelch.md).

### Together, Library and the local encyclopedia

- **Together** is an optional tab for my site [to.gether.earth](https://to.gether.earth): look up and compare places, see their weather, daylight and local time, and find radio stations and KiwiSDR receivers near them.
- **The local encyclopedia** remembers what you open there, so it can be read and searched later with no network. You can save a place for good, and add its Wikipedia summary.
- **Library** reads your own PDF, EPUB, text, Markdown and Kiwix books with no network, and opens each one where you left it.

See [Together](docs/wiki/Together.md) and [Library](docs/wiki/Library.md).

### Extras from other people

Some programs the app can use have other licences or come from other package sources, so I cannot ship them. The last step of the installer window, **Extras**, lists them: Kismet, the Kiwix reader, newer decoder programs and more, with who makes each, its licence and where it comes from. Nothing is ticked for you, and you see the exact commands before anything runs. From a terminal, use `aiov2_ctl --extras`. See [Installation](docs/wiki/Installation.md#extras-from-other-people).

### What works on my kit

**Help > What works on my kit**, or `aiov2_ctl --what-works`, lists each feature as ready, only bench tested, still to set up, or missing a part. Bench tested means it has been tried with recordings or pretend devices, and not yet with a real signal or device on a uConsole. Nothing is switched on to look.

### Without the AIO board

You do not need the board for the app itself. On a plain uConsole the desktop side works: Media, Terminal, Apps, Files, Library, Together, Squelch, the AI Console, the wiki and more. Plug in a USB RTL-SDR and the SDR tab appears too. The GPS and LoRa tabs, and the power rail switches, are for the board. See [Without the AIO Board](docs/wiki/Without-the-AIO-Board.md).

Availability depends on installed features, enabled settings, connected hardware and external tools. See the [Ops app guide](docs/wiki/Ops-App.md) and [wiki index](docs/wiki/_Sidebar.md) for controls and requirements.

## Install and update

Use a uConsole, ideally with the HackerGadgets **AIO v2** board, running Debian or Raspberry Pi OS (Bookworm or Trixie) or a Debian-derived distribution such as Kali. You need Python 3.11 or later, and either `pinctrl` or the supported gpiod tools for the power rails. Kali maps to Debian 13 for Meshtastic packages. HackerGadgets-only packages are skipped when their repository is unavailable. The GPIO map is specific to AIO v2. The original AIO v1 has no supported GPIO profile. Check the board revision before using the rail controls.

Install prerequisites through apt if needed, then run the installer as your normal desktop user:

```sh
curl -fsSLO https://raw.githubusercontent.com/hackergadgets/aiov2_ctl/main/install.sh
sh install.sh
```

The installer uses a checkout (normally `~/aiov2_ctl-ace`) and asks for root when installing. The app and console run as your own user. A checkout is needed for the full app and automatic updates.

It shows its plan and asks before it changes anything. A first run selects most features. Use `sh install.sh --pick` to choose them yourself. For the smallest install, `sh install.sh --only core` is the command line and rails only, and `sh install.sh --only core,tray` adds the tray. Anything that downloads 100 MB or more asks a second time.

To update later:

```sh
aiov2_ctl --update
```

Updates show incoming changes and ask before installing, and preserve your installed feature selection.

There are two channels. **Stable** follows the `main` branch, which is what the command above installs. **Beta** follows the `beta` branch, where changes arrive first and are less tested. `aiov2_ctl --channel beta` switches to beta, `aiov2_ctl --channel stable` goes back, and `aiov2_ctl --channel` says which one you are on. The third branch, `dev`, is for development and is never offered in the app.

```sh
aiov2_ctl --features
aiov2_ctl --install --dry-run
aiov2_ctl --installer
```

The installer window is also available from the application menu or tray. Open **uConsole Ops** from the application menu for the full app. Use Settings > General > Display for Depth controls and Edge glow, or the section header **?** for a guided tour. Enable Apps in Settings > General to browse installed programs and the Store. The AI Console tab is always there. With neither Claude Code nor Codex installed, it is where you install one. Every setting is listed in [Settings](docs/wiki/Settings.md). See [Installation](docs/wiki/Installation.md), [Updates and Channels](docs/wiki/Updates-and-Channels.md) and [Uninstall](docs/wiki/Uninstall.md) for feature selection and maintenance.

### Coming from an older version

**From the original HackerGadgets version:** press Update once in its tray. A terminal opens, downloads this version and closes, and then nothing seems to happen. Open **AIO v2 Controller** from the menu, or log in again, and the installer opens with only what you already had ticked. Everything else is optional, the Ops app included. Leave it as it is to update only what you had, or tick more, then press **Next** and **Install**. Nothing is installed until then, and closing the window changes nothing. Your rails on boot, Meshtastic at boot and login entry are kept. In a terminal or over SSH, `aiov2_ctl --update` finishes with only what the original had. See [the full steps](docs/wiki/Installation.md#coming-from-the-original-aiov2_ctl).

**From my fork, `AceMedia/aiov2_ctl`:** the histories differ, so an update cannot move you across. Download `install.sh` again as shown at the top of this section, then make a new checkout with it:

```sh
AIOV2_DIR=~/aiov2_ctl-main sh install.sh
```

See [Moving over from the fork](docs/wiki/Updates-and-Channels.md#moving-over-from-the-fork).

### Desktop troubleshooting

- If PyQt6 is installed through apt but cannot be imported, check `which python3`. The PyGPSClient installer may put its virtualenv first on PATH. The tray retries with system Python automatically.
- On GNOME (including Ubuntu 24.04), install `gnome-shell-extension-appindicator` through apt, enable it in GNOME Extensions and sign out and back in if needed. Without a tray, the controller opens a fallback window. You can also launch **uConsole Ops** from the application menu.

### Install with pip

The package is on PyPI as [`aiov2-ctl`](https://pypi.org/project/aiov2-ctl/).
`sh install.sh --pip` puts it in a virtual environment of its own and then runs
its setup. It is updated less often than the checkout, which I recommend for most people.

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

See [CLI Usage](docs/wiki/CLI-Usage.md) for rail, boot, power, companion and network commands. Stop other receiver applications before taking the SDR. Use active network checks only on networks you own or have permission to assess. Keep captures and logs private.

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

Bug reports go to [the issues on my fork](https://github.com/AceMedia/aiov2_ctl/issues) for now. The app prepares one for you in Settings > Debug.

See [Contributing](CONTRIBUTING.md), the [agent guide](docs/agent-guide.md), [plugin API](docs/plugin-api.md) and [design guide](docs/DESIGN.md).

```sh
python3 tools/build_controller.py  # after editing aio_controller/, include the rebuilt script in the same change
python3 -m unittest discover -s tests
```

See [Changelog](CHANGELOG.md) for release history and [Credits](CREDITS.md) for contributors and upstream work.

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
