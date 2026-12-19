"""The pip package: every data file the code reads at run time is in the wheel, where the code looks for it."""

import fnmatch
import glob
import os
import tomllib
import shutil
import subprocess
import sys
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Paths in the repository, and where the code finds each in an installed wheel (relative to site-packages).
MOVED = {"img/": "ops_gui/_assets/img/", "tools/fonts/": "ops_gui/_assets/fonts/"}


def runtime_files():
    """Every data file some module reads, by the path its code builds from __file__."""
    patterns = [
        "ops_gui/icons/*/*.png",              # data.py: icons/<size>/<name>-bare.png
        "ops_gui/web/*",                      # ops_agent/webaccess.py: WEB_DIR
        "ops_gui/data/*.json",                # bandplan.py: DEFAULT_PATH
        "ops_agent/flock_signatures.json",    # flock.py: SIG_FILE
        "ops_agent/data/selfcheck_fixtures.json",
        "ops_agent/data/macmakers.tsv.gz",
        "ops_agent/data/radar-names.json",
        "img/*.png",                          # launchers.icon_for and the controller's tray icons
        "tools/fonts/*.ttf",                  # the fonts aiov2-ctl-setup and install.sh install
        "tools/fonts/OFL.txt",
        "vendor/iga/iga_browser/*.py",        # ops_gui/iga.py: from vendor.iga.iga_browser import browser
        "vendor/iga/LICENSE",
    ]
    found = set()
    for pattern in patterns:
        matches = [p for p in glob.glob(os.path.join(ROOT, pattern)) if os.path.isfile(p)]
        assert matches, f"nothing matches {pattern}: has the code moved its data?"
        found.update(os.path.relpath(p, ROOT).replace(os.sep, "/") for p in matches)
    return found


def installed_name(path):
    for old, new in MOVED.items():
        if path.startswith(old):
            return new + path[len(old):]
    return path


def packaged_by_pyproject(path, config):
    """True when pyproject.toml's packages and package-data put this repository file in the wheel."""
    tool = config["tool"]["setuptools"]
    dirs = {pkg: tool.get("package-dir", {}).get(pkg, pkg.replace(".", "/")) for pkg in tool["packages"]}
    for pkg, folder in dirs.items():
        prefix = folder + "/"
        if not path.startswith(prefix):
            continue
        rest = path[len(prefix):]
        if rest.endswith(".py") and "/" not in rest:
            return True
        if any(fnmatch.fnmatchcase(rest, pattern) and rest.count("/") == pattern.count("/")
               for pattern in tool["package-data"].get(pkg, ())):
            return True
    return False


def test_pyproject_packages_every_runtime_data_file():
    """Without building anything: each file the code reads is matched by pyproject.toml's package data."""
    with open(os.path.join(ROOT, "pyproject.toml"), "rb") as f:
        config = tomllib.load(f)
    missing = sorted(p for p in runtime_files() if not packaged_by_pyproject(p, config))
    assert not missing, f"pyproject.toml leaves out: {missing}"


@pytest.fixture(scope="module")
def wheel(tmp_path_factory):
    # The build backend pyproject.toml names; without it here the static check above still runs.
    pytest.importorskip("setuptools", minversion="77")
    work = tmp_path_factory.mktemp("pkg")
    src = work / "src"
    # Build from a copy, so the build's own folders never land in the checkout other tests are reading.
    shutil.copytree(ROOT, src, ignore=shutil.ignore_patterns(
        ".git", "tests", "docs", "build", "dist", "*.egg-info", "__pycache__", ".venv*"))
    out = work / "dist"
    result = subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation",
                             "--no-index", "-q", "-w", str(out), str(src)],
                            capture_output=True, text=True, timeout=300)
    if result.returncode != 0 and "No module named pip" in result.stderr:
        pytest.skip("pip is not available to build the wheel")
    assert result.returncode == 0, result.stderr
    wheels = list(out.glob("aiov2_ctl-*.whl"))
    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0]) as z:
        names = set(z.namelist())
        entry = next(n for n in names if n.endswith(".dist-info/entry_points.txt"))
        ENTRY_POINTS.append(z.read(entry).decode())
        return names


ENTRY_POINTS = []


def test_every_runtime_data_file_is_in_the_wheel(wheel):
    missing = sorted(installed_name(p) for p in runtime_files() if installed_name(p) not in wheel)
    assert not missing, f"not in the wheel: {missing}"


def test_wheel_has_the_entry_modules_and_no_stray_top_level(wheel):
    for name in ("aiov2_ctl.py", "aiov2_ctl_setup.py", "ops.py", "ops_gui/__main__.py", "ops_agent/main.py"):
        assert name in wheel
    tops = {n.split("/", 1)[0] for n in wheel}
    tops = {t for t in tops if not t.endswith(".dist-info")}
    assert tops == {"aiov2_ctl.py", "aiov2_ctl_setup.py", "ops.py", "ops_gui", "ops_agent", "vendor"}
    assert not any(n.startswith(("tests/", "docs/", "img/", "tools/")) for n in wheel)


def test_wheel_declares_the_commands(wheel):
    text = ENTRY_POINTS[0]
    for line in ("aiov2_ctl = aiov2_ctl:main", "aiov2-ctl-setup = aiov2_ctl_setup:main",
                 "uconsole-ops = ops_gui.__main__:main", "uconsole-ops-console = ops_agent.main:main"):
        assert line in text


def test_launcher_icon_falls_back_to_the_packaged_pictures(tmp_path):
    from ops_gui import launchers

    pictures = tmp_path / "ops_gui" / "_assets" / "img"
    pictures.mkdir(parents=True)
    (pictures / "ops-app.png").write_bytes(b"png")
    assert launchers.icon_for(str(tmp_path), "ops-app.png", "fallback") == str(pictures / "ops-app.png")
    assert launchers.icon_for(str(tmp_path), "iga.png", "web-browser") == "web-browser"


def test_launchers_use_this_python_for_a_pip_install(tmp_path):
    from ops_gui import launchers

    assert launchers.launcher_python(str(tmp_path), "/venv/bin/python") == "/venv/bin/python"
    (tmp_path / ".git").write_text("gitdir: elsewhere\n")
    assert launchers.launcher_python(str(tmp_path), "/venv/bin/python") == "/usr/bin/python3"


def test_setup_runs_the_installer_under_sudo_with_all_by_default(monkeypatch):
    import aiov2_ctl_setup as setup

    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    cmd = setup.installer_command([], python="/p", controller="/c.py")
    assert cmd == ["sudo", "/p", "/c.py", "--install", "--all"]
    assert setup.installer_command(["--dry-run"], "/p", "/c.py") == ["/p", "/c.py", "--install", "--dry-run", "--all"]
    assert setup.installer_command(["--only", "core"], "/p", "/c.py")[-2:] == ["--only", "core"]


def test_setup_installs_fonts_once(tmp_path):
    import aiov2_ctl_setup as setup

    src = tmp_path / "src"
    src.mkdir()
    (src / "A.ttf").write_bytes(b"x")
    (src / "notes.md").write_text("no")
    target = tmp_path / "fonts"
    assert [os.path.basename(p) for p in setup.install_fonts(str(src), str(target))] == ["A.ttf"]
    assert setup.install_fonts(str(src), str(target)) == []
