# Offline Maps

The Offline maps tab saves map tiles for an area to disk, so the Map tab can draw it with no signal. It receives only: nothing here touches a radio.

## What it does

The Map tab reads its tiles from one disk cache. This tab writes to the same cache and reports on it, so whatever you save here is exactly what the Map tab later draws. There is nothing new to set up: pick an area, save it, and the Map has it offline.

## Switching it on

The tab is opt-in and off by default, so a stock install is unchanged. Turn on **Keep offline map tiles** in Settings > Platform. The Offline maps tab appears next to Map. Map and Settings > Map also offer **Save offline area**, opening the same download controls.

## The coverage line

At the top the tab says how much is on disk, for example `12.3 MiB cached (2% of the 512.0 MiB cap)`. The cache has a size cap; when it is full the oldest-used tiles are evicted first, so saving a new area can quietly free an old one. The line refreshes while the tab is open.

## Saving an area

1. **Area radius.** The half-width in kilometres of a square around the Map's current centre. The controls use the Map centre, so pan the Map to the area you want before opening them.
2. **Zoom levels.** The span of detail to save, from a low (zoomed out) level to a high (zoomed in) one. More zoom levels mean many more tiles.
3. **Estimate.** Tap it to see the size before you commit, for example `640 tiles (120 already cached), about 7.6 MiB to download`. Tiles already on disk are not fetched again.
4. **Save this area.** Starts the download. The progress bar fills as tiles arrive, and the status line turns the good-state colour while it runs.

When it finishes, the status line says what happened, for example `Saved 480 new tiles; 120 already cached.`, and the coverage line updates. A very large area is refused with the tile count and the limit, so pick a smaller radius or fewer zoom levels.

## Cancelling

**Cancel** stops the download cleanly at the next tile; the status then says it stopped early and keeps whatever had already been saved. Leaving the Offline maps tab or closing the download dialog stops a running download the same way, so a download never carries on in the background.

## You need your own tile server

Map data is OpenStreetMap, and the OpenStreetMap Foundation's tile policy forbids bulk downloads. So a download needs a tile server of your own, or one that allows bulk use, set in Settings > Map. With the default public server the tab refuses the download and shows that reason rather than failing silently. Day-to-day map viewing on the Map tab is unaffected; only the bulk save needs your own server.

## Importing tiles you already have

The tile cache can also take in tiles you already have, from an MBTiles file or a `z/x/y.png` folder tree, landing in the same cache this tab reads. This is a backend capability in `ops_agent/tiles.py` (the `import_mbtiles` and `import_folder` methods); these import methods have no command-line or on-screen import control. For supported cache downloads and status commands, use `aiov2_ctl --tiles --help`.

## Credits

Map data (c) OpenStreetMap contributors, ODbL. The tile cache is based on work from Spectral by Stephen Paul, used under the MIT licence.

See also [SDR](SDR) and [GPS](GPS).

![The Offline maps tab with the area download controls](img/demo/offline-maps-download.webp)

## Tracks on the map

On the Map tab, open **Show contacts** to see the tracks alongside the map. I list the contacts from the currently displayed sources. Up and down select a track, A or Enter centres it, and left and right zoom. Space or the Start/Stop button controls the selected track's receiver where available.

<!-- image: map-tracks-list.png - the map and its tracks sidebar -->
