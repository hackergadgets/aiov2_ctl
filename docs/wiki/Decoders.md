# Decoders

The Decoders tab gathers the receive-only decoders this kit can run in one place. It is honest about which are ready now and which need a tool installed first. Nothing here transmits.

Each decoder is an information card: its title, one line on what it hears, any honesty note, and a chip on the right that reads **Ready** when the external tool it needs is on the PATH, or **Not installed** (naming the missing tool) when it is not. The tab is an index, not a launcher: there is no run control on a card. A decoder does its real work through the shared SDR dongle elsewhere in the app, and because there is one dongle, only one decoder listens at a time. The tab re-checks and repaints when you reopen it.

See [SDR](SDR) for tuning the dongle by hand, and [Applications](Applications) for the receivers that run as their own apps.

## Installing the tools

Most of these decoders need an external program that is not installed by default. Only two come through **Settings > Features**:

- `rtl-sdr`, which carries `rtl_fm`, with the **Software radio** feature.
- `readsb`, for ADS-B, with the **Aircraft receiver** feature.

Every other tool (`rtl_433`, `AIS-catcher`, `direwolf`, `satdump`, `acarsdec`, `dumpvdl2`, `multimon-ng`, `dumphfdl`, `welle-cli`, OP25) is installed by hand, from your distribution's packages or the project's own repository. A card names the tool it is waiting for, so you know what to add.

## The cards

### 433 and 868 MHz sensors
Weather stations, tyre-pressure sensors, doorbells and energy meters on the licence-free ISM bands. Needs `rtl_433`. Band: 433 and 868 MHz.

### AIS ships
Ships and navigation buoys on the marine AIS channels. Needs `AIS-catcher`. Band: marine VHF, around 162 MHz.

### APRS
Amateur-radio position reports, decoded through Direwolf. Needs `rtl_fm` and `direwolf`. Band: 2 m VHF (144.8 MHz in the UK and Europe).

### ADS-B aircraft
Aircraft positions from Mode S and ADS-B. Needs `readsb`. Band: 1090 MHz. The results are shown on the Map tab, drawn over the offline cached tiles, rather than as a card list. `readsb` ships in Debian 13 but not Debian 12.

### Weather satellites
Meteor-M LRPT weather-satellite passes. Needs `satdump`; pass prediction also needs `python3-ephem`. NOAA APT is no longer broadcast, so Meteor-M LRPT is what works.

### ACARS
Aircraft ACARS messages on the VHF band. Needs `acarsdec`.

### VDL Mode 2
VHF Data Link mode 2 aircraft messages. Needs `dumpvdl2`.

### Radiosondes
Weather-balloon radiosondes between 400 and 406 MHz. Needs `rtl_fm`.

### Pagers
POCSAG and FLEX pager messages. Needs `rtl_fm` and `multimon-ng`. Pagers can carry personal data, so message text is not kept by default.

### HFDL
HF Data Link aircraft messages on the shortwave bands. Needs `dumphfdl`. Band: HF, so an upconverter is needed. Ground stations and aircraft transmit on HFDL; this only listens.

### NAVTEX
Maritime safety broadcasts: navigational and gale warnings, forecasts and the like. Needs `rtl_fm`. Band: 490 and 518 kHz on short wave, so it needs an upconverter.

### DAB radio
DAB and DAB+ ensembles and their service lists. Needs `welle-cli` (`apt install welle.io`). Band: VHF Band III, around 174 to 240 MHz.

### EPIRB beacons
406 MHz distress-beacon bursts, decoded to a beacon identity. Needs `rtl_fm`. Decode only: this kit never synthesises a beacon.

### TETRA
TETRA network and control metadata from a downlink carrier. The backend finds its own decoder, so the card reads **Not installed** until one is present. Band: typically 380 to 430 MHz. Voice is out of scope: this reads the network side only, receive only.

### P25 and DMR
P25 and DMR voice calls, each shown as clear or encrypted. P25 runs through OP25; the DMR side is a clean-room classifier (`ops_agent/dmrgate.py`). Needs OP25 on the PATH. Encrypted calls are skipped and labelled, never decoded: this kit cannot break, key or descramble anything.

## Decoders that are not on this tab

A few decoders live elsewhere or only in the backend, so they do not appear as cards here:

- **RDS**, **VOR bearing** and **Fox hunt** read the sound the [SDR](SDR) tab already produces. Each has its own switch in Settings > SDR, and the readout shows on the SDR tab once it is on and you are tuned to the right signal in the right mode.
- **Morse (CW)** is read straight from the demodulated audio and shown under the SDR waterfall when you are in CW, USB or LSB. There is nothing to switch on.
- **SAME** (weather and emergency alert headers) is a backend decoder in `ops_agent/same.py` with no on-screen control of its own yet. It decodes only; it never synthesises or transmits a burst.
