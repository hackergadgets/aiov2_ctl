This page documents common issues, expected behaviour, and known hardware limitations of the uConsole AIO v2 upgrade kit and `aiov2_ctl`.

The aim here is clarity and practicality. This is not guesswork, and it is not distro-specific folklore. Where limitations exist, they are documented plainly.

## Hardware Installation Warning

After installing the **AIO v2** or the **RJ45 Ethernet and USB 3.0 expansion board**, if the uConsole fails to boot or power on, **check the ribbon cable orientation immediately**.

Make sure the AIOv2 ribbon cable is installed as per this image.
<img style="width: 300px; height: auto;" alt="image" src="https://github.com/user-attachments/assets/d1924f03-a0d1-4a72-8cbb-6a60e4bd2ac3" />

⚠ **Never connect the charger if the ribbon cable is installed the wrong way round.**  
Doing so can permanently damage the uConsole mainboard.

If the system does not power up after installing the expansion board:

1. Disconnect all power immediately
2. Remove the expansion board
3. Re-check the ribbon cable orientation
4. Only reconnect power once the cable is confirmed correct

---

## Audio & SDR Behaviour

### No Audio in SDR++ (Debian Trixie / PipeWire)

On Debian Trixie, SDR++ does **not** automatically create an audio output sink.

This is expected behaviour and **not a fault in SDR++**.

**Fix it for me:** open SDR++ once so it has its settings, close it, then run:

```bash
aiov2_ctl --sdrpp-sound          # shows the change, changing nothing
aiov2_ctl --sdrpp-sound --yes    # makes it, keeping a copy of your settings
```

Then pick **PulseAudio** under **Sinks** in SDR++. The app offers the same when you hand the dongle to SDR++. It will not touch the settings while SDR++ is running, or if your SDR++ does not have the module.

**Or by hand:**

1. Open **SDR++**
2. Open the **left sidebar**
3. Go to **Module Manager**
4. Search for `audio`
5. Add **linux_pulseaudio_sink**
6. Open **Sinks** and select your audio output device

Once added, audio output will persist across restarts.

---

### SDR Conflicts (One App at a Time)

Only **one SDR application** can access the RTL-SDR at any given time.

This means:

- SDR++ and tar1090 **cannot run simultaneously**
- tar1090 uses `readsb`, which takes exclusive control of the SDR device

The AIO app setup handles this by:

- Starting `readsb` automatically when tar1090 is launched
- Stopping it again on exit so SDR++ can be used afterwards

If SDR++ reports the device as *busy* or *unavailable*, ensure tar1090 / readsb is not running. `aiov2_ctl --sdr-owner` shows what has it and can [hand it over](SDR#one-program-at-a-time).

### ADS-B will not start: "SDR type not recognized"

If `journalctl -u readsb -n 20` shows `SDR type ... not recognized; supported SDR types are:` with no `rtlsdr` in the list, the dongle is not at fault. That `readsb` was built without RTL-SDR support, as Debian 13's is. Set up the feed that reads the dongle for it:

```bash
sudo aiov2_ctl --install --only sdr
aiov2_ctl --sdr-owner adsb --yes
```

If `readsb` runs but no aircraft appear, look at `systemctl status aiov2-adsb-feed`. A setting it cannot use in `/etc/default/readsb` stops it, and the log names the setting. The SDR rail is only power cycled when the dongle itself is lost. More in [Aircraft (ADS-B)](SDR#aircraft-ads-b).

---

## Power & Telemetry

### What `aiov2_ctl` Measures

`aiov2_ctl` treats **battery current** as the single source of truth.

- Battery rail current is used for all power calculations
- USB-reported values are ignored
- Internal rail estimates are ignored

This avoids misleading readings caused by USB negotiation, regulator losses, and transient load changes.

#### Noise Floor

- Power deltas below **0.05 W** are considered noise
- Differences under this threshold should be ignored

This is intentional and based on real-world measurement stability.

---

## Ran flat and hung: black screen, backlight on

If the battery ran flat and the unit hung with a black screen and the backlight still on:

1. Hold the power button for about 15 seconds. If that does not turn it off (on these units it often does
   not, and on a CM5 it [may not work at all](#holding-the-power-button-does-not-turn-a-cm5-off)), let it drain, or take a cell out.
2. Charge it, start it, and check the card: `sudo dmesg | grep -i -E "mmc|ext4|error"`, and look for files that
   are missing or empty. If the root filesystem was repaired at boot, it says so in the boot log.
3. Turn on the battery guard so it does not happen again (see [Power & Telemetry](Power-&-Telemetry)).

### Reading the state over SSH while the screen is dead

If the unit is up and on the network but the screen shows nothing, read its state over SSH:

```bash
ssh <uconsole> aiov2_ctl --home
```

`--home` prints the Home tiles as text (rails, battery, CPU and temperature, Wi-Fi, GPS, services).
`aiov2_ctl --battery` gives the full battery picture, and `aiov2_ctl --crash latest` shows the last saved
crash if the app fell over. See [CLI Usage](CLI-Usage) for the full list.

### Checking a test session

I use `aiov2_ctl --version` to check the current controller and `aiov2_ctl --crash list` to list saved
crashes without printing their contents. Settings > Debug controls logging and crash capture separately.
When logging starts, the app records the controller version and fingerprint and the app revision if available.
A short session ID links that line to crashes from the same app process, even if the kit has since been updated.

Logs live in `${XDG_STATE_HOME:-$HOME/.local/state}/ops_gui`. The app log is `ops_gui.log`, crash files are in
`crashes/` and daily `field-YYYYMMDD.jsonl` files may contain exact positions. Keep field logs private.
The report preview and `aiov2_ctl --report` exclude field logs. I still review the preview for locations,
network names and credentials before sharing. To keep a local copy in a new private directory, run as the desktop user:

```bash
(umask 077; d=$(mktemp -d) && aiov2_ctl --report > "$d/report.txt" && printf '%s\n' "$d/report.txt")
```

### Avoiding a flat-battery freeze

`aiov2_ctl --brownout-check` (also summarised in `--doctor`) reports each of these with its state and the exact
change to make. It changes nothing.

1. The voltage guard with a sync before shutdown: `aiov2_ctl --battery-guard on`. The single most valuable step. After a freeze, the tray reports the last recorded voltage from the black box on the next start, and aiov2_ctl --battery-guard calibrate --yes measures this pack so the guard fits it.
2. Card mount options: `noatime,commit=60` on the `/` line of `/etc/fstab`, so writes are fewer and batched.
3. Repair on boot: `fsck.repair=yes` in `/boot/firmware/cmdline.txt`, and fsck pass 1 for `/` in `/etc/fstab`.
4. Logs in RAM: `Storage=volatile` in `/etc/systemd/journald.conf`, or log2ram.
5. Peak draw: the CM5's peak draw is what sags the cells into the freeze; cap it with
   `aiov2_ctl --power-profile battery` where available, or `arm_freq` in `config.txt`.
6. Do not rely on upower's critical action: it works on the percentage, which this gauge gets wrong.

## Boot preference set but live rail OFF

If a feature is configured ON at boot but appears OFF live, check the boot apply path end-to-end.

### 1) Check configured boot preferences

```bash
aiov2_ctl --boot-rails-status
```

### 2) Check boot service state

```bash
systemctl status aiov2-rails-boot.service --no-pager
systemctl is-enabled aiov2-rails-boot.service
```

### 3) Check boot service logs for current boot

```bash
journalctl -u aiov2-rails-boot.service -b --no-pager
```

### 4) Check raw pin state and interpreted status

```bash
pinctrl get <pin>
AIOV2_CTL_DEBUG=1 aiov2_ctl --status
```

Interpretation:

- `hi/lo` should report source `(pinctrl)`
- `--` should report source `(boot_default)`

If needed, apply configured boot states immediately (without reboot):

```bash
sudo aiov2_ctl --apply-boot-rails
```

---

## Wi-Fi + Bluetooth Stability Issues

### Summary

Some uConsole AIO boards **cannot reliably power Wi-Fi and Bluetooth at the same time** without hardware modification.

This is **not**:

- a Linux driver problem  
- a kernel issue  
- a faulty MT7921AUN card  

It **is** a USB power delivery limitation on the AIO board.

---

### What’s Actually Happening

The MT7921AUN is a **USB combo device** providing:

- Wi-Fi
- Bluetooth

Both functions share the same USB power rail.

Key findings from testing and schematic review:

- Bluetooth initialisation causes short but real **current spikes**
- The AIO board limits USB current using a resistor (Rset)
- As shipped, Rset caps the USB rail at roughly **~1A**
- Wi-Fi alone remains stable
- Enabling Bluetooth causes:
  - brown-outs
  - USB controller resets
  - device disconnects

Reducing the Rset value (or adding appropriate buffering) resolves the issue.

---

### The brown-out guard

The app guards against this at the moment you switch the internal USB rail on, since the internal Wi-Fi and Bluetooth card sits on that rail. The first time a unit enables it, the app brings the rail up, waits for the card to appear, and watches for a few seconds through the Bluetooth init window where the brown-out bites. If the card drops off, the app reads that as the brown-out: it marks the unit affected, switches the rail straight back off and warns you, rather than letting the board sag. A clean watch is remembered, so later enables are instant. On a unit already marked affected, the app warns you before it enables the rail.

The guard only reads the hardware and decides whether to hold the rail off; it changes nothing on the board.

```bash
aiov2_ctl --usb-rail-check    # whether this unit hits the brown-out (read only)
aiov2_ctl --usb-rail-clear    # forget the marker, after swapping to fixed hardware
aiov2_ctl --usb-rail-mark     # mark this unit affected, if you know its hardware browns out
```

It is a guard, not a fix: it protects the board, but reducing Rset (above) is still what makes Bluetooth reliable.

## Running MeshCore or Reticulum on the LoRa radio

The board has one LoRa radio and only one program can drive it. By default the tool treats that program as Meshtastic and starts `meshtasticd` whenever the LORA rail is switched on, which fights anything else you run on the radio.

Tell the tool who the radio belongs to:

```bash
aiov2_ctl --lora-owner                 # who it belongs to, what is installed, what is running (read only)
aiov2_ctl --lora-owner meshcore        # hand the radio to MeshCore
aiov2_ctl --lora-owner reticulum       # hand the radio to Reticulum
aiov2_ctl --lora-owner none            # the tool manages nothing on the radio
aiov2_ctl --lora-owner meshtastic      # back to the default
```

Handing the radio away from Meshtastic stops `meshtasticd` there and then, and from then on switching the LORA rail on leaves it stopped. The tool does not start MeshCore or Reticulum for you: start yours once the rail is on. Giving the radio back to Meshtastic starts nothing either; `meshtasticd` starts the next time the LORA rail is switched on.

If `meshtasticd` is also set to start at boot, turn that off with `aiov2_ctl --mesh-on-boot off`, or it will take the radio at the next boot.

What the status looks for: Meshtastic by its service, MeshCore by the uConsole MeshCore console (`meshcore-console`), and Reticulum by `rnsd`. The Ops app's own built in MeshCore engine runs inside the app and does not show here. `aiov2_ctl --doctor` warns when a mesh program is running that the radio is not set to belong to, or when two are running at once.

## A rail says it is on but the device is not there

Switching a rail on drives a pin. It does not prove the thing behind the pin has power: a board that is faulty or not seated properly can show the pin on while the SDR, GPS or card never appears. So after `aiov2_ctl SDR on` (or any rail) the tool waits a few seconds and looks for the device itself, and warns if it has not turned up.

You can run the same check at any time:

```bash
aiov2_ctl --rail-check    # for each rail that is on, whether its device has turned up (read only)
```

It prints PASS, FAIL or INFO for each rail that is on, and exits 1 if a rail is on with nothing behind it. It only reads: it never switches a rail, restarts a service or transmits. What it looks for:

- **SDR**: an RTL-SDR on USB.
- **USB**: the internal Wi-Fi and Bluetooth card on USB. Not finding it is only a note, because the internal port may have nothing fitted.
- **GPS**: data arriving from the receiver. It asks gpsd if gpsd is running, and otherwise listens on the serial port without changing its settings. A GPS sends within a second or two of power, with or without a fix.
- **LORA**: the SPI port. The radio itself is only confirmed when a mesh program starts on it, because checking it directly would mean talking to the radio.

The output is safe to paste into a forum post or an issue. `aiov2_ctl --doctor` includes the same findings.

---

### Why This Likely Occurred

Evidence strongly suggests:

- The power budget was validated against a **Wi-Fi-only device**
- A **Wi-Fi + Bluetooth combo card** was introduced very late
- The final configuration was not fully validated under dual-function load

Additional indicators:

- The antenna mount PCB includes extra connections beyond early documentation
- This strongly implies a late design pivot to support a combo module

---

### Clear Statement of the Issue

As shipped, some boards:

- Support Wi-Fi reliably
- Support Bluetooth unreliably or not at all
- Cannot power both functions simultaneously without modification

This is a **hardware power budget issue**, not a software one.

If Bluetooth stability is required, this limitation must be addressed.

---

### Official Resolution Options

HackerGadgets have acknowledged the issue and outlined the following options.

The guiding principle is that **users should not bear any additional cost**.

#### Option 1: Self-Repair

- User performs the resistor modification themselves (0402 SMD)
- **Partial refund provided**
- No shipping required

#### Option 2: Return for Repair

- Product is mailed back for repair
- **Shipping costs covered**
- Partial refund provided (slightly less than Option 1)

#### Option 3: Full Refund

- Return the product as defective
- **Full refund**
- Shipping costs covered

For more info see: https://forum.clockworkpi.com/t/statement-regarding-aio-v2-internal-usb-c-power-supply-issue-and-compensation-plan/21131

---

## RTC & Backup Battery (Button Cell)

The AIO v2 board includes a **hardware real-time clock (RTC)**.  
To retain correct time across power loss, the RTC requires a small button cell fitted to the AIO v2 board.

The first version of this page called it an SR69 watch battery. The messages in `aiov2_ctl`, and owners on the ClockworkPi forum, say CR1220. I have not settled which is right for every board, so check the cell your board came with, or ask HackerGadgets, before you buy one.

Without this battery:

- The RTC will reset when the system loses all power
- Logged times, RTC sync operations, and time-based functions may behave unpredictably
- You may see the date/time revert to the epoch on reboot

### Installing the Battery

1. Locate the **RTC battery holder** on the AIO v2 board (small metal clip)
2. Insert the button cell with the correct polarity (flat side “+” up)
3. Power the system off and on to confirm the RTC keeps time

### Why it Matters

The RTC is used by:

- `aiov2_ctl --sync-rtc` (writes system time into hardware)
- Some GNSS or time-dependent applications that read the RTC
- Keeping correct time across power cycles without network time

If you do not install a backup battery, the RTC will not retain time when the unit is powered down.

---

## Practical Advice

- Do not assume Bluetooth will be stable without modification
- If you are comfortable with SMD work, the fix is small but precise
- If not, returning the board for repair or refund is entirely reasonable
- This limitation should be understood **before deployment**, especially for portable or field use

This page will be updated if hardware revisions or official fixes change the situation.

---

## Install and update problems

### The plan says a package is not in this system's package sources

- `meshtasticd` does not come from Debian, `readsb` and `wlrctl` are in Debian 13 but not Debian 12, and `satdump` is in neither. Everything else still installs. The feature is listed as "not installed", with where to get the package, and the install still ends "Install complete." `sudo aiov2_ctl --add-apps` sets up the Meshtastic package source; run the install again afterwards.
- A feature listed as "failed" is different: `apt` could not install a package it should have been able to. The line says which, and the install ends "not everything went in".
- On a system that has never fetched its package lists the plan says so instead, and the install fetches them first.
- `satdump` and `wlrctl` can be added another way: see `aiov2_ctl --extras satdump` and `aiov2_ctl --extras wlrctl`.

### The installer says a package install was cut off

Run `sudo aiov2_ctl --repair`. By hand it is `sudo dpkg --configure -a`, then `sudo apt-get -f install`. See [Updates and Channels](Updates-and-Channels#if-an-update-was-cut-off).

### The plan says the ops app and console cannot go in

They come with this tool's git checkout, and this install has none: `install.sh` had no `git` and downloaded only the one program file. Install `git` and run `install.sh` again. Everything else is installed either way.

### `~/ops-agentic` was left behind

Earlier versions kept the ops app in that folder. An install or update removes it only when it holds nothing of yours, and says why when it leaves it: changed files, stashed work, or commits that were never pushed. It is also left for one update if the app that asked for the update was running from it; start the app again and it goes at the next one. Nothing uses the folder any more, so you can delete it yourself.

### I pressed Update in the original tray and nothing happened

The terminal closes and the old tray carries on, which is expected. Open **AIO v2 Controller** from the menu, or log in again, and the installer opens with only what you had ticked. Nothing is installed until you press **Install**. If no window opens, run `aiov2_ctl --update` in a terminal, which finishes with only what the original had. See [Coming from the original](Installation#coming-from-the-original-aiov2_ctl).

### I installed from the fork and `--update` never brings the main repository's version

It cannot, because the two histories differ. See [Moving over from the fork](Updates-and-Channels#moving-over-from-the-fork).

### "Finish the update" in the tray or on `--status`

An update from an older version pulls the new program but installs it with the old version's steps. Finish it with `sudo aiov2_ctl --install`, or run `aiov2_ctl --update` a second time. The same message appears when a feature could not be installed during an update.

### The tray has a stock icon, or `--update` has nothing to pull

`install.sh` had no `git` and downloaded the one program file, so there is no checkout. Install `git` and run `install.sh` again.

### "Do not switch channel with sudo"

Run `aiov2_ctl --channel` and `aiov2_ctl --update` as yourself. They ask for root only for the step that needs it.

### A boot-rail command refuses to run

Anything run as root uses the installed copy only. Install first (`sudo python3 ./aiov2_ctl.py --install`), then run the command as `aiov2_ctl`.

### Rails come up differently after a reboot

The boot service sets every rail to off until you choose otherwise with `sudo aiov2_ctl --boot-rail <FEATURE> on`. Boot settings are read from the system config, `/usr/local/share/aiov2_ctl/config.json`, so set them with sudo. `aiov2_ctl --doctor` tells you when your user config and the system config disagree.

### A radio page has nothing on it

Each radio has its own page with the usual causes: [GPS](GPS), [LoRa Mesh](LoRa-Mesh), [SDR](SDR), [Wi-Fi and Bluetooth](Wi-Fi-and-Bluetooth). If radio programs cannot open the SDR dongle, try `sudo aiov2_ctl --fix-sdr`.

### Holding the power button does not turn a CM5 off

Shut down properly instead: use the desktop menu, or run `sudo systemctl poweroff`. Holding the button to force it off worked on the CM4, but owners on the ClockworkPi forum report that it does not on a CM5. The green light can stay on with a black screen, and the uConsole does not start again until the batteries come out.

- snipeytje explains that the pin used to force it off changed between the CM4 and the CM5, so the button only works while the system is still responding: [forum thread](https://forum.clockworkpi.com/t/how-to-force-off-a-uconsole-without-removing-the-batteries-power-button-doesnt-do-it/20346).
- Rex says the power chip stays powered after the CM5 loses power, so a full power off means taking the batteries out: [forum thread](https://forum.clockworkpi.com/t/uconsole-cm5-building/16784?page=2).

If it is already stuck, unplug the charger, take the batteries out, wait a few seconds and put them back the right way round. Anything that was not saved is lost, so try SSH first if only the screen is dead. Some owners in [another thread](https://forum.clockworkpi.com/t/finally-hard-reset-button-fix/22729) made the button work again by soldering. I have not tried that, and one of them warns against using a CM5 changed that way in anything else.

These are other owners' reports. I have not tested them on every board, and nothing in `aiov2_ctl` changes what the button does.

### An NVMe drive on a CM5 is unreliable

Try PCIe Gen 2 in place of Gen 3. The [uconsole-cloud](https://github.com/mikevitelli/uconsole-cloud) project uses `dtparam=pciex1_gen=2` in `/boot/firmware/config.txt` for an SN770M drive, because Gen 3 was unstable on its uConsole. I have not tested this myself. Back up `config.txt` first, and restart after the change.

### The keyboard or trackball drops out when a USB device is plugged in

On a CM5 this can be the main board's USB power dipping as the device starts. QuantumKraken on the ClockworkPi forum stopped it on their own board by replacing capacitor C513 with a 220uF one, tested with a few devices. SilentByte reported the dropouts first. That is a soldering repair on the main board, and I have not tried it. Read [the thread](https://forum.clockworkpi.com/t/19119) before doing anything. Plugging the device into a powered hub is worth trying first.

### Something else

Run `aiov2_ctl --doctor` ([Health Check](Health-Check)), then see [Reporting Problems](Reporting-Problems).
