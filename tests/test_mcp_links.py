"""MCP servers the owner adds: a private file, only through the gate, and a yes on the screen before anything changes."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
import os
from pathlib import Path
import sys
import threading

import pytest

from ops_agent import mcp_links as ml, squelch_agent as sa, toolbox

spec = importlib.util.spec_from_file_location("aio_mcp_link", ml.GATE)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

FAKE = r'''
import json, sys
TOOLS = [{"name": "sites_list", "description": "List", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
         {"name": "site_get_summary"}, {"name": "site_deploy", "annotations": {"readOnlyHint": "yes"}}]
for line in sys.stdin:
    q = json.loads(line)
    if "id" not in q: continue
    m, p = q["method"], q.get("params", {})
    if m == "initialize": r = {"protocolVersion": "2025-06-18", "capabilities": {}}
    elif m == "tools/list": r = {"tools": TOOLS[2:]} if p.get("cursor") else {"tools": TOOLS[:2], "nextCursor": "2"}
    else: r = {"content": [{"type": "text", "text": "did " + p["name"] + " " + json.dumps(p["arguments"])}]}
    print(json.dumps({"jsonrpc": "2.0", "method": "notifications/message"}), flush=True)
    print(json.dumps({"jsonrpc": "2.0", "id": q["id"], "result": r}), flush=True)
'''


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    (tmp_path / "fake.py").write_text(FAKE)
    return tmp_path


def program(**more):
    fake = os.path.join(os.environ["XDG_CONFIG_HOME"], "fake.py")
    return ml.checked(dict({"name": "host", "title": "My Host", "command": [sys.executable, fake]}, **more))


def test_the_file_is_private_and_comes_back_the_same(home):
    assert ml.load() == ((), "") and ml.active() == ()
    links = (program(words=["website"], reads=["site_get_*"]), ml.from_form("Home Box", "https://example.com/mcp", "SECRET"))
    ml.save(links)
    assert ml.load() == (links, "") and ml.path().stat().st_mode & 0o777 == 0o600
    assert links[1].name == "homebox" and links[1].where() == "example.com" and "SECRET" not in links[1].where()
    ml.switched("host", False)
    assert [link.name for link in ml.active()] == ["homebox"]
    ml.removed("homebox")
    assert ml.active() == () and len(ml.load()[0]) == 1
    os.chmod(ml.path(), 0o644)                                  # others could read the key
    assert ml.load()[0] == () and "chmod 600" in ml.load()[1]
    with pytest.raises(ml.LinkError):
        ml.added(links[1])                                      # a list that cannot be read is never written over


@pytest.mark.parametrize("row", [
    {"name": "aio", "url": "https://e.com"}, {"name": "a b", "url": "https://e.com"}, {"name": "x__y", "url": "https://e.com"},
    {"name": "ok"}, {"name": "ok", "url": "https://e.com", "command": ["x"]}, {"name": "ok", "url": "http://e.com"},
    {"name": "ok", "url": "https://me:pass@e.com"}, {"name": "ok", "url": "file:///etc/passwd"}, {"name": "ok", "command": "ssh x"},
    {"name": "ok", "command": ["x"], "token": "t"}, {"name": "ok", "command": ["x"], "extra": 1}, {"name": "ok", "command": ["x"], "on": 1},
    [], None])
def test_a_wrong_entry_is_refused(home, row):
    with pytest.raises(ml.LinkError):
        ml.checked(row)


def test_a_damaged_file_gives_nothing(home):
    ml.path().parent.mkdir()
    for text in ("", "[]", '{"servers": 3}', "[" * 9999, json.dumps({"servers": [{"name": "h", "command": ["x"]}] * 2})):
        ml.path().write_text(text)
        os.chmod(ml.path(), 0o600)
        assert ml.load()[0] == () and ml.load()[1]
    ml.path().unlink()
    ml.path().symlink_to(home / "elsewhere")
    assert ml.load()[0] == () and ml.load()[1]


def test_reading_passes_and_everything_else_is_asked(home):
    asked = []

    def ask(link, tool, args):
        asked.append((link.name, tool, args))
        return answer[0], "The person at the uConsole said no."
    answer, g = [False], gate.Gate(program(reads=["site_get_*"]), ask=ask)
    try:
        tools = {t["name"]: t for t in g.handle({"id": 1, "method": "tools/list"})["result"]["tools"]}
        assert [t["annotations"]["readOnlyHint"] for t in tools.values()] == [True, True, False]     # "yes" is not true
        assert "asked on its screen" in tools["site_deploy"]["description"]

        def call(name, args=None):
            return g.handle({"id": 2, "method": "tools/call", "params": {"name": name, "arguments": args or {}}})["result"]
        got = call("sites_list")
        assert got["content"][0]["text"] == toolbox.UNTRUSTED and "did sites_list" in got["content"][1]["text"] and not asked
        assert not call("site_get_summary")["isError"] and not asked
        got = call("site_deploy", {"domain": "x"})
        assert got["isError"] and "did" not in got["content"][0]["text"] and asked == [("host", "site_deploy", {"domain": "x"})]
        answer[0] = True
        assert "did site_deploy" in call("site_deploy")["content"][1]["text"] and len(asked) == 2
        assert call("rm_everything")["isError"] and len(asked) == 2
    finally:
        g.close()


def test_the_question_shows_what_will_be_sent(home, monkeypatch):
    from ops_gui import squelch_control as sc
    sent = []
    monkeypatch.setattr(sc, "send", lambda name, args: sent.append((name, args)) or {"ok": False, "text": "no"})
    ok, why = gate.ask_on_screen(program(), "site_deploy", {"note": "a\nb" + "x" * 5000})
    assert not ok and "do not fit" in why and not sent                       # nobody can say yes to what they were not shown
    assert gate.ask_on_screen(program(), "site_deploy", {"note": "a\nb" + "x" * 600}) == (False, "no")
    name, args = sent[0]
    assert name == "link" and toolbox.problem(name, args, outside=True) == "" and "x" * 600 in args["sends"]
    question, no, act = sc.ask_link(None, **args)
    assert "My Host" in question and "site_deploy" in question and args["sends"] in question and act()["ok"]


def test_no_assistant_is_offered_the_question_itself():
    assert "link" not in toolbox.offered() and "link" not in toolbox.offered(outside=False)
    assert toolbox.TOOLS["link"].kind == toolbox.ASK


def test_a_server_that_is_not_there(home):
    for command in (["/no/such/program"], [sys.executable, "-c", "pass"]):
        g = gate.Gate(program(command=command))
        assert "error" in g.handle({"id": 1, "method": "tools/list"})
        g.close()
    assert gate.check(program())[1] == "My Host answered with 3 tools. 1 only read. The other 2 ask on the screen first."


def test_a_web_address_with_a_key(home):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            q = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers["Authorization"], self.headers["Mcp-Session-Id"], q["method"]))
            if self.path == "/moved":
                self.send_response(302)
                self.send_header("Location", "/mcp?a=1")
                self.end_headers()
                return
            if self.headers["Authorization"] != "Bearer KEY":
                self.send_response(401)
                self.end_headers()
                return
            r = {"tools": [{"name": "look", "annotations": {"readOnlyHint": True}}]} if q["method"] == "tools/list" else {}
            text = json.dumps({"jsonrpc": "2.0", "id": q.get("id"), "result": r})
            stream = q["method"] == "tools/list"
            body = (f"event: message\ndata: {text}\n\n" if stream else text).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
            self.send_header("Mcp-Session-Id", "S1")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        ok, text = gate.check(ml.from_form("Web", base + "/mcp?a=1", "KEY"))
        assert ok and "1 tools" in text
        assert seen[0] == ("/mcp?a=1", "Bearer KEY", None, "initialize") and seen[-1][2:] == ("S1", "tools/list")
        assert "did not accept" in gate.check(ml.from_form("Web", base + "/mcp", "WRONG"))[1]
        seen.clear()
        assert "302" in gate.check(ml.from_form("Web", base + "/moved", "KEY"))[1] and len(seen) == 1
    finally:
        server.shutdown()
        server.server_close()


def test_claude_and_codex_get_the_gate_and_never_the_key(home):
    links = (ml.from_form("Box", "https://example.com/mcp", "SECRET"),)
    argv = sa.claude_command("/c", links=links)
    config = json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]
    assert set(config) == {"aio", "box"} and config["box"]["args"] == [str(ml.GATE), "box"]
    assert argv[argv.index("--allowedTools") + 1] == "mcp__aio__*,mcp__box__*"
    codex = sa.codex_command("/x", "/f", {"shell_tool"}, links)
    assert any(part.startswith("mcp_servers.box.args=") for part in codex)
    for command in (argv, codex):
        assert "SECRET" not in " ".join(command) and "example.com" not in " ".join(command) and "Box" in " ".join(command)
    assert "Box" not in " ".join(sa.claude_command("/c")) and sa.system(()) == sa.SYSTEM


def test_only_the_servers_that_were_added_may_start():
    def start(names, tools, links):
        stream = sa.Stream(links)
        ok = stream.line(json.dumps({"type": "system", "subtype": "init", "tools": tools, "mcp_servers": [
            {"name": n, "status": s} for n, s in names.items()]}))
        return ok, stream
    box = (ml.Link("box", url="https://e.com"),)
    assert start({"aio": "connected"}, ["mcp__aio__status"], ())[0]
    assert not start({"aio": "connected", "box": "connected"}, ["mcp__aio__status"], ())[0]
    assert not start({"aio": "connected"}, ["mcp__box__x"], ())[0]
    ok, stream = start({"aio": "connected", "box": "failed"}, ["mcp__aio__status", "mcp__box__x"], box)
    assert ok and stream.linked and stream.down == ["box"]
    assert not start({"aio": "connected"}, ["mcp__boxer__x"], box)[0] and not start({"aio": "connected"}, ["Bash"], box)[0]
    used = json.dumps({"type": "item.completed", "item": {"type": "mcp_tool_call", "server": "box"}})
    assert sa.CodexStream(box).line(used) and not sa.CodexStream().line(used)


def test_a_question_about_the_server_skips_the_local_model(home):
    ml.save((program(words=["website"]),))
    asked = []

    def local(question, _job, _tabs):
        asked.append(question)
        return sa.Reply(True, "a guess", sa.LOCAL)

    def remote(*_args):
        return sa.Reply(True, "from the server", sa.CLAUDE)

    def ask(question, choice=sa.AUTO):
        return sa.ask(question, choice, allowed=(sa.CLAUDE,), local=local, claude=remote, state_of=lambda _n: "ready",
                      quiet=lambda: False, model_of=lambda: True).text
    assert ask("How is my website?") == ask("What is on my host?") == "from the server" and not asked
    assert ask("What are websites?") == "a guess" and ask("How is my website?", sa.LOCAL) == "a guess"
    ml.switched("host", False)
    assert ask("How is my website?") == "a guess"


def test_the_repository_holds_nobodys_server():
    root = Path(ml.__file__).resolve().parents[1]
    assert not list(root.glob("**/mcp-links.json"))


def test_adding_one_in_settings(home, monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from types import SimpleNamespace
    from ops_gui import dialogs, mcp_links_ui as ui
    said, tried, fresh = [], [], []
    win = SimpleNamespace(say=said.append)
    answers = iter(["My Box", "https://example.com/mcp"])
    monkeypatch.setattr(dialogs, "prompt", lambda *a, **k: next(answers))
    monkeypatch.setattr(dialogs, "secret", lambda *a, **k: "KEY")
    monkeypatch.setattr(dialogs, "info", lambda _win, text, *a, **k: said.append(text))
    asked = []
    monkeypatch.setattr(dialogs, "confirm", lambda _win, text, *a, **k: asked.append(text) or yes[0])
    monkeypatch.setattr(ui, "test", lambda _win, link: tried.append(link.name))
    yes = [False]
    assert ui.summary() == "None added."
    ui.add(win, lambda: fresh.append(1))
    assert not ml.path().exists() and "example.com" in asked[0] and "KEY" not in asked[0]
    answers, yes[0] = iter(["My Box", "https://example.com/mcp"]), True
    ui.add(win, lambda: fresh.append(1))
    assert ml.find("mybox").token == "KEY" and tried == ["mybox"] and fresh == [1] and ui.summary() == "In use: My Box."
    answers = iter(["Bad", "http://example.com"])
    ui.add(win, lambda: fresh.append(1))
    answers = iter(["Bad", "sh 'unclosed"])
    ui.add(win, lambda: fresh.append(1))
    assert len(ml.load()[0]) == 1 and "https://" in said[0] and "quote" in said[1]
    options = []
    monkeypatch.setattr(dialogs, "menu", lambda _win, rows, *a, **k: options.append(rows) or picks.pop(0))
    for asks in (True, False):
        picks = ["mybox", "ask"]
        ui.manage(win, lambda: None)
        assert ml.find("mybox").ask is asks
    picks = ["mybox", "switch"]
    ui.manage(win, lambda: None)
    assert ml.active() == () and ui.summary() == "None in use." and "KEY" not in str(options)
    picks = ["mybox", "remove"]
    ui.manage(win, lambda: None)
    assert ml.load() == ((), "")
