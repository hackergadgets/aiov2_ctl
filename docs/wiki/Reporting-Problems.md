# Reporting Problems

The app keeps logs and crash reports on the uConsole. Logging starts on by default on beta and off on stable. A saved choice takes priority. Review reports before sharing them.

## Checking the settings

Settings > Debug:

- **Keep a local log** also enables the field log, which can contain exact locations.
- **Save crash reports** has its own switch. Confirming the switch to beta in the app enables it.

On the Tools tab, under Checks, **Check local models** checks the offline transcription and chat requirements without loading models, downloading files or opening recordings. This check stays separate from the report.

[![Settings > Debug in the ops app](img/app/settings-09-debug.webp)](img/app/settings-09-debug.webp)

## After a crash

The next time the app starts it shows a notice with two buttons:

- **Report** opens Settings > Debug and prepares the report.
- **Dismiss** hides the notice until there is another crash.

## Test the kit

**Settings > Debug > Test the kit** runs a guided test. Press Start, then choose who does the pressing:

- **Do it for me** runs every step while you watch. It opens each page, switches what it needs, says what it is checking and moves on by itself.
- **Guide me** tells you what to press, such as switching GPS on or opening a tab, and waits until you have done it. **Do it for me** on the card takes over that step, and so does waiting 90 seconds. LoRa is always switched for you, because its own switch starts the mesh.

**Skip** goes to the next step and **End** stops the test. Turn on **Read the next test aloud** to hear each check and its result. At the end a card shows the results, with **Close**, **Prepare report** and **What works**, which lists what your kit can do.

The checks:

- **Quick check** looks at the battery, shows the D-pad moving round Home, and checks the speed of the processor and storage, the decoders and Wi-Fi. It switches nothing.
- **GPS**, **Software radio** and **Internal USB** switch their rail on if it is off, look for the device, and switch it back off. It asks once before any of that.
- **LoRa** powers the radio without starting the mesh, asks the chip whether it is there, and powers it back off. If a mesh program is already using the radio, it leaves the radio to that program.
- **Together** opens each part of the [Together](Together) tab and checks that it answers. It looks up London and Sheffield, never your own place or position. It plays nothing and sends no signal, and puts back the place you had open. With no network, the online steps are skipped.
- **Everything** runs all of those, with Together only when its tab is on. What you plug in has its own checks, below.

### Things you plug in

The first time you plug in a kind of device, the app offers to test it. Press **Test it** or **Not now**. It asks once for each kind, and **Settings > Notifications** can switch the offer off. The checks are always here too:

| Check | What it looks at |
| --- | --- |
| **Flipper** | Firmware, battery, charging, SD card, clock and screen. It listens on 433.92 MHz for five seconds, counts what is saved on it and its Marauder logs, and looks for a Wi-Fi board. If the Marauder app is on the Flipper, it starts the USB-UART Bridge to ask the board: it opens GPIO and presses OK once, and you press Back on the Flipper afterwards |
| **iPhone or iPad** | Whether it is charging, Personal Hotspot over USB, whether the link carries data, and a Bluetooth link you have already set up |
| **Android phone** | USB tethering, whether the link carries data, and a Bluetooth link you have already set up |
| **Other devices** | The speed, the driver, and whether each device is ready: drives, microphones, speakers, cameras, network adapters and serial boards. For a gamepad, keyboard or mouse, it waits for you to press something |

Apart from that press on a Flipper, these only read. Nothing is paired, mounted, written or set. A microphone is heard for one second and nothing is kept. For a phone, it waits up to a minute while you switch sharing on, then moves on. If nothing is plugged in, it says so.

### From a terminal

`aiov2_ctl --kit-test all` does the same from a terminal or over SSH, in the Ops app that is already open, and prints the results. Add `--yes` to run it without a question, `--guide` to be guided, or `--speak` or `--quiet` to choose whether it is read aloud. The other names are `quick`, `gps`, `sdr`, `lora`, `usb`, `together`, `flipper`, `iphone`, `android` and `devices`.

The test itself never transmits. It leaves the rails alone when the battery is low, and leaves the USB rail alone on a unit marked as affected by the brown-out. A step that could not run is shown as skipped, not passed.

The last results go into the report below. They hold no network names, addresses or positions, and **Delete local data** removes them.

## The report

**Prepare report** shows versions, controller status, doctor output, the local self-check, recent app log and up to three saved crash reports. The field log is excluded. Automatic redaction can miss details in free text. Check for credentials, locations, device names and network details before sharing. **Save to file** writes a private copy on the kit. From a terminal, `aiov2_ctl --report` prints the same report, and `--save FILE` writes it to a file.

## Sending it

Each crash has a short code, for example `Crash 390557c1: KeyError in wifi_ui.refresh`. The same crash has the same code on every uConsole and across versions.

1. Press **Find this crash on GitHub**. It searches the issues for the code.
2. If an issue is already there, add your report to it.
3. If not, press **Open a GitHub issue**. The report is copied for you; paste it in and submit it.

## Deleting it

**Settings > Debug > Delete local data** removes app and field logs, crash reports, remembered Bluetooth addresses, saved Flock sightings, recent encyclopedia entries and Everything sessions, including their bookmarks, recovery files and CSV, GPX and GeoJSON exports in the session folder. Encyclopedia entries you saved are kept. Save anything you want to keep elsewhere first. Copies of reports saved separately remain where you put them.
