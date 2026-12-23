"""The assistant gets the kit's own controls and nothing else, and a remote one is asked only after a yes."""
import json
import sys
import threading
import time

import pytest

from ops_agent import squelch_agent as sa

ID = "550e8400-e29b-41d4-a716-446655440000"


def init(tools=("mcp__aio__status", "EndConversation"), servers=({"name": "aio", "status": "connected"},)):
    return {"type": "system", "subtype": "init", "tools": list(tools), "mcp_servers": list(servers)}


def fake_claude(tmp_path, events, tail=""):
    """A stand-in that keeps what it was given and prints these JSON lines."""
    tool = tmp_path / "claude"
    tool.write_text(f"#!{sys.executable}\nimport json, os, sys, time\n"
                    f"json.dump([sys.argv[1:], sys.stdin.read(), os.getcwd()], open({str(tmp_path / 'seen')!r}, 'w'))\n"
                    f"for e in json.loads({json.dumps(events)!r}):\n    print(json.dumps(e), flush=True)\n{tail}\n")
    tool.chmod(0o755)
    return str(tool)


@pytest.fixture(autouse=True)
def private(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def test_the_command_allows_only_the_kits_controls():
    argv = sa.claude_command("/x/claude", ID)

    def after(flag):
        return argv[argv.index(flag) + 1]
    assert argv[:2] == ["/x/claude", "-p"] and "--restricted" in argv and "--strict-mcp-config" in argv
    assert after("--tools") == "" and after("--allowedTools") == "mcp__aio__*" and after("--permission-mode") == "dontAsk"
    assert list(json.loads(after("--mcp-config"))["mcpServers"]) == ["aio"] and after("--resume") == ID
    assert not any("dangerous" in a or "bypass" in a.lower() for a in argv)
    assert "--resume" not in sa.claude_command("/x/claude")


def test_a_question_goes_in_on_standard_input_and_the_answer_comes_back(tmp_path):
    path = fake_claude(tmp_path, [init(), {"type": "result", "is_error": False, "result": "All is \x07well.", "session_id": ID}])
    reply = sa.ask_claude("/config x=1 @/etc/passwd", sa.Job(), path=path)
    argv, stdin, cwd = json.loads((tmp_path / "seen").read_text())
    assert reply.ok and reply.session == ID and reply.text == "All is well."
    assert stdin.startswith("The person said: /config") and "@" not in stdin and not any("passwd" in a for a in argv)
    assert cwd == str(tmp_path / "state/aiov2_ctl/squelch")


@pytest.mark.parametrize("events", [
    [init(("mcp__aio__status", "Bash"))], [init(("Read",))], [init(("mcp__other__x",))], [init(servers=({"name": "mail"},))],
    [{"type": "system", "subtype": "init"}], [{"type": "result", "result": "hi", "is_error": False}], [{"type": "assistant"}],
])
def test_any_other_tool_ends_it_at_once(tmp_path, events):
    path = fake_claude(tmp_path, events, f"time.sleep(40)\nopen({str(tmp_path / 'went-on')!r}, 'w')")
    reply = sa.ask_claude("hello", sa.Job(), path=path)
    assert not reply.ok and "more than the kit's own controls" in reply.text
    assert not (tmp_path / "went-on").exists()


def test_not_signed_in_and_no_answer(tmp_path):
    path = fake_claude(tmp_path, [{"type": "result", "is_error": True, "result": "Invalid API key. Please run /login"}])
    assert sa.ask_claude("hello", sa.Job(), path=path).text == sa.SIGNED_OUT
    path = fake_claude(tmp_path, [init()], "sys.exit(1)")
    assert "2.1.248" in sa.ask_claude("hello", sa.Job(), path=path).text


def test_it_can_be_stopped_and_has_a_time_limit(tmp_path):
    job, out = sa.Job(), []
    path = fake_claude(tmp_path, [init()], "time.sleep(60)")
    thread = threading.Thread(target=lambda: out.append(sa.ask_claude("hello", job, path=path)))
    thread.start()
    end = time.monotonic() + 15
    while job.proc is None and time.monotonic() < end:
        time.sleep(.01)
    job.stop()
    thread.join(15)
    assert out and not out[0].ok and out[0].text.startswith("Stopped.") and job.proc.poll() is not None
    ran = sa.run([sys.executable, "-c", "import time; time.sleep(60)"], "", .3, sa.Job())
    assert ran.why == "time" and ran.code is not None


@pytest.mark.parametrize("said,question,want", [
    ("DO: tune to 98.8 MHz", "I fancy ninety eight point eight", ("tune", {"mhz": 98.8})),
    ("DO: play radio sheffield", "any chance of radio sheffield", ("play_station", {"query": "radio sheffield"})),
    ("DO: turn on GPS", "get the gps on would you", ("rail", {"name": "GPS", "on": True})),
    ("DO: turn off GPS", "get the gps on would you", None),
    ("DO: tune to 145.5", "tune to something nice", None),                   # a number it made up
    ("DO: play capital fm", "play something", None),
    ("DO: tune to 98.8", "transmit on 98.8", None),
    ("DO: rm -rf /", "tidy up", None), ("PASS", "why", None), ("", "why", None), ("Sure! I did it.", "why", None),
])
def test_the_local_model_only_picks_from_what_was_said(said, question, want):
    reply = sa.read_local(said, question)
    assert (reply.action if reply else None) == want


def test_the_local_model_may_answer():
    assert sa.read_local("SAY: It is a mode.\nTwo lines.", "what is am").text == "It is a mode.\nTwo lines."


def test_the_order_and_the_yes():
    asked = []

    def local(question, job, tabs):
        asked.append("local")

    def claude(question, job, session):
        asked.append("claude " + session)
        return sa.Reply(True, "yes", sa.CLAUDE)
    how = dict(local=local, claude=claude, state_of=lambda _n: "ready", quiet=lambda: False)
    first = sa.ask("why", **how)
    assert first.consent == "claude" and asked == ["local"]
    assert sa.ask("why", allowed=("claude",), skip_local=True, session="s", **how).text == "yes" and asked == ["local", "claude s"]
    assert not sa.ask("why", sa.LOCAL, allowed=("claude",), **how).ok and asked[-1] == "local"
    assert sa.ask("why", sa.CLAUDE, allowed=("claude",), **how).ok and asked[-1] == "claude "
    count = len(asked)
    assert "power" in sa.ask("why", sa.LOCAL, local_block="No power reading.", **how).text
    for state in ("missing", "signed-out"):
        reply = sa.ask("why", sa.CLAUDE, allowed=("claude",), **dict(how, state_of=lambda _n, s=state: s))
        assert not reply.ok and reply.setup == sa.CLAUDE
    assert "Radio silence" in sa.ask("why", sa.CLAUDE, allowed=("claude",), **dict(how, quiet=lambda: True)).text
    assert len(asked) == count


def test_replies_are_plain_and_spoken_briefly():
    assert sa.plain("a\x07b") == "a b" and len(sa.plain("x" * 9000)) <= sa.LONGEST_REPLY
    assert sa.brief("**One.** Two! Three? Four.") == "One. Two!"
    assert len(sa.brief("word " * 400)) <= 220 and "http" not in sa.brief("See https://example.org/x now.")


def test_codex_gets_only_the_kits_controls(tmp_path, monkeypatch):
    known = {"shell_tool", "apps", "something_new"}
    argv = sa.codex_command("codex", "/empty", known)
    joined = " ".join(argv)
    assert argv[1] == "exec" and argv[-1] == "-" and argv[argv.index("--sandbox") + 1] == "read-only"
    assert {"--ignore-user-config", "--ignore-rules", "--ephemeral", "--no-subagents"} <= set(argv)
    off = {argv[i + 1] for i, word in enumerate(argv) if word == "--disable"}
    assert off == {"shell_tool", "apps"}                    # never one this version does not know
    assert 'approval_policy="never"' in argv and 'web_search="disabled"' in argv
    assert "bypass" not in joined and "danger" not in joined and "workspace-write" not in joined
    monkeypatch.setattr(sa, "private_folder", lambda: tmp_path)

    def runner(events, code=0):
        def run(argv, text, limit, job, seen, cwd, env):
            for event in events:
                if seen(json.dumps(event).encode()) is False:
                    return sa.Ran(why="refused")
            return sa.Ran(code=code)
        return run

    def ask(*events, code=0, features=known):
        return sa.ask_codex("hello", sa.Job(), path="codex", runner=runner(events, code), features=lambda _p: features)

    def item(kind, **more):
        return {"type": "item.completed", "item": {"type": kind, **more}}
    good = ask({"type": "thread.started"}, item("mcp_tool_call", server="aio"), item("agent_message", text="Tuned."))
    assert good.ok and good.text == "Tuned." and good.agent == sa.CODEX
    for bad in (item("command_execution"), item("file_change"), item("web_search"), item("mcp_tool_call", server="other"), item("new_kind")):
        assert "stopped it" in ask(bad, item("agent_message", text="done")).text
    script = {"type": "item.completed", "item": {"type": "tool_call", "tool": "exec"}}
    tool = item("mcp_tool_call", server="aio")
    assert ask(script, tool, item("agent_message", text="Tuned.")).text == "Tuned."
    assert "stopped it" in ask(script, item("mcp_tool_call", server="other"), item("agent_message", text="x")).text
    assert "stopped it" in ask(item("tool_call", tool="write_file"), item("agent_message", text="x")).text
    assert ask({"type": "turn.failed", "error": {"message": "401 Unauthorized"}}, code=1).setup == sa.CODEX
    assert "cannot be limited" in ask(item("agent_message", text="x"), features=set()).text


def test_automatic_uses_whichever_assistant_is_signed_in():
    asked = []

    def remote(name):
        return lambda question, job, session: asked.append(name) or sa.Reply(True, "yes", name)
    how = dict(local=lambda *_a: None, claude=remote("claude"), codex=remote("codex"), quiet=lambda: False,
               allowed=("claude", "codex"))
    for claude, codex, want in (("ready", "ready", "claude"), ("signed-out", "ready", "codex"), ("missing", "ready", "codex"),
                                ("ready", "missing", "claude")):
        assert sa.ask("why", state_of=lambda n, c=claude, x=codex: {"claude": c, "codex": x}[n], **how).agent == want
        assert asked[-1] == want
    assert sa.ask("why", sa.CODEX, state_of=lambda _n: "ready", **how).agent == "codex"
    first = sa.ask("why", state_of=lambda n: "ready" if n == "codex" else "missing", **dict(how, allowed=("claude",)))
    assert first.consent == "codex"                         # a yes to one company is not a yes to the other
