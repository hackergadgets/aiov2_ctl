# Connecting an assistant to AIO

Use the owner's existing SSH access. Replace `MY-UCONSOLE` with their configured host alias. Run discovery as the ordinary device user. The output belongs to that device and may contain hardware or companion details.

```sh
ssh MY-UCONSOLE 'command -v aiov2_ctl'
ssh MY-UCONSOLE 'aiov2_ctl --status --json'
ssh MY-UCONSOLE 'aiov2_ctl --features --json'
ssh MY-UCONSOLE 'aiov2_ctl --channel --json'
```

| Question | Where to look |
|---|---|
| Which rails are on? | The status response contains `rails`, power telemetry and battery guard state. An off rail is a valid reading. |
| Which optional features exist here? | Inspect the feature report's `features`, `unfinished` and `pending` fields. Installed software and powered hardware are separate conditions. |
| Which code supplies updates? | Read `channel`, `branch`, `incoming` and `error`. Stable follows main. Beta follows beta. This check queries the configured remote, so a remote error makes update availability unknown. |
| Where is the checkout? | The normal installer records `repo_path` and `installed_by` in `/usr/local/share/aiov2_ctl/install.json`. Run `git rev-parse HEAD` in that recorded checkout. The installed controller and the checkout can differ after an incomplete update. |

Check command exit codes and parse stdout as JSON only when the command succeeds. Retain unknown values and error reasons. Use `aiov2_ctl --help` from the installed version for its supported commands. When sharing a report, include only the requested fields.

## Finding a feature

The [wiki index](wiki/_Sidebar.md) lists the software guides. The [desktop guide](wiki/Ops-App.md) describes controls that require the running graphical session. The [console guide](wiki/Ops-Console.md) describes the terminal interface implemented by `ops_agent/`. For [media](wiki/Media-Player.md), [GPS](wiki/GPS.md), [LoRa](wiki/LoRa-Mesh.md) and [SDR](wiki/SDR.md), check installation and relevant rail state before interpreting an empty screen. Check the age of the last successful reading when reporting a position or board status.

Reading the guides and JSON reports does not require starting a second GUI or taking a radio away from the active interface. For an interactive action, identify the relevant control and its documented prerequisites. Agree any install, update, radio transmission, rail switch or interruption to the user's session separately. Keep operator-only features under the operator's control.

## Integration status

The CLI JSON reports work over SSH today. There is no bundled MCP server, MCP connection profile or general remote GUI control API in this revision. The [capability catalogue and MCP issue](https://github.com/AceMedia/aiov2_ctl/issues/410) tracks those proposed discovery interfaces.
