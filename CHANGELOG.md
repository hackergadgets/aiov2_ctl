# Changelog

## Unreleased on fork beta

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
- The DMR burst classifier is a clean-room build from the public ETSI specs,
  receive and classify only, and never exposes encrypted voice.

- Restore the previous Wiki article's scroll position and clear its search highlight when Find is cleared.
- Reduce background polling for the taskbar, mini-player and keyboard focus ring.
- Keep Mandelbrot dismissible if its fallback renderer cannot start.
- Write Bluetooth memory, Survey recovery checkpoints, field exports and mesh telemetry exports durably.
