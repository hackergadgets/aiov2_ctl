# SDR

The AIO board has an RTL-SDR receiver on its own rail. It receives only: nothing here can transmit.

The `sdr` feature of the installer installs the RTL-SDR tools and a recovery that brings back a tuner that has stopped answering. The `adsb` feature (off by default) installs `readsb`, the aircraft receiver.

## Switching it on

```bash
aiov2_ctl SDR on
aiov2_ctl SDR off
```

Or tap the SDR rail in the tray or the Ops app, or press `D` in the app.

## More than one receiver

You can use the receiver on the AIO board, a USB RTL-SDR such as a Nooelec NESDR, or have both connected and choose. Open **Settings > SDR > Receivers**. With two connected, they are also at the bottom of the converter menu on the SDR tab.

- **Automatic** takes the board's receiver first, then a USB one.
- A receiver you choose is never swapped for another. If it is missing, the page says so.
- A USB receiver does not need the SDR rail. The SDR tab appears while it is plugged in.
- Calibration and converter settings are kept for each receiver.

From a terminal:

```
aiov2_ctl --receivers
aiov2_ctl --receivers --use nesdr
aiov2_ctl --receivers --converter on-board ham-it-up
```

### Ham It Up

A Ham It Up can go on a USB dongle or straight into the SDR port on the AIO. Connect its output to the receiver and your antenna to its input, power it over USB, then set the converter for that receiver. Tune the real frequency: the app adds the 125 MHz for you. Set the converter to **None** when the Ham It Up is switched to passthrough.

The Ham It Up and Ham It Up Plus are powered over USB, so Bias-T is held off while one is set. The Ham It Up Nano can be powered up the antenna lead, so choose **Ham It Up Nano** if you have that one.

Only one receiver is used at a time. SatDump and dablin cannot be told which receiver to use, so unplug one, or switch the SDR rail off, before using them.

## One program at a time

The dongle has a single owner. The SDR engine and the decoder runners take a shared per-device lock, including when used from the CLI. The Ops app's SDR tab, the Ops console, SDR++, `readsb` and tar1090 cannot use it at the same moment. If a program says the device is busy, close the other one, or hand the dongle over:

```bash
aiov2_ctl --sdr-owner              # who has the dongle now (read only)
aiov2_ctl --sdr-owner sdrpp        # what giving it to SDR++ would stop and start, changing nothing
aiov2_ctl --sdr-owner sdrpp --yes  # do it
```

The choices are `app`, `adsb` (`readsb`), `ais` (AIS-catcher) and `sdrpp`. The same four are in the Ops app under **Settings > SDR > Who has the dongle**, and behind **CHOOSE** on the SDR tab when the dongle is busy. The app names everything it would stop and asks first. The SDR rail is switched on if it is off.

- Nothing is saved and nothing starts again by itself. A service that was stopped stays stopped until you start it, choose it again or restart the uConsole with it enabled.
- The command does not stop a receiver the app itself is running. Stop it in the app, or make the choice there.
- AIS-catcher starts as `ais-catcher.service` if you have that. Otherwise the app's own AIS decoder starts, and from a terminal the dongle is left free for it.
- If SDR++ would be silent on Debian 13, the app offers to add its [sound output](Troubleshooting#no-audio-in-sdr-debian-trixie--pipewire) first, and asks.
- A program that will not close is reported and nothing new is started. It is never forced.

## In the Ops app

The SDR tab is there while the SDR rail is on. The radio starts when you open the tab. It keeps playing when you move to a tab that does not need the receiver. It is given back when something else takes the receiver, when you press **Y**, when the SDR rail goes off or when you close the app.

The top of the page is a spectrum with a waterfall under it and the frequency drawn over it. Click the spectrum to tune to that point. Click it, or press Tab, to give it the keyboard, and an orange border shows it has it: now the arrow keys tune. Left and right step by the same fine amount as the on-screen `<` and `>` keys (per mode, down to 500 Hz on CW), and up and down take a coarser jump for moving across a band. A shaded band over the spectrum shows the IF bandwidth, the width the receiver listens to around the frequency; drag either edge to widen or narrow it. For the single-sideband and CW modes the band sits on one side of the carrier, as those modes hear. Each mode opens at a sensible width and keeps to its own limits: about 200 kHz for broadcast WFM, 50 kHz for FM and 12.5 kHz for NFM, narrower again for the voice and CW modes. Below are rows of large keys:

- **Tuning.** `<` and `>` step one channel. `<<` and `>>` seek: move to the next signal in this band and stop there.
- **SCAN** keeps seeking through the band, waiting a few seconds on each signal. Press it again, or tune by hand, to stop.
- **Frequency box.** Type a frequency in MHz (`98.8`, `145.5`, `27.185`) or a CB channel (`cb 19`) and press Enter.
- **Bands and modes.** Ready-made bands set the mode and filter for you, among them broadcast FM, airband, 2 m and 70 cm amateur, marine VHF, PMR446, CB and NOAA weather. There is a CB channel list, with each channel named and tuned for you (`UK19 - 27.781250 - FM`, and the same for the CEPT plan as `CEPT19`), and a list of FM stations. Modes are WFM, FM, NFM, AM, USB, LSB and CW.
- **Listen, volume and squelch.** Sound is off until you turn **Listen** on. Squelch mutes the speaker until a signal is stronger than the level you set.
- **RF gain.** The tuner's own gain, before anything is decoded. **Auto** lets the dongle choose, **Manual** holds a fixed gain, and **Weak** uses the maximum for faint signals such as CB. Too much gain on a strong band only adds noise.
- **Upconverter.** For short wave with an upconverter such as the Nooelec Ham It Up (+125 MHz), or a custom offset. With it set, you tune the real frequency, for example 7.1 for 40 m.
- **Bias-T.** See below.
- **Decode.** Opens the [decoder menu](#decode-and-timed-captures). When the frequency you are on suits a decoder, the key shows its name with a question mark.

A signal meter shows how far the tuned signal stands over the noise, in dB, with the best it has reached in brackets after it (`+12 dB over noise (peak +15)`), so a signal that came and went while you were moving an antenna still shows its best. The peak falls back after a while rather than sticking forever.

The receiver runs a proper channel filter before it demodulates, so the mode you choose hears only its own channel. The demodulation runs in real time on the uConsole's own ARM core, and the sound comes out loud, at full bandwidth and without clipping.

Right-click the spectrum to tune there, copy the frequency or measure the waterfall speed for 30 seconds.

### Oscillator correction (ppm)

Every dongle's crystal is a little off, so a station can sit a few kHz from where it should. You correct for this in the frequency box, in parts per million:

- `ppm` shows the correction set now.
- `ppm 12`, `ppm -8`, `ppm 0` set a whole-number correction by hand.
- `cal` (or `ppm cal`) calibrates for you: tune to a strong, steady FM station first, with no upconverter, and it measures how far that carrier is off and sets the ppm to match. Run `cal` again to check the offset has shrunk. This is bench tested.

The correction stays set until you change it, and it applies to every frequency.

### UK CB

UK CB listening works, and needs no upconverter: tune a CB channel and listen. Channel 19, the common calling channel, is 27.78125 MHz in NFM. Use a CB (27 MHz) antenna. CB is weak-signal at the best of times, so a good antenna is the difference between hearing a conversation and hearing noise.

### Antenna aid

The **ANT** key, at the end of the top row, adds a strip across the bottom of the waterfall to help you set a telescopic antenna. The waterfall keeps running above it. The strip has three parts:

- **The reading (measured).** How far the signal at the tuned frequency stands over the noise, as a big number. Under it is an arrow and a word: better, worse or steady. The best so far is under that. With no steady signal it shows `--` and says so, because with nothing to hear there is nothing to measure. Tune to a steady station in the band you care about first.
- **The last 30 seconds (measured).** A small graph of the reading, oldest on the left and now on the right, with a dashed line at the best so far. The scale fits itself to the readings, so a change of a few dB shows clearly; the shading under the line turns green when it is getting better and orange when worse. Slide the antenna and watch the line.
- **The antenna (calculated).** A ruler the length of a hand-held telescopic antenna (1.3 m), marked at the quarter wave for the tuned frequency (71.25 / MHz metres, with the usual 0.95 shortening factor), and at the half and 5/8 wave when they fit. With an upconverter the lengths are for the real frequency shown, which is the one the antenna hears. When a quarter wave is longer than the ruler, as on CB, it says fully out is best. On a narrow window this part is left out first.

The dongle cannot measure the antenna itself: not its length, its resonance or its SWR. It can only measure the signal it receives, so only the signal over the noise is compared, and with the gain on Auto the reading wanders by a dB or two on its own.

With RF gain set to a fixed value (Manual or Weak, not Auto), the strip adds a second measure: how far the antenna raises the dongle's own noise floor, shown as `antenna raises floor by N dB` beside the reading. The quietest floor seen since you last changed the gain or tuning stands in for a no-antenna floor, and the rise is how far the floor now sits above it. It only means anything at a fixed gain, because under Auto the dongle keeps moving the levels; it resets whenever the gain, bandwidth or ppm changes, and nothing is saved.

Optionally, type `ant 70` in the frequency box to say your antenna is 70 cm long: it is marked on the ruler, and the spectrum marks where that length is a quarter wave (and three and five quarters), worked out from the length you gave. `ant off` clears it. Nothing is saved, and the history starts again when you retune or leave the tab.

#### Band test

One station says little about an antenna across a band, because every station has its own strength. The band test compares the same stations over time instead. With ANT on, tap the **TEST** tab on the top edge of the strip:

1. It sweeps the band you are tuned to (for broadcast FM all of 87.5 to 108 MHz) and picks up to six steady stations spread along it. If it finds fewer than two, it says so and stops.
2. It measures each one once: the start.
3. It then keeps measuring the same stations. The middle of the strip shows one bar per station along the band, up in green when it is better than at the start and down in orange when worse, with a small mark at its best. The big number is the average change, for example `+2.4 dB vs start`, and when the low and high ends of the band differ by more than 2 dB it says so, for example `low end +4, high end -1`: the length is moving the antenna's best part of the band.

Slide the antenna and watch the bars. Changes under 1.5 dB are counted as no change, because stations drift by that much on their own. Tap the reading on the left for a new start. The test hops the receiver round the band, so listening is paused while it runs. Tap TEST again, turn ANT off, tune by hand or leave the tab to stop it: the frequency, the mode and listening are put back. Squelch and Bias-T are never touched. The ordinary band test saves nothing unless you ask it to.

#### Compare two antennas

This comparison is proven in use.

1. Tune to the band you want, stop recording, turn off Bias-T and choose a fixed RF gain. Right-click **ANT** or type `test ab` in the frequency box and press Enter.
2. Fit antenna A. Give it a new name and choose **Measure A**. The test finds up to six steady stations and saves a single pass. Listening resumes before you swap antennas.
3. Put antenna B in the same position. Enter a different name and choose **Measure B**. The receiver measures the exact frequencies saved for A without choosing a new set.
4. Read the signal over local noise for both antennas in dB. A positive B-A means a stronger signal relative to noise on B. The floor columns are relative receiver levels, not calibrated dBm. Unmatched frequencies are excluded from both medians. The floor difference stays blank unless both runs have matching settings and known fixed gain. The strip uses A and B for the columns and shows both full names in the summary.

Use `test list` to see saved names and `test cmp Whip Dipole` to compare saved runs on the ANT strip. Type `test off` to close the comparison. For an ordinary running or completed band test, `test save Whip` saves its **best** levels and replaces any earlier run with that name. The guide uses fresh names to protect earlier results. Records are stored under `$XDG_DATA_HOME/aiov2_ctl/antenna_ab.json`, normally in `~/.local/share`.

[![The SDR tab](img/app/tab-sdr.webp)](img/app/tab-sdr.webp)

## Bias-T

Bias-T puts a few volts on the antenna lead to power an amplified antenna, an LNA or an upconverter. It can damage an antenna that is a DC short.

- It is never switched on for you.
- In the Ops app it is switched off when the SDR receiver is given back or the app closes. Moving to another tab while the radio keeps playing leaves it on, so switch it off by hand before you change the antenna.
- Keep it off unless what is on the antenna lead needs it.

For the aircraft receiver there is a separate setting, because Debian's `readsb` does not switch the bias tee itself:

```bash
sudo aiov2_ctl --sdr-biastee on
sudo aiov2_ctl --sdr-biastee off
aiov2_ctl --sdr-biastee status
```

This powers the antenna input each time `readsb` starts. It stays on until the SDR loses power, so turn it off before connecting a passive antenna.

## Aircraft (ADS-B)

`readsb` decodes aircraft positions, and tar1090 shows them on a web page. `sudo aiov2_ctl --add-apps` sets up tar1090 so that `readsb` starts when tar1090 is opened and stops when it is closed. See [Applications](Applications).

- The tray's **App Services** menu shows whether `readsb` is running and can start, stop or restart it.
- In the Ops app, the Everything tab shows how many aircraft `readsb` hears, as a count and nothing else, and only when `readsb` is already running. It never starts it.
- `readsb` is in Debian 13 but not Debian 12. On a system without it the installer says so and installs the rest.

### Debian 13: a `readsb` that cannot read the dongle

Debian 13 builds `readsb` without RTL-SDR support. On its own it stops at once with `SDR type ... not recognized`, whatever the dongle is doing. The installer checks for this and, only when it is so, sets up `aiov2-adsb-feed.service`:

- `rtl_sdr` reads the dongle, a second `readsb` decodes it, and the messages go to `readsb.service` on this machine. tar1090, the map and the aircraft count work as usual.
- It starts and stops with `readsb.service`, so there is nothing new to start. Whatever stops `readsb` also frees the dongle, and `--sdr-owner` shows both as ADS-B (`readsb`).
- Your `/etc/default/readsb` is not changed. The gain, ppm and device you set there are used. A second file, `/etc/default/aiov2-adsb-feed`, tells `readsb` itself to leave the dongle alone.
- `--net-ri-port` in `NET_OPTIONS` has to stay on (30001 is the stock setting).
- The bias tee setting above follows whichever service opens the dongle.
- If a later `readsb` can read the dongle itself, the next install or update takes the feed away.

`aiov2_ctl --decode adsb`, a scheduled ADS-B decode and the ADS-B card on the Decoders tab work on Debian 13 too, without the service and without `sudo`. They need `rtl_sdr`. For as long as they listen they run the same feed with a `readsb` of their own, on a free port that only this machine can reach and in a folder that is removed afterwards. If `readsb.service` already has the dongle they read its aircraft instead and say so: with `--json` each one has `"heard_by": "readsb.service"`.

To set it up on a system that already has `readsb`:

```bash
sudo aiov2_ctl --install --only sdr
```

`aiov2_ctl --doctor` and `aiov2_ctl --rail-check` say when it is missing. For its log: `journalctl -u aiov2-adsb-feed -n 30`

## If the dongle is not found

```bash
sudo aiov2_ctl --fix-sdr
```

The kernel's DVB-T television driver can claim the dongle before any radio program gets it. This frees it. Also check that the SDR rail is on and that no other program has the dongle.

## If the sound goes off while listening

The line under the frequency says which of these it is:

| The line says | What happened | What the app does |
| --- | --- | --- |
| **SDR lost: rail or USB dropped, waiting for it to return** | The dongle left the USB bus: a sagging battery, a knocked lead, the rail switching off. | Keeps trying to reopen it, every few seconds for five minutes, and resumes the same frequency and mode with the sound still on. It never switches the rail on by itself. After five minutes it stops and asks you to retune. |
| **SDR stalled: no samples from the dongle, restarting it** | The dongle is there but stopped sending. | Restarts the capture and resumes. |
| **SDR read failed** or **SDR capture stopped unexpectedly** | The capture program failed. | Restarts it and resumes. |
| **Squelched: signal below threshold** | Nothing is wrong: the signal fell under your squelch level, for example while you moved the antenna. | Nothing. Lower the squelch, or wait for the signal. |
| **Audio output stalled** or **Audio output stopped** | The speaker, headphones or Bluetooth output stopped taking sound. | Restarts the sound output, up to five times, then stops and says so. |

When the radio comes back the line says so once, for example *SDR back after 4 s (rail or USB had dropped)*. With **Settings > Debug > Keep a local log** on, each of these is also counted in the field log under a fixed name (such as `sdr_device_lost`), with no frequency attached, so a drop-out can be matched against the battery readings afterwards.

## In the Ops console

The console has an SDR panel with keys for tuning, bands, presets, scan, squelch, volume, Bias-T and the upconverter. See [Ops Console](Ops-Console).

## SDR++

`sudo aiov2_ctl --add-apps` installs SDR++ Brown, a full SDR program. See [Applications](Applications), and [Troubleshooting](Troubleshooting) if it has no sound on Debian 13.

## Reading a paused waterfall

A new waterfall row means fresh input arrived. Revisiting the tab or refreshing the interface does not create extra rows from an old reading.

With the spectrum focused and a CB plan or FM Broadcast selected, **Shift+Up/Down** or **Page Up/Down** steps through named channels or FM presets. FM presets are your saved stations first, then what the last FM scan found, each shown by its saved name or, with none, by its frequency. The selected name appears below the frequency. A name is only shown when it is true where you are: one you saved, or the station's own RDS name. The list the app first shipped with is kept as one optional set, **Built-in UK stations (London and South East England only)**, off by default; turn it on or off from the last entry of the FM station list. It is saved with your other settings. With no named channels available, these shortcuts leave the frequency alone. The plain arrows still tune by frequency.

**Shift** with left or right takes finer steps in SSB and CW, **Home** puts the tuned frequency back in the middle, and **G** snaps to the channel grid where the band has one.

Press **H**, **?** or **F1** on the focused plot for the key guide. While it is open, clicks and tuning keys leave the frequency alone. Press **Esc** to close it. **L** locks the display range and **T** switches the fixed-time waterfall. **Tab** moves focus away from the plot so the arrows can navigate again.

## Saved stations and captures

SDR stations, Radio presets and the Favourites tab use the same saved-items store. Older station and FM preset files are folded into it when loaded. See [Saved Items](Saved-Items) and [Radio](Radio).

Use **REC IQ** to record the raw I/Q stream or **REC AUD** to record demodulated audio as WAV with Listen on. Raw I/Q takes about 288 MB a minute. Retuning ends either recording. The Files and Media tabs see the same capture catalogue. The CLI offers `aiov2_ctl --record --help`, `aiov2_ctl --calibrate --help` and `aiov2_ctl --fm --help` over the shared receiver. See [Decoders](Decoders) for operational receiver cards.

![The SDR tab with its recording controls and the signal readout](img/demo/sdr-recording.webp)

### The FM station list

With FM Broadcast selected, the station list also has **Search presets...** and **Manage stations...**. In Manage stations, **Remember current** keeps the station you are on. You can mark a favourite, rename it, add a note, remove it and undo that, or show **Favourites only**.

### Decode and timed captures

**Decode** opens a menu of decoders. RDS and Morse run on the SDR tab itself, and the others open their card on the [Decoders](Decoders) tab. **Scheduled captures** at the top of the menu records audio or I/Q, runs a decoder or takes a Meteor-M pass at a set time. **Release idle SDR** there frees the receiver for a job that needs it to itself. See [Timed recordings](Ops-App#timed-recordings).

### Band plan and other programs

The strip under the waterfall names the part of the band you are in. Right-click it to edit or reload the plan, or use **Settings > SDR**. Your own copy is `bandplan.json` in the app's preferences folder.

**Settings > SDR** also has these switches:

- **Decode RDS**, **VOR bearing** and **Fox hunt** show their readings on the SDR tab. FM with RDS is proven in use. VOR, Fox hunt and Morse are bench tested.
- **rigctl server** lets a logger or a Gqrx-style program on this uConsole tune the SDR. It answers only on 127.0.0.1, on the port you set, while the SDR has the radio. It cannot transmit.

## Scan all / Hunt

We added **HUNT** (Scan all / Hunt) to sweep the supported bands on the shared SDR and list signal hits. The Hunt window shows progress and counts, and tapping a hit tunes to it for listening. Turn on **Threshold watch** and choose the level in dB above noise to flag strong signals as they appear. It can use the available Wi-Fi survey, Bluetooth and mesh sources alongside the sweep. **Stop sweep** ends the hunt.

<!-- image: sdr-scan-all-hunt.png - Hunt progress, threshold watch and signal hits -->

## Waterfall colours

Under Settings > General > Display, choose **Waterfall colours** from Classic, Spectral, Grey, Amber and Ice. The ramp maps quiet to loud in the SDR waterfall and takes effect on new lines straight away.

<!-- image: sdr-waterfall-ramps.png - the waterfall colour ramp selector -->

Press the keyboard **Y** on any app tab to stop the shared radio and supported live receivers, including the map's receivers. External receiver monitors, recording sessions and the remotes card keep running. To start the SDR again, open its tab and press Retry.
