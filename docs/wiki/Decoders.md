# Decoders

The Decoders tab gathers the receive-only decoders this kit can run in one place. It is honest about which are ready now and which need a tool installed first. Nothing here transmits.

Enable **Decoders** in **Settings > General**. Each card shows whether its tools are available. If you see **Set up**, use it to review the missing components. **Start** begins reception on a live card and **Stop** releases the receiver. Leaving the tab also releases it. Only one runner can use a dongle at a time.

Each card starts with its mark. ADS-B is **Proven in use**. Every other decoder card is **Bench tested** at the moment: it has been checked with recordings or made-up signals, and not yet marked as proven on the air. The DAB scan has found real stations on Shane's kit, but playing one still needs a check. **What works on my kit** in Help and `aiov2_ctl --what-works` give the same marks.

<!-- image: tab-decoders.png - the Decoders tab running -->

Live runners are available for sensors, AIS, APRS, ADS-B, NAVTEX, HFDL, DAB, SAME, Meteor-M, ACARS, VDL Mode 2, RS41 radiosondes, pagers and the sub-GHz survey. EPIRB and TETRA ask you to pick a saved I/Q recording. For ACARS and VDL Mode 2 the cards use the European channel sets. Only selected fields are shown.

See [SDR](SDR) for tuning the dongle by hand, and [Applications](Applications) for the receivers that run as their own apps.

## Checking tools over SSH

Use `aiov2_ctl --decode --check-tools` to check the executables for every headless decoder, or
`aiov2_ctl --decode --check-tools aprs --json` for a single kind. The JSON list includes the required
tools and any missing ones. A vertical bar separates alternatives. Exit code 0 means all selected tools
were found on PATH or in local AIS or HFDL installations, 3 means a tool was missing and 2 means the arguments were invalid.

This check does not run the executables, import decoder backends, take a receiver lock or test hardware.
The quick check looks up Python package names. To load the required NumPy and SciPy functions too,
run `aiov2_ctl --decode --check-tools rds --verify-imports --json`. Omit `rds` to check all kinds.
Missing and unusable libraries appear in the same missing list as commands and return code 3.
Timed captures check these imports before requesting the receiver. Tool versions and reception still need a separate check.

## Installing the tools

### From Settings

Use **Set up** on the card to open the relevant entry in **Settings > Features**. This route covers sensors, APRS, ADS-B, weather satellites, DAB, saved EPIRB recordings, NAVTEX, SAME and pagers. Review the packages before applying changes. Reopen Decoders to refresh the status.

### From the AIS, HFDL, ACARS, VDL Mode 2 and Radiosondes cards

Choose **Set up** and review the system packages, source addresses and checksums. Approval covers the changes shown. The build runs under your desktop account. Keep Ops open until the check finishes. Setup uses a blank recording and leaves reception off. Once built, the AIS, HFDL, ACARS and VDL Mode 2 cards have a **Repair** key that builds the decoder again.

- **AIS** builds AIS-catcher with RTL-SDR support and checks it with a blank recording. The local build leaves out the web viewer, API and delivery services.
- **HFDL** builds libacars and dumphfdl with SoapySDR support.
- **ACARS** builds libacars and acarsdec with RTL-SDR support. A local change checks for read errors at the end of a recording. Setup tests the decoder with a second of silent audio.
- **VDL Mode 2** builds libacars and dumpvdl2 with RTL-SDR support.
- **Radiosondes** checks RTL-SDR and SoX. If rs41mod is missing, setup builds it from pinned source files and tests the audio pipeline with silence.

For the same review in a terminal, run the corresponding command from the app directory as your desktop user.

```sh
python3 -m ops_agent.ais_setup
python3 -m ops_agent.hfdl_setup
python3 -m ops_agent.acars_setup
python3 -m ops_agent.vdl2_setup
python3 -m ops_agent.rs41_setup
```

Ops looks for the system decoder first, then the copy built under your account. **Ready** confirms tool availability. Check reception separately with your antenna and converter.

### Other tools

A decoder whose program is not installed is not listed. When some can be added, an **Add decoders** row at the foot of the tab says how many. Choose it to list them, each with its own **Set up** button, and choose it again to hide them. A decoder that this app cannot set up, such as TETRA or OP25, appears only once its program is installed. Install that tool from your distribution or its upstream project, then reopen the tab.

## The cards

The cards are 433 and 868 MHz sensors, AIS ships, APRS, ADS-B aircraft, Weather satellites, ACARS, VDL Mode 2, Radiosondes, Pagers, HFDL, NAVTEX, DAB radio, EPIRB beacons, SAME weather alerts, TETRA, Police / P25 and DMR, Sub-GHz survey, and Garage and gate remotes. You see the ones whose tools are installed.

### 433 and 868 MHz sensors
The card uses `rtl_433` at **433.92 MHz**. The backend also knows 868 MHz presets. The card does not switch between bands.

Two of those presets are for **Wireless M-Bus**, the radio that many European gas, water and heat meters use, at 868.95 and 868.3 MHz. No card or command tunes to them yet, so the app does not read these meters.

Select your sensor with the arrows or trackball. **R** renames it and **P** pins it above the other rows. A blank name restores the original label. The table groups readings by model, ID and channel. The detail pane shows the latest 12 readings and charts up to four numeric fields from the last 120 readings.

Names and pins stay in the local settings. Reading history stays in memory for the session. An unpinned sensor disappears after 30 minutes of silence. This screen draws on Stephen Paul's [Spectral Sensors screen](https://github.com/stephenbuildsstuff/spectral/blob/03bb220081a10cb979cd83a4a0694973f77b7489/native/qml/Sensors.qml), released under the MIT licence.

### AIS ships
Ships and navigation buoys on the marine AIS channels. Needs `AIS-catcher`. Band: marine VHF, around 162 MHz.

### APRS
Amateur-radio position reports, decoded through Direwolf. Needs `rtl_fm` and `direwolf`. Band: 2 m VHF (144.8 MHz in the UK and Europe).

### ADS-B aircraft
Aircraft positions from Mode S and ADS-B. Needs `readsb`. Band: 1090 MHz. The card reads `readsb.service` when it is running, and those aircraft are also on the Map tab. When it is not, **Start** listens with a private `readsb` as your own user and lists what it hears on the card, until you stop it or leave the tab. The status says which of the two it is. `readsb` ships in Debian 13 but not Debian 12.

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
HF Data Link aircraft messages on the shortwave bands. Needs `dumphfdl`. Band: HF, so an upconverter is needed. Choose the band on the card. Aircraft that send a position can also show on the Map tab. Ground stations and aircraft transmit on HFDL; this only listens.

### NAVTEX
In **SDR**, select **Ham It Up (+125 MHz)** if that is the upconverter fitted.
In **Decoders > Marine and aviation**, choose **518 kHz** for the international
service or **490 kHz** for the national service. Select Start. Stop before changing
channel. The card shows the receiver frequency and the offset in use. It needs
`rtl_fm`, NumPy, SciPy and an upconverter.

The SITOR-B decoder combines repeated characters and groups messages by station
and subject, with the newest group first. A star marks an unrecovered character
and (part) marks an incomplete message. Station names are estimates for waters
around the British Isles because station letters are reused elsewhere.

### DAB radio
Use **Start** to list DAB and DAB+ stations on VHF Band III (around 174 to 240 MHz).
Select a station and press Enter to play it. Esc stops playback. Scanning needs
`welle-cli`. With a supported stream player such as `mpg123`, the card shows
the broadcaster's DLS text and current slideshow picture when available.

A broadcaster may include a logo in a slide. The [welle-cli service data](https://github.com/AlbrechtL/welle.io/blob/master/src/welle-cli/jsonconvert.cpp#L121-L139)
and [slideshow endpoint](https://github.com/AlbrechtL/welle.io/blob/master/src/welle-cli/webradiointerface.cpp#L958-L984)
provide no separate station logo. The card leaves the picture area empty when the station
has no slide.

### EPIRB beacons
406 MHz distress-beacon bursts, decoded to a beacon identity. The card opens a saved I/Q recording and needs only NumPy. Decode only: this kit never synthesises a beacon.

### SAME weather alerts
NOAA Weather Radio alert headers on the 162 MHz channels, using `rtl_fm` and NumPy. This is a United States service. The receiver decodes headers only. While it is running, the app also shows new alerts as app-wide toasts, including the event, issuing organisation and affected states. Warnings and watches have different severity colours. SAME weather and emergency alerts are enabled by default in Settings > Notifications. Shane cannot test SAME on the air from the UK, so it stays marked untested on the air until someone in the United States confirms it.

### Alert watch
Turn on **Settings > Notifications > Alert watch** to have an alert reach you on any screen. It is off by default. It takes alerts from three decoders:

- **SAME**, untested on the air as above.
- **NAVTEX** navigational warnings, meteorological warnings, and search and rescue or piracy messages. Forecasts and other subjects stay on the card.
- **EPIRB** recordings you pick. The app does not listen for beacons live.

An alert shows along the top of every screen, as a pop-up and as a desktop notification, with what it is, where it came from and when it ends. Select the strip to read it, dismiss it or see the alerts heard before. NAVTEX and beacon messages carry no end time, so a NAVTEX alert stays for 12 hours after it was last heard and a beacon for one hour.

The watch only listens. It never starts or tunes the receiver. With it on, a SAME or NAVTEX decoder you started keeps running when you leave the tab. It stops when you open a screen that needs the receiver, such as **SDR**, press **Y**, or close the app. Anything else that needs the receiver, such as a scheduled capture, finds it busy until then. The status bar reads **Alerts: listening** or **Alerts: not listening**, and the watch window says why. Listening means the decoder is running, not that a signal is being received.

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

The **Decode** key on the SDR tab opens the right one of these, or the right card here, for the frequency you are on. See [Decode and timed captures](SDR#decode-and-timed-captures).

## Sub-GHz and remotes

**Sub-GHz survey** uses `rtl_433` to tell whether a remote sends the same code every press (it can be replayed, which is a finding) or a rolling code. Use it on remotes you own or have been asked to check.

1. Choose the frequency (433.92 MHz unless you change it) and press **Start**. It listens for 20 seconds.
2. Press one button on the remote once, then release it. One Start counts as one press, however long you hold the button, because a held button repeats one frame even on a rolling-code remote.
3. Press **Start** again and press the same button. Three presses are asked for. The verdict firms up from the second.
4. **Next remote** keeps that verdict and begins another. **Save report** writes a CSV that Files lists with the sub-GHz captures.

The verdict gives its confidence and says whether it rests on timing alone or on the presses. A press from a different kind of signal, or from another KeeLoq remote, is not counted. If a KeeLoq frame is heard unchanged the result is left as not settled, because the button was probably still held. If likely fixed-code timing gives different codes, the verdict says so and asks you to check it was one remote and one button.

The card shows a KeeLoq remote's serial, button and battery state. For a fixed-code remote it shows only the last two characters of the ID, since the full ID and button are the code itself. The survey keeps what it hears in memory only. The report holds the frequency, encoder family, verdict, confidence, number of presses and KeeLoq battery state. It has no code, serial number or name in it.

**Garage and gate remotes** names the remotes the survey has heard since Ops was opened, and any older saved captures. Use it on remotes you own or look after. Neither card replays a capture nor opens a remote.

| Remote | What is read | What is not |
|---|---|---|
| Security+ 1.0 (Chamberlain, LiftMaster, Craftsman) | Remote number, button and counter. The counter is shown as evidence of a rolling code and nothing is done with it | Anything that would work out or send a next code |
| KeeLoq (Microchip HCS200 and HCS300) | Serial, button and battery state | The hopping code, which is encrypted. A KeeLoq remote cannot be replayed or opened from a capture |
| Security+ 2.0, Genie, Somfy, FAAC, BFT and others | Not named. The survey can still judge fixed or rolling when `rtl_433` slices the frames | Any number or button |

For Security+ 1.0 choose 315 or 390 MHz in the survey first. The reader needs the pulse timing that `rtl_433` prints with each signal. If a run comes without it, the survey card says Security+ was not checked. The frame has no check digit, so a code heard only once is marked as not confirmed. The Security+ reader has been checked with made-up signals, not yet with a real remote on the kit.

From a terminal, `aiov2_ctl --decode subghz-survey --presses 3 --seconds 10 --report walk.csv` does the same for one remote and says when to press. Add `--mhz 315` for another frequency.

See [Saved Items](Saved-Items) for managing captures and [CLI Usage](CLI-Usage) for headless commands.
