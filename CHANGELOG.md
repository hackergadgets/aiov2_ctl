# Changelog

## Highlights

The short version of the list below.

**Assistants**

- Squelch: a pixel face you can talk or type to. He opens tabs, tunes the radio, plays stations and your own music, and holds a conversation. He cannot transmit.
- Local AI, an optional model that runs on the uConsole with no internet, or Claude and Codex if you sign in to one. The AI Console installs and runs both.
- You choose what the assistants can read, source by source. Anything private starts off, and the screen asks when one wants more.

**Radio and signals**

- A Decoders tab that starts and stops the receivers for sensors, ships, aircraft, APRS, pagers, DAB radio, NAVTEX and more, once their programs are installed.
- A retro FM Radio tab, satellite passes, long recordings of how busy a band is, and scheduled captures.
- USB receivers beside the one on the board, and a choice of which program gets it.
- LoRaWAN listening, MeshCore as a second mesh, trackers and drones nearby, and a guided room check.

**Places and reading**

- Together, a tab for places, weather and world moments, with a local encyclopedia of what you have looked up.
- A Library for PDF, EPUB, text, Markdown and Kiwix books, all offline.
- Offline maps, covered ground and shared saved places.

**The app and the kit**

- Pixel and Spectral looks, depth controls, edge glow, guided tours and more screensavers.
- Media, Terminal, Apps, Files, Comms plan and Open windows tabs.
- Battery size and calibration, light sleep, a CM5 fan curve and 4G through a USB modem.
- Kit tests that check the board and what you plug in, and can be read aloud.

**Installing**

- An installer window with a preview of every change, a second question for big downloads, and a last step for extras from other people.
- Updates that check a release against its own checksums before anything runs as root.

## 0.1.2

- One feature whose packages do not fit your system no longer stops the whole install. This happened on Kali images that are behind Kali's own packages. A feature like that is now left out by itself, the plan says why, and you can add it later.
- The Media tab can play through GStreamer. The installer uses it where Qt's own player does not fit the system, as on those Kali images, and the tab looks and works the same.
- Meshtastic is one tick in the installer's last step, or `sudo aiov2_ctl --extras meshtasticd --yes`, on Debian and Kali. The command we named before needs the HackerGadgets package source, so on plain Debian and Kali it installed nothing. A new install is also given the AIO v2 board's LoRa radio, and is not started for you.
- On a Raspberry Pi board with nothing that can switch the power rails, such as Kali, the installer adds `gpiod`.
- On Kali, the two tour buttons in Settings no longer cut off the ends of their words.
- With `gpiod`, the rails' chip is found by its name. Its number can differ between kernels.

## 0.1.1

- Running `install.sh` with an old, edited copy of the original in `~/aiov2_ctl` installs the new version. It used to install that old copy again. Your copy and your changes are left alone, and a new checkout is made in `~/aiov2_ctl-ace`.
- Moving to another checkout, as you do when you come over from the fork, now takes the entry that opens the Ops app at login and the screensavers with it. They used to keep starting the old copy.
- Wiki pictures come from this project's own wiki. They came from the fork's, which does not have the newest ones, so an update with Wiki pictures installed stopped before it had finished. The app's links to the wiki go to the same place.
- The readme is in a new order, with a table of features that links to each wiki page, and the wiki shows the update from the original and a first install as short clips.

## 0.1.0

- The first release of this version on the main repository, `hackergadgets/aiov2_ctl`. Installs and updates come from there: `main` is Stable, `beta` is Beta, and `dev` is for development and is never offered in the app. Bug reports go to the issues there too, and the wiki has a Help test page if you want to try things on your kit.
- If you installed from the fork, an update cannot move you across, because the histories differ. Make a new checkout with `AIOV2_DIR=~/aiov2_ctl-main sh install.sh`. See Updates and Channels in the wiki.
- The wiki has a Settings page that lists every setting, a list of every command, and a list of the extras from other people. The rest was checked against the app again.
- Settings > Audio takes the place of Settings > Sounds: choose the output and the microphone, set the volume and the microphone's gain, watch how loud you are, and hear three seconds of yourself. Those three seconds are only ever in memory.
- An output or microphone picked outside the app wins, even if the app was closed at the time: Settings > Audio takes it as your choice. A chosen device that was unplugged is used again when it comes back.
- Push to talk, as one setting for Squelch and for dictation: hold a key while you talk, press to start and stop, or hands free as before. Hold F7, F8, F9, the right Ctrl key, X or Y in gamepad mode, or a key on the screen. Nothing changes until you choose.
- In a push to talk conversation the microphone is on only while you hold the key, and the radio drops while you do.
- An assistant can list the sound devices and switch the output. Another microphone, or hands free, asks on the screen first.
- What works on my kit has lines for the microphone and the speaker.
- Coming from the original `aiov2_ctl`: one press of Update in its tray is enough. The original only copies one file, so the first time the new program is run after that, at the next login or when the tray is opened from the menu, the installer opens by itself with only what you already had ticked. Everything else, the Ops app included, is optional, and nothing is installed until you press Install. Closing it changes nothing, and it is offered again next time. It keeps your rails on boot, your Meshtastic setting and your login entry. In a terminal or over SSH, `aiov2_ctl --finish-update` shows the same list.
- A first install with `sh install.sh` opens a list and you choose what goes in. `--yes` still installs without asking.
- A first install with `--only` is recorded as finished. It used to say that its installer had not finished, although everything was in place.
- The smallest install is easier to find in the docs: `sh install.sh --only core` is the command line and rails only, and `--only core,tray` adds the tray.
- Stopping an active Wi-Fi run also ends a program the tool started at the very moment it was being stopped.
- Debian 12: the Ops app starts again. It used parts of Qt newer than the 6.4 that Debian 12 has, to follow a light or dark desktop. There it now looks at the desktop's own colours as it starts, and follows a later change at the next start.
- An install or update that was cut off now puts itself right. The updater and `install.sh` recognise files left half changed, put them back and carry on, and never touch an edit of yours. `aiov2_ctl --repair` finishes packages that were left half installed, after asking. An update that never reached its end always says so. New files it had begun to add count too, and `install.sh` will not install a mix of two versions.
- A package your system does not carry, such as SatDump on Debian 12, no longer makes the whole install count as failed. The feature is listed as not available on this system, with what you can do about it.
- Updating now brings everything a new install gets: `age` for the Files vault, `qrencode` for mesh QR codes, and the app's fonts.
- `sh install.sh --yes` works on a fresh system without a second approval for git and PyQt6. Removing or changing a protected package that is already there still needs its own yes.
- `aiov2_ctl --version` names the release on a second line, a big update says an update is ready instead of counting its changes, `aiov2_ctl --fixes` no longer stops with an error, and uninstall also removes the app's caches, fonts and empty folders.
- After a full uninstall the app's empty folders in your home folder go too. `aiov2_ctl --doctor` checks your groups when there is no login name, and `aiov2_ctl --gui` with no screen says when an update is unfinished.
- Closing the app just after leaving fullscreen video no longer raises an error.
- Changing the theme or look can no longer crash the app when a page had been closed shortly before.
- Depth keys: the sockets are dark on the dark theme and lighter on the light one, to match controls.acemedia.ninja.
- Squelch has a choice of voices. **Get more voices** in Settings > Accessibility > Squelch adds British voices by Piper, a small one by KittenTTS and an experimental one by Supertonic, each fetched only after you say yes, checked against its own checksum and run as a program of its own. The usual voice stays the default, and speaks whenever another fails.
- Squelch can also speak through a speech server of your own, Azure Speech with your own key, or two unofficial online voices. The card says who gets his words. Keys are kept apart from the settings in a file only you can read.
- `tools/voice-bench.py` times each installed voice on your own device.
- Settings: the Platform page is split up so things can be found. Its switches are now on **Tabs**, **Sounds**, **Mesh and GPS**, **Network**, **Phones** and **Steam**, and everything you had saved still applies. The switch for the Windows tab is now called Windows, and Quiet mode says exactly what it silences.
- Fewer tabs: Offline maps is now a key on the Map tab, and the Tool index is a page of the Tools tab. Their old names still open them, from Squelch, saved shortcuts, the start screen and `--tab`, and your saved tab order and kit layouts carry over.
- **What works on my kit**: a page that lists each feature as ready, only bench tested, still to set up, or missing a part, and names the part. It works without the AIO board too, and switches nothing on to look. It opens once after a first install, and from Help, the Tool index and the kit test's results. `aiov2_ctl --what-works` prints the same list.
- Features now say whether they are proven in use, which means seen working on a uConsole with a real signal or device, or only bench tested. The words are on that page, in the Tool index and on each card in Decoders.
- A **What's new** card shows once after an update, with the main changes and a key to read more.
- Installer: a first run on a fresh image fetches the package lists before it works out the plan, and packages are found on systems set to German, French and other languages. Running `install.sh` again takes the same checked release as `aiov2_ctl --update`, and a download that stands still is given up instead of waiting for ever.
- `--uninstall --packages` removes only packages of features this installer recorded, and stops if apt would take others with them. A failed retry of an extra leaves its working package source alone. A token in the git address is no longer written to the install record.
- USB rail: switching it on from the tray goes through the brown-out guard too, and you are told if it could not be switched off again. Slow tray actions no longer freeze the tray. With no GPIO tool installed, a rail switch fails with the reason.
- Home acts only when you press and release on the same control. In Everything, the question on Delete belongs to one session. Enter tunes an SDR preset, Escape stops the DAB station, "copied" and "saved" stay readable on the GPS tab, and names on the mesh radar no longer overlap.
- Offline maps no longer measures every tile on disk several times a second, and Squelch tries the other sound player when the first one fails.

- Security: commands that run as root without a password, such as the Bluetooth scan, no longer load code from your own checkout. The installer keeps a root-owned copy in `/usr/local/lib/aiov2_ctl`, and root refuses anything that someone else could change. If a command says that code is not there, run `sudo aiov2_ctl --repair`.
- Squelch: a data source that is on no longer gives away one that is off. This covers notifications, check-ins among the mesh messages, towns looked at in Together, and the battery, rails and SDR frequency in an assistant's status reading. A switch turned off during a read stops it.
- Squelch: positions for Claude and Codex are made vague before their question is matched, and many more ways of writing a position are recognised, such as APRS, NMEA and long locators.
- Squelch: what an assistant would send to your own MCP server is shown whole or not sent, and each server can be set to ask you every time.
- The app's private socket is now in the session's own folder, and only programs of the same user are answered.
- Installer: a last step called **Extras from other people**. It lists programs the app can use but this project cannot carry, such as Kismet, the Kiwix reader and the decoder programs, with who makes each, its licence, its size and where it comes from. Nothing is ticked for you. You see the exact commands and say yes before anything runs, and programs that must be built by hand are only described. Open it later from Settings > Features, or with `aiov2_ctl --extras`.
- Squelch: a radio, music or a film stays on under a conversation. It drops while either of you speaks and comes back shortly after. **Radio under the conversation** in Settings > Accessibility > Squelch makes it Quiet, Balanced or Loud. He also allows for how loud the uConsole itself is playing, so a radio is less likely to be taken for you.
- Squelch dances to music. While a station or your own music plays and nothing else needs him, he finds the beat and moves to it: all of him bobs, steps, points and waves his arms, and his face sways, nods and winks. He only sways gently to talk, and stops at once when you speak to him. **Squelch dances to music** in Settings turns it off, and Reduce motion keeps him still.
- Volume: the uConsole's own volume is now in the Media tab, the mini player and the corner of Squelch's face view, with a mute key and the percentage. It moves in steps of five and never goes past 100%. The Media player no longer has a separate level of its own.
- The Now playing tab is a mini player: a rolling title, moving bars, how far through the track is, Previous, Play, Stop, Next, the volume and a key that opens the right tab. It opens when the pointer rests on it and closes after five idle seconds. It shows the SDR's sound too, by its frequency.
- The mini player can be dragged to any edge of the window, or moved with the arrows. It keeps clear of the glowing port marks, the tabs and the status bar, and stays where you put it.

- The assistant on the device is now called Local AI everywhere: the tab, Squelch's choices, Settings and the wiki. Saved tab places and shortcuts carry over.
- Together: a local encyclopedia that works with no network. The places and world moments you open are remembered, the newest 60 of them. **Save to encyclopedia** keeps one for good, and **Look up on Wikipedia** fetches the summary of the open place and saves it. The Kiwix books on the device are searched with it. The Squelch card in Settings says how much it holds, with a **Clear recent** key, and **Delete local data** clears the recent entries too. Saved ones are kept.
- Squelch: you choose what the assistants can read. Every data source on the uConsole, from the battery to saved places, logs and the comms plan, has a switch for Local AI and one for Claude and Codex. The list is in Settings > Accessibility > Squelch, and behind the new **Data** key in his full view.
- Anything private starts off. When an assistant asks for a source that is off, the screen says which one and who is asking, and you answer once, always or no. Local AI asks as well, before it answers, and out loud in a conversation. It asks about one source at most for each question, and not again after a no until the app is restarted.
- Claude and Codex get the nearest town in place of a position, unless you turn on **Exact positions for Claude and Codex**.
- Local AI can answer about the uConsole itself: it gets up to three readings that match the question. They are never passed on to Claude or Codex.
- MCP: new tools `sources`, which describes every source and its switches, `read_source` and `source_switch`. An assistant can turn a source off, but turning one on always asks you.

- Squelch's face is drawn again, closer to anime. His eyes are wedge shaped under a heavy lash, with a big iris in the colour of his mood, a dark pupil and one catchlight. His brows are thick and slant with each mood. His nose is a small dash in place of the button. He blushes in slanted strokes, has a fang in his grin, and a bead of sweat when something has gone wrong.
- Squelch's face view: the keys along the bottom go after five seconds with nothing moving, and his face comes down to the middle of the screen. Moving the trackball or pressing a key brings them back, and the first press only brings them back. With Reduce motion on they go and come at once. The view of all of him keeps its keys.
- The app no longer freezes when an SDR receiver stops answering on USB. It used to wait for the receiver's name until the kernel gave up on it, which could take a minute or more.
- Squelch's plate says when the SDR is not answering, and his mouth follows the radio during a conversation too.
- Squelch has a button nose and a lower mouth in every view. His pupils wander, his eyelids come down properly, his eyes squash and stretch as he reacts, one eyebrow goes up while he talks, and one tooth shows in his grin. All of it stays still with Reduce motion on.
- Squelch's face view: the face fills the screen. His mouth is a waveform between two lips that follows the radio's own sound, the room, or his words. The station is on a plate over his eyes. The brain is dim in a hollow behind them, where the wires end, and lights up now and then.
- Stepping through FM presets: a second quick press goes on from the first instead of landing on the same station.
- The kit test ends with its results in the middle of the window, failures first. One button is filled, the one to press: Close when nothing failed, Prepare report when something did.
- The guided tour and the kit test use depth buttons only when Depth controls is on.
- Squelch: a lone "stop" heard as "it's top" now stops the sound straight away.

- Squelch: "play one of my videos" plays a film from your Videos or Downloads folder. In his view it pops out over him, so he still hears you. "Stop the video" ends it.
- Squelch does both halves of a clear request such as "turn on the SDR and tune to channel 19", with no internet.
- Squelch: hiss from an empty channel is turned right down in a conversation, and any sound the kit plays goes quiet while you speak. A yes said just as he finishes a question is heard properly.
- Squelch: an assistant no longer asks before the rail question, so you are asked once. The spoken question for the SDR is shorter, and so is the answer for a CB channel.
- Squelch's Stop cards go by themselves once what they stop has ended.

- Squelch hears you over a radio. While a conversation is on, the SDR and the Media player turn down, and dip further as you speak. A quiet microphone is brought up by itself. Your chosen volume comes back when you end the conversation.
- Squelch: in a conversation he asks out loud before he switches a power rail, and takes a spoken yes or no. Ask him to tune with the SDR rail off and he offers to switch it on first. He still won't turn the LoRa rail on. With no conversation on, the question is on the screen as before.
- Squelch: Claude and Codex are told when words came through the microphone, so they can work out a misheard one, and stay quiet when it was only the radio.
- Squelch: "play some music", "next track" and "pause" work your own files in the Media tab.
- Squelch: **Just face** in the full view shows only his face, with every port wired into his brain. While a radio plays his mouth shows the frequency and the SDR's waterfall runs behind him.
- Squelch: a **Voice on** key in the chat and the full view turns his voice on and off. A volume of nothing remembered for another program can no longer silence him or the SDR.
- Squelch: Codex works again. Newer versions call their tools in a way that was being stopped.
- The SDR's edge glow follows the sound of a real station or voice, and stays calm for hiss. The other ports glow more strongly the more data goes through them.

- Installer: the percentage on the progress bar stays readable once the bar has filled past it, in every look. (#523)
- Wi-Fi+: on a system that uses sudo-rs, Stop now works without a password. Starting an active run there still needs sudo in a terminal, because sudo-rs doesn't accept the rule it uses. (#18)
- SDR: the optional list of London and South East stations had Radio 2 and Classic FM on the wrong frequencies, and a Talk station that isn't on FM there. It's corrected, with Radio 3, Radio 4, Capital, LBC and Magic added. It's still off until you turn it on. (#524)
- `aiov2_ctl --kit-test` waits longer for an app that has only just opened, and says when it is busy. It used to say the app was out of date.

- Squelch: you can give Claude and Codex an MCP server of your own, by web address or command, in **Settings > Accessibility**. None is added for you. Tools that only read are used freely, and anything else asks on the screen first. (#218)
- Squelch: the words on every key are the same size with the raised buttons. Send, and the keys under him in the full view, were larger.

- Home's Battery tile says Plugged in when the battery is full and the charger is in. It used to say On battery. (#554)

- With a guide or a test's results open, the status line and the edge lights behind it hold still, so the app uses less of the processor.
- The app clears away the small temporary folders an earlier run left in `/tmp` when it was stopped from outside.

- The offer to check something you have just plugged in no longer sits on top of a kit test or its results. It comes back once they are closed.
- LoRaWAN: Stop pressed in the moment while Meshtastic is being paused is now always kept, even if the system command that pauses it swallows the request.
- Room check's Network step now says what it really knows: the devices this uConsole has already talked to, often only the router. A camera on the same network may not be listed. The report says so too.
- Room check and Spectrum occupancy: Stop ends the sweep that is running instead of waiting for it, so starting again no longer blames another screen.
- Taking the dongle from the aircraft card, or going from it to the SDR tab, waits for it to let go. It used to say the radio was still in use.
- LoRaWAN: if a listener is killed outright and another is started straight away, Meshtastic now comes back once the second one ends. It used to stay stopped.
- Web access: turning it off and on again quickly could leave the "off" page being served after the time ran out. It never showed any status. The page now goes when it should.
- Aircraft decoding on a readsb without RTL-SDR support no longer keeps the dongle if the program that started it is killed in its first second.
- Installing a Flipper app sends exactly the bytes whose checksum was checked, even if the file changes in between.
- Switching the USB rail on no longer says the internal card is missing. The card takes just over a second to appear and the check looked straight away.

- The Ops app uses less of the processor while it sits there. It asks `aiov2_ctl` for a status every few seconds, and Python read the whole program afresh each time. The app now keeps a compiled copy in your own cache.

- Power > Readings fills in again on a CM5. The RP1 chip temperature had no row on the page, so every reading after it stayed blank and an error was logged. (#546)

- The doctor, `--fixes`, `--report` and the Updates page answer much sooner with many system updates waiting. Asking `apt` what it would do takes half a minute each time, so the answer is kept until the package lists, the installed packages or its settings change. Anything that installs still asks afresh.

- `aiov2_ctl --meshcore engine status` works, as its help says.

- The amateur radio programs include QSSTV, which turns slow scan television sound into pictures.

- The Tool index lists the LoRaWAN page, and FT8 and SSTV now say how to get them. Nothing in it is marked as not built any more.

- Kit modes say plainly why a mode was not applied: the Ops app has the radios, or something is using the SDR, and what to do about it. (#485)

- `--decode adsb`, scheduled ADS-B decodes and the ADS-B card work on Debian 13, whose `readsb` cannot read the dongle. No service or `sudo` is needed. When `readsb.service` already has the dongle, a timed decode reads its aircraft and says so. (#513)

- Radio silence, Wi-Fi and Bluetooth checks work from a plain Debian login. Its path leaves out the folder that holds `rfkill` and `iw`, so radio silence said it could not read them. (#470)

- With MeshCore on the radio, Home and the other pages show the mesh again, and the Radar page's alerts and ring buttons work.

- If the LoRaWAN listener is killed outright, Meshtastic is started again by itself, unless radio silence is on, the LoRa rail is off or another program has the radio. (#478)

- Web access no longer holds up the window while it makes its certificate, looks for adapters or draws the QR code. (#479)

- Clear measurements in Settings > Power no longer ends in an error, and the old figures go at once.

- `--wardrive` listens to Wi-Fi unless you ask for Bluetooth, as its help says, and `--flock` gives its reasons in plain text.

- The console's bandwidth keys change the sound straight away, and the width is remembered for each mode.

- `aiov2_ctl --record`, `--fm` and `--calibrate` work. They stopped with an error before they reached the receiver. `--fm` also gives the station's name, what it is playing and the signal, and `--calibrate` no longer leaves its working capture in your recordings. (#512)

- The LoRa tab has a **LoRaWAN** page, and there is `aiov2_ctl --lorawan`. It lists the LoRaWAN frames heard nearby: device address, network, counter, port, flags, size and signal. It only receives, and what the frames carry stays encrypted. (#478)
  - One radio hears one channel at one spreading factor at a time, and the page says how thinly it is spread. There are presets for Europe, the US, Australia, Asia, India and Korea.
  - Meshtastic is paused only after you agree, and starts again when you stop.
  - Device identities (DevEUI) show on screen and stay out of saved lists unless you ask for them.

- Squelch can say what the radios are hearing and name the Bluetooth devices or Wi-Fi networks already heard. That stays on the uConsole and is never passed to Claude or Codex. (#218)

- Squelch, Claude and Codex share one list of tools with the same checks. Switching a rail always asks on the screen. Station names and other outside text are marked as information and not instructions, and long results are cut short. (#218)

- A private list on the uConsole records which tools were used, when, and whether each was done or refused. **Delete local data** removes it. (#218)

- Web access: a separate permission, off every time, lets a paired phone switch the GPS, SDR and USB rails with the same warnings as the kit. LoRa stays on the kit, because switching it on starts Meshtastic, which transmits. (#479)

- Web access: the phone page shows the processor's temperature, the radio services and whether GPS has a fix, never the position. Only private network addresses are served, and a Tailscale link if you choose it, mobile data is never offered, and changing the clock can no longer stretch the time limit. (#479)

- The wiki says what to do when holding the power button does not turn a CM5 off. (#553)

- The Bluetooth scan waits and starts again when the internal card resets itself as the scan starts, instead of stopping with "Broken pipe".

- Flipper Zero, from the uConsole:
  - Start the USB-UART Bridge for the Wi-Fi board, copy Marauder logs and captures to your private folder, and see whether the Flipper is charging. (#22, #37)
  - Count the NFC, RFID, infrared and sub-GHz files saved on it, and list the names of one kind when you ask. No file is opened. (#37)
  - Look up a short list of apps in Flipper's own catalogue and install exactly the build you were shown, by checksum. Every install now checks that the app fits your firmware and hardware. (#37)
  - `--marauder scan --json`, and `--marauder recon` for a longer listen on firmware that has it. (#22, #37)
  - The kit test covers charging, saved files and Marauder logs, and can start the bridge to check a Wi-Fi board.

- Every controller function now states its types, with a test to keep it that way, and more file paths use pathlib. Nothing changes in use. (#18)

- **Tools > Room check** walks you through a room: Wi-Fi, Bluetooth, trackers, radio carriers and the network. It ends with a private report of what is worth a look, and why. (#475)

- Bluetooth has a **Trackers** list: item trackers near you, whether each one says it is away from its owner, how long it has stayed, and what to do. It only listens, and it is not proof. (#474)

- Settings > Platform: the iPhone charging and phone tether switches offer to start their service, as the Power page does. Before, they only saved the setting. (#510, #511)

- Bluetooth: with the USB rail off, Home, Shortcuts and the Tool index offer to turn it on, and ask first. (#525)

- Fixed: a tab opened by turning its rail on could fail when the next board reading arrived. (#525)

- `aiov2_ctl --sdrpp-sound` adds the sound output SDR++ lacks on Debian 13, and the app offers it when SDR++ gets the dongle. It keeps a copy of your SDR++ settings. (#549)

- `aiov2_ctl --ethernet-port` switches a CM5's Ethernet back on where an image has it off. It shows the change first, keeps a backup and can be undone. LOCOSP found the cause and the fix, and Rex found the mistake in the image. (#542)

- `--doctor` says which sockets are USB 3 when a USB 3 device runs slowly. It no longer warns about the AIO's own Wi-Fi card, whose rail is USB 2 only. (#543)

- Settings > Power has the CM5 fan curve, and Home shows the RP1 chip's temperature beside the processor's. (#546)

- ADS-B works with Debian 13's own `readsb`. Debian builds it without RTL-SDR support, so it could never open the dongle and stopped at once. A small service now reads the dongle for it, and starts and stops with it. It is only set up where it is needed, and your `/etc/default/readsb` is not changed. (#549)

- The SDR rail is no longer power cycled when `readsb` stops for a reason that is not the dongle, such as a bad option. (#549)

- `aiov2_ctl --sdr-owner adsb --yes` waits until aircraft data is being written before it says ADS-B has the dongle, and says what is wrong if it is not. `--doctor` and `--rail-check` say when `readsb` cannot read the dongle, with the command that fixes it. (#549)

- Drones that broadcast Remote ID over Wi-Fi now show too, in a new **Drones** list in Wi-Fi Survey, beside the Bluetooth ones and on the map. `aiov2_ctl --remote-id --wifi` does the same in a terminal. It only listens. (#452)

- Wardrive logs fill in the RCOIs and MfgrId columns when a Passpoint network or a Bluetooth device really sent them. (#500)

- The Flock camera watch saves where a possible camera was heard, in a private file, while the watch is on and the GPS has a fix. **Flock sightings** on the Map tab shows them. It is off by default, and you can delete them there, in Files or with Delete local data. (#471)

- Choosing a wardrive or Bluetooth log in Files shows the nearest town to where it started, with no network, while Together is on. (#557)

- The Sub-GHz survey card has a **Start** button that works, a choice of frequency, and a verdict of fixed or rolling code judged over several presses. A button held down on a rolling code remote is not called fixed. **Save report** writes a CSV with no codes or serial numbers in it. From a terminal: `aiov2_ctl --decode subghz-survey --presses 3 --report walk.csv`. (#503)

- The garage and gate remotes card now names Security+ 1.0 remotes as well as KeeLoq. It only receives, and says plainly which kinds it cannot read. (#504)

- Scheduled captures can run a decoder, such as AIS, NAVTEX or a DAB scan, at a set time and save its readings. (#480)

- The installer has an **Open windows** group. It adds wlrctl, the small program the Windows tab needs on the uConsole's desktop. (#539)

- Library: searching a Kiwix book now finds an article whose title is a single word, such as Dipole. The search library left those out. (#537)

- You can now tell the battery gauge how big your cells are. Enter the capacity of one cell and how many there are in **Settings > Power > Battery size**, or run `aiov2_ctl --battery-size 3500 x2`. It shows the exact line for `config.txt`, keeps a backup, and writes it only when you say yes. It can take it out again. Charging and the cut-off voltage are never changed. (#545)

- I've added a guided calibration for the battery gauge, in the same place and as `aiov2_ctl --battery-calibrate`. It runs the battery down while the uConsole is working, because leaving it idle has failed for people. You can stop it at any time. (#545)

- I've added 4G through a USB modem. `aiov2_ctl --modem` shows the modem, its network and its signal. `--modem setup` with your provider's APN makes the connection, and `--modem up` and `--modem down` use it. Nothing connects by itself unless you ask for that with `--auto`, and Wi-Fi stays first when both are up. The Network page has a card for it with a **Connect** button. I do not own a modem, so this has not been tried on a real one: please tell me how it goes on issue 548. (#548)

- The ClockworkPi 4G card is refused, and the app says why: switching it on uses pins that the AIO v2 needs for its LoRa radio. Use a USB modem with an AIO fitted. (#548)

- Wi-Fi+: **HARD KILL** now checks that every tool has really stopped and that the radio is back in managed mode before it says so. If it cannot confirm that, it says **STOP NOT CONFIRMED** and nothing else can be started until a stop works. Closing the app no longer cuts the stop short. (#295)

- Wi-Fi+: a tool that fails to start or crashes no longer leaves the page stuck. The run log now records refusals and the clean-up, and you are told if it cannot be written. (#297)

- The kit test now covers what you plug in. **Settings > Debug > Test the kit** has a check each for a Flipper, an iPhone or iPad, an Android phone, and other devices such as drives, microphones, cameras, network adapters, serial boards, gamepads, keyboards and mice. `aiov2_ctl --kit-test flipper` does the same, and `iphone`, `android` and `devices` work too. They only read: nothing is paired, mounted, written or sent.

- The first time you plug in a kind of device, the app offers to test it. It asks once for each kind, and you can switch it off in **Settings > Notifications**.

- **Squelch** has a full-screen view. He is drawn in your theme like the panels on Home, with a wire to every glowing port, and pixels run along a wire when something moves through that port. He listens, thinks and talks with his lips in time with the words. Press **Face** to see him alone and **Chat** to bring the words back.

- I've added conversations. Press **Conversation** and just talk: Squelch waits for a gap, answers, and stops when you talk over him. Say more while he is thinking and he takes both together. The screen shows when the microphone is on, and it goes off by itself after two quiet minutes.

- The message box has a microphone key. It puts your words in the box for you to check, and sends nothing.

- Squelch has a calmer, louder voice of his own, with sliders for volume, pitch, speed, tone and expression in **Settings > Accessibility**. You can also write him some guidance there.

- If the assistant you choose is not set up, Squelch says so and offers to take you to the right place, whether that is the local model, Claude or Codex.

- Squelch remembers the last couple of things you said, so "what about on a boat?" makes sense. He no longer guesses at the weather, the time or a reading, and he tells you the battery level.

- Short speech is turned into text in about half the time.

- I've added a **Local AI model** to the installer and to **Settings > Features**. It downloads Qwen2.5 1.5B and builds its engine on the uConsole, so Squelch and Local chat can answer offline with no account.

- Squelch understands ordinary requests much better on the local model, and answers in a second or three once it has loaded. It keeps the model ready for three minutes, then gives the memory back.

- Every download of 100 MB or more now asks a second question of its own, with its size. Several big ones ask one at a time, and saying no leaves only that one out. `--yes` no longer agrees to a big extra for you: name it with `--allow-download`.

- Kit tests now ask who does the pressing. **Do it for me** runs every step while you watch. **Guide me** says what to press, waits for you and can take over any step (#556).

- I've added **Squelch**, a small pixel face you can talk to. Turn it on in **Settings > Accessibility**, then press the face at the top right. It can open tabs, play internet radio, and tune the SDR or a CB channel, and a small card slides out from that radio's glow. Common requests work offline. Anything else can go to a local model or Claude, and it says so before anything leaves the uConsole. It asks before switching a rail and it cannot transmit.

- I've made Claude Code and Codex easy to add. The **AI Console** tab installs them, signs you in and starts them, and web links in both terminals can be opened from the app.

- I've fixed the installer pushing its buttons off the bottom of the screen when a lot is ticked. The buttons stay put and long text scrolls in its own panel.
- I've added tools that let an assistant use the open app: open tabs, find and play internet radio stations, tune the SDR or a CB channel, and stop them again. It has to ask on the screen before it switches a power rail, and it can never transmit. The [agent guide](docs/agent-guide.md) lists them.

- I've added dictation. Press **F7** in the app, speak and press it again: the words go where the cursor is, including the terminal and the AI Console, and it never presses Enter. `aiov2_ctl --dictate` does the same in any other window. Speech is turned into text on the uConsole and the recording is deleted straight away.

- A small pixel face shows while the uConsole is talking or listening.

- I've added a robotic voice that reads kit tests aloud: each check, what it is doing and its result. Turn it on in **Settings > Accessibility**, or choose for one test in **Debug** or with `aiov2_ctl --kit-test all --speak` or `--quiet`. It works offline and needs **Spoken voice** from the installer.

- I've fixed `aiov2_ctl --app restart` from the installed command and over SSH. It finds the app and its desktop, and leaves the app open when it cannot start it again.

- I've stopped the results of a finished kit test blocking the next one (#556).

- to.gether.earth takes signals now, so **Send a signal** in the Together tab works. The wiki page says so (#557).

- I've added an optional **Together** tab for my site to.gether.earth: look up a place, compare two, see world moments, and find radio stations and KiwiSDR receivers near a place. The Map tab can show who is on Together now and Home can show the latest moment. It is off by default. Your position is sent only when you press Find me, rounded to about a kilometre. You can also choose to send counts of what your uConsole hears, behind a separate switch that shows exactly what goes. My site is not taking those yet, and the tab says so. The nearest town, the night sky and a globe with day and night work with no network, and the globe is a screensaver too. The nearest place also shows on the GPS page, for a saved waypoint and on recorded walks. The kit test checks every part of the tab (#557).

- I've added **Steady GPS** to the installer, off by default. It fixes `gpsd` at the receiver's speed, so the GPS is heard straight after its rail comes on (#541).

- I've added a choice of which program gets the SDR dongle: the app, ADS-B, AIS or SDR++. It says what it would stop and asks first (#549).

- I've added a Keyboard page to Settings. It shows which firmware the keyboard has, a guide to its keys, and how to recover one stuck in update mode (#550).

- I've added an optional installer group of amateur radio programs, and a button to copy my grid square from GPS (#551).

- I've added **Covered ground** to the Map tab. It shades where my saved wardrive logs and GPS tracks have been and says how much of the area in view that is. It is off by default and nothing leaves the uConsole. The idea came from Baph0Mau5's Rune (#552).

- I've added a light sleep, off by default: the screen goes off and the processor drops to its lowest speed until a short press of the power key puts everything back. Radios, rails and programs keep running. Use `aiov2_ctl --light-sleep` or Settings > Power. The idea comes from uConsole-sleep by paragonnov (#547).

- I've added an ASCII reef to the screensavers: a fish that lives in an anemone, a crab, a jellyfish, weed and bubbles, all drawn in text characters in the theme's colours. It follows the look of ASCII Reef by a0s (#540).

- I've stopped the console using expired GPS fixes for distance and bearing or saving them in telemetry exports. A 2D fix no longer supplies a height to the export (#245).

- I've stopped invalid GPS coordinates enabling position actions. The panel now drops malformed readings without losing a usable fix and distinguishes a broken satellite list from a report of zero satellites (#245).

- I've kept links with encoded spaces in IGA when selected. If IGA rejects a link or fails to launch, the app reports the failure without passing the address to another browser (#109).

- I've stopped the Steam Link log check reporting a decoder fallback across separate attempts after a cancellation, connection failure or client exit (#519).

- I've kept usable GPS readings in the field log when a receiver sends malformed data. The log now warns when it cannot save an event as valid JSON (#304).

- I now reject duplicate MQTT settings, filter malformed measurements before Home Assistant discovery and require a current GPS fix as well as permission to share coordinates (#465).

- I now report incomplete transcript searches while keeping valid matches. Invalid speech timestamps can no longer overwrite existing notes during transcription (#491).

- I now close web access if I cannot confirm the adapter selection was saved. Retry save keeps access closed until you explicitly turn it back on (#479).

- I now show how many damaged passes I skipped when reopening an occupancy recording and limit memory used by broken lines (#489).

- I've switched tray autostart and the installer's per-user shortcut and feature checks to pathlib. Inaccessible folders still leave those markers unconfirmed (#18).

- I've added type hints for the installer journal, result records and pending update checks without changing the saved format (#18).

- I keep scheduled recordings tied to their saved path and stop time even when another panel edits the schedule during startup. I warn if the schedule disappears or the recording cannot be confirmed (#480).

- I recheck all selected Local chat readings after confirmation. Changed or unavailable readings cancel the send and keep the draft (#218).

- I added explicit saves for radiosonde weather readings and a Meteor-M picture index in Files > Notes. I reuse the Spectral-based decoder and file code credited to Stephen Paul (#466).

- I've made Flipper USB permissions optional on fresh installs. The picker offers them when the device is present and ordinary updates keep existing choices (#39).

- I've made the installer verify cached wiki pictures against their checksums when it reports what needs repair. It also reports a failed directory sync when saving a download (#246).

- I keep Local chat from reusing earlier messages when a replacement model has the same filename. I check the selected file again before loading it (#218).

- I've stopped the running console overwriting newer preferences when I change its layout or save radio settings. These edits now keep unrelated settings and report unconfirmed console saves (#304).

- I keep transcript searches read-only even if saved text disappears after you select a recording. Media flags older or empty text for review (#491).

- I've stopped an older Favourites view overwriting places saved elsewhere. The panel now reports unconfirmed edits and changing radio presets keeps places in the same group (#304).

- I separated the IGA tab and standalone history controls in Settings and show the saved value if a browser preference cannot be confirmed (#109).

- I discard late DAB text, signal reports and errors from an earlier station. A delayed metadata response can no longer restart audio after the decoder exits (#456).

- I now check Chrony again after applying GPS time settings. The GPS tab clears the clock reading after a minute so an old offset cannot pass for a live measurement (#467).

- I keep the unfinished install record when a selection leaves out previously recorded features. I point to the repair preview so skipped work can be checked before resuming (#246).

- I've moved power supply discovery to pathlib and added types for absent batteries, unavailable readings and unknown charger states (#18).

- I typed the GPIO and USB rail code and made service exit handling explicit, keeping unknown readings separate from measured levels (#18).

- I've added type hints to the controller's command line and service checks, including separate states for an invalid boot preference and an unavailable service reading (#18).

- I've fixed boot preferences so that “off” and “false” no longer count as on. Invalid Meshtastic settings are flagged and the installer reports failures to disable newly added services (#18).

- I reject speech comparisons if either model or the prepared audio changes during timing. I report missing models and failed runs without printing speech from tool errors (#491).

- I've stopped old GPS speed, course and time readings lingering after a lost fix. The satellite display now distinguishes a missing sky report from a receiver seeing zero satellites (#245, #473).

- I hide empty and unreadable files in Local chat and check again before loading a model (#218).

- I've stopped a connected peripheral's battery or USB supply being mistaken for the uConsole's own power source. The controller also skips batteries reported absent (#11).

- I restore the previous Meshtastic repository key and source if publishing the pair fails. I report any incomplete rollback and leave the legacy files in place (#18).

- I've stopped the SDR watchdog cycling the rail on missing or malformed readsb statistics. It still acts on valid stale reports, zero samples or a logged tuner failure. I've also linked p35h0z to the petardenev name in Credits (#16).

- I bounded the console status and username checks so a stalled command cannot block the console indefinitely. Password prompts and package installs keep their existing behaviour (#18).

- I've made firmware GPIO retries confirm that the original backup reached disk before changing the boot file. If cleanup fails I keep the boot unit, controller and install record available for another attempt (#8, #12).

- I stopped Favourites replacing damaged presets with defaults on opening. I keep a private recovery copy and preserve damaged bytes before saving edits (#304).

- I've added the relearning notice to the presence scope when the kit moves. The scope reuses unchanged marks and dial geometry, and clears the sweep when presentation pauses (#508).

- I've added **Fetch Meteor orbits** to Satellites. It checks the orbits before replacing the saved copy and predicts passes with SGP4. Thanks to Stephen Paul for Spectral's weather satellite code (#466).

- I added `--decode --check-tools` to list the executables available for headless decoders without starting a receiver (#513).

- I've fixed the Wi-Fi hint missing native Steam Link when its process is called shell. Ops checks the executable so unrelated shells do not trigger it (#519).

- I've added an optional decoder log summary to the Steam check. It flags software decoding after a V4L2 failure without printing private log details (#519).

- I've stopped Settings reporting a successful update when only the controller copy finished. Failed and interrupted jobs now take precedence over an earlier success record (#246).

- I've included the tuning and display settings in copied waterfall FPS reports. The check rejects mismatched I/Q sample rates and cancels if counters reset (#451).

- I've made antenna A/B headings unambiguous for similar names, included stations exactly half a channel apart and withheld floor differences when fixed gain is unknown. The guide rechecks names before saving (#488).

- I added the exact local release to Settings > Features and the problem report. I show the checkout and controller fingerprint separately when a release cannot be confirmed.

- I've kept the Wiki picture download counts visible after a failed update. Retrying checks the cached pictures and reuses only those that match, even when an old picture has the same size.

- I've fixed R renaming a selected sensor when the main window also uses R for Refresh. Long readings now wrap in the history pane, which keeps its scroll position as readings age. The decoder card shows its active band (#455).

- I corrected the Debug logging defaults and deletion warning, documented the local model check and made the report preview save privately even when replacing a file.

- I've added a warning to updates and --doctor when older Meshtastic APT files remain. The check leaves package sources and trusted keys alone (#16).

- I've aligned the return compass with the GPS page's five-second fix limit. A dropped fix now shows the last known position and malformed coordinates cannot produce an arrow or a saved start (#473).

- I've made the Store show installed apps before slow catalogue checks finish. You can still open Steam Link while it checks (#519).

- I've fixed the SDR chart losing its arrow keys to page navigation and made the key guide fit the uConsole screen. Clicks through the guide and empty channel lists no longer cause unexpected retunes (#247).

- I added Check local models under Settings > Debug so I can check the offline transcription and chat requirements without loading a model or opening a recording (#491, #218).

- I made every visible tab searchable by name in Ctrl+K, including Apps beyond the first nine. Number keys still open tabs 1 to 9.

- I've stopped closed Ops windows handling input for the next window. Cancelling an exit keeps the controls active (#17).

- I added the controller version and fingerprint to problem reports and linked saved crashes to the app session that logged them. I keep field readings out of the report.

- I can bind NTP to one reviewed adapter in GPS and compare the file on disk
  with my next selection. CLI clock updates preserve existing client rules (#467).

- I now choose direct PPS only after verifying the GPS pulse source. The GPS
  tab and CLI show uncertain synchronisation and failed clock changes (#467).

- I added a confirmed mild alert for my own connected, paired and trusted trackers with standard Immediate Alert support. I log the result and respect radio silence. Thanks to Stephen Paul for the idea in Spectral (#474).

- I've excluded peripheral batteries and absent packs from the kit's iPhone charging rule (#510). I've also reset missed pings when the tether changes and kept the radio quiet even if the silence marker contains a number (#511).

- I've connected the phone battery card to controller status. Unknown rails no longer appear switched off (#479).

- I've put AppIndicator guidance in the GNOME fallback window and preserved custom PyGPSClient paths so that adding apps no longer moves the virtual environment ahead of system Python (#17).

- I now keep the previous IGA launcher intact if its replacement fails before
  the swap. A failed first launcher install switches the new tab back off, and
  repairing a missing start-menu entry shows what changed (#109).

- I now keep the last good preferences file when a settings group is damaged. I still load the readable groups and keep a copy of the damaged file for review (#304).

- I now load long occupancy recordings one pass at a time, skip damaged rows and only show a position for a cell with a reading (#489).

- I've stopped the return compass using an old heading after a pause and hidden the arrow at the target (#473).

- I've added a local timing comparison for the tiny and base whisper.cpp
  models (#491). It uses the same audio for both runs and leaves saved
  transcripts alone.

- I can preview battery, charger, board rail and radio states in Local chat.
  I approve each reading for one question and can cancel before sending (#218).

- I now stop an upgrade if its rollback copy or progress journal cannot be
  synced. I also check the controller syntax and configuration format before
  restoring a previous copy (#246, #304).

- I have made the command-line MQTT bridge use the same battery and rail checks as the desktop so I only share known rail states and valid readings with Home Assistant (#465, #516).

- I've added an optional setup action to Kit modes in Settings, the tray and the CLI. I can review and confirm the rail, service or Battery profile changes before applying a layout. Ordinary layout selection still changes tabs only (#485).

- I've added a separate permission on the kit for paired, signed-in HTTPS
  browsers to save Reduce motion and Edge glow (#479). Permission resets
  when access closes. Thanks to Stephen Paul for Spectral's Web Access.

- I can compare waterfall FPS before and during I/Q recording from the SDR
  chart menu. I see skipped paints separately from dropped recording bytes (#451).

- I've made missing or blocked sudo report a failed exit without a traceback. I've checked the no-tray launcher and the permission checks for system changes (#17).

- I've stopped late DAB slideshow pictures from appearing after a retune
  or when the station withdraws its slide (#456). A logo appears only if
  the broadcaster includes it in the slideshow.

- I've added a one-off LoRa notice for when I plan to switch on radio silence. I confirm my private kit channel and the exact message first. Switching on silence never sends a notice (#487).

- I've switched the shared controller and configuration code to typed paths.
  I tested firmware links and config recovery in temporary folders (#18).

- I've moved the remaining controller commands to subprocess.run. I kept the
  existing time limits, exit codes and handling of command output (#18).

- I've added a separate option to prefer the uConsole layout when Steam Link has different face buttons saved. It starts off and leaves the saved mapping alone (#519).

- I've taught the Steam check to distinguish a Raspberry Pi downloader from an installed client and flag different saved face buttons without changing the controller layout (#519).

- I've added a read-only Steam check for the uConsole joystick, Apps launchers, mapping preferences and Wi-Fi hint. It runs without starting a client (#519).

- I've added codec, sample rate and channel details to the Auracast list
  when the supplied broadcast report includes a complete BASE (#490).
  The scan stays passive. Thanks to Stephen Paul for Spectral's Bluetooth work.

- I've added the latest speed measurement to the Network report. I can save it on its own without a scan. The report leaves out the test server and download address (#476).

- I've fixed Apps showing an installed Steam or Steam Link Flatpak as unavailable when the catalogue cannot be reached (#519).

- I've extended the optional uConsole gamepad mapping to Steam and Steam Link Flatpak desktop launches from Apps. Existing launch arguments and sandbox permissions stay unchanged (#519).

- I can refresh the offline model list and save my preferred local chat model.
  If it goes missing, I choose a replacement before sending a question (#218).

- I've moved command selection into argparse and kept the exact arguments passed to each delegated tool (#13).

- I have tied the I/Q replay timer to its dialog so queued updates cannot outlive playback (#451).

- I now release the DAB receiver before reporting that playback has stopped.

- I've added a Web access countdown and close button across the Ops app.
  Closing the app ends its access window. Phone users can jump between
  status sections without changing anything on the kit (#479). Thanks
  to Stephen Paul for Spectral's web access work.

- I've added four editable tab layouts in Settings > Kit modes, the tray
  and `--mode` (#485). They show setup suggestions and keep rails and
  services unchanged. Use `--mode off` to restore your usual tab order.

- I've connected the Meteor-M, ACARS, VDL2, RS41 and pager cards to the
  shared receiver lock (#466). SatDump writes to the satellite pictures
  folder. Thanks to Vileer and Hacker Gadgets for the controller and
  Stephen Paul for the Spectral decoder work.

- I've hidden absent companions from the tray and tool index and added
  optional local sound and light alerts for an attached Flipper (#39).
  Alerts are off by default and carry no message text.

- I've kept unavailable CSI sources visible in Sense with a disabled entry
  and the board check result. A missing explanation still blocks selection
  (#499). Thanks to Stephen Paul for the Spectral motion work.

- I've added an offline-buildable Python distribution with the standalone
  controller, its source modules and assets, the Ops app and console, fonts
  and IGA. The optional setup command keeps desktop files in the user's
  account. The wheel carries the credits for Vileer / Hacker Gadgets and
  Stephen Paul's Spectral.

- I've added an optional RF summary to saved places in Favourites. After two
  visits I compare fresh Wi-Fi, Bluetooth and SDR readings on arrival and
  show changes in Notifications. Forget RF removes the summary (#484).

- I've connected the 406 MHz recording reader from Stephen Paul's Spectral
  to the watch list. I've labelled recorded signals separately from live
  emergencies and filtered tests, cancellations and failed checks (#502).

- I've set Python 3.11 as the minimum and kept the existing JSON settings
  and rail names. The app installer now uses apt-get and a deb822 Meshtastic
  source with its own signing key. I've also tightened the boot service (#18).

- I've reviewed the community changes from phutur1st, j1n6 and petardenev.
  Recovery now checks the SDR rail and receiver before cycling power, EEPROM
  edits reject ambiguous output and the tray lets Qt choose its display (#16).

- I've split the controller into Python modules and install assets. The build
  still produces one standalone script. The parser checks command arguments
  before hardware access and reports GPIO and service timeouts (#13).

- I've added system board selection, discovery of USB chargers and a live
  under-voltage check before restoring a measured rail. The revised board
  still needs a confirmed pinout (#11).

- I've added an opt-in firmware GPIO sync for the v2 board. It checks for
  conflicting settings, keeps the original backup and removes its own block
  on uninstall (#8).

- I've added optional watch and tracker alerts between kits on a private
  Meshtastic channel. Sharing is off by default. I block it when the radio
  silence state is present or cannot be checked (#487).

- I've integrated Stephen Paul's Spectral iPhone Bluetooth tether keeper with
  the Net tab. It yields during Bluetooth scans and radio silence, and backs
  off differently when the phone is absent or refuses a connection (#511).

- I've brought Stephen Paul's Spectral USB charging control to Power and
  `--phone-charge status|on|off|auto`. The optional aiov2-phone-charge.service
  applies the battery threshold once enabled and selected in Power (#510).

- I've made the LoRa composer recover when a send result is uncertain.
  It keeps the draft and never resends the message automatically (#245).

- I've added a passphrase vault to Files using age. I've made the app check
  the encrypted copy before removing the original and stop closing if it
  cannot save changes. File names remain visible while locked (#481).

- I've added offline transcription and transcript search to Media with whisper.cpp. Run
  `python -m ops_agent.transcribe FILE.wav` and the text lands beside the
  recording as a .txt with timestamps, then `--search WORDS` finds the moment
  in any recording. It wants whisper-cli and a tiny.en or base.en model, and
  tells you how to get them if they're missing. I've still to time it on the
  uConsole itself.

- I've added timed I/Q and audio captures from SDR and Satellites. The app
  reports missed and interrupted recordings separately from completed ones (#480).

- I've added HFDL frequency presets, flight messages and the time of the
  last position fix to the decoder card (#460).

- I've added 518 and 490 kHz channel selection to the NAVTEX card, with the
  upconverter setting and full messages grouped by station and subject (#458).

- I've added station playback to the DAB card. With welle-cli and mpg123,
  ffplay or mpv installed, I can see the station text and slideshow when
  broadcast. With welle-cli alone, playback uses the direct audio output.
- I've added a guided antenna A/B test to SDR. Right-click ANT or enter
  `test ab` to measure the same stations twice and save each antenna's readings (#488).

- I have added long-term spectrum occupancy. Leave the SDR sweeping a band
  (airband, PMR446, marine, 433 or 868 MHz and a few more) for hours and get a
  heatmap of what was busy and when, with a position for each pass that had
  a live GPS fix. It drives rtl_power the way Stephen Paul's Spectral does, keeps each pass
  to a byte per column so a long run stays small, and lists the busiest
  channels. Open a saved session and use the arrow keys to inspect each cell.
- I've added a band plan editor under Settings > SDR. Saving updates the waterfall strip
  and jump list immediately. Invalid edits leave the previous plan in place (#463).

- I've added a Sensors screen to Decoders with the latest rtl_433 readings,
  recent history and charts. Press R to rename a device or P to pin it.
  Thanks to Stephen Paul for the Sensors work in Spectral (MIT).
- I've adapted Stephen Paul's Spectral motion checks to pause room readings
  while the kit is moving and relearn each link once it settles (#498).

- I've added a sweep to the Sense presence scope, adapted from Stephen Paul's
  Spectral. The scope groups existing Wi-Fi and Bluetooth readings by signal
  strength and shows no device names or addresses. The angle is only for layout.

- I've connected steady Bluetooth beacons to Stephen Paul's Spectral motion
  analysis using the existing Bluetooth scan. Sense drops links that look carried (#497).

- I've connected Stephen Paul's Spectral level-shift test to the presence indicator.
  A sustained signal change can now register without a burst of movement (#496).

- I've added Auracast announcements to Bluetooth. The list shows the broadcast
  name and ID, encryption status, quality, programme and language when announced.
  It uses the passive scan and does not play audio (#490).

- I've connected Stephen Paul's Spectral field notes to the Files tab. Notes
  follow renamed captures. Files asks before deleting both and explains the
  limits of overwriting data on flash storage (#506).

- I've connected the Tool index to the app's tabs, decoder cards, Platform switches
  and installer features. Help can pass a search to the index, which keeps familiar
  names and the reasons for exclusions from Stephen Paul's Spectral (#482).

- I've added NTP client network selection under GPS time discipline. Pick the
  adapters, then review their networks before applying the chrony settings.
  If an address changes before Apply, I'll ask you to refresh and check again.
- I've added saved map tiles behind Everything walks using the same cache
  as aircraft, ships and APRS. Walk playback stays offline. Thanks to Stephen
  Paul for the Spectral tile cache (MIT).
- I've tightened signed updates to check both the release tag and commit on stable
  and beta. I've also added firmware GPIO preview and removal, power supply
  discovery and undervoltage reports. Boot rail edits now reject malformed settings.

- I've added `--version` to show the controller's development version and SHA-256
  fingerprint. Stable and beta updates and channel switches now prefer the latest
  matching release tag and follow the branch tip until one exists.

- The Satellites tab now follows the Doppler shift during a pass. Pick an FM bird or
  the ISS, press Tune and I keep the SDR on the downlink as the satellite comes over
  and drops away, with Offset keys (or [ and ]) for a manual nudge in 500 Hz steps
  and 0 to clear it. Before the pass starts it sits on the frequency expected at AOS.
  Following pauses for manual and scheduled recordings.

- I've put a large fox hunt meter over the waterfall, with peak hold and a
  heading from GPS movement. The meter works with Listen off. The VOR decoder
  and fox hunt are adapted from Stephen Paul's Spectral.
- The Radio tab is restyled as a classic receiver (a tuning dial and needle, a
  big frequency readout, a stereo light and RDS name, presets and seek), so it is
  clearly its own thing next to the SDR tab.
- A new Depth controls toggle in Settings > Display gives whichever theme you
  are on raised keys that press in, drawn in that theme's own colours: the Pixel
  theme gets stepped pixel keys, Orbiter and Cyber smooth vector and soft keys,
  and Terminal a wired outline. It layers on top of the theme rather than being
  a theme of its own, and is off by default.
- I've added 36, 28 and 24-bit IEEE maker lookup to the controller and
  the list date to Doctor. Thanks to Stephen Paul for Spectral's lookup
  and register builder (MIT).
- Optional thocky click sounds for buttons and toggles, with an on/off switch in
  Settings; off by default.
- The Home battery gauge is about a third wider with more cells, and the bottom
  bar reads TERMINAL in full; with Depth controls on, that bar uses depth keys.
- Context-sensitive footer hints that reflect the focused control, and a global
  radio readout in the header that shows the live operation across tabs.
- Live feature tiles on Home that summarise what is running and jump to that tab.
- Collapsible, logical sidebars on the Map, Mesh and tool-index pages, plus a
  satellite/standard view toggle on the Map and skin-matched styling.
- Switching skin is now graceful: it shows a brief "Switching skin" overlay,
  recolours the page you are on first and the rest as you reach them, and no
  longer locks up the window while it works.

Meshing and tidy-up so the new work sits with the rest of the app, not beside it:

- One sensing system: CSI, presence and motion now live in the Wi-Fi > Sense
  page with the existing Wi-Fi motion, not as separate pieces.
- One saved-items store: SDR stations, the Radio presets and the Favourites tab
  all share a single store (old files migrate in), with places for GPS and Map.
- One wardrive logger behind the Wi-Fi survey; one shared capture catalogue for
  Files and Media; the Bluetooth names and advert decode now run in the main
  Bluetooth scan; the Map and Offline maps share one download control.
- The Decoders tab is now operational: start and stop each receiver and watch the
  decoded lines, with SAME added and a receive-only sub-GHz and remotes section.
- The passive traffic monitor has a home on the Network tab, iPhone charging and
  the tether keeper on the Power tab, and the MQTT bridge shows its status there.
- The Tool index now points to where each tool really lives, and the Transmit,
  Tool index and Decoders cards share one skin-aware card so both skins match.
- The CLI commands share one help and error style, with --help on every one.

New:

- A Credits panel beside Help: press Play for rolling, film-style credits in the
  pixel font with a little tune, crediting everyone whose installed modules are
  present (me, Stephen Paul for the Spectral parts, Vileer from Hacker Gadgets for
  the hardware, Hacker Gadgets and the past GitHub contributors).
- I've added an optional uConsole D-pad and face button mapping for Steam Link
  and Proton games launched from Apps. Switch it on in Settings > Platform.
- A Steam Link hint: when streaming is running and the stronger USB-rail Wi-Fi is
  off, the app offers to power it for a smoother picture. Off by default; it only
  offers, never switches a rail itself.

Command line access to the new tools, for headless and over-SSH use, every one
reusing the same tested backend as the app:

- `--decode <kind> [--seconds N] [--json]` for sensors, AIS, APRS, ADS-B, RDS,
  VOR, fox hunt, NAVTEX, HFDL, DAB, TETRA, SAME, EPIRB, Morse, P25, DMR and the
  sub-GHz survey. Receive and classify only. (tetra, dmr and fox hunt need a
  capture step and report that plainly for now.)
- `--record`, `--calibrate` and `--fm` for the SDR.
- `--satpasses`, `--tiles` and `--gps-time` for location and time.
- I've added foreground Web Access, MQTT and receive-only MeshCore controls for SSH.
  A second terminal can check or stop the session. MQTT sources start disabled.
- `--transmit <mode>` through the one audited txguard gate, dry run by default; a
  real send needs an explicit flag, a callsign on amateur bands, and passes the
  radio lock and the time, byte, sample-rate and band-edge caps.
- `--csi`, `--wardrive`, `--traffic`, `--ble-adv`, `--remote-id` and `--flock`
  for the sensing tools. Authorised use only.

Notifications are now contextual:

- The "Turn on safe shutdown?" prompt only appears at or below 25% battery while
  discharging, and withdraws itself once the pack recovers above 25% or safe
  shutdown is switched on. Tap the battery block on the Home screen to toggle
  safe shutdown in the usual switch style; the Home toggle, the Settings toggle
  and the guard now share one state.
- Repeating notices are deduped per thing they are about (a Flock camera, a
  Bluetooth tracker, a Wi-Fi or mesh event), and state warnings (the field log,
  a varying Wi-Fi signal, GPS fix changes) are raised once per change rather than
  every tick.

A large wave of radio and sensing tools, brought up to parity with (and in places
past) Spectral by Stephen Paul, reused with his blessing under the MIT licence.
See [CREDITS.md](CREDITS.md) for the full attribution.

New tabs, all opt-in from Settings and off by default so nothing changes until
you switch them on:

- Radio: a retro FM tuner over the shared receiver, with tuning, seek, presets,
  the stereo light and the RDS station name.
- Decoders: a card per decoder (433 and 868 MHz sensors, AIS ships, APRS, ADS-B
  aircraft, weather satellites, ACARS, VDL Mode 2, radiosondes, pagers, HFDL,
  NAVTEX, DAB radio, EPIRB beacons, TETRA, P25 and DMR), each showing whether its
  tool is installed.
- Transmit: a single gated, audited transmit path (radio lock, time and byte
  caps, an audit log, refuse before the radio, dry run, a callsign gate on ham
  bands, UK and Europe defaults). Off by default; receive is unaffected.
- Satellites: upcoming passes with tune to pass through the shared receiver.
- Favourites and Files: saved frequencies, channels and places, and saved
  captures and notes.
- Offline maps: download map tiles for offline use into the cache the Map tab
  reads, with coverage, size and a cancellable download.
- Web access: reach the uConsole from a phone browser on the local network. The
  tab shows the URL to type in and a single six-digit pairing code, and a paired
  phone then enters the kit password before it sees any status. Fails closed and
  never listens unless enabled.
- Tool index: a searchable index of every tool and tab with its purpose.

In existing tabs: I/Q and audio recording with a recordings list; RDS, VOR and
fox hunt readouts on the SDR tab; a one-shot ppm calibration; a MeshCore engine
choice in the LoRa tab (sending stays gated and off); a GPS time readout and
apply on the GPS tab; MQTT broker fields; and optional alert tones on watch-list
and Flock hits.

- Spectral mode: a skin choice in Settings > Display (Pixel plus the
  Spectral-style Orbiter, Cyber and Terminal looks), switching live with the tabs
  kept at the top. The look is Stephen's design, credited in the app.
- The field and debug log now defaults on for the beta channel and off for
  stable, until you choose; your own toggle always wins.
- I now use the existing receiver backends from `--decode` over SSH, including
  Stephen Paul’s Spectral work (MIT). DMR reports public sync patterns only.
- I've connected the Bluetooth advert hints to raw scan reports using Stephen Paul's
  Spectral decoder (MIT). I keep the eight most recent distinct packets per device
  during the scan and recognise 16, 32 and 128 bit service data. Only public
  fields are interpreted.
- The DMR burst classifier is a clean-room build from the public ETSI specs,
  receive and classify only, and never exposes encrypted voice.

- Restore the previous Wiki article's scroll position and clear its search highlight when Find is cleared.
- Reduce background polling for the taskbar, mini-player and keyboard focus ring.
- Keep Mandelbrot dismissible if its fallback renderer cannot start.
- I now use the bundled bluetooth-numbers tables in the controller scan. Thanks to Stephen Paul for the Spectral lookup code (MIT) and Koen Vervloesem for the names.
- Write Bluetooth memory, Survey recovery checkpoints, field exports and mesh telemetry exports durably.
