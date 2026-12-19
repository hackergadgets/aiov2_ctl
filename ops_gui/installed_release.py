"""Identify the installed build from local evidence only. Never choose or fetch updates."""
import hashlib
import os
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = Path("/usr/local/bin/aiov2_ctl")
_NUMBER = r"(?:0|[1-9][0-9]*)"
_RELEASE = re.compile(r"refs/(?:tags|aiov2-releases/origin)/(v{0}\.{0}\.{0}(?:-beta\.{0})?)".format(_NUMBER))


def label(build, root=ROOT, controller=CONTROLLER):
    """Only claim a release for a clean checkout and a matching installed controller."""
    def git(*args):
        # Disable optional index writes, lazy object fetching and transport protocols.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0")
        return subprocess.run(["git", "--no-optional-locks", "--no-replace-objects", "-c",
                               "core.fsmonitor=false", *args], cwd=root, env=env, check=True, timeout=5,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout

    try:
        if not (root / ".git").exists():
            return "no local checkout"
        head = git("rev-parse", "--verify", "HEAD").strip().decode("ascii")
        if not head.startswith(build["app"]):
            return "checkout changed"
        if git("status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none"):
            return "local changes"
        refs = git("for-each-ref", "--points-at=" + head, "--format=%(refname)",
                   "refs/tags/v*", "refs/aiov2-releases/origin/v*")
        tags = {m[1] for ref in refs.splitlines() if (m := _RELEASE.fullmatch(ref.decode("ascii", "replace")))}
        if not tags:
            return "no exact local release"
        if len(tags) != 1:
            return "conflicting release labels"
        digest = build["controller_sha256"]
        if not re.fullmatch("[0-9a-f]{64}", digest):
            return "controller fingerprint unavailable"
        if (hashlib.sha256(git("cat-file", "blob", head + ":aiov2_ctl.py")).hexdigest() != digest
                or hashlib.sha256(controller.read_bytes()).hexdigest() != digest):
            return "controller mismatch"
        if git("rev-parse", "--verify", "HEAD").strip().decode("ascii") != head:
            return "checkout changed"
        return tags.pop()
    except (OSError, ValueError, subprocess.SubprocessError):
        return "unknown"


def summary(build):
    return (f"Installed release: {label(build)}\n"
            f"Checkout: {build['app']}   Controller SHA-256: {build['controller_sha256'][:12]}")
