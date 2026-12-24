# Steam Link

Set the stream to **1280 × 720 at 60 fps** for the [uConsole's 60 Hz panel](https://www.clockworkpi.com/uconsole) in landscape. Match the host game's resolution to 1280 × 720 where possible. If the connection struggles, try 30 fps with the panel still at 60 Hz.

The controller mapping is bench tested. It still needs a check with a real game.

## uConsole controls

1. Put the back switch in **gamepad mode**. In keyboard mode the buttons type j, k, u and i.
2. Turn on **Settings > Steam > uConsole gamepad for Steam**. This is separate from the Wi-Fi hint. Both start off.
3. Quit any running Steam client, then open Steam Link or Steam from [Apps](Applications). Check the controller in the client's controller settings before playing.

The D-pad maps to the four digital directions. The face buttons keep their labels, so A confirms and B goes back in games using the usual Xbox layout. X and Y are the game's X and Y actions. Use Steam Input's per-game layout for extra actions or games that need a stick.

When Apps finds the ClockworkPi joystick, it supplies an SDL controller mapping to native Steam Link, Steam, Proton and umu-run launches. It also recognises direct Flatpak desktop launches of [Steam](https://github.com/flathub/com.valvesoftware.Steam) and [Steam Link](https://github.com/flathub/com.valvesoftware.SteamLink). The mapping travels in the [launch environment](https://docs.flatpak.org/en/latest/flatpak-command-reference.html). Apps leaves Flatpak permissions, overrides and controller files untouched. Custom wrappers and desktop entries that change the environment are skipped. Other applications and the desktop keep their settings. An existing SDL environment mapping for the same controller takes priority. A running Steam client, a sandbox or a game that reads raw input may bypass the mapping.

On the ARM uConsole, stream from a gaming PC. For local games on a compatible AMD64 machine, follow [Ace OS's Steam and Proton setup](https://github.com/AceMedia/ace-os/blob/HEAD/docs/python-and-gaming.md). Apps uses the Ace OS Steam launcher when its setup is enabled. Choose Proton under the game's **Properties > Compatibility** in Steam.

## Read-only check on the uConsole

In **Apps > Store**, choose **Check controls** next to **Open Steam Link**. This checks the joystick and Apps setting without starting a stream or changing the controller file. With the native Raspberry Pi launcher it also checks the saved layout. A missing direction in that file does not prove the physical button is broken.

From the checkout in a terminal in your desktop session, run `python3 -B -m ops_gui.steam_check` as your usual user. The check reads the joystick model and firmware, menu entries, saved options and local streaming indicators. It prints no process arguments, personal paths or custom mapping contents. It leaves clients, files, settings and power alone.

- If there is no matching joystick, check gamepad mode and repeat. The GUID identifies a controller model and firmware, not a serial number.
- An executable alone does not give Apps a menu entry. Look for a direct or Flatpak launcher. An existing SDL mapping takes priority.
- Compare the streaming signal before and during a session. A running Steam Link client can trigger it even before a game starts. A remembered card is past evidence only. Check current USB power in Home.
- SSH can see different menu entries and environment settings. Confirm the result in the desktop session, then check the D-pad and face buttons in Steam Link yourself. The diagnostic cannot measure frame rate or verify input inside a client.

### Native Raspberry Pi client

The native Steam Link package can install a downloader first. The check distinguishes that launcher from a local client with executable start and shell files. It also flags a matching Steam Link controller file and any differing face buttons. For a single matching Linux layout it lists missing controls and pairs of reversed D-pad directions on the standard axes or first hat. Check those directions in the client’s controller settings. A saved layout can differ from the Apps mapping. The check cannot tell who created it or which layout a running client will use.

If B and X are swapped, a saved controller layout specific to your firmware can take priority over the standard Apps layout. With **uConsole gamepad for Steam** enabled, you can separately turn on **Settings > Steam > Prefer uConsole buttons in Steam Link**. Quit Steam Link and reopen it from Apps. This switch starts off. It only targets the native `/usr/bin/steamlink` launcher and a single conflicting Linux layout for the detected controller model, firmware and name checksum. Apps supplies the D-pad and face buttons to that launch. Steam, Proton, Flatpaks and the saved controller file stay unchanged. Apps reads the saved layout again on each launch. Changes to the switch or file do not replace a running process’s launch environment. Quit Steam Link completely before reopening it. To use a new custom layout that still differs from Apps, turn the preference off first.

The mapping travels only in the launch environment of Steam Link and its children. Steam Link itself can still update, check dependencies and write its own logs and settings. Use the read-only check above if you want to inspect readiness without starting it.

To check for a decoder fallback after a session, run `python3 -B -m ops_gui.steam_check --decoder-log`. Only this option reads the last 256 KiB of the newest native Steam Link log. It reports a fallback when a software decoder follows a V4L2 failure within 12 lines without a recognised session break. The summary is historical. It does not prove that playback succeeded or that a current connection is healthy. No log lines, host names or addresses are printed.

For a demo, check A, B, X, Y and all four directions inside Steam Link before starting a game. If the video log reports an H.264 hardware decoder failure followed by software decoding, try 720p at 30 fps first. Keep the display at 60 Hz. Check the performance overlay for frame loss and decoding time before trying 60 fps. A remote connection failure needs a separate check of the host and network.

## Wi-Fi hint

Enable **Steam Link Wi-Fi hint** in **Settings > Steam**. The suggestion uses its own notification source and needs pop-ups enabled. Let Ops see the internal Wi-Fi card once with USB powered. Ops remembers the card because it disappears from the radio list when the rail is off. A USB rail alone does not identify a fitted card.

With USB off, running Steam Link or a Remote Play client, or a connected Steam streaming UDP socket, can trigger the hint. The native Pi client can appear as `shell`. Ops checks that its executable matches the local Steam Link client before counting it. It does not read process arguments. An idle discovery socket alone is ignored. Choose **Open rails** to go to Home or **Dismiss** to leave the rail alone. The offer clears when streaming stops, USB comes on or you turn the hint off. Ops never changes power or network settings for you.

<!-- image: steam-link-hint.png - the Wi-Fi suggestion during streaming -->

The Apps Store suggests Steam and Steam Link where apt offers them, alongside Greenlight and Moonlight. Suggested recognises installed Steam and Steam Link Flatpaks even when the remote search fails. When the Steam Link desktop launcher is installed, choose **Apps > Store > Open Steam Link**. For other streaming clients and Xbox browser streaming, see [Applications](Applications).

See [Wi-Fi and Bluetooth](Wi-Fi-and-Bluetooth) and [Ops App](Ops-App).

### Reading the controller and decoder checks

When the check finds one Linux layout that matches the joystick and its name tag, it lists any missing D-pad directions. It also lists controls assigned to the same input, such as left and right both using one button. If the file is too large or cannot be decoded, the check ignores the whole file. A missing or ambiguous match cannot establish which buttons work. Check all four directions in the client and in a streamed game. The check leaves the saved layout alone.

The optional decoder summary ignores unavailable decoders and zero error counters. It keeps separate attempts apart after cancellation or exit. The summary cannot measure frame rate.
