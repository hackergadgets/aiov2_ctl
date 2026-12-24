# Applications

This page covers the primary applications installed via `sudo aiov2_ctl --add-apps`, with practical tips and regional notes. `sudo aiov2_ctl --remove-apps` removes them again.

Meshtastic MUI, SDR++ Brown, tar1090 and PyGPSClient come from the HackerGadgets package source. Where your system does not have it, such as plain Debian or Kali, `--add-apps` says so and installs none of them.

These are separate programs from the Ops app, which has its own pages for the same radios: [GPS](GPS), [LoRa Mesh](LoRa-Mesh) and [SDR](SDR).

---

## Meshtastic

```bash
meshtastic-ui
```

The package is called `meshtastic-mui`; the command and the start-menu entry open the same program.

Meshtastic provides an off-grid, low-power LoRa mesh network for messaging and telemetry.

### Power
Ensure the LoRa module is powered on:
```bash
aiov2_ctl LORA on
```

---

### Meshtasticd boot control
`meshtasticd` is the backend service. By default, autostart is disabled and switching the LoRa rail on manually starts the service.

Check status:

`aiov2_ctl --mesh-on-boot status`

To start the mesh at boot, save the LoRa rail as on and enable service autostart:

`sudo aiov2_ctl --boot-rail LORA on`

`aiov2_ctl --mesh-on-boot`

Disable autostart (default):

`aiov2_ctl --mesh-on-boot off` or `aiov2_ctl --mesh-off-boot`

After `--add-apps` or `--update`, the tool will show the current boot status and how to override it.

---

### Regional configuration
Meshtastic **must** be configured for your regulatory region.

- **UK / EU**
  - Set Region: **EU_868**
  - Observe duty cycle limits
- **US**
  - Set Region: **US**
  - Set **Frequency Slot = 20**
- **Australia / NZ**
  - Set Region: **ANZ**
- **Other regions**
  - Always select the closest regulatory domain
  - Do not transmit outside your local band plan

### Tips
- Set your **call sign** and **country** in settings.
- Initial pairing is easiest via the GUI.
- Map packs go in:
  ```
  /home/USER/.portduino/default/maps
  ```
- If the device does not appear, power-cycle LoRa and restart Meshtastic.

---

## SDR++ (Brown)

```bash
sdrpp
```

SDR++ Brown is a lightweight, bloat-free SDR application bundled for the uConsole AIO platform.

### Power
```bash
aiov2_ctl SDR on
```

### Basic use
- Select **RTL-SDR** from the *Sources* dropdown (top-left)
- Click ▶ **Play** to start receiving

### Audio on Debian Trixie (PipeWire)
If no audio is heard on first launch:

1. Open the left sidebar
2. Scroll to **Module Manager**
3. Search for `audio`
4. Add `linux_pulseaudio_sink`
5. Open **Sinks** and select your audio output device

`aiov2_ctl --sdrpp-sound` shows the same change to the SDR++ settings, and `aiov2_ctl --sdrpp-sound --yes` makes it.

### Notes
- Only **one SDR application can access the device at a time**
- If SDR++ fails to start, ensure `readsb` or another SDR app is not running
- `aiov2_ctl --sdr-owner` shows which program has the dongle. `aiov2_ctl --sdr-owner sdrpp` says what would stop to hand it over, and `--yes` does it

---

## tar1090

tar1090 provides a web interface for ADS-B aircraft tracking.

It runs on top of **readsb**, which takes exclusive control of the SDR.

### Notes
- Only one SDR application can run at once. This is expected
- This setup starts `readsb` when tar1090 launches and stops it on exit
- If aircraft do not appear:
  - Check antenna placement
  - Allow time for initial reception
  - Ensure the SDR rail is powered

---

## PyGPSClient

```bash
pygpsclient
```

PyGPSClient is a graphical GNSS / GPS diagnostics and configuration tool.

### Power
```bash
aiov2_ctl GPS on
```

### Tips
- Initial GPS lock may take several minutes depending on antenna quality
- Indoor use may significantly delay or prevent a fix
- It is set up to open `/dev/serial0` (the GPS UART) at 9600 baud
- Click the **USB/UART** icon to connect
- To keep the GPS powered at boot: `sudo aiov2_ctl --boot-rail GPS on`

---

## Launching from the Ops app Apps tab

The Ops app can start any of these programs from its **Apps** tab. When it launches one, the Ops app gets out of the way: it minimises and drops keyboard focus so the launched program receives the keyboard and the uConsole buttons. While it is out of the way the Ops app ignores all of its own shortcuts and the uConsole buttons, so pressing A/B/X/Y or the letter and rail keys controls the game and not the Ops app.

To come back: close the launched program, and the Ops app returns to the front on its own. You can also bring the Ops app forward with the compositor (the taskbar or window switcher); it stays quiet until it is the active window again, then its shortcuts and buttons work as before.

A, B, X and Y only reach a game as gamepad buttons when the back switch is in gamepad mode (the Ops app reads the same `/dev/input/js0`, so a game using SDL joystick input reads it directly once the Ops app is out of the way). In keyboard mode those buttons are the letters j, k, u and i. The Ops app does not change the firmware mode; that is the physical back switch.

---

## Apps Store and game streaming

Turn on **Apps tab** in the **Tabs** card in **Settings > General**. It is off by default. Then open **Apps > Store**. Search by name for apt packages and Flathub applications, or choose **Suggested**. Each row shows its package source, availability and installation state. Install and Remove ask for confirmation. Apt changes use the controller's package simulation and authorisation path. Flatpak actions use the installed Flatpak CLI and Flathub remote. If Flatpak is missing or its search fails, apt search remains available and the Store reports the problem. Installed Flatpaks also appear in the launcher grid through their desktop entries.

For Xbox Cloud Gaming (xCloud) or streaming from your own Xbox, choose **Xbox Game Streaming (Greenlight)** from Suggested. [Xbox Cloud Gaming](https://xbox.com/play) in a compatible browser is a fallback for cloud streaming. **Moonlight** streams from a compatible NVIDIA/Sunshine PC. **Steam** and **Steam Link** are also suggested, subject to OS and architecture availability. Shane's related [AceMedia/nexus-launcher](https://github.com/AceMedia/nexus-launcher) project targets Microsoft Store games on x86 Linux. For the ARM uConsole, use streaming.

## General Notes

- A reboot after installing applications is recommended
- RF subsystems may take time to initialise after power-on
- If something behaves unexpectedly:
  - Check power state with `aiov2_ctl --status`
  - Power-cycle the affected module
  - Ensure no conflicting applications are running

Power doesn’t lie.  
Battery current is the truth source.
