"""Check a release against the checksums published with it, and that it starts, before anything is switched.

An update is a git commit, picked by its release tag. A release may also carry a SHA256SUMS file, attached on
GitHub, which names the release, the commit it was published from and the SHA-256 of every tracked file. It is
compared with the commit that was fetched, read straight from git's objects, before the checkout moves and
before root is asked for. So a tag moved after publishing, a damaged copy or a cut-off checksum file is refused.

What it does not prove: the file sits on the same GitHub account as the tag, so somebody who controls that
account could replace both. Signed tags (require_signed_updates) are the protection against that.
"""
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable

CHECKSUMS_NAME = "SHA256SUMS"
CHECKSUMS_LIMIT = 4 * 1024 * 1024
RELEASE_CHECK_PATH = str(Path(os.path.expanduser("~/.config")) / "aiov2_ctl" / "release_check.json")
RELEASE_CHECK_OUTCOMES = ("verified", "not-provided", "refused")
NEW_VERSION_TIMEOUT = 60.0
_CHECKSUM_LINE = re.compile(r"([0-9a-f]{64})  (.+)")
_CHECKSUM_HEADER = re.compile(r"# (release|commit) (\S+)")
_OBJECT_ID = re.compile(r"[0-9a-f]{40}")


def _git_bytes(repo: str | Path, *args: str, stdin: Any = subprocess.DEVNULL, stdout: Any = subprocess.PIPE,
               timeout: float = 30) -> bytes:
    """Run git on a checkout's own objects. Raises OSError with a plain reason when it does not work."""
    try:
        done = subprocess.run(["git", "--no-replace-objects", *args], cwd=repo, stdin=stdin, stdout=stdout,
                              stderr=subprocess.DEVNULL, check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise OSError("git took too long to read the release") from None
    if done.returncode:
        raise OSError("git could not read the release")
    return done.stdout or b""


def commit_checksums(repo: str | Path, commit: str) -> dict[str, str]:
    """The SHA-256 of every file tracked in `commit`, by path. Reads git's objects and never the working files,
    so local edits and line ending settings make no difference. A symbolic link counts as the text it holds."""
    entries = []
    for entry in _git_bytes(repo, "ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0"):
        if entry:
            info, name = entry.split(b"\t", 1)
            _, kind, oid = info.decode("ascii").split()
            if kind != "blob":
                raise ValueError(f"{os.fsdecode(name)!r} is not a file")
            entries.append((oid, name.decode("utf-8")))
    sums = {}
    with tempfile.TemporaryFile() as wanted, tempfile.TemporaryFile() as content:
        wanted.write("".join(oid + "\n" for oid, _ in entries).encode("ascii"))
        wanted.seek(0)
        _git_bytes(repo, "cat-file", "--batch", stdin=wanted, stdout=content, timeout=300)
        content.seek(0)
        for oid, path in entries:
            head = content.readline().split()
            if len(head) != 3 or head[0] != oid.encode("ascii") or head[1] != b"blob":
                raise OSError("git could not read the release")
            left, digest = int(head[2]), hashlib.sha256()
            while left:
                chunk = content.read(min(left, 1024 * 1024))
                if not chunk:
                    raise OSError("git could not read the release")
                digest.update(chunk)
                left -= len(chunk)
            content.read(1)                                     # the newline git adds after each file
            sums[path] = digest.hexdigest()
    return sums


def format_checksums(tag: str, commit: str, sums: Mapping[str, str]) -> str:
    """The SHA256SUMS file for a release. sha256sum -c reads it too: it skips the two lines that start with #."""
    for path in sums:
        if "\\" in path or not path.isprintable():
            raise ValueError(f"{path!r} cannot be written in a checksum file")
    return f"# release {tag}\n# commit {commit}\n" + "".join(f"{sums[p]}  {p}\n" for p in sorted(sums))


def parse_checksums(data: bytes) -> tuple[str, str, dict[str, str]]:
    """(release, commit, checksums by path) from a SHA256SUMS file. Anything out of place is a ValueError: a
    checksum file that is only partly understood proves nothing."""
    text = data.decode("utf-8")
    if not text.endswith("\n"):
        raise ValueError("it is cut off")
    head: dict[str, str] = {}
    sums: dict[str, str] = {}
    for line in text[:-1].split("\n"):
        if match := _CHECKSUM_HEADER.fullmatch(line):
            key, value, into = match[1], match[2], head
        elif match := _CHECKSUM_LINE.fullmatch(line):
            key, value, into = match[2], match[1], sums
        else:
            raise ValueError("it has a line that is not a checksum")
        if key in into:
            raise ValueError("it lists something twice")
        into[key] = value
    if len(head) != 2 or not _OBJECT_ID.fullmatch(head["commit"]) or not sums:
        raise ValueError("it does not say which release it is for")
    return head["release"], head["commit"], sums


def _some_files(paths: list[str]) -> str:
    more = f" and {len(paths) - 3} more" if len(paths) > 3 else ""
    return ", ".join(paths[:3]) + more


def checksum_problem(tag: str, commit: str, actual: Mapping[str, str],
                     published: tuple[str, str, Mapping[str, str]]) -> str:
    """Why what was fetched is not the published release, in plain words, or '' when it is exactly that."""
    name, published_commit, sums = published
    if name != tag:
        return f"Its checksum file is for a different release ({name})."
    if published_commit != commit:
        return (f"It was published from commit {published_commit[:12]}, but what was fetched is {commit[:12]}. "
                "The release tag may have been moved.")
    changed = sorted(p for p in sums if p in actual and actual[p] != sums[p])
    if changed:
        return "These files are not the ones that were published: " + _some_files(changed) + "."
    missing = sorted(set(sums) - set(actual))
    if missing:
        return "These published files are missing: " + _some_files(missing) + "."
    extra = sorted(set(actual) - set(sums))
    if extra:
        return "These files are not in its checksum file: " + _some_files(extra) + "."
    return ""


def download_checksums(url: str) -> bytes | None:
    """The bytes at `url`, or None when the release has no such file (404). Any other trouble is an OSError."""
    import http.client
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=30) as reply:
            if not reply.geturl().startswith("https://"):
                raise OSError("it was sent over a connection that is not secure")
            data = reply.read(CHECKSUMS_LIMIT + 1)
            length = reply.headers.get("Content-Length")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    except http.client.HTTPException as exc:
        raise OSError(f"the connection failed ({type(exc).__name__})") from exc
    if len(data) > CHECKSUMS_LIMIT:
        raise OSError("it is far too large")
    if length and length.isdecimal() and int(length) != len(data):
        raise OSError("the download was cut off")
    return data


def check_release(repo: str | Path, tag: str, commit: str, web: str | None,
                  get: Callable[[str], bytes | None] = download_checksums) -> tuple[str, str]:
    """(outcome, reason) for the commit an update has picked. A release with no checksum file is 'not-provided'
    and goes on as it always has. Not being able to tell is a refusal, since blocking the download would
    otherwise be a way round the check."""
    if not tag:
        return "not-provided", "This update is not a numbered release, so it has no checksums to check."
    if not web:
        return "not-provided", "This checkout does not come from GitHub, so there are no checksums to check."
    url = f"{web}/releases/download/{tag}/{CHECKSUMS_NAME}"
    for attempt in (1, 2):
        try:
            data = get(url)
            break
        except OSError as exc:
            if attempt == 2:
                return "refused", f"Its checksum file could not be downloaded ({exc}). Try again later."
    if data is None:
        return "not-provided", "This release was published without checksums, so its files were not checked."
    try:
        published = parse_checksums(data)
    except ValueError as exc:
        why = "it is not text" if isinstance(exc, UnicodeError) else exc
        return "refused", f"Its checksum file cannot be used: {why}."
    try:
        reason = checksum_problem(tag, commit, commit_checksums(repo, commit), published)
    except (OSError, ValueError) as exc:
        return "refused", f"Its files could not be checked ({exc})."
    return ("refused", reason) if reason else ("verified", "Every file matches the published checksums.")


def new_version_problem(repo: str | Path, commit: str, python3: str = "/usr/bin/python3",
                        timeout: float = NEW_VERSION_TIMEOUT) -> str:
    """Why the aiov2_ctl in `commit` does not start here, or ''. Only that one file is laid out, on its own in a
    private folder, as it is once installed. --version touches no hardware and changes nothing.

    A version from before --version existed is only compiled: switching back to such a stable has to keep
    working, and an old version must not be handed a flag it does not know."""
    try:
        source = _git_bytes(repo, "cat-file", "blob", f"{commit}:aiov2_ctl.py")
        with tempfile.TemporaryDirectory(prefix="aiov2_ctl-check-") as folder:
            program = Path(folder) / "aiov2_ctl.py"
            program.write_bytes(source)
            asks = b'"--version"' in source
            command = [str(program), "--version"] if asks else [
                "-c", "import sys; compile(open(sys.argv[1], 'rb').read(), sys.argv[1], 'exec')", str(program)]
            done = subprocess.run([python3, "-I", "-B", *command], cwd=folder, stdin=subprocess.DEVNULL,
                                  capture_output=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"The new version did not start within {timeout:g} seconds."
    except OSError as exc:
        return f"The new version could not be tried ({exc})."
    if done.returncode == 0 and (done.stdout.strip() or not asks):
        return ""
    said = done.stderr.decode("utf-8", "replace").strip().splitlines()
    return "The new version does not start" + (f" ({said[-1][:200]})." if said else ".")


def save_release_check(outcome: str, tag: str, commit: str, reason: str) -> None:
    """Remember the check for --update-status. Not being able to save it never changes the answer."""
    record = {"outcome": outcome, "release": tag, "commit": commit, "reason": reason, "checked": time.time()}
    target = Path(RELEASE_CHECK_PATH)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=target.name + ".", dir=target.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(record, stream)
            os.replace(name, target)
        except OSError:
            os.unlink(name)
            raise
    except OSError as exc:
        print(f"Could not save the result of the release check: {exc}")


def load_release_check() -> dict[str, Any] | None:
    """The last check, or None when there is none or it cannot be read."""
    try:
        data = json.loads(Path(RELEASE_CHECK_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("outcome") not in RELEASE_CHECK_OUTCOMES:
        return None
    return {key: data.get(key) for key in ("outcome", "release", "commit", "reason", "checked")}


def forget_old_refusal(commit: str) -> None:
    """Drop a refusal once the channel offers something else and that is what is here, so it is not reported
    for ever."""
    last = load_release_check()
    if last and last["outcome"] == "refused" and last["commit"] != commit:
        try:
            Path(RELEASE_CHECK_PATH).unlink(missing_ok=True)
        except OSError:
            pass


def release_check_line(check: Mapping[str, Any]) -> str:
    """One line of --update-status about the last check."""
    name = check.get("release") or str(check.get("commit") or "")[:12]
    if check.get("outcome") == "refused":
        return f"Refused: {name} was not installed. {check.get('reason')}"
    return f"Release check: {name}. {check.get('reason')}"
