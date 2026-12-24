![AIO Ops: the uConsole AIO v2 ops app, with its four rails GPS, LoRa, SDR and USB](img/app/aio-ops-logo-full.webp)

The ops app is the full-screen window for the uConsole: the rails, vitals, radios and settings in one place. It is the `app` feature of the installer and opens from the start menu as "uConsole Ops", or from the tray's menu. Its code is `ops_gui/` in this repository.

While the window is being built, a loading screen shows the app's name in large pixels over a strip in the feature colour, in your saved theme. The strip is decoration: it does not show progress. To start without it, add `--no-splash`, for example `python3 -m ops_gui --no-splash` from the checkout.

The app sends nothing anywhere by itself. Logs and crash reports are off until you turn them on, stay on the uConsole, and are only ever shared by you.

Click a picture to see it full size.


Only one copy of the app runs at a time. Start it again while it is already open, from the start menu or the tray, and the window already running is brought to the front instead of a second copy starting. Two copies would fight over the SDR dongle and peg a core, so this is deliberate.

I use shared dialogs for confirmations, notices and errors across the app. They follow the selected skin, including its controls and focus styling. Enter presses the highlighted button and Esc closes it.

## Using the right button

Press **R-click** over an item to see its actions. Press **Esc** to dismiss the menu and stay on the current page. A right-click on empty space leaves the page alone. With no menu open, **Esc** or the **B** button goes back one level.

- **Top tabs** offer **Open tab** for a different page. Choose **Move left** or **Move right**, or drag with the right button to change the order. A fixed kit layout keeps its own order.
- **Home** offers **Open tab** on tiles with an available page. Right-click a rail card for its controls and information. Opening the menu leaves the power state alone.
- **Now playing** on the left edge offers controls for the current source. When both players are available, you can switch between Radio and Media. In fullscreen Media, right-click to play, pause or leave fullscreen.
- **Text fields** keep their usual editing menu. Lists, waypoints and charts offer actions for the item under the pointer.

To line up the lights with the cables on an AIO v2, open **Settings > General > Display > Map sockets**. For seven top mounts and SDR on the left, choose **7 top + left SDR**. Drag a top marker sideways or the left marker up or down. Drop one onto another to swap their assignments. **Cancel** keeps the saved layout. See [Edge glow](Spectral-Skin.md) for the available signals.

## Kit modes

I use **Settings > Kit modes** or the tray's **Kit modes** menu to choose Aircraft, Mesh only, Walk survey or Low power. Each layout moves its available tabs just after the first tab and keeps the current page open. Choosing a layout alone leaves rails and services unchanged. It never enables a missing tab.

Under **Edit a layout**, I pick a mode, enter the tab names in order, separated by commas, then choose **Save layout**. Edited layouts and the active choice are small JSON files under `$XDG_CONFIG_HOME/ops_gui/kit-modes/` (normally `~/.config/ops_gui/kit-modes/`). **Usual tab order** restores the saved order and turns drag reordering back on.

If another window changes the same layout while you edit, compare your draft with the latest saved tabs and setup. **Keep draft** leaves your edits in place. Choose **Save layout** separately to replace the reviewed version. **Discard draft and reload** loads the latest saved version instead.

From the same desktop account with the Ops app installed, I can use `aiov2_ctl --mode list`, `aiov2_ctl --mode aircraft`, `aiov2_ctl --mode mesh-only`, `aiov2_ctl --mode walk-survey`, `aiov2_ctl --mode low-power` or `aiov2_ctl --mode off`. The app picks up tray and command line changes on the next refresh.

### Apply setup and layout

Older layouts that only list tabs keep **Tabs only** until I explicitly choose and save a setup. If another window changes my layout while I am editing, Settings reloads the saved choices and asks me to review them before saving again.

In **Settings > Kit modes**, I can edit the optional setup for each layout and save it. **Tabs only** disables setup for that mode. I use **Apply setup and layout** in Settings or the tray, or run `aiov2_ctl --mode aircraft --apply` with the chosen mode name. I review the changes and confirm each time. On the command line I type `APPLY`.

| Mode | Optional setup |
|---|---|
| Aircraft | Power SDR and start readsb, or power SDR alone |
| Mesh only | Power LoRa and start meshtasticd. The configured mesh may transmit. Other rails stay as they were. |
| Walk survey | Power GPS. No survey starts automatically. |
| Low power | Apply the temporary Battery profile for CPU speed and Wi-Fi power saving. No rails or services are stopped. |

Setup requires a supported v2 board profile, current power readings and permission to use the controller and services. Mesh setup also needs the matching controller and an available radio silence guard. If an app already owns GPS or LoRa, I use Settings in that app. I finish active radio work before applying changes.

I check Power and Services if setup fails. The layout only changes after verification. An earlier step such as powering SDR can remain in effect. Returning to the usual tab order leaves any applied setup alone.

## Which tabs you see

The available tabs depend on your settings, installed features and connected hardware. You can change the order of your tabs. Settings is the last tab until you move it.

The Radio, Satellites, Occupancy, Decoders, Transmit, Favourites, Files, Map, Comms plan, Library, Windows and Web access tabs are opt-in: each is off until you switch it on in Settings. Radio sits on Settings > SDR, Transmit on Settings > Transmit, Decoders on Settings > General, Map on Settings > Map, Web access on Settings > Phones, and the rest are on Settings > Tabs. Radio needs the SDR rail, and Satellites the SDR and GPS rails. See the sections below for each.

| Tab | When it is there |
|---|---|
| Wi-Fi, Tools, Everything, Credits, Help, Settings | always |
| Home | unless you turn it off in Settings > General |
| Shortcuts | unless you turn it off in Settings > General |
| Bluetooth | while the internal Wi-Fi and Bluetooth card is there (it is on the USB rail). With the rail off, its tile in the Home feature view, its Shortcuts tile and its Tool index entry offer to turn the rail on, and ask first |
| Network | when the uConsole has a wired network port or a 4G modem |
| GPS, LoRa, SDR | while that rail is on |
| Flipper | while a Flipper Zero is plugged in |
| Marauder | while an ESP32 Marauder board answers |
| Apps | when you turn it on in Settings > General |
| Wiki | when the Local wiki feature is installed |
| Media | when the Media feature is installed |
| Terminal | when the Terminal feature is installed |
| Power | unless you turn it off in Settings > General |
| Together, IGA, Ghost hunt | when that feature is installed |
| Local AI | when the Local AI models folder exists |
| AI Console | always; it can install Claude Code and Codex for you |

Most of the pictures below were taken with every rail off, so the hardware tabs are not in their tab bar.

You can reorder the tabs by dragging one along the top row with the right button; the order is remembered and comes back next time. A tab that appears later, when you switch a rail on or install a feature, slots into your order rather than resetting it. Installing or removing an optional feature in Settings > Features adds or takes away its tab there and then, without restarting the app. The number keys `1` to `9` follow the tabs as you see them, left to right, so after you reorder them the numbers match the new order.

## Keys

| Key | What it does |
|---|---|
| `1` to `9` | open that tab, counting along the row as you see it |
| `Tab` / `Shift`+`Tab` | next or previous tab |
| Arrow keys | move the highlight, the same as the D-pad |
| `Enter` | press what is highlighted |
| `R` | refresh |
| `S` | scan Wi-Fi |
| `E` | Everything: open it and start a session |
| `X` | activity drawer: a log of what the app just did |
| `T` | light or dark mode |
| `F` or `F11` | full screen on or off |
| `Esc` | leave full screen, close the drawer |
| `I` | Flipper live display (read only), when a Flipper is plugged in |
| `Y` (keyboard) | stop the app’s radio receivers from any tab |
| `Q` | quit |

Rails:

| Key | Rail |
|---|---|
| `G` | GPS |
| `M` | LoRa |
| `D` | SDR |
| `U` | USB |
| `Shift`+`G`, `M`, `D` or `U` | measure that rail's power draw |

The uConsole's own controls:

| Control | What it does |
|---|---|
| D-pad | move the highlight: up to the row of tabs, left and right along it, down into the page, and between the controls on a page |
| A | press what is highlighted |
| B | back one level: out of the page to the tabs, then out of full screen |
| X | refresh |
| Y | full screen |
| Trackball buttons | on the uConsole a short press of the ball selects or activates once; turn that mapping off in Settings to restore the middle-button action |

A, B, X and Y work with the back switch in gamepad mode. In keyboard mode they send `j`, `k`, `u` and `i`.

Moving round with the D-pad:

[![Moving round the app with the D-pad](img/clips/dpad.webp)](img/clips/dpad.webp)

## Guided tours

I have built a guided tour into the window. On the first showing it explains the tab row and status row, then walks through the rails, vitals, live features and controls if Home is open. Follow **Next** and **Back**, or use **Skip** or the close button to leave it.

To replay the introduction, open Settings > General and press **General tour**. Open Home first for the full Home introduction. Each enabled section with a tour has its own walkthrough of its available controls. Open that section, press the **?** in the header and choose **Tour this section**. Settings > General also offers **Tour this section** for Settings itself. You can repeat any of these tours as often as you like.

<!-- image: ops-guided-tour.png - the introduction over Home -->
<!-- image: ops-section-tour.png - the walkthrough for an enabled section -->

## Live kit status

I show the playing FM station and frequency in the bottom status bar. Long names scroll unless Reduce motion is on. Pause or stop playback to clear the station. The same space shows active decoders, their counts or status, and the SDR frequency when listening, scanning, holding or seeking. The kit chips alongside it show the SDR rail, mesh state and unread messages, GPS fix and satellites, Wi-Fi, the clock and a link to Settings, as space permits.

<!-- image: ops-kit-header.png - radio now-line and kit-status chips -->

## The activity drawer

`X` slides a panel up over the bottom of the app, so you do not have to leave full screen to see what the app has been doing. It is the app's own log and nothing more: read only, with no command line of its own.

- **ACTIVITY** is a short log of what the app just did: rails switched, scans, notices.
- **WINDOW** opens your system's own terminal beside the app.
- **CONSOLE** swaps to the [Ops Console](Ops-Console).

To work in a shell without leaving the app, open the **Terminal** tab (below), which is a real, interactive terminal. The drawer used to carry a small shell of its own; that has moved to the Terminal tab, where full-screen programs such as `top` and `nano` work too.

![](img/app/divider.webp)

## Tabs

### Home

The board readout keeps the last successful reading if a refresh fails. Check when it last succeeded and the failure reason before relying on the displayed values.

The landing screen, and the one dashboard. Along the top are the clock, power and a ticker; below, what is switched on and what it is doing, the machine's vitals, the radios, the last Wi-Fi scan, the network address and any power warnings; then a row of soft keys on the function keys. A part with nothing to show stays hidden. Tap a rail to switch it. On battery, right-click a rail in the rack for **Measure draw**: it switches the rail, compares the battery's draw before and after, remembers the result and asks first (see [Power & Telemetry](Power-&-Telemetry)). It is drawn to be cheap on the battery and stops updating while hidden.

Turn on **SITREP on Home** in Settings, beside the Home tab switch, for five lights above the dashboard: Power (battery and time left), Comms (the mesh and unread messages), Weather, Position (the fix and your grid square) and Around (trackers away from their owner, from the last Bluetooth look). Green is fine, amber wants a look, red wants you now, and a hollow light means nothing is watching. It only shows what the app already knows and starts no radio or scan. The Weather line follows the [alert watch](Decoders#alert-watch), and says it is not watching while that is off.

Home does not mention a Flipper Zero unless one is plugged in. While one is, a small framed block appears in the rack, under USB: its name, whether it is connected (`CONNECTED`, `BRIDGE` while its USB-UART Bridge app is running, `NO ANSWER` while its command line is not answering), what the link is being used for (`CLI READY`, `SHOWING ITS DISPLAY`, `RUNNING A COMMAND`), and then as much of its firmware, battery, SD card and port as fits. Tap it to open the Flipper tab. Unplug the Flipper and the block goes. See [Companion Devices](Companion-Devices).

[![Home](img/app/app-01-home.webp)](img/app/app-01-home.webp)

### Shortcuts

A grid of nine tiles, each opening one of your tabs. It sits after Home. The first grid is filled from the tabs you have, starting with GPS, Radio, Decoders, Files, Media, Local AI, Map, Apps and Settings. Press a tile, or highlight it and press `Enter`, to open its tab. The arrow keys and the D-pad move between tiles.

Choose **Edit**, then a tile, to pick its tab, **Move** it to another slot or **Clear** it. A right-click on a tile opens the same choices. **Add row** adds three more tiles and the grid scrolls. **Reset** brings back the default grid after asking. Your grid is saved with your settings. A tile whose tab is not there at the moment, such as GPS with its rail off, reads **Unavailable** until the tab comes back. Nothing is switched on or started by a tile.

Turn the tab off in **Settings > General > Tabs** if you do not want it.

### Everything

**Review readings** opens a local coverage check without starting a session or scan.
It separates the last 20 seconds of cached Wi-Fi, Bluetooth and SDR readings from
the selected session's recorded values. A fresh survey update can contain old
observations, so the review also checks when each observation was last heard.
A recorded value may be zero or repeated. The SDR covers only its receiver window.
The report does not identify devices, retain addresses or establish whether a space is clear.


One session that records what every source that is already on can hear, side by side: Wi-Fi networks and device addresses, Bluetooth addresses, GPS satellites, the mesh, the SDR, and aircraft if `readsb` is already running.

- It never switches a rail on and never starts a service. A source that is off is greyed with the reason, joins if its rail comes on, and drops out if it goes off.
- It starts the Wi-Fi survey and the Bluetooth scan if they are not running. Stop only stops the scans the session started.
- It is passive. Nothing is sent.
- What is recorded is counts and readings, each with the time and, with a GPS fix, where the uConsole was.
- "What changed together" means two counts changed in the same minute, and nothing more. Beside each pair is a plain line: whether the two rose or fell together or one rose as the other fell, over how many minutes and readings, and "strongly" (in half the minutes compared or more) or "loosely", with the figure. With fewer than 12 readings behind a pair it says there are too few to compare. The list ends by saying that readings that change together are not shown to be connected: both can follow a third thing, such as the time of day or the uConsole being moved.
- It cannot say where anything else is, which way it is, whether a device is a person, or whether two addresses are the same device, and it does not try.

After Stop, or for a saved session, there is a map of the uConsole's own track with a mark for each network or address from a log saved during the session. A mark is where the uConsole was when it heard that thing strongest, not where the thing is. The walk map reads saved tiles from the same cache as Map and never fetches a tile. Outside coverage it keeps a plain background. The track and marks can be saved as GPX or GeoJSON beside the session, privately.

A cross marks a position reported by a mesh node itself. Tap it to see the age of its reported fix at the
time the session captured it. A fix with no timestamp shows an unknown age. Mesh crosses can appear even
when the uConsole has no GPS track.

When the SDR tab’s receiver already has fresh spectrum data, Everything records the relative noise floor
and the number of station candidates in the current receiver window. They appear on the chart and in CSV.
A dot on the walk map shows where the uConsole had a GPS fix for that reading. Tap the track to read the
values. A zero count means the detector found no candidates in that window. A gap means there was no
fresh measurement.

Notable network events in Everything and event rows in private Sense recordings include the shared GPS
coordinates when a recent valid fix is available. Coordinates stay blank while the rail is off or the fix
is invalid or stale.

**Bookmark** (or `Ctrl`+`B` on this tab) keeps the last five minutes of readings as a small saved session of its own, with a note if you want one. While recording, that is the five minutes up to now; for a saved session you have opened, the five minutes up to the moment picked on the chart, or up to its end. It takes no reading and starts nothing, and with no readings it saves nothing. A bookmark is private like a session, opens from the saved sessions like any other, and is never deleted by itself.

**Portable recovery.** Open a saved session and choose **Bundle → Export recovery bundle** to save the original
session records, including bookmark notes, with the observations shown on its walk map. The private
`.aio-recovery.zip` can contain coordinates and Wi-Fi, Bluetooth or mesh identifiers. Share it only with the
people you intend to share those details with.

Choose **Bundle → Import recovery bundle** to check the archive and preview the readings, events, map
observations and skipped data. Confirm to save a new local session. Cancel leaves your saved sessions as
they were. The imported map uses the bundled observations when the original capture logs are unavailable.

[![Everything](img/app/app-03-everything.webp)](img/app/app-03-everything.webp)

A session of a minute and a half, played back in a few seconds:

[![A session being recorded on the Everything tab](img/clips/everything.webp)](img/clips/everything.webp)

### Wi-Fi

Five pages for scans, survey and sensing:

- **Networks.** Press Scan (or `S`) to list networks, strongest first, with what each radio heard of them. Filter by name or address.
- **Channels.** Networks per channel, with plain advice: the quietest of 1, 6 and 11, and empty 5 GHz channels.
- **Radios and saved.** The Wi-Fi radios, and saved scans (private, in `~/aiov2-captures`).
- **Survey.** What the internal radio hears in monitor mode: access points, devices, probing devices, deauthentication bursts (detection only) and how busy each channel is. It can save a capture that keeps no data payload, no key-exchange (EAPOL) frame and no authentication body, and a wardriving log exported as a WiGLE CSV. It never transmits and always puts the radio back.
- **Sense.** Notices when the Wi-Fi signals near the uConsole vary more than their baseline. Movement near a path is one cause; interference and a transmitter changing power are others. It is a coarse sensor, not a camera: it cannot see who, what or where. The chart shows how much the signal varies, in dB over its learned quiet level, with the lines where it counts as varying and as steady again; it is dashed where too few readings arrive to trust and left blank where none arrive. A thin second line shows how much the links vary together, which is agreement between links and not a location. The waterfall under it has a row for each link in the theme's own colours, where a stronger colour means more variation and nothing else.

Survey and monitor-mode sensing need the USB rail on and the `listening` feature. Sense includes the presence scope and, where the CM4 firmware supports it, CSI as an alternative source. Survey uses the shared wardrive logger for WiGLE exports. See [Wi-Fi and Bluetooth](Wi-Fi-and-Bluetooth).

[![Wi-Fi](img/app/app-04-wi-fi.webp)](img/app/app-04-wi-fi.webp)

### Bluetooth

When a passive scan receives an Auracast announcement, a list appears beneath the
Bluetooth table. Use the arrow keys or trackball to review the broadcast ID and
any advertised name, encryption status, quality, programme and language. Missing
encryption information is unknown. The app does not join a broadcast, play audio
or read encrypted content. When the report includes a complete Basic Audio
Announcement (BASE), each stream shows its BIS number, codec and any recognised
LC3 sample rate and channel locations. A standalone BASE has no broadcast ID.
The passive scanner does not request periodic sync, so these details may be absent.

The Bluetooth Low Energy devices advertising around you, heard passively on the internal card. It never sends a scan request, connects, pairs or advertises. A scan stops by itself.

- Each row has a name if the device sends one, who made it, what sort of address it uses and how strong its signal is here. The main scan also uses decoded advertisement hints and shows decoded fields in the row tooltip.
- It cannot tell you where a device is, how far away it is or who it belongs to.
- Phones, watches and earbuds change their address every few minutes, so one device can appear as several rows.
- It remembers fixed addresses heard on other days, and you can mark addresses as your own. Addresses that change are never stored.
- **Log with position** keeps a log with where the uConsole was. It needs the GPS rail on and a fix.
- Item trackers are named in the Says it is column from markers in their advertisement: Apple Find My accessories such as AirTags, Samsung SmartTag, Tile, Chipolo and Google Find My Device trackers. The tooltip says which marker matched. The label only names the kind of device the advertisement says it is. It says nothing about whose it is, where it is or whether it is following anyone, and hearing a tracker nearby is normal.
- **Trackers** swaps the table for the item trackers near you, whether each says it is away from its owner, how long it has stayed and what to do about it. See [Trackers near me](Wi-Fi-and-Bluetooth#trackers-near-me).
- Item trackers heard at several places: while a scan runs with a GPS fix, the app notes where the uConsole itself was each time an address named as a tracker is heard. If the same address is heard for 30 minutes or more at 3 places at least 100 m apart (the rule Kismet documents), its row's Known column says so, for example "3 places in 47 min", and its tooltip gives the facts. It may belong to someone travelling the same way. It says nothing about where the tracker is or whose it is. Trackers change their address, some every 15 minutes or so, and different addresses are never joined up, so a tracker that changes its address is not noticed and seeing no note means little. These notes are kept in memory only, never on disk, are forgotten after 48 hours without hearing the address, and go with Clear local data. A notification for it can be switched on in Settings; it is off to begin with.

See [Wi-Fi and Bluetooth](Wi-Fi-and-Bluetooth).

[![Bluetooth, before a scan](img/app/tab-bluetooth.webp)](img/app/tab-bluetooth.webp)

### Network

The wired link (cable, speed, address) and the hosts the system already knows about.

- **Listen 30s** is passive: it hears what hosts announce and sends nothing.
- **Sweep my subnet** and **Check ports** send traffic, so they ask first and only work on your own private network. Only use them on a network you own or have permission to look at.

[![Network, with no cable plugged in](img/app/tab-network.webp)](img/app/tab-network.webp)

The MAC addresses are covered in this picture.

Enable **Passive traffic monitor** in Settings > Network to listen on your own private wired subnet from Network. It shows traffic summaries with no capture saved. The same tab shows MQTT bridge status; configure the broker, topic and credentials under Settings > Network.

**Scan** runs nmap, a **Speed test** against your own server runs iperf3 and the traffic monitor runs tcpdump. They come with the optional **Network tools** feature and are not installed by default. When one is missing, the tab names it, its control says so in place of starting, and **Set up network tools** opens that feature in Settings > Features. Nothing is installed until you review and approve the packages there. The download speed test and the rest of the tab work without them.

A **4G modem** card appears when a USB modem is plugged in or a connection has been set up. It shows the state, the network and the signal, with **Connect** and **Disconnect**. See [4G modem](Wi-Fi-and-Bluetooth#4g-modem).

### MQTT and Home Assistant

I turn on **MQTT and Home Assistant** in Settings > Network, enter the broker
and choose sources. **Save broker settings** does not connect. **Start bridge**
saves the choices and starts publication for this session. **Stop bridge**,
turning the feature off or closing the app ends it. The desktop and CLI share
the same settings and only one session can run at a time.

I use a trusted local network because MQTT here is unencrypted, including
broker credentials. Editing the host or port clears credentials and sharing
choices. The app reads existing battery, rail, GPS, sensor and mesh data. It
does not start a receiver. GPS shares fix status and satellite count. **Share
my GPS position** adds this kit's coordinates. Mesh reports contain recent
signal and battery measurements without messages or positions. Sensor and
node names use local aliases.

Home Assistant discovery uses retained configuration under `homeassistant`.
Measurements use the selected base topic and are not retained by the bridge.
Stopping publication does not delete earlier history from Home Assistant.

<!-- image: tab-network-traffic.png - passive traffic and MQTT status -->

### GPS, LoRa and SDR

Each has its own page, with pictures: [GPS](GPS), [LoRa Mesh](LoRa-Mesh), [SDR](SDR).

### Flipper and Marauder

The Flipper tab has the status, the live screen, a row of tools, the SD card (Files), the apps it can launch (Apps, Get apps) and GPIO.

The **Tools** row at the top right has the everyday jobs as plain buttons:

| Button | What it does |
|---|---|
| **Send a file to the Flipper** | Pick a file and it is sent to the folder open under Files, after one question. An existing file with that name is not replaced, and the checksum is checked afterwards. |
| (drag and drop) | Drop one or more files anywhere on the page to send them the same way, one after another, after one question that names them. Folders, and files with names the Flipper cannot take, are left out and listed. At most 20 at once. |
| **Browse its files** | Opens Files and lists the folder again. |
| **Device report** | Asks the Flipper again and shows its hardware, firmware, origin, battery, SD card, the Bluetooth LE radio stack it reports, and what is known about Wi-Fi. |
| **Wi-Fi board check** | A Flipper Zero has no Wi-Fi of its own and cannot say what is on its header, so the only check is through its USB-UART Bridge app. With the bridge running, this says whether a Marauder board answers. Otherwise it says what to do first: open GPIO > USB-UART Bridge on the Flipper, then press it again. |
| **Listen for 10 s** | Listens on the chosen sub-GHz frequency (433.92, 868.35, 315 or 915 MHz) with the Flipper's own radio and says how many packets the Flipper decoded and which protocols it named. Receive only: the one command sent is the Flipper's `subghz rx`, followed by Ctrl+C. Keys, serials and button codes are not shown. The Flipper must be on its home screen with no app open. |
| **What is saved on it** | Counts the NFC, RFID, infrared and sub-GHz files on the SD card. **Show names** lists the file names of one kind. No file is opened, so no key, card or code is shown. |
| **Copy Marauder logs** | Copies the logs and captures the Flipper's Marauder app has saved to your private captures folder. Ones you already have are skipped, and nothing on the Flipper changes. |
| **Start the bridge** | Starts the Flipper's USB-UART Bridge, after one question, so the Marauder tab can reach a Wi-Fi board. It opens GPIO on the Flipper and presses OK once. Press Back on the Flipper to end it. |

Under **Get apps**, pick an app and press **Look it up**. The app asks Flipper's own catalogue for the build that fits this Flipper's firmware, and shows its version and checksum before it installs anything.

A tool the plugged-in Flipper cannot use now is left out of the row and not shown greyed: in USB-UART Bridge mode only the Wi-Fi board check is there, and with no SD card there is no sending or browsing. Nothing in the row transmits, pairs or switches power. **Device report** also says whether the Flipper is charging.

The live display is fed by one stream from the Flipper and draws each changed frame as it arrives. It used to ask for one picture a second, and each of those started a new program and a new session with the Flipper. The stream has been checked against a simulated Flipper only, and still needs a check on a real one. While the tab runs another command (a listing, a transfer, a listen) the display pauses and gives up the port, then carries on. While the display is on, the Status card is read again about once a minute, not at every refresh, because each read has to pause the display; Refresh and the tools read it straight away.

- **About this Flipper** shows what the Flipper reports about itself: hardware, firmware version and build date, branch, origin (stock or a fork, as the Flipper states it, never guessed) and radio stack.
- A feature the plugged-in Flipper cannot do is greyed, with the reason in its tooltip and under the About block: everything while it is in USB-UART Bridge mode, the file browser and transfers when it reports no SD card, and the live display and transfers when its firmware reports no RPC version. If the Flipper has not described itself, nothing is greyed.
- On Refresh the tab reads the Flipper's clock and says how far it is ahead of or behind this computer. **Set Flipper clock from this computer** asks first, then sets it to this computer's local time (the Flipper keeps no time zone) and reads it back. The clock is never set any other way.
- When a `.sub`, `.ir`, `.nfc` or `.rfid` file is copied to the uConsole, the message adds one line from the copy's header, such as the frequency and protocol, the signal names or the stated card type. Keys, UIDs, codes and raw samples are never shown.

The Marauder tab runs the passive Wi-Fi scans of an ESP32 Marauder board; no attack, spoofing or portal commands exist in it. See [Companion Devices](Companion-Devices).

### Tools

The small offline tools you use rather than set. They sit on a tab of their own, before Everything: **Utilities**, **Checks** and [**Room check**](#room-check). The [Security tools](#security-tools) and the [Tool index](#tool-index) are pages here too, once you switch them on.

**Utilities**

- Stopwatch with start, pause, lap times and reset.
- Antenna length calculator. Enter the frequency to see quarter, half and five-eighths wave lengths.
- Password generator with a choice of 8 to 128 characters, optional symbols and a Copy button.

**Checks**

- **Run self-check** exercises the built-in decoders against known fixtures and displays the results.
- **Check local models** checks transcription and chat requirements without loading a model or downloading anything.

Nothing on this tab is a preference, so nothing here is saved. These tools were in Settings before, on the Utilities, Platform and Debug pages.

<!-- image: tools-utilities.png - stopwatch, antenna calculator and password generator -->
<!-- image: tools-checks.png - the built-in decoder self-check and the local model check -->

### Settings

The [Settings](Settings) page of this wiki lists every page and control. Settings is the last tab by default. Its row of page tabs is larger than the inner tabs on other pages, so a page is easier to pick. Settings groups preferences into pages. On/off preferences use the same pixel-style I/O switches as the rail controls. The bottom status bar is borderless.

[![Settings](img/app/app-06-settings.webp)](img/app/app-06-settings.webp)

### Help

The tabs with their number keys, the keys, each rail's key with whether that rail is on now, the uConsole's buttons, and the companions: Flipper, gamepad, USB rail and the internal Wi-Fi and Bluetooth card.

[![Help](img/app/app-07-help.webp)](img/app/app-07-help.webp)

#### What works on my kit

**Help > What works on my kit** goes through each feature and says where it stands:

| Word | What it means |
|---|---|
| Ready | Its part and its programs are here, and it has been seen working on a uConsole with a real signal or device |
| Bench tested | Everything it needs is here, but it has only been tested with recordings or pretend devices |
| Set up | Something is missing or switched off. The key beside it opens the right place, and nothing is installed until you agree |
| Needs a part | It needs hardware that was not found, and the line names it |
| Not known | It could not be checked |

Nothing is switched on to look, so a part whose rail is off can look as if it is missing. Switch the rail on in Home and press **Check again**. The page opens by itself once after a first install. It is in the Tool index and on the kit test's results too, and `aiov2_ctl --what-works` prints the same list.

#### What's new

After an update, a small card lists the main changes once. **Read more** shows the newest lines of the changelog.

### Credits

Beside Help, the Credits panel thanks Vileer (Vileer / Hacker Gadgets) for the original code and hardware, along with other contributors. Press **Play** for rolling credits and a chiptune, and **Stop** to end them. See [Credits](Credits).

### Wiki

This wiki, inside the app, read from the copy that came with the install. It works with no network. The list of
pages is on the left and the page on the right; a link to another site opens in your web browser.

Above the page are **Previous** and **Next**, which walk back and forward through the pages you have read, the way
a web browser does: following a link from the middle of the trail drops whatever was ahead. **Find** opens a small
bar for searching within the page you are on. Type and it jumps to the first match and counts them; the arrows step
between matches, and Done or Esc closes it and hands the arrow keys back to scrolling the page.

The pictures are a separate feature, "Wiki pictures": about 3 MB, downloaded once. Without them each picture
is replaced by a line saying what it shows. Add either in Settings > Features or with
`sudo aiov2_ctl --install --only wikipics`.

![](img/app/divider.webp)

### Apps

Off until you switch it on: **Settings > General > Show the Apps tab**. It shows the programs installed on the uConsole as a grid of tiles, the same ones the desktop's menu shows, whether they came from a package, a Flatpak, a Snap or an entry you added yourself. They are sorted into the menu's sections, one sub-tab each, with **Games** first, then Internet, Office, Graphics, Sound & Video, Programming, Education, Accessories, System, Settings and Other. A section with nothing in it is left out.

Choose a tile and press **Open**, `Enter` or **A** to start it; a program that draws in a terminal is opened in one. The D-pad and the arrow keys move from tile to tile in all four directions, up to the sub-tabs and down to the buttons. **Look again**, `R`, or **X** on the gamepad rereads the list after you install or remove something.

The **Store** sub-tab searches apt and Flathub packages and lists suggested apps, including Greenlight for Xbox streaming, Moonlight, Steam and Steam Link. Select an available package to install it or an installed one to remove it. See [Applications](Applications) for package management and game streaming options.

[![Apps](img/app/app-08-apps.webp)](img/app/app-08-apps.webp)

[![Moving through the Apps grid with the D-pad](img/clips/apps.webp)](img/clips/apps.webp)

### Media

The recommended Media feature browses local music by artist, album and track. Videos and Downloads have flat lists. Open a track or video in fullscreen, then move the ball to reveal playback controls. Audio keeps playing when you change tabs. The left-edge now-playing drawer controls Media or FM Radio from anywhere in the window. Video continues in picture-in-picture when you leave Media. See [Media player](Media-Player) for cover art, the visualiser and returning from fullscreen.

### Terminal

The recommended **Terminal** feature supports multiple shell tabs. A real, interactive terminal inside the app, so you
can work in a shell without leaving the window or opening a second terminal program. It runs your own login shell
in a pseudo terminal, as you and never as root, so full-screen programs such as `top`, `nano` and `less` work
here. This is where the small shell that used to live in the drawer has gone.

### GPS time

In GPS > Live, **Refresh** reads chrony's selected source, local stratum and
clock offset. A network source means the system is using network time.
An unavailable reading gives no evidence of a lock.

Turn on **GPS time discipline** in Settings to see setup controls. Refresh to
compare the GPS fragment on disk with the choices for the next Apply. Neither
is proof of live NTP reachability. **NTP adapter...** lists adapters. Choose
one and review its exact client networks. Untick the old adapter to change it.
Older selections with multiple adapters stay saved until you narrow the list.

Chrony's [binddevice directive](https://chrony-project.org/doc/4.6/chrony.conf.html)
supports one Linux interface and affects all its NTP and NTS server sockets.
Unticking the last adapter and applying removes this fragment's binding and
client rules. Review other chrony rules first, as removing the binding may
make other services available through additional interfaces.

**Apply GPS time** replaces the app's chrony fragment and restarts chrony
after confirmation. It can adjust the system clock. The default uses gpsd.
Select direct PPS only after checking that the pulse on `/dev/pps0` comes from
GPS. That device name alone cannot establish the board wiring. Switching the
setting off hides the controls and leaves the applied configuration in place.

`aiov2_ctl --gps-time` only reads status. The CLI's `--apply` preserves the
exact client networks and binding already in the app's file. Older files with
only subnet rules stay unbound until you choose an adapter in GPS and apply.
Pending GUI selections never grant access through the CLI. Unrecognised files
are left alone. Add `--pps` for a verified direct input.
If the restart fails, the file may already have changed. Check the service
and refresh the status before relying on the clock.

### Local AI

The easy way is the **Local AI model** feature in the installer or in
**Settings > Features**. It downloads Qwen2.5 1.5B Instruct (Apache 2.0, 1.1 GB)
and builds its llama.cpp engine as your own user. Both are checked against fixed
checksums. It asks again before the big download. The model answers offline, and
Squelch can use it too. Removing the feature deletes that model and
the engine, and leaves any other model alone. See [Squelch](Squelch).

You can also use a trusted GGUF file you already have. Create
`~/.local/share/aiov2_ctl/models/`, place your model files directly inside it and
restart Ops. The Python environment running Ops needs `llama-cpp-python` available
in isolated mode. Alternatively, create a private virtual environment at
`~/.local/share/aiov2_ctl/chat-runtime` with the same Python as Ops, set its
directory permissions to 0700 and install the binding there. Keep the default
interpreter symlink. Only the offline model worker and its package check use
that environment. User-site and `PYTHONPATH` packages are excluded. Nothing is
downloaded. The picker puts LFM2.5 2.6B Q4_K_M first when it recognises the filename.

Press **Refresh** to find new files while the tab is open. **Set default** saves
only the selected filename and backend in Ops settings. If that choice disappears,
select another model explicitly or restore the missing file and press **Refresh**.
The local adapter is llama.cpp. Settings cannot load plug-ins or remote URLs.

Choose a model and press **Send**. **Stop** cancels generation. The model loads for
each reply and is released afterwards. The chat keeps up to four earlier exchanges
as context and trims older ones to fit. **Clear** or a model change drops the
transcript. The app does not save chats to disk. Replacing a model under the same name
clears its previous conversation when you refresh. If a change is detected
on Send, review the model and press **Refresh** before trying again.

Choose **Battery and charger**, **Board rails** or **Include radio states**
to use readings already held by Ops. **RAM and storage** reads the available
memory and the free space where Local AI's models are stored. It shows ranges
of 128 MiB without paths or process names. A model can need more memory
than its file size suggests. Press **Send** and check each preview.
Cancelling any preview cancels the whole question. If a reading changes,
becomes unavailable or takes over 30 seconds to approve, nothing is sent.
Your draft stays in the field for another attempt. The controls reset after
each attempt. No coordinates, device names or received messages are attached.
A completed question with readings and its reply stay visible until cleared.
Neither is included in later prompts. Choose the readings again for a follow-up.

The menu beside the question starts at **No check**. Choose **Kernel** for the
Linux release and processor architecture or **Cached network** for the last
connection state reported by NetworkManager. Neither contacts a server or
changes a device. A check and the reading boxes are separate choices.

Press **Send** to review the exact command. **Run once** reads the result.
Review it and choose **Include once** to attach it to this local question.
If you cancel, the question stays in the draft. Approval expires after 30
seconds. This exchange stays out of later prompts. Remote profiles have no
access to these checks. The model can suggest a check but cannot run it.

After a local reply, the time shown includes starting the worker and loading the
model. To compare models use the same question with a cleared conversation.
If the question and selected readings alone exceed the prompt budget, shorten
the question or deselect a reading. Ops keeps the draft.

Choose **Display suggestion** beside a local question and ask to turn
**Reduce motion** or **Edge glow**
on or off. Only this question is used, without earlier messages or readings.
If the entire reply matches one of those four choices, a review
button appears for 30 seconds. Review the setting, then choose **Apply once**
or cancel. Starting a draft or changing models clears the offer. A remote
reply or an exchange with readings cannot offer a change. The setting uses
the same save path as Settings. Check for a save warning before relying on
it after a restart.

Replies are plain text and cannot operate the
shell, network or rails. Power warnings or stale battery readings block new requests
and stop a running reply. Performance on the uConsole still needs measurement.

#### Optional remote questions

For a trusted HTTPS service that accepts chat completions without credentials,
put a file such as `office.remote.json` in the models folder and press **Refresh**.
Replace the example destination and model with your own.

```json
{"endpoint":"https://example.test/v1/chat/completions","model":"org/model:small"}
```

Choose **Remote HTTPS** explicitly. You cannot make it the default. Press **Review…**
to check the destination, model and question, then **Send once** within 30 seconds.
Cancel is the default. The server sees your connection and may retain the question.
Each request includes one question, with no earlier messages or device readings.
Radio silence blocks remote requests. **Stop** ends the wait but cannot recall a
question already sent. There are no automatic retries or redirects.

### AI Console

AI Console appears beside Terminal (or its nearest available tab), with a card each for Claude Code and Codex. The card's button is always the next step:

1. **Install** shows what it will download and run, and asks first. It uses the maker's own installer, needs no root and no Node, and puts the tool in `~/.local/bin`. Expect about 350 MB for Claude Code and 200 MB for Codex.
2. **Sign in** runs the tool's own sign-in in the console. AIO never sees or stores your account details.
3. **Start** opens a session, running as your own user. **Stop** ends it.

After you sign in, AIO offers once to connect the uConsole's controls to that assistant. **Connect controls** does the same later. It adds one entry, named `aio`, to the tool's own settings; `claude mcp remove aio` or `codex mcp remove aio` takes it out.

The CLI handles its own account, permissions and network access. See [Ops Console](Ops-Console) for SSH and headless use.

#### Links and sign-in pages

Web links are underlined in Terminal and AI Console, including long ones that run over several lines. Tap one, press **Links**, or press **Ctrl+Shift+O**. You see the site's name first, then choose your own browser, a small IGA window over the app, or copying the link. IGA is offered when the Browser feature is installed.

Google and some other sign-in pages refuse a browser that is built into an app. Choose **Open in my browser** for those.

If the browser does not bring you back signed in:

- **Claude Code:** the page shows a code. Copy it, return to AI Console, press **Paste** (or **Ctrl+Shift+V**), then Enter.
- **Codex:** it waits for the browser on this same uConsole, at `localhost:1455`. If that does not work, press **Stop**, then **Use a code**. Allow device codes in your ChatGPT security settings first.

### Radio

A retro FM tuner beside SDR, sharing the one dongle: a lit dial, presets and a signal meter. It is opt-in and receive only. See [Radio](Radio).

### Satellites

Upcoming satellite passes for your position, with one tap to tune to a pass on the shared receiver. It is opt-in and needs the SDR and GPS rails. See [Satellites](Satellites).

### Decoders

An operational receive-only decoder panel. Start and stop supported receivers, view results, decode SAME alerts and classify sub-GHz survey captures and remotes. Other cards show tool readiness. See [Decoders](Decoders).

### Transmit

A page that builds frames and previews them without sending, and a HAM key for a licensed operator. The kit has no transmit radio, so the key does nothing until you add one, set your callsign and turn on **Allow sending**. Every path runs through the one audited transmit guard. See [Transmit](Transmit).

### Favourites and Files

Favourites uses the same saved-items store as SDR stations and Radio presets. Each frequency, channel or place has a Go action. Files browses the capture catalogue shared with Media and keeps short notes. Both are opt-in. See [Saved Items](Saved-Items).

### Comms plan

Your PACE plan, check-in times, contacts and repeaters in a private file, with a list of UK channels to listen to. Opt-in and receive only. See [Comms Plan](Comms-Plan).

### Map

Aircraft, ships and APRS stations your own receivers have heard, on a map kept on the uConsole. **Offline maps** on the same tab saves an area for use with no signal. Opt-in. See [Offline Maps](Offline-Maps).

### Power

Battery, power draw and the rails, with the power profiles, a report, light sleep, a benchmark and the **Radio silence** switch. On to begin with. See [Power Tools](Power-Tools) and [Power & Telemetry](Power-&-Telemetry).

### Together

Places, their weather, world moments, radio stations and KiwiSDR receivers from my site to.gether.earth, and a local encyclopedia of what you opened. It is there when the Together feature is installed. See [Together](Together).

### IGA and Ghost hunt

[IGA](IGA-Browser) is a small web browser, and [Ghost hunt](Ghost-Hunt) is a toy that cannot detect anything. Each is there when its feature is installed.

### Squelch

Not a tab, but a face at the top right that you can talk or type to from any of them. Off until you turn on **Show Squelch** in Settings > Accessibility. See [Squelch](Squelch).

### Occupancy

Leaves the SDR sweeping one band for hours and draws what was busy, and when. Opt-in. See [Occupancy](Occupancy).

### Library

Reads your own PDF, EPUB, text, Markdown and Kiwix books with no network. Opt-in. See [Library](Library).

### Windows

A card for each open window with its running time, processor and memory, to switch to or close from the D-pad. Opt-in, and it depends on what the desktop allows. See [Open Windows](Open-Windows).

### Offline maps

Press **Offline maps** on the Map tab to save map tiles for an area to disk, so the map can be drawn with no signal. It was a tab of its own before. See [Offline Maps](Offline-Maps).

### Web access

An opt-in status page a paired phone can reach over the local network. I can separately allow signed-in browsers to change motion, edge glow, glow colours, contrast and depth controls during the current HTTPS session, and with a second permission the GPS, SDR and USB rails. See [Web Access](Web-Access).

### Room check

**Tools > Room check** walks you through checking a room, a step at a time. Every step only listens. It points out things **worth a look** and says why. It never says it found a bug, and it cannot show that a room is clear.

1. **Wi-Fi.** The survey listens for a minute. Addresses registered to a camera maker are listed. The makers are matched by their IEEE names: Hikvision, Dahua, EZVIZ, Uniview, Tiandy, Axis, Reolink, Vivotek, Hanwha Vision, Mobotix, Verkada, Arlo, Amcrest, Swann, Lorex, Ring, Blink, Wyze and GoPro. The maker is not proof of a camera. Plenty of cheap cameras use an ordinary Wi-Fi module or a private address, and those are missed.
2. **Bluetooth walk.** Carry the uConsole. Listen in the room, walk out, then come back, a minute each. A device that fades by 10 dB or more outside and returns with you is listed. Televisions, speakers and lights do the same.
3. **Trackers.** Uses the same walk to list trackers that say they are away from their owner. See [Trackers near me](Wi-Fi-and-Bluetooth#trackers-near-me).
4. **Radio carriers.** The SDR sweeps the FM, PMR446, 433 MHz and 868 MHz bands. A carrier is listed only when it is steady and at least 10 dB stronger than in another look (20 dB on the FM band, where stations fade), so press **Look in another room first**, or compare with one kept from before. The last five looks are kept on the uConsole. Fox hunt on the SDR tab helps you walk towards one.
5. **Network.** Reads the devices the uConsole has already talked to on its network and lists camera makers. That is often only the router, so a camera on the same network may not be listed. Nothing is sent. Join the room's network first.

The one minute, 10 dB and half-of-the-passes figures are my own working figures, not a standard.

The usual question comes first when a rail is off. A step without its hardware is skipped, and the report says so. **Save report** writes a private text file to Files > notes. It never holds an address. What a device calls itself goes in only if you tick it. **Clear local data** removes the kept looks. Saved reports stay until you delete them.

It misses anything that is switched off, wired, recording to a card or sending only now and then, and anything above the SDR's range, such as mobile data or 2.4 and 5.8 GHz video.

### Security tools

Enable **Security tools** in Settings > Tabs for a Security page in the Tools tab. It lists the network, web,
password and wireless tools in four groups, says which are installed, and points to the installer group for the
rest. It works the same on Debian and Kali.

Opening a tool shows its help in a new terminal and leaves a shell there. A preset, such as "Who is on my network",
asks for what it needs, suggests this kit's own networks, gateway and interfaces, then types the command at a new
prompt. Nothing runs until you press Enter. Tools that can knock devices off the air have their help only. What you
type is kept in `~/.config/ops_gui/sectools.json` as suggestions for next time; "Forget what I typed before" removes
it. The page needs the Terminal feature. Use it only on systems you own or have written permission to test.

### Tool index

Enable **Tool index** in Settings > Tabs for a Tool index page in the Tools tab. It was a tab of its own before,
and asking Squelch for the tool index or pressing a saved shortcut still opens it. Search by name, alias or decoder program.
The Tool index button in Help carries your search across. Select a result to see its
location and choose **Go** to open a visible tab. The index includes the registered
decoder cards and the optional switches in Settings. It refreshes installer status in the background
each time you open it. Check Decoders for the individual programs each card needs.
The remaining groups explain what is left out on purpose and what belongs only to
PortaPack hardware.

## Settings pages

These are notes on the pages that need more than a line. [Settings](Settings) has the full list.

### System

Open **Settings > System** to view SSH, network time and the time zone. Enabling SSH starts the Debian listener and enables it at boot. Disabling it may interrupt remote access. Network time controls automatic clock synchronisation. Choose a listed time zone and press **Apply time zone** to change it. Changes use the operating system’s authorisation prompt and the panel reads the actual state afterwards. **Refresh system settings** checks for changes made elsewhere.

### Accessibility

Under **Trackball click**, **Trackball press acts as left click** defaults on for the built-in uConsole mouse. A short press selects the item or activates the button under the pointer. Switching it off restores the normal middle-button action. You can turn it back on with a separate left button or keyboard focus and Space. The choice is saved immediately. Under Wayland an external mouse on the same seat can share this middle-button mapping.

The switch just below enables hold-for-right-click. With both switches on, hold over a rail card and release to open its context menu. Holding over a blank area keeps you on the same screen. Press **Esc** or **B** to go back. Choose 300, 500 or 800 ms. The delay is saved separately.

[![Trackball click switches and hold delay](img/app/trackball-click.webp)](img/app/trackball-click.webp)

### General

The display (light, dark or following the system; high contrast; the background as a dotted gradient, one flat colour or solid black; a font from the uConsole in place of the app's own), the feature colour used for borders and highlights on every screen, whether to show the Home tab, whether to show the Apps tab, whether to open in full screen at login, a screensaver (which one, and after how long), how often the app checks the hardware, and whether the tray icon starts when you log in.

[![Settings > General](img/app/settings-01-general.webp)](img/app/settings-01-general.webp)

High contrast, then the plain and black backgrounds:

[![High contrast and the plain and black backgrounds](img/clips/looks.webp)](img/clips/looks.webp)

The screensaver is off until you switch it on here. Choose which one and how long to wait (1, 2, 5, 10 or 30 minutes); Show brings it up straight away. After that long with nothing touched it covers the app's window. Any key, button, click or movement of the pointer takes it away, and that touch does nothing else. It only draws: no rail is switched and nothing is saved.

[![Settings > General: the screensaver's options](img/app/settings-01-general-screensaver.webp)](img/app/settings-01-general-screensaver.webp)

Mandelbrot is a steady, endless dive into the set, in a vivid spread of hues built from your feature colour. It always fills the screen, and steers its zoom towards the detail at the edges rather than into flat areas, so it never runs out of places to go and never bottoms out: it keeps its bearings far below the depth ordinary floating point can hold. Here a minute and a half of it is played back in a few seconds; on the uConsole it glides:

[![The Mandelbrot screensaver diving into the set](img/clips/screensaver.webp)](img/clips/screensaver.webp)

System shows the processor, temperature, memory and disk, with the last three minutes of processor and temperature as graphs:

[![The system screensaver](img/app/saver-system.webp)](img/app/saver-system.webp)

Starfield (most stars plain, one in four in the feature colour and one in twelve in its partner colour), falling code, a clock that drifts so nothing stays lit in one place, and Signals, which draws what the Wi-Fi, Bluetooth, mesh and GPS radios are already hearing as bars of signal strength (it starts nothing, and the SDR is left out):

[![The starfield screensaver](img/app/saver-stars.webp)](img/app/saver-stars.webp)

[![The falling code screensaver](img/app/saver-rain.webp)](img/app/saver-rain.webp)

[![The clock screensaver](img/app/saver-clock.webp)](img/app/saver-clock.webp)

### Notifications

What to tell you about, as pop-up notices inside the app and, if you want, desktop notifications too. New SAME weather and emergency alerts can appear here even while another tab is open. See [Decoders](Decoders). **Send a test notice** shows what one looks like. Mesh notices need the LoRa rail on.

[![Settings > Notifications](img/app/settings-02-notifications.webp)](img/app/settings-02-notifications.webp)

### Dashboard

What shows along the bottom status bar, which is on every screen, Home included. Tick the items you want. **Reset to the defaults** puts it back.

[![Settings > Dashboard](img/app/settings-03-dashboard.webp)](img/app/settings-03-dashboard.webp)

### Power

Which rails come on at boot, and the measured power of each rail, with **Clear measurements**. Rails stay off at boot unless you choose otherwise with `sudo aiov2_ctl --boot-rail GPS on` (or `off`). On a CM5, **Fan** sets the [fan curve](Power-Tools#fan-curve-on-a-cm5).

[![Settings > Power](img/app/settings-04-power.webp)](img/app/settings-04-power.webp)

### LoRa

Switching the LoRa rail on manually starts `meshtasticd`. To start the mesh at boot, save the LoRa rail as on and enable service autostart with `aiov2_ctl --mesh-on-boot`.

**Ask for acknowledgement** is off unless you switch it on. When it is on, each message you send asks for an acknowledgement and the mesh retries a message that is not acknowledged, so the radio sends more. See [LoRa Mesh](LoRa-Mesh).

**Radio owner** hands the radio to Meshtastic, MeshCore or Reticulum, and **Quick replies** keeps messages you send with one press.

[![Settings > LoRa](img/app/settings-05-lora.webp)](img/app/settings-05-lora.webp)

### Wi-Fi

Saved scans, which are kept private to your account, the optional **Ask Claude to explain a finding** and the **Flock camera watch**. Both are off to begin with.

[![Settings > Wi-Fi](img/app/settings-06-wi-fi.webp)](img/app/settings-06-wi-fi.webp)

### Flipper

Everything Flipper related is optional and only appears when one is plugged in.

[![Settings > Flipper](img/app/settings-07-flipper.webp)](img/app/settings-07-flipper.webp)

### Features

I check **Installed release** in the Updates card for the release on disk. It matches a local release tag or cached release reference to the exact checkout and checks the installed controller fingerprint. Local changes, missing or conflicting labels and mismatched controllers are shown separately. The comparison itself stays offline. **Settings > Debug > Prepare report** includes the full controller SHA-256 and the controller's own version string, which can still be a development version.

What the installer has set up, with a button to add or remove each feature. Adding or removing one runs the same installer as the command line and asks first. Removing never uninstalls a package, switches a rail or deletes your saved settings. **Open the installer window** does several at once and repairs what is missing. The update channel is here too: **Switch channel** moves between stable and beta, and switching to beta turns on crash saving. If an update was left unfinished, a note says which kind: a newer version fetched into the checkout but never put in place (the old one is still running), or a new version in place whose installer has not run. Update finishes either. A feature whose packages have updates waiting, or are missing, says so ("2 updates", "1 missing") and has an **Update** button that updates only that feature's packages. **Refresh package lists** fetches fresh lists, the one step that contacts the package servers. See [Installation](Installation) and [Updates and Channels](Updates-and-Channels).

[![Settings > Features](img/app/settings-08-features.webp)](img/app/settings-08-features.webp)

### Updates

The system's own package updates, read from the package lists already on the uConsole: how many are waiting, the list, which need a restart (kernel, firmware or bootloader) and what a full upgrade would do on top. **Install updates** runs a plain upgrade in the page, with apt's output shown as it runs and a result line at the end that says whether to restart. On battery the button is off: plug in the charger first. A full upgrade is only done from a terminal. See [Updates and Channels](Updates-and-Channels).

### Debug

- **Keep a local log** defaults to on for beta and off for stable until I save a choice. Field logs can contain GPS positions and stay out of the report.
- **Save crash reports** controls local crash capture separately.
- **Prepare report** shows a preview. I review it for private details before sharing. **Open a GitHub issue** copies the report for me to paste.
- **Find this crash on GitHub** searches for reports with the same crash code.
- **Delete local data** removes local logs, crash reports, remembered Bluetooth addresses, saved Flock sightings, recent encyclopedia entries and Everything sessions, including bookmarks, recovery files and exports in the session folder. Encyclopedia entries you saved are kept.

Logs are under `$XDG_STATE_HOME/ops_gui`, normally `~/.local/state/ops_gui`.

See [Reporting Problems](Reporting-Problems).

[![Settings > Debug](img/app/settings-09-debug.webp)](img/app/settings-09-debug.webp)

### Watch list

Words, callsigns, aircraft, ships, pagers, mesh nodes and distress beacons to look out for in what the decoders hear. You get a notice when one turns up, and a short tone too if you switch **Alert tones** on in Settings > Audio.

### SDR

The band plan, which program has the dongle, which receiver to use and the converter on its antenna lead, RDS, VOR and fox hunt, the rigctl server, and the switch for the Radio tab. See [SDR](SDR).

### Transmit

Shows the Transmit tab and holds your station callsign. The tab is off by default. The kit has no transmit radio of its own, so nothing can be sent until you add one. See [Transmit](Transmit).

### Map

Whether the Map tab is shown, and its tile source. **Save offline area** opens the same controls as **Offline maps** on the Map tab. See [Offline Maps](Offline-Maps).

### Tabs

The optional tabs and pages, each off until you switch it on: Satellite passes, Spectrum occupancy, offline map tiles, Comms plan, Favourites, Files and notes, the Offline library and its folders, Windows, the Tool index and the Security tools page. The page also says where the switches for the other tabs are. See [Saved Items](Saved-Items) and [Open Windows](Open-Windows).

### Audio

- **Output** chooses where everything plays, and moves what is playing now with it. The volume is the uConsole's own, the same one as in the player and in Squelch's view. **Test sound** plays two short notes.
- **Input** chooses the microphone for Squelch, dictation and every other program. **Input gain** goes from 0 to 150 percent. Above 100 the hiss grows with your voice. The blocks show how loud you are, with the highest held for a moment. **Record 3 seconds** plays you back to yourself.
- **Talking** sets how the microphone listens everywhere in the app: push to talk, press to start and stop, or hands free. See [Push to talk](Squelch#push-to-talk).
- **Sounds** has the app's own sounds, below.

The microphone is on while this page is in front, to move the blocks, and off as soon as you leave it or Squelch needs it. Nothing it hears is saved: the three seconds stay in memory until they have been played.

The system's choice wins. If you pick another output or microphone outside the app, even while the app is closed, the app takes that as your choice and shows it here. A device you chose that was unplugged is used again when it comes back, as long as nobody has picked another one since. When no sound server is running the page says so and its controls are off.

**Alert tones** play when a watch list or Flock hit comes in, at the **Alert volume** you set. **Quiet mode** silences those tones and nothing else: notices still show, and button sounds, speech and media still play. **Button and toggle sounds** is separate.

### Mesh and GPS

MeshCore as a second mesh engine, its separate switch for sending, and the GPS time controls. All are off by default. See [MeshCore](MeshCore).

### Network

The MQTT and Home Assistant bridge with its broker settings, and the passive traffic monitor.

### Phones

iPhone charge control, the Bluetooth tether keeper and phone web access. The Power tab shows the charging and tether status. See [Web Access](Web-Access).

### Steam

The uConsole gamepad for Steam, the button preference for Steam Link and the [Steam Link Wi-Fi hint](Steam-Link).

## Notification history

Open **Settings > Notifications > Open history**, or choose **History** in the drawer. Filter by source or severity to find a missed notice. Each row shows its time and severity in text. Opening history clears the unread count. History stays in memory for the current app session.

## Tab help and shortcuts

Select **?** next to the top tabs to see what the current tab does and which keys to use. The number shortcut follows your tab order. On **Help**, type a word or key into **Filter Help** to narrow the list. Clear the field to see all entries again.

## Motion and reading preferences

In **Settings > Accessibility**, **Reduce motion** opens the activity drawer and pop-up notices without sliding and moves switches directly to their new positions. **Notice duration** sets how long new informational pop-ups stay visible. Pop-ups that ask for a decision stay open until answered. The **Reading preset** uses 24-pixel Spleen text for Settings labels and stacks Settings cards in a single scrolling column.

## Screensavers

**ASCII reef** is a scene made entirely of text characters in your theme's colours: a fish that lives in an anemone, a crab that raises its claws when the fish comes close, a jellyfish drifting over, weed and bubbles. It is worked out as it goes, so it never plays the same way twice, and it draws less often on a smaller computer that cannot keep up. There is no sound. It follows the look and behaviour of [ASCII Reef](https://github.com/a0s/ascii-reef) by a0s, a macOS screen saver under the MIT licence.

**World globe** is the world turning slowly in your theme's colours, one turn in about a minute and a half, with day, twilight and night where they really are now. It works with no signal and draws less often on a smaller computer that cannot keep up. The coastlines are made with [Natural Earth](https://www.naturalearthdata.com/).

**Liquid blobs** is a slow moving pixel saver. Choose it under **Settings > General > Screensaver** or use **Try** to preview it. On compatible Wayland desktops with swayidle, the timeout follows desktop input even after you close AIO. The first supported run registers a per-user autostart entry for later logins. AIO falls back to its window idle timer when swayidle is unavailable. The Signals saver always uses the in-app timer because it reads the app’s current radio data.

The selector also lists standalone screensavers registered by installed applications with the Screensaver desktop category. Choose **Desktop lock timeout** to add a swaylock deadline measured from the same desktop idle start. It is off by default. An earlier or equal lock takes priority over the saver. Changing the setting replaces the AIO deadlines without changing separate lock services or display power management.

Enabled optional tabs appear in the tab strip straight away. Apps, Wiki, Ghost hunt, IGA, Media and Terminal build their pages when you first open them and keep the page when you switch tabs. Background services such as mesh notifications can run before you open their tabs.

## Capture storage

**Settings > General > Capture storage** shows the saved total, space used by kept files and available disk space. **Capture retention** is off by default. If you set an age limit, starting an Everything recording clears older ordinary capture logs and exports. Bookmarks and recovery files are kept.

## Display

Choose Pixel or one of Spectral's Orbiter, Cyber and Terminal looks in **Settings > General > Display**. **Depth controls** adds raised caps, recessed keyways, cassette-style function keys and circular keys. **Edge glow** defaults on and remembers my choice. I choose Stock or AIO v2 and identify USB sockets in the [port activity settings](Spectral-Skin#edge-glow). Theme and skin changes reuse cached assets and tab painting, skip redundant restyling and defer hidden page recolouring. Decoder tool lookups are cached and idle checks avoid unnecessary work. See [Spectral Skin](Spectral-Skin).

<!-- image: settings-display-skins.png - the skin selector -->

### SDR recordings in Media

On SDR, press **REC IQ** for raw cu8 samples and a JSON note with capture settings, or turn on **Listen** and press **REC AUD** for mono WAV. Press the same button again to finish. A retune also ends recording. At 2.4 MS/s, I/Q takes 288 MB per minute plus the note. At 48 kHz, mono audio takes about 5.76 MB per minute.

#### Compare waterfall speed with I/Q off and on

1. Keep the SDR tab visible with a steady signal, both recordings off and no
   scheduled captures due. Use the same power source and SD card throughout.
   Wait for the waterfall to settle. Right-click it and choose **Measure
   waterfall FPS (30 s)**. The same menu offers cancellation during a run.
2. Once the off result appears, press **REC IQ** yourself. Wait a few seconds,
   then repeat the measurement. Keep tuning, gain, Listen and window size
   unchanged. At 2.4 MS/s allow about 144 MB per 30 seconds plus extra time
   and the recorder's free-space reserve.
3. When the on result appears, stop **REC IQ** yourself. Right-click the chart
   and choose **Waterfall FPS report** to read or copy the pair. The measurement
   never starts or ends a recording. Repeat three pairs and compare the median
   FPS difference, noting the board, storage and power source.

The copied report includes the tuned frequency, mode, IF bandwidth, RF gain,
correction, converter offset and fixed-time setting. The dimensions describe
the plot inside the app. Check the details before sharing the report. A writer
running at a different sample rate cannot be compared with the baseline.

FPS counts distinct fresh rows painted at the top of the waterfall per elapsed
second. A skipped row was superseded before its own paint. A pending row was
still awaiting paint when the window ended. Neither means lost I/Q. The
writer counts bytes written and bytes dropped by its queue during the window.
Buffered writes can cross a boundary. These figures do not measure USB loss,
physical screen refresh or final file size. Real CM4 results are still pending.

In **Media**, press **Refresh**, select a file under **SDR RECORDINGS** and press **Play**. WAV plays as audio. I/Q opens an offline spectrum with pause and seek. It samples short windows across the recording, so brief bursts may be missed. It does not demodulate audio. Keep the JSON note beside the cu8 file.

**Trim recording** saves a copy. Enter start and end times in seconds, or just the start to keep everything from there. Leave room on disk for the copy.

If an I/Q recording ended unexpectedly, wait at least 30 seconds after it stopped, then press **Refresh** and select the file. **Recover** appears for interrupted recordings. Confirm only after recording has stopped. Recovery updates the original file, drops a trailing half sample if present and recalculates the duration. It cannot restore missing samples.

### Timed recordings

Keep the app open and the SDR rail on. From SDR, open Scheduled captures in
the Decode menu, choose I/Q or audio, set a delay and length in minutes,
then choose Add tuned. From Satellites, choose a pass with a downlink to
schedule I/Q with a minute of padding at each end. Only one job can run at
a time. Avoid retuning or taking the receiver for another tab while recording.
Check Notifications for the result.

For a weather picture, choose **Meteor-M** in Scheduled captures, set the
delay and duration, then choose **Add 137.9**. Alternatively, select a
Meteor-M pass in Satellites and choose **Schedule capture** then **Decode
Meteor-M**. Pass predictions require a fix and local weather orbit data
within two days of its epoch. This option does not fetch orbit data.

Keep the SDR rail on and the receiver free. Use **Release idle SDR** in
Scheduled captures if the SDR screen still holds it. A busy receiver
can cause a missed pass. Decoding uses SatDump, nice and GNU timeout,
at 137.9 MHz for at most 30 minutes including padding. Remove the job to
stop it early. Files / Satellite passes holds any output. Finishing the
time window does not guarantee a picture.

To time a decoder, choose **Decoder** in Scheduled captures and pick one,
such as AIS ships, NAVTEX or DAB station scan. It runs the same receiver as
`aiov2_ctl --decode` for the length you set, then saves the readings as a
JSON file with your SDR recordings, private to your user. The file holds what
`--decode` would print at the end of that run, so aircraft and ships that have
gone out of date by then are not in it. Decoders that can be tuned use the SDR's
frequency while it is running, or their usual one, and the card shows which.
Most can run for up to an hour. TETRA and 406 MHz beacons stop at 3 minutes,
and RDS, Fox hunt level and Sub-GHz survey at 5.

A decoder needs the receiver to itself, so use **Release idle SDR** first.
If another program has it the job fails and says so. A tool that is not
installed is refused when you add the job. DAB and P25 can finish before the
stop time. A decoder may take up to a minute after it to work through what it
heard, and the next job waits. Removing a running job or closing Ops stops it
and frees the receiver without keeping readings. A run that heard nothing says so.

### Files vault

Enable Files and install age. Choose Unlock vault and confirm a fresh passphrase.
Keep it safe. A forgotten passphrase cannot be recovered. Stop any recording
before moving a file. Files checks the encrypted copy, then attempts to overwrite
and remove the original. Flash storage may retain old blocks. File names remain
visible in the encrypted folder. Move only standalone files without attached notes.

Unlocking needs enough space in /dev/shm for all files. The private working
folder uses RAM and may be swapped. Lock vault saves changes and clears the
working copies. Closing the main window also locks the vault. If the app crashes
or saving fails, check the private folder named in the warning before rebooting.
Recover any unsaved edits to safe storage before removing that folder. Rebooting
clears the working copies. The last saved encrypted files remain on disk.

### Kit alerts

On LoRa, choose a private Meshtastic channel used only by your own kits.
Enable Kit alerts only if you want notification titles and short descriptions
shared with everyone who has that channel key. Check the Watch and Trackers
switches. The app rejects channels marked for internet forwarding, public
defaults and unknown privacy settings. It cannot verify who holds a key or
what another device does with received text. Leave sharing off if unsure.

Alerts are limited to three per minute and 200 bytes each. They do not request
acknowledgements. Radio silence takes priority. There is no automatic last
transmission when switching to silence.

To announce a plan before going silent, enable **Kit alerts** and **Allow
sending** on the connected Meshtastic radio. Choose **Pre-silence notice**.
Check the channel number and message. Select **Send once** only if the
channel is private to your kits. The notice does not change radio silence
or confirm delivery. It is never queued for reconnection or retried. Use
the separate radio silence switch when ready.

### Recorded 406 MHz beacons

The EPIRB decoder reads saved I/Q files. A valid message in an old recording
cannot establish that anyone is in distress now. Check the recording time,
country code and 15 Hex ID. A missing position is not a position at zero.
See [Cospas-Sarsat C/S T.001, Annex A](https://sar.mot.go.th/document/THMCC/T001-MAR-26-2021%20SPECIFICATION%20FOR%20COSPAS-SARSAT%20406%20MHz%20DISTRESS%20BEACONS.pdf)
for protocol and test identifiers. Do not transmit a test signal.

For a current UK emergency at sea, [call 999 and ask for the Coastguard](https://www.gov.uk/guidance/hm-coastguard-rescue-coordination-centre-contact-details).

### Optional RF summaries

In Favourites, select a saved place and choose Learn RF. The confirmation explains
what the app keeps locally. You can use Forget RF to remove that summary. No radio
is started by this feature.

With a GPS fix within 150 metres, the app samples existing radio readings for
90 seconds. It ignores old readings, inactive receivers and random Bluetooth
addresses. After two visits with readings, the next visit can produce notices
for newly heard names or a rise in the SDR noise floor. Compare like for like,
using the same receiver, antenna, gain and frequencies. A notice cannot tell
you why a signal has changed.

The private summary includes place coordinates, names, radio identifiers and
signal statistics. It contains no raw recordings. Forget RF before removing a
saved place. Back up the summary before repairing a damaged file.
