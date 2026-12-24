# Power Tools

Tools for setting the uConsole up well for your hardware and for debugging it: a report of how the device is
configured right now, three power profiles, a rule that picks a profile by itself on battery and on charge, and
a short benchmark. Each one is a command, and the ops app's **Power** tab runs the same commands.

Nothing here contacts the network, and only [radio silence](#radio-silence) switches an AIO rail. Only the fan curve and battery size write to `config.txt`, and both show
the change first. Stopping a service is only ever shown as a command for you to run.

A reading that cannot be taken on your unit (a CM4, another board, a missing tool) is shown as
"not available on this unit". Nothing is guessed.

## Power report

```bash
aiov2_ctl --power-report
aiov2_ctl --power-report --json
```

Read only, no sudo needed. It shows:

- **CPU**: the governor, the governors this unit has, the frequency now, the range it may use and the hardware range, and which profile that matches.
- **Temperature** of the processor.
- **RP1 chip temperature** on a CM5. This chip handles USB, Ethernet and the GPIO pins, and it can run hotter than the processor. Pointed out by Wander_Menezes and Lanthar on the ClockworkPi forum. A CM4 has no RP1, so the line is left out. Home shows it too, beside the bar under TEMP.
- **Firmware throttle flags** from `vcgencmd get_throttled`, bit by bit: under-voltage, frequency capped, throttled and the soft temperature limit, each "right now" and "has happened since boot".
- **Battery and charger**: percent, volts, amps, watts, charging or not, health, the charge current limit, the capacity against its design capacity as a wear percentage, whether a charger is connected and its input current limit.
- **Display brightness**, **Wi-Fi power save** and **Bluetooth**.
- **The four AIO rails**, read the same way `--status` reads them.
- **Memory and swap**, swappiness and USB autosuspend.
- **Optional services** found running (Docker, CUPS, Snap, lighttpd, tar1090, ModemManager, rpcbind, NFS, Avahi): what each one is for and the exact command that would stop and disable it. The command is shown, never run.

It ends with **findings**: plain suggestions about what is costing battery or performance right now, such as
"docker is running and nothing in AIO v2 needs it" or "the screen is at full brightness on battery". They are
suggestions only; the report changes nothing.

Paste the text version into a bug report: it says most of what someone helping you needs to know.

## Power profiles

```bash
aiov2_ctl --power-profile status
sudo aiov2_ctl --power-profile performance
sudo aiov2_ctl --power-profile balanced
sudo aiov2_ctl --power-profile battery
```

| Profile | CPU governor | Frequency range | Wi-Fi power save |
| --- | --- | --- | --- |
| performance | performance (holds the top speed) | full | off |
| balanced | ondemand (schedutil if the unit has no ondemand) | full | off |
| battery | powersave (holds the lowest speed) | full | on |

A profile changes only those things, and every profile sets all of them, so leaving the battery profile turns
Wi-Fi power save off again. On a unit where Wi-Fi power save cannot be read or set (no Wi-Fi, or no `iw`), it is
left alone, the output says so, and the profile is judged on the CPU alone. It does not touch the rails, the screen brightness or any service.

**A profile lasts until the next reboot.** Nothing is written to the boot configuration and nothing is enabled
at boot, so after a restart the unit is back to its usual governor (on Raspberry Pi OS and Debian that is
usually ondemand, which is the balanced profile).

`status` names a profile only when the governor, the frequency range and Wi-Fi power save all match it;
otherwise it says "custom" and what differs. If your unit does
not have the governor a profile needs, it says so and changes nothing. Changing a profile needs sudo; the
command says so if you run it without. It lists exactly what it changed and returns non-zero if it could not
apply everything.

## Automatic profile on battery and on charge

```bash
aiov2_ctl --power-auto status
aiov2_ctl --power-auto on
aiov2_ctl --power-auto off
aiov2_ctl --power-auto set battery=battery charging=balanced
aiov2_ctl --power-auto apply
```

The rule says which profile to use **on battery** and which **on charge**, any of the three for each. Someone
may want performance on battery to get a job done; someone else may want battery saving while plugged in. It is
**off** by default, with battery on battery and balanced on charge as the suggested choices. It is kept in your
user config (`~/.config/aiov2_ctl/config.json`, under `power_auto`).

The power source is read from the chargers (`axp20x-usb` and `axp22x-ac` online) and, failing those, from the
battery status. On a unit that has neither, the source is "not available" and the rule changes nothing.

**The rule is applied while the tray (`aiov2_ctl --gui`) or the ops app is running, not by a system service.**
Both watch the power source and apply the rule when it changes and once when they start. The source has to
hold for a few seconds first, so a wobbly cable does not flip the governor back and forth. Nothing new is
installed or started at boot.

Picking a profile by hand while the rule is on holds until the power source next changes: unplug or plug in and
the rule takes over again. `--power-auto status` shows the rule, the two choices, the source now, the profile
now and whether it was last set by hand or by the rule. `apply` runs the rule once and says what it did, or why
it did nothing (the rule is off, a choice made by hand is holding, or it already matches).

## Light sleep

```bash
aiov2_ctl --light-sleep status
sudo aiov2_ctl --light-sleep on
sudo aiov2_ctl --light-sleep off
```

The uConsole's kernel has no real suspend, so this does as little as possible instead. `on` turns the backlight
off and holds the processor at its lowest speed. **A short press of the power key** wakes it and puts everything
back. That press is kept from the desktop, so it does not open the shutdown menu. A long press still switches the
uConsole off.

- Radios, rails and running programs are never touched.
- The stock uConsole keyboard is also allowed to save power, but only if the power key is there to wake up with.
  Any other keyboard is left alone.
- If the power key cannot be found, any key on a keyboard wakes the screen. If there is no key at all, it refuses.
- Only the backlight goes off, never the panel itself, so the picture cannot come back rotated.
- The settings are saved first. If the sleep is cut short they are put back by a second process, and `off` puts
  them back at any time. It is safe to run twice. A restart also clears everything.

In the app it is under **Settings > Power > Light sleep**, off by default. It never starts by itself. The app cannot
type your password, so if your account needs one for sudo, use the command in a terminal. It is bench tested, and I have not measured
what it saves yet.

The idea comes from uConsole-sleep by paragonnov, with testing notes from teo, korenl137 and opt385. mikevitelli
found that suspend is compiled out of the kernel.

## Radio silence

```bash
aiov2_ctl --radio-silence status
sudo aiov2_ctl --radio-silence on
sudo aiov2_ctl --radio-silence off
```

`on` switches Wi-Fi, Bluetooth, the LoRa rail and the mesh service off in one go. `off` puts back only what was on
before. Over SSH on Wi-Fi, `on` cuts you off. In the app it is the **RADIO SILENCE** card on the Power tab.

## Benchmark

```bash
aiov2_ctl --benchmark            # all three
aiov2_ctl --benchmark cpu
aiov2_ctl --benchmark memory
aiov2_ctl --benchmark disk [--dir FOLDER]
aiov2_ctl --benchmark history [--json]
```

It only runs when you ask, and takes about twenty seconds for all three. Close other programs first.

- **CPU**: a fixed pure Python workload, timed on one core and then on all cores at once. The score is in
  million loop steps a second (higher is faster), and the raw seconds are shown too. If `openssl` is installed it
  also runs `openssl speed -seconds 3 sha256` and reports MB/s.
- **Memory**: copies a 64 MB block 64 times and reports GB/s.
- **Disk**: writes a 128 MB file and flushes it to the card (the flush is part of the timed write), reads it
  back, then deletes it, even if something goes wrong. It uses your cache folder unless you pass `--dir`. It
  skips itself with a message if there is less than 1 GB free, or if the folder is in memory (tmpfs, as `/tmp`
  often is), because that would not be a disk speed. Before reading it asks the kernel to drop the file from
  memory and says whether it could; even so the read can come partly from memory and read high.

Around each test it records the temperature, CPU frequency, governor, throttle flags and, on battery, the
watts drawn, before and after. If the device throttled during a test, the result says so: the number is lower
than the hardware could do.

Each run is kept, with the profile that was active, in `~/.local/state/aiov2_ctl/benchmark.jsonl` (the last 50).
Compare runs with `--benchmark history`: run once on each profile, or before and after a change, and you can see
what it bought you.

## The Power tab

The ops app's **Power** tab sits after Network and is on by default (Settings > General > Tabs > Power tab).

- **Now**: the profile in force and who chose it (for example "Performance, chosen by hand. The rule takes over
  again when you plug in or unplug."), the power source, and three buttons to change the profile by hand. They
  run `sudo -n aiov2_ctl --power-profile ...`, the same way the app runs other privileged commands, so they need
  the password-free rules (`sudo aiov2_ctl --setup-sudoers`). A failure shows the command's own message.
- **Automatically**: the "Switch profile automatically" switch, then **On battery** and **On charge**, each
  with the three profiles to pick from. Each profile's button under Now has one line on what it does. Changes are
  saved at once.
- If the installed `aiov2_ctl` is older than the app (part way through an update, or running the app from a
  checkout), the tab says so at the top and its buttons are greyed out until you update.
- **Findings**: the report's suggestions. **Copy report** puts the full text report on the clipboard for a bug
  report.
- **Radio silence**: the switch described [above](#radio-silence).
- **Readings**: refreshed every five seconds while the tab is showing.
- **Benchmark**: runs in the background, shows progress, then the result beside the previous run.

See also: [CLI Usage](CLI-Usage), [Power & Telemetry](Power-&-Telemetry), [Reporting Problems](Reporting-Problems).

## Fan curve on a CM5

```bash
aiov2_ctl --fan
aiov2_ctl --fan cool
sudo aiov2_ctl --fan cool --yes
```

The CM5 runs its own fan from settings in `config.txt`. The first command says whether the firmware has found a fan and which curve is set. The second shows exactly what would change and changes nothing. The third makes the change, keeps a backup of `config.txt` beside it, and needs a restart afterwards.

| Curve | Steps |
|---|---|
| normal | Raspberry Pi's own defaults: 50, 60, 67.5 and 75 C |
| cool | Starts earlier and reaches full speed sooner: 45, 53, 58 and 63 C |

The cool values are the ones bored99 [shared on the ClockworkPi forum](https://forum.clockworkpi.com/t/fan-control-speed-control-on-hackergadget-board-cm5/21356), running on the HackerGadgets board. I have no fan on mine, so I have not been able to try them myself. If you do, please tell me how it goes on [issue 546](https://github.com/AceMedia/aiov2_ctl/issues/546).

`--fan normal` takes the lines out again. If you have set the fan yourself in `config.txt`, this leaves your lines alone and says so. A CM4 has no fan control, so there is nothing to choose.

The same choice is in the app under **Settings > Power > Fan**. It shows the same change, asks first, and your system may ask for your password. On a CM4 the buttons are hidden and the card says why.

## Battery size and calibration

```bash
aiov2_ctl --battery-size
aiov2_ctl --battery-size 3500 x2
sudo aiov2_ctl --battery-size 3500 x2 --yes
```

The battery gauge assumes two 3350 mAh cells. With bigger or smaller ones its percentage is wrong. Give the capacity of one cell and how many there are. The first command shows what is set. The second shows the exact line for `config.txt` and changes nothing. The third adds it, keeps a backup of `config.txt` beside it, and needs a restart afterwards.

The sums are the ones PeterCxy gives with the overlay: the capacities added together, and that figure times 3.6 V for the energy. Two 3500 mAh cells come to:

```
dtoverlay=clockworkpi-custom-battery,charge_full_design_uah=7000000,energy_full_design_uwh=25200000
```

- One cell can be 1000 to 4000 mAh, and there can be one to four of them. Anything else is refused. They all have to be the same size.
- `--battery-size normal` takes the line out again. A line you added yourself is left alone.
- It needs the `clockworkpi-custom-battery` overlay, which comes with Rex's uConsole kernel. Without it nothing is written, and it says so.
- Charge voltage, charge current and the cut-off voltage are never changed.
- The [battery guard](Power-&-Telemetry#the-battery-level-shown-and-the-battery-guard) still works from the cell voltage, with its own estimate.

### Calibrating the gauge

Set the size and restart first if your cells are not the standard ones.

1. Charge until it is full, and leave the charger in.
2. Run `sudo aiov2_ctl --battery-calibrate start --yes`. It refuses if the battery is not full.
3. Unplug the charger and use the uConsole properly until it switches off. Leaving it idle has failed for people. Play a video, or run `aiov2_ctl --battery-calibrate load --yes`, which keeps half the processor busy and rests if it gets hot. Ctrl+C stops it.
4. Charge it to full again without stopping.

It runs until the battery is flat, so save your work first. With the safe shutdown on, it powers off tidily a little before that. I do not know if the gauge misses that last part. `sudo aiov2_ctl --battery-calibrate stop` turns calibration off at any time, and `aiov2_ctl --battery-calibrate` shows where it is. If the kernel has no calibrate control it says so and does nothing.

In the app both are under **Settings > Power > Battery size**. I have not run a full calibration on mine yet, so please tell me how yours goes on [issue 545](https://github.com/AceMedia/aiov2_ctl/issues/545).

Thanks to PeterCxy for [the overlay](https://forum.clockworkpi.com/t/arch-linux-arm-for-uconsole-w-rpi-cm5/16382/42), Rex for [how to use it](https://forum.clockworkpi.com/t/uconsole-still-often-unpredictably-dying-at-50/19796/4), Wander_Menezes and nickwest for [worked values](https://forum.clockworkpi.com/t/good-runtime-but-inaccurate-charge-level-indicator-despite-calibration/22410/10), Codiator for [calibrating under load](https://forum.clockworkpi.com/t/good-runtime-but-inaccurate-charge-level-indicator-despite-calibration/22410/5) and yatli and joshg for the [calibrate control](https://forum.clockworkpi.com/t/9318).

## Phone controls

The Power tab includes optional iPhone USB charge control and the Bluetooth tether keeper, also available in Settings > Phones. Charge control manages the charging power offered to a USB-connected iPhone. The tether keeper maintains an existing paired Bluetooth tether to an iPhone or an Android phone (a NetworkManager profile named **iPhone Bluetooth** or **Android Bluetooth**) and reports its status and reason for any connection failure.

Each switch only saves a setting; the work is done by `aiov2-phone-charge.service` and `aiov2-phone-link.service`, which the installer leaves disabled. Switching one on while its service is not running asks once whether to enable and start it. Yes runs `systemctl enable --now` through the system's password prompt; No only saves the setting and starts nothing. The switches in Settings > Phones ask the same question. The PHONE card says plainly when a switched-on feature's service is not running or not installed. The app never pairs a phone or switches power on its own.

An Android phone is recognised on USB too. With USB tethering switched on in the phone's hotspot settings it appears as a network link, and the Power tab's PHONE card and the Network tab show which interface it is on and its address. With the phone plugged in but not tethering, the same line says so and where the switch is on the phone. An iPhone sharing Personal Hotspot over the cable is shown the same way. This is read only: the app never sends the phone a command, and Android needs nothing installed for it. Charge control remains iPhone only.

<!-- image: tab-power-phone.png - the phone controls on Power -->
