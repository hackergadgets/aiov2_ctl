"""Headless link commands for the aiov2_ctl CLI: phone web access, the MQTT bridge and the mesh engine switch.

    aiov2_ctl --webaccess start|stop|status [--window SECS] [--json]
    aiov2_ctl --mqtt start|stop|status [--json]
    aiov2_ctl --mqtt set --host H --port P --topic T [--username U] [--password PW]
    aiov2_ctl --meshcore engine <name> | status [--json]
    aiov2_ctl --phone-charge status|on|off|auto [--below N] [--json]

--phone-charge drives ops_agent.phone_charge.Charger over local USB only: auto cuts a tethered iPhone's charging
while the kit is on battery below N per cent (5 points of hysteresis) and sends only when the mode changes.

This is receive first. Nothing here transmits on the radio: the mesh engine is selected and reported only, its
own Allow sending switch stays off, and the only transmit path in the kit remains the gated txguard one. No Qt
is imported on this path. Each command drives an already tested ops_agent backend through its public API rather
than reimplementing it:

* --webaccess drives ops_agent.webaccess.WebAccess, Stephen Paul's read only phone status page. It is off
  until start is run: FAIL CLOSED, a listener is never opened unless start is given, and start refuses (closing
  again at once) when no safe adapter can carry it. start opens the access window, shows the URL and a six digit
  access code, then serves in the foreground until interrupted, so the page is reachable only while the command
  runs. stop and status report the configured adapters and certificate; they never open a listener.
* --mqtt drives ops_agent.mqtt_bridge: set folds the broker fields the operator typed into the bridge's own
  config store (~/.config/ops-agent/mqtt_bridge.json, 0600, it holds the password), start marks the bridge
  enabled and verifies the broker is reachable (connect, announce online, disconnect), stop marks it off and
  announces offline, and status reports the stored settings with the password masked.
* --meshcore drives ops_agent.meshcore_engine.MeshSwitch, which puts one mesh on the LoRa radio at a time.
  engine <name> switches to meshtastic, meshcore or off; meshcore holds the radio in the foreground until
  interrupted, then hands it back. It FAILS CLOSED on a busy LoRa radio (the switch refuses rather than race it).
  status reports which engine holds the radio. Sending is never enabled here.

The shared SDR dongle is not touched by any of these commands, so its lock does not apply; the LoRa radio has
its own lock, which MeshSwitch takes and fails closed on. A missing external tool (openssl for the web
certificate, nmcli or systemctl for the mesh switch) is reported as a one line message, not a stack trace.
Commands that return data take --json.

The pure parts (argument parsing and output formatting) are plain functions, tested with the backends faked;
see tests/test_cli_link.py. main() takes its backend factories and its foreground waiter as injectable
arguments, so the whole dispatch runs in a test with no network, no broker and no radio.
"""

import json

from . import cli_common
import shutil
import sys
import time


EXIT_OK = 0
EXIT_USAGE = 2
EXIT_MISSING_TOOL = 3
EXIT_BUSY = 4
EXIT_ERROR = 5


class CliError(Exception):
    """A plain, user-facing failure: printed as one line, no traceback."""

    def __init__(self, message, code=EXIT_ERROR):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# argument parsing (pure, tested)
# ---------------------------------------------------------------------------

def _take_value(argv, i, flag):
    if i + 1 >= len(argv):
        raise CliError("%s needs a value" % flag, EXIT_USAGE)
    return argv[i + 1]


def parse_webaccess(argv):
    """{action, window, json} from the args after --webaccess. action is start, stop or status."""
    action = None
    window = None
    as_json = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--json":
            as_json = True
        elif arg == "--window":
            window = _parse_window(_take_value(argv, i, "--window"))
            i += 1
        elif arg.startswith("--window="):
            window = _parse_window(arg.split("=", 1)[1])
        elif arg in ("-h", "--help"):
            raise CliError(webaccess_usage(), EXIT_USAGE)
        elif arg.startswith("-"):
            raise CliError("unknown option %s" % arg, EXIT_USAGE)
        elif action is None:
            action = arg
        else:
            raise CliError("unexpected extra argument %r" % arg, EXIT_USAGE)
        i += 1
    if action is None:
        raise CliError("say what to do: start, stop or status", EXIT_USAGE)
    if action not in ("start", "stop", "status"):
        raise CliError("unknown action %r; use start, stop or status" % action, EXIT_USAGE)
    return {"action": action, "window": window, "json": as_json}


def _parse_window(text):
    try:
        value = int(text)
    except (TypeError, ValueError):
        raise CliError("--window must be a whole number of seconds, not %r" % text, EXIT_USAGE)
    if value < 1:
        raise CliError("--window must be at least 1 second", EXIT_USAGE)
    return value


def parse_mqtt(argv):
    """{action, json, fields} from the args after --mqtt. action is start, stop, status or set.

    For set, fields carries the broker values the operator typed (host, port, base_topic, username, password);
    a value not given is left out, so the stored setting keeps its current value."""
    if not argv:
        raise CliError("say what to do: start, stop, status or set", EXIT_USAGE)
    action = argv[0]
    if action in ("-h", "--help"):
        raise CliError(mqtt_usage(), EXIT_USAGE)
    if action not in ("start", "stop", "status", "set"):
        raise CliError("unknown action %r; use start, stop, status or set" % action, EXIT_USAGE)
    as_json = False
    fields = {}
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--json":
            as_json = True
        elif arg in ("--host", "--port", "--topic", "--username", "--password"):
            key = {"--topic": "base_topic"}.get(arg, arg[2:])
            fields[key] = _take_value(argv, i, arg)
            i += 1
        elif arg.startswith("-"):
            raise CliError("unknown option %s" % arg, EXIT_USAGE)
        else:
            raise CliError("unexpected extra argument %r" % arg, EXIT_USAGE)
        i += 1
    if action == "set" and not fields:
        raise CliError("set needs at least one of --host, --port, --topic, --username, --password", EXIT_USAGE)
    if action != "set" and fields:
        raise CliError("--host, --port and the rest are only for: aiov2_ctl --mqtt set", EXIT_USAGE)
    return {"action": action, "json": as_json, "fields": fields}


def parse_meshcore(argv):
    """{action, name, json} from the args after --meshcore. action is engine or status."""
    if not argv:
        raise CliError("say what to do: engine <name> or status", EXIT_USAGE)
    action = argv[0]
    if action in ("-h", "--help"):
        raise CliError(meshcore_usage(), EXIT_USAGE)
    if action not in ("engine", "status"):
        raise CliError("unknown action %r; use engine <name> or status" % action, EXIT_USAGE)
    name = None
    as_json = False
    rest = argv[1:]
    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg == "--json":
            as_json = True
        elif arg.startswith("-"):
            raise CliError("unknown option %s" % arg, EXIT_USAGE)
        elif action == "engine" and name is None:
            name = arg
        else:
            raise CliError("unexpected extra argument %r" % arg, EXIT_USAGE)
        i += 1
    if action == "engine":
        if name is None:
            raise CliError("say which engine: meshtastic, meshcore or off", EXIT_USAGE)
        if name not in ("meshtastic", "meshcore", "off"):
            raise CliError("unknown engine %r; use meshtastic, meshcore or off" % name, EXIT_USAGE)
    return {"action": action, "name": name, "json": as_json}


def parse_phone_charge(argv):
    """{action, below, json} from the args after --phone-charge. action is status, on, off or auto."""
    if not argv:
        raise CliError("say status, on, off or auto", EXIT_USAGE)
    action = argv[0]
    if action not in ("status", "on", "off", "auto"):
        raise CliError("unknown action %r; use status, on, off or auto" % action, EXIT_USAGE)
    below, as_json, i = None, False, 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--json":
            as_json = True
        elif arg == "--below" or arg.startswith("--below="):
            if arg == "--below":
                value = _take_value(argv, i, "--below")
                i += 1
            else:
                value = arg.split("=", 1)[1]
            try:
                below = int(value)
            except ValueError:
                raise CliError("--below must be a whole per cent, not %r" % value, EXIT_USAGE)
            if not 5 <= below <= 95:
                raise CliError("--below must be between 5 and 95", EXIT_USAGE)
        else:
            raise CliError("unexpected argument %r" % arg, EXIT_USAGE)
        i += 1
    if below is not None and action != "auto":
        raise CliError("--below is only for: aiov2_ctl --phone-charge auto", EXIT_USAGE)
    return {"action": action, "below": below, "json": as_json}


def phone_charge_usage():
    return cli_common.usage_text(
        "--phone-charge status|on|off|auto [--below N] [--json]",
        "Offer or withdraw USB charging power to a tethered iPhone (local USB only; on, off and auto need root).",
        [("status", "Show the phone, kit battery, charger and saved threshold."),
         ("on, off", "Normal 500 mA, or no charging power (the tether keeps working)."),
         ("auto", "Cut charging while on battery below the threshold; sends only on a change."),
         ("--below N", "Threshold in per cent for auto (default: the saved one, 30).")])


def run_phone_charge(opts, charger, load_below):
    """(result, code) for one --phone-charge command over an injected Charger."""
    from . import phone_charge
    action = opts["action"]
    if action == "status":
        result = charger.status()
        result["below"] = load_below()
        return result, EXIT_OK
    if action == "auto":
        below = opts["below"] if opts["below"] is not None else load_below()
        out = charger.apply_rule(below)
        if out["rc"] and not out["results"]:
            raise CliError("no iPhone on USB", EXIT_ERROR)
        result = {k: out[k] for k in ("mode", "changed", "battery_pct", "on_mains", "below", "results")}
        result["hysteresis"] = phone_charge.HYSTERESIS
        return result, EXIT_OK if out["rc"] == 0 else EXIT_ERROR
    rc, results = charger.set_charge(action)
    if not results:
        raise CliError("no iPhone on USB", EXIT_ERROR)
    return {"mode": action, "results": [res for _n, res in results]}, EXIT_OK if rc == 0 else EXIT_ERROR


def webaccess_usage():
    return cli_common.usage_text(
        "--webaccess start|stop|status [--window SECS] [--json]",
        "Manage the read-only phone status page.",
        [("start", "Serve until stopped (Ctrl-C)."),
         ("stop", "Report web access off."),
         ("status", "Show adapters and certificate."),
         ("--window SECS", "Access window in whole seconds.")])


def mqtt_usage():
    return cli_common.usage_text(
        "--mqtt start|stop|status|set [--json]",
        "Manage the MQTT bridge and broker settings.",
        [("start, stop", "Enable or disable the bridge."),
         ("status", "Report settings with the password masked."),
         ("set", "Save one or more broker settings."),
         ("--host H, --port P", "Broker host and port (set)."),
         ("--topic T", "Base topic (set)."),
         ("--username U", "Broker username (set)."),
         ("--password PW", "Broker password (set).")])


def meshcore_usage():
    return cli_common.usage_text(
        "--meshcore engine NAME | status [--json]",
        "Select or report the mesh engine. Sending stays disabled.",
        [("engine NAME", "Select meshtastic, meshcore or off (MeshCore serves until Ctrl-C)."),
         ("status", "Report which engine holds the radio.")])


def format_result(result, as_json):
    """A result dict as JSON, or as one key=value line each. Pure: no I/O."""
    if as_json:
        return json.dumps(result, sort_keys=True, default=str)
    lines = []
    for key, value in result.items():
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(v) for v in value) if value else "(none)"
        lines.append("%s: %s" % (key, value))
    return "\n".join(lines) if lines else "(nothing to report)"


def mask_password(settings):
    """A copy of the settings with the password shown only as whether one is set. Pure."""
    out = dict(settings)
    out["password"] = "(set)" if settings.get("password") else "(none)"
    return out


# ---------------------------------------------------------------------------
# web access (drives ops_agent.webaccess.WebAccess)
# ---------------------------------------------------------------------------

def _default_webaccess(**kwargs):
    from . import webaccess
    return webaccess.WebAccess(**kwargs)


def _webaccess_default_window():
    from . import webaccess
    return webaccess.DEFAULT_WINDOW_S


def run_webaccess(opts, make_webaccess, wait, tls=True):
    action = opts["action"]
    if action in ("stop", "status"):
        wa = make_webaccess(tls=tls)
        cands = _webaccess_candidates(wa)
        got = {"state": "off" if action == "stop" else "idle",
               "adapters": [c.get("label", c.get("ifc")) for c in cands],
               "certificate": "present" if _webaccess_have_cert(wa) else "none",
               "note": "web access serves only while 'start' runs in the foreground"}
        if action == "stop":
            # Nothing of ours is listening from another process; make the off state plain and honest.
            got["note"] = "web access is off (it only runs while 'start' is in the foreground)"
        return got, EXIT_OK
    # start: FAIL CLOSED. Open a listener only on an explicit start, and only when an adapter can carry it.
    if tls and shutil.which("openssl") is None:
        raise CliError("openssl not found (apt install openssl); needed for the web access certificate",
                       EXIT_MISSING_TOOL)
    window = opts["window"] if opts["window"] is not None else _webaccess_default_window()
    wa = make_webaccess(tls=tls)
    wa.open_for(window)
    url = wa.url()
    if not url:
        wa.close()
        raise CliError("no safe adapter to serve on (connect Ethernet or the phone link, or choose Wi-Fi)",
                       EXIT_ERROR)
    code, secs = _webaccess_show_code(wa)
    shown = {"state": "serving", "url": url, "window_seconds": window}
    if code:
        shown["access_code"] = code
        shown["code_seconds"] = secs
    else:
        shown["access_code"] = "(tap Show a code again; pairing is rate limited)"
    try:
        wait(wa)
    except KeyboardInterrupt:
        pass
    finally:
        wa.close()
    return shown, EXIT_OK


def _webaccess_candidates(wa):
    try:
        from . import webaccess
        return webaccess.all_ifaces()
    except Exception:
        return []


def _webaccess_have_cert(wa):
    try:
        import os
        certs = wa.certs
        return all(os.path.exists(p) for p in (certs.cert, certs.key, certs.ca))
    except Exception:
        return False


def _webaccess_show_code(wa):
    try:
        wa.pairing.start()
        return wa.pairing.showing()
    except Exception:
        return None, 0


def _serve_forever(wa, sleep=time.sleep):
    """Block while the access window is open, so the foreground command keeps the listener alive."""
    while wa.window.is_open():
        sleep(0.5)


# ---------------------------------------------------------------------------
# MQTT bridge (drives ops_agent.mqtt_bridge)
# ---------------------------------------------------------------------------

def run_mqtt(opts, mqtt, make_bridge):
    """mqtt is the ops_agent.mqtt_bridge module (or a fake); make_bridge builds an MqttBridge."""
    action = opts["action"]
    settings = mqtt.load_settings()
    if action == "set":
        f = opts["fields"]
        port = f.get("port")
        if port is not None and not str(port).strip().isdigit():
            raise CliError("--port must be a whole number, not %r" % port, EXIT_USAGE)
        merged = mqtt.update_fields(settings, host=f.get("host"), port=f.get("port"),
                                    base_topic=f.get("base_topic"), username=f.get("username"),
                                    password=f.get("password"))
        mqtt.save_settings(merged)
        return dict(mask_password(merged), state="saved"), EXIT_OK
    if action == "status":
        return dict(mask_password(settings), state="on" if settings.get("enabled") else "off",
                    client="paho" if getattr(mqtt, "_paho", None) is not None else "built-in"), EXIT_OK
    if action == "start":
        settings["enabled"] = True
        mqtt.save_settings(settings)
        bridge = make_bridge(settings)
        ok = bridge.start()
        if not ok:
            raise CliError("could not reach the broker at %s:%s: %s"
                           % (settings.get("host"), settings.get("port"),
                              bridge.last_error or "connection refused"), EXIT_ERROR)
        bridge.stop()  # the check is done; the running bridge lives in the app, not this one-shot
        return {"state": "on", "host": settings.get("host"), "port": settings.get("port"),
                "broker": "reachable"}, EXIT_OK
    # stop
    settings["enabled"] = False
    mqtt.save_settings(settings)
    bridge = make_bridge(settings)
    try:
        bridge.start()
    except Exception:
        pass
    bridge.stop()  # publishes the "offline" availability if a connection was made
    return {"state": "off", "note": "the bridge is marked off; a running bridge announces offline"}, EXIT_OK


# ---------------------------------------------------------------------------
# mesh engine switch (drives ops_agent.meshcore_engine.MeshSwitch)
# ---------------------------------------------------------------------------

def run_meshcore(opts, make_switch, wait):
    switch = make_switch()
    if opts["action"] == "status":
        return dict(switch.status(), state="ok"), EXIT_OK
    name = opts["name"]
    ok, message = switch.switch(name)
    if not ok:
        low = (message or "").lower()
        code = EXIT_BUSY if ("holds the lora" in low or "busy" in low or "did not let go" in low) else EXIT_ERROR
        raise CliError(message, code)
    if name == "meshcore":
        # Keep the companion on the air only while this command runs: the in-process engine lives here.
        try:
            wait(switch)
        except KeyboardInterrupt:
            pass
        finally:
            switch.switch("off")
        return {"state": "off", "engine": "meshcore", "note": "MeshCore was on the air until stopped"}, EXIT_OK
    return dict(switch.status(), state="switched", engine=name, message=message), EXIT_OK


def _mesh_serve_forever(switch, sleep=time.sleep):
    """Block while the chosen engine still holds the radio, so the foreground command keeps it on the air."""
    while True:
        status = switch.status()
        if not status.get("meshcore"):
            return
        sleep(0.5)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def main(argv, *, make_webaccess=_default_webaccess, webaccess_wait=_serve_forever,
         mqtt_module=None, make_bridge=None, make_switch=None, meshcore_wait=_mesh_serve_forever,
         webaccess_tls=True, make_charger=None, load_below=None, out=print, err=None):
    """Run one link command. argv[0] is the mode flag (--webaccess, --mqtt or --meshcore).

    The backends are injectable so the whole dispatch runs in a test with no network, broker or radio.
    """
    argv = list(argv)
    emit = err or (lambda msg: print(msg, file=sys.stderr))
    helps = {"--webaccess": webaccess_usage, "--mqtt": mqtt_usage, "--meshcore": meshcore_usage,
             "--phone-charge": phone_charge_usage}
    if argv and argv[0] in cli_common.HELP_FLAGS:
        out("\n\n".join(help_text() for help_text in helps.values()))
        return EXIT_OK
    if not argv or argv[0] not in helps:
        return cli_common.argument_error("choose " + " or ".join(helps), emit)
    if any(arg in cli_common.HELP_FLAGS for arg in argv[1:]):
        out(helps[argv[0]]())
        return EXIT_OK
    mode, rest = argv[0], argv[1:]
    try:
        if mode == "--webaccess":
            opts = parse_webaccess(rest)
            result, code = run_webaccess(opts, make_webaccess, webaccess_wait, tls=webaccess_tls)
        elif mode == "--mqtt":
            opts = parse_mqtt(rest)
            mqtt = mqtt_module if mqtt_module is not None else _import_mqtt()
            builder = make_bridge if make_bridge is not None else (lambda s: mqtt.MqttBridge(s))
            result, code = run_mqtt(opts, mqtt, builder)
        elif mode == "--meshcore":
            opts = parse_meshcore(rest)
            builder = make_switch if make_switch is not None else _default_switch
            result, code = run_meshcore(opts, builder, meshcore_wait)
        elif mode == "--phone-charge":
            from . import phone_charge
            opts = parse_phone_charge(rest)
            charger = make_charger() if make_charger is not None else phone_charge.Charger()
            try:
                result, code = run_phone_charge(opts, charger, load_below or phone_charge.load_below)
            except OSError as exc:
                raise CliError("Phone control unavailable: %s" % exc, EXIT_ERROR) from exc

    except CliError as exc:
        if exc.code == EXIT_USAGE:
            return cli_common.argument_error(exc, emit)
        emit(str(exc))
        return exc.code
    except KeyboardInterrupt:
        emit("Stopped.")
        return EXIT_ERROR
    out(format_result(result, opts.get("json", False)))
    return code


def _import_mqtt():
    from . import mqtt_bridge
    return mqtt_bridge


def _default_switch():
    from . import meshcore_engine
    return meshcore_engine.MeshSwitch()
