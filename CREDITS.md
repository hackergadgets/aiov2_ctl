# Credits

The original **aiov2_ctl** is by **Vileer / Hacker Gadgets**, released under the MIT
licence (see [LICENSE](LICENSE), Copyright (c) 2025 hackergadgets). Everything
added to it since is likewise MIT.

## Community contributions

**Jing Dong** (j1n6 on GitHub) contributed the tray's Services menu, which shows whether each service is missing, running or stopped
and lets you start or stop it, along with a tray that waits for the desktop at login and cleaner installs and removals.

## Spectral

Parts of this app were brought across from **Spectral** by **Stephen Paul**
(github.com/stephenbuildsstuff/spectral). Stephen released Spectral under the MIT
licence and gave his blessing to reuse it here. Thank you, Stephen.

Each file below carries portions from Spectral, used under the MIT licence, and
says so at the top. Where we could improve on the original (UK and Europe first,
receive-first framing, our panel pattern, fail-closed gating) we did, but the
design, the Spectral-style skin look, and the shape of these tools are his.

The Sensors screen in `ops_gui/sensors_view.py` builds on Stephen Paul’s rtl_433
work in Spectral through the credited `ops_agent/sensors433.py` backend.

### ops_agent
- `ops_agent/ais.py`
- `ops_agent/alert_tones.py`
- `ops_agent/aprs.py`
- `ops_agent/bleadv.py`
- `ops_agent/btnames.py`
- `ops_agent/csi.py`
- `ops_agent/data/build_macmakers.py`
- `ops_agent/decoders.py`
- `ops_agent/epirb.py`
- `ops_agent/favourites.py`
- `ops_agent/files_store.py` (file guards, notes and deletion from Spectral’s `digifiles.py`)
- `ops_agent/flock.py`
- `ops_agent/foxhunt.py`
- `ops_agent/macmakers.py`
- `ops_agent/meshcore_engine.py`
- `ops_agent/morse.py`
- `ops_agent/netprofile.py`
- `ops_agent/netscan.py`
- `ops_agent/occupancy.py` (long-term spectrum occupancy, from the general scan in Spectral by Stephen Paul)
- `ops_agent/phone_charge.py`
- `ops_agent/phone_link.py`
- `ops_agent/police.py`
- `ops_agent/psdb.py`
- `ops_agent/rds.py`
- `ops_agent/rdstx.py`
- `ops_agent/recorder.py`
- `ops_agent/remotes_rx.py`
- `ops_agent/remotes_tx.py`
- `ops_agent/rigctld.py`
- `ops_agent/same.py`
- `ops_agent/satlib.py`
- `ops_agent/satpass.py`
- `ops_agent/selfcheck.py`
- `ops_agent/sensors433.py`
- `ops_agent/signalling.py`
- `ops_agent/subghz_survey.py`
- `ops_agent/tetra.py`
- `ops_agent/tiles.py`
- `ops_agent/traffic.py`
- `ops_agent/txguard.py`
- `ops_agent/txmodes.py`
- `ops_agent/txstream.py`
- `ops_agent/vor.py`
- `ops_agent/wardrive16.py`
- `ops_agent/webaccess.py`

### ops_gui
- `ops_gui/presence_scope.py` (the scope's placement, method colours and the
  wedge-only sweep repaint, from Stephen's scope.cpp)
- `ops_gui/sense.py` (the presence scope painter)
- `ops_gui/sense_extra.py`
- `ops_gui/spectral_style.py`
- `ops_gui/tool_index.py`
- `ops_gui/tool_index_page.py`
- `ops_gui/web/phone.css` (phone status pages)

The Spectral-style skin look in Settings > General > Display (Orbiter, Cyber, Terminal) is
Stephen's design, credited in the app and in the wiki (docs/wiki/Spectral-Skin.md).

## Written fresh, not from Spectral

- `ops_agent/dmrgate.py`: the DMR (Tier II) burst receive and classifier is a
  clean-room implementation written only from the public ETSI TS 102 361-1 and
  361-2 specifications. No GPL source was read or reused. It is receive and
  classify only and never exposes encrypted voice.
- The 406 MHz distress-beacon synthesiser from Spectral was deliberately left
  out; this app does not synthesise distress beacons.

## Other third parties

- **Bluetooth names** (`ops_agent/data/radar-names.json`): from the
  bluetooth-numbers package (MIT, Copyright (c) 2022 Koen Vervloesem), which
  draws on Nordic Semiconductor's Bluetooth Numbers Database (BSD 3-clause) and
  the Bluetooth SIG assigned numbers.
- **MAC vendor names** (`ops_agent/data/macmakers.tsv.gz`): from the IEEE
  Registration Authority public registers (standards-oui.ieee.org).
- **Place names** (`ops_agent/data/places-v1.json`, and the optional list of towns): from
  [GeoNames](https://www.geonames.org/), under
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Cut down and rearranged for to.gether.earth.
- **Stars** (`ops_agent/data/sky-stars-v1.json`): from
  [HYG v4.4](https://codeberg.org/astronexus/hyg) by David Nash (astronexus), which draws on the Hipparcos, Yale
  Bright Star and Gliese catalogues, under
  [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Cut to magnitude 6.5. The file stays under
  CC BY-SA 4.0.
- **Constellation lines and names** (`ops_agent/data/sky-constellations-v1.json`): from the modern sky culture of
  [Stellarium](https://stellarium.org/), with positions from HYG v4.4, both under
  [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). The file stays under CC BY-SA 4.0.
- **World outline** (`ops_agent/data/world-110m-v1.json`): made with
  [Natural Earth](https://www.naturalearthdata.com/), which is in the public domain.
- **Map tiles**: map data (c) OpenStreetMap contributors, under the ODbL. The
  attribution is drawn wherever tiles are shown, and bulk downloads from
  tile.openstreetmap.org are refused per the OSMF tile policy.
- **Flock signatures** (`ops_agent/flock.py`): the signature lists and scoring
  method follow flock-you (github.com/colonelpanichacks/flock-you) and the
  flock-you-esp32 fork (Copyright 2024 SimeonOnSecurity, Apache-2.0). No code was
  copied; only the method and the public signature facts.

- **Rune** by Baph0Mau5 is where I first saw the idea of showing covered streets.
  Covered ground on the Map tab (`ops_gui/coverage.py`) is written fresh, with no
  code from it.
- **4G modem** (`aio_controller/modem.py`): the order of the steps follows the ClockworkPi
  [uConsole wiki](https://github.com/clockworkpi/uConsole/wiki/How-to-use-the-4G-extension). Asking for IPv4 and
  IPv6 together, so IPv6-only networks work, and the route metric that keeps Wi-Fi first follow
  [uconsole-cloud](https://github.com/mikevitelli/uconsole-cloud) by mikevitelli (MIT). It is written fresh, with
  no code from either.
- **ASCII Reef** by a0s (github.com/a0s/ascii-reef), a macOS screen saver, which I
  found through Stephen Paul's GitHub. The ASCII reef screensaver (`ops_gui/reef.py`) is a
  fresh version in Python that follows its look and behaviour. The outline of the
  fish, the places of its bars, fins and eye, and its shading characters are
  adapted from the original, under this licence:

```
MIT License

Copyright (c) 2026 a0s

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

Full per-file data notices are in
[ops_agent/data/THIRD_PARTY.md](ops_agent/data/THIRD_PARTY.md).
