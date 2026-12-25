# Installation

`aiov2_ctl` installs itself and, if you want them, the tray, the ops app, the ops console and the radio tools. The terminal, picker and installer window all use the controller’s feature registry and install plan.

The installer:

- shows its plan and asks before it changes anything;
- installs the packages each feature needs with `apt`;
- never switches a rail on, never starts a radio, and makes nothing start at boot except its own two housekeeping units and, only if you pick it, the tray at login;
- runs as root only what needs root. Anything in your home folder is done as you.

Which section you need:

- A new install: start at step 1.
- Only the rails and the command line, with or without the tray: [The smallest install](#the-smallest-install).
- You have the HackerGadgets version from before: [Coming from the original](#coming-from-the-original-aiov2_ctl).
- You have the AceMedia fork, `AceMedia/aiov2_ctl`: [Moving over from the fork](Updates-and-Channels#moving-over-from-the-fork).
- No AIO board: the same steps work. See [Without the AIO Board](Without-the-AIO-Board).

## 1. Download and bootstrap

On a uConsole running Debian, Raspberry Pi OS or a Debian-derived distribution such as Kali, open a terminal as your normal desktop user. Python 3.11 or later and curl (or wget for the bootstrap download) are needed. Install missing prerequisites through apt first. On Kali the Meshtastic package source maps to Debian 13. If the HackerGadgets apt source is unavailable, its board and bundled application packages are skipped. GPIO uses pinctrl when available, with gpiod as a fallback. See [OS Compatibility](OS-Compatibility-&-Requirements).

```bash
curl -fsSLO https://raw.githubusercontent.com/hackergadgets/aiov2_ctl/main/install.sh
sh install.sh
```

The script checks the operating system, Python and that you are running as your own user before fetching anything. It makes a temporary working folder and removes it when it exits.

<!-- image: installer-01-bootstrap.png - downloading and starting install.sh -->

If git is missing, the script offers to install it through apt, with a readiness and package preview. It looks for the recorded checkout first, then `~/aiov2_ctl-ace` (or `AIOV2_DIR`), then `~/aiov2_ctl`. It updates a clean matching checkout by fast-forward, or clones a new one. Local edits and unrelated folders are preserved. A copy of the original with edits of yours is left alone, and a new checkout is made beside it. In the same way, a checkout of a fork counts as unrelated. If a checkout cannot be made, it downloads the controller alone, which means the app, console and checkout-based updates cannot be set up yet.

<!-- image: installer-02-checkout.png - the checkout or download stage -->

Before running the controller, the script checks that it compiles as Python. It then runs the selected install under sudo, with your own account as the desktop user. A dry run skips root, package installation and checkout creation or updates.

```bash
sh install.sh --dry-run
```

The first time, `sh install.sh` and `aiov2-ctl-setup` open a list in the terminal and you choose what to install. The usual set is ticked to start with. Press `n` for only what is needed or `a` for everything, and change any tick you like. You then see the plan, and nothing is installed until you say yes. If you had the original version, only what it gave you is ticked. Running either again keeps what you chose, and `--pick` opens the list again.

With `--yes` nobody is asked. A new system then gets all public features except the IGA browser, the security tool groups (Network tools, Web and DNS tools, Password and hash tools, Wireless and capture tools), the amateur radio programs and companion USB permissions. Use `--only` or `--without` with it to choose, and `--all` for every public feature.

This is a first install on a uConsole, from the two lines above to the start menu. The packages were already there, so yours will take longer:

[![A first install in a terminal: the two lines, the list, the plan, and the result](img/clips/fresh-install.webp)](img/clips/fresh-install.webp)

### The smallest install

You do not need the Ops app or the radio tools. For the command line and the rails only:

```bash
sh install.sh --only core
```

With the tray as well:

```bash
sh install.sh --only core,tray
```

Add more later with `aiov2_ctl --installer`, or `sudo aiov2_ctl --install --pick` in a terminal.

## 2. Choose the features

We group the features into Required (core), Recommended (the usual set, ticked by default in the picker) and Optional (off by default in the picker). Selecting a feature automatically includes its prerequisites. The hidden operator-only active Wi-Fi feature requires an explicit selection.

| Key | What it is | In the usual set |
|---|---|---|
| `core` | The controller and command line | always |
| `tray` | The system tray | yes |
| `app` | The ops app (the full-screen window) | yes |
| `console` | The ops console (terminal) | yes |
| `wiki` | This wiki as a tab in the ops app, read offline | yes |
| `wikipics` | The wiki's pictures, downloaded once (about 3 MB) | no |
| `ghost` | [Ghost hunt (for fun)](Ghost-Hunt): playful meters built from real readings; cannot detect anything | no |
| `browser` | [IGA browser](IGA-Browser): a small web browser as a tab in the ops app (an open page takes about 350 MB) | no |
| `media` | [Media player](Media-Player): a native player for local video and audio as a tab in the ops app | yes |
| `terminal` | A real terminal (your own login shell) as a tab in the ops app | yes |
| `gps` | GPS (`gpsd`) | yes |
| `gpsspeed` | Steady GPS: fixes `gpsd` at the board receiver's speed (9600), so the GPS is heard about a second after its rail comes on. It applies to every GPS `gpsd` reads, so leave it off if you also use a serial GPS at another speed | no |
| `windows` | [Open windows](Open-Windows): `wlrctl`, a very small program that lets the ops app list, switch and close windows on a Wayland desktop. Turn the tab on in Settings > Tabs | no |
| `voice` | Spoken voice: `espeak-ng`, a small robotic voice that works offline. The ops app uses it to read kit tests aloud, once you turn that on in Settings > Accessibility | no |
| `localai` | Local AI: a small model that runs on the uConsole, for [Squelch](Squelch) and the Local AI tab. About 1.2 GB to download, and the engine is built on the device, which takes about six minutes on a CM5 and longer on a CM4. Needs 4 GB of memory | no |
| `mesh` | LoRa mesh (`meshtasticd`) | yes |
| `sdr` | Software radio (`rtl-sdr`, and a check that recovers `readsb`) | yes |
| `adsb` | Aircraft receiver (`readsb`) | no |
| `wxsat` | Weather satellite pictures: decodes Meteor-M pictures with SatDump. Pass predictions and saved pictures work without it | no |
| `dab` | DAB and DAB+ radio: digital radio stations with `welle-cli`, supplied by `welle.io` | no |
| `iqfiles` | Beacon recordings: reads saved EPIRB recordings with NumPy. No receiver needed | no |
| `wxalerts` | NAVTEX and SAME weather alerts: marine broadcasts and weather alerts with the SDR, NumPy and SciPy | no |
| `aprs` | APRS receiver: amateur radio position reports on the map and in Decoders, using Direwolf | no |
| `sensors433` | 433 MHz sensors: local weather station and sensor readings with `rtl_433` | no |
| `pagers` | Pager decoder: POCSAG and FLEX pager messages in Decoders with `multimon-ng` | no |
| `listening` | Passive Wi-Fi and Bluetooth listening without a password | yes |
| `nettools` | Network tools: the programs the Network tab runs, and network discovery programs for the terminal | no |
| `webtools` | Web and DNS tools for the terminal | no |
| `passtools` | Password and hash tools for the terminal | no |
| `wirelesstools` | Wireless and capture tools for the terminal | no |
| `hamradio` | Amateur radio programs: WSJT-X, JS8Call, fldigi, QSSTV, Pat, CHIRP and KLog | no |
| `library` | Offline library: what the [Library](Library) tab uses for PDF pages and Kiwix books. Switch the tab on in Settings > Tabs | no |
| `together` | [Together](Together): places, weather and world moments from to.gether.earth as a tab in the ops app | no |
| `flipper` | The rule that lets you open a Flipper Zero or ESP32 board on USB | no |
| `autostart` | Start the tray when you log in | no |

See what is installed at any time:

```bash
aiov2_ctl --features
```

[![aiov2_ctl --features](img/install/cli-01-features.webp)](img/install/cli-01-features.webp)

### Terminal and desktop pickers

In a terminal:

```bash
sh install.sh --only core,tray          # just these, and what they need
sh install.sh --pick                    # choose interactively
sudo aiov2_ctl --install --all          # all public features
sudo aiov2_ctl --install --pick         # a picker in the terminal
```

<!-- image: installer-03-terminal-picker.png - Required, Recommended and Optional features in the terminal picker -->

In a window, from the start menu ("AIO v2 installer") or:

```bash
aiov2_ctl --installer
```

Tick what you want. "The usual set", "Everything" and "Only what is needed" set the ticks for you. **Add a group** ticks a named set on top of what is ticked already and never unticks anything: **Full kit**, **Desktop** (tray, Ops app, console, wiki and its pictures, terminal), **Maps & GPS** (Ops app and GPS), **Media** (Ops app and Media), **Receiver tools** (software radio and the receivers and decoders that use it) and **Security tools** (the four security tool groups). Full kit is every feature on offer except the Flipper permission and the tray at login, which stay individual choices. The plan on the next page lists anything that would be removed before you confirm.

<!-- image: installer-04-window-picker.png - the feature tiers and selection buttons -->

## 3. Review and approve the plan

"See the plan" shows the selected features, prerequisites, missing hardware and packages, and the work to be done. The installer previews apt transactions and checks space and package readiness before the approved changes run. Hardware can be absent during the install because its rail is off.

<!-- image: installer-05-plan.png - the feature plan and readiness checks -->

<!-- image: installer-06-approval.png - reviewing the apt transaction and approving the plan -->

## 4. Install the packages and system files

The installer uses apt for the packages selected by the features. Here are the main package groups.

| Feature | Packages |
|---|---|
| Tray | `python3-pyqt6`, `qt6-wayland` |
| App | `git`, `python3-pyqt6`, `fonts-spleen`, `fonts-terminus`, `fontconfig`, `age`, `python3-numpy`, `qt6-wayland` |
| Console | `git`, `python3-textual`, `python3-numpy`, `python3-scipy` |
| Wiki pictures | `qt6-image-formats-plugins` |
| Browser | `python3-pyqt6.qtwebengine` |
| Media | `python3-pyqt6.qtmultimedia` (or GStreamer where that does not fit), `python3-mutagen`, `python3-numpy` |
| Terminal | `python3-pyte` |
| Open windows | `wlrctl` |
| Spoken voice | `espeak-ng` |
| Local AI | `python3-venv`, `python3-pip`, `python3-numpy`, `python3-jinja2`, `python3-diskcache`, `python3-typing-extensions`, `cmake`, `ninja-build`, `build-essential`, to build its engine |
| GPS, mesh, SDR, aircraft | `gpsd`, `meshtasticd`, `rtl-sdr`, `readsb` respectively |
| Weather satellite pictures | `satdump`, `python3-ephem` |
| DAB and DAB+ | `welle.io` |
| Beacon recordings | `python3-numpy` |
| NAVTEX and SAME | `python3-scipy` |
| APRS | `direwolf` |
| 433 MHz sensors | `rtl-433` |
| Pagers | `multimon-ng` |
| Mesh QR export | `qrencode`, with the mesh |
| Passive listening | `iw` |
| Network tools | `nmap`, `iperf3`, `tcpdump`, `masscan`, `arp-scan`, `netdiscover`, `nbtscan`, `smbclient`, `snmp`, `onesixtyone`, `sslscan`, `testssl.sh` |
| Web and DNS tools | `nikto`, `whatweb`, `dirb`, `gobuster`, `ffuf`, `wfuzz`, `sqlmap`, `dnsrecon`, `dnsenum`, `whois` |
| Password and hash tools | `john`, `hashcat`, `hydra`, `medusa`, `ncrack`, `cewl`, `crunch` |
| Wireless and capture tools | `aircrack-ng`, `hcxtools`, `hcxdumptool`, `reaver`, `bully`, `wifite`, `macchanger`, `bettercap`, `wireshark`, `tshark` |
| Amateur radio programs | `wsjtx`, `js8call`, `fldigi`, `pat`, `chirp`, `klog`, `qsstv` |
| Offline library | `poppler-utils`, `python3-libzim`, `kiwix-tools` |

The security tools come from the system's own package sources, the same way on Debian and Kali. One that a system does not have is named in the plan and skipped, and the rest still goes in. On Debian `nikto` is in the `non-free` section, so it is skipped unless that section is enabled. Only use these tools on networks and systems you own or have permission to test. Installing the wireless group does not switch on authorised Wi-Fi testing in the app, which keeps its own switch and permission check.

The amateur radio programs come from the system's own sources too, and one that a system does not have is named and skipped in the same way. GridTracker is not in the Debian or Kali sources, so it is not part of the group. The feature only installs the programs. It starts nothing, changes none of their settings and does not touch the app's own transmit switch. You need a licence to transmit on the amateur bands. For your locator, use **Copy grid square** on the [GPS](GPS.md) tab. The list of what works on a uConsole comes from [hConsole](https://github.com/ko6ejv/hConsole) by ko6ejv.

The fonts, `age` and `qrencode` are optional when unavailable in the package sources. The installer also puts the app's own font families in `~/.local/share/fonts/aiov2_ctl` when they are missing, and refreshes the font cache. An update does the same.

<!-- image: installer-07-packages.png - apt and font installation output -->

Core copies the controller to `/usr/local/bin/aiov2_ctl`, installs Bash completion and enables `aiov2-rails-boot.service`. The boot service applies the saved GPS, LoRa, SDR and USB rail preferences on the next boot (all off by default). The install itself leaves the live rails alone. To add the optional Flipper USB permissions rule, plug in the device and tick its box or run `sudo aiov2_ctl --install --only flipper`. An ordinary update keeps an existing installation. The SDR feature installs a readsb recovery drop-in and enables the once-a-minute `aiov2-sdr-watchdog.timer`. It acts only when the radio and receiver are in use. Newly installed GPS, mesh and aircraft package services are switched back off so they do not run before you choose to use them.

The installer writes a scoped sudoers rule in `/etc/sudoers.d/aiov2_ctl` for the user who invoked sudo, validated before installation. It allows exact commands for saved boot rail states, boot device, specified services and other supported actions, including passive listening when selected. This lets the tray and app manage those settings without repeated password prompts.

```bash
aiov2_ctl --boot-rails-status
systemctl is-enabled aiov2-rails-boot.service
```

<!-- image: installer-08-system-files.png - boot rail service and sudoers setup -->

## 5. Launchers and login

The tray feature installs its icons, start-menu entry and the AIO v2 Installer entry. The app and console install their own launchers and menu entries for uConsole Ops and Ops console, pointing at the checkout and running as your desktop user. Optional tabs get their own feature switches. Wiki pictures, if selected, are fetched separately.

The optional Tray at login feature writes the XDG autostart entry under `~/.config/autostart/aiov2_ctl.desktop`. You can enable or disable it later with `aiov2_ctl --autostart` or `aiov2_ctl --no-autostart`.

<!-- image: installer-09-launchers.png - installed launchers and tray at login option -->

## 6. Check the result

The installer records where it installed from in `/usr/local/share/aiov2_ctl/install.json` and reports the outcome for every selected feature. The window shows the same output as the terminal. Check the result for missing packages or blocked steps, then open uConsole Ops from the menu.

<!-- image: installer-10-result.png - the completed install and per-feature results -->

```bash
aiov2_ctl --features
```

## Extras from other people

This project is MIT licensed, so it cannot carry programs with other licences or from other package sources. The last step of the installer window, **Extras**, lists the ones the app can use: Kismet, the Kiwix reader, newer decoder programs and more. Each row says what it is, who makes it, its licence, about how big it is, where it comes from and what it helps.

Nothing is ticked for you. There are two kinds:

- **Installed for you after a yes.** Tick it and press **Review the commands**. The next page shows the exact commands and any file they write. Only **Yes, install these** runs them. A project's own package source is added with a signing key that is used for that source alone. If anything fails, that source and its key are taken out again.
- **Set up by hand.** These are built from source or need an account. **Show how** gives the commands to copy and the project's own page. The installer never runs them.

Open the page later from Settings > Features > Installer, or in a terminal:

```bash
aiov2_ctl --extras                     # list them
aiov2_ctl --extras kismet              # show the exact commands, changing nothing
sudo aiov2_ctl --extras kismet --yes   # run them
aiov2_ctl --extras --window            # open the page in a window
```

What is on the list:

| Used for | Installed for you after a yes | Set up by hand |
|---|---|---|
| Wi-Fi and mesh | Kismet, the MeshCore console | the Meshtastic service, Reticulum |
| Reading and media | the Kiwix reader, FFmpeg | books for Kiwix |
| Decoders | SoX, DABlin | the newest `readsb`, SatDump, `rtl_433`, `multimon-ng` and Dire Wolf, AIS-catcher, `acarsdec`, `dumpvdl2`, `dumphfdl`, the RS41 and other weather balloon decoders, `dab2eti`, `osmo-tetra`, `tetra-kit`, OP25 |
| The desktop | `wtype`, `wmctrl`, `swayidle` and `swaylock`, `age` | `wlrctl`, SDR++ Brown, Steam Link |
| Assistants | | Claude Code, Codex |

It works on Debian 12, Debian 13 and Kali, and does not need the AIO board. When a project has no packages for your system, its row says so.

Books for Kiwix are big, so nothing downloads one for you. Pick a book at [library.kiwix.org](https://library.kiwix.org), check its size, and save the .zim file in the `Kiwix` folder in your home folder. The Library tab finds it there.

To remove an extra, use `sudo apt remove` with its package name, then delete its file in `/etc/apt/sources.list.d` whose name starts with `aiov2-extra-`.

## 7. Choose a channel and update

We keep stable on the `main` branch and beta on the `beta` branch. Stable gets the tested version and beta gets changes earlier. There is a `dev` branch too, for development, which the app never offers. See [The branches](Updates-and-Channels#the-branches). Run these as yourself.

```bash
aiov2_ctl --channel
aiov2_ctl --channel beta
aiov2_ctl --channel stable
aiov2_ctl --update
```

Choose one of the channel switches if you want to change channel. Switching also runs the update. The updater pulls the recorded checkout and reinstalls the controller and installed features, prompting for root when needed. Restart an open tray or app afterwards. Settings > Features offers the same update and channel controls.

<!-- image: installer-11-channel.png - channel status and available updates -->

<!-- image: installer-12-update.png - reviewing and applying an update -->

See [Updates and Channels](Updates-and-Channels) for package and system updates.

## Repair

If a file the installer wrote has gone missing, put back what is recorded as installed:

```bash
sudo aiov2_ctl --repair
```

The installer window has the same thing as "Repair what is installed".

<!-- image: installer-13-repair.png - repairing the recorded features -->

## Things to know

- **Packages that are not in your package sources.** `meshtasticd` does not come from Debian, `readsb` and `wlrctl` are in Debian 13 but not Debian 12, and `satdump` is in neither. The installer installs everything else and lists that feature as "not installed", with where to get the package. That is not a failure: the install still ends "Install complete." `sudo aiov2_ctl --add-apps` sets up the Meshtastic package source; run the install again afterwards.
- **A fresh system image.** Before the system has fetched its package lists, the plan cannot know which packages exist. It says so, and the install fetches the lists first.
- **The ops app and console need the checkout.** If `install.sh` ran without `git`, it downloaded only the one program file. The plan then says the app and console cannot go in. Install `git` and run `install.sh` again.
- **An older install.** Earlier versions kept the ops app in a folder of its own, `~/ops-agentic`. An install or update removes that folder when it holds nothing of yours (no changed files, nothing unpushed, nothing stashed), and otherwise leaves it and says why.
- **The tray at login** is not in the usual set. Add it with `aiov2_ctl --autostart`.
- **No questions while packages install.** When a package brings a settings file and one is already there from an earlier install, the installer keeps the one that is there and carries on, so it never stops to wait for a key, in a terminal or in the installer window.
- **Start menu icons.** uConsole Ops, the Ops console and the installer have the project's own pixel-style icons, and the tray's entry uses the board picture the tray shows. If the checkout has no icon files, the app and console entries use the desktop theme's icons.

See also: [Uninstall](Uninstall), [Updates and Channels](Updates-and-Channels), [OS Compatibility & Requirements](OS-Compatibility-&-Requirements).

## Coming from the original aiov2_ctl

If you installed the original `aiov2_ctl` from HackerGadgets, press **Update available** in its tray as usual. You only
press it once, but it finishes in two steps, with a gap in the middle where nothing seems to happen.

[![One press of Update available in the original tray, then AIO v2 Controller opens the installer with only what was there ticked](img/clips/upgrade.webp)](img/clips/upgrade.webp)

1. **The download.** A terminal opens, downloads this version and closes. The tray you already have keeps working, and
   its rail switches still do what they did. Nothing tells you there is more to do, because the old tray does not know.
2. **The choice.** Open **AIO v2 Controller** from the menu when the terminal has closed, or log in again, and the
   installer opens by itself. Changing a rail under **Rails on boot** in the old tray, or running a command such as
   `aiov2_ctl --status` in a terminal on the desktop, opens it too. Only what you already had is ticked:
   - the controller and command line
   - the tray
   - the tray's login entry, if it was on

Everything else is optional, the Ops app included. Leave the ticks as they are to update only what you had, or tick
more. Then press **Next** and **Install**. Nothing is installed until you press **Install**.

The installer checks what was downloaded, so it needs the network. It asks for your password if your system needs one,
and downloads the packages for what you ticked. Anything of 100 MB or more asks first. It then swaps the old tray for
the new one.

These are kept:

- your rails on boot
- your choice for Meshtastic at boot
- the tray's login entry

Closing the window before you press **Install** changes nothing. It is offered again when you open **AIO v2 Controller** or log in.

In a terminal or over SSH, run this as yourself, without `sudo`. It shows the same list to choose from:

```bash
aiov2_ctl --finish-update
```

With `--yes` it asks nothing and installs only what the original had.

You can add more whenever you like, in a window or in a terminal:

```bash
aiov2_ctl --installer
sudo aiov2_ctl --install --pick
```

`aiov2_ctl --update-status` says whether anything is left to do. If packages were cut off half way, run
`sudo aiov2_ctl --repair` first. An edit of your own in the old checkout stops the update, and it says so. See
[If an update was cut off](Updates-and-Channels#if-an-update-was-cut-off).

Afterwards you are on the stable channel, and later updates finish in one step and keep the features you chose. If you
added the Ops app, open **uConsole Ops** from the menu and press **Help > What works on my kit** to see what your kit
can use. `aiov2_ctl --what-works` gives the same list in a terminal.

## If a feature install fails

A failed prerequisite is recorded against its step. The installer skips dependent work and reports why it was blocked. For example, a failed GUI package install blocks its launcher, while an independently selected console can still install. Correct the reported cause and run the installer again. The completion record is written only after a successful full run.

### Feature readiness and apt preview

Run `aiov2_ctl --install --only media --dry-run` to check a selection without root. For machine-readable output use `aiov2_ctl --features preview add media` or `aiov2_ctl --features preview update media`. Settings > Features and the standalone installer also show a preview before asking for approval.

The check reads the local package lists, checks dpkg and dependencies, checks the destination filesystems and budgets the archive and unpacked sizes with 128 MiB of working space. Connect external power if the device reports battery operation. If dpkg reports an interruption, inspect `dpkg --audit` and follow the proposed recovery command before trying again.

### Big downloads

Anything that would download 100 MB or more asks a second question of its own, with its size, after you have chosen it. Several big ones ask one at a time, and saying no leaves only that one out. `--yes` does not agree to a big extra for you. A script has to name it:

```bash
sudo aiov2_ctl --install --only localai --yes --allow-download localai
```

The preview lists the resolved packages and versions, including dependencies, upgrades and removals. A removal or a change to a protected package needs explicit approval. Putting git or PyQt6 on a system that does not have them is an ordinary install, which `--yes` covers. For unattended use, pass the displayed `--approve-plan=TOKEN` only after reviewing that transaction. A changed resolution requires a new preview. If refreshing package lists fails, the installer stops and reports the refresh error.
