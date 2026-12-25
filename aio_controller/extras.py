"""Extras from other people: programs the app can use that this project cannot carry itself.

Each has its own makers and its own licence, so nothing here is bundled and nothing is chosen for anybody. An entry
of kind "source" is installed with apt, from the project's own signed package source or from the system's. An entry
of kind "manual" is only described: its commands are shown to read and copy, and are never run from here.
"""
import base64
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from .common import install_call, rerun_with_sudo
from .gpio import GpioController
from .install import (
    BOARD_MODEL_PATH, AlreadyRunning, _atomic_write, _run_text, acquire_privileged_lock, apt_install_argv, apt_quiet_env, elevation,
    read_os_release, release_lock
)
from . import CONTROLLER_PATH

if TYPE_CHECKING:
    from PyQt6.QtWidgets import QWidget

EXTRAS_TITLE = "Extras from other people"
EXTRAS_ABOUT = ("These programs are made by other people and have their own licences, so they do not come with this "
                "project. Nothing is ticked for you. Tick what you want and you see the exact commands first.")
EXTRAS_USAGE = ("Usage: aiov2_ctl --extras                     list them\n"
                "       aiov2_ctl --extras NAME...             show the exact commands, changing nothing\n"
                "       sudo aiov2_ctl --extras NAME... --yes  run them\n"
                "       aiov2_ctl --extras --window            open them in the installer window")
EXTRAS_APT_DIR = "/etc/apt"
MESH_CONFIG_DIR = "/etc/meshtasticd"
MESH_RADIO_PATH = f"{MESH_CONFIG_DIR}/config.d/aiov2-lora.yaml"
EXTRAS_KEY_LIMIT = 256 * 1024
EXTRAS_RELEASES = {"bookworm": "Debian 12", "trixie": "Debian 13", "kali": "Kali"}


class ExtraRepo(NamedTuple):
    """A project's own signed apt source. {suite} in `uri` is the release's name in that source."""
    key_url: str
    uri: str
    suites: Mapping[str, str]
    machines: tuple[str, ...]
    known_by: str               # part of the address that shows the source is already set up here
    fingerprint: str = ""       # the signing key's, when the project publishes one: a key that differs is refused
    flat: bool = False          # one folder for each release, with no suites or components inside it


class Extra(NamedTuple):
    key: str
    title: str
    about: str
    maker: str
    licence: str
    homepage: str
    size: str
    helps: str
    programs: tuple[str, ...]   # all of them must be here for it to count as installed; "a|b" is either
    kind: str                   # "source" or "manual"
    packages: tuple[str, ...] = ()
    repo: ExtraRepo | None = None
    commands: tuple[tuple[str, ...], ...] = ()
    note: str = ""
    private: str = ""           # the folder of the app's own build of it, under ~/.local/share/aiov2_ctl


def _extra_needs(*packages: str) -> tuple[str, ...]:
    return ("sudo", "apt", "install", "git", "build-essential", "cmake", "pkg-config", *packages)


def _extra_cmake(url: str, name: str, *options: str) -> tuple[tuple[str, ...], ...]:
    """The usual way to fetch and build a CMake project, as commands to show."""
    return (("git", "clone", "--depth", "1", url), ("cmake", "-S", name, "-B", f"{name}/build", *options),
            ("cmake", "--build", f"{name}/build", "-j", "2"), ("sudo", "cmake", "--install", f"{name}/build"))


_EXTRA_LIBACARS = (*_extra_cmake("https://github.com/szpajder/libacars", "libacars"), ("sudo", "ldconfig"))
_EXTRA_APP_BUILDS = ("The app can build this one for you, with checked downloads and nothing put in the system "
                     "folders: Decoders, Add decoders, Set up. The commands here are the project's own way.")

EXTRAS = (
    # ---- one press: a signed package source of the project's own
    Extra("kismet", "Kismet", "Finds and records Wi-Fi networks and Bluetooth devices, listening only.",
          "Mike Kershaw and the Kismet project", "GPL-2.0-or-later", "https://www.kismetwireless.net/packages/",
          "about 50 MB", "Authorised Wi-Fi testing", ("kismet",), "source", ("kismet",),
          # Repository paths, suites, arm64 and the key address were read from the project's package page and its
          # directory listing in December 2026.
          # CHECK: the key's fingerprint, from a page of the project's own, to fill in `fingerprint`. Not known here.
          # CHECK: a real install on arm64 for each of Debian 12, Debian 13 and Kali.
          # CHECK: the size, and which way the package's root capture question falls when it cannot ask.
          ExtraRepo("https://www.kismetwireless.net/repos/kismet-release.gpg.key",
                    "https://www.kismetwireless.net/repos/apt/release/{suite}",
                    {"bookworm": "bookworm", "trixie": "trixie", "kali": "kali"}, ("arm64", "amd64"),
                    "kismetwireless.net/repos/apt"),
          note="To capture without root, add yourself to its group and log in again: sudo usermod -aG kismet "
               "and your user name."),
    Extra("meshcore", "MeshCore console for the uConsole", "A desktop window and terminal program for the MeshCore "
          "mesh, on the LoRa radio of the AIO board.", "cwill747", "MIT",
          "https://github.com/cwill747/meshcore-uconsole", "about 60 MB", "LoRa radio owner switch",
          ("meshcore-console",), "source", ("meshcore-uconsole",),
          # Address, key and suites are from the project's README in December 2026. It names no Kali build.
          # CHECK: the key's fingerprint, from a page of the project's own, to fill in `fingerprint`. Not known here.
          # CHECK: a real install, that KEY.gpg is a text (armoured) key as the README's own steps imply, and the size.
          ExtraRepo("https://cwill747.github.io/meshcore-uconsole/KEY.gpg",
                    "https://cwill747.github.io/meshcore-uconsole", {"bookworm": "bookworm", "trixie": "trixie"},
                    ("arm64",), "cwill747.github.io/meshcore-uconsole"),
          note="It needs the AIO board's LoRa radio. Only one mesh program can use that radio at a time."),

    # The source has a build for each Debian. Kali rolling takes the Debian 13 one, which was installed and run there.
    Extra("meshtasticd", "Meshtastic service", "Runs the Meshtastic mesh on the LoRa radio of the AIO board.",
          "The Meshtastic project", "GPL-3.0", "https://meshtastic.org/docs/hardware/devices/linux-native-hardware/",
          "about 20 MB", "LoRa mesh", ("meshtasticd",), "source", ("meshtasticd",),
          ExtraRepo("https://download.opensuse.org/repositories/network:/Meshtastic:/beta/Debian_13/Release.key",
                    "https://download.opensuse.org/repositories/network:/Meshtastic:/beta/{suite}/",
                    {"bookworm": "Debian_12", "trixie": "Debian_13", "kali": "Debian_13"}, ("arm64", "amd64"),
                    "repositories/network:/Meshtastic:/beta", flat=True),
          note=f"A new install is given the AIO v2 board's radio in {MESH_RADIO_PATH}. It is not "
               "started and does not start at boot: turn it on in the LoRa tab."),

    # ---- one press: already in the system's own package sources, but not installed by any feature
    Extra("kiwix", "Kiwix reader", "Reads whole websites such as Wikipedia with no network, and serves them to other "
          "devices.", "The Kiwix project", "GPL-3.0", "https://kiwix.org", "about 100 MB",
          "Offline library and encyclopedia", ("kiwix-desktop", "kiwix-serve"), "source", ("kiwix", "kiwix-tools"),
          note="The books are separate. See Books for Kiwix."),
    Extra("sox", "SoX", "Converts sound between programs.", "The SoX project", "GPL-2.0-or-later",
          "https://sox.sourceforge.net", "about 5 MB", "Radiosonde decoder", ("sox",), "source", ("sox",)),
    Extra("dablin", "DABlin", "Plays DAB and DAB+ stations. The app uses it when welle.io is missing.",
          "Opendigitalradio", "GPL-3.0", "https://github.com/Opendigitalradio/dablin", "about 5 MB",
          "DAB and DAB+ radio", ("dablin",), "source", ("dablin",), note="It also needs dab2eti, further down."),
    Extra("wtype", "wtype", "Types text into the window in front.", "Josef Gajdusek", "MIT",
          "https://github.com/atx/wtype", "under 1 MB", "Dictation into other windows", ("wtype",), "source", ("wtype",)),
    Extra("wmctrl", "wmctrl", "Lists and switches windows on an X11 desktop.", "Tomas Styblo", "GPL-2.0-or-later",
          "https://packages.debian.org/wmctrl", "under 1 MB", "Open windows on X11", ("wmctrl",), "source", ("wmctrl",)),
    Extra("swaylock", "swayidle and swaylock", "Lock a Wayland desktop after a time.", "The Sway project", "MIT",
          "https://github.com/swaywm/swaylock", "under 1 MB", "Desktop lock timeout", ("swayidle", "swaylock"),
          "source", ("swayidle", "swaylock")),
    Extra("age", "age", "Encrypts files with a passphrase.", "Filippo Valsorda and contributors", "BSD-3-Clause",
          "https://github.com/FiloSottile/age", "about 10 MB", "Vault for private files", ("age",), "source", ("age",)),
    Extra("ffmpeg", "FFmpeg", "Reads almost every sound and video format.", "The FFmpeg project",
          "LGPL-2.1-or-later and GPL-2.0-or-later", "https://ffmpeg.org", "about 100 MB with its libraries",
          "Subtitles and transcripts in Media", ("ffmpeg",), "source", ("ffmpeg",)),

    # ---- by hand: books, and programs that are built from source
    # CHECK: sizes of the books change with every edition.
    Extra("kiwix-books", "Books for Kiwix", "Wikipedia, repair guides and more, as one .zim file each. Put them in the "
          "Kiwix folder in your home folder and the Library tab finds them.", "The Kiwix project and each book's authors",
          "see each book", "https://library.kiwix.org", "from a few MB to over 100 GB each",
          "Offline library and encyclopedia", (), "manual",
          note="Nothing is downloaded from here. Pick a book on the site, check its size against your free space, and "
               "save it in the Kiwix folder in your home folder."),
    Extra("readsb", "readsb, newest", "Decodes aircraft positions. Debian 12 does not have it, and Debian 13's is older.",
          "wiedehopf, from work by Mictronics and others", "GPL-3.0-or-later", "https://github.com/wiedehopf/readsb",
          "about 10 MB to build", "Aircraft receiver", ("readsb",), "manual",
          commands=(("sudo", "apt", "install", "git", "build-essential", "debhelper", "libusb-1.0-0-dev", "pkg-config",
                     "fakeroot", "libncurses-dev", "zlib1g-dev", "libzstd-dev", "librtlsdr-dev", "help2man"),
                    ("git", "clone", "--depth", "20", "https://github.com/wiedehopf/readsb.git"), ("cd", "readsb"),
                    ("dpkg-buildpackage", "-b", "-ui", "-uc", "-us", "--build-profiles=rtlsdr")),
          note="It makes a readsb .deb file in the folder above. Install that file with sudo apt install and its path."),
    # CHECK: the build libraries SatDump asks for change often, so the project's page has the list.
    Extra("satdump", "SatDump, newest", "Turns weather satellite signals into pictures. Debian 12 does not have it.",
          "The SatDump project", "GPL-3.0", "https://github.com/SatDump/SatDump", "about 500 MB to build",
          "Weather satellite pictures", ("satdump",), "manual",
          commands=_extra_cmake("https://github.com/SatDump/SatDump.git", "SatDump", "-DCMAKE_BUILD_TYPE=Release"),
          note="Install the libraries on the project's page first. The build is long and wants a charger."),
    Extra("rtl433", "rtl_433, newest", "Reads weather stations, tyre sensors and other small radio devices. New devices "
          "are added often.", "Benjamin Larsson and contributors", "GPL-2.0-or-later",
          "https://github.com/merbanan/rtl_433", "about 50 MB to build", "433 MHz sensors", ("rtl_433",), "manual",
          commands=(_extra_needs("librtlsdr-dev", "libusb-1.0-0-dev", "libssl-dev"),
                    *_extra_cmake("https://github.com/merbanan/rtl_433.git", "rtl_433"))),
    Extra("multimon", "multimon-ng, newest", "Decodes pager messages and signalling tones.",
          "Elias Oenal and contributors", "GPL-2.0-or-later", "https://github.com/EliasOenal/multimon-ng",
          "about 10 MB to build", "Pager decoder", ("multimon-ng",), "manual",
          commands=(_extra_needs(), *_extra_cmake("https://github.com/EliasOenal/multimon-ng.git", "multimon-ng"))),
    Extra("direwolf", "Dire Wolf, newest", "Decodes amateur radio position reports.", "John Langner, WB2OSZ",
          "GPL-2.0-or-later", "https://github.com/wb2osz/direwolf", "about 50 MB to build", "APRS receiver",
          ("direwolf",), "manual",
          commands=(_extra_needs("libasound2-dev", "libudev-dev"),
                    *_extra_cmake("https://github.com/wb2osz/direwolf.git", "direwolf"))),
    Extra("aiscatcher", "AIS-catcher", "Receives ship positions.", "jvde-github", "GPL-3.0",
          "https://github.com/jvde-github/AIS-catcher", "about 50 MB to build", "Ships in Decoders", ("AIS-catcher",),
          "manual", commands=(_extra_needs("librtlsdr-dev", "libusb-1.0-0-dev"),
                              *_extra_cmake("https://github.com/jvde-github/AIS-catcher.git", "AIS-catcher")),
          note=_EXTRA_APP_BUILDS, private="ais"),
    # CHECK: the project has been archived and names no licence that could be read automatically.
    Extra("acarsdec", "acarsdec", "Receives short text messages from aircraft.", "Thierry Leconte", "see project",
          "https://github.com/TLeconte/acarsdec", "about 20 MB to build", "ACARS in Decoders", ("acarsdec",), "manual",
          commands=(_extra_needs("librtlsdr-dev", "zlib1g-dev", "libxml2-dev"), *_EXTRA_LIBACARS,
                    *_extra_cmake("https://github.com/TLeconte/acarsdec.git", "acarsdec", "-Drtl=ON")),
          note=_EXTRA_APP_BUILDS, private="acars"),
    Extra("dumpvdl2", "dumpvdl2", "Receives aircraft data messages on VDL Mode 2.", "Tomasz Lemiech",
          "GPL-3.0-or-later", "https://github.com/szpajder/dumpvdl2", "about 20 MB to build", "VDL Mode 2 in Decoders",
          ("dumpvdl2",), "manual",
          commands=(_extra_needs("libglib2.0-dev", "librtlsdr-dev", "zlib1g-dev", "libxml2-dev"), *_EXTRA_LIBACARS,
                    *_extra_cmake("https://github.com/szpajder/dumpvdl2.git", "dumpvdl2")),
          note=_EXTRA_APP_BUILDS, private="vdl2"),
    Extra("dumphfdl", "dumphfdl", "Receives aircraft data messages on short wave.", "Tomasz Lemiech",
          "GPL-3.0", "https://github.com/szpajder/dumphfdl", "about 20 MB to build", "HFDL in Decoders",
          ("dumphfdl",), "manual",
          commands=(_extra_needs("libglib2.0-dev", "libconfig++-dev", "libliquid-dev", "libfftw3-dev",
                                 "libsoapysdr-dev", "zlib1g-dev", "libxml2-dev"), *_EXTRA_LIBACARS,
                    *_extra_cmake("https://github.com/szpajder/dumphfdl.git", "dumphfdl")),
          note=_EXTRA_APP_BUILDS, private="hfdl"),
    Extra("rs41", "RS41 weather balloon decoder", "Follows the commonest weather balloons.", "rs1729", "GPL-3.0",
          "https://github.com/rs1729/RS", "about 20 MB to build", "Radiosondes in Decoders", ("rs41mod",), "manual",
          note=_EXTRA_APP_BUILDS.replace("The commands here are the project's own way.",
                                         "It needs SoX, further up."), private="rs41"),
    # CHECK: that demod/mod still builds with plain make, and which programs it leaves there.
    Extra("sondes", "Other weather balloon decoders", "Follow the RS92, DFM and M10 balloons as well as the RS41.",
          "rs1729", "GPL-3.0", "https://github.com/rs1729/RS", "about 20 MB to build", "Radiosondes in Decoders",
          ("rs92mod", "dfm09mod", "m10mod"), "manual",
          commands=(_extra_needs(), ("git", "clone", "--depth", "1", "https://github.com/rs1729/RS.git"),
                    ("make", "-C", "RS/demod/mod"),
                    ("sudo", "install", "-m", "755", "RS/demod/mod/rs92mod", "RS/demod/mod/dfm09mod",
                     "RS/demod/mod/m10mod", "/usr/local/bin/")), note="They need SoX, further up."),
    # CHECK: the project says it is no longer maintained, and the folder the program is built in was not confirmed.
    Extra("dab2eti", "dab2eti (dabtools)", "Feeds DAB radio from the receiver to DABlin.",
          "Dave Chapman and Opendigitalradio", "GPL-3.0", "https://github.com/Opendigitalradio/dabtools",
          "about 10 MB to build", "DAB and DAB+ radio", ("dab2eti",), "manual",
          commands=(_extra_needs("librtlsdr-dev", "libfftw3-dev"),
                    ("git", "clone", "--depth", "1", "https://github.com/Opendigitalradio/dabtools.git")),
          note="Follow the project's page to build it. The DAB feature's welle.io does the same job with less work."),
    # CHECK: the source folder and program name after a build.
    Extra("osmotetra", "osmo-tetra", "Reads the network details of TETRA radio systems.", "The Osmocom project",
          "AGPL-3.0", "https://osmocom.org/projects/tetra/wiki", "about 20 MB to build", "TETRA in Decoders",
          ("tetra-rx",), "manual",
          commands=(_extra_needs("libosmocore-dev"),
                    ("git", "clone", "--depth", "1", "https://gitea.osmocom.org/tetra/osmo-tetra.git"),
                    ("make", "-C", "osmo-tetra/src"),
                    ("sudo", "install", "-m", "755", "osmo-tetra/src/tetra-rx", "/usr/local/bin/")),
          note="This or tetra-kit is enough."),
    # CHECK: the build steps are on the project's page only; the app looks for a program called tetra-decoder.
    Extra("tetrakit", "tetra-kit", "Another reader for TETRA radio systems.", "Larry (larryth)", "GPL-3.0",
          "https://gitlab.com/larryth/tetra-kit", "about 20 MB to build", "TETRA in Decoders", ("tetra-decoder",),
          "manual", commands=(("git", "clone", "--depth", "1", "https://gitlab.com/larryth/tetra-kit.git"),),
          note="Follow the project's page to build it, then put its decoder on your PATH as tetra-decoder."),
    # CHECK: the licence could not be read from the project's front page, and its own notes name Ubuntu releases only.
    Extra("op25", "OP25", "Follows P25 digital voice systems. The app reads the calls it reports.",
          "The Osmocom OP25 project and boatbod", "see project", "https://github.com/boatbod/op25",
          "over 1 GB with GNU Radio", "Police / P25 and DMR in Decoders", ("op25|rx.py|multi_rx.py",), "manual",
          commands=(("sudo", "apt", "install", "git"), ("git", "clone", "https://github.com/boatbod/op25"),
                    ("cd", "op25"), ("./install.sh",)),
          note="Its script installs GNU Radio and asks for your password. Read it first."),
    # CHECK: SDR++ Brown arrives through the board maker's own package source, which only their images have.
    Extra("sdrpp", "SDR++ Brown", "A full software radio window with a waterfall.", "sannysanoff, from SDR++ by Ryzerth",
          "GPL-3.0", "https://github.com/sannysanoff/SDRPlusPlusBrown", "about 100 MB", "SDR receiver owner switch",
          ("sdrpp",), "manual", commands=(("sudo", "aiov2_ctl", "--add-apps"),),
          note="That command brings in the board maker's other programs too, and needs their package source."),
    # CHECK: pipx puts rnsd in ~/.local/bin, so log in again if the app does not see it at first.
    Extra("reticulum", "Reticulum", "A private mesh network that runs over many kinds of link.", "Mark Qvist",
          "Reticulum License (has limits on use, read it first)", "https://github.com/markqvist/Reticulum",
          "about 30 MB", "LoRa radio owner switch", ("rnsd",), "manual",
          commands=(("sudo", "apt", "install", "pipx"), ("pipx", "install", "rns"))),
    # CHECK: the project's address and that it builds on Debian 12, whose own sources do not have it.
    Extra("wlrctl", "wlrctl", "Lists and switches windows on a Wayland desktop. Debian 12 does not have it.",
          "Ronan Pigott", "MIT", "https://git.sr.ht/~brocellous/wlrctl", "about 5 MB to build", "Open windows",
          ("wlrctl",), "manual",
          commands=(("sudo", "apt", "install", "git", "build-essential", "meson", "pkg-config", "scdoc",
                     "libwayland-dev", "libxkbcommon-dev"),
                    ("git", "clone", "--depth", "1", "https://git.sr.ht/~brocellous/wlrctl"),
                    ("meson", "setup", "wlrctl/build", "wlrctl"), ("ninja", "-C", "wlrctl/build"),
                    ("sudo", "ninja", "-C", "wlrctl/build", "install")),
          note="On Debian 13 and Kali, tick the Open windows feature instead."),
    # CHECK: Raspberry Pi's own package source has it; plain Debian and Kali may not.
    Extra("steamlink", "Steam Link", "Plays games from your PC on this screen.", "Valve",
          "proprietary, needs a Steam account", "https://store.steampowered.com/app/353380/Steam_Link/", "about 50 MB",
          "Gamepad and Steam Link checks", ("steamlink",), "manual",
          commands=(("sudo", "apt", "install", "steamlink"),),
          note="It is in Raspberry Pi's package source. On other systems use the project's page."),
    Extra("claude", "Claude Code", "Lets Squelch ask Claude. It sends what you ask to its makers.", "Anthropic",
          "proprietary, needs a paid account", "https://code.claude.com/docs", "about 350 MB to download",
          "Squelch and the AI tab", ("claude",), "manual",
          note="The app sets this up for you and asks first: open the AI tab."),
    Extra("codex", "Codex", "Lets Squelch ask ChatGPT. It sends what you ask to its makers.", "OpenAI",
          "Apache-2.0, needs an account", "https://github.com/openai/codex", "about 200 MB to download",
          "Squelch and the AI tab", ("codex",), "manual",
          note="The app sets this up for you and asks first: open the AI tab."),
)
EXTRAS_BY_KEY = {extra.key: extra for extra in EXTRAS}


class ExtraPlan(NamedTuple):
    """What installing one extra would do here. `problem` says why it cannot be."""
    extra: Extra
    commands: tuple[tuple[str, ...], ...] = ()
    source_path: str = ""
    source_text: str = ""
    key_path: str = ""
    problem: str = ""


def extras_release(info: Mapping[str, str] | None = None) -> str:
    """'bookworm', 'trixie' or 'kali' for the systems this page knows, else an empty string."""
    info = read_os_release() if info is None else info
    if info.get("ID", "").lower() == "kali":
        return "kali"
    codename = info.get("VERSION_CODENAME", "").lower()
    return codename if codename in ("bookworm", "trixie") else ""


def extras_machine() -> str:
    code, out, _ = _run_text(["dpkg", "--print-architecture"], timeout=10)
    return out.strip() if code == 0 else ""


def extra_installed(extra: Extra, which: Callable[[str], str | None] = shutil.which, home: str | Path | None = None) -> bool:
    """True when every program of it is here, on the PATH or as the app's own build in the home folder."""
    base = Path.home() if home is None else Path(home)

    def here(name: str) -> bool:
        places = [base / ".local/bin" / name]
        if extra.private:
            build = base / ".local/share/aiov2_ctl" / extra.private
            places += [build / "current/bin" / name, build / name]      # the balloon decoder is a single file
        return bool(which(name)) or any(os.access(p, os.X_OK) and p.is_file() for p in places)
    return bool(extra.programs) and all(any(here(name) for name in group.split("|")) for group in extra.programs)


def _extra_source_known(marker: str, apt_dir: str | Path, ours: Path) -> bool:
    """True when one of the person's own source files already names this project's packages."""
    folder = Path(apt_dir)
    files = [folder / "sources.list", *sorted((folder / "sources.list.d").glob("*"))]
    for path in files:
        if path == ours or path.suffix not in (".list", ".sources"):
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        if any(marker in line and not line.lstrip().startswith("#") for line in lines):
            return True
    return False


def extra_plan(extra: Extra, release: str | None = None, machine: str | None = None,
               apt_dir: str | Path = EXTRAS_APT_DIR) -> ExtraPlan:
    """The exact commands for one extra on this system. Reads the apt folder and changes nothing."""
    if extra.kind != "source":
        return ExtraPlan(extra, problem="This one is set up by hand. Nothing here runs its commands.")
    release = extras_release() if release is None else release
    if not release:
        return ExtraPlan(extra, problem="This page knows Debian 12, Debian 13 and Kali, and this is none of them. "
                                        f"See {extra.homepage}")
    install = apt_install_argv(extra.packages)
    # An extra may never take something else away.
    commands = [("apt-get", "-o", "APT::Update::Error-Mode=any", "update"),
                (*install[:3], "--no-remove", *(word for word in install[3:] if word != "--no-remove"))]
    repo = extra.repo
    if repo is None:
        return ExtraPlan(extra, tuple(commands))
    if release not in repo.suites:
        return ExtraPlan(extra, problem=f"{extra.maker} has no packages for {EXTRAS_RELEASES[release]}. See {extra.homepage}")
    machine = extras_machine() if machine is None else machine
    if machine not in repo.machines:
        return ExtraPlan(extra, problem=f"{extra.maker} has no packages for this processor ({machine or 'unknown'}). "
                                        f"See {extra.homepage}")
    source = Path(apt_dir) / "sources.list.d" / f"aiov2-extra-{extra.key}.sources"
    if _extra_source_known(repo.known_by, apt_dir, source):
        return ExtraPlan(extra, tuple(commands))
    key = Path(apt_dir) / "keyrings" / f"aiov2-extra-{extra.key}.asc"
    suite = repo.suites[release]
    where = "Suites: /\n" if repo.flat else f"Suites: {suite}\nComponents: main\n"
    text = (f"# {extra.title}, added by aiov2_ctl --extras. Delete this file to remove the source.\n"
            f"Types: deb\nURIs: {repo.uri.format(suite=suite)}\n{where}"
            f"Architectures: {machine}\nSigned-By: {key}\n")
    # The limit is on the file itself, so the download stops there even when the site does not say how long it is.
    fetch = ("prlimit", f"--fsize={EXTRAS_KEY_LIMIT}", "curl", "-fsSL", "--max-filesize", str(EXTRAS_KEY_LIMIT), "--proto", "=https", "--proto-redir",
             "=https", "--max-time", "55", "-o", f"{key}.part", repo.key_url)
    return ExtraPlan(extra, (fetch, *commands), str(source), text, str(key))


def extra_details(extra: Extra) -> str:
    """Who made it, under what licence, where from and what for."""
    return "\n".join((extra.about, f"Made by: {extra.maker}. Licence: {extra.licence}.",
                      f"Size: {extra.size}. Helps: {extra.helps}.", f"From: {extra.homepage}"))


def extras_review(plans: Iterable[ExtraPlan]) -> str:
    """The exact commands and files, for a person to read before saying yes."""
    parts = []
    for plan in plans:
        lines = [plan.extra.title, f"Licence: {plan.extra.licence}. From: {plan.extra.homepage}"]
        if plan.problem:
            lines.append(plan.problem)
        else:
            commands = [shlex.join(command) for command in plan.commands]
            if plan.source_path:
                lines += ["As root, fetch the project's signing key and keep it for this source only:", "  " + commands.pop(0),
                          f"  It is checked and kept as {plan.key_path}", f"Write {plan.source_path}:",
                          *("  " + line for line in plan.source_text.splitlines())]
            lines += ["As root, run:", *("  " + command for command in commands)]
        if plan.extra.note:
            lines.append(plan.extra.note)
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def extra_howto(extra: Extra) -> str:
    """A manual entry's own instructions. These are only ever shown."""
    lines = [extra_details(extra)]
    if extra.commands:
        lines += ["", "Commands to run yourself:", *("  " + shlex.join(command) for command in extra.commands)]
    if extra.note:
        lines += ["", extra.note]
    return "\n".join([*lines, "", f"The project's own instructions: {extra.homepage}"])


def key_fingerprints(data: bytes) -> set[str]:
    """The fingerprints of every main key in a text signing key file. Empty when it cannot be read as one."""
    found: set[str] = set()
    try:
        for block in re.findall(r"-----BEGIN PGP PUBLIC KEY BLOCK-----(.*?)-----END PGP PUBLIC KEY BLOCK-----",
                                data.decode("ascii").replace("\r\n", "\n"), re.S):
            body = block.partition("\n\n")[2]            # the block's own notes end at the first empty line
            raw = base64.b64decode("".join(line for line in body.split() if not line.startswith("=")), validate=True)
            at = 0
            while at < len(raw):
                head, first = raw[at], raw[at + 1]
                if head & 0x40:
                    kind = head & 0x3f
                    if first < 192:
                        size, start = first, at + 2
                    elif first < 224:
                        size, start = ((first - 192) << 8) + raw[at + 2] + 192, at + 3
                    elif first == 255:
                        size, start = int.from_bytes(raw[at + 2:at + 6], "big"), at + 6
                    else:
                        return set()
                else:
                    kind, width = (head >> 2) & 0xf, 1 << (head & 3)
                    if not head & 0x80 or width == 8:
                        return set()
                    size, start = int.from_bytes(raw[at + 1:at + 1 + width], "big"), at + 1 + width
                packet = raw[start:start + size]
                if len(packet) != size or not packet:
                    return set()
                if kind == 6:                               # a main key. Kind 14 is a key under it
                    if packet[0] != 4:
                        return set()
                    found.add(hashlib.sha1(b"\x99" + size.to_bytes(2, "big") + packet).hexdigest().upper())
                at = start + size
    except (ValueError, IndexError, OverflowError):
        return set()
    return found


def _extra_key_ready(part: Path, key: Path, fingerprint: str = "") -> None:
    """Move a fetched key into place, or say why it cannot be trusted."""
    data = part.read_bytes()
    if len(data) > EXTRAS_KEY_LIMIT or b"-----BEGIN PGP PUBLIC KEY BLOCK-----" not in data:
        raise ValueError("what came back from the project's site is not a signing key")
    if fingerprint and key_fingerprints(data) != {fingerprint.replace(" ", "").upper()}:
        raise ValueError("the signing key from the project's site is not the one that was expected, so it was not used")
    os.chmod(part, 0o644)
    os.replace(part, key)


def mesh_radio_text(chip: str) -> str:
    """The AIO v2 board's LoRa radio, in meshtasticd's own words."""
    number = chip.removeprefix("gpiochip")
    return ("# The LoRa radio of the HackerGadgets AIO v2 board, written by aiov2_ctl because none was set up.\n"
            "Lora:\n  Module: sx1262\n  DIO2_AS_RF_SWITCH: true\n  DIO3_TCXO_VOLTAGE: true\n  IRQ: 26\n  Busy: 24\n"
            "  Reset: 25\n  spidev: spidev1.0\n" + (f"  gpiochip: {number}\n" if number not in ("", "0") else ""))


def finish_meshtasticd(was_here: bool, folder: str | Path = MESH_CONFIG_DIR, board: str | None = None,
                       run: Callable[..., int] = install_call) -> str:
    """After its package: give it the board's radio when it has none, and keep a service this added from starting."""
    words = []
    if not was_here:
        run(["systemctl", "disable", "--now", "meshtasticd.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = Path(folder)
    if board is None:
        try:
            board = Path(BOARD_MODEL_PATH).read_text(errors="replace")
        except OSError:
            board = ""
    files = [base / "config.yaml", *sorted((base / "config.d").glob("*.y*ml"))]
    # Its own file says "auto", which looks for a USB radio and never finds the board's. On a new install that is
    # nobody's choice. One that was here already may have a USB radio, so it is left alone.
    chosen = was_here or any(re.search(r"^[ \t]+Module:[ \t]*(?!auto\b)\w", path.read_text(errors="replace"), re.M) for path in files if path.is_file())
    if chosen:
        words.append("Its radio settings were left as they are.")
    elif board.startswith("Raspberry Pi") and base.is_dir():
        (base / "config.d").mkdir(mode=0o755, exist_ok=True)
        _atomic_write(str(base / "config.d" / Path(MESH_RADIO_PATH).name), mesh_radio_text(GpioController.gpiod_chip()), 0o644)
        words.append("It was given the AIO v2 board's LoRa radio.")
    else:
        words.append("No radio is set up for it yet. See the LoRa mesh page of the wiki.")
    if not was_here:
        words.append("It is not running. Turn it on in the LoRa tab.")
    return " ".join(words)


def run_extra(plan: ExtraPlan, yes: bool = False, run: Callable[..., int] = install_call) -> tuple[str, str]:
    """Run exactly the reviewed commands: ('done' or 'failed' or 'refused', words). When anything fails, the package
    source and its key go back to what they were before: gone, or as an earlier run left them."""
    if plan.extra.kind != "source" or plan.problem:
        return "refused", plan.problem or "This one is set up by hand."
    if not yes:
        return "refused", "Nothing was changed: it needs a yes."
    commands = list(plan.commands)
    was_here = extra_installed(plan.extra)
    source, key, part = Path(plan.source_path), Path(plan.key_path), Path(plan.key_path + ".part")
    finished = False
    before: dict[Path, bytes | None] = {}           # what was there when this run began

    def step(command: tuple[str, ...], trouble: str) -> None:
        if run(list(command), env=apt_quiet_env(), stdin=subprocess.DEVNULL) != 0:
            raise ValueError(trouble)
    try:
        if plan.source_path:
            for path in (source, key):
                before[path] = path.read_bytes() if path.exists() else None
            key.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            step(commands.pop(0), "the project's site could not be reached for its signing key. Check the network")
            _extra_key_ready(part, key, plan.extra.repo.fingerprint if plan.extra.repo else "")
            _atomic_write(str(source), plan.source_text, 0o644)
        step(commands.pop(0), "the package lists could not be refreshed. Check the network, and that this release "
                              "is still supported")
        step(commands.pop(0), "apt could not install it. The lines above say why")
        finished = True
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        words = str(exc).rstrip(".")
        kept = any(data is not None for data in before.values())
        return "failed", words + (". Its package source was already here and is as it was." if kept else
                                  ". Its package source was taken out again." if plan.source_path else ".")
    finally:
        if plan.source_path:
            part.unlink(missing_ok=True)
            for path, data in ({} if finished else before).items():
                if data is None:
                    path.unlink(missing_ok=True)
                elif not path.exists() or path.read_bytes() != data:
                    _atomic_write(str(path), data, 0o644, binary=True)
    if plan.extra.key == "meshtasticd":
        try:
            return "done", finish_meshtasticd(was_here, run=run)
        except OSError as exc:
            return "failed", f"it is installed, but its radio could not be set up: {exc}"
    return "done", plan.extra.note


def extras_state(extra: Extra, plan: ExtraPlan, installed: bool) -> str:
    """The few words beside an extra in a list."""
    if installed:
        return "installed"
    if extra.kind != "source":
        return "by hand"
    return "not for this system" if plan.problem else "one press"


def format_extras(extras: Sequence[Extra] = EXTRAS, installed: Callable[[Extra], bool] = extra_installed,
                  release: str | None = None, machine: str | None = None) -> str:
    """The list for the terminal."""
    release = extras_release() if release is None else release
    machine = extras_machine() if machine is None else machine
    parts = [f"{EXTRAS_TITLE}\n{EXTRAS_ABOUT}"]
    for extra in extras:
        state = extras_state(extra, extra_plan(extra, release, machine), installed(extra))
        parts.append(f"{extra.key}: {extra.title} [{state}]\n" + "\n".join("  " + line for line in extra_details(extra).split("\n")))
    return "\n\n".join([*parts, EXTRAS_USAGE])


def extras_command(args: Iterable[str] | None = (), run: Callable[..., int] = install_call, euid: int | None = None) -> int:
    """aiov2_ctl --extras: list them, show one's exact commands, or install the named ones with --yes."""
    args = list(args or ())
    names = list(dict.fromkeys(a for a in args if not a.startswith("-")))
    flags = {a for a in args if a.startswith("-")}
    if flags - {"--yes", "--window"} or ("--window" in flags and len(args) > 1) or (flags and not names and "--yes" in flags):
        print(EXTRAS_USAGE)
        return 1
    unknown = [name for name in names if name not in EXTRAS_BY_KEY]
    if unknown:
        print(f"There is no extra called {', '.join(unknown)}. See them with: aiov2_ctl --extras")
        return 1
    if "--window" in flags:
        from .install import run_installer
        return run_installer(extras=True)
    if not names:
        print(format_extras())
        return 0
    chosen = [EXTRAS_BY_KEY[name] for name in names]
    if "--yes" not in flags:
        for extra in chosen:
            print((extras_review([extra_plan(extra)]) if extra.kind == "source" else extra_howto(extra)) + "\n")
        if any(extra.kind == "source" for extra in chosen):
            print(f"Nothing was changed. To run this: sudo aiov2_ctl --extras {' '.join(names)} --yes")
        return 0
    wanted = [extra for extra in chosen if extra.kind == "source"]
    for extra in chosen:
        if extra.kind != "source":
            print(extra_howto(extra) + f"\n\n{extra.title} is set up by hand, so nothing was run for it.\n")
    if not wanted:
        return 1
    if (os.geteuid() if euid is None else euid) != 0:
        rerun_with_sudo(["--extras", *names, "--yes"])
    try:
        lock = acquire_privileged_lock()
    except (AlreadyRunning, OSError) as exc:
        print(str(exc))
        return 1
    results = []
    try:
        for number, extra in enumerate(wanted, 1):
            print(f"Extra {number} of {len(wanted)}: {extra.title}", flush=True)
            plan = extra_plan(extra)
            print(extras_review([plan]) + "\n", flush=True)
            status, words = run_extra(plan, True, run)
            label = {"done": "installed", "failed": "not installed", "refused": "not installed"}[status]
            results.append((status, f"{extra.title}: {label}" + (f". {words}" if words else ".")))
            print("Finished: " + results[-1][1] + "\n", flush=True)
    finally:
        release_lock(lock)
    print("Result")
    for _status, line in results:
        print("  " + line)
    return 0 if len(wanted) == len(chosen) and all(status == "done" for status, _ in results) else 1


def extras_progress(text: str) -> tuple[int, str]:
    """How far a run has got, from what it has printed: a percentage and what it is doing."""
    started = re.findall(r"^Extra (\d+) of (\d+): (.+)$", text, re.M)
    if not started:
        return 3, "Asking for root."
    number, count, title = int(started[-1][0]), max(1, int(started[-1][1])), started[-1][2]
    share = 100 / count
    tail = text[text.rindex(f"Extra {number} of {count}: "):]
    part = 0.9 if "Finished: " in tail else 0.6 if re.search(r"^(Unpacking|Setting up) ", tail, re.M) else 0.2
    return min(99, int(share * (number - 1 + part))), f"{title} ({number} of {count})"


def extras_results(text: str) -> list[str]:
    """The plain result lines at the end of a run."""
    _, found, tail = text.replace("\r\n", "\n").rpartition("\nResult\n")
    return [line.strip() for line in tail.splitlines() if line.startswith("  ")] if found else []


def build_extras_page(how: str | None, program: str | None = None, on_back: Callable[[], object] | None = None,
                      on_close: Callable[[], object] | None = None, installed: Callable[[Extra], bool] = extra_installed,
                      plan_for: Callable[[Extra], ExtraPlan] | None = None,
                      style: Callable[[Any, str], object] | None = None) -> "QWidget":
    """The installer's last step as a page: a list to tick, the exact commands, then the run and its results.
    `style` gives a key its tone, as the installer window does for its own."""
    from PyQt6.QtCore import QProcess, Qt
    from PyQt6.QtWidgets import (QApplication, QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPlainTextEdit,
                                 QProgressBar, QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget)
    program = program or CONTROLLER_PATH
    release, machine = (extras_release(), extras_machine()) if plan_for is None else ("", "")
    make_plan = plan_for or (lambda extra: extra_plan(extra, release, machine))

    def words(text: str, name: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName(name)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        return label

    class ExtrasPage(QWidget):
        def __init__(self) -> None:
            super().__init__()
            self.process: QProcess | None = None
            self.boxes: dict[str, QCheckBox] = {}
            self.how_keys: dict[str, QPushButton] = {}
            self.states: dict[str, QLabel] = {}
            self.stack = QStackedWidget()
            layout = QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(self.stack)
            for page in (self.list_page(), self.review_page(), self.result_page()):
                self.stack.addWidget(page)
            self.show_states()

        def key(self, text: str, tone: str, pressed: Callable[[], object], small: bool = False) -> QPushButton:
            button = QPushButton(text)
            if small:
                button.setProperty("aceCompact", True)
            button.setProperty("aceTone", tone)
            button.clicked.connect(lambda _=False: pressed())
            return button

        def list_page(self) -> QWidget:
            page = QWidget()
            col = QVBoxLayout(page)
            col.addWidget(words(EXTRAS_TITLE, "heading"))
            col.addWidget(words(EXTRAS_ABOUT, "summary"))
            inner = QWidget()
            grid = QGridLayout(inner)
            grid.setColumnStretch(0, 1)
            grid.setVerticalSpacing(2)
            row = 0
            for kind, title in (("source", "Installed for you after a yes"), ("manual", "Set up by hand")):
                grid.addWidget(words(title, "message"), row, 0, 1, 2)
                row += 1
                for extra in (e for e in EXTRAS if e.kind == kind):
                    if kind == "source":
                        box = QCheckBox(extra.title)
                        box.toggled.connect(lambda _on: self.count())
                        self.boxes[extra.key] = box
                        grid.addWidget(box, row, 0)
                    else:
                        grid.addWidget(words(extra.title, "message"), row, 0)
                    state = QLabel()
                    state.setObjectName("note")
                    self.states[extra.key] = state
                    side = QHBoxLayout()
                    side.addWidget(state)
                    if kind == "manual":
                        show = self.key("Show how", "plain", lambda e=extra: self.show_how(e), small=True)
                        show.setAccessibleName(f"Show how to set up {extra.title}")
                        self.how_keys[extra.key] = show
                        side.addWidget(show)
                    grid.addLayout(side, row, 1, Qt.AlignmentFlag.AlignRight)
                    about = words(extra_details(extra), "summary")
                    about.setContentsMargins(34, 0, 0, 8)
                    grid.addWidget(about, row + 1, 0, 1, 2)
                    row += 2
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setWidget(inner)
            col.addWidget(scroll, 1)
            self.message = words("", "message")
            col.addWidget(self.message)
            keys = QHBoxLayout()
            self.back_button = self.key("Back", "back", on_back or (lambda: None))
            self.close_key = self.key("Close", "plain", on_close or (lambda: None))
            self.review_button = self.key("Review the commands", "go", self.review)
            keys.addWidget(self.back_button)
            keys.addStretch(1)
            keys.addWidget(self.close_key)
            keys.addWidget(self.review_button)
            col.addLayout(keys)
            return page

        def review_page(self) -> QWidget:
            page = QWidget()
            col = QVBoxLayout(page)
            self.review_head = words("", "heading")
            col.addWidget(self.review_head)
            self.review_text = QPlainTextEdit()
            self.review_text.setReadOnly(True)
            self.review_text.setTabChangesFocus(True)
            col.addWidget(self.review_text, 1)
            self.review_note = words("", "message")
            col.addWidget(self.review_note)
            keys = QHBoxLayout()
            self.no_button = self.key("Back to the extras", "back", self.show_list)
            self.copy_button = self.key("Copy", "plain", self.copy)
            self.yes_button = self.key("Yes, install these", "go", self.start)
            keys.addWidget(self.no_button)
            keys.addStretch(1)
            keys.addWidget(self.copy_button)
            keys.addWidget(self.yes_button)
            col.addLayout(keys)
            return page

        def result_page(self) -> QWidget:
            page = QWidget()
            col = QVBoxLayout(page)
            self.run_head = words("", "heading")
            col.addWidget(self.run_head)
            self.stage = words("", "message")
            col.addWidget(self.stage)
            self.bar = QProgressBar()
            self.bar.setRange(0, 100)
            self.bar.valueChanged.connect(self.bar_moved)
            col.addWidget(self.bar)
            self.log = QPlainTextEdit()
            self.log.setReadOnly(True)
            self.log.setTabChangesFocus(True)
            col.addWidget(self.log, 1)
            self.again_button = self.key("Back to the extras", "back", self.show_list)
            keys = QHBoxLayout()
            keys.addWidget(self.again_button)
            keys.addStretch(1)
            self.finish_button = self.key("Close", "plain", on_close or (lambda: None))
            keys.addWidget(self.finish_button)
            col.addLayout(keys)
            return page

        def busy(self) -> bool:
            return self.process is not None and self.process.state() != QProcess.ProcessState.NotRunning

        def chosen(self) -> list[Extra]:
            return [EXTRAS_BY_KEY[key] for key, box in self.boxes.items() if box.isChecked()]

        def show_states(self) -> None:
            """Look again at what is here. Anything installed or not for this system cannot be ticked."""
            for extra in EXTRAS:
                there = installed(extra)
                plan = make_plan(extra)
                self.states[extra.key].setText(extras_state(extra, plan, there))
                box = self.boxes.get(extra.key)
                if box is not None:
                    ready = not there and not plan.problem
                    box.setEnabled(ready)
                    box.setToolTip("" if there else plan.problem)
                    if not ready:
                        box.setChecked(False)
            self.count()

        def count(self) -> None:
            chosen = self.chosen()
            self.message.setText("Ticked: " + ", ".join(extra.title for extra in chosen) + "." if chosen
                                 else "Nothing is ticked. You can leave this step out.")
            self.review_button.setEnabled(bool(chosen))

        def show_list(self) -> None:
            self.show_states()
            self.stack.setCurrentIndex(0)
            self.back_button.setFocus()

        def show_review(self, head: str, text: str, note: str, install: bool) -> None:
            self.review_head.setText(head)
            self.review_text.setPlainText(text)
            self.review_note.setText(note)
            self.yes_button.setVisible(install)
            self.yes_button.setEnabled(install and how is not None)
            self.stack.setCurrentIndex(1)
            self.no_button.setFocus()           # so a stray press goes back and installs nothing

        def review(self) -> None:
            self.asked = [extra.key for extra in self.chosen()]
            if not self.asked:
                return
            note = "Nothing has been changed yet. A yes runs exactly this as root."
            if how is None:
                note = ("This window cannot get root on this system. Run this in a terminal instead: "
                        f"sudo aiov2_ctl --extras {' '.join(self.asked)} --yes")
            self.show_review("These are the exact commands",
                             extras_review(make_plan(EXTRAS_BY_KEY[key]) for key in self.asked), note, True)

        def show_how(self, extra: Extra) -> None:
            self.show_review(extra.title, extra_howto(extra), "You run these yourself. Nothing here runs them.", False)

        def copy(self) -> None:
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(self.review_text.toPlainText())
                self.review_note.setText("Copied.")

        def start(self) -> None:
            if how is None or self.busy() or not self.asked:
                return
            lead = ["sudo", "-n"] if how == "sudo" else ["pkexec"]
            argv = [*lead, "/usr/bin/python3", "-u", program, "--extras", *self.asked, "--yes"]
            self.run_head.setText("Installing extras")
            self.log.setPlainText("")
            self.bar.setValue(0)
            self.stage.setText("Asking for root.")
            self.again_button.setEnabled(False)
            self.finish_button.setEnabled(False)
            self.stack.setCurrentIndex(2)
            self.process = QProcess(self)
            self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
            self.process.readyReadStandardOutput.connect(self.read_output)
            self.process.finished.connect(lambda code, _status: self.finished(code))
            self.process.errorOccurred.connect(
                lambda error: self.finished(127) if error == QProcess.ProcessError.FailedToStart else None)
            self.process.start(argv[0], argv[1:])

        def read_output(self) -> None:
            if self.process is not None:
                self.log.moveCursor(self.log.textCursor().MoveOperation.End)
                self.log.insertPlainText(bytes(self.process.readAllStandardOutput()).decode("utf-8", "replace"))
                self.log.ensureCursorVisible()
                percent, stage = extras_progress(self.log.toPlainText())
                self.bar.setValue(max(self.bar.value(), percent))
                self.stage.setText(stage)

        def bar_moved(self, percent: int) -> None:
            """Tell the look when the filled part has reached the figure, so it stays readable."""
            if bool(self.bar.property("past")) != (percent >= 50):
                self.bar.setProperty("past", percent >= 50)
                look = self.bar.style()
                if look is not None:
                    look.unpolish(self.bar)
                    look.polish(self.bar)

        def finished(self, code: int) -> None:
            results = extras_results(self.log.toPlainText())
            self.run_head.setText("Extras installed" if code == 0 else "Finished, with problems")
            if code == 0:
                self.bar.setValue(100)
            self.stage.setText("\n".join(results) if results else
                               "It did not start: root was refused or the password was not given. Nothing was changed."
                               if code in (126, 127) else "It stopped before the end. The lines below say where.")
            for box in self.boxes.values():
                box.setChecked(False)
            self.again_button.setEnabled(True)
            self.finish_button.setEnabled(True)
            self.finish_button.setFocus()

    page = ExtrasPage()
    if style is not None:
        for button in page.findChildren(QPushButton):
            style(button, str(button.property("aceTone")))
    return page
