"""Standard-library helpers for the headless command interfaces."""

import math


EXIT_USAGE = 2
HELP_FLAGS = ("-h", "--help")


def usage_text(syntax, description, options=(), *, json_output=True):
    """Build a command help block with a common layout."""
    lines = ["Usage: aiov2_ctl " + syntax, "", description, "", "Options:"]
    lines.extend("  %-24s %s" % (flag, detail) for flag, detail in options)
    if json_output:
        lines.append("  %-24s %s" % ("--json", "Print results as JSON."))
    lines.append("  %-24s %s" % ("-h, --help", "Show this help and exit."))
    return "\n".join(lines)


def argument_error(message, emit):
    """Report an invalid invocation on one line."""
    emit("Error: %s (see --help for usage)" % " ".join(str(message).splitlines()))
    return EXIT_USAGE


def take_flag(args, name):
    return name in args, [arg for arg in args if arg != name]


def take_seconds(args, error):
    """Extract one duration, accepting both --seconds N and --seconds=N."""
    rest = list(args)
    for index, arg in enumerate(rest):
        if arg == "--seconds":
            if index + 1 == len(rest) or rest[index + 1].startswith("--"):
                raise error("--seconds needs a value")
            return rest[index + 1], rest[:index] + rest[index + 2:]
        if arg.startswith("--seconds="):
            return arg.split("=", 1)[1], rest[:index] + rest[index + 1:]
    return None, rest


def parse_seconds(text, default, error, *, whole=False, minimum=0, maximum=None,
                  inclusive_minimum=True):
    """Validate a duration while retaining each command's existing limits."""
    if text is None:
        return default
    try:
        value = int(text) if whole else float(text)
    except (TypeError, ValueError):
        raise error("--seconds must be a %snumber of seconds" % ("whole " if whole else ""))
    if ((not whole and not math.isfinite(value)) or value < minimum
            or (not inclusive_minimum and value == minimum)
            or (maximum is not None and value > maximum)):
        raise error("--seconds out of range")
    return value
