"""The channels worth knowing in the UK, and who may transmit on each. Reference only: nothing here keys a radio.

PMR446, marine channel 16 and the air emergency frequency are read from the band plan. The band plan holds no CB
channels or amateur calling frequencies, so those are listed here from the published tables:

  CB          Ofcom OfW 364, Citizens' Band Radio equipment, table 1 (frequencies), section 2 (modes and power)
              and section 3 (channel 9 for emergencies, 14 for calling, 19 for mobile use)
  Amateur     the RSGB band plan pages for 50, 70, 144 and 432 MHz
Who may transmit:
  PMR446      Ofcom, Analogue and Digital PMR446 information sheet
  Marine      Ofcom OfW 168a, guidance notes for ship radio licensing, section 7
  Air         Ofcom, aeronautical licence products
  Listening   Ofcom, Radio spectrum and the law; Wireless Telegraphy Act 2006, section 48
"""
from collections import namedtuple

Channel = namedtuple("Channel", "group name hz mode who detail source open_listening")

HOBBY = "Hobby radio: Ofcom counts it as open to listen to."
CARE = ("Take care: Ofcom's guidance keeps scanners to broadcasts and hobby radio, and listening in on messages "
        "not meant for you can be an offence.")

_PMR_WHO = "Anyone, no licence"
_PMR_DETAIL = "Only with a PMR446 handset that meets Ofcom's rules, 0.5 W ERP at most."
_CB_WHO = "Anyone, no licence"
_CB_UK = "Only with CB equipment that meets Ofcom's rules. FM or PM, 4 W at most."
_CB_EU = ("Only with CB equipment that meets Ofcom's rules. This channel is also used across Europe. "
          "FM, AM or SSB, 4 W at most on FM.")
_HAM_WHO = "Licensed radio amateurs"
_HAM_DETAIL = "An Ofcom amateur radio licence is needed to transmit."
_SEA_WHO = "Licensed ship radio"
_SEA_DETAIL = ("Distress, safety and calling. It needs an Ofcom ship radio licence, and an operator who holds the "
               "certificate or is directly supervised by someone who does.")
_AIR_WHO = "Licensed aeronautical radio"
_AIR_DETAIL = "The air emergency frequency. Using it needs an Ofcom aeronautical radio licence."
_OFCOM_CB, _RSGB = "Ofcom OfW 364", "RSGB band plan"

_CB = (
    ("CB UK channel 9, emergencies", 27_681_250, _CB_UK),
    ("CB UK channel 14, calling", 27_731_250, _CB_UK),
    ("CB UK channel 19, mobile", 27_781_250, _CB_UK),
    ("CB CEPT channel 9, emergencies", 27_065_000, _CB_EU),
    ("CB CEPT channel 14, calling", 27_125_000, _CB_EU),
    ("CB CEPT channel 19, mobile", 27_185_000, _CB_EU),
)
_HAM = (
    ("2 m FM calling", 145_500_000, "NFM"),
    ("70 cm FM calling", 433_500_000, "NFM"),
    ("2 m SSB centre of activity", 144_300_000, "USB"),
    ("6 m FM calling", 51_510_000, "NFM"),
    ("4 m AM calling", 70_260_000, "AM"),
)
MARINE_16, AIR_EMERGENCY = 156_800_000, 121_500_000


def _from_plan(plan, kind, wanted=None):
    """The band plan's channels of one kind, or only the one on `wanted` Hz, each with its source."""
    for band in (plan or {}).get("bands", []):
        if band.get("kind") == kind:
            for channel in band.get("channels", []):
                if wanted is None or abs(channel["freq"] - wanted) < 1:
                    yield channel["name"], int(round(channel["freq"])), f"Band plan: {band.get('source', '')}"


def reference(plan, fallback=None):
    """Every channel in reading order. `plan` is the band plan in use; `fallback` is the shipped one, asked when a
    plan someone has edited no longer lists the channel."""
    def look(kind, wanted=None):
        return list(_from_plan(plan, kind, wanted)) or list(_from_plan(fallback, kind, wanted))

    out = [Channel("PMR446", name, hz, "NFM", _PMR_WHO, _PMR_DETAIL, source, False)
           for name, hz, source in look("pmr")]
    out += [Channel("CB", name, hz, "NFM", _CB_WHO, detail, _OFCOM_CB, True) for name, hz, detail in _CB]
    out += [Channel("Marine", "Marine channel 16", hz, "NFM", _SEA_WHO, _SEA_DETAIL, source, False)
            for _, hz, source in look("marine", MARINE_16)[:1]]
    out += [Channel("Amateur", name, hz, mode, _HAM_WHO, _HAM_DETAIL, _RSGB, True) for name, hz, mode in _HAM]
    out += [Channel("Air", "Air emergency 121.5 MHz", hz, "AM", _AIR_WHO, _AIR_DETAIL, source, False)
            for _, hz, source in look("airband", AIR_EMERGENCY)[:1]]
    return out


def mhz_text(hz):
    whole, _, part = f"{hz / 1e6:.6f}".partition(".")
    return f"{whole}.{part.rstrip('0').ljust(3, '0')}"


def describe(channel):
    """The line under the list: the full rule, whether it is open to listen to, and where it came from."""
    return (f"{channel.name}. To transmit: {channel.who[0].lower()}{channel.who[1:]}. {channel.detail} "
            f"{HOBBY if channel.open_listening else CARE} Source: {channel.source}.")
