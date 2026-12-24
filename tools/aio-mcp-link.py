#!/usr/bin/env python3
"""The gate between an assistant and one MCP server the owner added: aio-mcp-link.py NAME, or --check NAME to try it.

What the server marks as only reading, or the owner lists as such, goes straight through, unless the owner chose to be
asked every time for that server. Anything else needs a yes on the uConsole's screen every time, with all of what will be
sent on show. The assistant never sees the server's address or key."""
from fnmatch import fnmatchcase
import http.client
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import threading
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ops_agent import mcp_links, toolbox

VERSION = "2025-06-18"
MAX_LINE, MOST_TOOLS, LONGEST_RESULT = 4 * 1024 * 1024, 300, 60000
START_S, CALL_S = 30, 120
LONGEST_SHOWN = 700


class LinkDown(Exception):
    """The server could not be reached or gave no sense. Its words are safe to pass on."""


class Program:
    """An MCP server that is a program, such as `ssh me@example.com mcp`."""

    def __init__(self, command):
        try:
            self.proc = subprocess.Popen(list(command), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            raise LinkDown("The server's command could not be started.") from None
        self.lines = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        while line := self.proc.stdout.readline(MAX_LINE + 1):
            if len(line) > MAX_LINE:
                break
            self.lines.put(line)
        self.lines.put(None)

    def send(self, message, wait_s):
        try:
            self.proc.stdin.write(json.dumps(message).encode() + b"\n")
            self.proc.stdin.flush()
        except OSError:
            raise LinkDown("The server has gone.") from None
        while "id" in message:
            try:
                line = self.lines.get(timeout=wait_s)
            except queue.Empty:
                raise LinkDown("The server took too long.") from None
            if line is None:
                raise LinkDown("The server ended before it answered. Check that you can sign in to it.")
            got = answer_in(line, message["id"])
            if got is not None:
                return got
        return None

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(2)
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except OSError:
            pass


class Web:
    """An MCP server at a web address. A redirect is never followed, so the key goes nowhere else."""

    def __init__(self, url, token):
        mcp_links.check_url(url)
        self.parts, self.token, self.session = urlsplit(url), token, ""

    def send(self, message, wait_s):
        kind = http.client.HTTPSConnection if self.parts.scheme == "https" else http.client.HTTPConnection
        link = kind(self.parts.hostname, self.parts.port, timeout=wait_s)
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.session:
            headers |= {"Mcp-Session-Id": self.session, "MCP-Protocol-Version": VERSION}
        try:
            link.request("POST", (self.parts.path or "/") + (f"?{self.parts.query}" if self.parts.query else ""),
                         json.dumps(message).encode(), headers)
            reply = link.getresponse()
            if reply.status in (401, 403):
                raise LinkDown("The server did not accept the key.")
            if not 200 <= reply.status < 300:
                raise LinkDown(f"The server answered with an error ({reply.status}).")
            self.session = reply.getheader("Mcp-Session-Id") or self.session
            if "id" not in message:
                return None
            size = 0
            stream = "text/event-stream" in (reply.getheader("Content-Type") or "")
            data = b""
            while line := reply.readline(MAX_LINE + 1):
                size += len(line)
                if size > MAX_LINE:
                    raise LinkDown("The server's answer was too long.")
                if not stream:
                    data += line
                elif line.startswith(b"data:"):
                    data += line[5:].strip() + b"\n"
                elif not line.strip():
                    got, data = answer_in(data, message["id"]), b""
                    if got is not None:
                        return got
            got = answer_in(data, message["id"])
            if got is None:
                raise LinkDown("The server gave no answer.")
            return got
        except (OSError, http.client.HTTPException):
            raise LinkDown("The server could not be reached.") from None
        finally:
            link.close()

    def close(self):
        pass


def answer_in(raw, ident):
    """The answer to request `ident` in one message, or None."""
    try:
        got = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return got if isinstance(got, dict) and got.get("id") == ident and ("result" in got or "error" in got) else None


def ask_on_screen(link, tool, args):
    """(yes, why not) from the person at the uConsole."""
    from ops_gui import squelch_control
    shown = "".join(c if c.isprintable() else json.dumps(c)[1:-1] for c in json.dumps(args, ensure_ascii=False))
    if len(shown) > LONGEST_SHOWN:
        return False, (f"That was not sent. The person has to see all of it first, and {len(shown)} characters do not fit on the "
                       f"uConsole's screen. Send at most {LONGEST_SHOWN} at a time.")
    got = squelch_control.send("link", {"server": link.shown[:40], "tool": tool, "sends": shown})
    return got["ok"], got["text"]


class Gate:
    def __init__(self, link, connect=None, ask=ask_on_screen):
        self.link, self.ask, self.tools, self.count = link, ask, None, 0
        self.connect = connect or (lambda: Program(link.command) if link.command else Web(link.url, link.token))
        self.server = None

    def call(self, method, params, wait_s=CALL_S):
        self.count += 1
        got = self.server.send({"jsonrpc": "2.0", "id": self.count, "method": method, "params": params}, wait_s)
        if "error" in got:
            why = got["error"].get("message") if isinstance(got["error"], dict) else ""
            raise LinkDown("The server refused: " + (toolbox.plain(why or "no reason given", 300)))
        return got["result"] if isinstance(got["result"], dict) else {}

    def start(self):
        if self.tools is not None:
            return
        self.server = self.connect()
        self.call("initialize", {"protocolVersion": VERSION, "capabilities": {},
                                 "clientInfo": {"name": "aio-uconsole", "version": "1.0"}}, START_S)
        self.server.send({"jsonrpc": "2.0", "method": "notifications/initialized"}, START_S)
        tools, cursor = {}, None
        for _ in range(20):
            page = self.call("tools/list", {"cursor": cursor} if cursor else {}, START_S)
            for tool in page.get("tools") or ():
                if isinstance(tool, dict) and isinstance(tool.get("name"), str) and tool["name"].isprintable() and \
                        0 < len(tool["name"]) <= 100 and len(tools) < MOST_TOOLS:
                    tools[tool["name"]] = tool
            cursor = page.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                break
        self.tools = tools

    def reads(self, name):
        hints = self.tools[name].get("annotations")
        return (isinstance(hints, dict) and hints.get("readOnlyHint") is True) or \
            any(fnmatchcase(name, pattern) for pattern in self.link.reads)

    def asks(self, name):
        return self.link.ask or not self.reads(name)

    def tool_list(self):
        self.start()
        out = []
        for name, tool in self.tools.items():
            about = str(tool.get("description") or "")[:4000]
            if self.asks(name):
                about += " The person at the uConsole is asked on its screen first."
            schema = tool.get("inputSchema")
            out.append({"name": name, "description": about, "inputSchema": schema if isinstance(schema, dict) else {"type": "object"},
                        "annotations": {"readOnlyHint": self.reads(name)}})
        return out

    def use(self, name, args):
        def failed(text):
            return {"isError": True, "content": [{"type": "text", "text": text}]}
        try:
            self.start()
            if name not in self.tools or not isinstance(args, dict):
                return failed("That server has no such tool.")
            if self.asks(name):
                yes, why = self.ask(self.link, name, args)
                if not yes:
                    return failed(why)
            got = self.call("tools/call", {"name": name, "arguments": args})
        except LinkDown as exc:
            return failed(str(exc))
        parts, room = [toolbox.UNTRUSTED], LONGEST_RESULT
        for part in got.get("content") or ():
            if isinstance(part, dict) and part.get("type") == "text":
                parts.append(str(part.get("text") or "")[:room])
                room -= len(parts[-1])
                if room <= 0:
                    parts.append("The rest was too long and has been left out.")
                    break
        return {"isError": bool(got.get("isError")), "content": [{"type": "text", "text": text} for text in parts]}

    def handle(self, req):
        if not isinstance(req, dict) or not isinstance(req.get("method"), str) or type(req.get("id")) not in (int, str):
            return None
        method, params = req["method"], req.get("params")
        params = params if isinstance(params, dict) else {}
        reply = {"jsonrpc": "2.0", "id": req["id"]}
        if method == "initialize":
            wanted = params.get("protocolVersion")
            reply["result"] = {"protocolVersion": wanted if isinstance(wanted, str) else VERSION, "capabilities": {"tools": {}},
                               "serverInfo": {"name": self.link.name, "version": "1.0"}}
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            try:
                reply["result"] = {"tools": self.tool_list()}
            except LinkDown as exc:
                reply["error"] = {"code": -32000, "message": str(exc)}
        elif method == "tools/call":
            reply["result"] = self.use(params.get("name"), params.get("arguments") or {})
        else:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        return reply

    def close(self):
        if self.server is not None:
            self.server.close()


def check(link):
    """A sentence on whether it works, and whether it does."""
    gate = Gate(link)
    try:
        gate.start()
        reading = sum(map(gate.reads, gate.tools))
        if link.ask:
            return True, f"{link.shown} answered with {len(gate.tools)} tools. You are asked on the screen before each use."
        return True, (f"{link.shown} answered with {len(gate.tools)} tools. {reading} only read. "
                      f"The other {len(gate.tools) - reading} ask on the screen first.")
    except LinkDown as exc:
        return False, f"{link.shown}: {exc}"
    finally:
        gate.close()


def main(argv):
    trying = argv[:1] == ["--check"]
    if len(argv) != 1 + trying:
        print("Usage: aio-mcp-link.py [--check] NAME", file=sys.stderr)
        return 2
    links, why = mcp_links.load()
    link = next((found for found in links if found.name == argv[-1] and (found.on or trying)), None)
    if link is None:
        print(why or "There is no MCP server of that name switched on.", file=sys.stderr)
        return 1
    if trying:
        ok, text = check(link)
        print(text)
        return 0 if ok else 1
    gate = Gate(link)
    try:
        while line := sys.stdin.buffer.readline(MAX_LINE + 1):
            if len(line) > MAX_LINE:
                break
            try:
                reply = gate.handle(json.loads(line))
            except (ValueError, RecursionError):
                reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}}
            if reply is not None:
                print(json.dumps(reply), flush=True)
    finally:
        gate.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
