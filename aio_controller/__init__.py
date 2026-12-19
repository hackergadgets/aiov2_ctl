"""Source modules for the standalone aiov2_ctl command."""
from pathlib import Path

CONTROLLER_PATH = str(Path(__file__).resolve().parent.parent / "aiov2_ctl.py")


def asset(name):
    return (Path(__file__).parent / "assets" / name).read_text(encoding="utf-8")
