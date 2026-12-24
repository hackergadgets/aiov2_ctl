#!/bin/sh
# Bootstrap for a fresh uConsole: fetch this tool and review the installation plan.
#
#   sh install.sh                      keep your selection, or start with public features except IGA,
#                                      the security tools, amateur radio programs and companion USB permissions
#   sh install.sh --yes                accept that plan without asking
#   sh install.sh --dry-run            show the plan and change nothing (no root needed)
#   sh install.sh --all                install all public features, including IGA
#   sh install.sh --only core,tray     any flags are passed on to: aiov2_ctl --install
#   sh install.sh --pip                install the aiov2-ctl package from PyPI into a venv instead of a checkout
#
# Run it as yourself, not as root: it calls sudo for the one step that needs it, so the installer knows whose
# home the ops app belongs in. With git it keeps a checkout of this repository (one it finds, else a new one in
# ~/aiov2_ctl-ace), which is where the tray's icons come from and what `aiov2_ctl --update` pulls. Without git
# it downloads the one program file instead. What runs as root is this repository's own aiov2_ctl.py and, when
# git is missing and you agree, apt to install git.
set -eu

# The one place this script names the repository it belongs to: owner/name on GitHub. The README's download
# line must name the same one (a test checks it).
REPO="AceMedia/aiov2_ctl"
URL="https://raw.githubusercontent.com/$REPO/main/aiov2_ctl.py"
REPO_URL="https://github.com/$REPO.git"
DIR="${AIOV2_DIR:-$HOME/aiov2_ctl-ace}"
RECORD="${AIOV2_RECORD:-/usr/local/share/aiov2_ctl/install.json}"

die() {
    printf 'install.sh: %s\n' "$*" >&2
    exit 1
}

note() {
    printf 'install.sh: %s\n' "$*"
}

# True when $1 is a git checkout of this repository (and not, say, the project this one was forked from).
ours() {
    [ -n "$1" ] && [ -f "$1/aiov2_ctl.py" ] && [ -e "$1/.git" ] || return 1
    git -C "$1" remote get-url origin 2>/dev/null | grep -Eqi "github\.com[:/]$REPO(\.git)?/?\$"
}

# 1. The right kind of system.
[ -r /etc/os-release ] || die "cannot read /etc/os-release; this is for Debian or Raspberry Pi OS."
ids=$(sed -n -e 's/^ID=//p' -e 's/^ID_LIKE=//p' /etc/os-release | tr -d '"' | tr '\n' ' ')
case " $ids " in
    *debian*|*raspbian*) ;;
    *) die "this is for Debian or Raspberry Pi OS (found: $ids)." ;;
esac
command -v python3 >/dev/null 2>&1 || die "python3 is missing. Install it with: sudo apt install python3"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || die "Python 3.11 or later is required."
[ "$(id -u)" -ne 0 ] || die "run this as yourself, not as root; it asks for sudo when it needs it."

# 2. A private folder that is removed again however this ends.
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
trap 'exit 1' INT TERM

# --pip: install the published package into a private venv instead of using a checkout, then hand over to its
# aiov2-ctl-setup, which runs the same installer for the system step. The venv sees apt's python3-pyqt6 and
# friends (--system-site-packages), so nothing Qt comes from pip. AIOV2_PIP_SPEC picks what pip installs (a
# version, or a local wheel for testing); AIOV2_VENV where the venv goes.
pip=0
for arg in "$@"; do
    case "$arg" in --pip) pip=1 ;; esac
done
if [ "$pip" -eq 1 ]; then
    for arg in "$@"; do
        shift
        [ "$arg" = "--pip" ] || set -- "$@" "$arg"
    done
    venv="${AIOV2_VENV:-$HOME/.local/share/aiov2_ctl/venv}"
    spec="${AIOV2_PIP_SPEC:-aiov2-ctl==2026.12.19}"
    for arg in "$@"; do
        if [ "$arg" = "--dry-run" ]; then
            note "would make $venv, pip install $spec into it, then run: $venv/bin/aiov2-ctl-setup $*"
            exit 0
        fi
    done
    python3 -c 'import venv, ensurepip' 2>/dev/null \
        || die "python3 cannot make a venv here. Install it with: sudo apt install python3-venv"
    [ -x "$venv/bin/python" ] || python3 -m venv --system-site-packages "$venv" || die "could not make $venv."
    [ -f "$venv/pyvenv.cfg" ] || die "expected a virtual environment at $venv"
    note "installing the Python package into $venv"
    "$venv/bin/python" -m pip install --quiet --upgrade -- "$spec" || die "pip could not install $spec."
    rm -rf "$tmp"
    exec "$venv/bin/aiov2-ctl-setup" "$@"
fi

# Use the bootstrap selection unless explicitly overridden: --yes or --dry-run alone do not change what is chosen. A dry
# run changes nothing, so it makes no checkout either.
dry=0
chosen=0
for arg in "$@"; do
    case "$arg" in
        --dry-run) dry=1 ;;
        --all|--only|--without|--pick|--repair) chosen=1 ;;
    esac
done

check_controller() {
    python3 -c 'import py_compile,sys; py_compile.compile(sys.argv[1], cfile=sys.argv[2], doraise=True)' "$file" "$tmp/check.pyc" \
    || die "$file is not valid Python; nothing was run."
}

fetch_controller() {
    printf 'Downloading %s\n' "$URL"
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --proto '=https' --connect-timeout 30 --speed-limit 200 --speed-time 60 -o "$file" "$URL" || die "the download failed."
    elif command -v wget >/dev/null 2>&1; then
        wget -q --timeout=60 --tries=3 -O "$file" "$URL" || die "the download failed."
    else
        die "neither curl nor wget is installed. Install one with: sudo apt install curl"
    fi
}

# git is what gives a checkout. Without it, offer to install it first: --yes agrees, a terminal is asked, and
# with nobody to ask it carries on with the one file.
yes=0
for arg in "$@"; do
    case "$arg" in --yes|-y) yes=1 ;; esac
done
if [ "$dry" -eq 0 ] && ! command -v git >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
    note "git is not installed. With it this tool keeps a checkout: the tray's icons come from it and --update pulls it."
    go=$yes
    if [ "$go" -eq 0 ] && [ -t 0 ]; then
        printf 'Install git now? [Y/n]: '
        read -r answer || answer=n
        case "$answer" in ""|y|Y|yes|Yes) go=1 ;; esac
    fi
    if [ "$go" -eq 1 ]; then
        file="$tmp/aiov2_ctl.py"
        fetch_controller
        check_controller
        note "Checking readiness and previewing the git package transaction."
        if sudo python3 "$file" --features bootstrap-git "$@"; then
            note "git is installed."
        else
            note "git could not be installed; carrying on without a checkout."
        fi
    else
        note "carrying on without git. Install it (sudo apt install git) and run this again to get a checkout."
    fi
fi

# Bring the checkout up to date the way aiov2_ctl --update does, with the checkout's own program from before the
# update: the same release, the same signature check when signed updates are asked for, and the same checksums. A
# checkout too old to have that routine is pulled as it always was. Prints why when it is not updated.
update_checkout() {
    code=0
    GIT_TERMINAL_PROMPT=0 python3 - "$checkout" <<'PY' || code=$?
import runpy
import subprocess
import sys

repo = sys.argv[1]
try:
    tool = runpy.run_path(repo + '/aiov2_ctl.py', run_name='aiov2_ctl')
    fetch, verify, signed = (tool[name] for name in ('fetch_update_target', 'resolve_verified_commit',
                                                     'signed_updates_required'))
    branch = tool['get_git_branch'](repo)
except (KeyError, SyntaxError):
    sys.exit(3)
try:
    if not branch or branch == 'HEAD':
        raise RuntimeError('The checkout is not on a branch.')
    commit, reason = verify(repo, fetch(repo, branch, timeout=300), signed())
    if reason:
        raise RuntimeError(reason)
    if 'release_matches' in tool and not tool['release_matches'](repo, branch, commit):
        sys.exit(1)
except (OSError, RuntimeError) as exc:
    print(f'install.sh: {exc}')
    sys.exit(1)
sys.exit(subprocess.call(['git', '-C', repo, 'merge', '--quiet', '--ff-only', commit], stdout=subprocess.DEVNULL) != 0)
PY
    [ "$code" -eq 3 ] || return "$code"
    GIT_TERMINAL_PROMPT=0 git -c http.lowSpeedLimit=200 -c http.lowSpeedTime=60 -C "$checkout" pull --ff-only >/dev/null 2>&1
}

# 3. Find or make a checkout: the one an earlier install recorded, else the usual folder, else ~/aiov2_ctl (where
# the README has always said to clone it), else a new clone. Each is used only if it is this repository.
checkout=""
if command -v git >/dev/null 2>&1; then
    recorded=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("repo_path") or "")' "$RECORD" 2>/dev/null || true)
    for candidate in "$recorded" "$DIR" "$HOME/aiov2_ctl"; do
        if ours "$candidate"; then
            checkout=$candidate
            break
        fi
    done
    if [ -n "$checkout" ]; then
        if [ "$dry" -eq 1 ]; then
            note "using the checkout in $checkout as it is."
        elif [ -n "$(git -C "$checkout" status --porcelain --untracked-files=no 2>/dev/null)" ]; then
            note "$checkout has changes of your own, so it was not updated; installing what is there."
        elif update_checkout; then
            note "updated the checkout in $checkout."
        else
            note "$checkout could not be updated; installing what is there."
        fi
    elif [ "$dry" -eq 1 ]; then
        :
    elif [ -e "$DIR" ]; then
        note "$DIR is there but is not a checkout of this tool, so it was left alone."
    else
        printf 'Cloning %s into %s\n' "$REPO_URL" "$DIR"
        if GIT_TERMINAL_PROMPT=0 git -c http.lowSpeedLimit=200 -c http.lowSpeedTime=60 clone --quiet "$REPO_URL" "$DIR"; then
            checkout=$DIR
        else
            note "the clone failed; downloading the one program file instead."
        fi
    fi
fi

# 4. Without a checkout, download the one file. The tray then uses a stock icon and --update has nothing to pull.
if [ -n "$checkout" ]; then
    file="$checkout/aiov2_ctl.py"
else
    file="$tmp/aiov2_ctl.py"
    [ -s "$file" ] || fetch_controller
    [ "$dry" -eq 1 ] || note "no checkout was made, so the tray uses a stock icon and --update has nothing to pull."
fi

# 5. Check it is a whole Python file before anything runs it. The compiled copy goes in the private folder.
check_controller

# A dry run or a checkout with local changes can still have an older controller.
# Its plain install keeps recorded choices and leaves IGA, the security tools, amateur radio
# programs and companion USB permissions off on a fresh machine.
if [ "$chosen" -eq 0 ]; then
    if grep -Fq '"--bootstrap"' "$file"; then
        set -- "$@" --bootstrap
    else
        note "Older controller detected. Using its usual installation selection."
    fi
fi

# 6. Install.
# Keep the fonts with the Ops app's own package transaction, including previews and feature selection.
# The controller already lists Spleen; add the fallback and the tools for installing the bundled fonts.
install_code=$(cat <<'PY'
import os
import runpy
import sys

sys.argv = sys.argv[1:]
sys.path.insert(0, os.path.dirname(os.path.abspath(sys.argv[0])))
controller = runpy.run_path(sys.argv[0])
for feature in controller['FEATURES']:
    if feature['key'] == 'app':
        # age encrypts the Files tab's vault.
        feature['apt'] = tuple(dict.fromkeys((*feature['apt'], 'fonts-spleen', 'fonts-terminus', 'fontconfig',
                                              'age')))
    # Mesh channel QR export needs the qrencode tool.
    if feature['key'] in ('mesh', 'lora'):
        feature['apt'] = tuple(dict.fromkeys((*feature['apt'], 'qrencode')))

# The app can still use its bundled font on Debian releases without the bitmap packages.
optional = controller['OPTIONAL_PACKAGES']
optional['app'] = tuple(dict.fromkeys((*optional.get('app', ()), 'fonts-spleen', 'fonts-terminus', 'age')))
for key in ('mesh', 'lora'):
    optional[key] = tuple(dict.fromkeys((*optional.get(key, ()), 'qrencode')))
for package in ('fonts-spleen', 'fonts-terminus'):
    controller['PACKAGE_HINTS'][package] = 'The Ops app can use the other installed fonts.'
controller['PACKAGE_HINTS']['age'] = 'The Files tab vault cannot encrypt or unlock without it.'
controller['PACKAGE_HINTS']['qrencode'] ='Mesh channel QR export is unavailable without it.'

# Install the shipped fonts alongside the app launchers, as the desktop user.
font_script = r'''
changed=0
directory="${XDG_DATA_HOME:-$HOME/.local/share}/fonts/aiov2_ctl"
for font in "$1"/tools/fonts/*.ttf "$1"/tools/fonts/*.otf; do
    [ -f "$font" ] || continue
    name=${font##*/}
    [ ! -e "$directory/$name" ] || continue
    family=$(fc-scan --format '%{family}' "$font") || exit 1
    [ -n "$family" ] || exit 1
    installed=$(fc-list "$family") || exit 1
    [ -z "$installed" ] || continue
    mkdir -p "$directory" || exit 1
    install -m 644 "$font" "$directory/$name" || exit 1
    changed=1
done
if [ "$changed" -eq 1 ]; then
    if [ -f "$1/tools/fonts/OFL.txt" ] && [ ! -e "$directory/OFL.txt" ]; then
        install -m 644 "$1/tools/fonts/OFL.txt" "$directory/OFL.txt" || exit 1
    fi
    fc-cache -f "$directory" || exit 1
fi
'''

def app_launchers(step, ctx):
    status, detail = controller['_act_launchers'](step, ctx)
    if status in ('done', 'already'):
        command = controller['as_user'](ctx['user'], ['sh', '-c', font_script, 'install-fonts', step['path']])
        code, _, error = controller['_run_text'](command, cwd=step['path'], timeout=120)
        if code:
            return 'failed', 'Could not install the bundled fonts: ' + error.strip()
    return status, detail

controller['INSTALL_ACTIONS']['app.launchers'] = app_launchers
controller['main']()
PY
)
if [ -n "$checkout" ] && [ -d "$checkout/ops_gui" ]; then
    note "If the Ops app is selected, its bundled fonts are installed in your fonts folder."
fi
if [ "$dry" -eq 1 ]; then
    printf 'Showing the plan only (no root needed): python3 aiov2_ctl.py --install %s\n\n' "$*"
    if [ -n "$checkout" ] && [ -d "$checkout/ops_gui" ]; then
        python3 -c "$install_code" "$file" --install "$@"
    else
        python3 "$file" --install "$@"
    fi
    exit $?
fi
printf 'About to run as root: sudo python3 %s --install %s\n' "$file" "$*"
printf 'It prints its plan and asks before changing anything.\n\n'
if [ -n "$checkout" ] && [ -d "$checkout/ops_gui" ]; then
    set -- -c "$install_code" "$file" --install "$@"
else
    set -- "$file" --install "$@"
fi
sudo python3 "$@" && {
    # On a successful install, surface the common uConsole fixes without applying any: just say how many
    # there are and how to see them. Nothing here changes the system.
    command -v aiov2_ctl >/dev/null 2>&1 && aiov2_ctl --fixes --count 2>/dev/null || true
    # The app install plan deploys aiov2-phone-link.service from a verified, root-owned copy.
}
