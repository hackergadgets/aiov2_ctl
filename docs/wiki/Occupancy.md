# Occupancy

Leave the SDR sweeping one band for hours, then see what was busy, and when. It only listens.

Off by default. Turn it on in **Settings > Tabs > Spectrum occupancy**, and an **Occupancy** tab appears. It needs `rtl_power`, which comes with the installer's Software radio feature, and a receiver. It is bench tested.

## Record

1. Choose a band and press **Start**. If the SDR rail is off, the app asks before switching it on.
2. Leave it running. It carries on while you use other tabs, for up to 24 hours. Turning the tab off in Settings ends it.
3. Press **Stop**.

| Band | Range in MHz |
|---|---|
| Airband | 118 to 137 |
| 2 m ham | 144 to 146 |
| Marine VHF | 156 to 162.1 |
| PMR446 | 445.9 to 446.3 |
| 70 cm ham | 430 to 440 |
| 433 MHz devices | 433.05 to 434.79 |
| 868 MHz devices | 863 to 870 |
| FM broadcast | 87.5 to 108 |

The receiver does one job at a time. While this runs, the SDR tab, Radio and the decoders cannot use it.

## Read the chart

Frequency runs from left to right and time runs down, oldest at the top. The brighter a cell, the further that signal stood above the noise. Move with the arrow keys, or jump along the band with Page Up and Page Down: the line below gives the frequency, the time, the strength, and the position if the GPS had a fix.

The bottom line lists the busiest channels and how much of the time each was in use. A channel counts as busy at 10 dB or more above the noise.

**Open saved recording** brings back an earlier one.

## Limits

- It shows that something was sending, not what it was.
- One sweep is made about every ten seconds, or as fast as a wide band allows, so a short call can be missed.
- Steady marks at multiples of 28.8 MHz are usually the receiver's own. They are left out of the busiest list.
- On a wide band, several channels can share one column.

Recordings are kept in `~/Recordings/Occupancy`. They can hold where you were, so treat them as private.

For a range of your own, see [Spectrum occupancy](CLI-Usage#spectrum-occupancy) in CLI Usage. The method comes from Stephen Paul's [Spectral](https://github.com/stephenbuildsstuff/spectral) (MIT).
