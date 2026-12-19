"""
DMR (Tier II) burst receive and classification.

Clean-room implementation written from the public ETSI TS 102 361-1 (air interface) and
TS 102 361-2 (voice and generic services) specifications, for AceMedia, under the MIT licence.
No GPL source was consulted: this does not reuse, read or reference any third party DMR decoder.
It only works from the frame facts the standards publish.

Receive and classify only. Nothing here transmits, and nothing here turns compressed voice
into audio. When a burst indicates privacy (encryption) the voice payload is never exposed:
the classifier marks the burst encrypted and drops the AMBE bits.

Frame facts used (ETSI TS 102 361-1, clause 6 and clause 9):

  A DMR burst is 264 bits long and fills one of the two TDMA timeslots. Its general shape is
  108 information bits, a 48 bit middle field, then another 108 information bits.

      bit 0                108        156            264
      | information (108) | middle 48 | information (108) |

  The middle 48 bits are either a SYNC pattern or embedded signalling:

    * Voice and data SYNC bursts carry one of nine fixed 48 bit SYNC patterns. The pattern says
      whether the source is a base station (BS) or a mobile (MS), whether it is a voice or data
      burst, and, for direct mode, which of the two timeslots it is.

    * Voice bursts B to F (the ones between SYNC bursts in a voice superframe) replace the SYNC
      with embedded signalling. The 48 bits are then EMB (8 bits) + a 32 bit embedded signalling
      fragment + EMB (8 bits). The 16 EMB bits are Colour Code (4), Privacy Indicator (1),
      LCSS (2) and a 9 bit checksum. The Privacy Indicator bit, when set, says the call is
      encrypted.

  Data and control bursts also carry a 20 bit Slot Type field straddling the SYNC: 10 bits just
  before it (end of the first 108) and 10 bits just after it (start of the last 108). The Slot
  Type is Colour Code (4) + Data Type (4) + a 12 bit Golay (20,8) checksum. The Data Type says
  what the burst is (voice LC header, terminator, CSBK, data header, PI header and so on).

  The Full Link Control PDU (TS 102 361-2, clause 7.1.1) is 72 bits: Protect Flag (1), a reserved
  bit, Full Link Control Opcode (FLCO, 6 bits), Feature set ID (8 bits) and 56 bits that, for the
  voice channel user opcodes, are Service Options (8) + target address (24) + source address (24).
  FLCO 0 is a group call, FLCO 3 is a unit to unit (private) call. The Protect Flag set is a
  further indication that the payload is protected (encrypted).

  Outbound base station traffic is preceded by the CACH (Common Announcement Channel). Its TACT
  field protects AT (1), TC (1) and LCSS (2) with a Hamming (7,4,3) code. The TC bit identifies
  the timeslot, so CACH gives the slot number on the downlink.

Everything here is pure logic over bit sequences and the standard library, so it is tested with
synthetic bursts and needs no radio.
"""
from dataclasses import dataclass, field

# A burst is 264 bits; the SYNC / embedded middle field is the 48 bits in the centre.
BURST_BITS = 264
MIDDLE_START = 108
MIDDLE_END = 156
MIDDLE_BITS = MIDDLE_END - MIDDLE_START  # 48

# Slot Type (data / control bursts): 10 bits before the middle, 10 bits after it.
SLOT_TYPE_PRE = (98, 108)
SLOT_TYPE_POST = (156, 166)

# The nine fixed 48 bit SYNC patterns (ETSI TS 102 361-1, clause 9.1.1), as 12 hex digits each.
# Mapped to (source, kind, slot): source is "bs"/"ms"/"dm", kind is "voice"/"data"/"rc",
# slot is 1 or 2 for direct mode, else None.
SYNC_PATTERNS = {
    "755FD7DF75F7": ("bs", "voice", None),
    "DFF57D75DF5D": ("bs", "data", None),
    "7F7D5DD57DFD": ("ms", "voice", None),
    "D5D7F77FD757": ("ms", "data", None),
    "77D55F7DFD77": ("ms", "rc", None),
    "5D577F7757FF": ("dm", "voice", 1),
    "F7FDD5DDFD55": ("dm", "data", 1),
    "7DFFD5F55D5F": ("dm", "voice", 2),
    "D7557F5FF7F5": ("dm", "data", 2),
}

# Data Type field (4 bits) in the Slot Type (ETSI TS 102 361-1, clause 6.2 / Table 6.1).
DATA_TYPES = {
    0b0000: "pi_header",
    0b0001: "voice_lc_header",
    0b0010: "terminator_with_lc",
    0b0011: "csbk",
    0b0100: "mbc_header",
    0b0101: "mbc_continuation",
    0b0110: "data_header",
    0b0111: "rate_half_data",
    0b1000: "rate_three_quarter_data",
    0b1001: "idle",
    0b1010: "rate_one_data",
    0b1011: "unified_single_block_data",
}

# Full Link Control Opcode (FLCO) values that name a call (ETSI TS 102 361-2, clause 7.1.1.1).
FLCO_GROUP = 0b000000       # Group Voice Channel User
FLCO_PRIVATE = 0b000011     # Unit to Unit Voice Channel User

# Link Control Start/Stop (LCSS), 2 bits, in EMB and CACH.
LCSS_SINGLE = 0b00
LCSS_FIRST = 0b01
LCSS_LAST = 0b10
LCSS_CONTINUATION = 0b11


def as_bits(data):
    """Normalise a burst into a list of 0/1 ints.

    Accepts a sequence of ints, a string of '0'/'1' (spaces ignored), or bytes/bytearray of
    0/1 values. Raises ValueError on anything else so a malformed burst fails loudly rather
    than being misclassified.
    """
    if isinstance(data, str):
        out = [1 if c == "1" else 0 for c in data if c in "01"]
    else:
        out = []
        for b in data:
            if b not in (0, 1):
                raise ValueError("burst bits must each be 0 or 1")
            out.append(int(b))
    return out


def _to_int(bits):
    """Big endian unsigned integer of a bit list (most significant bit first)."""
    value = 0
    for b in bits:
        value = (value << 1) | (1 if b else 0)
    return value


def bits_to_hex(bits):
    """Uppercase hex of a bit list whose length is a multiple of four. Big endian."""
    if len(bits) % 4:
        raise ValueError("bit length must be a multiple of four for hex")
    nibbles = (len(bits) + 3) // 4
    return format(_to_int(bits), "0{}X".format(nibbles))


def classify_sync(middle_bits):
    """Return (source, kind, slot) for a 48 bit middle field that is a known SYNC pattern, else None."""
    bits = as_bits(middle_bits)
    if len(bits) != MIDDLE_BITS:
        raise ValueError("SYNC field must be 48 bits")
    return SYNC_PATTERNS.get(bits_to_hex(bits))


def read_emb(middle_bits):
    """Read the EMB from a 48 bit embedded signalling middle field.

    Layout is EMB[0:8] + 32 bit embedded signalling fragment + EMB[8:16]. Returns a dict with the
    colour code, the privacy indicator bit, the LCSS and the 32 bit LC fragment. The 9 bit EMB
    checksum is not verified here; the caller may do so.
    """
    bits = as_bits(middle_bits)
    if len(bits) != MIDDLE_BITS:
        raise ValueError("embedded field must be 48 bits")
    emb = bits[0:8] + bits[40:48]
    return {
        "colour_code": _to_int(emb[0:4]),
        "privacy_indicator": emb[4],
        "lcss": _to_int(emb[5:7]),
        "fragment": bits[8:40],
    }


def read_slot_type(burst_bits):
    """Read the Slot Type field of a data / control burst: (colour_code, data_type_name, data_type_code).

    The Golay (20,8) checksum is not verified; only the 8 information bits (colour code and data
    type) are read. Returns None if there is no recognisable data type.
    """
    bits = as_bits(burst_bits)
    if len(bits) != BURST_BITS:
        raise ValueError("burst must be 264 bits")
    slot_type = bits[SLOT_TYPE_PRE[0]:SLOT_TYPE_PRE[1]] + bits[SLOT_TYPE_POST[0]:SLOT_TYPE_POST[1]]
    cc = _to_int(slot_type[0:4])
    dt_code = _to_int(slot_type[4:8])
    return cc, DATA_TYPES.get(dt_code), dt_code


def read_cach(cach_bits):
    """Read the CACH TACT of a 24 bit downlink CACH field: (slot, lcss, at).

    TACT protects AT (1), TC (1) and LCSS (2) with a Hamming (7,4,3) code; the TC bit names the
    timeslot. The first 7 bits of the CACH carry the TACT. The Hamming parity is not corrected
    here. TC 0 maps to slot 1, TC 1 to slot 2.
    """
    bits = as_bits(cach_bits)
    if len(bits) < 7:
        raise ValueError("CACH must be at least the 7 bit TACT")
    at = bits[0]
    tc = bits[1]
    lcss = _to_int(bits[2:4])
    return {"slot": 2 if tc else 1, "lcss": lcss, "at": at}


def parse_full_lc(lc_bits):
    """Parse a recovered 72 bit Full Link Control PDU (ETSI TS 102 361-2, clause 7.1.1).

    The 72 bits are expected after the air interface FEC (BPTC) has already been removed; this
    function does not undo interleaving or error correction. Returns a dict describing the call.
    call_type is 'group' for FLCO 0, 'private' for FLCO 3, else None. protected is the Protect
    Flag: when set the payload is encrypted.
    """
    bits = as_bits(lc_bits)
    if len(bits) != 72:
        raise ValueError("Full LC PDU must be 72 bits")
    pf = bits[0]
    flco = _to_int(bits[2:8])
    fid = _to_int(bits[8:16])
    service_options = _to_int(bits[16:24])
    dst = _to_int(bits[24:48])
    src = _to_int(bits[48:72])
    if flco == FLCO_GROUP:
        call_type = "group"
    elif flco == FLCO_PRIVATE:
        call_type = "private"
    else:
        call_type = None
    return {
        "protected": bool(pf),
        "flco": flco,
        "fid": fid,
        "service_options": service_options,
        "emergency": bool(service_options & 0x80),
        "dst": dst,
        "src": src,
        "call_type": call_type,
    }


@dataclass
class BurstInfo:
    """What one burst resolves to. Classification only, never decoded audio."""
    sync: tuple = None            # (source, kind, slot) when the middle is a SYNC pattern
    is_voice: bool = False
    is_data: bool = False
    colour_code: int = None
    slot: int = None
    data_type: str = None         # for data / control bursts
    lcss: int = None              # for embedded voice bursts
    call_type: str = None         # 'group' / 'private', from the Full LC when supplied
    dst: int = None
    src: int = None
    encrypted: bool = False
    voice_payload: list = field(default=None)   # 216 AMBE bits, only when voice and NOT encrypted


def classify_burst(burst_bits, cach_bits=None, lc_bits=None):
    """Classify a single 264 bit DMR burst.

    Derives the colour code, the slot (where it can be known), group vs private call type (when a
    Full LC is supplied), and whether encryption is indicated. If it is indicated, the burst is
    marked encrypted and the voice payload is dropped: compressed voice is never returned for an
    encrypted call.

    cach_bits is the optional 24 bit downlink CACH that precedes the burst (gives the slot).
    lc_bits is an optional recovered 72 bit Full LC PDU associated with this call.
    """
    bits = as_bits(burst_bits)
    if len(bits) != BURST_BITS:
        raise ValueError("burst must be 264 bits")

    info = BurstInfo()
    middle = bits[MIDDLE_START:MIDDLE_END]

    sync = SYNC_PATTERNS.get(bits_to_hex(middle))
    if sync is not None:
        info.sync = sync
        source, kind, slot = sync
        if slot is not None:
            info.slot = slot
        if kind == "voice":
            info.is_voice = True
        elif kind == "data":
            info.is_data = True
            cc, data_type, _ = read_slot_type(bits)
            info.colour_code = cc
            info.data_type = data_type
            # A PI (Privacy Indicator) header announces an encrypted call.
            if data_type == "pi_header":
                info.encrypted = True
    else:
        # No SYNC: this is an embedded signalling middle, i.e. a voice burst B to F.
        info.is_voice = True
        emb = read_emb(middle)
        info.colour_code = emb["colour_code"]
        info.lcss = emb["lcss"]
        if emb["privacy_indicator"]:
            info.encrypted = True

    if cach_bits is not None:
        cach = read_cach(cach_bits)
        info.slot = cach["slot"]

    if lc_bits is not None:
        lc = parse_full_lc(lc_bits)
        info.call_type = lc["call_type"]
        info.dst = lc["dst"]
        info.src = lc["src"]
        if lc["protected"]:
            info.encrypted = True

    # Expose the compressed voice bits only for an unencrypted voice burst. Never for an
    # encrypted one: the payload is dropped so it cannot leak downstream.
    if info.is_voice and not info.encrypted:
        info.voice_payload = bits[0:MIDDLE_START] + bits[MIDDLE_END:BURST_BITS]
    else:
        info.voice_payload = None

    return info
