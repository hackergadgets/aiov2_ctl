# Wi-Fi and Bluetooth

The scans, surveys and Sense listen only. Nothing on this page deauthenticates, injects or spoofs. The few things that do send are the wired sweep and port check, **Ring my tracker** and the 4G modem, and each waits for you to ask.

The ordinary Wi-Fi and Bluetooth scans are proven in use. The survey, Sense, wardriving, trackers, Remote ID and the modem are bench tested.

## The radios

```bash
aiov2_ctl --wifi radios [--json]
```

| Name | What it is |
|---|---|
| `wlan0` | The onboard Broadcom radio (`brcmfmac`). |
| `wlan1` | The MediaTek MT7921 on the AIO board's internal USB (`mt7921u`, `0e8d:7961`). It is powered by the USB rail. |
| other | Any other USB adapter shows as `external-usb`. |

## Scanning

```bash
aiov2_ctl --wifi scan [--iface wlan0|wlan1] [--json] [--save]
```

An ordinary managed-mode scan on each radio through NetworkManager, so it needs no root. If a Flipper's Wi-Fi dev board is running the USB-UART Bridge app and answers, its access points are added as a third radio called `flipper-marauder`. With no Flipper plugged in, that port is never opened.

- `--json` prints one entry per network and radio: name, BSSID, channel, frequency, signal, security and radio. Hidden networks have an empty name.
- NetworkManager gives a 0 to 100 signal figure, so `signal_dbm` is an estimate worked out from it.
- `--save` writes the JSON to `~/aiov2-captures` (folder 700, file 600, never overwrites). The file holds your neighbours' network names, so treat it as private.

## Listening on one channel

```bash
sudo aiov2_ctl --wifi-listen --iface wlan1 --channel 6 --seconds 60 --json
sudo aiov2_ctl --wifi-listen --restore          # put the radio back to normal if anything went wrong
```

Puts a radio into monitor mode, listens on one channel and prints, once a second, how many frames it heard, the average signal strength and the signal per sender.

- It never transmits.
- It refuses a radio that is connected to a network.
- It always puts the radio back when it stops, including on Ctrl+C.
- It needs root and the `iw` package. The `listening` feature of the installer installs `iw` and the rules that let `--wifi-listen`, `--wifi-survey` and `--bt-scan` run without a password.

Signal strength says how strongly a sender was heard. It does not give a direction or a position.

## Surveying every channel

```bash
sudo aiov2_ctl --wifi-survey [--iface wlan1] [--band 2g|5g|all] [--seconds 3600] [--pcap] [--json]
```

Puts the internal radio into monitor mode, hops between channels and lists what it hears:

- access points
- stations (devices using a network)
- probe requests (devices looking for a network)
- deauthentication floods. These are detected and reported, never sent.
- how busy each channel is

It never transmits, and the radio is returned to normal when it stops.

- A signal strength is credited only to the device that sent the frame. A device heard only through its access point's frames is listed with no strength yet.
- How busy a channel is is given as frames per second of the time actually spent listening on it, so a channel listened to for longer does not look busier. A channel that was not listened to shows no figure. This is a count of frames, not airtime.

`--pcap` also saves a capture under `~/aiov2-captures`, private to you. Beacons and probes are kept whole. Deauthentication and disassociation frames keep their header and reason code. Other management frames, authentication and association included, keep only their header. Data frames keep only their header, and a frame carrying the key exchange (EAPOL) is left out entirely.

In the Ops app this is the Survey page of the Wi-Fi tab, which can also keep a wardriving log (each network with the position the uConsole heard it best from) and export it as a WiGLE CSV. That position is the uConsole's, not the network's.

## Bluetooth

```bash
sudo aiov2_ctl --bt-scan [--adapter hci1] [--seconds 30] [--json]
```

Lists the Bluetooth Low Energy devices advertising nearby: name, address, maker and signal strength.

- Passive scanning only. It listens to what devices broadcast and never sends a scan request, connects, pairs or advertises.
- Scanning is switched off again when it stops.
- It uses the internal card's Bluetooth radio, so it needs the USB rail on.
- It cannot tell you where a device is, how far away it is or who it belongs to. Phones, watches and earbuds change their address every few minutes, so one device can appear several times.

### Trackers near me

Press **Trackers** on the Bluetooth page while the scan runs. It lists the item trackers heard here, whether each says it is away from its owner, and how long it has stayed near while saying so. Eight minutes or more is marked **Stayed near**. That figure is our own, chosen so one ten minute scan can reach it. The list is kept in memory only and leaves out anything you marked as yours.

What it reads from the passive scan, and where the values come from:

| Tracker | How it says it is away | Source |
|---|---|---|
| Shared Apple and Google format (DULT) | Service data `FCB2`, near-owner bit is 0 | [IETF draft-ietf-dult-accessory-protocol](https://datatracker.ietf.org/doc/draft-ietf-dult-accessory-protocol/), sections 3.6 to 3.9 |
| Apple Find My (AirTag and others) | Company `004C`, type `12`, length `19` | [AirGuard's code](https://github.com/seemoo-lab/AirGuard) |
| Google Find Hub | Service data `FEAA`, frame `41` | [Google's accessory specification](https://developers.google.com/nearby/fast-pair/specifications/extensions/fmdn) |
| Samsung SmartTag | Service data `FD5A`, state 2 or 3 | [AirGuard's code](https://github.com/seemoo-lab/AirGuard) |
| Tile | It does not say. Listed as **Does not say** | Bluetooth SIG member number `FEED` |

This is not certain. Trackers change their address: the draft allows once every 24 hours away from the owner, and every 15 minutes near them. When that happens the time starts again, because two addresses are never joined up by guesswork. A neighbour's lost keys look the same as a planted tracker, and an empty list is not an all clear.

If one stays, walk somewhere else and look again. Then check bags, pockets and the car while you watch the signal. The DULT draft (section 3.13.4.1) gives a finder who is not the owner a `Sound_Start` control, which works only while the tracker is away from its owner. It needs a connection and a write, so this app does not do it. The unwanted tracker alerts on an iPhone or a recent Android phone, or the AirGuard app, can. If you feel unsafe, go somewhere public and call the police before you remove it.

### Ring my tracker

We added **Ring my tracker…** to the Bluetooth page for a tracker you own. Select a named tracker with a fixed address and mark it as yours. The button appears when the first and latest sightings are at least 30 minutes apart and the latest was within the last minute. The scan itself stays passive.

When you press the button, the app checks the existing BlueZ connection on the internal card using `busctl`. The tracker must already be paired, trusted, connected and offer the standard Immediate Alert Service. A tracker label alone does not establish support. The app never initiates pairing, discovery or a connection here.

Check the address in the confirmation. **No** is the default. **Yes** requests one mild alert after a second check. Radio silence blocks the request. The tracker decides how long to sound. Activity records cancellation, failure or BlueZ acceptance without the address. Acceptance cannot confirm you heard a sound.

We took the idea from Stephen Paul's [Spectral tracker feature](https://github.com/stephenbuildsstuff/spectral/blob/03bb220081a10cb979cd83a4a0694973f77b7489/share/tagwatch.py) (MIT).

## The wired network

```bash
aiov2_ctl --net status [--json]
aiov2_ctl --net neighbors [--json]
sudo aiov2_ctl --net listen [--iface eth0] [--seconds 30] [--json]
sudo aiov2_ctl --net sweep [--iface eth0] --yes [--json]
aiov2_ctl --net ports HOST [--ports 22,80,443] --yes [--json]
```

- `status` and `neighbors` only read: the link, and the hosts the system already knows.
- `listen` is passive. It hears what hosts announce and sends nothing.
- `sweep` sends one ARP request to each address on your own subnet and lists who answers. `ports` opens ordinary TCP connections to one host. Both send traffic, so they need `--yes` and only work on private addresses of a network this machine is on.
- Nothing here attacks, spoofs or guesses passwords. Only sweep or check a network you own or have permission to look at.

## 4G modem

```bash
aiov2_ctl --modem
aiov2_ctl --modem setup APN [--auto] [--yes]
aiov2_ctl --modem up
aiov2_ctl --modem down
aiov2_ctl --modem forget
```

This gets the uConsole online over a USB 4G modem. Shane does not own one, so it has only been tested against made-up answers. If you try it, please tell us how it goes. See [Help test](Help-Test).

1. Plug the modem in and wait half a minute. `aiov2_ctl --modem` shows it, with its network and signal. If ModemManager is missing, it tells you which package to add.
2. Run `setup` with the APN from your mobile provider. It shows what it will save and asks first.
3. Run `up` to connect and `down` to stop. The **4G modem** card on the Network page has the same two buttons.

- Nothing connects by itself unless you add `--auto`. With `--auto` it stays connected alongside Wi-Fi and uses some data of its own.
- Wi-Fi and Ethernet stay first. The modem takes over when they are gone. `aiov2_ctl --modem` shows the order in use now.
- IPv4 and IPv6 each have their own order. If your Wi-Fi has no IPv6 and the modem does, IPv6 traffic uses the modem while both are up. The command tells you when that happens.
- Networks that only give IPv6 are fine for websites. A program that needs a plain IPv4 address may not work.
- If your provider needs a user name, add it with `nmcli connection modify aiov2-modem gsm.username NAME`, then connect with `nmcli --ask connection up aiov2-modem`.
- The app never asks for a SIM PIN or keeps one. For a locked SIM, `nmcli --ask connection up aiov2-modem` asks you for it and does not save it.
- The phone number, IMEI and SIM numbers are never shown or logged.
- Some USB sticks act as a small router and appear as a wired port, not as a modem. They need no setup, but they go ahead of Wi-Fi. To put one behind it, find its name with `nmcli connection`, then run `nmcli connection modify "NAME" ipv4.route-metric 700 ipv6.route-metric 700`.
- Radio silence does not switch a modem off. Run `aiov2_ctl --modem down` or unplug it. `up` will not connect while radio silence is on.

### Do not switch on the ClockworkPi 4G card with an AIO v2 fitted

The ClockworkPi 4G card is powered on through pins that the AIO v2 uses for its LoRa radio. Running its `uconsole-4g` steps with an AIO fitted drives those pins against the radio and could damage it. This program never switches that card on, and `aiov2_ctl --modem power-on` refuses and says why. Use a USB modem.

The steps for a uConsole with no AIO are on the [ClockworkPi wiki](https://github.com/clockworkpi/uConsole/wiki/How-to-use-the-4G-extension). Asking for IPv4 and IPv6 together and keeping the modem behind Wi-Fi follow [uconsole-cloud](https://github.com/mikevitelli/uconsole-cloud) by mikevitelli (MIT).

## Monitor mode with your own tools, without losing the internet

```bash
sudo aiov2_ctl --wifi-monitor on
sudo aiov2_ctl --wifi-monitor off
aiov2_ctl --wifi-monitor status
```

`airmon-ng check kill` stops NetworkManager, which also takes the onboard Wi-Fi offline. `--wifi-monitor on` tells NetworkManager to leave the USB Wi-Fi alone instead, without dropping connections, so you can skip `check kill`. While it is on, NetworkManager will not connect `wlan1` to networks; `off` hands it back.

## In the Ops app

The Wi-Fi tab has six pages: Networks, Channels, Radios and saved, Sense, Survey and Defensive. A Bluetooth tab appears when the internal card is there, and a Network tab when there is a wired port or a 4G modem. The card is on the USB rail, so Survey, Sense and Bluetooth need that rail on. See [Ops App](Ops-App). For a read-only, defensive check of your own network, see [Network Assessment](Network-Assessment).

### Wi-Fi > Sense

Sense is the single sensing system. It uses Wi-Fi signal variation to show motion and disturbances against a learned baseline and offers a presence scope within the same page. Where the board and firmware support it, select CSI (channel state information) as a source; it needs a CM4 with compatible nexmon_csi firmware and the listening rule. These are coarse measurements, and interference or changes in transmitter power can resemble movement. The scope is a signal-strength visualisation and does not measure a person's location or distance.

The presence scope shows anonymous Wi-Fi circles and Bluetooth squares. Near, mid and far describe signal strength. The angle is a display slot with no directional meaning. When the kit moves, the scope pauses the sweep and shows a relearning notice. Unchanged readings reuse the existing marks, and the sweep stops while the view is hidden or presentation is paused.

With **Button and toggle sounds** enabled in Settings > Audio, the visible Sense radar plays local beeps based on the strength of the contacts it hears and a ping when it detects movement. The stronger signals beep more often. The sounds follow the measurements already on screen.

<!-- image: sense-radar-sounds.png - the Sense radar during a reading -->

### Survey and Bluetooth

Survey has subtabs for Access points, Devices, Probing, Channels, Drones and the Survey log. Select an access point and choose **Sense this network** to have Sense watch that one alone.

We added the **Survey log** subtab to Wi-Fi Survey for logging a walk. Start logging and wait for a GPS fix to collect positions. Stop the walk to save the log in Files > Survey logs. The local logger uses the same WiGLE CSV writer as `--wardrive` and periodically checkpoints the walk for recovery. Files are in the WigleWifi-1.6 format. A Passpoint network's roaming consortium identifiers go in RCOIs and a Bluetooth device's company number in MfgrId, when they were heard. Otherwise those columns stay blank. Nothing is uploaded. Bluetooth device names, tracker hints and decoded advertisement fields are part of the main Bluetooth scan, with details in row tooltips. [Auracast broadcasts](Ops-App#bluetooth) are listed under the table when one is heard.

With **Mark possible Flock cameras** on in Settings > Wi-Fi, both scans also mark devices that look like a Flock camera. A match is a hint, not proof. They can be drawn on the [map](Offline-Maps#flock-sightings).

**Tools > Room check** walks you through looking for cameras, trackers and steady transmitters in a room. It is bench tested. See [Room check](Ops-App#room-check).

<!-- image: wifi-sense.png - the integrated Sense page -->
<!-- image: wifi-survey.png - Survey with wardrive logging -->
<!-- image: survey-log.png - the Survey log controls and GPS fix status -->
<!-- image: bluetooth-advert.png - Bluetooth advertisement details -->

For headless tools, see `aiov2_ctl --csi --help`, `--wardrive --help`, `--ble-adv --help`, `--remote-id --help` and `--flock --help`. The optional [Steam Link Wi-Fi hint](Steam-Link) can suggest powering the stronger Wi-Fi card.

## Remote ID

Drones broadcast Remote ID over Bluetooth, over Wi-Fi, or both. The app lists the
unverified reports from both in one place, and **Over** says which radio
heard each one last.

- **Drones** on the Bluetooth page reads the reports already present in
  Bluetooth readings. This button does not start a scan. **Devices** clears
  the list and its map markers.
- The **Drones** subtab of Wi-Fi Survey fills in while the survey runs. It
  reads the Remote ID part of beacons and of Wi-Fi Aware (NAN) discovery
  frames, and passes nothing else from those frames on.

A drone that sends from a different address on each radio is listed twice.
The survey hops channels, so a drone can take a while to appear. The view adds
no file, notification or network feed. On the command line,
`aiov2_ctl --remote-id --wifi` listens with the Wi-Fi radio instead of
Bluetooth.

On the map, diamonds indicate reported aircraft and squares indicate reported
ground points. A ground point may be a takeoff site or a fixed reference.
It does not establish where a person is. Positions disappear after 15 seconds
without a fresh report, even if other messages arrive. The list drops old
rows after two minutes and holds up to 128 entries.
