# SDR

The AIO board has an RTL-SDR receiver on its own rail. It receives only: nothing here can transmit.

The `sdr` feature of the installer installs the RTL-SDR tools and a recovery that brings back a tuner that has stopped answering. The `adsb` feature (off by default) installs `readsb`, the aircraft receiver.

## Switching it on

```bash
aiov2_ctl SDR on
aiov2_ctl SDR off
```

Or tap the SDR rail in the tray or the Ops app, or press `D` in the app.

## One program at a time

The dongle has a single owner. The Ops app's SDR tab, the Ops console, SDR++, `readsb` and tar1090 cannot use it at the same moment. If a program says the device is busy, close the other one.

## In the Ops app

The SDR tab is there while the SDR rail is on. The radio starts when you open the tab and is given back as soon as you leave it.

The top of the page is a spectrum with a waterfall under it and the frequency drawn over it. Click the spectrum to tune to that point. A shaded band over the spectrum shows the IF bandwidth, the width the receiver listens to around the frequency; drag either edge to widen or narrow it. Each mode opens at a sensible width and keeps to its own limits: about 200 kHz for broadcast WFM, 50 kHz for FM and 12.5 kHz for NFM, narrower again for the voice and CW modes. Below are rows of large keys:

- **Tuning.** `<` and `>` step one channel. `<<` and `>>` seek: move to the next signal in this band and stop there.
- **SCAN** keeps seeking through the band, waiting a few seconds on each signal. Press it again, or tune by hand, to stop.
- **Frequency box.** Type a frequency in MHz (`98.8`, `145.5`, `27.185`) or a CB channel (`cb 19`) and press Enter.
- **Bands and modes.** Ready-made bands set the mode and filter for you, among them broadcast FM, airband, 2 m and 70 cm amateur, marine VHF, PMR446, CB and NOAA weather. There are also lists of CB channels and FM stations. Modes are WFM, FM, NFM, AM, USB, LSB and CW.
- **Listen, volume and squelch.** Sound is off until you turn **Listen** on. Squelch mutes the speaker until a signal is stronger than the level you set.
- **Upconverter.** For short wave with an upconverter such as the Nooelec Ham It Up (+125 MHz), or a custom offset. With it set, you tune the real frequency, for example 7.1 for 40 m.
- **Bias-T.** See below.

A signal meter shows how far the tuned signal stands over the noise, in dB.

The receiver runs a proper channel filter before it demodulates, so the mode you choose hears only its own channel. The demodulation runs in real time on the uConsole's own ARM core, and the sound comes out loud, at full bandwidth and without clipping.

### UK CB

UK CB listening works, and needs no upconverter: tune a CB channel and listen. Channel 19, the common calling channel, is 27.78125 MHz in NFM. Use a CB (27 MHz) antenna. CB is weak-signal at the best of times, so a good antenna is the difference between hearing a conversation and hearing noise.

### Antenna aid

The **ANT** key, at the end of the top row, adds a strip across the bottom of the waterfall to help you set a telescopic antenna. The waterfall keeps running above it. The strip has three parts:

- **The reading (measured).** How far the signal at the tuned frequency stands over the noise, as a big number. Under it is an arrow and a word: better, worse or steady. The best so far is under that. With no steady signal it shows `--` and says so, because with nothing to hear there is nothing to measure. Tune to a steady station in the band you care about first.
- **The last 30 seconds (measured).** A small graph of the reading, oldest on the left and now on the right, with a dashed line at the best so far. The scale fits itself to the readings, so a change of a few dB shows clearly; the shading under the line turns green when it is getting better and orange when worse. Slide the antenna and watch the line.
- **The antenna (calculated).** A ruler the length of a hand-held telescopic antenna (1.3 m), marked at the quarter wave for the tuned frequency (71.25 / MHz metres, with the usual 0.95 shortening factor), and at the half and 5/8 wave when they fit. With an upconverter the lengths are for the real frequency shown, which is the one the antenna hears. When a quarter wave is longer than the ruler, as on CB, it says fully out is best. On a narrow window this part is left out first.

The dongle cannot measure the antenna itself: not its length, its resonance or its SWR. It can only measure the signal it receives. Its gain is automatic, so only the signal over the noise is compared, and the reading wanders by a dB or two on its own.

Optionally, type `ant 70` in the frequency box to say your antenna is 70 cm long: it is marked on the ruler, and the spectrum marks where that length is a quarter wave (and three and five quarters), worked out from the length you gave. `ant off` clears it. Nothing is saved, and the history starts again when you retune or leave the tab.

#### Band test

One station says little about an antenna across a band, because every station has its own strength. The band test compares the same stations over time instead. With ANT on, tap the **TEST** tab on the top edge of the strip:

1. It sweeps the band you are tuned to (for broadcast FM all of 87.5 to 108 MHz) and picks up to six steady stations spread along it. If it finds fewer than two, it says so and stops.
2. It measures each one once: the start.
3. It then keeps measuring the same stations. The middle of the strip shows one bar per station along the band, up in green when it is better than at the start and down in orange when worse, with a small mark at its best. The big number is the average change, for example `+2.4 dB vs start`, and when the low and high ends of the band differ by more than 2 dB it says so, for example `low end +4, high end -1`: the length is moving the antenna's best part of the band.

Slide the antenna and watch the bars. Changes under 1.5 dB are counted as no change, because stations drift by that much on their own. Tap the reading on the left for a new start. The test hops the receiver round the band, so listening is paused while it runs. Tap TEST again, turn ANT off, tune by hand or leave the tab to stop it: the frequency, the mode and listening are put back. Squelch and Bias-T are never touched, and nothing is saved.

[![The SDR tab](img/app/tab-sdr.webp)](img/app/tab-sdr.webp)

## Bias-T

Bias-T puts a few volts on the antenna lead to power an amplified antenna, an LNA or an upconverter. It can damage an antenna that is a DC short.

- It is never switched on for you.
- In the Ops app it is switched off when you leave the SDR tab.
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

## If the dongle is not found

```bash
sudo aiov2_ctl --fix-sdr
```

The kernel's DVB-T television driver can claim the dongle before any radio program gets it. This frees it. Also check that the SDR rail is on and that no other program has the dongle.

## In the Ops console

The console has an SDR panel with keys for tuning, bands, presets, scan, squelch, volume, Bias-T and the upconverter. See [Ops Console](Ops-Console).

## SDR++

`sudo aiov2_ctl --add-apps` installs SDR++ Brown, a full SDR program. See [Applications](Applications), and [Troubleshooting](Troubleshooting) if it has no sound on Debian 13.

