"""Source modules for the standalone aiov2_ctl command."""
import sys
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit("AIO v2 Controller requires Python 3.11 or later.")

CONTROLLER_PATH = str(Path(__file__).resolve().parent.parent / "aiov2_ctl.py")


def asset(name: str | Path) -> str:
    return (Path(__file__).parent / "assets" / name).read_text(encoding="utf-8")
