"""Read the open part of LoRaWAN frames (#478). Pure: no radio, no files, and no keys.

Only the unencrypted header is read. Payloads and join accepts stay encrypted, and the check code at the end of a frame
(MIC) needs a key, so nothing here proves who sent a frame. A frame passing the radio's own CRC was received correctly.

Sources, read on 23 December 2026:
- Frame layout: LoRaWAN 1.0.4 link layer specification, LoRa Alliance.
- NetID types and prefix lengths: LoRaWAN Backend Interfaces, LoRa Alliance, with its type 3 and 4 correction.
- Operators: https://www.thethingsnetwork.org/docs/lorawan/prefix-assignments/
- Channels: https://www.thethingsnetwork.org/docs/lorawan/frequency-plans/
"""
import collections

KINDS = ("join request", "join accept", "uplink", "downlink", "uplink, confirmed", "downlink, confirmed",
         "rejoin request", "proprietary")
ALL_SF = (7, 8, 9, 10, 11, 12)
RECENT = 300
MOST_DEVICES = 5000

# region: (title, uplink MHz, uplink SFs, uplink kHz, downlink MHz, downlink kHz). The first three EU channels are the
# ones every EU868 device starts with. US and AU are the eight channels The Things Network uses, out of 64.
_AMERICAS_DOWN = (923.3, 923.9, 924.5, 925.1, 925.7, 926.3, 926.9, 927.5)
REGIONS = {
    "eu868": ("Europe 868", (868.1, 868.3, 868.5), ALL_SF, 125, (868.1, 868.3, 868.5, 869.525), 125),
    "us915": ("US 915", (903.9, 904.1, 904.3, 904.5, 904.7, 904.9, 905.1, 905.3), (7, 8, 9, 10), 125, _AMERICAS_DOWN, 500),
    "au915": ("Australia 915", (916.8, 917.0, 917.2, 917.4, 917.6, 917.8, 918.0, 918.2), ALL_SF, 125, _AMERICAS_DOWN, 500),
    "as923": ("Asia 923", (923.2, 923.4), ALL_SF, 125, (923.2, 923.4), 125),
    "in865": ("India 865", (865.0625, 865.4025, 865.985), ALL_SF, 125, (865.0625, 865.4025, 865.985, 866.55), 125),
    "kr920": ("Korea 920", (922.1, 922.3, 922.5), ALL_SF, 125, (922.1, 922.3, 922.5, 921.9), 125),
}

NWKID_BITS = (6, 6, 9, 11, 12, 13, 15, 17)          # by NetID type
PRIVATE = "private or experimental"
OPERATORS = {
    0x000000: PRIVATE, 0x000001: PRIVATE, 0x000002: "Actility", 0x000003: "Proximus", 0x000004: "Swisscom",
    0x000007: "Bouygues Telecom", 0x000008: "Orbiwise", 0x000009: "Senet", 0x00000A: "KPN", 0x00000B: "EveryNet",
    0x00000D: "SK Telecom", 0x00000E: "SagemCom", 0x00000F: "Orange", 0x000010: "A2A Smart City", 0x000012: "Kerlink",
    0x000013: "The Things Network", 0x000015: "Cisco Systems", 0x000017: "MultiTech Systems", 0x000018: "Loriot",
    0x000019: "NNNCo", 0x00001F: "Axatel", 0x000022: "Comcast", 0x000023: "Ventia", 0x000030: "SoftBank",
    0x000035: "Tencent", 0x000036: "Netze BW", 0x000037: "Tektelic", 0x000038: "Charter Communications",
    0x000039: "Amazon",
    0x600001: "Digita", 0x600002: "Netmore", 0x600003: "QuaeNet", 0x600004: "eleven-x", 0x600005: "IoT Network AS",
    0x600007: "EDF", 0x600008: "Unidata", 0x60000A: "Öresundskraft", 0x60000E: "Spark", 0x600010: "Senet",
    0x600013: "Actility", 0x600014: "Kerlink", 0x600016: "Cisco", 0x600017: "Schneider Electric",
    0x600018: "Minol ZENNER Connect", 0x60001A: "NEC", 0x60001B: "Tencent", 0x60001C: "MachineQ/Comcast",
    0x60001D: "NTT", 0x60001F: "KPN", 0x600020: "Spectrum", 0x600021: "Microshare", 0x600024: "Netze BW",
    0x600025: "Tektelic", 0x600027: "Birdz", 0x600028: "Charter Communications", 0x600029: "Machines Talk",
    0x60002A: "Neptune Technology Group", 0x60002B: "Amazon", 0x60002C: "myDevices",
    0x60002D: "Decentralized Wireless Foundation", 0x60002E: "Eutelsat",
    0xC00002: "ResIOT", 0xC00003: "SYSDEV", 0xC00005: "Macnica", 0xC00008: "Definium Technologies", 0xC0000A: "SenseWay",
    0xC0000B: "3S", 0xC0000D: "Packetworx", 0xC0000F: "Antenna Hungaria", 0xC00012: "Netmore", 0xC00013: "Lyse",
    0xC00014: "VTC Digicom", 0xC00015: "Machines Talk", 0xC00016: "Schneider Electric", 0xC00017: "Connexin",
    0xC00018: "Minol ZENNER Connect", 0xC00019: "Telekom Srbija", 0xC0001A: "REQUEA", 0xC0001B: "Sensor Network Services",
    0xC0001D: "Boston Networks", 0xC0001F: "mcf88", 0xC00020: "NEC", 0xC00021: "Hiber", 0xC00024: "NTT",
    0xC00025: "ICFOSS", 0xC00028: "Lacuna Space", 0xC00029: "Andorra Telecom", 0xC0002A: "Milesight",
    0xC0002B: "Grenoble Alps University", 0xC0002E: "Spectrum", 0xC0002F: "Afnic", 0xC00032: "Microshare",
    0xC00033: "HEIG-VD", 0xC00037: "Alperia Fiber", 0xC00038: "First Snow", 0xC00039: "Acklio", 0xC0003B: "Meshed",
    0xC0003C: "Birdz", 0xC0003D: "Arthur D Riley", 0xC0003E: "Komro", 0xC0003F: "RSAWEB",
    0xC00040: "Ceske Radiokomunikace", 0xC00041: "CM Systems", 0xC00042: "Melita.io", 0xC00043: "PROESYS",
    0xC00044: "MeWe", 0xC00045: "Alpha-Omega Technology", 0xC00046: "Mayflower Smart Control",
    0xC00047: "VEGA Grieshaber", 0xC00048: "Afghan Wireless", 0xC00049: "API-K", 0xC0004A: "Decstream",
    0xC0004B: "Nova Track", 0xC0004C: "IMT Atlantique", 0xC0004D: "Machines Talk", 0xC0004E: "Yosensi",
    0xC0004F: "The IoT Solutions", 0xC00050: "Neptune Technology Group", 0xC00051: "myDevices",
    0xC00052: "Savoie Mont Blanc University", 0xC00053: "Decentralized Wireless Foundation", 0xC00054: "X-Telia",
    0xC00055: "Deviceroy", 0xC00056: "Eutelsat", 0xC00057: "Dingtek", 0xC00058: "The Things Network Foundation",
    0xC00059: "Quandify", 0xC0005A: "Hutchison Drei Austria", 0xC0005B: "Agrology", 0xC0005C: "mHascaro",
    0xE00020: "Techtenna", 0xE00030: "LNX Solutions", 0xE00040: "Cometa",
}


def net_id(dev_addr):
    """The NetID a device address points to, or None for an address outside the scheme. The address holds only the
    low bits of the longer NetIDs (types 3 to 7), so for those it is the likeliest one, not the only one."""
    kind = 0
    while kind < 8 and dev_addr >> (31 - kind) & 1:
        kind += 1
    if kind == 8:
        return None
    bits = NWKID_BITS[kind]
    return kind << 21 | (dev_addr >> (31 - kind - bits)) & ((1 << bits) - 1)


def operator(dev_addr):
    found = net_id(dev_addr)
    return "" if found is None else OPERATORS.get(found, "")


def decode(raw, crc=True):
    """What the open header says, or None when this is not a LoRaWAN frame. `crc` is whether the frame carried a radio
    CRC: devices must send one, and networks send none, so a downlink is marked as not checked."""
    raw = bytes(raw)
    if len(raw) < 5 or raw[0] & 0x1F:               # the reserved bits and the version are zero in every frame so far
        return None
    kind = raw[0] >> 5
    out = {"kind": KINDS[kind], "size": len(raw), "checked": bool(crc)}
    if kind in (0, 2, 4, 6) and not crc:
        return None
    if kind == 0:
        if len(raw) != 23:
            return None
        return {**out, "dev_eui": raw[16:8:-1].hex().upper()}
    if kind == 1:
        return out if len(raw) in (17, 33) else None
    if kind == 6:
        return out if len(raw) in (19, 24) else None
    if kind == 7:
        return out
    options = raw[5] & 0x0F if len(raw) > 5 else 0
    body = len(raw) - 12 - options                  # after the 8 bytes of header, before the 4 of check code
    if body < 0:
        return None
    addr = int.from_bytes(raw[1:5], "little")
    found, up = net_id(addr), kind in (2, 4)
    flags = [name for bit, name in ((0x80, "ADR"), (0x40, "ADR ack wanted" if up else ""), (0x20, "ACK"),
                                    (0x10, "class B" if up else "more waiting")) if name and raw[5] & bit]
    return {**out, "dev_addr": f"{addr:08X}", "net_id": "" if found is None else f"{found:06X}",
            "operator": operator(addr), "counter": int.from_bytes(raw[6:8], "little"),
            "port": raw[8 + options] if body else None, "flags": flags, "payload": max(0, body - 1)}


def plan(region, down=False, channel="first", sf="all"):
    """[(MHz, SF, kHz)] to listen on in turn. Raises ValueError for a choice the region does not have."""
    if region not in REGIONS:
        raise ValueError(f"no such region: {region}")
    _, up_mhz, up_sf, up_khz, down_mhz, down_khz = REGIONS[region]
    channels, factors, khz = (down_mhz, ALL_SF, down_khz) if down else (up_mhz, up_sf, up_khz)
    if channel == "first":
        channels = channels[:1]
    elif channel != "all":
        channels = [mhz for mhz in channels if abs(mhz - float(channel)) < 0.0005]
    if sf != "all":
        factors = [n for n in factors if n == int(sf)]
    if not channels or not factors:
        raise ValueError("that channel or spreading factor is not one this region uses")
    return [(mhz, n, khz) for n in factors for mhz in channels]


def coverage(slots):
    """The limit, in words."""
    mhz, sf = len({s[0] for s in slots}), len({s[1] for s in slots})
    if len(slots) == 1:
        return "One radio hears one channel at one spreading factor. Everything else is missed."
    return (f"One radio hears one channel at one spreading factor at a time. It takes turns over {mhz} channel"
            f"{'s' * (mhz > 1)} and {sf} spreading factor{'s' * (sf > 1)}, so each gets 1 part in {len(slots)} of the time.")


def frame_line(frame):
    """One heard frame as a line."""
    words = [frame.get("time", ""), f"{frame['mhz']:g} MHz SF{frame['sf']}", f"{frame['rssi']:g} dBm {frame['snr']:+g} dB",
             frame["kind"]]
    if "dev_eui" in frame:
        words.append(f"DevEUI {frame['dev_eui']}")
    if "dev_addr" in frame:
        words += [frame["dev_addr"], frame["operator"] or f"NetID {frame['net_id'] or 'none'}", f"count {frame['counter']}",
                  "no port" if frame["port"] is None else f"port {frame['port']}", *frame["flags"]]
    words.append(f"{frame['size']} bytes" + ("" if frame["checked"] else ", no CRC to check"))
    return "  ".join(w for w in words if w)


class Log:
    """What has been heard this time. In memory only."""

    def __init__(self):
        self.frames = collections.deque(maxlen=RECENT)
        self.devices, self.joiners = {}, collections.Counter()
        self.heard = self.bad = self.other = self.joins = 0

    def add(self, frame):
        self.heard += 1
        self.frames.append(frame)
        if "dev_eui" in frame:
            self.joins += 1
            if frame["dev_eui"] in self.joiners or len(self.joiners) < MOST_DEVICES:
                self.joiners[frame["dev_eui"]] += 1
        addr = frame.get("dev_addr")
        if addr and (addr in self.devices or len(self.devices) < MOST_DEVICES):
            row = self.devices.setdefault(addr, {"dev_addr": addr, "net_id": frame["net_id"],
                                                 "operator": frame["operator"], "frames": 0})
            row["frames"] += 1
            row.update({key: frame[key] for key in ("counter", "port", "mhz", "sf", "rssi", "snr", "time") if key in frame})

    def summary(self):
        return (f"{self.heard} frame{'s' * (self.heard != 1)}, {len(self.devices)} device address"
                f"{'es' * (len(self.devices) != 1)}, {self.joins} join request{'s' * (self.joins != 1)}, "
                f"{self.bad} damaged, {self.other} not LoRaWAN")

    def export(self, with_deveui=False):
        """For a file or a script. DevEUIs are a device's permanent identity, so they are left out unless asked for."""
        frames = [f if with_deveui else {k: v for k, v in f.items() if k != "dev_eui"} for f in self.frames]
        return {"frames_heard": self.heard, "damaged": self.bad, "not_lorawan": self.other, "join_requests": self.joins,
                "joining_devices": len(self.joiners), "devices": list(self.devices.values()), "frames": frames}
