# aiov2_ctl

**aiov2_ctl** is a system-level control and telemetry tool for the  **HackerGadgets uConsole AIO v2 Upgrade Kit**.

It provides:
- GPIO power control (GPS, LoRa, SDR, USB), now and at boot
- Battery-first power telemetry (hardware truth source)
- Live power monitoring and delta measurement
- A lightweight system tray GUI
- An installer you can read before it runs: in a terminal, as a picker, or as a window, with an uninstall that removes only what it added
- Updates on a stable or a beta channel
- The uConsole Ops app: a full-screen window for rails, vitals, radios and settings, and the Ops console for the terminal
- Passive Wi-Fi and Bluetooth listening, and read-mostly tools for a Flipper Zero or ESP32 Marauder board
- A read-only health check for the uConsole (`--doctor`)
- Turnkey setup for common radio and GNSS applications, and an apt and Flathub Store for optional desktop apps
- Pixel and Spectral skins with optional depth controls and I/O edge glow, guided section tours and cross-tab media playback
- An interactive AI Console that can install, sign in to and run Claude Code or Codex
- [Squelch](Squelch), a small face you can talk or type to, with a choice of voices, dictation and tests read aloud
- Receive-only [decoders](Decoders) for sensors, ships, aircraft, pagers, weather alerts and more
- [Together](Together) for places and weather, and an offline [Library](Library) for your own books
- A page that says [what works on your kit](Ops-App#what-works-on-my-kit), and which features are only bench tested

A good part of it also works on a uConsole [without the AIO board](Without-the-AIO-Board).

This tool is designed to feel like a **first-class system utility**, not a script.

---

## Quick Start

As yourself, not as root:

```bash
curl -fsSLO https://raw.githubusercontent.com/hackergadgets/aiov2_ctl/main/install.sh
sh install.sh
```

It shows its plan and asks before changing anything. See [Installation](Installation) for the picker, the installer window and choosing features.

Want only the rails and the command line? Use `sh install.sh --only core`, or `--only core,tray` for the tray too. See [The smallest install](Installation#the-smallest-install).

Already have an older `aiov2_ctl`?

- From HackerGadgets: press Update once in the tray, then open **AIO v2 Controller** and choose what you want. It starts with only what you had. See [Coming from the original](Installation#coming-from-the-original-aiov2_ctl).
- From the AceMedia fork, `AceMedia/aiov2_ctl`: see [Moving over from the fork](Updates-and-Channels#moving-over-from-the-fork).

Open a new shell and try:

```bash
aiov2_ctl --status
aiov2_ctl --gui
```

Bash tab-completion is installed automatically. Open **uConsole Ops** for the full app. The first-run tour introduces the controls. Use Settings > General > Display to customise the look, and **?** in a section header for its guide. See [OS Compatibility](OS-Compatibility-&-Requirements) for Debian-derived systems such as Kali.

### GUI Autostart (Optional)

To start the system tray GUI automatically on login:

`aiov2_ctl --autostart`

To disable it later:

`aiov2_ctl --no-autostart`

---

## Hardware Context

This project targets the **uConsole AIO v2 Upgrade Kit**, providing software-level control and visibility over hardware.

Key characteristics:
- GPIO-controlled RF peripherals
- On-board battery and current sensing
- Battery current as the *only* reliable power truth
- CM4 / CM5 compatible
- Designed for off-grid, radio-heavy use

**Product page:**
https://hackergadgets.com/products/uconsole-upgrade-kit

---

## Important Notes (Read This)

Some behaviour users encounter is **hardware-related, not software bugs**.

If you experience instability with Wi-Fi + Bluetooth, SDR audio issues, or USB device resets, see:

- **Wi-Fi & Bluetooth power limitations**  
  → [Troubleshooting: Wi-Fi / Bluetooth power issue](Troubleshooting#wi-fi--bluetooth-stability-issues)

- **SDR++ audio missing on Debian Trixie**  
  → [Troubleshooting: No audio in SDR++](Troubleshooting#no-audio-in-sdr-debian-trixie--pipewire)

- **Only one SDR app can run at a time**  
  → [Troubleshooting: SDR conflicts](Troubleshooting#sdr-conflicts-one-app-at-a-time)

- **Compensation / repair options from HackerGadgets**  
  → [Troubleshooting: Compensation & replacement options](Troubleshooting#official-resolution-options)

These are documented plainly so users can make informed decisions.

---

## What aiov2_ctl Is (and Is Not)

**It is:**
- A control plane for the AIO v2 board
- A visibility layer for real power usage
- A practical workaround for hardware constraints

**It is not:**
- A driver replacement
- A fix for under-specified hardware
- A generic GPIO wrapper

---

## Wiki Structure

**Setting up**

- **[Installation](Installation)**: the quick install, choosing features, the picker and the installer window
- **[Uninstall](Uninstall)**: what is removed, what is left, removing one feature
- **[Updates and Channels](Updates-and-Channels)**: updating, stable and beta, the branches, and moving over from the fork
- **[OS Compatibility & Requirements](OS-Compatibility-&-Requirements)**
- **[Without the AIO Board](Without-the-AIO-Board)**: what works on a plain uConsole

**Using it**

- **[CLI Usage](CLI-Usage)**: commands, measurement mode, examples
- **[GUI](GUI)**: the tray, the status window, the installer window
- **[Ops App](Ops-App)**: the full-screen app, its tabs and keys
- **[Settings](Settings)**: every Settings page and what each control does
- **[Spectral Skin](Spectral-Skin)**: the looks, depth controls and edge glow
- **[Ops Console](Ops-Console)**: the same tools in a terminal
- **[Power & Telemetry](Power-&-Telemetry)**: how power is measured, noise floor, why battery current matters
- **[Power Tools](Power-Tools)**: profiles, light sleep, benchmark, fan curve and battery size
- **[Applications](Applications)**: Meshtastic, SDR++, tar1090, PyGPSClient
- **[Media player](Media-Player)**: the optional tab for local video and audio
- **[Squelch](Squelch)**: the face you can talk to, Local AI, Claude and Codex, and dictation
- **[Together](Together)**: places, weather and a local encyclopedia
- **[Library](Library)**: your own books, read with no network
- **[Comms Plan](Comms-Plan)**: how your group keeps in touch
- **[Saved Items](Saved-Items)**: favourites, files and notes
- **[Open Windows](Open-Windows)**: list, switch and close windows
- **[IGA Browser](IGA-Browser)**: a small web browser as a tab
- **[Steam Link](Steam-Link)**: streaming and the gamepad
- **[Web Access](Web-Access)**: a status page for a paired phone
- **[Ghost Hunt](Ghost-Hunt)**: just for fun

**Radios and companions**

- **[GPS](GPS)**: the receiver, the GPS tab, tracks and waypoints
- **[Offline Maps](Offline-Maps)**: the Map tab and saving areas
- **[LoRa Mesh](LoRa-Mesh)**: Meshtastic, the LoRa tab, messages and the radar
- **[MeshCore](MeshCore)**: the second mesh
- **[SDR](SDR)**: the receiver, the SDR tab, Bias-T and aircraft
- **[Radio](Radio)**: the retro FM tuner
- **[Decoders](Decoders)**: every receive-only decoder and what it needs
- **[Transmit](Transmit)**: frame previews, and what a licensed operator needs to send
- **[Satellites](Satellites)**: passes and weather pictures
- **[Occupancy](Occupancy)**: what was busy on a band, and when
- **[Wi-Fi and Bluetooth](Wi-Fi-and-Bluetooth)**: the radios, passive scanning and listening, the wired network
- **[Network Assessment](Network-Assessment)**: a read-only check of your own network
- **[Companion Devices](Companion-Devices)**: Flipper Zero and ESP32 Marauder boards

**When something is wrong**

- **[Health Check](Health-Check)**: `aiov2_ctl --doctor`
- **[Common Fixes](Common-Fixes)**: `aiov2_ctl --fixes`
- **[Troubleshooting](Troubleshooting)**: known hardware limits, SDR audio, Wi-Fi/Bluetooth power, install and update problems
- **[Reporting Problems](Reporting-Problems)**: logs, crash reports and opening an issue
