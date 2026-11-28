aiov2_ctl relies on **actual hardware measurements** from your uConsole with the HackerGadgets AIO v2 (All-In-One) expansion board.  
This expansion board integrates radio peripherals, GPS, a real-time clock, USB hub, and more, all of which can be individually powered on or off using GPIOs controlled by aiov2_ctl — making accurate power measurement useful and necessary.

---

## Battery-First Telemetry

The AIO board and uConsole platform operate from the system battery when not connected to USB power. Because other rails and power sources can be influenced by USB hub logic, regulator quirks, or peripheral draw, **battery current is always treated as the source of truth** for power measurements in aiov2_ctl.

### Why the Battery Rail Matters

- The AIO v2 board isn’t just a breakout — it uses the same battery rail that powers the uConsole and peripherals like SDR and LoRa.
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

- **GPS** – GPIO 27
- **LoRa** – GPIO 16
- **SDR (RTL-SDR)** – GPIO 7
- **USB Hub / internal USB power** – GPIO 23. The internal Wi-Fi and Bluetooth card is on this rail.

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
- optimize battery life for field deployments
- verify that hardware power gating actually cuts load

---

## Measuring a rail

```bash
aiov2_ctl --measure SDR
```

Compares the battery's draw with the rail off and on. Run it on battery. In the Ops app the same measurement is the **Measure** button on the Overview, or `Shift` with the rail's key, and the results are kept on Settings > Power. See [CLI Usage](CLI-Usage) for the options and how to read the result.

---

## The battery level shown, and the battery guard

### What the level means

The battery gauge on this board can be wrong for hours: it has read 98 to 100% while the cell sat at 3.45 V under
a 2.8 A load, just before the unit ran flat. So the level shown everywhere (Home, the status bar, the tray,
`aiov2_ctl --status`) is decided by one rule:

- the gauge's percentage, when the cell voltage agrees with it;
- otherwise an estimate from the voltage, shown with a tilde, such as `~36%`. The gauge figure is then said to
  be overridden (`--status`, `--doctor`, `--battery-guard status`).

The estimate allows for load. The cell sags under current, so the resting voltage is estimated as measured
volts plus amps drawn times the pack's resistance (`CELL_RESISTANCE`, 0.10 ohm; the correction is clamped to
0.30 V so a bad current reading cannot invent a big swing). A confident 100% is never shown off charge while
the voltage rules it out.

### Warnings

| Level | When | What you see |
|---|---|---|
| Low | trusted level 40% or less, or the compensated voltage (averaged over 30 s) under 3.55 V for 30 s | "Battery low": plug in the charger soon |
| Critical | trusted level 15% or less, or the averaged compensated voltage under 3.45 V | "Battery critical": plug in now |
| About to cut out | the raw measured voltage under 3.40 V for 10 s, or under 3.30 V at once, whatever any percentage says | "Battery about to cut out" |

A level clears only once its figure is back 0.10 V (or 5%) above the threshold, so a wobbling reading does not
raise it again and again. Nothing warns while a charger is connected. Every level is a named constant at the
top of the battery guard block in `aiov2_ctl.py`; cells and wiring differ, so they may need tuning per unit.

The warnings appear as the app's notifications while it is open and as tray messages otherwise. The tray
(`aiov2_ctl --gui`, started at login) checks every 5 seconds and hands over to the app while the app runs.
There is no system service: with neither the tray nor the app running, nothing warns.

### Optional safe shutdown

Off by default. Turn it on in Settings > Power > Battery guard, or with `aiov2_ctl --battery-guard on`
(`off` to undo; it is kept in `~/.config/aiov2_ctl/config.json` as `battery_safe_shutdown`). When it is on and
the battery is about to cut out with no charger connected:

1. a notice counts down 60 seconds, with Cancel (Cancel holds it off for 10 minutes);
2. the card is synced (`sync`), because a brown-out mid-write is what corrupts SD cards;
3. the unit powers off cleanly with `systemctl poweroff`, through sudo's exact rule from
   `sudo aiov2_ctl --setup-sudoers` (it adds `/usr/bin/systemctl poweroff`).

It never acts on a charger, never in the first 3 minutes after boot, and only the tray or the app applies it.
The first low warning offers "Turn on safe shutdown" while it is off.

```bash
aiov2_ctl --battery-guard status [--json]   # level shown, gauge, volts, amps, compensated volts, warning, setting
aiov2_ctl --battery-guard on|off
aiov2_ctl --battery-guard check [--json]    # one evaluation: says what it would do, does nothing
```

`check --shutdown-now` is the one path that acts. The tray and the app call it at the end of their countdown,
and it checks everything again first.

## Summary

| Metric        | Meaning |
|---------------|---------|
| **Battery current** | Primary source for power calculations |
| **<0.05 W deltas** | Treated as noise |
| **GPIO power control** | On/off control for major peripherals |
| **USB & regulator rails** | Ignored for net system power |

This approach gives you **trustworthy, hardware-rooted insights** into how your AIO board and uConsole are consuming energy — far more accurate than guessing from USB or regulator readings alone.

