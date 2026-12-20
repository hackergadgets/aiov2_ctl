# Decoders

The Decoders tab gathers the receive-only decoders this kit can run in one place. It is honest about which are ready now and which need a tool installed first. Nothing here transmits.

Each decoder has a card: its title, one line on what it hears, any honesty note, and a chip on the right that reads **Ready** when the external tool it needs is on the PATH, or **Not installed** (naming the missing tool) when it is not. Enable Decoders in **Settings > General**. On a runnable card, press **Start** to begin and **Stop** to release the receiver. Results and status appear on the card. The shared SDR lock prevents two receivers listening on the same dongle. Leaving the tab stops its runners and releases the dongle. The tab checks tool readiness again when opened.

<!-- image: tab-decoders.png - the Decoders tab running -->

Live runners are available for sensors, AIS, APRS, ADS-B, NAVTEX, HFDL, DAB, SAME, Meteor-M, ACARS, VDL Mode 2, RS41 radiosondes and pagers. EPIRB and TETRA ask you to pick a saved I/Q recording. For ACARS and VDL Mode 2 the cards use the European channel sets. Only selected fields are shown.

See [SDR](SDR) for tuning the dongle by hand, and [Applications](Applications) for the receivers that run as their own apps.

## Checking tools over SSH

I use `aiov2_ctl --decode --check-tools` to check the executables for every headless decoder, or
`aiov2_ctl --decode --check-tools aprs --json` for a single kind. The JSON list includes the required
tools and any missing ones. A vertical bar separates alternatives. Exit code 0 means all selected tools
were found on PATH, 3 means a tool was missing and 2 means the arguments were invalid.

This check does not run the executables, import decoder backends, take a receiver lock or test hardware.
It does not verify Python dependencies, tool versions or reception.

## Installing the tools

Most of these decoders need an external program that is not installed by default. Only two come through **Settings > Features**:

- `rtl-sdr`, which carries `rtl_fm`, with the **Software radio** feature.
- `readsb`, for ADS-B, with the **Aircraft receiver** feature.

Other decoder tools (`rtl_433`, `AIS-catcher`, `direwolf`, `satdump`, `acarsdec`, `dumpvdl2`, `multimon-ng`, `dumphfdl`, `welle-cli`, OP25) is installed by hand, from your distribution's packages or the project's own repository. A card names the tool it is waiting for, so you know what to add.

## The cards

### 433 and 868 MHz sensors
The card uses `rtl_433` at **433.92 MHz**. The backend also knows 868 MHz presets. The card does not switch between bands.

Select your sensor with the arrows or trackball. **R** renames it and **P** pins it above the other rows. A blank name restores the original label. The table groups readings by model, ID and channel. The detail pane shows the latest 12 readings and charts up to four numeric fields from the last 120 readings.

Names and pins stay in the local settings. Reading history stays in memory for the session. An unpinned sensor disappears after 30 minutes of silence. This screen draws on Stephen Paul's [Spectral Sensors screen](https://github.com/stephenbuildsstuff/spectral/blob/03bb220081a10cb979cd83a4a0694973f77b7489/native/qml/Sensors.qml), released under the MIT licence.

### AIS ships
Ships and navigation buoys on the marine AIS channels. Needs `AIS-catcher`. Band: marine VHF, around 162 MHz.

### APRS
Amateur-radio position reports, decoded through Direwolf. Needs `rtl_fm` and `direwolf`. Band: 2 m VHF (144.8 MHz in the UK and Europe).

### ADS-B aircraft
Aircraft positions from Mode S and ADS-B. Needs `readsb`. Band: 1090 MHz. The results are shown on the Map tab, drawn over the offline cached tiles, rather than as a card list. `readsb` ships in Debian 13 but not Debian 12.

### Weather satellites
Use Satellites to find a Meteor-M pass. At the start of the pass press Start here, then Stop at the end. Check the pass folder in Files and open Satellites for pictures. An empty folder does not mean a picture was decoded. Needs `satdump` and `nice`. Choose **Fetch Meteor orbits** in [Satellites](Satellites) for pass times. The tab uses SGP4 without needing `python3-ephem`. NOAA APT is no longer broadcast, so Meteor-M LRPT is what works.

**Save pass list** writes a dated index of up to 200 recent Meteor-M folders with image files to **Files > Notes**. Open **Satellites** to inspect the pictures. A file count does not verify image quality.

### ACARS
Aircraft ACARS messages on the VHF band. Needs `acarsdec`.

### VDL Mode 2
VHF Data Link mode 2 aircraft messages. Needs `dumpvdl2`.

### Radiosondes
Weather-balloon radiosondes between 400 and 406 MHz. Enter the frequency in MHz before starting. The RS41 card needs `rtl_fm`, `sox` and `rs41mod`.

**Save readings** keeps up to 200 recent radiosonde readings in **Files > Notes** with UTC reception times, altitude, temperature and humidity when available. It omits coordinates, serial numbers and raw messages.

### Pagers
POCSAG and FLEX pager messages. Needs `rtl_fm` and `multimon-ng`. Choose a frequency in MHz. Only the paging standard appears in the card history. Message text and addresses stay out of the display and notifications.

### HFDL
HF Data Link aircraft messages on the shortwave bands. Needs `dumphfdl`. Band: HF, so an upconverter is needed. Ground stations and aircraft transmit on HFDL; this only listens.

### NAVTEX
In **SDR**, select **Ham It Up (+125 MHz)** if that is the upconverter fitted.
In **Decoders > Marine and aviation**, choose **518 kHz** for the international
service or **490 kHz** for the national service. Select Start. Stop before changing
channel. The card shows the receiver frequency and the offset in use. It needs
`rtl_fm` and an upconverter.

The SITOR-B decoder combines repeated characters and groups messages by station
and subject, with the newest group first. A star marks an unrecovered character
and (part) marks an incomplete message. Station names are estimates for waters
around the British Isles because station letters are reused elsewhere.

### DAB radio
I use **Start** to list DAB and DAB+ stations on VHF Band III (around 174 to 240 MHz).
Select a station and press Enter to play it. Esc stops playback. Scanning needs
`welle-cli`. With a supported stream player such as `mpg123`, the card shows
the broadcaster's DLS text and current slideshow picture when available.

A broadcaster may include a logo in a slide. The [welle-cli service data](https://github.com/AlbrechtL/welle.io/blob/master/src/welle-cli/jsonconvert.cpp#L121-L139)
and [slideshow endpoint](https://github.com/AlbrechtL/welle.io/blob/master/src/welle-cli/webradiointerface.cpp#L958-L984)
provide no separate station logo. I leave the picture area empty when the station
has no slide.

### EPIRB beacons
406 MHz distress-beacon bursts, decoded to a beacon identity. Needs `rtl_fm`. Decode only: this kit never synthesises a beacon.

### SAME weather alerts
NOAA Weather Radio alert headers on the 162 MHz channels, using `rtl_fm`. This is a United States service. The receiver decodes headers only. While it is running, I also show new alerts as app-wide toasts, including the event, issuing organisation and affected states. Warnings and watches have different severity colours. SAME weather and emergency alerts are enabled by default in Settings > Notifications.

### TETRA
TETRA network and control metadata from a downlink carrier. The backend finds its own decoder, so the card reads **Not installed** until one is present. Band: typically 380 to 430 MHz. Voice is out of scope: this reads the network side only, receive only.

### P25 and DMR
The **Police / P25 and DMR** card has a view of nearby licensed P25 sites from the kit’s own position, the current call, recent calls and talkgroups. Press **Monitor** to read an existing local OP25 receiver and DMR gate state. Hold call, Release hold and Skip call control that receiver. Clear and encrypted calls are labelled separately. P25 runs through OP25; the DMR side is a clean-room classifier (`ops_agent/dmrgate.py`). Needs OP25 on the PATH. Encrypted calls are skipped and labelled, never decoded: this kit cannot break, key or descramble anything.

<!-- image: decoders-police-p25.png - Police view with nearby sites, calls and talkgroups -->

<!-- image: same-alert-toast.png - a SAME alert visible over another tab -->

## Decoders that are not on this tab

A few decoders use the live SDR audio directly:

- **RDS**, **VOR bearing** and **Fox hunt** read the sound the [SDR](SDR) tab already produces. Each has its own switch in Settings > SDR, and the readout shows on the SDR tab once it is on and you are tuned to the right signal in the right mode.
- **Morse (CW)** is read straight from the demodulated audio and shown under the SDR waterfall when you are in CW, USB or LSB. There is nothing to switch on.
## Sub-GHz and remotes

**Sub-GHz survey** listens on 433.92 MHz for 20 seconds using `rtl_433` and classifies the remotes it hears. **Garage and gate remotes** reads saved survey captures and identifies rolling-code (KeeLoq) remotes. Both are receive and classify tools. Neither replays a capture nor opens a remote.

See [Saved Items](Saved-Items) for managing captures and [CLI Usage](CLI-Usage) for headless commands.
