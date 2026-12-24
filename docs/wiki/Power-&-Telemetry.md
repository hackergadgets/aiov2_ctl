aiov2_ctl relies on **actual hardware measurements** from your uConsole with the HackerGadgets AIO v2 (All-In-One) expansion board.  
The battery readings come from the uConsole's own gauge, so they work without the board too. Only the rails and `--measure` need it.

This expansion board integrates radio peripherals, GPS, a real-time clock, USB hub, and more, all of which can be individually powered on or off using GPIOs controlled by aiov2_ctl, making accurate power measurement useful and necessary.

---

## Battery-First Telemetry

The AIO board and uConsole platform operate from the system battery when not connected to USB power. Because other rails and power sources can be influenced by USB hub logic, regulator quirks, or peripheral draw, **battery current is always treated as the source of truth** for power measurements in aiov2_ctl.

### Why the Battery Rail Matters

- The AIO v2 board isn’t just a breakout; it uses the same battery rail that powers the uConsole and peripherals like SDR and LoRa.
- USB or DC input may be connected or disconnected at runtime; relying on them for net power can be misleading.
- The battery’s current measurement reflects *actual system load*, including all enabled features.

---

## Understanding Measurements

When aiov2_ctl reports power, you’ll see:

### Voltage (V)
The instantaneous battery voltage.

### Current (A)
Signed current from the battery:
- **Positive** → charging
- **Negative** → discharging

### Power (W)
Battery power = voltage × current.

---

## Noise & Accuracy

Power readings below **~0.05 W** are considered noise.  
This is due to small fluctuations in current measurements that may be caused by ADC noise, switching regulators, or sensor quantization. Such small deltas don’t reliably indicate real peripheral power changes.

> In practice, turning a hardware feature on or off often results in changes well above this noise floor.

---

## GPIO-Controlled Power Domains

The AIO v2 board adds fine-grained control over multiple devices:

- **GPS**: GPIO 27
- **LoRa**: GPIO 16
- **SDR (RTL-SDR)**: GPIO 7
- **USB Hub / internal USB power**: GPIO 23. The internal Wi-Fi and Bluetooth card is on this rail.

Every rail is off at boot unless you choose otherwise with `sudo aiov2_ctl --boot-rail <FEATURE> on`.

These controls allow aiov2_ctl to:
- toggle individual devices
- measure their power cost by comparing battery load before and after toggling
- ensure peripherals aren’t drawing power when they aren’t in use

---
## GPIO State Interpretation

GPIO on/off state is interpreted in this order:

1. `hi` => ON (`pinctrl` source)
2. `lo` => OFF (`pinctrl` source)
3. `--` (not driven) => per-pin boot fallback (`boot_default` source)

This keeps runtime state truth-first and only uses boot fallback when the pin is not actively driven.

### Debug source labels

To show source labels in status output:

```bash
AIOV2_CTL_DEBUG=1 aiov2_ctl --status
```

Source labels:

- `(pinctrl)` from explicit `hi/lo`
- `(boot_default)` from `--` fallback
- `(unknown)` unparseable/failed read path

---
## Typical Use Cases

Measuring feature power is helpful to:
- determine idle vs active power draw for SDR, LoRa, GPS, USB peripherals
- optimise battery life for field deployments
- verify that hardware power gating actually cuts load

---

## Measuring a rail

```bash
aiov2_ctl --measure SDR
```

Compares the battery's draw with the rail off and on. Run it on battery. In the Ops app the same measurement is **Measure draw** on a rail's right-click menu in the Home rack (on battery), or `Shift` with the rail's key, and the results are kept on Settings > Power, where **Clear** removes them. See [CLI Usage](CLI-Usage) for the options and how to read the result.

---

## The battery level shown, and the battery guard

### What the level means

The battery gauge on this board can be wrong for hours: it read 98 to 100% while the cell sat at 3.45 V under
a 2.8 A load, just before the unit froze flat and had to be recovered by pulling a cell. So the level shown
everywhere (Home, the status bar, the tray, `aiov2_ctl --status`) is decided by one rule:

- the gauge's percentage, when the cell voltage agrees with it;
- otherwise an estimate from the voltage, shown with a tilde, such as `~36%`. The gauge figure is then said to
  be overridden (`--status`, `--doctor`, `--battery-guard status`).

The estimate allows for load. The cell sags under current, so the resting voltage is estimated as measured
volts plus the draw times the pack's resistance (`CELL_RESISTANCE`, 0.10 ohm). The correction is clamped by
current (`CELL_SAG_MAX_AMPS`, 4 A) rather than by a flat voltage, so a genuinely high-resistance pack is not
clipped while a wild current reading cannot invent a swing. A confident 100% is never shown off charge while
the voltage rules it out.

### Warnings

The guard decides on the worse of the trusted percentage and the OCV (the load-compensated resting voltage,
averaged over 30 s), and on the raw voltage for the final floor. The OCV lines are set to bite at about the
same fullness as the percentage lines, so neither path lags.

| Level | When | What you see |
|---|---|---|
| Low | trusted level 40% or less, or averaged OCV under 3.75 V held 30 s | "Battery low": plug in soon |
| Critical | trusted level 15% or less, or averaged OCV under 3.62 V | "Battery critical": plug in now |
| About to cut out | raw voltage under a load-aware floor (3.40 V up to 1 A, rising to 3.55 V at 2 A), or predicted to sag below 3.55 V at the recent peak draw, or under 3.30 V at once, or the Pi's under-voltage flag, whatever any percentage says | "Battery about to cut out" |

The cut-out is current-aware because the freeze struck at a raw voltage (3.45 V) that looks fine at rest: under
a heavy pull the cell is predicted to collapse, so the guard trips before it does. It also uses the Pi's own
under-voltage flag (`vcgencmd get_throttled`, bit 0), which latches a spike a 5 second poll would miss, and the
lowest plausible voltage sample rather than the highest, so a sag is not hidden. A level clears only once its
figure is back 0.10 V (or 5%) above its threshold, so a wobbling reading does not flap. Nothing warns while the
cell is charging. Every level is a named constant at the top of the battery guard block in `aio_controller/telemetry.py`;
cells, wiring and age differ, so they may need tuning per unit.

The warnings are the app's notifications while it is open and tray messages otherwise. The tray
(`aiov2_ctl --gui`, started at login) checks every few seconds and hands over to the app while the app runs.
There is no system service: with neither running, nothing warns. At critical or cut-out the guard also flushes
the card (`sync`) every half minute. That sync, and the warnings, are **on by default**: they need no sudo and
cannot hurt.

### Optional safe shutdown

**Off by default**, because it touches the rails and can interrupt work, and the thresholds are not yet tuned
per unit. Turn it on in Settings > Power > Battery guard, or with `aiov2_ctl --battery-guard on` (`off` to
undo; kept in `~/.config/aiov2_ctl/config.json` as `battery_safe_shutdown`). Turning it on checks that sudo
will run `systemctl poweroff` without a password and warns at once if the rule is missing. When it is on and
the battery is about to cut out with no charger:

1. if "Free power before shutting down" is also on (`aiov2_ctl --battery-guard shed on`), the SDR rail goes
   off, the screen dims and the processor eases to `powersave`, to buy time. It touches only what the app
   already controls.
2. a notice counts down about 25 seconds (skipped below 3.30 V), with Cancel (Cancel holds it off 10 minutes);
3. the card is synced, then the unit powers off with `systemctl poweroff`, through sudo's exact rule from
   `sudo aiov2_ctl --setup-sudoers` (it adds `/usr/bin/systemctl poweroff`).

It never acts while charging, never in the first 3 minutes after boot, and only the tray or the app applies it.
The first low warning offers "Turn on safe shutdown" while it is off. Note: on this board `poweroff` halts the
system but may not cut the AXP228 rails, so a halted unit can still trickle the cell down slowly; the sync and
the load-shed are the real protection. Holding the power button after it halts can cut the rails, but
[on a CM5 that may not work](Troubleshooting#holding-the-power-button-does-not-turn-a-cm5-off), and then only taking the batteries out does.

```bash
aiov2_ctl --battery-guard status [--json]   # level, gauge, volts, the lowest sample, the predicted dip, settings
aiov2_ctl --battery-guard on|off            # the safe shutdown
aiov2_ctl --battery-guard shed on|off       # also free power first (part of the opt-in)
aiov2_ctl --battery-guard calibrate --yes   # measure this pack's resistance (briefly toggles the SDR rail)
aiov2_ctl --battery-guard check [--json]    # one evaluation: says what it would do, never shuts down
```

### Calibrating the pack resistance

The load compensation uses a pack resistance (0.10 ohm by default). You can measure your own pack's with
`aiov2_ctl --battery-guard calibrate --yes`. It samples the voltage and current, briefly toggles the SDR rail
to change the load, samples again, and works out R from the change (R = dV/dI, the median of a few steps). It
asks before touching the rail (the `--yes`), puts the rail back to how it found it, and refuses while the SDR
is in use. The measured value is stored in the user config as `cell_resistance` and used from then on; it is
reported along with how far it is from the default.

### The black box

Below the LOW level, the guard appends the voltage, current, resting estimate, level and under-voltage flag to
a small fsynced file on the card (`~/.local/state/aiov2_ctl/battery-blackbox.jsonl`, the last 50 entries), and
sets a marker. A clean shutdown or a recovery clears the marker. If the unit freezes and dies, the marker
survives, and the next time the tray starts it reports the last reading (also shown in `--battery-guard status`
and `--brownout-check`) so the thresholds can be tuned, then clears it.

`check --shutdown-now --latched` is the one path that acts. The tray and the app call it at the end of their
countdown; `--latched` honours the guard's decision so a last-moment bounce just above the floor cannot cancel
it.

## Summary

| Metric        | Meaning |
|---------------|---------|
| **Battery current** | Primary source for power calculations |
| **<0.05 W deltas** | Treated as noise |
| **GPIO power control** | On/off control for major peripherals |
| **USB & regulator rails** | Ignored for net system power |

This approach gives you **trustworthy, hardware-rooted insights** into how your AIO board and uConsole are consuming energy, far more accurate than guessing from USB or regulator readings alone.

