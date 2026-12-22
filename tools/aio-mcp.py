#!/usr/bin/env python3
"""AIO over MCP stdio: read-only discovery, and what Squelch may do in the running Ops app. Run as the ordinary
device user. Nothing here transmits, and the app asks on its screen before it switches a rail."""
import json
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aio_capabilities as catalogue
sys.path.insert(1, str(Path(__file__).resolve().parents[1]))
from ops_gui import squelch_control as squelch

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
ROOT = Path(__file__).resolve().parents[1]
GUIDE = "aio://docs/agent-guide"
CATALOGUE = "aio://capabilities/v1"
INPUT_SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}
TOOLS = {
    "board_status": ("--status", "Read power telemetry and rail states."),
    "feature_inventory": ("--features", "List installed features and their availability."),
    "update_channel": ("--channel", "Read the active branch and update status. Queries the configured Git remote."),
}
APP_TOOLS = squelch.ACTIONS                 # done by the running app, over its private socket
MAX_LINE = 1024 * 1024


def app_hints(name):
    """Only a rail can take something away that is in use, and it is asked for on the screen."""
    reads = name in squelch.READS
    return {"readOnlyHint": reads, "destructiveHint": name == "rail", "idempotentHint": True,
            "openWorldHint": name in squelch.NETWORK}


def tool_list():
    return [{"name": name, "description": description, "inputSchema": INPUT_SCHEMA,
             "annotations": {"readOnlyHint": True}} for name, (_, description) in TOOLS.items()] + [
            {"name": name, "description": action["about"], "inputSchema": action["schema"],
             "annotations": app_hints(name)} for name, action in APP_TOOLS.items()]


def call_app(name, args):
    got = squelch.send(name, args)
    return {"isError": not got["ok"], "content": [{"type": "text", "text": got["text"]}]}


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
        out["features"] = [select(row, "key title tier installed usable hardware_found hardware")
                           for row in data["features"]]
        return out
    return select(data, "version channel branch incoming error")


def capability_report():
    reports, errors, sampled_at = {}, {}, {}
    for name in TOOLS:
        try:
            reports[name] = read_tool(name)
            sampled_at[name] = datetime.now(timezone.utc).isoformat()
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
            errors[name] = type(exc).__name__
    identity = catalogue.identity(ROOT)
    return {
        "version": 1,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "sampled_at": sampled_at,
        "freshness": "Read on request. Controller status is sampled separately from desktop and locks.",
        "identity": identity,
        "channel": select(reports.get("update_channel", {}), "channel branch"),
        "session": catalogue.session_status(),
        "errors": errors | ({"update_channel": "remote lookup failed"} if reports.get("update_channel", {}).get("error") else {}),
        "features": catalogue.feature_rows(reports.get("feature_inventory", {}), reports.get("board_status", {})),
        "operator_only": [
            {"id": action, "surfaces": surfaces, "automation": "unsupported"}
            for action, surfaces in (("system_settings", ["gui"]), ("installation", ["cli", "gui"]),
                                     ("transmission", ["gui", "console"]))
        ] + [{"id": "rail_changes", "surfaces": ["cli", "gui", "console"], "automation": "asks_on_screen"}],
        "tools": [
            {"name": name, "inputSchema": INPUT_SCHEMA, "outputSchema": {
                "type": "object", "properties": shapes, "additionalProperties": False},
             "network": name == "update_channel", "freshness": "Read on each call",
             "errors": ["Controller read failed"] + (["error field on remote lookup failure"] if name == "update_channel" else [])}
            for name, shapes in TOOL_FIELDS.items()
        ] + [
            {"name": name, "inputSchema": action["schema"], "surface": "gui", "network": name in squelch.NETWORK,
             "freshness": "Done by the running Ops app", "errors": ["A sentence saying why it was refused"]}
            for name, action in APP_TOOLS.items()
        ],
    }


TOOL_FIELDS = {
    "board_status": {"rails": {"type": "object"}, "power": {"type": ["object", "null"]},
                     "gauge_ignored": {"type": "object"}, "gauge_warning": {"type": "boolean"}},
    "feature_inventory": {"version": {"type": "integer"}, "unfinished": {"type": "boolean"},
                          "features": {"type": "array", "items": {"type": "object"}}},
    "update_channel": {"version": {"type": "integer"}, "channel": {"type": ["string", "null"]},
                       "branch": {"type": ["string", "null"]}, "incoming": {"type": ["array", "null"]}, "error": {"type": "string"}},
}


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
            result = {"tools": tool_list()}
        elif method == "tools/call" and isinstance(params.get("name"), str) and params["name"] in APP_TOOLS:
            result = call_app(params["name"], params.get("arguments", {}))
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
            result = {"resources": [{"uri": GUIDE, "name": "AIO agent guide", "mimeType": "text/markdown"},
                                    {"uri": CATALOGUE, "name": "AIO capability catalogue v1",
                                     "mimeType": "application/json"}]}
        elif method == "resources/read" and params.get("uri") == CATALOGUE:
            result = {"contents": [{"uri": CATALOGUE, "mimeType": "application/json",
                                    "text": json.dumps(capability_report(), ensure_ascii=False)}]}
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
