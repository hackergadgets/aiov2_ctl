"""Refresh or verify the IGA runtime snapshot from an inspected local Git checkout."""
import argparse
import re
import subprocess
from pathlib import Path

FILES = ("LICENSE", "iga_browser/__init__.py", "iga_browser/browser.py", "iga_browser/tor_browser.py")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("revision")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        parser.error("revision must be a full lowercase Git commit SHA")
    vendor = Path(__file__).resolve().parents[1] / "vendor" / "iga"
    command = ["git", "-C", str(args.checkout)]
    commit = subprocess.check_output([*command, "rev-parse", "--verify", args.revision + "^{commit}"],
                                     text=True).strip()
    if commit != args.revision:
        parser.error("revision must identify the commit itself")
    content = {name: subprocess.check_output([*command, "show", f"{commit}:{name}"]) for name in FILES}
    content["REVISION"] = (commit + "\n").encode()
    if args.check:
        different = [name for name, expected in content.items()
                     if not (vendor / name).is_file() or (vendor / name).read_bytes() != expected]
        if different:
            parser.exit(1, "Snapshot differs: " + ", ".join(different) + "\n")
        return
    for name, data in content.items():
        path = vendor / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


if __name__ == "__main__":
    main()
