**aiov2_ctl** is designed to be used from the command line first.

The CLI gives you direct, low-level visibility into what the AIO v2 board is actually doing - power draw, GPIO state, and how individual peripherals affect the system in real time.

All power readings come from the battery rail, which means you’re seeing what the hardware is genuinely consuming, not what the OS thinks is happening.

---

## Radio silence

Use the local keyboard. **Switching off Wi-Fi disconnects SSH over Wi-Fi.**
The Power tab and tray use the same switch as these commands.

```sh
aiov2_ctl --radio-silence status --json
sudo aiov2_ctl --radio-silence on
sudo aiov2_ctl --radio-silence off
```

The switch uses `rfkill` for Wi-Fi and Bluetooth. It stops meshtasticd and
powers down the LoRa rail. It does not cover external transmitters or prevent
another app turning a radio back on. Check status again after device changes.
The header shows SILENCE SET while the restore file exists. A recent Power
check changes that to RADIO SILENT or CHECK RADIOS.

If a read fails, check GPIO access, rfkill and systemd. A failed restore keeps
the saved settings. Reconnect any missing adapter and retry `off`. The switch
checks each saved adapter before unblocking it. If the desktop reports a sudo
error, refresh the controller's sudoers rules with `sudo aiov2_ctl --setup-sudoers`.

## Status

```bash
aiov2_ctl --status
```

Prints a one‑shot snapshot of system state:

- GPIO power state for GPS, LoRa, SDR and USB
- Active power source (battery or AC)
- Battery charge percentage
- Charge / discharge direction
- Battery rail voltage, current and power

**Tip:**  
Use this first when diagnosing power or peripheral issues.

---

## Live Power Monitor

```bash
aiov2_ctl --power
```

Runs a live, full‑screen power display (updates every second).

Shows:
- Whether the system is running on battery or AC
- Battery percentage and charge direction
- Real‑time battery voltage, current and power draw

Exit with **Ctrl+C**.

**Tip:**  
Ideal for spotting transient spikes when enabling radios or USB devices.

---

## Reading the state over SSH when the screen is dead

After a brown-out the unit can come back with a dead screen while it is still reachable over SSH. These
commands print the app's state as plain text, redacted the same way the Debug page is (no hostname, user,
IP or MAC), so they are safe to paste into an issue. Everything here is read only except `--app restart`
and `--crash clear --yes`, which spell the action out.

```bash
aiov2_ctl --home [--json]
aiov2_ctl --battery [--json]
aiov2_ctl --crash [list | show N | latest | clear --yes] [--json]
aiov2_ctl --report [--save FILE] [--issue-url]
aiov2_ctl --app [status | restart | log [-n 200]]
aiov2_ctl --what-works
aiov2_ctl --kit-test [quick | gps | sdr | lora | usb | together | flipper | iphone | android | devices | all] [--yes] [--speak | --quiet]
```

- `--home` is the one to reach for first: it prints the Home tiles as text - rails, battery percent, watts and
  direction, CPU and temperature, Wi-Fi, GPS fix and the services that are running.
- `--battery` is the detailed battery view: percent (honest or estimated), volts, amps, watts, direction,
  time left (or that it is charging) and the per-rail draw measured earlier.
- `--crash` lists the saved crash reports and prints one in full with its fingerprint. `clear --yes` removes
  the saved reports, log and sessions.
- `--report` prints the same report the app's Debug page prepares, and can save it to a file or print a
  pre-filled issue link.
- `--what-works` lists each feature as ready, bench tested, to set up or missing a part. It switches nothing on. See [What works on my kit](Ops-App#what-works-on-my-kit).
- `--kit-test` runs the [kit test](Reporting-Problems#test-the-kit) in the open Ops app, waits and prints the results.
  The app asks on screen before it switches a rail on. `--yes` answers that from here. It exits with 0 when nothing
  failed, 1 when something did and 2 when it could not run.
- `--app` says whether the GUI is running and on which display, tails its log, or restarts it the safe way
  (a SIGTERM to the running app, then a fresh start - never a hard kill).

See [Troubleshooting](Troubleshooting) for how to use these after a flat-battery freeze.

---

## Power tools

```bash
aiov2_ctl --power-report [--json]
aiov2_ctl --power-profile [status|performance|balanced|battery]
aiov2_ctl --power-auto status|on|off|apply|set battery=<profile> charging=<profile>
aiov2_ctl --light-sleep [status|on|off]
aiov2_ctl --benchmark [cpu|memory|disk|all|history] [--json] [--dir FOLDER]
```

A read only report of how the device is set up, with suggestions; performance, balanced and battery profiles
(changing one needs sudo and lasts until the next reboot); a rule that picks the profile on battery and on charge
while the tray or app runs; and a short benchmark with a history. See [Power Tools](Power-Tools).

---

## Watch Mode

```bash
aiov2_ctl --watch
```

Compact, single‑line live output suitable for SSH and tmux.

Displays:
- GPIO ON/OFF state for all peripherals
- Power source
- Battery state and percentage
- Current power draw

**Tip:**  
Best for long‑running observation while working in another pane.

---

## GPIO Control

```bash
aiov2_ctl GPS on
aiov2_ctl SDR off
```

Manually power peripherals via GPIO.

Available features:
- `GPS`
- `LORA`
- `SDR`
- `USB`

Changes take effect immediately.

**Tip:**  
Always power on the required module before launching related software.

---

## Rail Boot State Commands

Set per-feature rail state to apply at system boot:

```bash
aiov2_ctl --boot-rail <FEATURE> on
aiov2_ctl --boot-rail <FEATURE> off
aiov2_ctl --boot-rail <FEATURE> status
aiov2_ctl --boot-rails-status
```

Supported features:

- `GPS`
- `LORA`
- `SDR`
- `USB`

Examples:

```bash
aiov2_ctl --boot-rail SDR on
aiov2_ctl --boot-rail LORA off
aiov2_ctl --boot-rail SDR status
aiov2_ctl --boot-rails-status
```

Notes:

- `on/off` updates effective boot configuration used by the boot service.
- Settings are applied at startup by `aiov2-rails-boot.service`. All four rails default to off on a fresh install. Before the service runs, an undriven SDR pin is reported as on according to its hardware default.
- The boot service sets and checks pins only. To start Meshtastic at boot, enable both the LoRa boot rail and `--mesh-on-boot`. Switching the LoRa rail during normal use still controls the service.

For the confirmed AIO v2 pinout, early firmware rail settings are optional:

```bash
aiov2_ctl --firmware-gpio show
sudo aiov2_ctl --firmware-gpio apply
sudo aiov2_ctl --firmware-gpio remove
```

The preview shows the proposed config.txt contents. Apply and remove also
have the following aliases. On-device boot verification is pending.

```bash
sudo aiov2_ctl --sync-firmware-gpio
sudo aiov2_ctl --sync-firmware-gpio --remove
```

The first command appends a managed block under `[all]` and keeps a
timestamped copy named `config.txt.aio-gpio-backup-*` beside `config.txt`. It refuses conflicting
GPIO directives in that file. Review any included firmware config files for
conflicts before enabling this option. Run the sync again after changing boot
rail settings. The second command removes the managed block and keeps the
backup. Removing the AIO apps or uninstalling the controller also removes the
block. The current firmware pin profile is `v2` (the default system config
value for `board_profile`). Revised hardware requires a confirmed pinout.

---

## Fan curve on a CM5

```bash
aiov2_ctl --fan
aiov2_ctl --fan cool
sudo aiov2_ctl --fan cool --yes
```

Shows the CM5 fan curve, shows a change without making it, and makes it. See [Power tools](Power-Tools.md#fan-curve-on-a-cm5).

## Battery size and calibration

```bash
aiov2_ctl --battery-size
aiov2_ctl --battery-size 3500 x2
sudo aiov2_ctl --battery-size 3500 x2 --yes
sudo aiov2_ctl --battery-size normal --yes
aiov2_ctl --battery-calibrate
sudo aiov2_ctl --battery-calibrate start --yes
aiov2_ctl --battery-calibrate load --yes
sudo aiov2_ctl --battery-calibrate stop
```

Tells the battery gauge how big your cells are, and calibrates it. See [Power tools](Power-Tools.md#battery-size-and-calibration).

## Ethernet on a CM5

```bash
aiov2_ctl --ethernet-port
aiov2_ctl --ethernet-port on
sudo aiov2_ctl --ethernet-port on --yes
sudo aiov2_ctl --ethernet-port off --yes
```

Some images switch the CM5's own Ethernet port off, so the socket on an AIO board does nothing. The first command says whether that has happened. Try reinstalling the kernel package first, as newer ones have it put right: `sudo apt install --reinstall clockworkpi-kernel`, then restart.

If the port is still missing, `on` shows the small overlay that switches it back on and the lines it would add to `config.txt`, and changes nothing. With `sudo` and `--yes` it makes the change, keeps a backup of `config.txt` beside it, and needs a restart. `off` takes both out again. It refuses if the port is already there, on a CM4, if you have an Ethernet overlay of your own, or without `device-tree-compiler`.

LOCOSP [worked out the cause and the overlay](https://forum.clockworkpi.com/t/20800/72), and Rex found the mistake in the image. The port has always worked on mine, so I have only tested this against made up files. If you need it, please tell me how it goes on [issue 542](https://github.com/AceMedia/aiov2_ctl/issues/542).

## GPS satellites

```bash
aiov2_ctl --gps-systems
aiov2_ctl --gps-systems beidou
```

Shows or chooses which satellites the receiver uses alongside GPS. See [GPS](GPS.md#choosing-the-satellites).

## Measure Power Delta

```bash
aiov2_ctl --measure SDR
```

Measures the **real power impact** of enabling or disabling a single hardware feature.

Unlike rail or USB estimates, this uses **battery current as the truth source**, which captures everything downstream: regulators, inefficiencies, startup spikes, and real load.

---

### What It Does

The measurement process is deliberately simple and repeatable:

1. Samples baseline battery power with the feature **OFF**
2. Toggles the feature **ON**
3. Waits for the system to settle
4. Samples battery power again
5. Reports the delta (Δ) in watts

This gives you a *net cost* of that feature under real-world conditions.

---

### Basic Example

```bash
aiov2_ctl --measure SDR
```

Typical output:

```
Measure: SDR (GPIO7)
Power source: Battery
Current state: OFF

Results
----------------
OFF: 3.21 W
ON : 3.87 W
Δ   +0.66 W
```

Interpretation:
- Enabling the SDR increases total system draw by ~0.66 W
- This includes the SDR itself **and** any supporting power overhead

---

### Available Sub‑Options

```bash
aiov2_ctl --measure <FEATURE> [--seconds N] [--interval S] [--settle S]
```

#### `--seconds N`
How long to sample power in each state.

- Default: `3`
- Use higher values for noisy loads (Wi‑Fi, SDR)

Example:
```bash
aiov2_ctl --measure SDR --seconds 6
```

#### `--interval S`
Time between individual samples (seconds).

- Default: `0.2`
- Lower values = more samples, slightly noisier
- Higher values = smoother averages

Example:
```bash
aiov2_ctl --measure USB --interval 0.5
```

#### `--settle S`
Delay after toggling the feature before sampling begins.

- Default: `1`
- Useful for radios and USB devices that spike briefly on startup

Example:
```bash
aiov2_ctl --measure GPS --settle 2
```

---

### Feature‑Specific Tips

**SDR**
- Expect higher deltas when actively receiving
- Ensure no other SDR application is running
- Allow time to settle before sampling

**LoRa**
- Extremely low idle draw
- Deltas may sit near the noise floor unless transmitting

**GPS**
- Initial lock can spike power briefly
- Longer settle times give more representative readings

**USB**
- Captures *everything* on the USB rail
- Useful for diagnosing brownouts and instability

---

### Interpreting Results

- **< 0.05 W**  
  Below the noise floor. Treat as zero.

- **0.05 to 0.2 W**  
  Very low‑power peripheral or idle radio.

- **0.3 to 1.0 W**  
  Active radios, SDR, or USB devices.

- **> 1.0 W**  
  Sustained heavy load or combined peripherals.

---

### Best Practices

- Run on **battery**, not AC  
  Charging masks real consumption.

- Close background applications  
  Especially SDR, GPS, and radio services.

- Repeat measurements  
  Consistency matters more than single readings.

- Trust direction as well as magnitude  
  The sign (+/-) tells you whether the feature adds or removes load.

---

### Why This Exists

This mode exists to answer practical questions:

- What does this feature *actually* cost?
- Why does enabling Bluetooth cause instability?
- Is a brownout software or power‑budget related?

If the battery current says it happened, it happened.


---

## GUI

```bash
aiov2_ctl --gui
```

Launches the system tray interface.

- Right‑click: toggle peripherals, rails on boot, boot device, services, power, updates
- Left‑click: compact status window
- Updates once per second

See [GUI](GUI).

---

## Autostart

```bash
aiov2_ctl --autostart
aiov2_ctl --no-autostart
```

Enable or disable GUI autostart on login (user‑level).

---

## Help

```bash
aiov2_ctl --help
```

Prints the full command reference and post‑install tips.

---

## Notes on Power Accuracy

- Battery current is the truth source
- USB rail and reported adapter values are ignored
- Short spikes matter more than averages
- Noise floor is approximately **±0.05 W**

---

## Installing, removing and updating

Full details: [Installation](Installation), [Uninstall](Uninstall), [Updates and Channels](Updates-and-Channels).

```bash
aiov2_ctl --features                       # what can be installed, what is on by default, what is here now
aiov2_ctl --features --json                # the same as data
aiov2_ctl --install --dry-run              # the plan, in plain words; changes nothing and needs no root
sudo aiov2_ctl --install                   # a new machine: choose from a list. One already set up: what it has, brought up to date
sudo aiov2_ctl --install --all             # every public feature, including the IGA browser and the security tools
sudo aiov2_ctl --install --only core       # the smallest install: the command line and the rails
sudo aiov2_ctl --install --only core,tray  # the same with the tray
sudo aiov2_ctl --install --without app,console
sudo aiov2_ctl --install --pick            # tick the features you want on screen, then see the plan
sudo aiov2_ctl --install --yes             # do not ask; needed when there is no terminal to ask on
aiov2_ctl --installer                      # the same as a window; run it as yourself
sudo aiov2_ctl --repair                    # put back what is recorded as installed and has gone missing
sudo aiov2_ctl --apply --keep core,tray,gps  # make the installed features exactly these: the rest are removed
sudo aiov2_ctl --uninstall --only flipper  # remove one feature, and whatever cannot work without it
sudo aiov2_ctl --uninstall                 # remove everything this tool installed
sudo aiov2_ctl --uninstall --only gps --packages  # and its packages that nothing staying uses
aiov2_ctl --features packages              # each feature's packages: installed and available versions
aiov2_ctl --features packages gps --json   # one feature, as data
sudo aiov2_ctl --features update gps       # upgrade or install just that feature's packages
sudo aiov2_ctl --features refresh          # apt-get update: the one step that contacts the package servers
aiov2_ctl --system-updates                 # what system updates are waiting, and which need a restart
sudo aiov2_ctl --system-updates apply      # install them (apt-get upgrade); refuses on battery
sudo aiov2_ctl --system-updates apply --full --on-battery  # full-upgrade, and on battery anyway
aiov2_ctl --update                         # run it as yourself; it asks before it uses root
aiov2_ctl --channel                        # which channel this is on, and what is waiting
aiov2_ctl --channel beta                   # switch to beta, then update
aiov2_ctl --channel stable                 # and back
aiov2_ctl --version                        # the version, its fingerprint and the release it came from
aiov2_ctl --extras                         # programs from other people that the app can use
aiov2_ctl --extras kismet                  # the exact commands for one, changing nothing
sudo aiov2_ctl --extras kismet --yes       # run them
```

The channels are stable (`main`) and beta (`beta`). The `dev` branch is for development and is not a channel. See [The branches](Updates-and-Channels#the-branches).

## Health check

```bash
aiov2_ctl --doctor
```

Read only. See [Health Check](Health-Check).

## Boot device

```bash
aiov2_ctl --boot-device status
sudo aiov2_ctl --boot-device sd
sudo aiov2_ctl --boot-device nvme
sudo aiov2_ctl --boot-device toggle
```

Sets whether the CM5 bootloader tries SD/eMMC or NVMe first, by editing `BOOT_ORDER` with `rpi-eeprom-config --apply` (`sd` is `0xf61`, `nvme` is `0xf16`). It needs the `rpi-eeprom` package and takes effect at the next reboot. `status` needs no root.

## Radios and companions

```bash
aiov2_ctl --wifi radios [--json]
aiov2_ctl --wifi scan [--iface wlan0|wlan1] [--json] [--save]
sudo aiov2_ctl --wifi-listen --iface wlan1 --channel 6 --seconds 60 --json
sudo aiov2_ctl --wifi-listen --restore
sudo aiov2_ctl --wifi-monitor on|off
aiov2_ctl --wifi-monitor status
sudo aiov2_ctl --wifi-survey [--band 2g|5g|all] [--seconds N] [--pcap] [--json]
sudo aiov2_ctl --bt-scan [--seconds 30] [--json]
aiov2_ctl --net status | neighbors [--json]
sudo aiov2_ctl --net listen [--seconds 30] [--json]
aiov2_ctl --modem [status | setup APN [--auto] [--yes] | up | down | forget] [--json]
aiov2_ctl --assess posture [--mine BSSID,...] [--json]
aiov2_ctl --assess devices [--yes] [--json]
sudo aiov2_ctl --assess link --bssid BSSID [--channel 6] [--seconds 20] [--json]
aiov2_ctl --companions [--json]
aiov2_ctl --flipper info | ls [/ext] | apps | open <APP>
aiov2_ctl --flipper put LOCAL REMOTE [--force] | get REMOTE [LOCAL] | mkdir REMOTE
aiov2_ctl --flipper clock [set --yes]
aiov2_ctl --flipper power [--json] | bridge --yes
aiov2_ctl --flipper saved [nfc|rfid|infrared|subghz] [--json] | logs [pull] [--json]
aiov2_ctl --flipper catalogue [APP] [--json | --sha256 HASH] | install APP.fap [--category Tools] [--sha256 HASH] [--force]
aiov2_ctl --flipper screen [--live] [--seconds N] [--png FILE] | listen subghz HZ [--seconds N]
aiov2_ctl --marauder info | scan [MODE] [--seconds N] [--json] | recon [--seconds N] [--json] | list [aps|stations] | channel [N] | stop
```

See [Wi-Fi and Bluetooth](Wi-Fi-and-Bluetooth) and [Companion Devices](Companion-Devices).

For a defensive, read-only check of your own network (encryption, WPS, evil twins, exposed services), see [Network Assessment](Network-Assessment).

## SDR tools

```bash
sudo aiov2_ctl --sdr-biastee on|off
aiov2_ctl --sdr-biastee status
```

Powers the SDR antenna input (bias tee) each time `readsb` starts, for an active antenna or inline LNA. Only switch it on with an antenna or LNA that expects DC power; it stays on until the SDR loses power.

```bash
sudo aiov2_ctl --fix-sdr
```

Frees the RTL-SDR from the kernel's DVB television driver when radio programs cannot open it. See [SDR](SDR).

```bash
aiov2_ctl --sdr-owner [status|app|adsb|ais|sdrpp] [--yes]
```

Shows which program has the dongle, or hands it to another. Without `--yes` it only says what it would stop and start. See [SDR](SDR#one-program-at-a-time).

```bash
aiov2_ctl --sdrpp-sound [--yes]
```

Adds the PulseAudio sink SDR++ lacks on Debian 13 to your own SDR++ settings, keeping a copy. Without `--yes` it only shows the change. Run it without `sudo`, with SDR++ closed.

## Apps, services and the clock

```bash
sudo aiov2_ctl --add-apps          # Meshtastic, SDR++, PyGPSClient, tar1090
sudo aiov2_ctl --remove-apps
aiov2_ctl --mesh-on-boot status    # is meshtasticd started at boot?
aiov2_ctl --mesh-on-boot           # start it at boot
aiov2_ctl --mesh-off-boot          # the default: runtime LoRa switching controls it
sudo aiov2_ctl --sync-rtc          # write the system time to the hardware clock
aiov2_ctl --rtc                    # what the hardware clock holds against system time (read only)
sudo aiov2_ctl --rtc-from-gps      # write GPS time to the hardware clock, once, after asking
aiov2_ctl --check-update           # look for an update and offer to install it
```

Only run `--sync-rtc` once the system time is right, for example after it has been set from the network. Away from any network, `--rtc-from-gps` sets the hardware clock straight from the GPS instead: it needs a real fix, shows you GPS, system and clock time side by side, asks before writing, and leaves the system clock alone. `--rtc` shows what the clock holds and warns when it has clearly lost power, which usually means the CR1220 backup battery is missing or flat. To keep the system clock itself on GPS time, see `--gps-time`. See [Applications](Applications), [LoRa Mesh](LoRa-Mesh) and [GPS](GPS).

## Common fixes

```bash
aiov2_ctl --fixes                              # check the fixes the uConsole community commonly needs
sudo aiov2_ctl --fixes apply                   # apply the safe ones (asks first)
sudo aiov2_ctl --fixes apply --only ant2 --yes # apply one consent-only fix by name
```

`--fixes` is read only and needs no root. It checks each common fix and shows its state, its risk and the exact command or config line that would fix it, grouped as safe, consent-only or documented. The apply path touches only the safe idempotent fixes unless a consent fix is named, backs up any file it edits to `*.pre-fix`, and refuses apt steps on battery. Nothing is applied without asking. See [Common Fixes](Common-Fixes).

## Every command

`aiov2_ctl --help` has the options. This is the whole list, with where to read more. **sudo** marks a command that needs root to make a change.

**The board and power**

| Command | What it does |
|---|---|
| `GPS on`, `LORA off`, and so on | Switch a rail |
| `--status`, `--power`, `--watch`, `--measure` | Read the board, now or live, or measure one rail |
| `--home`, `--battery` | The Home tiles and the battery as text |
| `--boot-rail`, `--boot-rails-status` (sudo to change) | Which rails come on at boot |
| `--firmware-gpio`, `--sync-firmware-gpio` (sudo) | Set the rails earlier, from `config.txt` |
| `--rail-check` | Whether the device behind each rail has turned up |
| `--usb-rail-check`, `--usb-rail-mark`, `--usb-rail-clear` | The [USB brown-out guard](Troubleshooting#the-brown-out-guard) |
| `--battery-guard`, `--brownout-check` | [Battery warnings and the safe shutdown](Power-&-Telemetry) |
| `--battery-size`, `--battery-calibrate` (sudo) | [The battery gauge](Power-Tools#battery-size-and-calibration) |
| `--power-report`, `--power-profile`, `--power-auto`, `--light-sleep`, `--benchmark`, `--fan` | [Power Tools](Power-Tools) |
| `--phone-charge` | [iPhone charging over USB](#iphone-charging-over-usb) |
| `--radio-silence` (sudo) | Wi-Fi, Bluetooth and LoRa off together, and back |
| `--boot-device` (sudo) | Start from SD or NVMe first |
| `--ethernet-port` (sudo) | The CM5's own Ethernet port |
| `--rtc`, `--sync-rtc`, `--rtc-from-gps` (sudo) | The hardware clock |

**The tray, the app and Squelch**

| Command | What it does |
|---|---|
| `--gui`, `--autostart`, `--no-autostart` | [The tray](GUI) |
| `--app`, `--mode` | The Ops app: its state, its log, and [kit modes](Ops-App#kit-modes) |
| `--dictate`, `--dictate setup` | [Dictation](Squelch#dictation) into any window |
| `--what-works`, `--kit-test` | What this kit can use, and the [kit test](Reporting-Problems#test-the-kit) |
| `--crash`, `--report` | Crash reports, and the report for an issue |

**Radios**

| Command | What it does |
|---|---|
| `--decode`, `--record`, `--calibrate`, `--fm`, `--receivers` | [SDR](SDR) and [Decoders](Decoders) |
| `--sdr-owner`, `--sdrpp-sound`, `--fix-sdr`, `--sdr-biastee` | [SDR tools](#sdr-tools) |
| `--satpasses`, `--tiles` | [Satellites](Satellites) and [Offline Maps](Offline-Maps) |
| `--gps-time`, `--gps-systems` | [GPS](GPS) time and satellites |
| `--lora-owner`, `--mesh-on-boot`, `--mesh-off-boot`, `--meshcore`, `--lorawan` | [LoRa Mesh](LoRa-Mesh) and [MeshCore](MeshCore) |
| `--transmit` | [Transmit](Transmit). A dry run unless you add `--yes` |

**Networks and what is nearby**

| Command | What it does |
|---|---|
| `--wifi`, `--wifi-listen`, `--wifi-survey`, `--wifi-monitor`, `--bt-scan` | [Wi-Fi and Bluetooth](Wi-Fi-and-Bluetooth) |
| `--csi`, `--wardrive`, `--ble-adv`, `--remote-id`, `--flock` | Sensing, survey logs, Bluetooth adverts, drones and Flock cameras |
| `--net`, `--traffic`, `--modem` | The wired network, passive traffic and a 4G modem |
| `--assess` | [Network Assessment](Network-Assessment) |
| `--webaccess`, `--mqtt` | [Web Access](Web-Access), and Home Assistant |
| `--companions`, `--flipper`, `--marauder` | [Companion Devices](Companion-Devices) |

**Installing and looking after it**

| Command | What it does |
|---|---|
| `--install`, `--installer`, `--features`, `--apply`, `--repair`, `--uninstall` (sudo) | [Installation](Installation) and [Uninstall](Uninstall) |
| `--extras` (sudo to install) | [Extras from other people](Installation#extras-from-other-people) |
| `--update`, `--check-update`, `--update-status`, `--finish-update`, `--channel`, `--version` | [Updates and Channels](Updates-and-Channels) |
| `--system-updates` (sudo to install) | The system's own packages |
| `--add-apps`, `--remove-apps` (sudo) | [Applications](Applications) |
| `--doctor`, `--fixes` | [Health Check](Health-Check) and [Common Fixes](Common-Fixes) |
| `--setup-sudoers` (sudo) | Lets the tray make changes without a password |
| `--help` | The full reference |

## Privileges

- Anything run as root only ever executes the installed copy, `/usr/local/bin/aiov2_ctl`, which only root can change. A boot-rail or similar command run from a checkout in your home refuses and tells you to install first.
- `sudo aiov2_ctl --setup-sudoers` adds `/etc/sudoers.d/aiov2_ctl` so the tray can change boot rails, the boot device and the `meshtasticd` and `readsb` services without a password. The rules are exact commands with no wildcards and are checked with `visudo` before they are written. Those commands load code only from `/usr/local/lib/aiov2_ctl`, which the installer fills and only root can change, never from your checkout. `sudo aiov2_ctl --setup-sudoers --remove` takes them away.
- Set `"require_signed_updates": true` in the system config to require a signed commit. Stable and beta also require a signed annotated release tag in this mode. Missing or unsigned releases block the update and channel switch. User settings cannot disable the system requirement.

## Radio, sensing and platform commands

Each command has its own `--help`. Use the installed version's help for arguments and prerequisites.

| Commands | Purpose |
|---|---|
| `--decode KIND [--seconds N] [--mhz MHz] [--json]` | Receive and classify for 1 to 3600 seconds (default 20). Use `--decode --help` for modes and tuning options. DMR counts public sync patterns only, P25 checks site signal levels and TETRA reports frame metadata. No speech is output. |
| `--decode subghz-survey --presses N [--report FILE]` | Judge one remote as fixed or rolling over 2 to 10 presses, one listening window each. The report is `.csv` or `.json` and holds no code or serial number. |
| `--record`, `--calibrate`, `--fm` | Shared SDR recording, oscillator calibration and FM listening. |
| `--satpasses`, `--tiles`, `--gps-time` | Satellite pass prediction, map cache and GPS time. |
| `--webaccess`, `--mqtt`, `--meshcore` | Phone status access, MQTT and MeshCore. |
| `--csi`, `--wardrive`, `--traffic` | CSI sensing, wardrive logs and passive traffic monitoring. |
| `--ble-adv`, `--remote-id`, `--flock` | Advertisement decoding, drone Remote ID and possible Flock sightings. |
| `--lorawan` | Read the open headers of LoRaWAN frames on the LoRa radio. Receive only. Pauses Meshtastic with `--yes` and starts it again after. |
| `--transmit` | Guarded frame synthesis, dry run by default. A real send requires explicit `--yes` and suitable hardware. |

See [Decoders](Decoders), [SDR](SDR), [Wi-Fi and Bluetooth](Wi-Fi-and-Bluetooth), [Offline Maps](Offline-Maps), [Web Access](Web-Access) and [Transmit](Transmit).

## Spectrum occupancy

Enable Spectrum occupancy in Settings, power the SDR and stop other users of the dongle.
Choose a band in Occupancy and select Start. The recording continues across tabs for up to
24 hours. Stop ends it after the current pass. Disabling the tab ends recording too.
Use the saved recording list to reopen a session. The chart runs from low to high frequency
and from oldest to newest down the screen. Arrow keys inspect cells. A cell covering several
passes shows the strongest reading, its time and the live GPS position for that pass, if available.

The agent also supports custom ranges. From the project directory, with rtl_power installed,
run these commands as your normal user.

```bash
python3 -m ops_agent.occupancy record --lo 144 --hi 146 --bin 12.5 --hours 2 --interval 10
python3 -m ops_agent.occupancy list
python3 -m ops_agent.occupancy show /path/to/recording.jsonl --json
```

Range limits use MHz, bin width uses kHz and interval uses seconds. Each pass stores up to
256 columns in quarter dB steps above the local noise floor. The busiest list counts passes
at least 10 dB over the floor, excluding missing readings. It flags possible RTL crystal
harmonics. Files under `~/Recordings/Occupancy` can contain location history.

### Phone access, MQTT and MeshCore over SSH

Run these commands as the same user in both terminals. The first terminal owns the foreground session. Use Ctrl-C there or the matching stop command in the second terminal. Add `--json` for a single machine-readable result, printed as soon as the service is ready.

- `aiov2_ctl --webaccess start --window 600` opens [Web Access](Web-Access) for ten minutes and prints the HTTPS URL and pairing code. Only an explicit start listens. The saved adapter choices apply. Use `--webaccess status` to check the CLI window or `--webaccess stop` to close it.
- `aiov2_ctl --mqtt set --host ha.local --port 1883 --topic kit --allow battery,rails` saves the bridge settings. `--allow` and `--deny` change only the named sources. Choose from `battery,rails,gps,sensors433` or use `--allow none` to clear all four. The sensors433 option runs rtl_433 under the shared receiver lock. All start disabled. GPS coordinates require the separate position setting. Use a trusted network as the broker connection is unencrypted. `--mqtt start` runs the publisher, `--mqtt status` masks the saved password and `--mqtt stop` disconnects it. Stop before changing the settings.
- `aiov2_ctl --meshcore engine meshcore` runs [MeshCore](MeshCore) in receive-only mode. Check it with `--meshcore status`. Use `--meshcore engine meshtastic` to hand the radio to Meshtastic or `--meshcore engine off` to turn the rail off.

These commands manage CLI sessions. Close a web window opened in the desktop app from the app itself.

### iPhone charging over USB

Use `aiov2_ctl --phone-charge status --json` for the connected devices and last requested modes. With suitable USB permissions, use `--phone-charge off` or `--phone-charge on` to change the request without disconnecting data. A request is not a measurement of current. A manual override lasts until unplugged or until `--phone-charge auto` re-evaluates the rule. Use `--phone-charge auto --below 30` for a single check.

For ongoing control, install the Ops app with the controller installer and select **Manage iPhone charging over USB** in Power. If `aiov2-phone-charge.service` is not running, Power asks once whether to enable and start it (or run `sudo systemctl enable --now aiov2-phone-charge.service` yourself). The service uses the installing user's default Ops settings file under `~/.config/ops_gui`. The default threshold is 30%. Normal power returns on mains or five percentage points above the threshold. Turning off the policy restores automatic cuts and preserves manual overrides. This requires libusb and a compatible phone.

### Phone Bluetooth tether

Pair the phone first and create a NetworkManager Bluetooth PAN profile named **iPhone Bluetooth** for an iPhone, or **Android Bluetooth** for an Android phone (the iPhone profile is used if both exist). The service needs NetworkManager, BlueZ, iproute2 and ping. The Ops app installer installs the service disabled. Switch on **Keep the phone tether alive** in Power to opt in. When the service is not running, Power asks once whether to enable and start `aiov2-phone-link.service`; No only saves the setting, and the PHONE card then says the service is not running. You can also run `sudo systemctl enable --now aiov2-phone-link.service` yourself. When installing from the Debian package instead, first set `OPS_SETTINGS=/home/your-user/.config/ops_gui/settings.json` in `/etc/default/aiov2-phone-link`, using your own login name.

Net shows the link state. The keeper pings the phone gateway every 30 seconds (every 60 seconds for an Android phone, which also backs off more gently), pauses for Bluetooth scans or radio silence, and backs off after failed joins. Explicit errors and response times help distinguish an absent phone from one that refuses the connection. Switch the keeper off in Power to stop retries without disconnecting an existing link.

## Updating from a script or an agent

Two commands are for a run with nobody at the keyboard, such as a script over SSH or an agent looking after the device.

`aiov2_ctl --update-status` says where an update stands. It reads only, and it does not use the network. With `--json` it prints fixed keys:

| Key | What it holds |
| --- | --- |
| `state` | `current`, `program` (new code is in the checkout and not put in place) or `installer` (the installed version's installer has not finished) |
| `next` | The one command that moves it on, or empty when there is nothing to do or another install is running |
| `busy` | Another install is running now |
| `installer_open` | An installer window is open on the screen |
| `stale` | Which of `tray` and `app` are still running the old version |
| `root` | `sudo` when sudo needs no password, `pkexec` when the desktop will ask, or nothing |
| `last` | How the last install run ended |
| `release_check` | The last release looked at by an update: `outcome` (`verified`, `not-provided` or `refused`), `release`, `commit`, `reason` in plain words and `checked` (when, in seconds since 1970), or nothing |

`aiov2_ctl --finish-update --yes` finishes an update that is part done and never asks a question. It does nothing when there is nothing to finish, and it waits its turn when another install is running. Without `--yes` it asks on a terminal and refuses anywhere else.

To take a new release with no questions, run `aiov2_ctl --update --yes`, then `aiov2_ctl --update-status --json` to see that `state` is `current` and what is in `stale`. If the update was refused, `--update` exits with 1, `state` stays as it was and `release_check` says why.

Putting a new `aiov2_ctl` in place by hand, without its installer, leaves the update part done: the tray then offers to finish it at every start. Use the commands above instead.
