#!/usr/bin/env python3
"""Read-only AIO discovery over MCP stdio. Run as the ordinary device user."""
import json
from pathlib import Path
import subprocess
import sys

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
ROOT = Path(__file__).resolve().parents[1]
GUIDE = "aio://docs/agent-guide"
TOOLS = {
    "board_status": ("--status", "Read power telemetry and rail states."),
    "feature_inventory": ("--features", "List installed features and their availability."),
    "update_channel": ("--channel", "Read the active branch and update status. Queries the configured Git remote."),
}
MAX_LINE = 1024 * 1024


def select(data, fields):
    return {k: data[k] for k in fields.split() if k in data}


def read_tool(name):
    proc = subprocess.run(["aiov2_ctl", TOOLS[name][0], "--json"], capture_output=True,
                          timeout=45, check=True)
    data = json.loads(proc.stdout)
    if not isinstance(data, dict):
        raise ValueError("Invalid controller response")
    if name == "board_status":
        return select(data, "rails power gauge_ignored gauge_warning")
    if name == "feature_inventory":
        out = select(data, "version unfinished")
        out["features"] = [select(row, "key title tier installed usable hardware_found")
                           for row in data["features"]]
        return out
    return select(data, "version channel branch incoming error")


class Server:
    def __init__(self):
        self.initialised = False

    def handle(self, req):
        ident = req.get("id") if isinstance(req, dict) else None

        def error(code, message):
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}

        if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or not isinstance(req.get("method"), str):
            return error(-32600, "Invalid request")
        if "id" not in req:
            return None
        if type(ident) not in (int, str):
            ident = None
            return error(-32600, "Invalid request id")
        method = req["method"]
        params = req.get("params", {})
        if not isinstance(params, dict):
            return error(-32602, "Expected an object for params")
        if method == "initialize":
            version = params.get("protocolVersion")
            if not isinstance(version, str):
                return error(-32602, "Expected protocolVersion")
            self.initialised = True
            result = {"protocolVersion": version if version in VERSIONS else VERSIONS[0],
                      "serverInfo": {"name": "aio-uconsole", "version": "1.0"},
                      "capabilities": {"tools": {}, "resources": {}}}
        elif method == "ping":
            result = {}
        elif not self.initialised:
            return error(-32002, "Initialise the session first")
        elif method == "tools/list":
            result = {"tools": [{"name": name, "description": description,
                                 "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
                                 "annotations": {"readOnlyHint": True}}
                                for name, (_, description) in TOOLS.items()]}
        elif method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or name not in TOOLS or params.get("arguments", {}) != {}:
                return error(-32602, "Expected a listed tool with no arguments")
            try:
                payload = json.dumps(read_tool(name), ensure_ascii=False)
                result = {"content": [{"type": "text", "text": payload}]}
            except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
                result = {"isError": True, "content": [{"type": "text", "text": f"Controller read failed: {type(exc).__name__}"}]}
        elif method == "resources/list":
            result = {"resources": [{"uri": GUIDE, "name": "AIO agent guide", "mimeType": "text/markdown"}]}
        elif method == "resources/read" and params.get("uri") == GUIDE:
            try:
                guide = (ROOT / "docs" / "agent-guide.md").read_text()
            except OSError:
                return error(-32002, "Bundled guide unavailable")
            result = {"contents": [{"uri": GUIDE, "mimeType": "text/markdown", "text": guide}]}
        elif method == "resources/read":
            return error(-32002, "Unknown resource")
        else:
            return error(-32601, "Method not found")
        return {"jsonrpc": "2.0", "id": ident, "result": result}


def serve():
    server = Server()
    while line := sys.stdin.buffer.readline(MAX_LINE + 1):
        if len(line) > MAX_LINE:
            break
        try:
            response = server.handle(json.loads(line))
        except (ValueError, RecursionError):
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}}
        if response is not None:
            print(json.dumps(response), flush=True)


if __name__ == "__main__":
    serve()
