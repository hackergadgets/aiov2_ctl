Installing or updating the AIO can quietly check for the fixes the uConsole community commonly needs, and offer to apply the safe ones, so you just get the fixes rather than hunting them down.

Nothing is ever applied without asking. The check is read only and needs no root.

```bash
aiov2_ctl --fixes          # check every fix and show what it would do
aiov2_ctl --fixes --json   # the same as data
```

Each fix reports its state (applied, needed, not applicable, or informational), its risk, the exact command or config line that would fix it (shown, never run), and its class.

## The three classes

- **Safe** fixes are idempotent and reversible. They can be applied for you, and the installer counts how many are waiting. Applying them twice changes nothing the second time, and any file that is edited is backed up to `*.pre-fix` first.
- **Consent only** fixes are never applied on their own. You apply one by naming it, because it depends on your hardware. The two that need a value or steps from you are only reported.
- **Documented** fixes are explained here and never applied, because they are hardware dependent or a matter of taste.

## Applying the safe fixes

```bash
sudo aiov2_ctl --fixes apply                 # apply every safe fix that is needed (asks first)
sudo aiov2_ctl --fixes apply --yes           # the same without the prompt
sudo aiov2_ctl --fixes apply --only NAME     # apply one fix by name (how a consent fix is applied)
```

The apply path shows its plan and asks before changing anything. A step that uses apt is refused when the uConsole is on battery, since an upgrade that stops half way on a flat cell is worse than waiting; plug in, or add `--on-battery` to go ahead anyway.

The names you can apply are `config-txt`, `wifi-powersave`, `cm5-backlight` and `qt6-wayland`, and, only when named, `eeprom-poweroff` and `ant2`. The rest are reported and never applied.

The managed config.txt block is for the AIO board, and the check cannot tell whether you have one. On a uConsole without it, apply the others by name and leave `config-txt` out.

## What it checks

### Safe (offered or applied)

- **Kernel package guard** reports whether a pending apt full-upgrade would remove the ClockworkPi or akrex kernel, which can leave the unit unable to boot. It warns only and never changes anything.
- **Managed config.txt block** keeps the AIO lines between begin and end markers so they survive upgrades and can be removed cleanly. It covers the AIO overlays, the RTC overlay for your module (the CM5 adds the `i2c_csi_dsi0` variant) when the clock chip actually probes, and the GPS UART line per module (`enable_uart=1` on the CM4, `dtparam=uart0=on` on the CM5). It only rewrites the file when the block differs.
- **CM5 SPI backlight fix** installs `clockworkpi-backlight` on the CM5 so enabling SPI does not black the screen, and the managed block uses `dtoverlay=spi1-1cs` in place of plain `dtparam=spi=on`.
- **Wi-Fi power-save off** writes `/etc/NetworkManager/conf.d/wifi-powersave.conf`, reversible by deleting the file.
- **meshtasticd restart on LoRa power-on** is reported with its command: the SX126x only initialises once it has power, so meshtasticd should be restarted after the LORA rail is switched on.
- **qt6-wayland present** installs `qt6-wayland` so the GUI loads on a Wayland session.
- **Rail defaults at boot** reports that saved rail states are restored at boot by the rails-boot service.

### Consent only (named, with a backup and a warning)

- **EEPROM POWER_OFF_ON_HALT** so the PMIC cuts power on halt instead of draining the cells.
- **Battery-capacity overlay**, which needs the design capacity of your actual cell, so you supply the mAh. Reported only: use `aiov2_ctl --battery-size`. See [Battery size](Power-Tools#battery-size-and-calibration).
- **Fuel-gauge calibration**, a guide to a full charge and a discharge under load. See [Battery size and calibration](Power-Tools#battery-size-and-calibration).
- **dtparam=ant2**, which selects the second antenna port and is only correct for specific antenna wiring.

### Documented (never applied)

- **Charge-current udev rule** to raise the USB charge current on some chargers.
- **Keyboard firmware flashing** for key and backlight issues. See [Keyboard firmware](#keyboard-firmware).
- **Console rotation**, rotating the text console in `cmdline.txt`.

## Keyboard firmware

Settings > Keyboard in the Ops app shows which firmware the built-in keyboard has and lists its keys. It knows the stock ClockworkPi firmware and the QMK firmware, and `aiov2_ctl --doctor` prints the same answer. If it does not recognise the keyboard it says so.

[j1n6's QMK firmware](https://github.com/j1n6/qmk-uconsole) adds a precision mode, a gamepad mode on `Fn + G` and scrolling in any direction. It is a separate project. We only link to it, and the app never writes firmware to your keyboard.

If the keyboard is stuck in update mode, its keys and trackball do nothing. The app and the doctor then show the recovery steps. Use a USB keyboard or SSH, wait ten seconds, then restart the uConsole. If that does not help, the firmware has to be written again: follow the [recovery guide](https://github.com/j1n6/qmk-uconsole#-recovery-unbricking-your-keyboard), or [Lockranore's steps](https://forum.clockworkpi.com/t/new-qmk-firmware-trackball-guide-and-keyboard-diffuser/21521/19) using switch 2 on the back of the keyboard.

Thanks to j1n6 (beams on the forum) for the firmware and its guide, and to Lockranore for the recovery steps.

See also [Troubleshooting](Troubleshooting), [Health Check](Health-Check) and [CLI Usage](CLI-Usage).

