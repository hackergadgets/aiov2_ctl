# Health Check

```bash
aiov2_ctl --doctor
```

A read-only check of the uConsole. It changes nothing. Each line is `OK`, `INFO` or `WARN`.

[![aiov2_ctl --doctor](img/install/cli-11-doctor.webp)](img/install/cli-11-doctor.webp)

## What it looks at

| Area | What it checks |
|---|---|
| RTC | `dtparam=rtc=off` is paired with the AIO board's `i2c-rtc,pcf85063a` overlay, and the clock registered. A power-on-reset message at boot usually means the CR1220 battery is flat, loose or missing. It also compares the hardware clock with the system time. |
| Kernel | A `clockworkpi-kernel` or `akrex-kernel` package is installed, and a full upgrade would not remove a kernel or firmware package. |
| EEPROM | The bootloader date. A CM5 Lite wants one newer than 2025-01-06. It reports only and never writes to the EEPROM. |
| config.txt | Known bad settings. For example `dtparam=spi=on` disables the backlight on the CM5; use `dtoverlay=spi1-1cs`. |
| Battery and power | Whether the gauge percentage and the cell voltage agree, any undervoltage since boot, and whether the unit is set up to survive a flat battery. |
| Boot rails | Whether your user config and the system config say the same thing, and whether the boot service reported a problem. |
| Radios | Whether the device behind each rail that is on has appeared, and USB radio errors in this boot's log. |
| Aircraft | Whether `readsb` can read the dongle on this system. |
| Groups | Whether your user is in the groups the radios need, with the command that fixes it. |
| Storage | A read-only root filesystem, or filesystem and card errors in this boot's log. |
| Audio | A note about the harmless `alsa_restore_std` warning from alsa-utils 1.2.14-1. |
| Tray | Whether the login entry is current and the tray is running. |
| Mesh | Whether the LoRa rail and `meshtasticd` are on, which program owns the LoRa radio, and whether the Meshtastic package source suits your system. |
| Ethernet | On a CM5, whether its own Ethernet port has appeared. Some images switch it off, and the check says so and names the fix. It changes nothing. If reinstalling the kernel package does not bring the port back, there is a [small fix to switch it on](CLI-Usage#ethernet-on-a-cm5). Cause and fix found by LOCOSP and Rex on the ClockworkPi forum. |
| USB 3 | Whether anything that can run at USB 3 speed is running slower. The cause is not always the same, so it suggests what to check. On the HackerGadgets RJ45 and USB 3.0 board only the side USB-A and USB-C sockets are USB 3, which vileer [confirmed on the ClockworkPi forum](https://forum.clockworkpi.com/t/22829/10). Reported by zaidifm, whose own cause was a [poor USB 3 adapter](https://forum.clockworkpi.com/t/22153/3), with notes from vileer and snipeytje. |
| Keyboard | Which firmware the built-in keyboard has: stock, QMK, or not recognised. If it is stuck in update mode, it prints the [recovery steps](Common-Fixes#keyboard-firmware). It never writes to the keyboard. |
| Wi-Fi antennas | The signal on each antenna while connected. Up to 6 dB apart is normal, and more than 12 dB suggests a loose connector. Many cards report only one figure, and then it says it cannot tell. The idea and the thresholds come from [uconsole-cloud](https://github.com/mikevitelli/uconsole-cloud) (MIT) by Michael Vitelli. |
| Wi-Fi listening | For the internal Wi-Fi card (USB `0e8d:7961`): its interface, driver and the kernel, and whether `iw` lists monitor mode among its supported modes. A listed mode does not prove it works on this kernel; only a real listen shows that. If the card is connected to a network, it says listening then follows that network's channel. If the card is off (it is on the USB rail) or `iw` is missing, it says so. It never puts the card into monitor mode. |

Never run `rpi-update` on a uConsole.

The checks come from ClockworkPi forum posts, the Raspberry Pi documentation and the Debian bug tracker. Treat them as advice.
