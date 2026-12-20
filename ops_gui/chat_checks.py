"""Two fixed, read-only desktop checks for the isolated chat worker."""
import json
import re
import subprocess
import sys

COMMANDS = {
    "kernel": ("/usr/bin/uname", "-srm"),
    "connectivity": ("/usr/bin/nmcli", "-t", "-f", "STATE,CONNECTIVITY", "general", "status"),
}
_STATES = {"unknown", "asleep", "disconnected", "disconnecting", "connecting", "connected",
           "connected (local only)", "connected (site only)"}
_CONNECTIVITY = {"unknown", "none", "portal", "limited", "full"}


def parse_result(key: str, raw: bytes) -> str:
    """Only a single recognised C-locale reading can leave the helper."""
    if not isinstance(raw, bytes) or len(raw) > 160:
        raise ValueError("Invalid check output")
    line = raw.removesuffix(b"\n").decode("ascii")
    if key == "kernel" and re.fullmatch(r"Linux [0-9][a-zA-Z0-9._+~-]{0,63} [a-zA-Z0-9_+-]{1,64}", line):
        return line
    if key == "connectivity":
        state, _, connectivity = line.partition(":")
        if state in _STATES and connectivity in _CONNECTIVITY:
            return f"Network {state}, cached connectivity {connectivity}"
    raise ValueError("Unrecognised check output")


def main(args: list[str]) -> int:
    if len(args) != 1 or args[0] not in COMMANDS:
        return 2
    key = args[0]
    try:
        result = subprocess.run(
            COMMANDS[key], check=True, timeout=3,
            env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        reading = parse_result(key, result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return 1
    print(json.dumps(reading))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
