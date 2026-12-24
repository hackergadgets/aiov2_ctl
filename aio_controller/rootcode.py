"""The app's code that root may load: a root-owned copy, never the person's own checkout."""
import os
import shutil
import stat
import sys
from collections.abc import Iterable
from pathlib import Path


# Some commands run as root without a password. Loading the app's modules from the checkout there would let anything
# that can edit a file of the person's become root. The installer puts these files here, and root loads only them.
ROOT_CODE_DIR = "/usr/local/lib/aiov2_ctl"
ROOT_CODE_PACKAGES = ("ops_gui", "ops_agent")
ROOT_CODE_FILES = (
    "ops_gui/assess.py", "ops_gui/assess_drilldown.py", "ops_gui/keyboard_fw.py", "ops_gui/registry.py",
    "ops_gui/usb_guard.py", "ops_gui/wifi_active.py",
    "ops_agent/bleadv.py", "ops_agent/btnames.py", "ops_agent/cli_common.py", "ops_agent/cli_sense.py", "ops_agent/csi.py",
    "ops_agent/flock.py", "ops_agent/gps.py", "ops_agent/handoff.py", "ops_agent/macmakers.py", "ops_agent/persistence.py",
    "ops_agent/power.py", "ops_agent/remoteid.py", "ops_agent/traffic.py", "ops_agent/wardrive16.py",
    "ops_agent/data/macmakers.tsv.gz", "ops_agent/data/radar-names.json",
    "ops_agent/flock_signatures.json",
)
ROOT_CODE_ADVICE = ("Root only loads this tool's own root-owned code, and that part is not there. Run it without sudo, "
                    "or put the code back with: sudo aiov2_ctl --repair")


def _root_alone(path: str | Path) -> bool:
    """True when only root can change this entry itself. A link counts by its owner, as its mode says nothing."""
    st = os.lstat(path)
    return st.st_uid == 0 and (stat.S_ISLNK(st.st_mode) or not st.st_mode & (stat.S_IWGRP | stat.S_IWOTH))


def root_only_path(path: str | Path) -> bool:
    """True when only root can change this path: the entry, where it leads, and every folder above both."""
    try:
        asked = Path(path)
        if not asked.is_absolute():
            return False
        real = asked.resolve(strict=True)
        return all(_root_alone(p) for p in {asked, *asked.parents, real, *real.parents})
    except (OSError, RuntimeError, ValueError):
        return False


def root_only_code(base: str | Path) -> bool:
    """True when `base` holds the app's packages and only root can change anything in them. Links are refused."""
    base = Path(base)
    packages = [base / name for name in ROOT_CODE_PACKAGES if os.path.lexists(base / name)]
    if not packages or not root_only_path(base):
        return False

    def refuse(error: OSError) -> None:
        raise error
    try:
        for package in packages:
            if package.is_symlink() or not _root_alone(package):
                return False
            for folder, folders, files in os.walk(package, onerror=refuse):
                for name in folders + files:
                    entry = Path(folder) / name
                    if entry.is_symlink() or not _root_alone(entry):
                        return False
    except OSError:
        return False
    return True


def code_bases(bases: Iterable[str | Path], euid: int | None = None) -> list[Path]:
    """Where the app's modules may be loaded from. Anyone but root: the places given. Root: its own copy first, then
    those of the places that only root can change. Root's import path then keeps only such places as well."""
    found = [Path(base) for base in bases]
    if (os.geteuid() if euid is None else euid) != 0:
        return found
    safe = [base for base in (Path(ROOT_CODE_DIR), *found) if root_only_code(base)]
    if safe:
        sys.path[:] = [entry for entry in sys.path if root_only_path(entry)]
    return safe


def install_root_code(source: str | Path) -> bool:
    """Copy what root may load from the checkout being installed. True when something changed. A source without the
    app (a lone file) changes nothing."""
    from .install import _atomic_write
    source, target = Path(source), Path(ROOT_CODE_DIR)
    if not all((source / name).is_file() for name in ROOT_CODE_FILES):
        return False
    wanted = {name: b"" for name in ("ops_gui/__init__.py", "ops_agent/__init__.py")}      # the app's own start more than root needs
    for name in ROOT_CODE_FILES:
        fd = os.open(source / name, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as f:
            wanted[name] = f.read()
    same = root_only_code(target)
    if not same and os.path.lexists(target):
        # Someone else could change it, so nothing in it is kept.
        if target.is_symlink() or not target.is_dir():
            target.unlink()
        else:
            shutil.rmtree(target)
    for folder in (target, *(target / name for name in ROOT_CODE_PACKAGES), target / "ops_agent" / "data"):
        folder.mkdir(mode=0o755, parents=True, exist_ok=True)
        os.chmod(folder, 0o755)
    changed = not same
    for name, data in wanted.items():
        path = target / name
        if not path.is_file() or path.read_bytes() != data:
            _atomic_write(path, data, 0o644, binary=True)
            changed = True
    for path in [p for p in target.rglob("*") if p.is_file()]:
        if str(path.relative_to(target)) not in wanted and "__pycache__" not in path.parts:
            path.unlink()
            changed = True
    if not root_only_code(target):
        raise OSError(f"{target} could be changed by someone other than root, so root will not use it")
    return changed
