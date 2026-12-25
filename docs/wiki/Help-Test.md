# Help test

Shane uses this on a CM5 with the AIO v2, a Flipper Zero, an iPhone, a NESDR and a Ham It Up. If your kit is different, we'd like to know how it runs. Pick a section and try as much or as little as you like.

## Before you start

1. [Install or update](Installation) to 0.1.0 or later.
2. Open **Help > What works on my kit**, or run `aiov2_ctl --what-works`. It switches nothing on.
3. With the Ops app open, you can run the kit test for one part, such as `aiov2_ctl --kit-test sdr`. It asks before it switches a rail, and it never transmits.

If something fails, **Settings > Debug > Prepare report** collects the details. Read it through before you share it, because it can miss private details. See [Reporting Problems](Reporting-Problems).

Please leave out positions, tracks, passwords, channel codes and keys, phone and SIM numbers, and other people's network names, addresses or messages.

## CM4, fans and batteries

Some of these change `config.txt`. The app shows the change first and keeps a copy beside it. Make sure you can read your card on another computer before you start.

- **CM4:** is the app comfortable to use, and how much memory do you have? Compare the waterfall with recording on and off, using **Waterfall FPS report**. Does a DAB station play for five minutes without breaking up?
- **Fan on a CM5:** run `aiov2_ctl --fan`, then look at the quieter settings with `aiov2_ctl --fan cool`. To use them, run it with `sudo` and `--yes`, then restart. How does it sound, and how warm does it run?
- **Cells that are not 3350 mAh:** look at `aiov2_ctl --battery-size 3500 x2` with your own figures. Only enter what is printed on your cells.
- **Calibration:** follow [Power Tools](Power-Tools). It runs the battery flat, so save your work and stay nearby.
- **No Ethernet on a CM5:** what does `aiov2_ctl --ethernet-port` say, and does its fix work?

## 4G modem

Wait half a minute after plugging in a USB modem, then run `aiov2_ctl --modem`. Set it up with `aiov2_ctl --modem setup APN`, using your provider's APN, then run `aiov2_ctl --modem up`.

Are you online? Is Wi-Fi still used first when both are up, and does the modem take over when Wi-Fi goes? This uses your data allowance.

**Do not switch on the ClockworkPi 4G card with an AIO v2 fitted.** They share pins, and it could damage either one. The app refuses to do it.

## Android phone

Run `aiov2_ctl --kit-test android` with the phone plugged in, and switch USB tethering on when it asks. Do the **Power** and **Network** tabs show the link?

For Bluetooth, name the connection **Android Bluetooth** in NetworkManager and switch on **Settings > Phones > Phone tether keeper**. Does it reconnect after you walk out of range and back?

## No AIO board

Leave the GPS, LoRa, SDR and USB switches off, now and at boot. They drive pins that something else may use. [Without the AIO Board](Without-the-AIO-Board) says what to expect.

Does anything complain about the missing board? If you plug in a USB RTL-SDR, does the SDR tab appear?

## Another system or desktop

- Did the installer finish, and did it list anything as not available?
- Does the tray icon appear after you log in again? GNOME needs the AppIndicator extension. Without it, a small window should open instead.
- On Kali, switch on **Security tools** in **Settings > Tabs** and choose a preset. Does it type the command and wait?
- On X11, install `wmctrl` and switch on **Windows** in **Settings > Tabs**. Can you list and switch windows?

Only use the security tools on systems you own or have written permission to test.

## USB devices

Plug it in with the Ops app open. It should offer to test it. If not, run `aiov2_ctl --kit-test devices`.

- **Sound:** choose it in **Settings > Audio** and press **Test sound**. Does the sound move when you unplug it and come back when you plug it in?
- **USB 3:** run `aiov2_ctl --doctor` with it in each socket. Is the USB 3 line right?
- **GPS stick:** the GPS tab follows the AIO board's GPS rail, so we'd like to know whether a stick works for you at all.

If the uConsole switches off when you plug something in, stop there and tell us the device and your cells.

## Mesh and LoRaWAN

Fit the LoRa antenna before you switch the rail on, and use the region setting for where you are. Meshtastic transmits.

- **Range:** how far apart are two nodes when messages stop being acknowledged? Tell us the antennas, the kind of ground, and the SNR and RSSI.
- **Quick replies:** switch them on in **Settings > LoRa** and send one to another node.
- **MeshCore:** see [MeshCore](MeshCore). Do you hear other nodes, and does switching back to Meshtastic work?
- **LoRaWAN:** open **LoRa > LoRaWAN**, choose your region and a channel, and leave it for an hour. This only receives. Did it hear anything?

## Drones, trackers and Auracast

You need the AIO board's internal Wi-Fi and Bluetooth card, with the USB rail on.

- **Drone:** does one with Remote ID appear under **Drones**, and does its position agree with its own app?
- **Tracker:** leave your own away from its phone for a while, then run a Bluetooth scan and press **Trackers**. Is it shown as away from its owner?
- **Auracast:** does the scan name the broadcast and say whether it is encrypted?

Only fly where and how you are allowed to.

## Satellites and beacons

- **Satellite passes:** switch the tab on in **Settings > Tabs** and fetch the orbits. Do the times agree with another app? Try **Tune to pass**.
- **Meteor-M:** use **Schedule capture**, then **Decode Meteor-M**. Did you get a picture? See [Satellites](Satellites).
- **VOR:** switch it on in **Settings > SDR**. How many degrees out is the bearing? Never use it for navigation.
- **Fox hunt:** does the meter rise as you get closer? Only hunt transmitters that are allowed to be there.
- **Other decoders:** see [Decoders](Decoders). We'd like to hear about weather balloons, NAVTEX and HFDL, and SAME alerts if you are in the United States.

Rules on listening differ by country. In the UK you may not listen to messages that are not meant for you or the public, or pass on what they say. Tell us whether a decoder worked, not what it heard.

## A walk with GPS

- Press **Mark start here** on the GPS tab, walk a few corners and follow the arrow back. Does it point the right way?
- Record a track, then press **Covered ground** on the Map tab. Is the ground you walked shaded?
- Save the map with **Save offline area** first, then switch the network off. Is it still there?
- Try GPS with BeiDou: `aiov2_ctl --gps-systems beidou`. Do you still get a fix?

Carry another way to navigate, and stop walking before you look at the screen.
