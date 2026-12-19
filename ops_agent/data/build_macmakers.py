# SPDX-License-Identifier: MIT
# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
# Data source: the IEEE Registration Authority public registers, standards-oui.ieee.org.
"""Build the maker list (macmakers.tsv.gz) from the IEEE Registration Authority's public registers.

  python3 build-macmakers.py RAWDIR OUT.tsv.gz
RAWDIR holds oui.csv (MA-L, 24-bit blocks), mam.csv (MA-M, 28-bit), oui36.csv (MA-S, 36-bit) and iab.csv (IAB, the old
36-bit blocks), as downloaded from https://standards-oui.ieee.org/ (oui/oui.csv, oui28/mam.csv, oui36/oui36.csv,
iab/iab.csv). Output: gzip text, '#' header lines (source, date, counts), then 'PREFIX<TAB>ORGANIZATION' sorted by prefix;
the prefix length says the block size (6, 7 or 9 hex digits). Only the organization name is kept (no addresses).
Deterministic: the same registers give the same bytes (gzip mtime 0)."""
import csv
import gzip
import io
import os
import re
import sys
import time

FILES = (('oui.csv', 6, 'MA-L'), ('mam.csv', 7, 'MA-M'), ('oui36.csv', 9, 'MA-S'), ('iab.csv', 9, 'IAB'))


def clean(name):
    name = re.sub(r'[\x00-\x1f\x7f]+', ' ', name)
    return re.sub(r'\s+', ' ', name).strip()[:80]


def main(raw, out, day=None):
    rows, counts = {}, {}
    for f, n, reg in FILES:
        c = 0
        with open(os.path.join(raw, f), encoding='utf-8', errors='replace', newline='') as fh:
            for r in csv.reader(fh):
                if len(r) < 3 or len(r[1]) != n or not re.fullmatch(r'[0-9A-F]+', r[1]):
                    continue
                name = clean(r[2])
                if not name or r[1] in rows:
                    continue                       # the first registration of a prefix wins (3 MA-L repeats)
                rows[r[1]] = name
                c += 1
        counts[reg] = c
    day = day or time.strftime('%Y-%m-%d', time.gmtime())
    head = ['# Spectral maker list: the IEEE Registration Authority public registers (standards-oui.ieee.org), %s' % day,
            '# ' + ', '.join('%s %d' % (k, v) for k, v in counts.items()) + '; prefix<TAB>organization (6 hex = 24-bit block, '
            '7 = 28-bit, 9 = 36-bit)']
    text = '\n'.join(head + ['%s\t%s' % (p, rows[p]) for p in sorted(rows)]) + '\n'
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode='wb', compresslevel=9, mtime=0) as g:
        g.write(text.encode('utf-8'))
    with open(out, 'wb') as fh:
        fh.write(buf.getvalue())
    print(out, len(buf.getvalue()), 'bytes gz,', len(text), 'bytes text,', counts, 'total', len(rows))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
