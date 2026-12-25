# Offline Maps

**Offline maps**, on the Map tab, saves map tiles for an area to disk, so the map can be drawn with no signal. It receives only: nothing here touches a radio.

## What it does

The Map tab reads its tiles from one disk cache. Offline maps writes to the same cache and reports on it, so whatever you save here is exactly what the map later draws. There is nothing new to set up: pick an area, save it, and the Map has it offline.

## Where to find it

Press **Offline maps** under the map on the Map tab. The controls take the place of the map, and **Back to map** returns to it. The Map tab is off by default: turn on **Show the Map tab** in Settings > Map. Settings > Map also has **Save offline area**, which opens the same controls.

Offline maps used to be a tab of its own. Asking Squelch to open offline maps still opens it, and so do a saved shortcut, start screen or `--tab "Offline maps"`. If your saved tab order had it, the Map tab takes the earlier of the two places. If you had only **Keep offline map tiles** on in Settings > Tabs and never chose about the Map tab, the Map tab now shows.

## The coverage line

The first line says how much is on disk, for example `12.3 MiB cached (2% of the 512.0 MiB cap)`. The cache has a size cap; when it is full the oldest-used tiles are evicted first, so saving a new area can quietly free an old one. The line refreshes while the controls are open.

## Saving an area

1. **Area radius.** The half-width in kilometres of a square around the Map's current centre. The controls use the Map centre, so pan the Map to the area you want before opening them.
2. **Zoom levels.** The span of detail to save, from a low (zoomed out) level to a high (zoomed in) one. More zoom levels mean many more tiles.
3. **Estimate.** Tap it to see the size before you commit, for example `640 tiles (120 already cached), about 7.6 MiB to download`. Tiles already on disk are not fetched again.
4. **Save this area.** Starts the download. The progress bar fills as tiles arrive, and the status line turns the good-state colour while it runs.

When it finishes, the status line says what happened, for example `Saved 480 new tiles; 120 already cached.`, and the coverage line updates. A very large area is refused with the tile count and the limit, so pick a smaller radius or fewer zoom levels.

## Cancelling

**Cancel** stops the download cleanly at the next tile; the status then says it stopped early and keeps whatever had already been saved. Going back to the map, leaving the Map tab or closing the download dialog stops a running download the same way, so a download never carries on in the background.

## You need your own tile server

Map data is OpenStreetMap, and the OpenStreetMap Foundation's tile policy forbids bulk downloads. So a download needs a tile server of your own, or one that allows bulk use, set in Settings > Map. With the default public server the app refuses the download and shows that reason rather than failing silently. Day-to-day map viewing on the Map tab is unaffected; only the bulk save needs your own server.

## Importing tiles you already have

The tile cache can also take in tiles you already have, from an MBTiles file or a `z/x/y.png` folder tree, landing in the same cache the Map tab reads. This is a backend capability in `ops_agent/tiles.py` (the `import_mbtiles` and `import_folder` methods); these import methods have no command-line or on-screen import control. For supported cache downloads and status commands, use `aiov2_ctl --tiles --help`.

## Credits

Map data (c) OpenStreetMap contributors, ODbL. The tile cache is based on work from Spectral by Stephen Paul, used under the MIT licence.

See also [SDR](SDR) and [GPS](GPS).

![Offline maps with the area download controls](img/demo/offline-maps-download.webp)

## Tracks on the map

On the Map tab, open **Show contacts** to see the tracks alongside the map. The list shows the contacts from the currently displayed sources. Up and down select a track, A or Enter centres it, and left and right zoom. Space or the Start/Stop button controls the selected track's receiver where available.

<!-- image: map-tracks-list.png - the map and its tracks sidebar -->

## Other controls on the Map tab

- **Aircraft**, **Ships**, **APRS** and **HFDL** choose which contacts are drawn. Drones heard through [Remote ID](Wi-Fi-and-Bluetooth#remote-id) are drawn too.
- **Listen for ships** and **Listen for APRS** start those receivers from the map. They need the SDR and their decoders, see [Decoders](Decoders).
- **Satellite** draws aerial pictures you have already put in the tile cache. It downloads none.
- **Live now** appears while the [Together](Together) tab is on, and shows roughly where people are on to.gether.earth. It uses the network and is off until you tick it.

## Flock sightings

On the Map tab, press **Flock sightings** to mark where the Flock camera watch heard a possible camera. The layer is off by default and the choice is remembered. It needs no network.

- Sightings are saved only while **Mark possible Flock cameras** is on in Settings > Wi-Fi and the GPS has a fix. Only probable and high matches are kept, as they are heard by the Bluetooth scan or the Wi-Fi survey.
- A mark is where the uConsole was when it heard the camera best. It is not the position of the camera, and a match is a hint, not proof.
- A camera heard again within 100 metres stays one mark. Heard further away, it gets another. The newest 2,000 marks are kept.
- The dates appear once you zoom in.

The sightings are in one private file on the uConsole, `~/.config/ops-agent/flock/sightings.csv`. It holds times, positions, names and radio addresses, and it is never added to debug reports. The app sends it nowhere by itself. An assistant can read it only if you allow that in [Squelch](Squelch#what-the-assistants-can-read). Press **Delete sightings** under the map to remove it, delete it in [Files](Saved-Items), or use **Settings > Debug > Delete local data**.

## Covered ground

On the Map tab, press **Covered ground** to shade where you have already been. It is off by default and the choice is remembered. It needs no network.

- It reads your saved wardrive logs, the tracks in `~/aiov2-captures/gps` and any walk you exported as GPX from Everything. Bluetooth logs, waypoints and planned routes do not count, and nor does a track point with no time.
- The map is split into small squares, about 23 metres across in Britain. A square is covered once a track passes through it. When you zoom out, thin tracks are drawn wider so you can still see them, but the figure uses the small squares.
- Two readings are joined only when they are within 60 seconds and 150 metres of each other at a believable speed. Longer gaps stay empty.
- The figure at the top left, such as `4.0% of the area in view covered (1.5 km²)`, is a share of all the ground on screen, including fields and buildings. It is not a percentage of streets, because the app has no street data.
- The map looks for new tracks every 30 seconds while it is open. A GPS track fills in as it is saved. A wardrive log appears once you save it.
- A damaged or cut-off file is used up to the damage, and the map says how many files it could not read in full.

Covered ground is bench tested. The shading is worked out in memory. It saves no new position file, and neither your tracks nor the shading are sent anywhere or added to debug reports.
