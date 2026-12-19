# Satellites

The Satellites tab lists the satellite passes coming up over your position and lets you tune to one on the shared receiver. It receives only: nothing here can transmit.

The tab is opt-in and off by default. Switch it on in Settings > Platform (Satellite passes). It reads a GPS fix and hands a frequency to the [SDR](SDR), so it needs the SDR and GPS rails on.

## What it shows

Each row is one upcoming pass, soonest first:

- The satellite's name and a countdown to when it rises.
- When it rises, peaks and sets, and how high it climbs at its best (the maximum elevation).
- The bearing it rises and sets at, so you know where to look and where to point an antenna.
- Its downlink frequency, when one is known, drawn from the built-in list in `ops_agent/satpass.py`.

The passes are worked out on the uConsole from orbital data (TLEs), with the helpers in `ops_agent/satlib.py`. While the list is open it keeps the TLE cache fresh, fetching new orbital data from Celestrak when the cached copy is more than about a day old; a failed fetch just keeps the last file, so it still works offline once the cache is warm.

## Tune to a pass

Choose a pass with a known downlink and the tab hands that frequency to the SDR. It sets the frequency only; it does not change the demodulation mode, so pick a mode that suits the satellite on the SDR side. The dongle has a single owner, so tuning a pass takes the receiver the same as the SDR tab does; see [SDR](SDR) for what that means. The actual decoding of a weather-satellite picture is a separate step on the SDR side.

## What it cannot do

- It cannot point an antenna or track a pass for you; it only tells you when and where to look.
- It cannot transmit, so it never answers a satellite or uplinks anything.
- A pass with no known downlink is still listed for timing, but there is nothing to tune to.

## Pictures

The Satellites tab also browses the pictures from saved passes, grouped by pass. I show the pass name, picture number and filename, with a recording marker while a pass is being captured. Record a Meteor-M LRPT pass using SatDump on the [Decoders](Decoders) tab. When SatDump produces the images, they appear here.

<!-- image: satellite-pictures.png - pictures grouped by recorded satellite pass -->
