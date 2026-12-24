import importlib.util
import json
import os
import subprocess
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest
from unittest.mock import patch
from ops_gui import system_settings as system

spec = importlib.util.spec_from_file_location("aio_mcp", Path(__file__).resolve().parents[1] / "tools/aio-mcp.py")
mcp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mcp)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.server = mcp.Server()

    def call(self, method, **params):
        return self.server.handle({"jsonrpc": "2.0", "method": method, "id": 7, "params": params})

    def test_handshake_discovery_and_read(self):
        self.assertIn("error", self.call("tools/list"))
        self.assertEqual(self.call("initialize", protocolVersion="2025-06-18")["result"]["protocolVersion"],
                         "2025-06-18")
        self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual({t["name"] for t in self.call("tools/list")["result"]["tools"]}, set(mcp.TOOLS) | set(mcp.APP_TOOLS))
        self.assertIn("SSH", self.call("resources/read", uri=mcp.GUIDE)["result"]["contents"][0]["text"])
        with patch.object(mcp, "read_tool", return_value={"rails": {}}):
            self.assertIn("rails", self.call("tools/call", name="board_status")["result"]["content"][0]["text"])
        with patch.object(mcp, "read_tool", side_effect=OSError):
            self.assertTrue(self.call("tools/call", name="board_status")["result"]["isError"])

    def test_app_tools_go_to_the_running_app_with_honest_hints(self):
        self.call("initialize", protocolVersion="2025-11-25")
        tools = {t["name"]: t for t in self.call("tools/list")["result"]["tools"]}
        self.assertFalse(set(mcp.TOOLS) & set(mcp.APP_TOOLS))
        self.assertEqual({n for n, t in tools.items() if t["annotations"]["readOnlyHint"]},
                         set(mcp.TOOLS) | {"status", "list_tabs", "find_stations", "sources", "read_source", "voices", "audio_devices"})
        self.assertEqual({n for n, t in tools.items() if t["annotations"].get("destructiveHint")}, {"rail", "source_switch", "audio_switch"})
        self.assertEqual(tools["cb"]["inputSchema"]["properties"]["channel"]["maximum"], 40)
        with patch.object(mcp.squelch, "send", return_value={"ok": True, "text": "Tuned.", "card": None}) as send:
            result = self.call("tools/call", name="tune", arguments={"mhz": 98.8})["result"]
        send.assert_called_once_with("tune", {"mhz": 98.8})
        self.assertEqual((result["isError"], result["content"][0]["text"]), (False, "Tuned."))
        with patch("ops_gui.kit_test.send", return_value=None) as send:
            result = self.call("tools/call", name="status")["result"]
            self.assertTrue(result["isError"])
            self.assertIn("not running", result["content"][-1]["text"])
            send.reset_mock()
            self.assertTrue(self.call("tools/call", name="tune", arguments={"mhz": 98.8, "cmd": "id"})["result"]["isError"])
            send.assert_not_called()

    def test_every_app_tool_is_in_the_guide_and_the_catalogue(self):
        guide = (mcp.ROOT / "docs" / "agent-guide.md").read_text()
        with patch.object(mcp, "read_tool", side_effect=OSError):
            report = mcp.capability_report()
        self.assertEqual({t["name"] for t in report["tools"]}, set(mcp.TOOLS) | set(mcp.APP_TOOLS))
        for name in mcp.APP_TOOLS:
            self.assertIn(f"`{name}`", guide)
        self.assertLessEqual({n for names in mcp.catalogue.APP_TOOLS.values() for n in names}, set(mcp.APP_TOOLS))
        actions = {row["id"]: row["automation"] for row in report["operator_only"]}
        self.assertEqual((actions["transmission"], actions["rail_changes"]), ("unsupported", "asks_on_screen"))

    def test_catalogue_distinguishes_rail_off_absence_and_failed_reads(self):
        self.call("initialize", protocolVersion="2025-11-25")
        def reports(name):
            if name == "update_channel":
                raise OSError()
            if name == "board_status":
                return {"rails": {"GPS": "off"}}
            return {"features": [{"key": "gps", "installed": True, "usable": True},
                                 {"key": "media", "installed": False, "usable": False}]}
        with patch.object(mcp, "read_tool", side_effect=reports):
            result = self.call("resources/read", uri=mcp.CATALOGUE)["result"]
        catalogue = json.loads(result["contents"][0]["text"])
        rows = {row["id"]: row for row in catalogue["features"]}
        self.assertEqual(rows["gps"]["availability"], "rail_off")
        self.assertEqual(rows["media"]["availability"], "not_installed")
        self.assertEqual(rows["wiki"]["availability"], "unknown")
        self.assertEqual(catalogue["errors"], {"update_channel": "OSError"})
        for row in rows.values():
            self.assertTrue((mcp.ROOT / row["guide"]).is_file(), row["guide"])

    def test_session_reports_role_without_exposing_process_details(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            process = root / "42"
            process.mkdir()
            (process / "cmdline").write_bytes(b"python3\0-m\0ops_gui\0--fullscreen\0")
            lease = root / "gps.lock"
            lease.touch()
            info = lease.stat()
            device = f"{os.major(info.st_dev):x}:{os.minor(info.st_dev):x}:{info.st_ino}"
            (root / "locks").write_text(f"1: FLOCK ADVISORY WRITE 42 {device} 0 EOF\n")
            snapshot = mcp.catalogue.session_status(root, root)
            self.assertEqual(snapshot["desktop"], "running")
            self.assertEqual(snapshot["radio_ownership"], {"GPS": "gui", "LORA": "not_observed"})

    def test_invalid_calls_cannot_run_commands_or_open_files(self):
        self.call("initialize", protocolVersion="future")
        with patch.object(mcp, "read_tool") as runner:
            for params in ({"name": "shell"}, {"name": []}, {"name": "board_status", "arguments": {"cmd": "id"}}):
                self.assertIn("error", self.call("tools/call", **params))
            runner.assert_not_called()
        self.assertIn("error", self.call("resources/read", uri="file:///etc/passwd"))


def unit(active="inactive", boot="disabled", load="loaded"):
    return {"ActiveState": active, "UnitFileState": boot, "LoadState": load}


class ServiceTests(unittest.TestCase):
    def test_system_read_checks_exit_status_and_strips_text(self):
        args = (system.TIMEDATECTL, "show")
        with patch.object(system.subprocess, "run", return_value=subprocess.CompletedProcess(
                args, 0, "  NTP=yes\n")) as run:
            self.assertEqual(system.read(*args), "NTP=yes")
        run.assert_called_once_with(args, check=True, text=True, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=6)

    def test_failed_system_reads_do_not_supply_an_action(self):
        for exc in (FileNotFoundError(), subprocess.CalledProcessError(1, "test"),
                    subprocess.TimeoutExpired("test", 6)):
            with patch.object(system.subprocess, "run", side_effect=exc):
                snapshot = system.snapshot()
            self.assertEqual(len(snapshot["errors"]), 3)
            self.assertFalse(system.ssh_plan(snapshot["units"])[1])
            self.assertEqual(snapshot["clock"], {})

    def test_service_and_socket_activation(self):
        for which in ("ssh.service", "ssh.socket"):
            units = {n: unit() for n in ("ssh.service", "ssh.socket")}
            units[which] = unit("active", "enabled")
            status, cmd = system.ssh_plan(units)
            self.assertEqual(status, "Running · enabled at boot")
            self.assertEqual(cmd, [system.SYSTEMCTL, "disable", "--now", which])
        units["ssh.service"] = unit("active", "enabled")
        self.assertEqual(system.ssh_plan(units)[1][3:], ["ssh.service", "ssh.socket"])

    def test_off_missing_or_transitioning(self):
        missing = unit(load="not-found")
        self.assertEqual(system.ssh_plan({"ssh.service": unit(), "ssh.socket": missing})[1],
                         [system.SYSTEMCTL, "enable", "--now", "ssh.service"])
        for units in ({}, {"ssh.service": unit()}, {"ssh.service": missing, "ssh.socket": missing},
                      {"ssh.service": unit("activating"), "ssh.socket": missing}):
            self.assertFalse(system.ssh_plan(units)[1])
