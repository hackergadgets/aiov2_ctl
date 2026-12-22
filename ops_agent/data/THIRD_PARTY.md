# Third-party data in ops_agent/data

Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence. `radar-names.json`, `macmakers.tsv.gz` and `build_macmakers.py` come from Spectral; the notices below are carried over from Spectral's THIRD_PARTY.md.

**`radar-names.json`**: Bluetooth company and service names, taken from the Python package
[bluetooth-numbers](https://pypi.org/project/bluetooth-numbers/) 1.1.2, under the MIT licence:

```
The MIT License (MIT)

Copyright (c) 2022 Koen Vervloesem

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

That package draws on Nordic Semiconductor's
[Bluetooth Numbers Database](https://github.com/NordicSemiconductor/bluetooth-numbers-database)
(Copyright (c) 2019 - 2020, Nordic Semiconductor ASA, under the BSD 3-clause licence in that repository) and on the
Bluetooth SIG's [assigned numbers](https://www.bluetooth.com/specifications/assigned-numbers/).

**`macmakers.tsv.gz`**: organisation names for MAC address blocks (MA-L, MA-M, MA-S and IAB), from the IEEE
Registration Authority's public registers at https://standards-oui.ieee.org/. Only the prefix and the organisation
name are kept. `build_macmakers.py` rebuilds it from fresh downloads.

The bundled macmakers.tsv.gz was built from the IEEE registers dated 2026-11-18.

## From to.gether.earth

The four files below were built for to.gether.earth by Shane Rounce from the sources named, and are copied here
unchanged. They are data under their own licences, not under this program's MIT licence.

**`places-v1.json`**: cities of 100,000 people and more. Place data from [GeoNames](https://www.geonames.org/), under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Changed: cut to seven fields and rounded to 0.01 degrees.
The optional list of towns (`settlements-v1.json`, not shipped) is from the same source under the same licence.

**`sky-stars-v1.json`**: [HYG v4.4](https://codeberg.org/astronexus/hyg) (Hipparcos, Yale Bright Star and Gliese
catalogues), by David Nash (astronexus), under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
Changed: cut to magnitude 6.5 and packed. Share-alike: this file is CC BY-SA 4.0, and so is any changed copy of it.

**`sky-constellations-v1.json`**: constellation lines and names from the modern sky culture of
[Stellarium](https://stellarium.org/), CC BY-SA 4.0, with positions from HYG v4.4, CC BY-SA 4.0. Changed: the lines
are given as positions. Share-alike: this file is [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/),
and so is any changed copy of it.

**`world-110m-v1.json`**: coastlines and lakes made with [Natural Earth](https://www.naturalearthdata.com/), 1:110m,
in the public domain. Changed: rounded to 0.1 degrees and packed.
