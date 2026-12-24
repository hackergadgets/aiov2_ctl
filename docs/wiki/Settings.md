# Settings

Every page of the Settings tab in the [Ops app](Ops-App), in the order the app shows them, and what each control does. Settings is the last tab unless you move it. Most changes are saved as you make them. Anything that needs root asks first.

The **IGA** page is there only with the IGA browser feature.

## General

**Display**

| Setting | What it does |
|---|---|
| Theme | System, Light or Dark |
| High contrast | Pure black and white with solid edges |
| Background | Gradient, Plain or Black |
| Font | Any font on the uConsole. **App's own** puts the usual one back |
| Skin | Pixel, or one of the Spectral looks: Orbiter, Cyber and Terminal. See [Spectral Skin](Spectral-Skin) |
| Depth controls | Raised buttons and recessed inputs, in whichever skin you use. Off to begin with |
| Edge glow | A line at the edge of the window for each socket. Steady for power, pulsing for traffic. On to begin with |
| Edge glow colours | **Theme**, or a colour **Per port** |
| Port layout | **Stock**, or **AIO / custom** for a v1, a v2 or your own antenna layout |
| Identify USB | Finds which USB socket is which. Start with it unplugged |
| Antenna mounts | **Map sockets** matches the top and left sockets to your cables. The app cannot trace the wiring, so you tell it |
| Waterfall colours | Classic, Spectral, Grey, Amber or Ice, for the SDR waterfall |

**Feature colour** is the colour of borders, highlights and the open tab. Drag in the square, type a hex colour or pick a preset.

**Tabs** has switches for Home, SITREP on Home, Shortcuts, Power, Apps and Decoders, and **Start screen**, the tab the app opens on. Home, Shortcuts and Power start on. The rest start off.

**Home tiles** chooses the live tiles in Home's feature view: Wi-Fi, Bluetooth, LoRa, GPS, SDR and Satellites. There are smaller tiles too: Messages, Check-in, Alerts, Sun, Battery, Library and World. The check-in tile gives the time and never says who with.

**Start-up**

| Setting | What it does |
|---|---|
| Guided tours | **General tour** and **Tour this section** |
| Open in full screen at login | Opens the app over the whole screen when the desktop starts. No rail is switched on. Leave full screen with F11, Y on the gamepad or the button at the top right |
| Tray icon at login | The same as `aiov2_ctl --autostart` |

**Screensaver**

| Setting | What it does |
|---|---|
| Screensaver | On or off. Off to begin with |
| Which one | Mandelbrot, System, Starfield, Falling code, Clock, Signals, Liquid blobs, ASCII reef, World globe, and any that other programs have installed |
| AIO screensaver launchers | **Install launchers** registers them with your desktop |
| When | After 1, 2, 5, 10 or 30 minutes |
| Desktop lock timeout | Locks with `swaylock` after a set time. Off to begin with, and greyed out with the reason when it cannot be used. `swayidle` and `swaylock` are in [Extras](Installation#extras-from-other-people) |
| Try it now | **Show** starts the chosen one straight away |

See [Screensavers](Ops-App#screensavers) for what each one draws.

**Media** is there with the Media feature. **Automatically look up missing album artwork** sends the artist and album from a song's tags to MusicBrainz and keeps the cover it finds.

**Capture storage** shows how much your recordings take. **Capture retention** can clear ordinary sessions, exports and field logs after 7, 14, 30 or 90 days, when the next Everything capture starts. It keeps everything unless you change it, and never clears bookmarks or recovery files.

**Refresh** is how often the app looks at the rails and radios: every 5, 10, 30 or 60 seconds.

## Tabs

The optional tabs and pages, each off until you switch it on: Satellite passes, Spectrum occupancy, Keep offline map tiles, Comms plan, Favourites, Files and notes, Offline library, Windows, Tool index and Security tools. The Library's extra folders are here too.

| Tab | Where its switch is |
|---|---|
| Home, Shortcuts, Power, Apps, Decoders | Settings > General |
| Radio | Settings > SDR |
| Transmit | Settings > Transmit |
| Map | Settings > Map |
| Web access | Settings > Phones |
| Media, Terminal, Wiki, IGA, Together, Ghost hunt | Settings > Features, as they are installed |

## Kit modes

Aircraft, Mesh only, Walk survey and Low power, each a tab layout with an optional setup. **Edit a layout** changes one. See [Kit modes](Ops-App#kit-modes).

## System

**Remote login (SSH)**, **Network time** and the **Time zone**. Your desktop asks for permission before a change, and the page then reads the real state back. See [System](Ops-App#system).

## Accessibility

**Narration.** **Read kit tests aloud** says each check and its result. It needs the Spoken voice feature.

**Squelch.** Everything about the face you can talk to:

| Setting | What it does |
|---|---|
| Show Squelch | Puts his face at the top right. Off to begin with |
| Speak replies | Says short answers out loud |
| Radio under the conversation | Quiet, Balanced or Loud |
| Squelch dances to music | He moves to the beat when nothing else needs him |
| Assistant | Automatic, Local AI, Claude or Codex |
| Your own MCP servers | **Choose** adds a server of your own for Claude and Codex |
| What the assistants can read | **Choose** opens the list of sources, with a switch for Local AI and one for Claude and Codex |
| Encyclopedia | How much is kept from Together. **Clear recent** leaves what you saved |
| Guidance for Squelch | A line or two on how he should treat you |
| Voice, More voices | Who speaks for him, and more to download |
| Voice volume, pitch, speed, tone and expression | How he sounds. **Listen** plays a line and **Reset** goes back |

**Trackball click.** **Trackball press acts as left click** is on to begin with on the uConsole. **Long-press the trackball for right-click** is off to begin with, and takes 300, 500 or 800 ms.

**Motion and reading.** **Reduce motion**, **Notice duration** and the **Reading preset**, which uses larger text in a single column.

See [Squelch, Voice and Dictation](Squelch).

## Keyboard

Says which firmware the built-in keyboard has: the stock ClockworkPi one, QMK by j1n6, or one stuck in update mode, with the steps to get it back. **Keys and help** lists that firmware's key combinations. The app only looks. It never writes firmware to your keyboard.

## Notifications

**What to tell me about** has a switch for each kind of notice:

| Notice | To begin with |
|---|---|
| Mesh messages and check-ins | on |
| New mesh nodes heard | off |
| GPS fix gained or lost | on |
| Rails switched on or off | off |
| Warnings: battery, heat, power, Ethernet | on |
| Wi-Fi sensing: activity nearby | off |
| Wi-Fi survey: deauthentication bursts | off |
| Networks: security that changes, or a known name with none | on |
| Networks: ones never heard before | off |
| Bluetooth: an address heard at several places along your way | on |
| Bluetooth: a tracker's address heard at several places over 30 minutes | off |
| Updates waiting to be installed | on |
| A crash report was saved | on |
| Watch list: a callsign, aircraft, ship, pager or node you are watching | on |
| GPS: possible jamming or spoofing | on |
| Flock camera watch: a probable or high match | on |
| SAME weather and emergency alerts | on |
| Alert watch: an alert, or when it stops listening | on |
| Scheduled captures: finished, failed or missed | on |
| Steam Link streaming suggestions | on |
| Offer a test the first time a device is plugged in | on |

A switch that is on here starts no radio. The notice comes only when that part of the app is running.

- **Alert watch** shows SAME, NAVTEX and distress beacon alerts on every screen, off to begin with. It never starts the receiver. A SAME or NAVTEX decoder you started carries on when you leave the Decoders tab. See [Alert watch](Decoders#alert-watch).
- **How** chooses pop-ups in the app, on to begin with, and desktop notifications, off to begin with. An alert from the Alert watch is shown on the desktop either way. Desktop ones need a notification service, such as `dunst`, and the page says if you have none.
- **Send a test notice** shows what one looks like, and **Open history** lists the ones from this session.

## Audio

- **Output:** the output device, the uConsole's volume, and **Test sound**.
- **Input:** the microphone, its gain from 0 to 150 percent, a level meter, and **Record 3 seconds**.
- **Talking:** **How the microphone listens** (push to talk, press to start and stop, or hands free) and **Key to hold**. See [Push to talk](Squelch#push-to-talk).
- **Sounds:** **Alert tones**, **Alert volume**, **Quiet mode**, and **Button and toggle sounds**.

See [Audio](Ops-App#audio) for how it works with the desktop's own sound settings.

## Dashboard

What the bottom status bar shows: battery, CPU use, temperature, memory, load average, disk use, uptime, network address and power warnings.

## Power

- **Rails at boot** shows what comes on at boot. You change it with `sudo aiov2_ctl --boot-rail GPS on`, or in the tray.
- **Battery guard:** **Shut down safely when the battery is about to cut out**, off to begin with, and **Free power before shutting down**, which switches the SDR off, dims the screen and eases the processor as the countdown starts. The app or the tray has to be running. See [Power & Telemetry](Power-&-Telemetry).
- **Battery size:** the capacity of one cell and how many there are, **Add line**, **Take out**, and the gauge calibration. See [Power Tools](Power-Tools#battery-size-and-calibration).
- **Light sleep** adds **Sleep now**: screen off and the processor at its lowest speed until you press the power key. Off to begin with, and it never starts by itself.
- **Fan** sets the CM5 fan curve.
- **Measured rail power** lists what each rail was measured to use, with **Clear measurements**.

## LoRa

- **Radio owner:** which mesh program the radio belongs to: Meshtastic, MeshCore, Reticulum or none. One program can use it at a time. See [Troubleshooting](Troubleshooting#running-meshcore-or-reticulum-on-the-lora-radio).
- **Meshtastic:** the state of `meshtasticd`.
- **Sending:** **Ask for acknowledgement**, off to begin with.
- **Quick replies:** buttons under the messages in the LoRa tab, with your own words. One press sends one, and only while **Allow sending** is on.

## Mesh and GPS

**MeshCore as an engine**, **Allow sending on MeshCore** and **GPS time discipline**. All start off. See [MeshCore](MeshCore) and [GPS time](Ops-App#gps-time).

## Wi-Fi

- **Saved scans:** what `aiov2_ctl --wifi scan --save` has kept.
- **Ask Claude (optional):** **Ask Claude to explain a finding** sends the details of one finding from a [network check](Network-Assessment) to Anthropic with your own API key. Off to begin with. The key is kept in a file only you can read.
- **Flock camera watch:** marks Bluetooth devices and Wi-Fi networks that look like Flock Safety cameras. Receive only, and off to begin with. A match is a hint and not proof.

## Network

- **MQTT and Home Assistant**, with the broker, the sources to share, **Save broker settings** and **Start bridge**. MQTT here is not encrypted, so use a network you trust.
- **Passive traffic monitor** adds listening on your own private wired network to the Network tab.

See [Ops App](Ops-App#mqtt-and-home-assistant).

## Watch list

A word, callsign, aircraft, ship, pager, mesh node or distress beacon to look out for in what the decoders hear. Pick the kind, type it and press **Add**. Each one can be switched off or removed.

## SDR

- **Waterfall:** **Edit band plan** changes the bands shown under the waterfall.
- **Who has the dongle** shows which program has it and hands it to the app, ADS-B, AIS-catcher or SDR++.
- **Receivers:** which RTL-SDR to use, and the converter on each one's antenna lead, such as a Ham It Up.
- **Decoding:** **Decode RDS**, **VOR bearing** (for experiment only, never for navigation) and **Fox hunt**.
- **rigctl server** lets other programs on this uConsole tune the SDR. It cannot transmit.
- **Retro radio:** the switch for the [Radio](Radio) tab.

See [SDR](SDR).

## Transmit

Your **Station callsign**, and the switch for the Transmit tab. The kit has no transmit radio of its own. See [Transmit](Transmit).

## Map

The switch for the Map tab, the tile server and an optional contact address to give it, the size of the tile cache, and **Save offline area**. See [Offline Maps](Offline-Maps).

## Flipper

The state of a Flipper Zero, when one is plugged in. See [Companion Devices](Companion-Devices).

## Phones

**iPhone charge control**, the **Phone tether keeper** for iPhone or Android, and **Phone web access**. All start off. See [Web Access](Web-Access), [charging](CLI-Usage#iphone-charging-over-usb) and [tethering](CLI-Usage#phone-bluetooth-tether).

## Steam

**uConsole gamepad for Steam**, **Prefer uConsole buttons in Steam Link** and the **Steam Link Wi-Fi hint**. See [Steam Link](Steam-Link).

## IGA

The search engine, opening web links in IGA, whether to keep logins, load pictures and remember pages, **Clear history**, and opening an address in Tor Browser if you have it. See [IGA Browser](IGA-Browser).

## Features

What the installer has set up, with a button to add or remove each feature, and:

- **The installer window**, for several changes at once and for repairs.
- **Extras from other people**, such as Kismet and the Kiwix reader.
- **Refresh package lists**.
- **Updates:** the installed release, **Update now** and **Switch channel**.

See [Installation](Installation) and [Updates and Channels](Updates-and-Channels).

## Updates

The system's own package updates, with **Look again** and **Install updates**. The button is off on battery.

## Debug

- **Privacy first:** **Keep a local log** and **Save crash reports**. The log is on for beta and off for stable until you choose.
- **Test the kit:** **Start** opens the [kit test](Reporting-Problems#test-the-kit). It never transmits.
- **Report a problem:** **Prepare report**, **Copy**, **Save to file**, **Open a GitHub issue** and **Find this crash on GitHub**.
- **Clear:** **Delete local data**.

Nothing is sent by itself. See [Reporting Problems](Reporting-Problems).
