# Companion Devices

Tools for a Flipper Zero and for ESP32 boards running Marauder, plugged into the uConsole. They are proven in use with a real Flipper and a real board. They only apply when the device is plugged in; with nothing there, no port is opened.

## Finding them

```bash
aiov2_ctl --companions
aiov2_ctl --companions --json
```

Looks on the USB bus for a Flipper Zero (`0483:5740` plus a Flipper product name or a `flip_` serial prefix) and ESP32-style boards (Espressif native USB, and generic CP210x/CH340 chips, which are reported as "possible"). It shows the serial port, and warns if the USB rail is off or your user cannot open the port. Detected devices also appear in `--status` and in the tray menu while present. Detection opens nothing and writes nothing.

The `flipper` feature of the installer adds `/etc/udev/rules.d/99-aiov2-companions.rules`. It gives the logged-in user access to the port (no world-writable devices), tells ModemManager to leave it alone, and adds stable names: `/dev/aiov2-flipper` and `/dev/aiov2-esp32`. Replug the device after installing.

The ops console and app look for a LoRa radio on `ttyACM0`, `ttyUSB0`, `ttyACM1` and `ttyUSB1`, skip a Flipper's or ESP32 board's port, and open a port only when its USB identity is a chip Meshtastic boards use (see [LoRa Mesh](LoRa-Mesh)). If LoRa will not connect, check `--companions` and use the `/dev/aiov2-*` names.

## Flipper Zero

```bash
aiov2_ctl --flipper info
aiov2_ctl --flipper ls [/ext]
aiov2_ctl --flipper apps
aiov2_ctl --flipper open <APP>
aiov2_ctl --flipper clock [set --yes]
aiov2_ctl --flipper screen [--live] [--seconds N] [--png FILE]
aiov2_ctl --flipper listen subghz 433920000 [--seconds N]
```

- `screen` shows the Flipper's display once, `--live` keeps redrawing it, `--png` saves one picture. It only watches: no button presses are sent. `screen --stream` writes each changed frame to standard output as raw bits for a viewer such as the Ops app; it is not meant to be read in a terminal.
- `listen subghz HZ` listens on one frequency with the Flipper's own radio for `--seconds` (10 by default), prints what the Flipper decoded, then stops it with Ctrl+C. Receive only: the frequency must be inside the Flipper's bands (300-348, 387-464, 779-928 MHz), the only command sent is the Flipper's `subghz rx`, and there is no transmit command. The Flipper must be on its home screen with no app open. What it prints can include the keys of remotes it hears, so treat it as private.
- `info` shows hardware, firmware and battery; `ls` lists files (the SD card by default); `apps` lists what can be launched; `open` starts one.
- `clock` prints the Flipper's clock beside this computer's local time. `clock set --yes` sets the Flipper's clock to this computer's local time and reads it again. Without `--yes` it changes nothing.
- It talks to the Flipper's own serial command line with the Python standard library, so there is nothing extra to install.
- Add `--port /dev/ttyACMx` to pick a port.
- Close qFlipper first: the port is opened exclusively.

### Notifications

To request one audiovisual alert, use `aiov2_ctl --flipper alert --yes`. To opt in to forwarding mesh messages, rail changes and warnings for one Ops app session, start it from the checkout with:

```bash
AIO_FLIPPER_ALERTS=1 python3 -m ops_gui
```

The existing notification source switches still apply. An alert is sent only while a Flipper is detected on USB, and only one alert command can be in flight. A busy or disconnected device may miss an alert. The RPC carries no message text. The firmware determines the actual sound, light and vibration. Both alert playback and live screen streaming need an on-device check.

### Files

```bash
aiov2_ctl --flipper put ./payload.sub /ext/subghz/payload.sub [--force]
aiov2_ctl --flipper get /ext/subghz/payload.sub ./copy.sub
aiov2_ctl --flipper get /ext/subghz/payload.sub    # saves under ~/aiov2-captures/flipper/
aiov2_ctl --flipper mkdir /ext/mine
```

- Transfers only touch the SD card (`/ext`), never the Flipper's internal storage.
- `put` refuses to overwrite without `--force` and checks the MD5 afterwards.
- `get` never overwrites a local file and saves with mode 600.
- Files are limited to 64 MiB.

In the Ops app, a Flipper tab appears while a Flipper is plugged in, and the `I` key shows the Flipper's display (read only). See [Ops App](Ops-App) for what the tab shows.

### What is saved on it

```bash
aiov2_ctl --flipper saved [--json]
aiov2_ctl --flipper saved nfc|rfid|infrared|subghz [--json]
```

Counts the NFC cards, 125 kHz RFID tags, infrared remotes and sub-GHz files on the SD card. Name one kind to list its file names. The files themselves are never opened, so no key, card or code is read or shown. The firmware's own `assets` folders are left out.

### Marauder logs

```bash
aiov2_ctl --flipper logs [--json]
aiov2_ctl --flipper logs pull [--json]
```

The Marauder app on the Flipper saves to `logs`, `pcaps` and `dumps` in `/ext/apps_data/marauder`. The first command counts them. `logs pull` copies the ones you do not have to `~/aiov2-captures/flipper/marauder/` (folders 700, files 600) and checks each one's checksum. Nothing on the Flipper is changed. The Marauder app uses its file names again, so a different file with the same name is saved with a number. These files can hold other people's network names and addresses, so treat them as private.

### Apps

```bash
aiov2_ctl --flipper catalogue
aiov2_ctl --flipper catalogue gps_nmea
aiov2_ctl --flipper catalogue gps_nmea --sha256 HASH [--force]
aiov2_ctl --flipper install ./app.fap [--category GPIO] [--sha256 HASH] [--force]
```

`catalogue` lists a short set of apps. With an app's name it asks Flipper's own [app catalogue](https://catalog.flipperzero.one/docs) for the build that fits the firmware on your Flipper, and shows its version, firmware API and SHA-256 checksum. Nothing is installed until you give that checksum back. If the catalogue has a different build by then, or the download does not match, nothing is installed.

The checksum comes from the same catalogue as the app. It proves you got the build you were shown, not that the app is safe. The catalogue is sent the app's name, the firmware API and the hardware target, and nothing else about you or your Flipper.

Every install, from the catalogue or from a file, reads which firmware API and hardware the app was built for. An app for a different API major version or a different Flipper is refused, as the Flipper would refuse to run it. A fork such as Unleashed has its own minor version, so an app with a newer minor version is installed with a note.

### Starting the bridge from the uConsole

```bash
aiov2_ctl --flipper bridge --yes
```

The USB-UART Bridge is an entry in the Flipper's GPIO app, and the Flipper has no command that starts it. This opens the GPIO app with the Flipper's `loader open` command and presses OK once with its `input send` command, as the bridge is the entry already chosen when that app opens. Then it checks that the Flipper's command line has gone and asks the Wi-Fi board for its `info`.

- The Flipper must be on its home screen. If an app is open, nothing is pressed.
- The press is only sent on official and Unleashed firmware, where we checked the menu. On anything else the GPIO app is opened and you choose the bridge yourself.
- Press Back on the Flipper to end it. That cannot be done from here, because the bridge has the Flipper's only port.
- This has been checked against a simulated Flipper only, and still needs a check on a real one.

### Charging

`aiov2_ctl --flipper power [--json]` says whether the Flipper is charging, the current at its battery, and whether the uConsole is on its charger. A Flipper with a low battery has taken about 870 mA from the uConsole's USB.

The Flipper's command line has no way to stop it charging, so there is no setting for it here. To stop it, unplug the Flipper, or switch the USB rail off if nothing else needs it.

### An optional add-on

A Flipper Zero is not needed for anything else here. It is an add-on: plug one into a USB port (with the USB rail on) and you get the commands above, the Flipper tab (status, live display, a row of tools for sending files, a device report, a Wi-Fi board check and receive-only sub-GHz listening, the SD card's files, its apps, the header pins, which stay read only until you turn on **Allow outputs**, and a clock check) and, through its USB-UART Bridge app, a way to reach an ESP32 Marauder board.

The app only shows Flipper things while one is plugged in. With none there, the Home screen has no Flipper row and there is no Flipper tab. Plug one in and a small block appears on Home, in the rack under USB, and stays up to date while it is connected:

| It shows | Where that comes from |
|---|---|
| The Flipper's name | its own device information |
| `CONNECTED`, `BRIDGE` or `NO ANSWER` | whether its command line answers, or its USB-UART Bridge app is running |
| `CLI READY`, `SHOWING ITS DISPLAY` or `RUNNING A COMMAND` | what this app is using the link for |
| Firmware, battery, SD card, port (as many as fit) | the same status the Flipper tab shows |

The Flipper does not report which of its own apps is open, so the block does not say. Tap the block to open the Flipper tab. Unplug the Flipper and the block and the tab go.

## ESP32 Marauder (passive only)

```bash
aiov2_ctl --marauder info
aiov2_ctl --marauder scan [MODE] [--seconds N] [--json]
aiov2_ctl --marauder recon [--seconds N] [--json]
aiov2_ctl --marauder list [aps|stations]
aiov2_ctl --marauder channel [N]
aiov2_ctl --marauder stop
```

Drives the Marauder firmware's serial command line (115200 baud) on an ESP32 board, plugged in directly or through the Flipper's USB-UART Bridge app.

- Only a short list of passive commands is built in. There is no way to send attack, spoofing or portal commands from here.
- `scan` streams what the board hears, saves it to `~/aiov2-captures` (folder 700, files 600), and always sends `stopscan` afterwards, including after Ctrl+C.
- `scan --json` prints nothing until the scan ends, then one object: `networks`, `stations` and `ssids` as rows, every line the board sent in `lines`, and where the log was saved. If it fails, it prints `{"error": ...}`.
- `recon` is a longer listen, 60 seconds by default, on Marauder firmware that has `recon wifi`. It asks the board first, and says so if it is too old. It hears the same access points and stations as `scan`; a board with its own SD card also keeps a log there. Marauder's Bluetooth recon is not offered.
- Scans need time: 10 seconds may hear nothing; the default of 30 seconds finds far more.
- While the Flipper's bridge app is running, the Flipper's own command line is not available, so `--flipper` commands do not work until you leave the app.

In the Ops app the **Marauder** tab runs the same passive scans: choose a mode and a length, then **Start scan**. The networks heard are on the left and the board's own output on the right.

The logs contain the names and MAC addresses of nearby networks, so treat them as private. This is for looking at your own networks and equipment, and the law where you live applies.

## Power

A Flipper charging from a uConsole port draws from the battery. See [Charging](#charging). The USB rail powers the ports: `aiov2_ctl USB on`.
