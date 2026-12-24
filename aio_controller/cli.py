from collections.abc import Sequence
from typing import NoReturn
from .config import BOARD_PROFILE, CONFIG_PATH, __version__, ethernet_port_command, fan_command, sync_firmware_gpio_command
from .battery_size import battery_calibrate_command, battery_size_command
from .fixes import firmware_gpio_command
from .install import file_stamp, _COMMIT_RE, running_release
from . import CONTROLLER_PATH
import argparse
import json
import math
import os
import subprocess
import sys
from . import asset
from .adsb_feed import adsb_feed_command
from .common import rerun_with_sudo
from .config import GPIO_MAP, print_rails_on_boot_status, set_feature_on_boot
from .desktop import shared_status
from .devices import (
    bt_command, monitor_command, net_command, show_companions,
    survey_command, wifi_command
)
from .extras import extras_command
from .fixes import fixes_command
from .flipper_tools import flipper_tools_command, marauder_tools_command
from .gpio import (
    GpioController, apply_rails_on_boot, usb_rail_check_command, usb_rail_clear_command,
    usb_rail_mark_command, usb_rail_on_guarded
)
from .gui import run_gui
from .handover import carry_on_command, carry_on_from, other_trays
from .install import (
    finish_update_command, update_status_command,
    add_apps, apply_command, boot_device_command, channel_command, check_update_interactive,
    disable_autostart, enable_autostart, features_command, fix_sdr, install_command, pending_update,
    remove_apps, restore_command, run_installer, sdr_biastee, sdr_recovery, setup_sudoers, sync_rtc,
    system_updates_command, unfinished_notice_for, uninstall_command, update_install_command,
    update_self, wifi_monitor, wiki_pictures_command
)
from .light_sleep import light_sleep_command
from .modem import modem_command
from .network import assess_command, wifi_active_command
from .power import benchmark_command, power_auto_command, power_profile_command, power_report_command
from .sdr_owner import sdr_owner_command, sdrpp_sound_command
from .service import apply_mesh_on_boot, gps_help_gpsd, gps_systems_after_power_on, gps_systems_command, lora_owner_command, print_mesh_on_boot_status
from .status import (
    _ops_agent_cli, _ops_gui_module, app_command, battery_cli_command, crash_command, doctor_command, rail_check_command, rail_on_followup, rtc_from_gps_command, rtc_status_command, home_command,
    dictate_command, kit_test_command, radio_silence_command, report_command, show_power_live, show_status, show_watch,
    what_works_command
)
from .telemetry import (
    apply_configured_resistance, battery_guard_command, brownout_command, measure_feature
)


BANNER = """
   db    88  dP"Yb      Yb    dP oP"Yb.
  dPYb   88 dP   Yb      Yb  dP  "' dP'
 dP__Yb  88 Yb   dP       YbdP     dP'
dP\"\"\"\"Yb 88  YbodP         YP    .d8888
"""

APP_HEADER = f"""{BANNER}
aiov2_ctl: HackerGadgets uConsole AIOv2 control + telemetry tool
"""

BASH_COMPLETION = asset("aiov2_ctl.bash")



def clear_screen() -> None:
    # Works in SSH, local TTY, tmux
    print("\033[2J\033[H", end="", flush=True)

def draw_header(title: str | None = None) -> None:
    clear_screen()
    print(BANNER)
    if title:
        print(f"\n{title}")
        print("-" * len(title))
    print()


# ==============================
# Post-install / Usage tips
# ==============================
POST_INSTALL_TIPS = """
NEXT STEPS / TIPS

Meshtastic
----------
An open-source, off-grid, decentralised mesh network for low-power devices.

 • Launch: meshtastic-ui
 • Set your call sign and country in settings
 • US users: set Frequency Slot to 20
 • Map packs go in: /home/USER/.portduino/default/maps
 • Ensure the LoRa module is powered on (use aiov2_ctl if needed)

SDR++ (Brown)
-------------
A lightweight, open-source SDR application.

 • Launch: sdrpp
 • Select the RTL-SDR from Sources (top-left)
 • Click ▶ Play to start receiving

Audio on Debian Trixie (PipeWire):
 • Open the left sidebar
 • Go to Module Manager
 • Search for: audio
 • Add: linux_pulseaudio_sink
 • Open Sinks and select your audio output

tar1090
-------
Web interface for ADS-B decoders (readsb / dump1090-fa).

 • tar1090 runs on top of readsb
 • The SDR can only be used by one app at a time
 • This setup starts readsb when tar1090 launches and stops it on exit

PyGPSClient
-----------
Graphical GPS / GNSS diagnostics tool.

 • Launch: pygpsclient
 • Initial GPS lock may take time (antenna dependent)
 • Opens on /dev/serial0 (the GPS UART) at 9600 baud
 • Click the USB/UART icon to connect
 • Keep the GPS powered at boot: sudo aiov2_ctl --boot-rail GPS on

General
-------
 • A reboot after install is recommended
"""



# ==============================
# Help text
# ==============================
HELP_TEXT = (
    APP_HEADER
    + f"""
USAGE:
  aiov2_ctl
  aiov2_ctl --status
  aiov2_ctl --power
  aiov2_ctl --watch
  aiov2_ctl --home [--json]                        (Home tiles as text; the one for a dead screen over SSH)
  aiov2_ctl --battery [--json]                     (battery percent, watts, direction, time left, per-rail draw)
  aiov2_ctl --crash [list|show N|latest|clear --yes] [--json]
  aiov2_ctl --report [--save FILE] [--issue-url]   (the same redacted report the app's Debug page prepares)
  aiov2_ctl --app [status|restart|log [-n 200]]
  aiov2_ctl --kit-test [quick|gps|sdr|lora|usb|together|flipper|iphone|android|devices|all] [--yes] [--speak|--quiet]   (the Debug page's kit test, in the open Ops app)
  aiov2_ctl --what-works                           (each feature, and whether its part and programs are here)
  aiov2_ctl --power-report [--json]
  aiov2_ctl --power-profile [status|performance|balanced|battery]   (changing needs sudo; lasts until reboot)
  aiov2_ctl --power-auto status|on|off|apply|set battery=<profile> charging=<profile>
  aiov2_ctl --light-sleep [status|on|off]   (on and off need sudo)
  aiov2_ctl --benchmark [cpu|memory|disk|all|history] [--json] [--dir FOLDER]
  aiov2_ctl --gui
  aiov2_ctl --mode [list|aircraft|mesh-only|walk-survey|low-power|off] [--apply]
  aiov2_ctl --measure <FEATURE> [--seconds N] [--interval S] [--settle S]
  aiov2_ctl <FEATURE> on|off
  aiov2_ctl --install
  aiov2_ctl --update
  aiov2_ctl --channel [stable|beta]
  aiov2_ctl --check-update
  aiov2_ctl --version                              (version, controller fingerprint and release)
  aiov2_ctl --firmware-gpio [show|apply|remove]     (optional early boot rail settings)
  aiov2_ctl --help
  aiov2_ctl --autostart
  aiov2_ctl --no-autostart
    aiov2_ctl --mesh-on-boot [on|off|status]
    aiov2_ctl --gps-systems [status|glonass|beidou|default]
    aiov2_ctl --lora-owner [status|meshtastic|meshcore|reticulum|none]
    aiov2_ctl --sdr-owner [status|app|adsb|ais|sdrpp] [--yes]
    aiov2_ctl --sdrpp-sound [--yes]
    aiov2_ctl --boot-rail <FEATURE> on|off|status
    aiov2_ctl --boot-rails-status
    sudo aiov2_ctl --sync-firmware-gpio [--remove]
    aiov2_ctl --fan [status|normal|cool] [--yes]
    aiov2_ctl --battery-size [status|<mAh of one cell> x<how many>|normal] [--yes]
    aiov2_ctl --battery-calibrate [status|start|load|stop] [--yes]
    aiov2_ctl --ethernet-port [status|on|off] [--yes]
    aiov2_ctl --net status|neighbors|listen|sweep|ports   (wired network, passive first)
    aiov2_ctl --modem [status|setup APN|up|down|forget] [--json]   (4G modem, kept behind Wi-Fi)
    aiov2_ctl --assess posture|devices|link|explain                (defensive self-assessment of your own network, read-only)
    aiov2_ctl --wifi-listen [--channel 6]                (passive Wi-Fi signal listening for Sense, needs root)
    aiov2_ctl --wifi-survey [--band all] [--pcap]        (passive survey: access points, stations, probes, deauth floods; needs root)
    aiov2_ctl --bt-scan [--seconds 30]                   (passive Bluetooth scan: devices advertising nearby; needs root)
  sudo aiov2_ctl --boot-device <status|sd|nvme|toggle>
  sudo aiov2_ctl --add-apps
  sudo aiov2_ctl --remove-apps
  sudo aiov2_ctl --fix-sdr
  sudo aiov2_ctl --sdr-biastee on|off|status
  sudo aiov2_ctl --wifi-monitor on|off|status
  sudo aiov2_ctl --radio-silence on|off|status [--json]   (Wi-Fi, Bluetooth and LoRa off; off puts back what was on)
  sudo aiov2_ctl --sync-rtc
  aiov2_ctl --fixes [--json]                             (common uConsole fixes: applied, consent-only or documented)
  sudo aiov2_ctl --fixes apply [--only NAME...] [--yes]  (apply the safe fixes; asks first, refuses apt on battery)

RADIO CLI (headless, receive first; the only transmit is the gated --transmit path):
  aiov2_ctl --decode <kind> [--seconds N] [--mhz MHz] [--json]   (receive and classify one radio mode, then print the readings)
  --decode     Receive and classify one mode and print its readings; receive only, never transmits  [--seconds N] [--mhz MHz] [--json]
               kinds: sensors ais aprs adsb rds vor fox-hunt navtex hfdl dab tetra same epirb morse p25 dmr subghz-survey
               takes the shared SDR dongle lock and fails closed if it is busy; --seconds defaults to 20
               subghz-survey --presses N [--report FILE.csv|FILE.json]: judge one remote fixed or rolling over N presses
  --record [--iq|--audio] --mhz F [--seconds N] [--json]  record I/Q (default) or demodulated audio at F MHz to the recordings store
  --calibrate [--mhz F] [--json]  measure oscillator ppm from an FM pilot and print the old and new value
  --receivers [--use NAME|auto] [--converter NAME off|ham-it-up|nano|MHZ] [--json]  list and choose the RTL-SDR receivers
  --fm --mhz F [--seconds N] [--json]  listen to FM broadcast at F MHz and report the RDS station and signal
  aiov2_ctl --satpasses [--hours N] [--json]                              (upcoming satellite passes with downlink frequency; needs a GPS fix)
  aiov2_ctl --tiles download --bbox MINLON,MINLAT,MAXLON,MAXLAT [--zoom A-B]   (cache OSM map tiles offline for the Map tab; honours the no-bulk policy)
  aiov2_ctl --tiles status [--json]                                        (map tile cache coverage and size)
  aiov2_ctl --gps-time [--apply] [--json]                                  (chrony time source, stratum and offset; --apply writes the GPS fragment, needs sudo)
  --webaccess start|stop|status [--window SECS] [--json]  open the read-only phone status page (off until started; serves until Ctrl-C)
  --mqtt start|stop|status [--json]  run the Home Assistant MQTT bridge in the foreground, stop it or check its status
  --mqtt set --host H --port P --topic T [--username U] [--password PW] [--allow LIST] [--deny LIST]  save the broker settings
  --meshcore engine <name>|status [--json]  put meshtastic|meshcore|off on the LoRa radio, or report which engine holds it
  --phone-charge status|on|off|auto [--below N] [--json]  stop the kit charging a tethered iPhone (auto: off on battery below N%, default 30; on/off/auto need root)
  --csi check|status|run [--minutes N] [--json]        (Wi-Fi CSI sensing; listen only, run needs the sudoers rule)
  --wardrive [--ble|--wifi] [--seconds N] [--json]     (passive wardriving log, WiGLE CSV; one radio at a time)
  --traffic --iface IF --subnet CIDR [--authorise CIDR] [--seconds N] [--json]  (own-network traffic picture; listen only)
  --ble-adv [--seconds N] [--json]                     (decode nearby BLE advertisements; passive)
  --remote-id [--ble|--wifi] [--seconds N] [--json]    (decode drone Remote ID broadcasts; passive, BLE unless --wifi)
  --flock [--ble|--wifi] [--seconds N] [--json]        (watch for Flock camera signatures; passive)
  --lorawan [--region eu868] [--channel first|all|MHZ] [--sf all|7-12] [--down] [--seconds N] [--yes] [--json]
      LoRaWAN frame headers heard on the LoRa radio; receive only, one channel and spreading factor at a time
  --transmit <fm|fsk|afsk|rds|signalling|remote> --mhz F [mode args] [--callsign CS] [--gain dB] [--json]
      dry run by default (previews, opens no radio); add --yes to transmit, --dry-run always wins
      fm:  --mhz F --target NAME [--tone HZ] [--seconds S] [--dev HZ]   (a test tone, FM)
      fsk: --mhz F --target NAME --bits 0101 [--baud B] [--dev HZ]
      afsk: --mhz F --target NAME --bits 0101 [--baud B] [--dev HZ]    (Bell 202, FM)
      rds: --mhz F --pi CODE --ps NAME [--rt TEXT] [--pty N] [--tone HZ] [--seconds S]
      signalling: --mhz F (one of) --selcall STD --digits D | --dtmf KEYS | --pocsag RIC [--text T|--digits D] [--baud B] [--func 0-3] | --mdc UNIT [--op B] [--arg B]
      remote: (one of) --secplus FIXED --counter N | --keeloq --serial S --button B --hop H | --brand NAME --button WHICH [--pin P] [--mhz F]

FEATURES:
  {', '.join(GPIO_MAP.keys())}

COMMANDS:
  --status     One-shot system + battery snapshot
  --power      Live power monitor (Ctrl+C to exit)
  --watch      Compact live GPIO + power line
  --home       Home tiles as text over SSH: rails, battery, CPU/temp, Wi-Fi, GPS, services  [--json]
  --battery    Battery percent, volts, amps, watts, direction, time left and per-rail draw  [--json]
  --crash      Saved crash reports, redacted: list | show N | latest | clear --yes  [--json]
  --report     The redacted report the Debug page prepares  [--save FILE] [--issue-url]
  --dictate    Press to talk: run it once to listen and again to stop, and the words are typed where the cursor is.
               Bind it to a key on your desktop. `--dictate setup` sets up offline speech
  --kit-test   Run the kit test in the open Ops app and print the results. --yes agrees to switching rails
  --what-works Each feature: ready, only bench tested, to set up, or missing a part. Switches nothing
  --app        Is the app running and where; restart it; tail its log: status | restart | log [-n 200]
  --power-report   Read only report of CPU, temperature, throttling, battery, radios and services, with suggestions
  --power-profile  Performance, balanced or battery mode for the CPU and Wi-Fi (not kept across a reboot)
  --power-auto     Pick the profile by itself on battery and on charge, while the tray or app runs
  --light-sleep    Screen off and lowest speed until the power key is pressed. off puts everything back
  --benchmark      Short CPU, memory and disk benchmark, kept in a history to compare runs
  --mode       Set the Ops layout. Add --apply to review and confirm the bundled setup.
  --gui        System tray controller
  --battery-guard status|on|off|shed|calibrate|check  Battery level, warnings, safe shutdown, calibration
  --brownout-check [--json]  What would help the unit survive a flat battery (read only)
  --usb-rail-check [--json]  Whether this unit hits the internal USB-rail brown-out (read only)
  --rail-check               For each rail that is on, check its device has actually turned up (read only)
  --usb-rail-clear           Forget the USB-rail brown-out marker (after swapping to fixed hardware)
  --usb-rail-mark            Mark this unit affected, if you know its earlier hardware browns out
  --measure    Measure power delta of a feature
  --install    Install or bring up to date. A new computer gets the usual set, and one already set up keeps its features
               [--pick] [--all | --only LIST | --without LIST] [--dry-run] [--yes]
  --installer  The same installer as a window: tick features, see the plan, install or repair
  --extras     Extras from other people, such as Kismet: list them, or NAME... to see the exact commands
               [NAME... [--yes]] [--window]   --yes installs them (sudo)
  --apply      Make the installed features exactly a list: the rest are removed, these installed
               --keep LIST [--dry-run] [--yes]
  --features   What can be installed, what is on by default and what is installed now
               (--features --json gives the same as data, for a program to read)
               packages [FEATURE] [--json]  each feature's packages, installed and available versions
               update FEATURE [--yes]       upgrade or install just that feature's packages (sudo)
               refresh [--yes]              fetch fresh package lists: contacts the package servers (sudo)
  --system-updates  What system updates are waiting, read from the package lists here  [--json]
               apply [--full] [--on-battery] [--yes]  install them (sudo); refuses on battery
  --repair     Go over what is installed and put back what is missing  [--dry-run] [--yes]
  --uninstall  Remove what this tool installed; packages, rails and your data are left
               [--only LIST] [--packages] [--dry-run] [--yes]
  --update     Pull latest version from git and reinstall
  --check-update     Check for updates and prompt to install
  --channel          Show the update channel, or switch it: --channel stable|beta [--yes]
  --autostart        Enable GUI autostart on login
  --no-autostart     Disable GUI autostart
        --mesh-on-boot     Enable meshtasticd autostart (or status)
        --gps-systems      Which satellites the GPS uses with GPS itself, kept after power off
        --lora-owner       Show or set which mesh program owns the LoRa radio
        --sdr-owner        Show who has the SDR dongle, or hand it over. Says what would stop; --yes does it
        --sdrpp-sound      Give SDR++ the sound output it lacks on Debian 13. Shows the change; --yes makes it
        --mesh-off-boot    Disable meshtasticd autostart (default)
      --boot-rail      Set per-rail GPIO state to apply on boot
      --boot-rails-status   Show configured per-rail boot states
      --fan        The CM5's own fan curve. Shows the change; add sudo and --yes to make it
      --battery-size       Tell the gauge how big your cells are. Shows the change; add sudo and --yes to make it
      --battery-calibrate  Calibrate the battery gauge under load, one step at a time
      --ethernet-port  Switch the CM5's Ethernet back on where an image has it off. Shows the change first
      --sync-firmware-gpio  Copy saved boot rails to config.txt (or --remove)
  --boot-device   Set EEPROM boot order (SD/eMMC vs NVMe first)
  --add-apps   Install HackerGadgets AIO apps
  --fix-sdr    Free the RTL-SDR from the kernel DVB driver
  --sdr-biastee  Power the SDR antenna input (bias tee) while readsb runs
  --wifi-monitor Keep NetworkManager off the USB WiFi for monitor mode
  --update-status [--json]  Where an update stands and the one command that moves it on (read only)
  --finish-update [--yes]   Finish an update that is part done; --yes never asks, for a script or an agent
  --sync-rtc   Write current system time to hardware RTC
  --rtc        Show what the hardware clock holds against system time (read only)
  --rtc-from-gps [--yes]  Write GPS time to the hardware clock, once, with a GPS fix (asks first)
  --remove-apps   Remove HackerGadgets AIO apps
  --companions    Detect optional USB companion devices (detection only)
  --doctor        Read only health check for the uConsole (RTC, kernel, EEPROM, battery, storage)
  --flipper       Flipper Zero over USB: its state, files and apps (see: aiov2_ctl --flipper)
  --marauder      Passive ESP32 Marauder scanning and logging (see: aiov2_ctl --marauder)
  --wifi          Wi-Fi radios and a passive scan: radios, scan [--iface wlan0|wlan1] [--json] [--save]
  --modem         4G through a USB modem: status, setup APN [--auto] [--yes], up, down, forget. Off until set up,
                  and Wi-Fi stays first. power-on explains why the ClockworkPi 4G card is refused
  --assess        Defensive Wi-Fi self-assessment of your own network, read-only: posture (encryption, WPS,
                  evil-twin, channels), devices (inventory and exposed services, --yes for the confirmed
                  sweep/ports), link --bssid B (signal, roaming, drop-outs). Never transmits.
  --setup-sudoers Let the tray change rails/services without a password (--remove to undo)
  --update --yes  Apply updates without the confirmation prompt
  --update --expected-target SHA  Stop if the reviewed release has changed

NOTES:
  • Battery power is the truth source
  • <0.05 W deltas are below noise floor
  • --status is a one-shot snapshot
  • GUI left-click opens status window
  • GUI right-click opens menu
"""
    + POST_INSTALL_TIPS
)


class LegacyArgumentParser(argparse.ArgumentParser):
    """Keep the controller's historical usage messages and exit status."""

    def error(self, message: str) -> NoReturn:
        print(self.usage or self.format_usage().strip())
        self.exit(1, f"{message}\n")


def command_parser(flag: str, usage: str | None = None) -> LegacyArgumentParser:
    return LegacyArgumentParser(prog=f"aiov2_ctl {flag}", usage=usage,
                                allow_abbrev=False, add_help=False)


def measurement_time(value: str, *, allow_zero: bool = False) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0 or (seconds == 0 and not allow_zero):
        limit = "non-negative" if allow_zero else "positive"
        raise argparse.ArgumentTypeError(f"expected a finite, {limit} time in seconds")
    return seconds


def add_system_folders() -> None:
    """Let this program and what it starts find rfkill, iw and the like. A normal Debian user's PATH leaves out
    the sbin folders. They go last, so nothing already on the PATH changes."""
    places = [p for p in os.environ.get("PATH", os.defpath).split(os.pathsep) if p]
    places += [p for p in ("/usr/local/sbin", "/usr/sbin", "/sbin") if p not in places]
    os.environ["PATH"] = os.pathsep.join(places)


def main(argv: Sequence[str] | None = None) -> None:
    add_system_folders()
    args = list(sys.argv[1:] if argv is None else argv)
    # Each delegated command owns its argument grammar. Keep its exact argv,
    # including option order, so existing scripts and sudo rules still work.
    delegated = {
        "--install": install_command, "--features": features_command,
        "--system-updates": system_updates_command, "--wiki-pictures": wiki_pictures_command,
        "--apply": apply_command, "--uninstall": uninstall_command,
        "--restore-previous": restore_command, "--channel": channel_command,
        "--battery-guard": battery_guard_command, "--brownout-check": brownout_command,
        "--crash": crash_command, "--report": report_command, "--home": home_command,
        "--kit-test": kit_test_command, "--what-works": what_works_command, "--dictate": dictate_command, "--fan": fan_command,
        "--battery-size": battery_size_command, "--battery-calibrate": battery_calibrate_command,
        "--ethernet-port": ethernet_port_command, "--sdrpp-sound": sdrpp_sound_command,
        "--battery": battery_cli_command, "--app": app_command,
        "--power-report": power_report_command, "--power-profile": power_profile_command,
        "--power-auto": power_auto_command, "--benchmark": benchmark_command,
        "--light-sleep": light_sleep_command,
        "--wifi": wifi_command, "--net": net_command, "--modem": modem_command, "--assess": assess_command,
        "--wifi-survey": survey_command, "--wifi-listen": monitor_command,
        "--wifi-active": wifi_active_command, "--bt-scan": bt_command,
        "--marauder": marauder_tools_command, "--flipper": flipper_tools_command,
        "--radio-silence": radio_silence_command, "--usb-rail-check": usb_rail_check_command,
        "--fixes": fixes_command, "--extras": extras_command,
        "--update-status": update_status_command, "--finish-update": finish_update_command,
        "--carry-on": carry_on_command,
        "--sync-firmware-gpio": sync_firmware_gpio_command, "--firmware-gpio": firmware_gpio_command,
    }
    no_args = {
        "--installer": run_installer,
        "--check-update": check_update_interactive, "--autostart": enable_autostart,
        "--no-autostart": disable_autostart, "--apply-boot-rails": apply_rails_on_boot,
        "--add-apps": add_apps, "--doctor": doctor_command,
        "--rail-check": rail_check_command, "--rtc": rtc_status_command,
        "--usb-rail-clear": usb_rail_clear_command, "--usb-rail-mark": usb_rail_mark_command,
        "--remove-apps": remove_apps, "--fix-sdr": fix_sdr, "--sync-rtc": sync_rtc,
        "--adsb-feed": adsb_feed_command,
    }
    agent_commands = {
        "--decode": "cli_decode", "--transmit": "cli_tx",
        "--record": "cli_sdr", "--calibrate": "cli_sdr", "--fm": "cli_sdr",
        "--receivers": "cli_receivers",
        "--satpasses": "cli_geo", "--tiles": "cli_geo", "--gps-time": "cli_geo",
        "--webaccess": "cli_link", "--mqtt": "cli_link", "--meshcore": "cli_link",
        "--phone-charge": "cli_link",
        "--csi": "cli_sense", "--wardrive": "cli_sense", "--traffic": "cli_sense",
        "--ble-adv": "cli_sense", "--remote-id": "cli_sense", "--flock": "cli_sense",
        "--lorawan": "cli_lorawan",
    }

    # Parse the controller-owned arguments before doing any hardware work.
    state_commands = {
        "--mesh-on-boot": ("on", "off", "status"),
        "--gps-systems": ("status", "glonass", "beidou", "default"),
        "--lora-owner": ("status", "meshtastic", "meshcore", "reticulum", "none"),
        "--sdr-owner": ("status", "app", "adsb", "ais", "sdrpp"),
        "--wifi-monitor": ("on", "off", "status"),
        "--sdr-biastee": ("on", "off", "status"),
        "--sdr-recovery": ("prestart", "poststop", "check"),
        "--boot-device": ("status", "sd", "sdcard", "scard", "nvme", "toggle"),
    }
    commands = (
        "--mode", "--version", "--help", "-h", "--repair", "--update-install",
        "--power", "--watch", "--gui", "--mesh-off-boot", "--boot-rails-status",
        "--boot-rail", "--measure", "--status", "--update", "--companions", "--setup-sudoers",
        "--rtc-from-gps",
        *state_commands, *delegated, *no_args, *agent_commands,
    )
    # Treat the selector as a literal positional choice. This prevents option
    # abbreviation and leaves the delegated command's own "--" intact.
    root = command_parser("", "Usage: aiov2_ctl [command | FEATURE on|off]")
    root.add_argument("command", nargs="?", choices=(*commands, *GPIO_MAP),
                      type=lambda token: token if token.startswith("-") else token.upper())
    root.add_argument("arguments", nargs=argparse.REMAINDER)
    selection = root.parse_args(["--", *args])
    arg, rest = selection.command, selection.arguments

    if arg == "--mode":
        if os.geteuid() == 0:
            sys.exit("Choose your Ops layout as your desktop user.")
        modes = _ops_gui_module("kit_modes")
        if modes is None:
            sys.exit("Kit modes need the Ops app installed alongside the controller.")
        sys.exit(modes.main(rest))
    if arg == "--version":
        command_parser(arg).parse_args(rest)
        stamp = file_stamp(CONTROLLER_PATH)
        if stamp is None:
            print("Could not read the aiov2_ctl controller fingerprint.", file=sys.stderr)
            sys.exit(1)
        print(f"aiov2_ctl {__version__} (controller SHA-256 {stamp})")
        release = running_release()
        if release:
            print(f"Release: {release}")
        return

    if BOARD_PROFILE is None and (arg is None or arg in (
            "--app", "--gui", "--add-apps", "--sdr-recovery", "--wifi-active",
            "--apply-boot-rails", "--boot-rail", "--boot-rails-status", "--measure")):
        print(f"Cannot verify the board profile in {CONFIG_PATH}.", file=sys.stderr)
        sys.exit(1)

    parser = command_parser(arg or "")
    if arg in state_commands:
        choices = state_commands[arg]
        optional = arg in ("--mesh-on-boot", "--boot-device", "--lora-owner", "--gps-systems", "--sdr-owner")
        display = "|".join(choices)
        if optional:
            display = f"[{display}]"
        parser.usage = f"Usage: aiov2_ctl {arg} {display}"
        options = {"nargs": "?", "default": choices[0]} if optional else {}
        parser.add_argument("state", choices=choices,
                            type=str if arg == "--sdr-recovery" else str.lower, **options)
        if arg == "--sdr-owner":
            parser.usage += " [--yes]"
            parser.add_argument("--yes", action="store_true")
            parser.add_argument("--json", action="store_true")
            parser.add_argument("--expected", metavar="NAMES")
    elif arg == "--boot-rail":
        parser.usage = "Usage: aiov2_ctl --boot-rail <FEATURE> on|off|status"
        parser.add_argument("feature", type=str.upper, choices=GPIO_MAP)
        parser.add_argument("state", type=str.lower, choices=("on", "off", "status"))
    elif arg == "--measure":
        parser.add_argument("feature", type=str.upper, choices=GPIO_MAP)
        for option in ("seconds", "interval"):
            parser.add_argument(f"--{option}", type=measurement_time, default=argparse.SUPPRESS)
        parser.add_argument("--settle", type=lambda value: measurement_time(value, allow_zero=True),
                            default=argparse.SUPPRESS)
    elif arg == "--status":
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--max-age", type=float, default=0.0)
    elif arg == "--update":
        parser.add_argument("--yes", action="store_true")
        parser.add_argument("--expected-target", action="append", metavar="SHA")
    elif arg == "--companions":
        parser.add_argument("--json", action="store_true")
    elif arg == "--setup-sudoers":
        parser.add_argument("--remove", action="store_true")
    elif arg == "--rtc-from-gps":
        parser.add_argument("--yes", action="store_true")
    elif arg and not arg.startswith("-"):
        parser = command_parser("")
        parser.add_argument("feature", type=str.upper, choices=GPIO_MAP)
        parser.add_argument("state", type=str.lower, choices=("on", "off"))
        rest = args

    if arg not in (*delegated, *agent_commands, "--repair", "--update-install", "--gui"):
        parsed = parser.parse_args(rest)
        if arg == "--update" and parsed.expected_target is not None:
            if len(parsed.expected_target) != 1 or not _COMMIT_RE.fullmatch(parsed.expected_target[0]):
                parser.error("Supply one full commit ID for --expected-target")

    apply_configured_resistance()
    carried = carry_on_from(arg, args[1:])
    notice = "" if carried else unfinished_notice_for(arg, args[1:], sys.stdout.isatty(), pending_update)
    if notice:
        print(notice + "\n", file=sys.stderr)

    if arg is None:
        for f, p in GPIO_MAP.items():
            print(f"{f}: {GpioController.rail_state(p).upper()}")
    elif arg in ("--help", "-h"):
        print(HELP_TEXT)
    elif arg in delegated:
        sys.exit(delegated[arg](rest))
    elif arg in no_args:
        sys.exit(no_args[arg]())
    elif arg in agent_commands:
        sys.exit(_ops_agent_cli(agent_commands[arg], rest if arg in ("--decode", "--transmit") else args))
    elif arg == "--repair":
        sys.exit(install_command(["--repair", *rest]))
    elif arg == "--update":
        if parsed.expected_target is not None:
            sys.exit(update_self(confirmed=parsed.yes, expected_target=parsed.expected_target[0]))
        sys.exit(update_self(confirmed=parsed.yes))
    elif arg == "--update-install":
        sys.exit(update_install_command(args=rest))
    elif arg == "--status":
        if parsed.json:
            print(json.dumps(shared_status(max(0.0, parsed.max_age)), indent=2))
        else:
            show_status()
    elif arg == "--power":
        show_power_live()
    elif arg == "--watch":
        show_watch()
    elif arg == "--gui":
        if carried == "opened" and other_trays():
            return                      # the old tray is still up: the window puts the new one in its place at the end
        run_gui()
    elif arg == "--mesh-on-boot":
        if parsed.state == "status":
            print_mesh_on_boot_status()
        else:
            sys.exit(0 if apply_mesh_on_boot(parsed.state == "on") else 1)
    elif arg == "--gps-systems":
        sys.exit(gps_systems_command(parsed.state))
    elif arg == "--lora-owner":
        sys.exit(lora_owner_command(parsed.state))
    elif arg == "--sdr-owner":
        sys.exit(sdr_owner_command(parsed.state, parsed.yes, parsed.json, parsed.expected))
    elif arg == "--mesh-off-boot":
        sys.exit(0 if apply_mesh_on_boot(False) else 1)
    elif arg == "--boot-rail":
        feature, state = parsed.feature, parsed.state
        if state == "status":
            if not print_rails_on_boot_status(feature):
                sys.exit(1)
        else:
            if os.geteuid() != 0:
                rerun_with_sudo(["--boot-rail", feature, state])
            if not set_feature_on_boot(feature, state == "on"):
                print(f"Could not save the {feature} boot state.", file=sys.stderr)
                sys.exit(1)
            print(f"{feature} boot state set to {'ON' if state == 'on' else 'OFF'}")
    elif arg == "--boot-rails-status":
        if not print_rails_on_boot_status():
            sys.exit(1)
    elif arg == "--sdr-recovery":
        sys.exit(sdr_recovery(parsed.state))
    elif arg == "--wifi-monitor":
        sys.exit(wifi_monitor(parsed.state))
    elif arg == "--sdr-biastee":
        sys.exit(sdr_biastee(parsed.state))
    elif arg == "--companions":
        sys.exit(show_companions(as_json=parsed.json))
    elif arg == "--setup-sudoers":
        sys.exit(setup_sudoers(remove=parsed.remove))
    elif arg == "--rtc-from-gps":
        sys.exit(rtc_from_gps_command(yes=parsed.yes))
    elif arg == "--boot-device":
        sys.exit(boot_device_command(parsed.state))
    elif arg == "--measure":
        sys.exit(measure_feature(**vars(parsed)))
    else:
        if parsed.feature == "USB" and parsed.state == "on":
            result = usb_rail_on_guarded()
        else:
            result = GpioController.set_feature(parsed.feature, parsed.state == "on")
        if result:
            sys.exit(result)
        if parsed.state == "on":
            # The pin being on is not the device being there: look for it, and say so if it is missing.
            gps = parsed.feature == "GPS"
            if gps:
                gps_help_gpsd()
            rail_on_followup(parsed.feature)
            if gps:
                gps_systems_after_power_on()
        if parsed.feature == "USB":
            sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except subprocess.TimeoutExpired as exc:
        print(f"Command timed out after {exc.timeout}s: {exc.cmd[0]}", file=sys.stderr)
        sys.exit(1)
