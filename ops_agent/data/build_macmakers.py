# SPDX-License-Identifier: MIT
# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
# Data source: the IEEE Registration Authority public registers, standards-oui.ieee.org.
"""Build the maker list (macmakers.tsv.gz) from the IEEE Registration Authority's public registers.

  python3 build_macmakers.py RAWDIR OUT.tsv.gz [YYYY-MM-DD]
RAWDIR holds oui.csv (MA-L, 24-bit blocks), mam.csv (MA-M, 28-bit), oui36.csv (MA-S, 36-bit) and iab.csv (IAB, the old
36-bit blocks), as downloaded from https://standards-oui.ieee.org/ (oui/oui.csv, oui28/mam.csv, oui36/oui36.csv,
iab/iab.csv). Output: gzip text, '#' header lines (source, date, counts), then 'PREFIX<TAB>ORGANIZATION' sorted by prefix;
the prefix length says the block size (6, 7 or 9 hex digits). Only the organization name is kept (no addresses).
The same registers and explicit date give the same bytes (gzip mtime 0)."""
import csv
import datetime
import gzip
import io
import os
import re
import sys
import time
import tempfile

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
                if len(r) < 3:
                    continue
                prefix = r[1].strip().upper()
                if len(prefix) != n or not re.fullmatch(r'[0-9A-F]+', prefix):
                    continue
                name = clean(r[2])
                if not name or prefix in rows:
                    continue                       # the first registration of a prefix wins (3 MA-L repeats)
                rows[prefix] = name
                c += 1
        if not c:
            raise ValueError(f"No valid registrations in {f}")
        counts[reg] = c
    day = datetime.date.fromisoformat(day).isoformat() if day else time.strftime('%Y-%m-%d', time.gmtime())
    head = ['# Spectral maker list: the IEEE Registration Authority public registers (standards-oui.ieee.org), %s' % day,
            '# ' + ', '.join('%s %d' % (k, v) for k, v in counts.items()) + '; prefix<TAB>organization (6 hex = 24-bit block, '
            '7 = 28-bit, 9 = 36-bit)']
    text = '\n'.join(head + ['%s\t%s' % (p, rows[p]) for p in sorted(rows)]) + '\n'
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode='wb', compresslevel=9, mtime=0) as g:
        g.write(text.encode('utf-8'))
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(out)))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(buf.getvalue())
            fh.flush()
            os.fchmod(fh.fileno(), 0o644)
            os.fsync(fh.fileno())
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    print(out, len(buf.getvalue()), 'bytes gz,', len(text), 'bytes text,', counts, 'total', len(rows))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
