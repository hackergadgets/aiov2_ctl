#!/usr/bin/env python3
"""AIO over MCP stdio: read-only discovery, and what Squelch may do in the running Ops app. Run as the ordinary
device user. Nothing here transmits, and the app asks on its screen before it switches a rail or reads a data source that is off."""
import json
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aio_capabilities as catalogue
sys.path.insert(1, str(Path(__file__).resolve().parents[1]))
from ops_agent import data_sources as ds, toolbox
from ops_gui import squelch_control as squelch
from ops_gui.data import settings_path

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
ROOT = Path(__file__).resolve().parents[1]
GUIDE = "aio://docs/agent-guide"
CATALOGUE = "aio://capabilities/v1"
INPUT_SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}
TOOLS = toolbox.offered(toolbox.CONTROLLER)
FLAGS = {"board_status": "--status", "feature_inventory": "--features", "update_channel": "--channel"}
APP_TOOLS = toolbox.offered(toolbox.APP)    # done by the running app, over its private socket
MAX_LINE = 1024 * 1024
LOOKUP_FAILED = "The update server could not be asked. The reason is on the uConsole, in Settings."


def app_hints(name):
    """What asks on the screen is marked, as it can take away something in use or let more be read."""
    tool = APP_TOOLS[name]
    return {"readOnlyHint": not tool.changes, "destructiveHint": tool.kind == toolbox.ASK, "idempotentHint": True,
            "openWorldHint": tool.network}


def tool_list():
    return [{"name": name, "description": tool.about, "inputSchema": tool.schema,
             "annotations": {"readOnlyHint": True}} for name, tool in TOOLS.items()] + [
            {"name": name, "description": tool.about, "inputSchema": tool.schema,
             "annotations": app_hints(name)} for name, tool in APP_TOOLS.items()]


def content(name, text):
    return [{"type": "text", "text": part} for part in toolbox.for_model(name, text)]


def call_app(name, args):
    got = squelch.send(name, args)
    return {"isError": not got["ok"], "content": content(name, toolbox.fitted(name, got["text"]))}


def call_controller(name):
    try:
        text = json.dumps(toolbox.shorter(read_tool(name)), ensure_ascii=False)
        if len(text) > toolbox.LONGEST_JSON:
            raise ValueError("Too long")
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        toolbox.note(name, False)
        return {"isError": True, "content": [{"type": "text", "text": f"Controller read failed: {type(exc).__name__}"}]}
    toolbox.note(name, True)
    return {"content": content(name, text)}


def select(data, fields):
    return {k: data[k] for k in fields.split() if k in data}


def switch_on(source):
    """Whether Claude and Codex may have a source, from the settings the app has saved. When they cannot be read, no."""
    try:
        with open(settings_path(), encoding="utf-8") as file:
            return ds.allowed(json.load(file), source, ds.OUTSIDE)
    except (OSError, ValueError, RecursionError):
        return False


def board_status(data, battery, radios):
    """The parts whose switches are on, and a note on what is off."""
    out = {**(select(data, "rails") if battery or radios else {}),
           **(select(data, "power gauge_ignored gauge_warning") if battery else {})}
    if not battery:
        out["note"] = squelch.off_words("battery", ds.OUTSIDE)
    return out


def read_tool(name):
    on = {key: switch_on(key) for key in ("battery", "radios")} if name == "board_status" else {}
    if on and not any(on.values()):
        return board_status({}, **on)
    proc = subprocess.run(["aiov2_ctl", FLAGS[name], "--json"], capture_output=True,
                          timeout=45, check=True)
    data = json.loads(proc.stdout)
    if not isinstance(data, dict):
        raise ValueError("Invalid controller response")
    if name == "board_status":
        return board_status(data, **on)
    if name == "feature_inventory":
        out = select(data, "version unfinished")
        out["features"] = [select(row, "key title tier installed usable hardware_found hardware")
                           for row in data["features"]]
        return out
    out = select(data, "version channel branch incoming error")
    if out.get("error"):
        out["error"] = LOOKUP_FAILED                        # git's own words can hold the remote's address
    return out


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
            {"name": name, "inputSchema": tool.schema, "kind": tool.kind, "surface": "gui", "network": tool.network,
             "freshness": "Done by the running Ops app", "errors": ["A sentence saying why it was refused"]}
            for name, tool in APP_TOOLS.items()
        ],
    }


TOOL_FIELDS = {
    "board_status": {"rails": {"type": "object"}, "power": {"type": ["object", "null"]},
                     "gauge_ignored": {"type": "object"}, "gauge_warning": {"type": "boolean"}, "note": {"type": "string"}},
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
            if toolbox.problem(name, params.get("arguments", {}), toolbox.CONTROLLER, outside=True):
                toolbox.note(name, False)
                return error(-32602, "Expected a listed tool with no arguments")
            result = call_controller(name)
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
