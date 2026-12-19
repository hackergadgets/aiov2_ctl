# Changelog

## Unreleased on fork beta

- I've connected the 406 MHz recording reader from Stephen Paul's Spectral
  to the watch list. I've labelled recorded signals separately from live
  emergencies and filtered tests, cancellations and failed checks (#502).

- I've added HFDL frequency presets, flight messages and the time of the
  last position fix to the decoder card (#460).

- I've added a Sensors screen to Decoders with the latest rtl_433 readings,
  recent history and charts. Press R to rename a device or P to pin it.
  Thanks to Stephen Paul for the Sensors work in Spectral (MIT).
- I've added station playback to the DAB card. With welle-cli and mpg123,
  ffplay or mpv installed, I can see the station text and slideshow when
  broadcast. With welle-cli alone, playback uses the direct audio output.
- I've added 518 and 490 kHz channel selection to the NAVTEX card, with the
  upconverter setting and full messages grouped by station and subject (#458).

- I've added `--version` to show the controller's development version and SHA-256
  fingerprint. Stable and beta updates and channel switches now prefer the latest
  matching release tag and follow the branch tip until one exists.

- The Radio tab is restyled as a classic receiver (a tuning dial and needle, a
  big frequency readout, a stereo light and RDS name, presets and seek), so it is
  clearly its own thing next to the SDR tab.
- A new Depth controls toggle in Settings > Display gives whichever theme you
  are on raised keys that press in, drawn in that theme's own colours: the Pixel
  theme gets stepped pixel keys, Orbiter and Cyber smooth vector and soft keys,
  and Terminal a wired outline. It layers on top of the theme rather than being
  a theme of its own, and is off by default.
- Optional thocky click sounds for buttons and toggles, with an on/off switch in
  Settings; off by default.
- The Home battery gauge is about a third wider with more cells, and the bottom
  bar reads TERMINAL in full; with Depth controls on, that bar uses depth keys.
- Context-sensitive footer hints that reflect the focused control, and a global
  radio readout in the header that shows the live operation across tabs.
- Live feature tiles on Home that summarise what is running and jump to that tab.
- Collapsible, logical sidebars on the Map, Mesh and tool-index pages, plus a
  satellite/standard view toggle on the Map and skin-matched styling.
- Switching skin is now graceful: it shows a brief "Switching skin" overlay,
  recolours the page you are on first and the rest as you reach them, and no
  longer locks up the window while it works.

Meshing and tidy-up so the new work sits with the rest of the app, not beside it:

- One sensing system: CSI, presence and motion now live in the Wi-Fi > Sense
  page with the existing Wi-Fi motion, not as separate pieces.
- One saved-items store: SDR stations, the Radio presets and the Favourites tab
  all share a single store (old files migrate in), with places for GPS and Map.
- One wardrive logger behind the Wi-Fi survey; one shared capture catalogue for
  Files and Media; the Bluetooth names and advert decode now run in the main
  Bluetooth scan; the Map and Offline maps share one download control.
- The Decoders tab is now operational: start and stop each receiver and watch the
  decoded lines, with SAME added and a receive-only sub-GHz and remotes section.
- The passive traffic monitor has a home on the Network tab, iPhone charging and
  the tether keeper on the Power tab, and the MQTT bridge shows its status there.
- The Tool index now points to where each tool really lives, and the Transmit,
  Tool index and Decoders cards share one skin-aware card so both skins match.
- The CLI commands share one help and error style, with --help on every one.

New:

- A Credits panel beside Help: press Play for rolling, film-style credits in the
  pixel font with a little tune, crediting everyone whose installed modules are
  present (me, Stephen Paul for the Spectral parts, Vileer from Hacker Gadgets for
  the hardware, Hacker Gadgets and the past GitHub contributors).
- I've added an optional uConsole D-pad and face button mapping for Steam Link
  and Proton games launched from Apps. Switch it on in Settings > Platform.
- A Steam Link hint: when streaming is running and the stronger USB-rail Wi-Fi is
  off, the app offers to power it for a smoother picture. Off by default; it only
  offers, never switches a rail itself.

Command line access to the new tools, for headless and over-SSH use, every one
reusing the same tested backend as the app:

- `--decode <kind> [--seconds N] [--json]` for sensors, AIS, APRS, ADS-B, RDS,
  VOR, fox hunt, NAVTEX, HFDL, DAB, TETRA, SAME, EPIRB, Morse, P25, DMR and the
  sub-GHz survey. Receive and classify only. (tetra, dmr and fox hunt need a
  capture step and report that plainly for now.)
- `--record`, `--calibrate` and `--fm` for the SDR.
- `--satpasses`, `--tiles` and `--gps-time` for location and time.
- `--webaccess`, `--mqtt` and `--meshcore` for connectivity.
- `--transmit <mode>` through the one audited txguard gate, dry run by default; a
  real send needs an explicit flag, a callsign on amateur bands, and passes the
  radio lock and the time, byte, sample-rate and band-edge caps.
- `--csi`, `--wardrive`, `--traffic`, `--ble-adv`, `--remote-id` and `--flock`
  for the sensing tools. Authorised use only.

Notifications are now contextual:

- The "Turn on safe shutdown?" prompt only appears at or below 25% battery while
  discharging, and withdraws itself once the pack recovers above 25% or safe
  shutdown is switched on. Tap the battery block on the Home screen to toggle
  safe shutdown in the usual switch style; the Home toggle, the Settings toggle
  and the guard now share one state.
- Repeating notices are deduped per thing they are about (a Flock camera, a
  Bluetooth tracker, a Wi-Fi or mesh event), and state warnings (the field log,
  a varying Wi-Fi signal, GPS fix changes) are raised once per change rather than
  every tick.

A large wave of radio and sensing tools, brought up to parity with (and in places
past) Spectral by Stephen Paul, reused with his blessing under the MIT licence.
See [CREDITS.md](CREDITS.md) for the full attribution.

New tabs, all opt-in from Settings and off by default so nothing changes until
you switch them on:

- Radio: a retro FM tuner over the shared receiver, with tuning, seek, presets,
  the stereo light and the RDS station name.
- Decoders: a card per decoder (433 and 868 MHz sensors, AIS ships, APRS, ADS-B
  aircraft, weather satellites, ACARS, VDL Mode 2, radiosondes, pagers, HFDL,
  NAVTEX, DAB radio, EPIRB beacons, TETRA, P25 and DMR), each showing whether its
  tool is installed.
- Transmit: a single gated, audited transmit path (radio lock, time and byte
  caps, an audit log, refuse before the radio, dry run, a callsign gate on ham
  bands, UK and Europe defaults). Off by default; receive is unaffected.
- Satellites: upcoming passes with tune to pass through the shared receiver.
- Favourites and Files: saved frequencies, channels and places, and saved
  captures and notes.
- Offline maps: download map tiles for offline use into the cache the Map tab
  reads, with coverage, size and a cancellable download.
- Web access: reach the uConsole from a phone browser on the local network. The
  tab shows the URL to type in and a single six-digit pairing code, and a paired
  phone then enters the kit password before it sees any status. Fails closed and
  never listens unless enabled.
- Tool index: a searchable index of every tool and tab with its purpose.

In existing tabs: I/Q and audio recording with a recordings list; RDS, VOR and
fox hunt readouts on the SDR tab; a one-shot ppm calibration; a MeshCore engine
choice in the LoRa tab (sending stays gated and off); a GPS time readout and
apply on the GPS tab; MQTT broker fields; and optional alert tones on watch-list
and Flock hits.

- Spectral mode: a skin choice in Settings > Display (Pixel plus the
  Spectral-style Orbiter, Cyber and Terminal looks), switching live with the tabs
  kept at the top. The look is Stephen's design, credited in the app.
- The field and debug log now defaults on for the beta channel and off for
  stable, until you choose; your own toggle always wins.
- I now use the existing receiver backends from `--decode` over SSH, including
  Stephen Paul’s Spectral work (MIT). DMR reports public sync patterns only.
- The DMR burst classifier is a clean-room build from the public ETSI specs,
  receive and classify only, and never exposes encrypted voice.

- Restore the previous Wiki article's scroll position and clear its search highlight when Find is cleared.
- Reduce background polling for the taskbar, mini-player and keyboard focus ring.
- Keep Mandelbrot dismissible if its fallback renderer cannot start.
- Write Bluetooth memory, Survey recovery checkpoints, field exports and mesh telemetry exports durably.
