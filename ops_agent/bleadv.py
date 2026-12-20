# SPDX-License-Identifier: MIT
# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""
Bluetooth LE advertising data, in words. Receive and analysis only.

Turns the raw advertising bytes a scan already heard (AD structures, as sent)
into labelled rows, and gives a short hint for a list row such as
"AirPods Pro 2", "Windows laptop" or "SEPARATED". Only the public,
unencrypted parts of each format are read; encrypted payloads (Apple's
Nearby Info and Find My key material, Eddystone EID, Fast Pair account data)
are named and never decoded.

Ported from Spectral's share/radardetail.py (fields, apple, apple_line,
microsoft, eddystone, service_data, uuid128, ad_lines, hint). Changes here:
pure functions with no per-device cache in the dict, every slice bounds
checked, hint() takes the payload list directly, the names tables are
optional and injectable, and Find My is reported with its owner only from
the short form (as Spectral's 2 Dec 2026 measurement found).

Company and service names come from btnames, the one Bluetooth SIG name
source (bluetooth-numbers 1.1.2, MIT, Copyright (c) 2022 Koen Vervloesem,
drawing on the Nordic Semiconductor Bluetooth Numbers Database and the
Bluetooth SIG assigned numbers). Without the table the module still works
and shows numbers. This module no longer keeps its own tables, loader or
legal-suffix list: company(), short_company() and service() delegate to
btnames so there is a single naming implementation.

  fields(b)            -> [(type, bytes)]
  ad_lines(fs)         -> [[label, value], ...]
  hint(payloads)       -> short str ('' when nothing useful)
  describe_hex(h)      -> ad_lines for one hex payload ([] when unreadable)
  device_advert(dev)   -> advert hex rebuilt from a --bt-scan device dict
  device_hint(dev)     -> hint() for that device ('' when nothing useful)
  device_lines(dev)    -> ad_lines for that device ([] when nothing to show)
"""
from . import btnames

_names = None

MEMBER = {0xFEED: 'Tile', 0xFEEC: 'Tile', 0xFD5A: 'Samsung SmartTag', 0xFE95: 'Xiaomi MiBeacon',
          0xFCD2: 'BTHome', 0xFCB2: 'Tracker'}      # 0xFCB2: the Apple/Google open tracker spec
AD = {0x01: 'Flags', 0x02: 'Services (16-bit, more)', 0x03: 'Services (16-bit)', 0x04: 'Services (32-bit, more)',
      0x05: 'Services (32-bit)', 0x06: 'Services (128-bit, more)', 0x07: 'Services (128-bit)', 0x08: 'Short name',
      0x09: 'Name', 0x0A: 'Transmit power', 0x0D: 'Class of device', 0x12: 'Connection interval', 0x14: 'Asks for services',
      0x15: 'Asks for services (128-bit)', 0x16: 'Service data', 0x17: 'Public target address', 0x18: 'Random target address',
      0x19: 'Appearance', 0x1A: 'Advertising interval', 0x1B: 'Device address', 0x1C: 'Role', 0x20: 'Service data (32-bit)',
      0x21: 'Service data (128-bit)', 0x24: 'Web address', 0x29: 'Set identifier', 0x2A: 'Mesh message', 0x2B: 'Mesh beacon',
      0x30: 'Broadcast name', 0xFF: 'Maker data'}
FLAGS = ['limited discoverable', 'discoverable', 'Bluetooth LE only', 'LE and classic (controller)', 'LE and classic (host)']
APPEAR = ['unknown', 'phone', 'computer', 'watch', 'clock', 'display', 'remote control', 'eyeglasses', 'tag', 'keyring',
          'media player', 'barcode scanner', 'thermometer', 'heart rate sensor', 'blood pressure monitor',
          'keyboard, mouse or game input', 'glucose meter', 'running or walking sensor', 'cycling sensor']
APPEAR_HID = {0x3C1: 'keyboard', 0x3C2: 'mouse', 0x3C3: 'joystick', 0x3C4: 'gamepad', 0x3C5: 'drawing tablet',
              0x3C6: 'card reader', 0x3C7: 'digital pen', 0x3C8: 'barcode scanner'}
APPLE = {0x02: 'iBeacon', 0x03: 'AirPrint', 0x05: 'AirDrop', 0x06: 'HomeKit', 0x07: 'AirPods/Beats (pairing)', 0x08: 'Hey Siri',
         0x09: 'AirPlay (screen or speaker)', 0x0A: 'AirPlay (sender)', 0x0B: 'Watch (Magic Switch)', 0x0C: 'Handoff',
         0x0D: 'Hotspot (looking)', 0x0E: 'Hotspot (offering)', 0x0F: 'Nearby Action', 0x10: 'Nearby Info', 0x12: 'Find My'}
# AirPods and Beats product IDs in Apple's pairing message (type 0x07), little-endian after the prefix byte.
APPLE_MODEL = {0x2002: 'AirPods (1st gen)', 0x200F: 'AirPods (2nd gen)', 0x200E: 'AirPods Pro', 0x2014: 'AirPods Pro 2',
               0x2024: 'AirPods Pro 2 USB-C', 0x200A: 'AirPods Max', 0x2003: 'Powerbeats3', 0x2005: 'BeatsX',
               0x2006: 'Beats Solo3', 0x2009: 'Beats Studio3', 0x200B: 'Powerbeats Pro', 0x200C: 'Beats Solo Pro',
               0x200D: 'Powerbeats (2020)', 0x2010: 'Beats Flex', 0x2011: 'Beats Studio Buds', 0x2012: 'Beats Fit Pro'}
# Microsoft Connected Devices beacon (maker 0x0006, scenario 1): device type in the low 5 bits ([MS-CDP] 2.2.2.2.3).
MS_DEVICE = {1: 'Xbox One', 6: 'iPhone', 7: 'iPad', 8: 'Android device', 9: 'Windows desktop', 11: 'Windows phone',
             12: 'Linux device', 13: 'Windows IoT', 14: 'Surface Hub', 15: 'Windows laptop', 16: 'Windows tablet'}
APPLE_HINT = {0x07: 'AirPods/Beats', 0x10: 'iPhone/iPad/Mac', 0x09: 'AirPlay', 0x0A: 'AirPlay', 0x0C: 'Handoff',
              0x0E: 'Hotspot', 0x05: 'AirDrop', 0x0F: 'Nearby Action', 0x02: 'iBeacon', 0x06: 'HomeKit'}
BATTERY = ['full', 'medium', 'low', 'very low']
URL_SCHEME = ['http://www.', 'https://www.', 'http://', 'https://']
URL_CODES = ['.com/', '.org/', '.edu/', '.net/', '.info/', '.biz/', '.gov/', '.com', '.org', '.edu', '.net', '.info',
             '.biz', '.gov']


def set_names(d):
    """Use this names table ({'co': {...}, 'svc': {...}, 'svc128': {...}}); None falls back to btnames."""
    global _names
    _names = d


def names():
    """The name table in use: the one set with set_names, or btnames' bundled Bluetooth SIG tables."""
    return btnames.load() if _names is None else _names


def company(cid):
    return btnames.company(cid, tables=names())


def short_company(cid):
    return btnames.short_company(cid, tables=names())


def service(u):
    if u in MEMBER:
        return MEMBER[u]
    return btnames.service(u, tables=names())


def fields(b):
    """The advertising data's AD structures: [(type, bytes)]. Stops at padding or a truncated field."""
    res, i = [], 0
    while i < len(b):
        ln = b[i]
        if ln == 0 or i + 1 + ln > len(b):
            break
        res.append((b[i + 1], bytes(b[i + 2:i + 1 + ln])))
        i += 1 + ln
    return res


def hexs(b):
    return ' '.join('%02X' % x for x in b)


def s8(x):
    return x - 256 if x > 127 else x


def uuid128(b):
    h = bytes(b)[::-1].hex().upper()
    return '%s-%s-%s-%s-%s' % (h[:8], h[8:12], h[12:16], h[16:20], h[20:])


def ago(sec):
    sec = int(sec)
    if sec < 90:
        return '%d s' % sec
    if sec < 5400:
        return '%d min' % (sec // 60)
    return '%d h %d min' % (sec // 3600, sec % 3600 // 60)


def apple(v):
    """Apple's type-length-value messages inside its maker data: [(type, value)]."""
    res, i = [], 0
    while i + 1 < len(v):
        t, ln = v[i], v[i + 1]
        if i + 2 + ln > len(v):
            break
        res.append((t, bytes(v[i + 2:i + 2 + ln])))
        i += 2 + ln
    return res


def apple_line(t, v):
    name = APPLE.get(t, 'message 0x%02X' % t)
    if t == 0x12:
        # Battery is only in the separated (long) form; the short near-owner form carries none.
        if len(v) >= 20:
            return ('Find My: SEPARATED from its owner, the state a planted tracker is in; battery %s '
                    '(as the beacon says)' % BATTERY[v[0] >> 6 & 3])
        if v:
            return 'Find My: with its owner (the short form, which carries no battery level)'
        return 'Find My'
    if t == 0x02 and len(v) >= 21:
        return 'iBeacon: %s, major %d, minor %d, power at 1 m %d dBm' % (
            uuid128(v[:16][::-1]), int.from_bytes(v[16:18], 'big'), int.from_bytes(v[18:20], 'big'), s8(v[20]))
    if t == 0x07 and len(v) >= 3:
        pid = int.from_bytes(v[1:3], 'little')
        if pid in APPLE_MODEL:
            return '%s: %s (model 0x%04X)' % (name, APPLE_MODEL[pid], pid)
        return '%s, model 0x%04X (not in the list)' % (name, pid)
    return name


def microsoft(v):
    """Microsoft's beacons (maker data after ID 0x0006): (short word, line), or None."""
    if len(v) >= 2 and v[0] == 1:
        t = v[1] & 0x1F
        name = MS_DEVICE.get(t)
        return (name or 'Microsoft beacon',
                'Connected Devices beacon: %s (device type %d)' % (name or 'a device type not in the list', t))
    if v and v[0] == 3:
        return 'Swift Pair', 'Swift Pair: an accessory ready to pair with Windows'
    return None


def eddystone(d):
    if not d:
        return 'Eddystone (empty)'
    t = d[0]
    if t == 0x00 and len(d) >= 18:
        return 'Eddystone UID: namespace %s, instance %s, power at 0 m %d dBm' % (
            d[2:12].hex().upper(), d[12:18].hex().upper(), s8(d[1]))
    if t == 0x10 and len(d) >= 3:
        url = URL_SCHEME[d[2]] if d[2] < 4 else '?'
        for c in d[3:]:
            url += URL_CODES[c] if c < len(URL_CODES) else (chr(c) if 32 < c < 127 else '?')
        return 'Eddystone URL: %s (power at 0 m %d dBm)' % (url, s8(d[1]))
    if t == 0x20 and len(d) >= 14 and d[1] == 0:
        mv, temp = int.from_bytes(d[2:4], 'big'), int.from_bytes(d[4:6], 'big', signed=True) / 256
        cnt, up = int.from_bytes(d[6:10], 'big'), int.from_bytes(d[10:14], 'big') / 10
        return 'Eddystone telemetry: battery %s, %s, %d beacons sent, on for %s' % (
            '%.2f V' % (mv / 1000) if mv else 'not given',
            '%.1f °C' % temp if temp != -128 else 'no temperature', cnt, ago(up))
    if t == 0x20:
        if len(d) >= 2 and d[1] == 1:
            return 'Eddystone telemetry (encrypted, not read)'
        return 'Eddystone telemetry (incomplete or unknown version)'
    if t == 0x30:
        return 'Eddystone EID (rotating id, not read)'
    if t in (0x40, 0x41):
        return 'Google Find My Device network tracker beacon%s' % (' (tracking protection mode)' if t == 0x41 else '')
    return 'Eddystone frame 0x%02X' % t


def service_data(u, d):
    if u == 0xFEAA:
        return eddystone(d)
    if u == 0xFD6F:
        return 'Exposure Notification (contact-tracing beacon)'
    if u == 0xFE2C:
        if len(d) == 3:
            return 'Google Fast Pair: model 0x%s (ready to pair)' % d.hex().upper()
        return 'Google Fast Pair: paired before (not ready to pair)'
    if u == 0xFE95 and len(d) >= 4:
        return 'Xiaomi MiBeacon: product 0x%04X' % int.from_bytes(d[2:4], 'little')
    if u in (0xFEED, 0xFEEC):
        return 'Tile tracker'
    if u == 0xFD5A:
        return 'Samsung SmartTag (Galaxy Find network)'
    if u == 0xFCB2 and len(d) >= 2:
        # draft-ledvina-apple-google-unwanted-trackers: network id, then a byte whose low bit is 1 near its owner.
        return ('Tracker (the Apple/Google open spec), network 0x%02X: %s' %
                (d[0], 'with its owner' if d[1] & 1 else 'SEPARATED from its owner'))
    if u == 0xFCD2:
        return 'BTHome sensor data'
    if u == 0x1851:
        streams = basic_audio(d)
        return ('Basic audio: ' + ', '.join(map(stream_text, streams)) if streams
                else 'Basic audio announcement (invalid or incomplete)')
    if u == 0x1852:
        if len(d) >= 3:
            return 'Auracast broadcast: Broadcast ID %06X' % int.from_bytes(d[:3], 'little')
        return 'Auracast broadcast (Broadcast ID cut short)'
    if u == 0x1856:
        p = _pbp(d)
        if p is None:
            return 'Auracast public broadcast (cut short)'
        bits = ['encrypted' if p['encrypted'] else 'not encrypted'] + ([p['quality']] if p['quality'] else [])
        bits += ['programme "%s"' % p['program']] if p['program'] else []
        bits += ['language %s' % p['language']] if p['language'] else []
        return 'Auracast public broadcast: ' + ', '.join(bits)
    return '%s: %s' % (service(u), hexs(d))


def _public_text(data):
    return ''.join(c for c in data.decode('utf-8', 'replace') if c.isprintable()).strip()


def _ltvs(b):
    """Length-type-value metadata (as in LE Audio): [(type, bytes)]. Stops at a truncated entry."""
    res, i = [], 0
    while i < len(b):
        ln = b[i]
        if ln == 0 or i + 1 + ln > len(b):
            break
        res.append((b[i + 1], bytes(b[i + 2:i + 1 + ln])))
        i += 1 + ln
    return res


def _pbp(d):
    """The Public Broadcast Announcement (0x1856): features byte, metadata length, metadata LTVs. None when empty."""
    if not d:
        return None
    f = d[0]
    quality = ' and '.join(q for bit, q in ((2, 'standard quality'), (4, 'high quality')) if f & bit)
    program = language = ''
    if len(d) >= 2:
        for t, v in _ltvs(d[2:2 + d[1]]):
            if t == 0x03:
                program = _public_text(v)
            elif t == 0x04 and len(v) == 3 and v.isalpha():
                language = v.decode('ascii')
    return {'encrypted': bool(f & 1), 'quality': quality, 'program': program, 'language': language}


# Bluetooth SIG Basic Audio Profile 1.0.3, Basic Audio Announcement (BASE).
# Only LC3 has its configuration interpreted here. Other codecs have their own formats.
_LC3_RATES = {1: 8000, 3: 16000, 5: 24000, 6: 32000, 7: 44100, 8: 48000}
_LOCATIONS = ("front left", "front right", "front centre", "LFE 1", "back left", "back right",
              "front left of centre", "front right of centre", "back centre", "LFE 2",
              "side left", "side right", "top front left", "top front right", "top front centre",
              "top centre", "top back left", "top back right", "top side left", "top side right",
              "top back centre", "bottom front centre", "bottom front left", "bottom front right",
              "front left wide", "front right wide", "left surround", "right surround")


def _complete_ltv(data):
    entries = _ltvs(data)
    if sum(len(value) + 2 for _, value in entries) != len(data):
        raise ValueError("incomplete LTV")
    return entries


def _lc3_config(data):
    config = {}
    sizes = {1: 1, 2: 1, 3: 4, 4: 2, 5: 1}
    for kind, value in _complete_ltv(data):
        if kind in sizes:
            if kind in config or len(value) != sizes[kind]:
                raise ValueError("invalid LC3 parameter")
            config[kind] = int.from_bytes(value, "little")
    return config


def basic_audio(data):
    """Read public 0x1851 service data without its UUID. Discard an incomplete BASE as a unit."""
    if not isinstance(data, (bytes, bytearray)) or len(data) > 252:
        return []
    offset = 0

    def take(size):
        nonlocal offset
        if offset + size > len(data):
            raise ValueError("short BASE")
        offset += size
        return data[offset - size:offset]

    def byte():
        return take(1)[0]

    streams = []
    seen = set()
    try:
        take(3)  # presentation delay
        groups = byte()
        if not 1 <= groups <= 31:
            return []
        for group in range(1, groups + 1):
            count = byte()
            if not 1 <= count <= 31 - len(seen):
                return []
            codec = take(5)
            if codec[0] != 0xff and any(codec[1:]):
                return []
            shared = take(byte())
            lc3 = codec[0] == 6
            common = _lc3_config(shared) if lc3 else {}
            _complete_ltv(take(byte()))  # metadata, separate from audio configuration
            for _ in range(count):
                index = byte()
                if not 1 <= index <= 31 or index in seen:
                    return []
                seen.add(index)
                specific = take(byte())
                stream = {"group": group, "bis": index, "codec": "LC3" if lc3 else "ID " + codec.hex()}
                if lc3:
                    # BAP rule 4: a BIS overrides matching subgroup parameters.
                    config = {**common, **_lc3_config(specific)}
                    rate = _LC3_RATES.get(config.get(1))
                    if rate:
                        stream["rate_hz"] = rate
                    mask = config.get(3, 0)
                    if mask and not mask >> len(_LOCATIONS):
                        stream["channels"] = [label for i, label in enumerate(_LOCATIONS) if mask & (1 << i)]
                streams.append(stream)
    except ValueError:
        return []
    return streams if offset == len(data) else []


def stream_text(stream):
    parts = ["BIS %d" % stream["bis"], stream["codec"]]
    if "rate_hz" in stream:
        parts.append("%g kHz" % (stream["rate_hz"] / 1000))
    if "channels" in stream:
        parts.append(" + ".join(stream["channels"]))
    return " ".join(parts)


def auracast(src):
    """An Auracast (LE Audio broadcast) source read from one advert, or None when it is not one.
    `src` is a --bt-scan device dict or a list of (type, bytes) AD fields. Use BASE only if supplied
    in this report. Never associate a separate periodic report with an ID by address alone."""
    if isinstance(src, dict):
        # An address can advertise more than one programme. Never combine the metadata
        # from an earlier ID or a scan response with a later announcement.
        history = src.get('advertisements')
        if history:
            for packet in _reports(src):
                fs = fields(_from_hex(packet) or b'')
                if any(t == 0x16 and v[:2] in (b'\x52\x18', b'\x51\x18') for t, v in fs):
                    return auracast(fs)
            return None
        raw = src.get('adv')
        if isinstance(raw, str) and raw and isinstance(src.get('adv_len'), int):
            data = _from_hex(raw) or b''
            split = src['adv_len']
            if 0 <= split <= len(data):
                return auracast(fields(data[:split])) or auracast(fields(data[split:]))
        fs = fields(_from_hex(device_advert(src)) or b'')
        if src.get('broadcast_name'):
            fs.append((0x30, str(src['broadcast_name']).encode('utf-8', 'replace')))
    else:
        fs = list(src or [])
    bid = pbp = None
    bases = []
    name = ''
    for t, v in fs:
        if t == 0x16 and len(v) >= 2:
            u = int.from_bytes(v[:2], 'little')
            if u == 0x1851:
                bases.append(v[2:])
            elif u == 0x1852 and len(v) >= 5:
                bid = int.from_bytes(v[2:5], 'little')
            elif u == 0x1856:
                pbp = _pbp(v[2:]) or pbp
        elif t == 0x30 and v:
            name = _public_text(v)
        elif t in (0x08, 0x09) and v and not name:
            name = _public_text(v)
    streams = basic_audio(bases[0]) if len(bases) == 1 else []
    if bid is None and not streams:
        return None
    pbp = pbp or {}
    result = {'broadcast_id': '%06X' % bid if bid is not None else None,
              'name': name, 'encrypted': pbp.get('encrypted'), 'quality': pbp.get('quality', ''),
              'program': pbp.get('program', ''), 'language': pbp.get('language', '')}
    if streams:
        result['streams'] = streams
    return result


def _appearance(a, unknown):
    return APPEAR_HID.get(a) or (APPEAR[a >> 6] if a >> 6 < len(APPEAR) else unknown % (a >> 6))


def _service_id(raw):
    """Collapse Bluetooth base UUIDs to their assigned short numbers, retaining private UUIDs."""
    if len(raw) == 16:
        uid = uuid128(raw)
        if not uid.endswith('-0000-1000-8000-00805F9B34FB'):
            return uid
        return int(uid[:8], 16)
    return int.from_bytes(raw, 'little')


def _service_label(uid):
    if isinstance(uid, int) and uid > 0xFFFF:
        return '0x%08x' % uid
    return service(uid)


def ad_lines(fs):
    """Labelled rows for a list of (type, bytes) fields."""
    out = []
    for t, v in fs:
        if t == 0x01 and v:
            out.append(['Flags', ', '.join(n for i, n in enumerate(FLAGS) if v[0] >> i & 1) or 'none'])
        elif t in (0x08, 0x09, 0x30):
            out.append([AD[t], ''.join(c for c in v.decode('utf-8', 'replace') if c.isprintable())])
        elif t == 0x0A and v:
            out.append(['Transmit power', '%d dBm' % s8(v[0])])
        elif t in (0x02, 0x03, 0x14):
            us = [int.from_bytes(v[i:i + 2], 'little') for i in range(0, len(v) - 1, 2)]
            out.append([AD[t], ', '.join('%s (%04X)' % (service(u), u) for u in us) or 'none'])
        elif t in (0x04, 0x05):
            us = [_service_id(v[i:i + 4]) for i in range(0, len(v) - 3, 4)]
            out.append([AD[t], ', '.join(_service_label(u) for u in us) or 'none'])
        elif t in (0x06, 0x07, 0x15):
            us = [uuid128(v[i:i + 16]) for i in range(0, len(v) - 15, 16)]
            out.append([AD[t], ', '.join('%s (%s)' % (btnames.service(u, tables=names()), u)
                                         for u in us) or 'none'])
        elif t in (0x16, 0x20, 0x21):
            width = {0x16: 2, 0x20: 4, 0x21: 16}[t]
            if len(v) < width:
                continue
            u = _service_id(v[:width])
            body = v[width:]
            value = (service_data(u, body) if isinstance(u, int) and u <= 0xFFFF
                     else '%s: %s' % (_service_label(u), hexs(body)))
            out.append([AD[t], value])
        elif t == 0x19 and len(v) == 2:
            a = int.from_bytes(v, 'little')
            out.append(['Appearance', '%s (0x%04X)' % (_appearance(a, 'category %d'), a)])
        elif t == 0xFF and len(v) >= 2:
            cid = int.from_bytes(v[:2], 'little')
            out.append(['Maker', '%s (0x%04X)' % (company(cid), cid)])
            ms = microsoft(v[2:]) if cid == 0x0006 else None
            if cid == 0x004C:
                for at, av in apple(v[2:]):
                    out.append(['Apple', apple_line(at, av)])
            elif ms:
                out.append(['Microsoft', ms[1]])
            elif len(v) > 2:
                out.append(['Maker data', hexs(v[2:])])
        elif t == 0x24 and v:
            out.append(['Web address', ''.join(c for c in v[1:].decode('utf-8', 'replace') if c.isprintable())])
        elif t == 0x31:
            out.append(['Encrypted advertising data', 'not read'])
        elif t in AD:
            out.append([AD[t], hexs(v)])
        else:
            out.append(['Field 0x%02X' % t, hexs(v)])
    return out


def _from_hex(h):
    try:
        return bytes.fromhex(h) if isinstance(h, str) else bytes(h or b'')
    except (ValueError, TypeError):
        return None


def describe_hex(h):
    """ad_lines for one payload given as hex (or bytes); [] when it will not parse."""
    b = _from_hex(h)
    return ad_lines(fields(b)) if b else []


def _dev_bytes(value):
    """A --bt-scan field that may be hex, a list of ints or bytes -> bytes, or b'' on nonsense."""
    if value is None:
        return b''
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        try:
            return bytes.fromhex(value)
        except ValueError:
            return b''
    if isinstance(value, (list, tuple)):
        try:
            return bytes(value)
        except (ValueError, TypeError):
            return b''
    return b''


def raw_advert(dev):
    """Combine complete AD structures across separate packets, as lower hex; None when
    absent, empty or not valid hex."""
    raw = dev.get('adv') if isinstance(dev, dict) else None
    if not isinstance(raw, str) or not raw:
        return None
    try:
        data = bytes.fromhex(raw)
        split = dev.get('adv_len')
        if isinstance(split, int) and 0 <= split < len(data):
            # Parse each packet independently. Padding or a truncated AD field
            # must never consume the next packet's type and length.
            complete = fields(data[:split]) + fields(data[split:])
            return ''.join((bytes((len(v) + 1, t)) + v).hex() for t, v in complete) or None
        return data.hex() or None
    except ValueError:
        return None


def device_advert(dev):
    """A passive --bt-scan device dict as advertising AD structures, in hex, for hint() and describe_hex().
    The raw bytes the scanner kept (dev['adv']) are used when present and valid, so flags, appearance and
    every other field are seen; otherwise the advert is rebuilt, lossless for the maker and service data
    and a best effort for the name and the listed 16-bit service UUIDs."""
    raw = raw_advert(dev)
    if raw:
        return raw
    out = bytearray()
    name = (dev or {}).get('name')
    if name:
        nb = str(name).encode('utf-8', 'replace')[:29]
        out += bytes([len(nb) + 1, 0x09]) + nb
    for u in (dev or {}).get('service_uuids') or []:
        try:
            n = u if isinstance(u, int) else int(str(u), 16)
        except (ValueError, TypeError):
            continue
        if 0 <= n <= 0xFFFF:
            out += bytes([3, 0x03]) + n.to_bytes(2, 'little')
    for cid, data in ((dev or {}).get('mfr_data') or {}).items():
        try:
            c = cid if isinstance(cid, int) else int(str(cid), 16)
        except (ValueError, TypeError):
            continue
        if not 0 <= c <= 0xFFFF:
            continue
        payload = c.to_bytes(2, 'little') + _dev_bytes(data)[:252]
        out += bytes([len(payload) + 1, 0xFF]) + payload
    for u, data in ((dev or {}).get('service_data') or {}).items():
        try:
            n = u if isinstance(u, int) else int(str(u), 16)
        except (ValueError, TypeError):
            continue
        if not 0 <= n <= 0xFFFF:
            continue
        body = _dev_bytes(data)
        if n == 0x1851 and len(body) > 252:
            continue  # clipping a BASE can turn invalid input into an apparently complete record
        payload = n.to_bytes(2, 'little') + body[:252]
        out += bytes([len(payload) + 1, 0x16]) + payload
    return out.hex()


def _reports(dev):
    """Each raw packet has its own AD boundaries, including in snapshots saved by earlier builds."""
    history = (dev or {}).get('advertisements')
    if isinstance(history, (list, tuple)):
        packets = [p for p in history[:8] if isinstance(p, (str, bytes)) and _from_hex(p)]
        if packets:
            return packets
    return [device_advert(dev)]


def device_hint(dev):
    """A short word for a --bt-scan device row ('AirPods Pro 2', 'Windows laptop', 'SEPARATED'); '' for none."""
    return hint(_reports(dev))


def device_lines(dev):
    """The decoded advertisement fields for a --bt-scan device, as [[label, value], ...]; [] for none."""
    rows = []
    broadcast_seen = False
    for packet in _reports(dev):
        fs = fields(_from_hex(packet) or b'')
        announcement = any(t == 0x16 and v[:2] in (b'\x52\x18', b'\x51\x18') for t, v in fs)
        if broadcast_seen:
            fs = [(t, v) for t, v in fs if t != 0x30 and not (
                t == 0x16 and v[:2] in (b'\x51\x18', b'\x52\x18', b'\x56\x18'))]
        broadcast_seen |= announcement
        for row in ad_lines(fs):
            if row not in rows:
                rows.append(row)
    return rows


def _hint_one(fs):
    h = ''
    for t, v in fs:
        if t == 0xFF and len(v) >= 2:
            cid = int.from_bytes(v[:2], 'little')
            if cid == 0x004C:
                for at, av in apple(v[2:]):
                    pid = int.from_bytes(av[1:3], 'little') if at == 0x07 and len(av) >= 3 else None
                    if at == 0x12:
                        h = 'SEPARATED' if len(av) >= 20 else 'with its owner'
                    elif pid in APPLE_MODEL:
                        h = APPLE_MODEL[pid]
                    elif at in APPLE_HINT and not h:
                        h = APPLE_HINT[at]
            elif cid == 0x0006 and microsoft(v[2:]):
                h = microsoft(v[2:])[0]
            elif not h:
                h = short_company(cid)
        elif t in (0x16, 0x20, 0x21):
            width = {0x16: 2, 0x20: 4, 0x21: 16}[t]
            if len(v) < width:
                continue
            u = _service_id(v[:width])
            v = v[width:]
            if u in MEMBER:
                h = MEMBER[u]
                if u == 0xFCB2 and len(v) >= 2 and not v[1] & 1:
                    h = 'SEPARATED'
            elif u == 0xFEAA:
                h = 'Find My Device' if v and v[0] in (0x40, 0x41) else 'Eddystone'
            elif u == 0xFE2C and not h:
                h = 'Fast Pair'
            elif u == 0xFD6F and not h:
                h = 'Exposure Notif.'
        elif t == 0x19 and len(v) == 2 and not h:
            a = int.from_bytes(v, 'little')
            h = APPEAR_HID.get(a) or (APPEAR[a >> 6] if 0 < a >> 6 < len(APPEAR) else '')
        elif t in (0x02, 0x03) and len(v) >= 2 and not h:
            u = int.from_bytes(v[:2], 'little')
            if u in MEMBER:
                h = MEMBER[u]
    return h


def hint(payloads):
    """A short word for a list row from a device's payloads (hex strings or bytes, newest first)."""
    if isinstance(payloads, (str, bytes, bytearray)):
        payloads = [payloads]
    for p in payloads or ():
        if isinstance(p, (list, tuple)):   # Spectral's [hex, seen_at] pairs
            p = p[0] if p else ''
        b = _from_hex(p)
        if not b:
            continue
        h = _hint_one(fields(b))
        if h:
            return h[:20]
    return ''
