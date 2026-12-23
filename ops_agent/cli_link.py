"""Headless link commands for the aiov2_ctl CLI: phone web access, the MQTT bridge and the mesh engine switch.

    aiov2_ctl --webaccess start|stop|status [--window SECS] [--json]
    aiov2_ctl --mqtt start|stop|status [--json]
    aiov2_ctl --mqtt set [--host H] [--port P] [--topic T] [--username U] [--password PW] [--allow LIST] [--deny LIST]
    aiov2_ctl --meshcore engine <name> | status [--json]
    aiov2_ctl --phone-charge status|on|off|auto [--below N] [--json]

--phone-charge drives ops_agent.phone_charge.Charger over local USB only: auto cuts a tethered iPhone's charging
while the kit is on battery below N per cent (5 points of hysteresis) and sends only when the mode changes.

Web access, MQTT and MeshCore run in the foreground. A per-user lock lets a
second invocation inspect or stop the owner without signalling a recycled PID.
Only explicit start opens web access. MeshCore keeps its default send gate shut.
"""

import fcntl
import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager

from . import cli_common, preferences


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
    if i + 1 >= len(argv) or argv[i + 1].startswith("--"):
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


MQTT_SOURCES = ("battery", "rails", "gps", "sensors433")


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
        elif arg in ("--allow", "--deny"):
            sources = _take_value(argv, i, arg).split(",")
            changes = fields.setdefault("allow", {})
            if sources == ["none"] and arg == "--allow":
                changes.update(dict.fromkeys(MQTT_SOURCES, False))
            elif set(sources) <= set(MQTT_SOURCES):
                changes.update(dict.fromkeys(sources, arg == "--allow"))
            else:
                raise CliError("choose battery,rails,gps,sensors433 or --allow none", EXIT_USAGE)
            i += 1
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
        raise CliError("set needs at least one of --allow, --deny, --host, --port, --topic, --username, --password", EXIT_USAGE)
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
        if name == "status":                            # the help shows it here as well
            return {"action": "status", "name": None, "json": as_json}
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
         ("stop", "Close the running CLI access window."),
         ("status", "Show CLI session, adapters and certificate."),
         ("--window SECS", "Access window in whole seconds.")])


def mqtt_usage():
    return cli_common.usage_text(
        "--mqtt start|stop|status|set [--json]",
        "Manage the MQTT bridge and broker settings.",
        [("start, stop", "Run in the foreground or stop the CLI bridge."),
         ("status", "Report settings with the password masked."),
         ("set", "Save one or more broker settings."),
         ("--host H, --port P", "Broker host and port (set)."),
         ("--allow LIST, --deny LIST", "Change named sources only (battery,rails,gps,sensors433)."),
         ("--allow none", "Turn off all four CLI sources."),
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
    out.pop("alias_seed", None)
    out["password"] = "(set)" if settings.get("password") else "(none)"
    return out


# ---------------------------------------------------------------------------
# web access (drives ops_agent.webaccess.WebAccess)
# ---------------------------------------------------------------------------

def _default_webaccess(**kwargs):
    from . import webaccess
    return webaccess.WebAccess(**kwargs)


class Session:
    """The owner holds flock until backend cleanup finishes. Byte zero is a
    cooperative stop request. Only the owner writes the public status after it.
    An unlocked file is always idle, even after a crash.
    """
    def __init__(self, fd):
        self.fd = fd

    def acquire(self):
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        os.ftruncate(self.fd, 0)
        return True

    def status(self):
        data = os.pread(self.fd, 65536, 1).partition(b"\n")[0]
        return json.loads(data) if data else {"state": "starting"}

    def update(self, **status):
        data = json.dumps(status).encode() + b"\n"
        os.pwrite(self.fd, data, 1)

    def stopping(self):
        return os.pread(self.fd, 1, 0) == b"1"

    def stop(self):
        os.pwrite(self.fd, b"1", 0)
        deadline = time.monotonic() + 15
        while not self.acquire():
            if time.monotonic() >= deadline:
                raise CliError("still waiting for shutdown", EXIT_BUSY)
            time.sleep(0.05)


@contextmanager
def _session(mode):
    directory = preferences.PREFERENCES_DIR
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, mode[2:] + ".lock")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        yield Session(fd)
    finally:
        os.close(fd)


def run_webaccess(opts, make_webaccess, wait, tls, session, show):
    from . import webaccess
    action = opts["action"]
    free = session.acquire()
    if action in ("stop", "status"):
        if not free and action == "stop":
            session.stop()
            free = True
        got = {"state": "off"} if free else session.status()
        wa = make_webaccess(tls=tls)
        got.update(adapters=[c["label"] for c in webaccess.all_ifaces()],
                   certificate="present" if _webaccess_have_cert(wa) else "none")
        return got
    if not free:
        raise CliError("web access is already running", EXIT_BUSY)
    if tls and shutil.which("openssl") is None:
        raise CliError("openssl not found (apt install openssl)", EXIT_MISSING_TOOL)
    window = min(opts["window"] or webaccess.DEFAULT_WINDOW_S, webaccess.MAX_WINDOW_S)
    wa = make_webaccess(tls=tls)
    try:
        wa.open_for(window)
        url = wa.url()
        if not url:
            raise CliError("no safe adapter to serve on (check the link, certificate and port)")
        code, secs = _webaccess_show_code(wa)
        if not code:
            raise CliError("could not issue a pairing code")
        session.update(state="serving", url=url, window_seconds=window)
        show(dict(session.status(), access_code=code, code_seconds=secs))
        if wait:
            wait(wa)
        else:
            while wa.window.is_open() and not session.stopping():
                time.sleep(0.25)
                current = wa.url()
                if current != url:
                    url = current
                    session.update(state="serving" if url else "waiting", url=url, window_seconds=window)
    except KeyboardInterrupt:
        pass
    finally:
        wa.close()


def _webaccess_have_cert(wa):
    try:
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


def _publish_power(bridge, allow):
    try:
        result = subprocess.run(["aiov2_ctl", "--status", "--json"], stdout=subprocess.PIPE,
                                check=True, timeout=5, text=True)
        snap = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return
    from .mqtt_bridge import power_readings
    for source, args in power_readings(snap, allow):
        getattr(bridge, "publish_" + source)(*args)


def _mqtt_sensor_readings(tracker):
    """Only refresh fields actually heard within the tracker’s freshness window."""
    from .sensors433 import STALE_S
    readings = []
    with tracker.lock:
        now = tracker.clock()
        for device in tracker.devices.values():
            # Device.last merges every packet, including old fields from quiet sensors.
            if not now - STALE_S <= device.last_seen <= now:
                continue
            fields = {}
            # After a clock correction the newest packet for one field may
            # be dated in the future. Do not fall back to a superseded value.
            seen = set()
            for stamp, values in reversed(device.history):
                if now - STALE_S <= stamp <= now:
                    fields.update((k, v) for k, v in values.items() if k not in seen)
                seen.update(values)
            if fields:
                readings.append((device.key, device.model, fields))
    return readings


def _serve_mqtt(bridge, session):
    from .gps import GPS, STALL_AFTER
    allow = bridge.settings["allow"]
    gps = GPS() if allow.get("gps") is True else None
    runner = tracker = None
    try:
        if allow.get("sensors433") is True:
            from . import sensors433
            tracker = sensors433.SensorTracker()
            runner = sensors433.Rtl433Runner(tracker)
            ok, message = runner.start()
            if not ok:
                raise CliError(message, EXIT_BUSY if message.lower().startswith("busy") else EXIT_ERROR)
        due = 0
        while not session.stopping():
            if runner is not None and not runner.running():
                status = runner.status
                if not status or status.startswith("Listening"):
                    status = "The 433 MHz receiver stopped."
                raise CliError(status)
            if gps:
                gps.read()
            if time.monotonic() >= due:
                if allow.get("battery") or allow.get("rails"):
                    _publish_power(bridge, allow)
                if gps:
                    fix = gps.current_fix()
                    data = {"fix": bool(fix)}
                    # A missing or expired SKY defaults to zero in the GPS engine.
                    sky = gps.last_sky_time
                    if sky is not None and 0 <= time.time() - sky <= STALL_AFTER:
                        data["satellites"] = gps.sky_sats
                    if fix and bridge.settings.get("position") is True:
                        data.update(latitude=fix["lat"], longitude=fix["lon"])
                        if fix.get("alt") is not None:
                            data["altitude"] = fix["alt"]
                    bridge.publish_gps(data)
                if tracker is not None:
                    tracker.age_out()
                    for key, model, fields in _mqtt_sensor_readings(tracker):
                        bridge.publish_sensor433(key, model, fields)
                due = time.monotonic() + 5
            if bridge.client is None or not bridge.client.connected:
                raise CliError(bridge.last_error or "broker disconnected")
            bridge.client.ping_if_due()
            time.sleep(0.25)
    finally:
        try:
            if runner is not None:
                runner.stop()
        finally:
            if gps:
                gps.close()


def run_mqtt(opts, mqtt, make_bridge, wait, session, show):
    from .mqtt_bridge import parse_port, valid_port

    action = opts["action"]
    free = session.acquire()
    if not free and action == "stop":
        session.stop()
    elif not free and action != "status":
        raise CliError("stop the running MQTT bridge first", EXIT_BUSY)
    settings = mqtt.load_settings()
    if settings.get("recovery_warning") and action in ("set", "start"):
        if action == "start" or not opts["fields"].get("host", "").strip() or "port" not in opts["fields"]:
            raise CliError(settings["recovery_warning"], EXIT_USAGE)
    if action in ("set", "start") and "port" not in opts["fields"] and not valid_port(settings.get("port")):
        raise CliError("Invalid saved port. Use --mqtt set --port with a value from 1 to 65535", EXIT_USAGE)
    if action == "set":
        f = dict(opts["fields"])
        port = f.get("port")
        if port is not None:
            try:
                f["port"] = parse_port(port)
            except ValueError as exc:
                raise CliError("--port must be between 1 and 65535", EXIT_USAGE) from exc
        sources = f.pop("allow", None)
        merged = mqtt.update_fields(settings, **f)
        if (merged.get("host"), merged.get("port")) != (settings.get("host"), settings.get("port")):
            merged.update(allow=dict.fromkeys(settings.get("allow", {}), False), position=False, alias_seed="",
                          username=f.get("username", ""), password=f.get("password", ""))
        if sources is not None:
            merged["allow"] = dict(merged.get("allow", {}), **sources)
            if merged["allow"].get("gps") is not True:
                merged["position"] = False
        mqtt.save_settings(merged)
        if merged.pop("recovery_warning", None):
            merged["recovery"] = "Original settings preserved in mqtt_bridge.json.corrupt"
        return dict(mask_password(merged), state="saved")
    if action == "status":
        live = {"state": "off"} if free else session.status()
        return dict(mask_password(settings), **live,
                    client="paho" if getattr(mqtt, "_paho", None) is not None else "built-in")
    if action == "stop":
        if settings.get("enabled") and valid_port(settings.get("port")):
            mqtt.save_settings(dict(settings, enabled=False))
        return {"state": "off"}
    if not settings.get("alias_seed"):
        import secrets
        settings["alias_seed"] = secrets.token_hex(32)
    settings["enabled"] = True
    bridge = (make_bridge or mqtt.MqttBridge)(settings)
    try:
        if not bridge.start():
            raise CliError("could not reach the broker at %s:%s: %s"
                           % (settings["host"], settings["port"], bridge.last_error or "connection refused"))
        mqtt.save_settings(settings)
        session.update(state="on", host=settings["host"], port=settings["port"])
        show(session.status())
        if wait:
            wait(bridge)
        else:
            _serve_mqtt(bridge, session)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            bridge.stop()
        finally:
            latest = mqtt.load_settings()
            if latest.get("enabled") and valid_port(latest.get("port")):
                mqtt.save_settings(dict(latest, enabled=False))


def run_meshcore(opts, make_switch, wait, session, show):
    free = session.acquire()
    if opts["action"] == "status":
        if not free:
            return session.status()
        status = make_switch().status()
        if status["meshtastic"] and not status["meshcore"]:
            status["mesh"] = "meshtastic"
        return dict(status, state="ok")
    name = opts["name"]
    if not free:
        if name == "meshcore":
            raise CliError("MeshCore is already running", EXIT_BUSY)
        session.stop()
    switch = make_switch()
    ok, message = switch.switch(name)
    if not ok:
        low = (message or "").lower()
        code = EXIT_BUSY if ("holds the lora" in low or "busy" in low or "did not let go" in low) else EXIT_ERROR
        raise CliError(message, code)
    if name != "meshcore":
        return dict(switch.status(), state="switched", engine=name, message=message)
    try:
        status = switch.status()
        session.update(**status, state="ok")
        show(dict(status, state="switched", engine=name, message=message))
        if wait:
            wait(switch)
        else:
            while not session.stopping():
                time.sleep(0.5)
                current = switch.engine.get_status()
                if not current.get("active"):
                    raise CliError("MeshCore lost the radio")
                if current != status["meshcore"]:
                    status["meshcore"] = current
                    session.update(**status, state="ok")
    except KeyboardInterrupt:
        pass
    finally:
        ok, message = switch.switch("off")
        if not ok:
            raise CliError(message)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def main(argv, *, make_webaccess=_default_webaccess, webaccess_wait=None,
         mqtt_module=None, make_bridge=None, make_switch=None, meshcore_wait=None, mqtt_wait=None,
         webaccess_tls=True, make_charger=None, load_below=None, out=print, err=None):
    """Run one link command. argv[0] selects the link or USB charging command.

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

    def show(result):
        out(format_result(result, opts["json"]))
        if out is print:
            sys.stdout.flush()

    try:
        if mode == "--phone-charge":
            from . import phone_charge
            opts = parse_phone_charge(rest)
            try:
                charger = make_charger() if make_charger is not None else phone_charge.Charger()
                result, code = run_phone_charge(opts, charger, load_below or phone_charge.load_below)
            except OSError as exc:
                raise CliError("Phone control unavailable: %s" % exc, EXIT_ERROR) from exc
            show(result)
            return code
        opts = {"--webaccess": parse_webaccess, "--mqtt": parse_mqtt, "--meshcore": parse_meshcore}[mode](rest)
        with _session(mode) as session:
            if mode == "--webaccess":
                result = run_webaccess(opts, make_webaccess, webaccess_wait, webaccess_tls, session, show)
            elif mode == "--mqtt":
                mqtt = mqtt_module if mqtt_module is not None else _import_mqtt()
                result = run_mqtt(opts, mqtt, make_bridge, mqtt_wait, session, show)
            else:
                result = run_meshcore(opts, make_switch or _default_switch, meshcore_wait, session, show)
        if result is not None:
            show(result)
        return EXIT_OK
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        emit(str(exc))
        return EXIT_ERROR
    except CliError as exc:
        if exc.code == EXIT_USAGE:
            return cli_common.argument_error(exc, emit)
        emit(str(exc))
        return exc.code
    except KeyboardInterrupt:
        emit("Stopped.")
        return EXIT_ERROR


def _import_mqtt():
    from . import mqtt_bridge
    return mqtt_bridge


def _default_switch():
    from . import meshcore_engine
    return meshcore_engine.MeshSwitch()
