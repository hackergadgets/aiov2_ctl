# Radio

We have dressed the retro FM tuner as a cassette radio deck, with its static reel window, lit FM scale, signal meter and transport-style keys over the shared SDR receiver. Receive only: nothing here can transmit.

The Radio tab is a friendly front end. It drives the one shared SDR engine that the [SDR](SDR) tab owns, with no second dongle owner and no new radio path. It stays inside the FM broadcast band (87.5 to 108 MHz) and does the simple thing: listen to local radio.

## Switching it on

The Radio tab is opt-in and off by default. Turn it on in **Settings > SDR > Retro radio** (**Radio tab**), and it slots into your tab order without a restart.

The tuner shares the receiver that the SDR tab builds, so the SDR rail must be on, or a USB receiver plugged in, and the [SDR](SDR) tab opened once to power up the receiver. Until then the dial shows `---.--` and says so. The dongle has a single owner, so only one of the SDR tab and the Radio tab plays sound at a time: the Radio tab takes the receiver when you open it. The station keeps playing when you move to a tab that does not need the receiver. It stops when something else takes the receiver, when you press **Y** or when the SDR rail goes off.

## The face

- **Frequency and station.** A large readout in MHz, with the RDS programme service name under it when the station sends one.
- **STEREO light.** Lit when RDS reports a stereo signal, dim otherwise. It stays dim until there is a decode.
- **The dial.** A lit scale across the band with a needle at the tuned frequency. The scale brightens with the signal. Small dots under it mark your saved stations.
- **Signal meter.** A short segmented bar showing how far the tuned signal stands over the noise.

<!-- image: radio-cassette-deck.png - the FM cassette deck with tuning and preset keys -->

## Tuning

One thumb runs the lot, by the on-screen keys or the keyboard:

- **Tune.** The `−` and `+` tuning keys, or the left and right arrows, step one 0.1 MHz click. The step key switches between **Coarse · 100 kHz** and **Fine · 10 kHz**. Stepping off one end of the band wraps round to the other.
- **Seek.** The `◀` and `▶` seek keys, or the up and down arrows, snap to the next strong station in that direction. Only the signal level decides what counts as a station, read from the receiver's own scan. The scan measures each 100 kHz channel, so a seek lands on the station's own frequency and not the channel beside it. Seeking wraps round the band and stays put when nothing is strong enough.
- **Save.** The `☆ Save` key adds the current station to your presets, with the name in the **Preset name** box or the RDS name when there is one. On a saved station the key reads `★ Overwrite` and replaces the saved name. **Remove preset** drops it. Enter or Space saves a station, or drops it if it is already saved.

## Presets

A row of preset keys sits under the dial, one per saved station. Tap one to tune straight to it. A fresh radio starts with no presets: a fixed list of station names is only right for one transmitter area, so the radio never shows a name it cannot vouch for. A station's name comes from its own RDS broadcast, or from the name you gave it when you saved it; a frequency with no known name shows as the frequency. Presets you saved before this change are kept as they were. Presets are kept in your own preferences and use the same store as SDR stations and the Favourites list on the [Saved Items](Saved-Items) tab, so a broadcast FM station saved there appears here too.

## The shared receiver

Everything the tuner does is the SDR engine's own work: the WFM demodulator, the spectrum, the signal reading and the RDS decoder all live in the SDR code. The Radio tab only coordinates and holds state. That is why it needs the receiver powered first, and why it hands the dongle over as soon as something else needs it. For the full radio, with every band, mode and the antenna aids, use the [SDR](SDR) tab.
