# Without the AIO Board

I wrote this for a uConsole with the HackerGadgets AIO v2, but a good part of the app does not need it. This page says what to expect on a plain uConsole. It comes from how the app is written. I have not tested every line of it on a uConsole with no board.

## Install

Install it [the usual way](Installation), and use the picker to leave out what you cannot use:

```bash
sh install.sh --pick
```

The plan may say there is no sign of the AIO board. That is only a note, and the install carries on. **GPS**, **Steady GPS** and **LoRa mesh** are for the board, so leave them unticked.

## What works

The app can check your own uConsole. Press **What works on my kit** on the Help tab, or run `aiov2_ctl --what-works`. It lists each feature as ready, only bench tested, needing setup or missing a part. It switches nothing on.

| Works on its own | Notes |
|---|---|
| Home, Power, Network, Tools and Settings | The battery and charger are the uConsole's own |
| Media, Terminal, Apps, Files, Favourites and Open windows | |
| [Library](Library), the Wiki, [Comms Plan](Comms-Plan) and [Offline Maps](Offline-Maps) | Listening to a channel needs a receiver |
| [Together](Together) | **Find me** needs a GPS fix. Searching by name does not |
| [Squelch](Squelch), Local AI, dictation and the AI Console | Local AI needs 4 GB of memory |
| Wi-Fi scanning | With the uConsole's built-in Wi-Fi |
| [Flipper Zero and ESP32 Marauder](Companion-Devices) | Over USB |
| [IGA](IGA-Browser) and [Phone web access](Web-Access) | Optional. Web access is bench tested |
| 4G | With a USB modem. Bench tested. See [Wi-Fi and Bluetooth](Wi-Fi-and-Bluetooth) |

## With a USB receiver

Plug in a USB RTL-SDR and the [SDR](SDR) tab appears while it is there. It needs no power rail. Radio, [Decoders](Decoders), [Occupancy](Occupancy) and the aircraft and ships on the Map use it too. Add **Software radio** in the installer for its tools.

## What needs the board

- **The GPS and LoRa tabs.** They follow the board's power rails.
- **The Bluetooth tab and the Wi-Fi Survey.** They use the board's own radio card.
- **Satellite passes and anything else that uses your position**, since that comes from the GPS.

## Leave the rail switches alone

The app cannot always tell whether a board is fitted, because its radios vanish from view while they are off. So the GPS, LoRa, SDR and USB switches are still shown. On a plain uConsole they have nothing to switch, and they drive pins that something else you have fitted may use. Leave them off, now and at boot. For the same reason, leave the managed config.txt block out of [Common Fixes](Common-Fixes).

The ClockworkPi 4G card is one example. It is switched on through pins that the AIO v2 uses for its LoRa radio, so the app never switches it on. If you are certain there is no AIO in your uConsole, follow ClockworkPi's own steps, linked from [Wi-Fi and Bluetooth](Wi-Fi-and-Bluetooth).
