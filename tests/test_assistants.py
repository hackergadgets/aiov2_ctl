"""Installing and signing in to the assistants, with pretend tools and no network."""
from pathlib import Path
import subprocess
import sys

import pytest

from ops_agent import assistants


@pytest.fixture
def home(monkeypatch, tmp_path):
    """A bare home and PATH: whatever is installed on the machine running the tests cannot be seen or run."""
    tools = tmp_path / "tools"
    tools.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tools))
    monkeypatch.delenv("NPM_CONFIG_PREFIX", raising=False)
    monkeypatch.setattr(assistants, "_npm_prefix", lambda: None)
    return tmp_path


def tool(folder, name, body="exit 0"):
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / name
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(0o755)
    return str(script)


def test_path_looks_in_the_usual_folders(home, monkeypatch):
    assert assistants.path("claude") is None and assistants.state("claude") == "missing"
    monkeypatch.setattr(assistants, "_npm_prefix", lambda: str(home / "npm"))
    by_npm = tool(home / "npm/bin", "claude")
    assert assistants.path("claude") == by_npm
    monkeypatch.setenv("NPM_CONFIG_PREFIX", str(home / "own"))
    by_env = tool(home / "own/bin", "claude")
    assert assistants.path("claude") == by_env
    local = tool(home / ".local/bin", "claude")
    assert assistants.path("claude") == local
    on_path = tool(home / "tools", "claude")
    assert assistants.path("claude") == on_path
    with pytest.raises(ValueError):
        assistants.path("rm")


@pytest.mark.parametrize("name, words", [("claude", "auth status"), ("codex", "login status")])
def test_state_goes_by_the_exit_code_and_keeps_no_output(home, monkeypatch, name, words):
    for code, want in ((0, "ready"), (1, "signed-out"), (2, "unknown")):
        tool(home / "tools", name, f'[ "$*" = "{words}" ] || exit 9\necho secret; echo secret >&2\nexit {code}')
        assert assistants.state(name) == want
    seen = {}

    def run(argv, **kwargs):
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(argv, 1)
    monkeypatch.setattr(assistants.subprocess, "run", run)
    assert assistants.state(name) == "unknown"
    assert seen["stdout"] == seen["stderr"] == subprocess.DEVNULL and "capture_output" not in seen


@pytest.mark.parametrize("name", assistants.KNOWN)
def test_commands_never_skip_permissions(home, name):
    argv = [*assistants.sign_in_command(name), *assistants.sign_in_command(name, True), *assistants.mcp_command(name)]
    text = " ".join(argv).lower()
    for flag in ("dangerously", "bypass", "yolo", "full-auto", "sudo", "api-key", "token"):
        assert flag not in text
    assert "https://" in assistants.install_plan(name)[0]


def test_sign_in_commands(home):
    claude, codex = tool(home / ".local/bin", "claude"), tool(home / ".local/bin", "codex")
    assert assistants.sign_in_command("claude") == [claude, "auth", "login"]
    assert assistants.sign_in_command("codex") == [codex, "login"]
    assert assistants.sign_in_command("codex", with_code=True) == [codex, "login", "--device-auth"]


def test_mcp_command_can_be_run_twice(home):
    script = str(Path(assistants.__file__).resolve().parents[1] / "tools/aio-mcp.py")
    assert assistants.server_script() == script and Path(script).is_file()
    codex = tool(home / "tools", "codex")
    assert assistants.mcp_command("codex") == [codex, "mcp", "add", "aio", "--", sys.executable, script]
    # A Claude Code that refuses a name it has, as the real one does.
    tool(home / "tools", "claude", f'''entry="{home}/entry"
case "$2" in
  remove) [ "$*" = "mcp remove --scope user aio" ] && [ -e "$entry" ] || exit 1; /bin/rm "$entry";;
  add) [ -e "$entry" ] && exit 1; echo "$*" > "$entry";;
esac''')
    for _ in range(2):
        assistants.connect("claude")
        assert (home / "entry").read_text().strip() == \
            f"mcp add --scope user --transport stdio aio -- {sys.executable} {script}"
    tool(home / "tools", "claude", "exit 1")
    with pytest.raises(RuntimeError, match="did not accept"):
        assistants.connect("claude")


@pytest.fixture
def installer(home, monkeypatch):
    """The download step writes whatever the test puts in `installer.body`."""
    class Fake:
        body = "#!/bin/sh\n"
    monkeypatch.setenv("PATH", f"{home}/tools:/usr/bin:/bin")
    monkeypatch.setattr(assistants.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(assistants.platform, "machine", lambda: "aarch64")
    monkeypatch.setattr(assistants.shutil, "disk_usage", lambda _: type("Usage", (), {"free": 10 ** 12}))

    def fetch(url, target):
        assert url.startswith("https://")
        (home / "body").write_text(Fake.body)
        return ["/bin/cp", str(home / "body"), target]
    monkeypatch.setattr(assistants, "_fetch_command", fetch)
    return Fake


def test_install_runs_the_installer_and_reports(home, installer, monkeypatch):
    monkeypatch.setattr(assistants, "path", lambda name: next(iter(map(str, home.glob(f".local/bin/{name}"))), None))
    installer.body = ('#!/bin/sh\nprintf "\\033[1mFetching\\033[0m\\n"\n[ "$CODEX_NON_INTERACTIVE" = 1 ] || exit 3\n'
                      'mkdir -p "$HOME/.local/bin"\necho "#!/bin/sh" > "$HOME/.local/bin/codex"\n')
    lines = []
    assert assistants.install("codex", lines.append) == str(home / ".local/bin/codex")
    assert "Fetching" in lines


@pytest.mark.parametrize("body, words", [("<html>", "did not send an installer"),
                                         ("#!/bin/sh\necho Out of memory\nexit 1\n", "Out of memory"),
                                         ("#!/bin/sh\nexit 0\n", "is not there")])
def test_install_failures_say_why(home, installer, monkeypatch, body, words):
    monkeypatch.setattr(assistants, "path", lambda name: None)
    installer.body = body
    with pytest.raises(RuntimeError, match=words):
        assistants.install("claude")


def test_install_refuses_before_downloading(home, installer, monkeypatch):
    monkeypatch.setattr(assistants, "_fetch_command", lambda *_: pytest.fail("downloaded"))
    monkeypatch.setattr(assistants.shutil, "disk_usage", lambda _: type("Usage", (), {"free": 1000}))
    with pytest.raises(RuntimeError, match="free space"):
        assistants.install("claude")
    monkeypatch.setattr(assistants.platform, "machine", lambda: "armv7l")
    with pytest.raises(RuntimeError, match="64-bit"):
        assistants.install("claude")
    monkeypatch.setattr(assistants.os, "geteuid", lambda: 0)
    with pytest.raises(RuntimeError, match="not as root"):
        assistants.install("claude")


def test_the_download_stays_on_https(home):
    with pytest.raises(RuntimeError, match="curl"):
        assistants._fetch_command("https://example.com", "/x")
    tool(home / "tools", "curl")
    argv = assistants._fetch_command("https://example.com", "/x")
    assert argv[argv.index("--proto") + 1] == argv[argv.index("--proto-redir") + 1] == "=https"
