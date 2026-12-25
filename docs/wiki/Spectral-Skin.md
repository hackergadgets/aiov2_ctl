# Spectral Skin

Settings > General > Display lets you change how the app looks without changing what it does. Every tab, ability and reading stays exactly where it was; only the styling changes.

## The two skins

- **Pixel** is the app's own look, the default.
- **Spectral** offers three looks: **Orbiter**, **Cyber** and **Terminal**. They use glass panels with small rounded corners, amber focus rings, status chips and rows with the name in small capitals and the value on the right. Orbiter is the warm amber look, Cyber is a flatter neon look, and Terminal is a green-on-black console look. Orbiter also draws amber HUD corner brackets on cards and a still starfield behind the window, using a cached background. High contrast suppresses these effects.

Pick one and the whole app redraws at once. No restart.

The same card has the theme (System, Light or Dark), **High contrast**, the background, the font and the waterfall colours. **Feature colour** has a card of its own below it.

## What changes and what stays

- **Changes:** colours, panel shapes, focus rings, chips and fonts (the Spectral looks ask for DejaVu Sans and DejaVu Sans Mono, which ship with Raspberry Pi OS. Where they are missing, as they may be on plain Debian or Kali, Noto or Liberation fonts are used).
- **Stays:** our tabs stay at the top where they always are, and every tab, button, setting and reading keeps its place and its behaviour. The skin is paint, nothing more.

## Depth controls

We added a **Depth controls** switch under Settings > General > Display. It is off by default. Switch it on to give each of the four looks raised, three-dimensional keys and sunken input fields. It changes at once, with no restart. Switch it off for flat controls.

Each key has three layers: a socket that stays still, a body that moves and a cap in your feature colour. The socket is neutral, dark on the dark theme and lighter on the light one. The shape follows the look:

| Look | Keys |
|---|---|
| Pixel | stepped edges with a dithered side |
| Orbiter | smooth edges |
| Cyber | softer, rounder edges |
| Terminal | a wire outline |

- A key lifts a little under the pointer and sinks when pressed.
- The cap says what a key does. Keys that go back or only choose are quieter, a finished key is green, and a key that removes something uses the theme's second colour.
- Keys that belong together, such as Home's function keys and the Media transport, share one socket like the keys on a cassette deck. Round controls have round sockets.
- Text boxes, lists, sliders and radio buttons sit in sunken fields, and tick boxes become sliding switches.
- The guided tour and the kit test use the same keys while the switch is on.

Every key does the same job either way. A paired phone can change this switch too, but only if you allow display changes in [Web Access](Web-Access).

## Edge glow

**Edge glow** is on by default and remembers your choice in **Settings > General > Display**. You can choose theme or per-port colours, and **Stock** or **AIO / custom** under **Port layout**. The click-through markers scale with the window. Full screen gives the closest match to the approximate positions from the ClockworkPi side view and HackerGadgets assembled board photos.

Dim marks locate sockets. Bright means linked or powered. The upper stripe shows input and the lower stripe output since the previous sample, normally two seconds ago. The right edge shows the audio jack (position only), micro-HDMI connection, USB-C external power and USB-A. **AIO / custom** adds left USB-C and RJ45, the internal USB-C and M.2 along the bottom edge, and the antennas along the top. On a uConsole without the board, choose **Stock**. Ethernet requires the upgrade adapter and one identifiable non-USB wired interface.

**Identify USB** covers the right USB-A, left USB-C and internal USB-C. Start with an empty socket. Press its button, plug in one device, wait for detection and confirm. Only the USB bus route is saved. Repeat after a board, route or USB speed change. **Clear** removes every mapping. USB stripes show storage reads and writes or received and sent bytes on a mapped network adapter. A short centre dash alone means USB requests were submitted, including possible polling. It gives no direction or proof of payload transfer. The glow does not estimate power delivered to peripherals.

A mapped USB socket with something plugged in also shows a small pixel icon beside its mark for the kind of device: Flipper, iPhone or iPad, Android phone, camera, microphone, headset, speaker, other audio device, network adapter, storage drive, keyboard, mouse, gamepad, other input device, serial device, USB hub, or a question mark for anything else. Hovering over the socket names the kind in words, for example **USB-A** with **Microphone · Connected**, and screen readers get the same words. A device with several functions shows the most telling one in that order, so a webcam with a microphone is a camera.

The kind comes only from the class codes Linux publishes for the device, plus the vendor and product numbers needed to tell a Flipper or a phone. The app never reads the serial number, the product name or the maker's name, never opens the device and never runs a command to find out. Nothing is stored. The icons are plain shapes, not any maker's logo. Parts soldered to the board, such as the built-in keyboard, are never shown as plugged in. A Flipper is recognised by the generic serial port number it shares with other STM32 boards, so one of those in serial mode shows the same icon. An Android phone is recognised when it offers USB debugging, or when a phone from a well-known maker is in file transfer, photo transfer or tethering mode. A phone that is only charging, or from a maker not on the list, may show as storage, network or unknown.

Theme and skin switching reuse generated corner assets and cached tab painting. Hidden pages can wait until opened to recolour.

<!-- image: depth-controls.png - raised keys and recessed fields in the selected skin -->
<!-- image: orbiter-hud.png - the Orbiter starfield and HUD corners -->

## Fonts

Spectral ships no font files of its own. It names DejaVu Sans Mono and DejaVu Sans, which are free under the Bitstream Vera licence and already installed on Raspberry Pi OS, so Spectral mode asks for the same with free fallbacks.

## Credit

Vileer (Vileer / Hacker Gadgets) created the original code and AIO v2 hardware.

The Orbiter, Cyber and Terminal looks are the design of Stephen Paul of Spectral ([github.com/stephenbuildsstuff/spectral](https://github.com/stephenbuildsstuff/spectral)), used here with his blessing under the MIT licence. The names, colours and type scale are his; our code only turns them into the app's own styling so the tabs and abilities carry on unchanged.

See also [GUI](GUI) and [Ops App](Ops-App).

<!-- image: spectral-orbiter.png - the Orbiter look -->
<!-- image: spectral-cyber.png - the Cyber look -->
![The Home tab in the green on black Terminal look](img/demo/spectral-terminal-home.webp)

### Reading the edge lights

Open **Settings > General > Display** and select **Edge glow**. A dim mark locates a socket, a bright line shows a detected connection, and a steady glow shows a powered receiver or power input. Measured traffic pulses unless reduced motion is on. On the sides, the upper stripe is input and the lower stripe is output. Along the top, input is on the left and output is on the right. USB polling by itself only draws a centre dash.

### Aligning the antenna markers

Select **AIO / custom** under **Port layout**, then press **Map sockets** beside **Antenna mounts**. **Mount size** sets how many sockets are along the top, up to seven, and each socket can have a label of its own. For seven sockets across the top and one on the left, start with **7 top + left SDR**. From left to right, the top sockets are **Bluetooth, Bluetooth, Wi-Fi, Wi-Fi, Wi-Fi, LoRa and GPS**. The left socket is **SDR**. Check each assignment against your cables.

The seven top centres are 32, 208, 384, 560, 736, 992 and 1248 on the 1280-pixel scale. The first and last lights reach the corners. You can move each marker independently. Opening the editor keeps your saved positions. To switch an existing layout to these positions, choose **7 top + left SDR** and then **Save layout**.

- Drag a numbered marker left or right along the top of the preview to line it up with its socket. Drag the **Left** marker up or down.
- Drop a marker on another to swap their radio assignments without moving the socket centres. This works between two top markers or between the left marker and any top marker, in either direction. Only the final drop counts.
- With a keyboard, use **Tab** or **Shift+Tab** to move between controls. Use the arrow keys to choose a radio, then type a centre value or adjust it with **Up** and **Down**. Top centres run from 32 to 1248 on a 1280-pixel scale from the left. Keep them in order and at least 64 pixels apart. The left centre runs from 80 to 136 on a 480-unit scale from the top.

Choose **Unused** for a gap. **No top sockets** hides only the top row. **Use suggestion** selects the seven-socket layout with SDR on the left when Linux reports more than one Wi-Fi radio. Otherwise it restores the four top positions and leaves the left socket unchanged.

Scroll through the socket rows to edit them. The buttons stay visible below the list. Choose **Save layout** to apply both edges and remember them next time. **Cancel** discards the edits and keeps the previous layout.

The [mount](https://hackergadgets.com/products/antennas-mounting-kit-for-uconsole) has manually routed cables. Linux cannot determine their order or tell whether a passive antenna is attached. Top and left markers reflect your saved positions. If the same radio appears twice, both markers show its activity. The SDR mark follows the sound of a real station while you listen to one. GPS messages, SDR spectrum updates, LoRa receive and successful local send events, and Wi-Fi interface counters drive the lights. Wi-Fi counts are shared by the adapter. Bluetooth on boards without reliable counters gets a location mark only.
