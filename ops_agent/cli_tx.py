# SPDX-License-Identifier: MIT
"""Headless transmit commands for the aiov2_ctl CLI: the gated TX path with no Qt.

This is the one command that keys a radio, and it is receive-first by default: a dry run
(a preview that opens nothing) is what runs unless an explicit --yes is given, and --dry-run
always wins when both are present. Every mode here hands its built samples to the ONE gated
path, ops_agent/txguard.send, through the already tested backends; nothing in this file keys a
radio without that gate and nothing re-derives the rails:

* ops_agent.txguard: the band typo guard, the time/byte/sample-rate caps, the band-edge reach,
  the callsign gate for amateur frequencies, the single-target rule and broadcast refusal, the
  one-transmission-at-a-time lock (so a contended transmitter fails closed with a plain refusal),
  the low default gain, and the on-kit audit log. Its fm_iq / fsk_iq / afsk_audio are the shared
  modulators behind the plain fm, fsk and afsk modes.
* ops_agent.rdstx.send for an FM-band RDS station (the one audited broadcast exception).
* ops_agent.signalling for selective call, DTMF, POCSAG pagers and MDC-1200.
* ops_agent.remotes_tx for Security+ 1.0, KeeLoq and the named-device (TouchTunes) frames.

No Qt is imported anywhere on this path. There is no transmit-capable radio on this kit yet, so a
real send refuses through txguard and says so in plain words; a dry run validates and logs the
intent. When numpy or an external tool is missing the backend reports it as plain text, which this
surfaces as a one-line error rather than a stack trace. Commands that return data take --json.

The pure parts (argument parsing and output formatting) are plain functions, tested with the
backends faked. main() takes its backend loader as an injectable argument so the whole dispatch
runs in a test with no radio and no Qt.
"""

import json

from . import cli_common


MODES = ("fm", "fsk", "afsk", "rds", "signalling", "remote")

AUDIO_RATE = 48000              # the audio rate the fm and afsk modes build at, before fm_iq
FM_TONE_DEFAULT_HZ = 1000.0
FM_SECONDS_DEFAULT = 2.0
FM_DEV_DEFAULT_HZ = 5000.0
FSK_BAUD_DEFAULT = 1200.0
FSK_DEV_DEFAULT_HZ = 2500.0
AFSK_BAUD_DEFAULT = 1200.0
AFSK_DEV_DEFAULT_HZ = 3000.0


class CliError(Exception):
    """A plain, user-facing failure: printed as one line, no traceback."""


# ---- argument parsing (pure) ---------------------------------------------------------------------

_take_flag = cli_common.take_flag


def _take_value(args, name):
    """Remove `name VALUE`; return (value or None, remaining args). Raises CliError on a missing value."""
    out = list(args)
    if name not in out:
        return None, out
    i = out.index(name)
    if i + 1 >= len(out):
        raise CliError(f"{name} needs a value")
    value = out[i + 1]
    del out[i:i + 2]
    return value, out


def _as_mhz(text):
    try:
        mhz = float(text)
    except (TypeError, ValueError):
        raise CliError(f"not a frequency in MHz: {text}")
    if not 0.0 < mhz < 6000.0:
        raise CliError(f"frequency out of range: {text} MHz")
    return mhz


def _as_float(text, label, lo=None, hi=None):
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise CliError(f"not a number for {label}: {text}")
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        raise CliError(f"{label} out of range: {text}")
    return value


def _as_int(text, label, lo=None, hi=None):
    try:
        value = int(str(text), 0)             # 0 lets a hex PI or serial (0x1234) through
    except (TypeError, ValueError):
        raise CliError(f"not a whole number for {label}: {text}")
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        raise CliError(f"{label} out of range: {text}")
    return value


def _bits_or_die(text):
    if not text:
        raise CliError("--bits needs a string of 0s and 1s")
    if set(text) - {"0", "1"}:
        raise CliError("--bits is a string of 0s and 1s only")
    return text


def _common(args):
    """Pull the flags every mode shares. Returns (base dict, remaining args).

    dry_run is the default: a real transmission needs an explicit --yes, and --dry-run always wins
    when both are given, so the receive-first stance cannot be lost to a stray flag.
    """
    as_json, rest = _take_flag(args, "--json")
    dry, rest = _take_flag(rest, "--dry-run")
    yes, rest = _take_flag(rest, "--yes")
    callsign, rest = _take_value(rest, "--callsign")
    gain, rest = _take_value(rest, "--gain")
    base = {"json": as_json, "dry_run": dry or not yes, "yes": yes, "asked_dry": dry,
            "callsign": (callsign or None), "gain": (gain if gain not in ("", None) else None)}
    return base, rest


def _no_junk(rest):
    if rest:
        raise CliError(f"unexpected argument: {rest[0]}")


def parse_fm(args):
    base, rest = _common(args)
    mhz_text, rest = _take_value(rest, "--mhz")
    target, rest = _take_value(rest, "--target")
    tone_text, rest = _take_value(rest, "--tone")
    secs_text, rest = cli_common.take_seconds(rest, CliError)
    dev_text, rest = _take_value(rest, "--dev")
    _no_junk(rest)
    if mhz_text is None:
        raise CliError("--transmit fm needs --mhz F")
    if not target:
        raise CliError("--transmit fm needs --target NAME (a send names one recipient)")
    base.update(mhz=_as_mhz(mhz_text), target=target,
                tone=_as_float(tone_text, "--tone", lo=0.0) if tone_text else FM_TONE_DEFAULT_HZ,
                seconds=cli_common.parse_seconds(secs_text, FM_SECONDS_DEFAULT, CliError),
                dev=_as_float(dev_text, "--dev", lo=0.0) if dev_text else FM_DEV_DEFAULT_HZ)
    return base


def parse_fsk(args):
    base, rest = _common(args)
    mhz_text, rest = _take_value(rest, "--mhz")
    target, rest = _take_value(rest, "--target")
    bits, rest = _take_value(rest, "--bits")
    baud_text, rest = _take_value(rest, "--baud")
    dev_text, rest = _take_value(rest, "--dev")
    _no_junk(rest)
    if mhz_text is None:
        raise CliError("--transmit fsk needs --mhz F")
    if not target:
        raise CliError("--transmit fsk needs --target NAME")
    base.update(mhz=_as_mhz(mhz_text), target=target, bits=_bits_or_die(bits),
                baud=_as_float(baud_text, "--baud", lo=0.0) if baud_text else FSK_BAUD_DEFAULT,
                dev=_as_float(dev_text, "--dev", lo=0.0) if dev_text else FSK_DEV_DEFAULT_HZ)
    return base


def parse_afsk(args):
    base, rest = _common(args)
    mhz_text, rest = _take_value(rest, "--mhz")
    target, rest = _take_value(rest, "--target")
    bits, rest = _take_value(rest, "--bits")
    baud_text, rest = _take_value(rest, "--baud")
    dev_text, rest = _take_value(rest, "--dev")
    _no_junk(rest)
    if mhz_text is None:
        raise CliError("--transmit afsk needs --mhz F")
    if not target:
        raise CliError("--transmit afsk needs --target NAME")
    base.update(mhz=_as_mhz(mhz_text), target=target, bits=_bits_or_die(bits),
                baud=_as_float(baud_text, "--baud", lo=0.0) if baud_text else AFSK_BAUD_DEFAULT,
                dev=_as_float(dev_text, "--dev", lo=0.0) if dev_text else AFSK_DEV_DEFAULT_HZ)
    return base


def parse_rds(args):
    base, rest = _common(args)
    mhz_text, rest = _take_value(rest, "--mhz")
    pi_text, rest = _take_value(rest, "--pi")
    ps, rest = _take_value(rest, "--ps")
    rt, rest = _take_value(rest, "--rt")
    pty_text, rest = _take_value(rest, "--pty")
    tone_text, rest = _take_value(rest, "--tone")
    secs_text, rest = cli_common.take_seconds(rest, CliError)
    _no_junk(rest)
    if mhz_text is None or pi_text is None or not ps:
        raise CliError("--transmit rds needs --mhz F, --pi CODE and --ps NAME")
    base.update(mhz=_as_mhz(mhz_text), pi=_as_int(pi_text, "--pi", lo=0, hi=0xFFFF),
                ps=ps, rt=(rt or ""),
                pty=_as_int(pty_text, "--pty", lo=0, hi=31) if pty_text else 0,
                tone=_as_float(tone_text, "--tone", lo=0.0) if tone_text else None,
                seconds=cli_common.parse_seconds(secs_text, None, CliError))
    return base


def parse_signalling(args):
    base, rest = _common(args)
    mhz_text, rest = _take_value(rest, "--mhz")
    selcall, rest = _take_value(rest, "--selcall")
    digits, rest = _take_value(rest, "--digits")
    dtmf, rest = _take_value(rest, "--dtmf")
    pocsag_text, rest = _take_value(rest, "--pocsag")
    text, rest = _take_value(rest, "--text")
    baud_text, rest = _take_value(rest, "--baud")
    func_text, rest = _take_value(rest, "--func")
    mdc_text, rest = _take_value(rest, "--mdc")
    op_text, rest = _take_value(rest, "--op")
    arg_text, rest = _take_value(rest, "--arg")
    _no_junk(rest)
    if mhz_text is None:
        raise CliError("--transmit signalling needs --mhz F")
    chosen = [p for p in (("selcall", selcall), ("dtmf", dtmf),
                          ("pocsag", pocsag_text), ("mdc", mdc_text)) if p[1] is not None]
    if len(chosen) != 1:
        raise CliError("--transmit signalling needs exactly one of --selcall, --dtmf, --pocsag or --mdc")
    base.update(mhz=_as_mhz(mhz_text))
    kind = chosen[0][0]
    base["protocol"] = kind
    if kind == "selcall":
        if not digits:
            raise CliError("--selcall STD needs --digits D")
        base.update(standard=selcall, digits=digits)
    elif kind == "dtmf":
        base.update(keys=dtmf)
    elif kind == "pocsag":
        base.update(ric=_as_int(pocsag_text, "--pocsag (address)", lo=0),
                    text=(text if text is not None else None),
                    digits=(digits if digits is not None else None),
                    baud=_as_int(baud_text, "--baud") if baud_text else 1200,
                    func=_as_int(func_text, "--func", lo=0, hi=3) if func_text else 3)
    else:
        base.update(unit=_as_int(mdc_text, "--mdc (unit)", lo=0, hi=0xFFFF),
                    op=_as_int(op_text, "--op", lo=0, hi=0xFF) if op_text else 0x01,
                    arg=_as_int(arg_text, "--arg", lo=0, hi=0xFF) if arg_text else 0x80)
    return base


def parse_remote(args):
    base, rest = _common(args)
    mhz_text, rest = _take_value(rest, "--mhz")
    secplus, rest = _take_value(rest, "--secplus")
    counter_text, rest = _take_value(rest, "--counter")
    keeloq, rest = _take_flag(rest, "--keeloq")
    serial_text, rest = _take_value(rest, "--serial")
    button_text, rest = _take_value(rest, "--button")
    hop_text, rest = _take_value(rest, "--hop")
    brand, rest = _take_value(rest, "--brand")
    pin_text, rest = _take_value(rest, "--pin")
    _no_junk(rest)
    chosen = [k for k, v in (("secplus", secplus is not None), ("keeloq", keeloq),
                            ("brand", brand is not None)) if v]
    if len(chosen) != 1:
        raise CliError("--transmit remote needs exactly one of --secplus, --keeloq or --brand")
    base.update(mhz=_as_mhz(mhz_text) if mhz_text else None)
    kind = chosen[0]
    base["kind"] = kind
    if kind == "secplus":
        if counter_text is None:
            raise CliError("--secplus FIXED needs --counter N")
        base.update(fixed=_as_int(secplus, "--secplus (fixed code)", lo=0),
                    counter=_as_int(counter_text, "--counter", lo=0))
    elif kind == "keeloq":
        if serial_text is None or button_text is None or hop_text is None:
            raise CliError("--keeloq needs --serial S, --button B and --hop H")
        base.update(serial=_as_int(serial_text, "--serial", lo=0),
                    button=_as_int(button_text, "--button", lo=0, hi=0xF),
                    hop=_as_int(hop_text, "--hop", lo=0))
    else:
        if not button_text:
            raise CliError("--brand BRAND needs --button WHICH")
        base.update(brand=brand, button=button_text,
                    pin=_as_int(pin_text, "--pin", lo=0, hi=255) if pin_text else 0)
    return base


_PARSERS = {"fm": parse_fm, "fsk": parse_fsk, "afsk": parse_afsk, "rds": parse_rds,
            "signalling": parse_signalling, "remote": parse_remote}


# ---- output formatting (pure) --------------------------------------------------------------------

def _decision(result):
    if result.get("dry_run"):
        return "dry run; previewed only, nothing was transmitted (add --yes to transmit)"
    if result.get("sent"):
        return "sent" + (" (stopped early)" if result.get("stopped") else "")
    return "not sent"


def format_result(opts, result):
    """The gate decision and the audit line, as two lines of plain text."""
    mhz = result.get("mhz")
    bits = ["Gate: %s" % opts["mode"]]
    if mhz is not None:
        bits.append("%.4f MHz" % mhz)
    if result.get("target"):
        bits.append("target %s" % result["target"])
    if result.get("callsign"):
        bits.append("callsign %s" % result["callsign"])
    gate = ", ".join(bits) + ": " + _decision(result)
    secs = result.get("secs")
    audit = "Audit: %s%s" % (opts["mode"], (", %.3f s" % secs) if secs is not None else "")
    if result.get("gain") is not None:
        audit += ", gain %g dB" % result["gain"]
    return gate + "\n" + audit


# ---- backend driving (hardware/modulators; kept thin and out of the pure tests) ------------------

def _load_backends():
    from . import txguard, txmodes, rdstx, remotes_tx, signalling
    return {"txguard": txguard, "txmodes": txmodes, "rdstx": rdstx, "remotes_tx": remotes_tx,
            "signalling": signalling, "errors": (txguard.Refused, remotes_tx.Unknown)}


def _tone_audio(np, hz, seconds, rate):
    n = max(1, int(round(float(seconds) * rate)))
    t = np.arange(n) / float(rate)
    return 0.8 * np.sin(2 * np.pi * float(hz) * t)


def run_fm(opts, be):
    tx = be["txguard"]
    np = tx._np()
    audio = _tone_audio(np, opts["tone"], opts["seconds"], AUDIO_RATE)
    samples = tx.fm_iq(audio, AUDIO_RATE, dev_hz=opts["dev"])
    return tx.send(samples, opts["mhz"], gain=opts["gain"], kind="fm",
                   detail="FM tone %g Hz" % opts["tone"], target=opts["target"],
                   callsign=opts["callsign"], dry_run=opts["dry_run"])


def run_fsk(opts, be):
    tx = be["txguard"]
    samples = tx.fsk_iq(opts["bits"], opts["baud"], opts["dev"])
    return tx.send(samples, opts["mhz"], gain=opts["gain"], kind="fsk",
                   detail="FSK %d bits at %g baud" % (len(opts["bits"]), opts["baud"]),
                   target=opts["target"], callsign=opts["callsign"], dry_run=opts["dry_run"])


def run_afsk(opts, be):
    tx = be["txguard"]
    audio = tx.afsk_audio(opts["bits"], baud=opts["baud"], rate=AUDIO_RATE)
    samples = tx.fm_iq(audio, AUDIO_RATE, dev_hz=opts["dev"])
    return tx.send(samples, opts["mhz"], gain=opts["gain"], kind="afsk",
                   detail="AFSK %d bits at %g baud" % (len(opts["bits"]), opts["baud"]),
                   target=opts["target"], callsign=opts["callsign"], dry_run=opts["dry_run"])


def run_rds(opts, be):
    kw = {"pi": opts["pi"], "ps": opts["ps"], "rt": opts["rt"], "pty": opts["pty"],
          "mhz": opts["mhz"], "gain": opts["gain"], "dry_run": opts["dry_run"]}
    if opts.get("tone") is not None:
        kw["tone_hz"] = opts["tone"]
    if opts.get("seconds") is not None:
        kw["secs"] = opts["seconds"]
    return be["rdstx"].send(**kw)


def run_signalling(opts, be):
    sig = be["signalling"]
    proto = opts["protocol"]
    common = {"mhz": opts["mhz"], "callsign": opts["callsign"], "dry_run": opts["dry_run"]}
    if proto == "selcall":
        return sig.selcall_send(opts["standard"], opts["digits"], **common)
    if proto == "dtmf":
        return sig.dtmf_send(opts["keys"], **common)
    if proto == "pocsag":
        return sig.pocsag_send(opts["ric"], func=opts["func"], text=opts["text"],
                               digits=opts["digits"], baud=opts["baud"], **common)
    return sig.mdc_send(opts["unit"], op=opts["op"], arg=opts["arg"], **common)


def run_remote(opts, be):
    rt = be["remotes_tx"]
    kind = opts["kind"]
    mhz = opts.get("mhz")
    extra = {} if mhz is None else {"mhz": mhz}
    if kind == "secplus":
        return rt.secplus_send(opts["fixed"], opts["counter"], gain=opts["gain"],
                               dry_run=opts["dry_run"], **extra)
    if kind == "keeloq":
        return rt.keeloq_send(opts["serial"], opts["button"], opts["hop"], gain=opts["gain"],
                              dry_run=opts["dry_run"], **extra)
    return rt.brand_send(opts["brand"], opts["button"], gain=opts["gain"],
                         dry_run=opts["dry_run"], pin=opts["pin"])


_RUNNERS = {"fm": run_fm, "fsk": run_fsk, "afsk": run_afsk, "rds": run_rds,
            "signalling": run_signalling, "remote": run_remote}


_MODE_HELP = {
    "fm": ("--mhz F --target NAME [--tone HZ] [--seconds N] [--dev HZ]", "FM tone."),
    "fsk": ("--mhz F --target NAME --bits BITS [--baud N] [--dev HZ]", "FSK bit sequence."),
    "afsk": ("--mhz F --target NAME --bits BITS [--baud N] [--dev HZ]", "AFSK bit sequence."),
    "rds": ("--mhz F --pi CODE --ps NAME [--rt TEXT] [--pty N] [--tone HZ] [--seconds N]",
            "FM RDS station."),
    "signalling": ("--mhz F (--selcall STD --digits D | --dtmf KEYS | "
                   "--pocsag RIC [--text TEXT] [--digits D] [--baud N] [--func N] | "
                   "--mdc UNIT [--op N] [--arg N])", "Selective call, DTMF, POCSAG or MDC-1200."),
    "remote": ("[--mhz F] (--secplus FIXED --counter N | "
               "--keeloq --serial S --button B --hop H | --brand BRAND --button WHICH [--pin N])",
               "Named remote-control frames."),
}


def _help(mode=None):
    shared = [("--callsign CS", "Callsign for amateur frequencies."),
              ("--gain G", "Request transmit gain."),
              ("--dry-run", "Preview and audit without transmitting (default)."),
              ("--yes", "Request transmission through the safety gate; --dry-run takes precedence.")]
    if mode is None:
        syntax = "--transmit MODE [mode options] [--json]"
        description = "Gated transmission. Dry run is the default. Modes:\n" + "\n".join(
            "  %-12s %s" % (name, detail) for name, (_, detail) in _MODE_HELP.items())
        description += "\nUse --transmit MODE --help for mode options."
    else:
        args, description = _MODE_HELP[mode]
        syntax = "--transmit " + mode + " " + args + " [--callsign CS] [--gain G] [--dry-run] [--yes] [--json]"
    return cli_common.usage_text(syntax, description, shared)


def main(argv, load_backends=_load_backends, out=print, err=None):
    """Run one transmit command. argv[0] is the mode (fm, fsk, afsk, rds, signalling, remote).

    A dry run is the default; a real transmission needs --yes and --dry-run always wins. Returns a
    process exit code. load_backends is injectable so the whole dispatch runs in a test with the
    backends faked and no radio.
    """
    argv = list(argv)
    emit = err or (lambda msg: print(msg))
    if argv and argv[0] in cli_common.HELP_FLAGS:
        out(_help())
        return 0
    if not argv or argv[0] not in MODES:
        return cli_common.argument_error("choose transmit mode " + ", ".join(MODES), emit)
    if any(arg in cli_common.HELP_FLAGS for arg in argv[1:]):
        out(_help(argv[0]))
        return 0
    mode = argv[0]
    try:
        opts = _PARSERS[mode](argv[1:])
    except CliError as exc:
        return cli_common.argument_error(exc, emit)
    opts["mode"] = mode
    be = load_backends()
    try:
        result = _RUNNERS[mode](opts, be)
    except be["errors"] as exc:
        emit(str(exc))                 # a gate refusal or a missing device/tool, in plain words
        return 1
    except CliError as exc:
        emit(str(exc))
        return 1
    if opts.get("json"):
        out(json.dumps(dict(result, mode=mode), sort_keys=True, default=str))
    else:
        out(format_result(opts, result))
    return 0
