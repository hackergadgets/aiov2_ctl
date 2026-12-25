# Satellites

The Satellites tab lists the satellite passes coming up over your position and lets you tune to one on the shared receiver. It receives only: nothing here can transmit.

The tab is opt-in and off by default. Switch it on in Settings > Tabs (Satellite passes). It reads a GPS fix and hands a frequency to the [SDR](SDR), so it needs the SDR and GPS rails on.

## What it shows

Each row is one pass in the next 12 hours that climbs above 10 degrees, soonest first:

- The satellite's name and a countdown to when it rises.
- When it rises, peaks and sets, and how high it climbs at its best (the maximum elevation).
- The bearing it rises and sets at, so you know where to look and where to point an antenna.
- Its downlink frequency, when one is known, drawn from the built-in list in `ops_agent/satpass.py`.

**Filter** shows all passes, only the ones you can receive, or only those with no listed downlink. **Sort** orders the list by time, by what you can receive or by downlink frequency.

From a terminal, `aiov2_ctl --satpasses [--hours N] [--json]` lists passes for the next 24 hours, or up to 168.

This tab is bench tested. Following and recording a real pass still needs a check.

The passes are worked out on the uConsole from orbital data (TLEs), by `ops_agent/satlib.py`. While the list is open it keeps the amateur TLE cache fresh, fetching new orbital data from Celestrak when the cached copy is more than about a day old; a failed fetch just keeps the last file, so it still works offline once the cache is warm.

## Meteor-M passes

Choose **Fetch Meteor orbits** to download public weather satellite orbits from CelesTrak. Your position stays on the device. The button does not start a recording or tune the receiver. With a GPS fix, the tab predicts passes using SGP4, even without `python3-ephem` or SatDump. SatDump is needed to decode pictures.

The Weather satellite pictures option installs SatDump and python3-ephem. If you already have SatDump, check Settings for missing dependencies. Without ephem, `aiov2_ctl --satpasses` can use saved Meteor orbits within 48 hours of their epoch. Daylight is unknown in this mode. Refresh the orbits in Satellites before going offline.

The tab shows how many Meteor-M orbits it can use. It rejects bad checksums, mismatched satellite numbers and orbital epochs more than 48 hours away from the device clock. If the refresh fails, the previous file stays in place. Check the clock and connection before trying again.

## Tune to a pass

Start the [SDR](SDR) and choose a suitable mode first. In Satellites, select a pass and press **Tune to pass**. With a fix and orbit data the app follows the shifting downlink once a second. Before the pass it tunes to the predicted frequency at rise. Without that data you can still tune once to a listed downlink. Doppler updates never switch rails or change demodulation mode. The app may ask to power a rail when opening the tab.

Use **Offset -** and **Offset +** or the bracket keys to adjust by 500 Hz. Press **0** to clear the offset. The app keeps it for the same pass. You can go straight to the SDR tab to listen and the follow carries on. **Stop follow**, opening any other tab, losing the receiver or reaching the end of a pass stops the updates.

Following pauses during manual and scheduled recordings. **Schedule capture** or **S** queues a fixed-frequency I/Q recording with a minute either side of the pass. For a Meteor-M satellite it asks whether to **Record I/Q** or **Decode Meteor-M**. To check or remove a job, open **Decode > Scheduled captures** on the SDR tab.

## What it cannot do

- It cannot point an antenna for you.
- It cannot transmit, so it never answers a satellite or uplinks anything.
- A pass with no known downlink is still listed for timing, but there is nothing to tune to.

## Pictures

The Satellites tab also browses the pictures from saved passes, grouped by pass. The tab shows the pass name, picture number and filename, with a recording marker while a pass is being captured. Record a Meteor-M LRPT pass using SatDump on the [Decoders](Decoders) tab. When SatDump produces the images, they appear here. **Previous** and **Next** step through them, **Open in Files** shows the folder and **Weather decoder** opens the decoder card.

<!-- image: satellite-pictures.png - pictures grouped by recorded satellite pass -->
