"""`aiov2_ctl --receivers`: list the RTL-SDR receivers, choose one, and say what is on its antenna lead.

Only reads USB and saves settings. It opens no receiver and switches no power."""
import json

from . import cli_common, dongles

USAGE = "--receivers [--use NAME|auto] [--converter NAME off|ham-it-up|nano|MHZ] [--json]"
EXAMPLES = "NAME is any part of a receiver's name, such as nesdr or on-board."


def find(text):
    """The key for part of a name. ValueError when it fits none or several."""
    want = text.strip().lower()
    known = dongles.known()
    hits = [key for key, name, _here in known if want in (key.lower(), name.lower())] or [
        key for key, name, _here in known if want and (want in name.lower() or want in key.lower())]
    if len(hits) != 1:
        raise ValueError(f"{text!r} fits {'no receiver' if not hits else 'more than one receiver'}. "
                         "Run --receivers to see them")
    return hits[0]


def rows():
    from . import sdr
    using = dongles.active_key()
    out = []
    for key, name, here in dongles.known():
        mhz = dongles.upconverter(key)
        out.append({"key": key, "name": name, "connected": here, "in_use": key == using,
                    "upconverter_mhz": sdr.saved_upconverter_mhz() if mhz is None else mhz,
                    "bias_allowed": not dongles.bias_problem(key, sdr.saved_upconverter_mhz() if mhz is None else mhz)})
    return out


def text(found):
    lines = []
    for r in found:
        notes = ["connected" if r["connected"] else "not found"]
        if r["upconverter_mhz"]:
            notes.append(f"converter +{r['upconverter_mhz']:g} MHz")
        lines.append(("* " if r["in_use"] else "  ") + r["name"] + ": " + ", ".join(notes))
    return "\n".join(lines + ["* is the one in use." if any(r["in_use"] for r in found) else "None in use."])


def main(argv, out=print):
    args, as_json = list(argv)[1:], False
    if any(a in cli_common.HELP_FLAGS for a in args):
        out(cli_common.usage_text(USAGE, "List and choose the RTL-SDR receivers.", [("NAME", EXAMPLES)]))
        return 0
    use = converter = None
    try:
        while args:
            word = args.pop(0)
            if word == "--json":
                as_json = True
            elif word == "--use" and args:
                name = args.pop(0)
                use = (None if name.lower() == "auto" else find(name),)
            elif word == "--converter" and len(args) >= 2:
                from .sdr import parse_upconverter_arg
                key, value = find(args.pop(0)), args.pop(0)
                nano = value.lower() == "nano"
                mhz = 125.0 if nano else parse_upconverter_arg(value)
                if mhz is None:
                    raise ValueError("the converter is off, ham-it-up, nano or a number of MHz")
                converter = (key, mhz, nano or mhz not in (0.0, 125.0))
            else:
                raise ValueError(f"cannot use {word!r}. {USAGE}")
    except ValueError as exc:
        return cli_common.argument_error(exc, out)
    if use is not None:
        dongles.save_choice(use[0])
    if converter is not None:
        dongles.save_profile(converter[0], upconverter_mhz=converter[1], bias_ok=converter[2])
    found = rows()
    out(json.dumps(found) if as_json else text(found))
    return 0
