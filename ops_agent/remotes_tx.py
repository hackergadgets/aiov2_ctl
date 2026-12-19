# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""remotes_tx: building the frames that sub-GHz remotes send, and sending them through the one gated path.

This is the transmit half of the Remotes work. The RECEIVE half - decoding a capture into a Security+ or
KeeLoq reading - lives in ops_agent/remotes_rx.py, and every decode helper this module needs is IMPORTED from
there rather than written again (from_trinary, mirror32, counter_from_air, deobfuscate, split, identity,
read_keeloq, air_to_button, and the measured constants). This file adds only the build side: the trinary
encode, the obfuscation step, the KeeLoq frame assembly, the named-device frames and the bounded code sweep.

Ported from Spectral's share/secplus.py, share/keeloq.py, share/ookbrute.py and share/brands.py:

  * Security+ 1.0 (Chamberlain / LiftMaster / Craftsman): the symbol timings, the interleave and the running
    sum come from the expired patents US 6,980,655 B2 and US 8,233,625 B2; the one step the patents do not
    describe, and the identity layout, were measured against rtl_433's own Secplus-v1 decoder used as a black
    box (see remotes_rx.py and the Spectral docstring). The counter goes up by THREE on each press.
  * KeeLoq (Microchip HCS200/HCS300): the field widths come from the HCS300 data sheet DS21137G, sections
    4.1-4.2 and Figures 4-1/4-2; the PWM split, preamble, guard and the button-bit permutation were measured
    against rtl_433's KeeLoq decoder used as a black box. Building a KeeLoq frame OPENS NOTHING - the 32-bit
    hopping half is ciphertext under a manufacturer key that is not in the frame and cannot be derived.
  * the bounded OOK code sweep: a plan is SHOWN first (how many codes, how long, how many runs), nothing is
    sent until that plan is quoted back, a plan goes stale, at most 12 bits (4,096 codes) may be swept, one
    short run goes out at a time, and stop means stop. Stephen Paul's terms of 3 December 2026.
  * the named-device registry (TouchTunes): a device frame ships only when it has been reproduced from a
    published protocol and checked against something that protocol published.

EVERY build path that could reach a radio goes through ops_agent/txguard.send(): the band guard (a typo guard
onto the ISM centres), the 30-second time cap, the bounded burst count, the single-target rule (a broadcast or
wildcard target is refused), the low default gain, one transmission at a time, and the audit log. Nothing is
transmitted by the tests: there is no transmit-capable radio in this kit, so the send paths are exercised only
as dry runs, which validate and log the intent without opening a radio. A Security+ opener, a gate or a car fob
is somebody's property: this belongs on a client's own equipment, with their say-so, and nowhere else.
"""
from . import remotes_rx
from . import txguard

Refused = txguard.Refused

# The decode-side helpers and measured constants come straight from remotes_rx; this module never re-derives
# them. trinary() is remotes_rx._trinary under its build-side name.
from_trinary = remotes_rx.from_trinary
trinary = remotes_rx._trinary
mirror32 = remotes_rx.mirror32
counter_from_air = remotes_rx.counter_from_air
deobfuscate = remotes_rx.deobfuscate
split = remotes_rx.split
identity = remotes_rx.identity
read_keeloq = remotes_rx.read_keeloq
air_to_button = remotes_rx.air_to_button

HALF = remotes_rx.HALF
BLOCK = remotes_rx.BLOCK
SYMBOLS = remotes_rx.SYMBOLS
INCREMENT = remotes_rx.INCREMENT
FIXED_FIRST = remotes_rx.FIXED_FIRST
MSB_FIRST = remotes_rx.MSB_FIRST
FIXED_MAX = remotes_rx.FIXED_MAX
SYMBOL_MS = remotes_rx.SYMBOL_MS
SYNC_MS = remotes_rx.SYNC_MS
BUTTONS = remotes_rx.BUTTONS
SECPLUS_MHZ = remotes_rx.SECPLUS_MHZ

KEELOQ_BITS = remotes_rx.KEELOQ_BITS
HOP_BITS = remotes_rx.HOP_BITS
SERIAL_BITS = remotes_rx.SERIAL_BITS
BUTTON_BITS_N = remotes_rx.BUTTON_BITS_N
BUTTON_BITS = remotes_rx.BUTTON_BITS
KEELOQ_MHZ = remotes_rx.KEELOQ_MHZ


def _np():
    try:
        import numpy as np
    except ImportError:
        raise Refused('numpy is not on this kit, so a waveform cannot be built')
    return np


# ---------------------------------------------------------------------------
# generic on-off keying: pulses and levels into complex samples
# ---------------------------------------------------------------------------
#
# The carrier is the radio's own centre frequency, so 'on' is a constant and 'off' is zero: no mixing is needed
# here. These are the synthesis primitives this module needs; the rails stay in txguard.send().

def keying_iq(levels_us, rate=txguard.DEFAULT_RATE, amp=0.9):
    """[(carrier on, microseconds), ...] -> complex samples. Used by Security+, whose levels carry their own
    quiet between frames."""
    np = _np()
    total = int(round(sum(max(0.0, float(us)) for _, us in levels_us) * 1e-6 * rate))
    txguard.check_size(total, 'that burst')
    out = np.zeros(total, dtype=np.complex64)
    i = 0
    for on, us in levels_us:
        n = int(round(float(us) * 1e-6 * rate))
        if n <= 0:
            continue
        n = min(n, total - i)
        if on and n > 0:
            out[i:i + n] = np.complex64(amp)
        i += n
        if i >= total:
            break
    return out


def ook_iq(pulses, flex, repeats=1, rate=txguard.DEFAULT_RATE, amp=0.9):
    """One or more frames of pulse-coded OOK as complex samples. `pulses` is [(mark_us, gap_us), ...]; `flex`
    carries the inter-frame gap `g` and, for OOK_PPM, a terminating mark so the last bit's gap is ended."""
    np = _np()
    repeats = txguard.check_repeats(repeats)
    per = []
    for mark, gap in pulses:
        per.append((1, float(mark)))
        per.append((0, float(gap)))
    if str(flex.get('m') or '').upper() == 'OOK_PPM':
        per.append((1, float(flex.get('s') or 0)))          # ends the last bit's gap; see Spectral term_pulse_us
    tail = float(flex.get('g') or 0)
    if tail > 0:
        per.append((0, tail))
    total = int(round(sum(us for _, us in per) * repeats * 1e-6 * rate))
    txguard.check_size(total, 'that burst')
    out = np.zeros(total, dtype=np.complex64)
    i = 0
    for _ in range(repeats):
        for level, us in per:
            n = int(round(us * 1e-6 * rate))
            if n <= 0:
                continue
            if i + n > total:
                n = total - i
            if level:
                out[i:i + n] = np.complex64(amp)
            i += n
    return out


def frame_us(pulses, flex):
    """How long one frame of pulses takes, including the gap that separates it from the next."""
    body = sum(float(m) + float(g) for m, g in pulses)
    term = float(flex.get('s') or 0) if str(flex.get('m') or '').upper() == 'OOK_PPM' else 0.0
    return body + term + float(flex.get('g') or 0)


# ---------------------------------------------------------------------------
# Security+ 1.0 - the build side
# ---------------------------------------------------------------------------

QUIET_MS = 25.0                 # the receiver wants 20-55 ms of quiet before a frame
SYNC_UP = True                  # the sync is a carrier-UP pulse (measured; see remotes_rx / Spectral)
ROLL_MAX = 3 ** HALF - 1


def rolling_on_air(counter):
    """What goes out for a counter: its 32 bits mirrored, then the most significant bit cleared (the patent)."""
    c = int(counter)
    if not 0 <= c <= 0xFFFFFFFF:
        raise Refused('the rolling counter is a 32-bit number')
    return mirror32(c) & 0x7FFFFFFF


def bump(counter):
    """The next press. Three, not one - the patent is explicit, and a receiver's window is counted in these."""
    return (int(counter) + INCREMENT) & 0xFFFFFFFF


def obfuscate(fixed_digits, rolling_digits):
    """The step the patents do not describe: the running sum, mod 3, of fixed + rolling, reset each half.

    This is the measured inverse of remotes_rx.deobfuscate (a first difference within each block of ten)."""
    f, r = list(fixed_digits), list(rolling_digits)
    if len(f) != HALF or len(r) != HALF:
        raise Refused('both halves are %d trinary digits' % HALF)
    out, acc = [], 0
    for j in range(HALF):
        if j % BLOCK == 0:
            acc = 0
        if f[j] not in (0, 1, 2) or r[j] not in (0, 1, 2):
            raise Refused('a trinary digit is 0, 1 or 2')
        acc = (acc + f[j] + r[j]) % 3
        out.append(acc)
    return out


def fixed_from(remote_id, button='middle', id0=0, id1=1):
    """A fixed code from its parts. id1 must be 1 or 2: a Security+ decoder reads id1 = 0 as not a remote."""
    rid = int(remote_id)
    if not 0 <= rid < 3 ** (HALF - 3):
        raise Refused('a remote id is %d trinary digits (0 to %d)' % (HALF - 3, 3 ** (HALF - 3) - 1))
    if int(id1) not in (1, 2):
        raise Refused('id1 is 1 or 2 - a Security+ decoder reads id1 = 0 as not a remote')
    if int(id0) not in (0, 1, 2):
        raise Refused('id0 is 0, 1 or 2')
    sw = button
    if isinstance(sw, str):
        found = [k for k, v in BUTTONS.items() if v == sw.strip().lower()]
        if not found:
            raise Refused('the button is %s' % ', '.join(sorted(BUTTONS.values())))
        sw = found[0]
    if int(sw) not in BUTTONS:
        raise Refused('the button is %s' % ', '.join(sorted(BUTTONS.values())))
    return rid * 27 + int(id1) * 9 + int(id0) * 3 + int(sw)


def interleave(fixed_digits, counter):
    """The 40 symbols, and the two 20-symbol frames they split into. The rolling digit comes first in each pair."""
    f = list(fixed_digits)
    if len(f) != HALF or any(d not in (0, 1, 2) for d in f):
        raise Refused('the fixed code is %d trinary digits' % HALF)
    r = trinary(rolling_on_air(counter), HALF)
    air = obfuscate(f, r)
    out = []
    for i in range(HALF):
        out += [air[i], r[i]] if FIXED_FIRST else [r[i], air[i]]
    return out, out[:HALF], out[HALF:]


def levels(fixed_digits, counter, repeats=3, quiet_ms=QUIET_MS):
    """[(carrier on, microseconds), ...] for keying_iq - both frames, repeated. Three repeats is our choice,
    not the patent's, and is stated as ours on screen."""
    if not 1 <= int(repeats) <= 20:
        raise Refused('between 1 and 20 repeats')
    _, first, second = interleave(fixed_digits, counter)
    out = []
    for _ in range(int(repeats)):
        for which, syms in ((1, first), (2, second)):
            out.append((1 if SYNC_UP else 0, SYNC_MS[which] * 1000.0))
            for s in syms:
                down, up = SYMBOL_MS[s]
                out.append((0, down * 1000.0))
                out.append((1, up * 1000.0))
            out.append((0, float(quiet_ms) * 1000.0))
    return out


def secplus_for_press(fixed_value, counter, repeats=3):
    """The keying for one press of a remote whose fixed code and counter you already know."""
    v = int(fixed_value)
    if not 0 <= v <= FIXED_MAX:
        raise Refused('a Security+ fixed code is %d trinary digits' % HALF)
    return levels(trinary(v, HALF), int(counter), repeats=repeats)


def secplus_send(fixed_value, counter, mhz=SECPLUS_MHZ[0], repeats=3, rate=txguard.DEFAULT_RATE, gain=None,
                 target=None, dry_run=True):
    """Build one Security+ press and hand it to txguard.send. The single target defaults to the remote id, so
    a send is always aimed at one named remote (txguard refuses a broadcast). Opens nothing a real opener will
    accept unless the fixed code and the next counter are the ones it was programmed to."""
    idn = identity(int(fixed_value))
    lv = secplus_for_press(fixed_value, counter, repeats=repeats)
    samples = keying_iq(lv, rate=rate)
    detail = 'Security+ 1.0 remote %d, %s button, counter %d' % (idn['remote_id'], idn['button'], int(counter))
    return txguard.send(samples, mhz, rate=rate, gain=gain, kind='remote', detail=detail, repeats=repeats,
                        target=target or str(idn['remote_id']), ham=False, dry_run=dry_run)


# ---------------------------------------------------------------------------
# KeeLoq (HCS200/300) - the build side. Opens nothing: the hopping half is ciphertext.
# ---------------------------------------------------------------------------

PREAMBLE_TE = 12                # measured, not the 23 an unverified summary claimed
HEADER_TE = 10
GUARD_TE = 39
TE_US = (400, 200, 100)         # the data sheet's BSL settings; 400 is the default
LEARN = remotes_rx.LEARN
KEELOQ_MODEL = 'Microchip-HCS200'


def check_serial(serial):
    n = int(serial)
    if not 0 <= n < (1 << SERIAL_BITS):
        raise Refused('a KeeLoq serial is 28 bits, 0 to %d, not %r' % ((1 << SERIAL_BITS) - 1, serial))
    return n


def check_hop(hop):
    n = int(hop)
    if not 0 <= n < (1 << HOP_BITS):
        raise Refused('the hopping code is 32 bits, 0 to %d, not %r' % ((1 << HOP_BITS) - 1, hop))
    return n


def check_button(button):
    n = int(button)
    if not 0 <= n <= 0xF:
        raise Refused('the button is four bits, 0 to 15, not %r' % (button,))
    return n


def check_te(te):
    n = int(te)
    if n not in TE_US:
        raise Refused('TE is %s microseconds on these encoders, not %r'
                      % (' or '.join(str(x) for x in TE_US), te))
    return n


def button_to_air(button):
    """A reported button value to the four on-air bits, the measured inverse of remotes_rx.air_to_button."""
    button = check_button(button)
    return [1 if button & BUTTON_BITS[i] else 0 for i in range(BUTTON_BITS_N)]


def _lsb(value, n):
    return ''.join('1' if (value >> i) & 1 else '0' for i in range(n))


def keeloq_frame(serial, button, hop, vlow=0, rpt=0):
    """The 66 bits in on-air order (LSB first): the encrypted half, then serial, button and the flags."""
    serial = check_serial(serial)
    hop = check_hop(hop)
    air = button_to_air(button)
    bits = (_lsb(hop, HOP_BITS) + _lsb(serial, SERIAL_BITS) + ''.join(str(b) for b in air)
            + ('1' if vlow else '0') + ('1' if rpt else '0'))
    if len(bits) != KEELOQ_BITS:
        raise Refused('that came out as %d bits, not %d' % (len(bits), KEELOQ_BITS))
    return bits


def keeloq_pulses(bits, te=TE_US[0]):
    """[(mark_us, gap_us), ...] for one frame: the 50 % duty preamble, the header gap, the bits, the guard."""
    te = check_te(te)
    bits = str(bits or '')
    if len(bits) != KEELOQ_BITS or set(bits) - {'0', '1'}:
        raise Refused('a KeeLoq frame is %d bits of 0 and 1' % KEELOQ_BITS)
    out = [(te, te)] * (PREAMBLE_TE - 1)
    out.append((te, HEADER_TE * te))
    for b in bits:
        # measured: a 1 is the SHORT pulse with the long gap, a 0 the long pulse with the short gap
        out.append((te, 2 * te) if b == '1' else (2 * te, te))
    out[-1] = (out[-1][0], GUARD_TE * te)
    return out


def keeloq_flex(te=TE_US[0]):
    """The timing spec, so a KeeLoq frame goes through the same OOK path as every other remote."""
    te = check_te(te)
    return {'m': 'OOK_PWM', 's': te, 'l': 2 * te, 'r': (GUARD_TE + 6) * te, 'g': GUARD_TE * te}


def keeloq_for_press(serial, button, hop, te=TE_US[0], vlow=0, rpt=0):
    """One press, as bits and as the timing that carries them, with the reading it decodes back to."""
    bits = keeloq_frame(serial, button, hop, vlow=vlow, rpt=rpt)
    return {'bits': bits, 'flex': keeloq_flex(te), 'te': int(te), 'read': read_keeloq(bits),
            'detail': 'KeeLoq serial %07X button %X hop %08X'
                      % (check_serial(serial), check_button(button), check_hop(hop))}


def keeloq_send(serial, button, hop, mhz=433.92, te=TE_US[0], repeats=3, rate=txguard.DEFAULT_RATE, gain=None,
                vlow=0, rpt=0, target=None, dry_run=True):
    """Build one KeeLoq frame and hand it to txguard.send, aimed at the remote's own serial. A real receiver
    rejects it: without the manufacturer key the hopping half carries whatever you hand it and nothing more."""
    p = keeloq_for_press(serial, button, hop, te=te, vlow=vlow, rpt=rpt)
    samples = ook_iq(keeloq_pulses(p['bits'], te), p['flex'], repeats=repeats, rate=rate)
    return txguard.send(samples, mhz, rate=rate, gain=gain, kind='remote', detail=p['detail'], repeats=repeats,
                        target=target or ('%07X' % check_serial(serial)), ham=False, dry_run=dry_run)


# ---------------------------------------------------------------------------
# named-device frames: built from a published protocol, checked against it
# ---------------------------------------------------------------------------
import re                                                              # noqa: E402  (kept near its only users)

SYM_RE = re.compile(r'^[01]+$')


class Unknown(Exception):
    """No such brand, command, or option. Nothing is built."""


# TouchTunes. Source: Paklock/HackRF1 TouchTunes.md and a Flipper RAW capture (jimilinuxguy), which agree with
# each other and with a PUBLISHED worked example (PIN 000, On/Off -> ffff00 a2888a2 aaaa 8888aa2aa2220) that
# this encoder reproduces symbol for symbol. 433.92 MHz, 566 us symbol, pulse-distance bits (mark + short gap
# = 0, mark + long gap = 1), frame = sync 0xFFFF00, preamble 0x5D, PIN, command, command nibble-swapped, tail.
TT_SYMBOL_US = 566
TT_SYNC_MARKS = 16
TT_SYNC_GAPS = 8
TT_PREAMBLE = 0x5D
TT_FREQ_MHZ = 433.92
TT_PIN_MAX = 255
TT_REPEATS = 4                  # our choice, not the source's: four frames, as a hand-held remote sends
TOUCHTUNES = {
    'pause': 0x32, 'onoff': 0x78, 'p1': 0x70, 'p2_edit_queue': 0x60, 'f1_restart': 0x20,
    'up': 0xF2, 'f2_key': 0xA0, 'left': 0x84, 'ok': 0x44, 'right': 0xC4, 'f3_mic_a_mute': 0x30,
    'down': 0x80, 'f4_mic_b_mute': 0xB0,
    '1': 0xF0, '2': 0x08, '3': 0x88, '4': 0x48, '5': 0xC8, '6': 0x28, '7': 0xA8, '8': 0x68, '9': 0xE8, '0': 0x98,
    'star_music_karaoke': 0x18, 'hash_lock_queue': 0x58,
    'zone1_vol_up': 0xD0, 'zone2_vol_up': 0x90, 'zone3_vol_up': 0xC0,
    'zone1_vol_down': 0x50, 'zone2_vol_down': 0x10, 'zone3_vol_down': 0x40,
}
TT_ORDER = ['onoff', 'pause', 'p1', 'p2_edit_queue', 'f1_restart',
            'zone1_vol_up', 'zone1_vol_down', 'zone2_vol_up', 'zone2_vol_down', 'zone3_vol_up', 'zone3_vol_down',
            'up', 'down', 'left', 'right', 'ok',
            'f2_key', 'f3_mic_a_mute', 'f4_mic_b_mute', 'star_music_karaoke', 'hash_lock_queue',
            '1', '2', '3', '4', '5', '6', '7', '8', '9', '0']
TT_LABELS = {
    'onoff': 'On / off', 'pause': 'Pause', 'p1': 'P1 priority play', 'p2_edit_queue': 'P2 / edit queue',
    'f1_restart': 'F1 restart', 'up': 'Up', 'down': 'Down', 'left': 'Left', 'right': 'Right', 'ok': 'OK',
    'f2_key': 'F2 key', 'f3_mic_a_mute': 'F3 mute mic A', 'f4_mic_b_mute': 'F4 mute mic B',
    'star_music_karaoke': '* music / karaoke', 'hash_lock_queue': '# lock queue',
    'zone1_vol_up': 'Zone 1 volume up', 'zone2_vol_up': 'Zone 2 volume up', 'zone3_vol_up': 'Zone 3 volume up',
    'zone1_vol_down': 'Zone 1 volume down', 'zone2_vol_down': 'Zone 2 volume down',
    'zone3_vol_down': 'Zone 3 volume down',
}


def nibble_swap(byte):
    """0x32 -> 0x23: the second copy of the command byte, as the source describes it."""
    return ((byte & 0x0F) << 4) | ((byte >> 4) & 0x0F)


def tt_bits(cmd, pin=0):
    """The 32 payload bits of a TouchTunes frame, MSB first: preamble, PIN, command, command nibble-swapped."""
    if not 0 <= int(pin) <= TT_PIN_MAX:
        raise Unknown('the PIN must be 0 to %d' % TT_PIN_MAX)
    out = ''
    for byte in (TT_PREAMBLE, int(pin), int(cmd) & 0xFF, nibble_swap(int(cmd) & 0xFF)):
        out += format(byte & 0xFF, '08b')
    return out


def tt_symbols(cmd, pin=0):
    """The whole frame as literal symbols ('1' = carrier on for one symbol) - the form the source published
    and the form the test checks."""
    sym = '1' * TT_SYNC_MARKS + '0' * TT_SYNC_GAPS
    for b in tt_bits(cmd, pin):
        sym += '1' + ('000' if b == '1' else '0')
    return sym + '1'                        # the final mark the source shows as its tail


def tt_pulses(cmd, pin=0):
    """[(mark_us, gap_us), ...] for one frame: the sync pair, then the 32 bits as pulse-distance."""
    s = TT_SYMBOL_US
    out = [(TT_SYNC_MARKS * s, TT_SYNC_GAPS * s)]
    for b in tt_bits(cmd, pin):
        out.append((s, s * 3 if b == '1' else s))
    return out


def _tt_build(which, pin=0, repeats=None):
    key = str(which or '').lower().replace(' ', '_').replace('-', '_')
    if key not in TOUCHTUNES:
        raise Unknown('TouchTunes has no button called %r' % str(which)[:24])
    cmd = TOUCHTUNES[key]
    pin = int(pin or 0)
    return {'brand': 'touchtunes', 'what': key, 'label': TT_LABELS.get(key, key.replace('_', ' ')),
            'mhz': TT_FREQ_MHZ, 'pulses': tt_pulses(cmd, pin), 'bits': tt_bits(cmd, pin),
            'symbols': tt_symbols(cmd, pin),
            'flex': {'m': 'OOK_PPM', 's': TT_SYMBOL_US, 'l': TT_SYMBOL_US * 3, 'g': TT_SYMBOL_US * 20},
            'repeats': TT_REPEATS if repeats is None else int(repeats),
            'detail': 'TouchTunes %s, PIN %03d' % (TT_LABELS.get(key, key), pin),
            'fixed': True,
            'note': 'A TouchTunes remote sends a fixed code with a 3-digit PIN (000 by default), so the same '
                    'frame works every time. The jukebox must be in range and listening on 433.92 MHz.'}


BRANDS = {
    'touchtunes': {
        'label': 'TouchTunes jukebox',
        'mhz': TT_FREQ_MHZ,
        'what': 'The bar jukebox remote: volume by zone, pause, skip to a priority play, and the keypad.',
        'options': TT_ORDER,
        'labels': TT_LABELS,
        'pin': True,
        'source': 'Paklock/HackRF1 TouchTunes.md and a Flipper RAW capture (jimilinuxguy). Community '
                  'reverse-engineering, not a TouchTunes document.',
        'verified': 'This encoder reproduces, symbol for symbol, the worked example those pages publish '
                    '(PIN 000, On/Off): ffff00 a2888a2 aaaa 8888aa2aa2220.',
        'build': _tt_build,
    },
}


def brands():
    """What this kit can build a frame for, for the screen."""
    return [{'key': k, 'label': v['label'], 'mhz': v['mhz'], 'what': v['what'], 'pin': bool(v.get('pin')),
             'options': v['options'], 'labels': v.get('labels') or {}, 'source': v['source'],
             'verified': v['verified']} for k, v in sorted(BRANDS.items())]


def build(brand, which, **opts):
    """One frame for a named device, ready for ook_iq. Raises Unknown rather than guessing."""
    b = BRANDS.get(str(brand or '').lower())
    if not b:
        raise Unknown('this kit has no frames for %r' % str(brand)[:24])
    r = b['build'](which, **opts)
    if not SYM_RE.match(r['symbols']):
        raise Unknown('the frame did not come out as symbols')          # a guard on our own code
    r['source'], r['verified'] = b['source'], b['verified']
    return r


def brand_send(brand, which, rate=txguard.DEFAULT_RATE, gain=None, target=None, dry_run=True, **opts):
    """Build a named-device frame and hand it to txguard.send, aimed at '<brand>:<button>' as the single
    target. The band comes from the entry, so it cannot be mistyped past the band guard."""
    r = build(brand, which, **opts)
    samples = ook_iq(r['pulses'], r['flex'], repeats=r['repeats'], rate=rate)
    return txguard.send(samples, r['mhz'], rate=rate, gain=gain, kind='remote', detail=r['detail'],
                        repeats=r['repeats'], target=target or ('%s:%s' % (r['brand'], r['what'])),
                        ham=False, dry_run=dry_run)


# ---------------------------------------------------------------------------
# the bounded OOK code sweep (ookbrute): the sums first, then one short run at a time
# ---------------------------------------------------------------------------
#
# A gate that takes a fixed OOK code from a DIP-switch remote has a countable number of codes, and the count
# IS the finding: "your barrier opens to any of N codes, and a radio tries all of them in M minutes". This does
# the sum, shows it, and only then sends - for a client's own equipment, with their say-so. Spectral's ookbrute
# leaned on families.py (per-chip shapes and keying); that module is not in this project, so this sweep works on
# a plain base bit-string and an explicit OOK flex instead, holding every bit outside the swept field still.
import secrets                                                         # noqa: E402
import time                                                            # noqa: E402

RUN_SECS = 20.0                 # the longest one run transmits for; txguard's own cap is 30
MAX_BITS = 12                   # the widest field that may be swept: 4,096 codes
SWEEP_RATE = 100000             # 100 kS/s: a 250 us pulse is still 25 samples, a 20 s run is 16 MB not 160
PER_CODE = 3                    # frames sent per code: ours, stated as ours
PER_CODE_MAX = 8
PLAN_LIFE = 600.0               # seconds a shown plan stays good for
BITS_RE = re.compile(r'^[01]+$')


def bits_to_pulses(bits, flex):
    """[(mark_us, gap_us), ...] for a bit-string. OOK_PWM: a 1 is long mark + short gap, a 0 short mark + long
    gap. OOK_PPM: a fixed short mark, then a short gap for 0 or a long gap for 1."""
    m = str(flex.get('m') or '').upper()
    s, l = int(flex.get('s') or 0), int(flex.get('l') or 0)
    if s <= 0 or l <= 0:
        raise Refused('the timing needs a short and a long width in microseconds')
    if not BITS_RE.match(str(bits or '')):
        raise Refused('a code is a string of 0 and 1')
    out = []
    for b in bits:
        if m == 'OOK_PPM':
            out.append((s, l if b == '1' else s))
        else:
            out.append((l, s) if b == '1' else (s, l))
    return out


def _long(secs):
    if secs < 90:
        return '%d seconds' % round(secs)
    if secs < 5400:
        return '%d minutes' % round(secs / 60.0)
    if secs < 172800:
        return '%.1f hours' % (secs / 3600.0)
    return '%.1f days' % (secs / 86400.0)


def code_bits(base, lo, hi, v):
    """The whole frame for value v: the swept field [lo:hi] set, the rest of `base` held still."""
    w = hi - lo
    return base[:lo] + format(v, '0%db' % w) + base[hi:]


def sweep_plan(base, lo, hi, flex, mhz, target, per_code=None, start=0):
    """The sums, and nothing else: what a sweep of base[lo:hi] would be. Builds no samples and sends nothing.

    `target` is the single device under test, checked here so a plan cannot be shown for a broadcast target.
    """
    base = str(base)
    if not BITS_RE.match(base):
        raise Refused('the base frame is a string of 0 and 1')
    n = len(base)
    lo, hi = int(lo), int(hi)
    if not 0 <= lo < hi <= n:
        raise Refused('the field is a range inside the %d-bit frame' % n)
    width = hi - lo
    if width > MAX_BITS:
        raise Refused('that field is %d bits: %s values. At even a twentieth of a second each that is %s of '
                      'transmitting, so it is not swept. The limit is %d bits (%s values).'
                      % (width, '{:,}'.format(1 << width), _long((1 << width) * 0.05), MAX_BITS,
                         '{:,}'.format(1 << MAX_BITS)))
    try:
        per_code = PER_CODE if per_code in (None, '') else int(per_code)
    except (TypeError, ValueError):
        raise Refused('frames per code is a whole number')
    if not 1 <= per_code <= PER_CODE_MAX:
        raise Refused('frames per code is 1 to %d' % PER_CODE_MAX)
    mhz = txguard.check_band(mhz)
    target = txguard.check_target(target)              # refuse a broadcast target before any plan is shown
    codes = 1 << width
    try:
        start = int(start or 0)
    except (TypeError, ValueError):
        raise Refused('the starting value is a whole number')
    if not 0 <= start < codes:
        raise Refused('the starting value is 0 to %d' % (codes - 1))
    us = [frame_us(bits_to_pulses(code_bits(base, lo, hi, v), flex), flex) * per_code for v in range(codes)]
    if max(us) > RUN_SECS * 1e6:
        raise Refused('one code alone would take %.1f s at that timing, longer than a run' % (max(us) / 1e6))
    runs, at, acc, first = [], start, 0.0, start
    while at < codes:
        if acc + us[at] > RUN_SECS * 1e6:
            runs.append([first, at, round(acc / 1e6, 2)])
            first, acc = at, 0.0
        acc += us[at]
        at += 1
    runs.append([first, codes, round(acc / 1e6, 2)])
    total = sum(us[start:]) / 1e6
    words = ('%d bits, so %s values%s. Each is sent %d times (%.0f to %.0f ms a value), which is %s of '
             'transmitting in all, in %d run%s of at most %g s - one press each.'
             % (width, '{:,}'.format(codes), '' if not start else ', starting at %d' % start, per_code,
                min(us) / 1e3, max(us) / 1e3, _long(total), len(runs), '' if len(runs) == 1 else 's', RUN_SECS))
    return {'base': base, 'lo': lo, 'hi': hi, 'width': width, 'codes': codes, 'start': start,
            'per_code': per_code, 'mhz': mhz, 'band': txguard.band_of(mhz), 'target': target, 'flex': dict(flex),
            'run_secs': RUN_SECS, 'rate': SWEEP_RATE, 'runs': runs, 'us': us, 'code_ms': [round(min(us) / 1e3, 1),
            round(max(us) / 1e3, 1)], 'total_s': round(total, 1), 'words': words}


def sweep_run_samples(p, first):
    """The samples of ONE run of a plan, starting at value `first`: (samples, one past the last value, seconds)."""
    np = _np()
    run = next((r for r in p['runs'] if r[0] == first), None)
    if run is None:
        raise Refused('a run starts where the plan says the last one ended; %r is not such a place' % (first,))
    parts = [ook_iq(bits_to_pulses(code_bits(p['base'], p['lo'], p['hi'], v), p['flex']), p['flex'],
                    repeats=p['per_code'], rate=p['rate']) for v in range(run[0], run[1])]
    samples = np.concatenate(parts) if parts else np.zeros(0, dtype=np.complex64)
    secs = len(samples) / float(p['rate'])
    if secs > RUN_SECS + 0.5:
        raise Refused('that run came out at %.1f s, over the %g s a run may be' % (secs, RUN_SECS))
    return samples, run[1], secs


class Sweep(object):
    """One sweep at a time: the plan that was shown, and how far through it the runs have got. Nothing is sent
    before its sums have been shown, and go() takes nothing that has not been through show()."""

    def __init__(self, clock=time.time, send=None, stop=None):
        self.clock, self._send, self._stop = clock, send or txguard.send, stop or txguard.stop
        self.p, self.id, self.shown, self.at, self.done = None, '', 0.0, 0, []

    def show(self, base, lo, hi, flex, mhz, target, per_code=None, start=0):
        """The sums. Always first."""
        self.id = ''
        self.p = sweep_plan(base, lo, hi, flex, mhz, target, per_code=per_code, start=start)
        self.id, self.shown, self.at, self.done = secrets.token_hex(8), self.clock(), self.p['start'], []
        return self.state()

    def go(self, plan_id, gain=None, dry_run=True):
        """ONE run of the plan that was shown, from where the last run ended. Then it stops."""
        p = self.p
        if p is None or not plan_id or plan_id != self.id:
            raise Refused('nothing is sent before its sums have been shown: look at the plan first')
        if self.clock() - self.shown > PLAN_LIFE:
            self.id = ''
            raise Refused('that plan was shown more than %d minutes ago: look at it again before sending'
                          % (PLAN_LIFE // 60))
        if self.at >= p['codes']:
            raise Refused('every value of that plan has been sent')
        samples, nxt, secs = sweep_run_samples(p, self.at)
        detail = 'sweep bits %d to %d, values %d to %d of %d, %d frames each' % (
            p['lo'], p['hi'], self.at, nxt - 1, p['codes'], p['per_code'])
        r = self._send(samples, p['mhz'], rate=p['rate'], gain=gain, kind='brute', detail=detail,
                       repeats=p['per_code'], target=p['target'], ham=False, dry_run=dry_run)
        out = {'first': self.at, 'last': nxt - 1, 'secs': round(secs, 2), 'sent': bool(r.get('sent')),
               'dry_run': bool(r.get('dry_run')), 'stopped': bool(r.get('stopped')), 'detail': detail}
        if (r.get('sent') or r.get('dry_run')) and not r.get('stopped'):
            self.done.append(out)
            self.at = nxt
            self.shown = self.clock()
        if r.get('stopped'):
            self.id = ''
        return dict(out, state=self.state())

    def stop(self):
        """End the run in progress and throw the plan away."""
        was = self._stop()
        self.id = ''
        return bool(was)

    def state(self):
        p = self.p
        if p is None:
            return {'plan': None}
        nxt = next((r for r in p['runs'] if r[0] == self.at), None)
        live = bool(self.id) and self.clock() - self.shown <= PLAN_LIFE
        return {'plan': {k: p[k] for k in ('lo', 'hi', 'width', 'codes', 'start', 'per_code', 'mhz', 'band',
                                           'target', 'code_ms', 'total_s', 'run_secs', 'words')},
                'id': self.id if live else '', 'runs': len(p['runs']), 'runs_done': len(self.done), 'at': self.at,
                'left': max(0, p['codes'] - self.at),
                'next': None if nxt is None else {'first': nxt[0], 'last': nxt[1] - 1, 'secs': nxt[2]},
                'finished': self.at >= p['codes'], 'done': self.done[-6:]}
