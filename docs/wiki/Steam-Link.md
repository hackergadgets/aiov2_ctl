# Steam Link

Set the stream to **1280 × 720 at 60 fps** for the [uConsole's 60 Hz panel](https://www.clockworkpi.com/uconsole) in landscape. Match the host game's resolution to 1280 × 720 where possible. If the connection struggles, try 30 fps with the panel still at 60 Hz.

## uConsole controls

1. Put the back switch in **gamepad mode**. In keyboard mode the buttons type j, k, u and i.
2. Turn on **Settings > Platform > uConsole gamepad for Steam**. This is separate from the Wi-Fi hint. Both start off.
3. Quit any running Steam client, then open Steam Link or Steam from [Apps](Applications). Check the controller in the client's controller settings before playing.

The D-pad maps to the four digital directions. The face buttons keep their labels, so A confirms and B goes back in games using the usual Xbox layout. X and Y are the game's X and Y actions. Use Steam Input's per-game layout for extra actions or games that need a stick.

When Apps finds the ClockworkPi joystick, it supplies an SDL controller mapping to native Steam Link, Steam, Proton and umu-run launches. It also recognises direct Flatpak desktop launches of [Steam](https://github.com/flathub/com.valvesoftware.Steam) and [Steam Link](https://github.com/flathub/com.valvesoftware.SteamLink). The mapping travels in the [launch environment](https://docs.flatpak.org/en/latest/flatpak-command-reference.html). Apps leaves Flatpak permissions, overrides and controller files untouched. Custom wrappers and desktop entries that change the environment are skipped. Other applications and the desktop keep their settings. An existing mapping for the same controller takes priority. A running Steam client, a sandbox or a game that reads raw input may bypass the mapping.

On the ARM uConsole, stream from a gaming PC. For local games on a compatible AMD64 machine, follow [Ace OS's Steam and Proton setup](https://github.com/AceMedia/ace-os/blob/HEAD/docs/python-and-gaming.md). Apps uses the Ace OS Steam launcher when its setup is enabled. Choose Proton under the game's **Properties > Compatibility** in Steam.

## Wi-Fi hint

Enable **Steam Link Wi-Fi hint** in **Settings > Platform**. The suggestion uses its own notification source and needs pop-ups enabled. Let Ops see the internal Wi-Fi card once with USB powered. Ops remembers the card because it disappears from the radio list when the rail is off. A USB rail alone does not identify a fitted card.

With USB off, running Steam Link or a Remote Play client, or a connected Steam streaming UDP socket, can trigger the hint. An idle discovery socket alone is ignored. Choose **Open rails** to go to Home or **Dismiss** to leave the rail alone. The offer clears when streaming stops, USB comes on or you turn the hint off. Ops never changes power or network settings for you.

<!-- image: steam-link-hint.png - the Wi-Fi suggestion during streaming -->

The Apps Store suggests Steam and Steam Link where apt offers them, alongside Greenlight and Moonlight. Suggested recognises installed Steam and Steam Link Flatpaks even when the remote search fails. When the Steam Link desktop launcher is installed, choose **Apps > Store > Open Steam Link**. For other streaming clients and Xbox browser streaming, see [Applications](Applications).

See [Wi-Fi and Bluetooth](Wi-Fi-and-Bluetooth) and [Ops App](Ops-App).
