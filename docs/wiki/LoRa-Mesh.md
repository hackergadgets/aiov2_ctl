# LoRa Mesh

The AIO board's LoRa radio runs a Meshtastic mesh through the `meshtasticd` service. The `mesh` feature of the installer installs it.

`meshtasticd` does not come from Debian or Kali. Tick **Meshtastic service** in the installer's last step, Extras from other people, or run it yourself: `sudo aiov2_ctl --extras meshtasticd --yes` installs it from the Meshtastic project's own package source, picking the build that matches your system. A new install is given the AIO v2 board's radio, and is not started for you. One you already had is left as it is.

## Switching it on

```bash
aiov2_ctl LORA on
aiov2_ctl LORA off
```

Or tap the LoRa rail in the tray or the Ops app, or press `M` in the app.

Switching the LoRa rail on manually starts `meshtasticd`. At boot, GPIO states and service autostart are separate. To start the mesh automatically, save the LoRa rail as on with `aiov2_ctl --boot-rail LORA on` and enable Meshtastic autostart:

```bash
aiov2_ctl --mesh-on-boot status
aiov2_ctl --mesh-on-boot          # also start it at boot
aiov2_ctl --mesh-off-boot         # the default
```

The tray's **App Services** menu shows whether `meshtasticd` is running and can start, stop or restart it.

### Who the radio belongs to

If you run something other than Meshtastic on the board's LoRa radio, say so with **Radio owner** in Settings > LoRa, or from a terminal:

```bash
aiov2_ctl --lora-owner                 # who has it now, changing nothing
aiov2_ctl --lora-owner reticulum       # or meshtastic, meshcore, none
```

With **None**, this program manages nothing on the radio. See [Troubleshooting](Troubleshooting).

## Before you transmit

Meshtastic must be set to your region (for example `EU_868`, `US`, `ANZ`). Set it in the Meshtastic app before sending anything; see [Applications](Applications).

## In the Ops app

The LoRa tab is there while the LoRa rail is on. It has four pages.

### Mesh

- Whether the mesh is reachable, and the next step when it is not.
- The nodes heard: this node first, marked "(this node)", then the rest by when each was last heard. The mesh service remembers nodes between runs, so a node can be listed that has not been heard for a long time; the list says how long ago.
- Names get the width the other columns do not need, so long names are shown in full where there is room.
- The **SNR / RSSI** column gives the last signal figures heard from each node, for example "+6.2 dB  -91 dBm", with "-" for a figure that is not known. Its tooltip says which is which and how old the reading is. Signal figures do not say how far away a node is.
- A live feed of what is heard.
- A message box, with a **Send on** list of the channels set up on the radio, the primary first and disabled ones left out. If the connection does not give that list, it shows the channels heard lately instead. Nothing is written to the radio.
- The channel you choose stays chosen. It only changes by itself when **Follow** is on and **Lock** is off.
- **Best** picks the channel for you, and a line shows how busy the channel is.
- If the connection to the mesh is lost, the tab says so, stops offering to send and connects again.
- **Export history** saves the nodes, positions and messages to a new file that only your account can read. A second export never overwrites the first.

Receiving is the default. Sending has to be switched on with **Allow sending** each time you open the tab, because a message goes out over the air.

After Send, the tab says the message was handed to the radio. Whether anyone received it is not known. With **Ask for acknowledgement** switched on in Settings > LoRa (it is off by default), each message asks for an acknowledgement and the mesh retries it when none comes, so the radio sends more. The message then shows as acknowledged, failed with the reason, or not acknowledged after a minute; an answer that comes later still counts.

**Quick replies** (Settings > LoRa, off by default) puts up to eight short messages of your own on the tab. Each is at most 133 bytes and never holds a position. **Kit alerts**, also off by default, shares this kit's own notices with your other kits on a private channel, and **Pre-silence notice** sends one message before you go quiet. See [Kit alerts](Ops-App#kit-alerts). Both are bench tested.

[![LoRa, Mesh](img/app/tab-lora-mesh.webp)](img/app/tab-lora-mesh.webp)

The node names are covered in this picture and the next.

### Messages

Every text message and check-in heard or sent, newest at the bottom, with a filter by channel. They are kept apart from telemetry and position packets, so a burst of those cannot push them out; up to 300 are kept, in memory only. The view opens at the newest message, and while you read older ones it keeps your place when new ones arrive. Each message you sent shows what became of it, as above.

### Radar

Nodes that have told the mesh their position, drawn around this node by bearing and distance, with a proximity ring you can widen or narrow.

- Green: inside the ring. Amber: outside. Grey: the position is more than 15 minutes old, or of unknown age, even if the node has been heard since.
- Each dot is labelled with the age of its position, and resting the pointer on the radar lists every node with its distance and the age of its position.
- It needs this node's own position (a GPS fix or a fixed position).
- A node appears only if it sends its position. Nothing here is worked out from signal strength.
- The Alerts list beside it names nodes inside the ring and nodes not heard for a while.

[![LoRa, Radar](img/app/tab-lora-radar.webp)](img/app/tab-lora-radar.webp)

### LoRaWAN

LoRaWAN is what many utility meters, parking sensors and weather stations use. This page listens for them with the same LoRa radio and lists what they send in the open. It only receives. It is bench tested.

Press **Listen**. Meshtastic and this cannot share the radio, so when the mesh is running the page asks before pausing it. You receive no mesh messages while it listens. The mesh is started again when you press **Stop**, leave the LoRa tab or close the app. The tab's other pages can be opened while it listens. If the program is killed outright or the power goes, the mesh stays stopped until you start it: `sudo systemctl start meshtasticd`.

**It is not a gateway.** A gateway hears eight or more channels and every spreading factor at once. The AIO v2 has one SX1262, which hears one channel at one spreading factor. The page says how thinly it is spread: with one channel and all six spreading factors in turn, each gets a sixth of the time, 30 seconds each. A quiet list does not mean nothing is there, and the count is of what was heard, not of every device nearby. Devices often send only a few times an hour, so choose one channel and leave it running.

What you can choose:

- **Region**: Europe 868 (868.1, 868.3 and 868.5 MHz, which every device there starts with), US 915, Australia 915, Asia 923, India 865 or Korea 920. For the US and Australia it is the eight channels The Things Network uses, out of 64. The board's radio and antenna are made for one band, so another region's may be heard badly or not at all.
- **Direction**: devices sending, or networks answering. Networks flip the signal's direction, so it is one or the other.
- **Channel** and **spreading factor**: one, or all in turn.

What it shows for each frame: join request, join accept, uplink or downlink, the device address, the NetID and its operator, the frame counter, the port, the ADR and ACK flags, the size, and the signal (RSSI and SNR).

- Payloads and join accepts are encrypted. They are not decoded, and it never asks for keys.
- Without keys nobody can check who sent a frame. Damaged frames are dropped by the radio's own checksum. Networks answer without that checksum, so those are marked as having no CRC to check.
- A device address is handed out by the network and can change or be shared, so the count is of addresses and not of devices for certain.
- The operator is the one the address prefix is assigned to in [The Things Network's list](https://www.thethingsnetwork.org/docs/lorawan/prefix-assignments/), as it was in December 2026. An address can fit more than one of the longer NetIDs. Private networks can use any address.
- A join request holds the device's permanent identity, its DevEUI. It is shown on screen and left out of **Save list**.
- It listens for the public LoRaWAN sync word (0x34). Networks set up as private use another and are not heard.

From the command line:

```bash
aiov2_ctl --lorawan                                 # 868.1 MHz, spreading factors in turn, 3 minutes
aiov2_ctl --lorawan --yes                           # pause Meshtastic if it is running, and start it again after
aiov2_ctl --lorawan --sf 7 --channel all --seconds 3600
aiov2_ctl --lorawan --down --channel 869.525 --sf 9
aiov2_ctl --lorawan --region us915 --json > heard.json
```

While Meshtastic is paused, a small watcher runs as a unit of your own user's systemd. If the listener is killed outright, for example with `kill -9`, the watcher starts Meshtastic again a few seconds later. It leaves it stopped if radio silence is on, the LoRa rail is off, or another program has the radio. Its log: `journalctl --user -u 'aiov2-lorawan-watch-*' -n 20`. If the watcher cannot start, the command says so and carries on.

DevEUIs are kept out of `--json` and piped output unless you add `--with-deveui`. It works with the LoRa rail off too: the radio is powered for the listen, without starting the mesh, and switched off after. It will not start while radio silence is on.

### Notices

Settings > Notifications can tell you about new messages, check-ins and, if you ask, new nodes while you are on another tab. For that the app keeps its connection to the mesh open while the LoRa rail is on. It never sends anything for this.

## In the Ops console

The console has a LoRa panel with keys for sending a message, sending a position check-in, changing channel, the proximity ring and exporting history. See [Ops Console](Ops-Console).

## A radio on USB serial

When the app or console reaches a radio over USB serial rather than through `meshtasticd`, it looks at `ttyACM0`, `ttyUSB0`, `ttyACM1` and `ttyUSB1`, leaves a Flipper's or ESP32 board's port alone, and opens a port only when its USB identity is a chip Meshtastic boards use: Espressif, Silicon Labs CP210x, WCH CH340 or CH9102, Adafruit nRF52 or Raspberry Pi RP2040. It opens that port by name, never by guessing. The status says which port it chose and why, or why no port qualified.

## If the mesh is not reachable

- **The LoRa rail is off.** Switch it on.
- **`meshtasticd` is stopped.** Turn the LoRa rail off and on again, or run `sudo systemctl start meshtasticd`.
- **The Python library is missing.** `pip3 install --break-system-packages meshtastic`
- **The package cannot be found.** Run `sudo aiov2_ctl --extras meshtasticd --yes`.

## When the connection drops

Leave the LoRa page open. The app can reconnect after a dropped or stalled session. A late reply from the old connection belongs to that session. Keep **Allow sending** off when checking reception and reconnect behaviour.

### GPS check-in from the GUI

On the Mesh tab, enable **Allow sending** and choose **GPS check-in**. When there is a fresh GPS fix, AIO shows the exact message and destination channel. Confirm **Send check-in** to share it on that channel. A changed or expired fix requires a new preview.

## Share channels by QR

On the LoRa tab, **Export channel QR** asks for confirmation before displaying a Meshtastic QR code made from the enabled channels and their keys. It needs `qrencode`. Only share this code with people you trust, since anyone who scans it can use those channels. **Import channel link** accepts a Meshtastic channel link. It replaces the channels on the radio from the first one on, and the radio settings with them, region included, so export your own first.

<!-- image: mesh-channel-qr.png - the export confirmation and QR preview using test channels -->
