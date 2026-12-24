# Web Access

The Web access tab opens a local HTTPS status page. It is bench tested, and still needs a proper check with a phone. Access starts off. When I open it, the page stays read only unless I separately allow five display settings, or the GPS, SDR and USB rails, on the kit.

## What the phone sees

A signed-in phone can see charge, voltage, charging state, current, power and known rail states. The page marks estimated charge and shows an approximate discharge time when the kit has enough information. It uses design capacity and the current load, so the estimate can change quickly.

The Power section shows the battery guard, gauge warning, safe shutdown and load shedding settings. It separates low voltage now from a warning earlier in this boot. A dash means the reading is unavailable. After 15 seconds without fresh status, the page clears the readings and hides the display controls until a successful refresh.

**Health** appears only when the kit shares a usable reading. I can check uptime, the number of gauge samples ignored in the latest batch, the lowest measured voltage and the predicted minimum with another 0.5 A of load. The cut-out warning can reflect predicted voltage sag or a low supply voltage even when the measured minimum is above the threshold. The page shows only available fields and hides Health when the status expires. It uses the same status request as Battery.

**Temperature and services** shows the processor temperature and whether `gpsd`, `meshtasticd`, `readsb` and `rnsd` are running. That only means the program is running, not that its radio is working.

The GPS card says whether there is a fix, yes or no. It never shares the position. A dash means the GPS rail is off or `gpsd` did not answer in time. The standard connection shares no decoder events either, and an empty events card does not mean no decoder is running.

## Switching it on

The tab is opt-in and off by default. Turn on **Phone web access** in Settings > Phones; the tab then appears next to the Network tab. With the flag off the Open button will not start a listener, and any window still open is shut at once, so a stock install serves nothing.

## Opening a window

1. Pick how long to stay open: 15, 30 or 60 minutes.
2. Tick the adapters to serve on, up to four. Ethernet and the Bluetooth phone link are chosen by default; Wi-Fi is served only when you tick it, and loopback, bridge, virtual, mobile data and monitor interfaces are never offered. Only private addresses (10.x, 172.16 to 172.31 and 192.168.x) are served, never a public one. A Tailscale address (100.64.x and up) is offered on Tailscale's own link when you tick it.
3. Tap **Turn on**. The button shows `Working` and the badge `Starting` while the addresses and certificate are made ready. The badge then turns to `Open`, a countdown shows the time left, and the address appears with a QR code to scan. The window closes by itself when the time is up; **Turn off** ends it early.

If no chosen adapter has an address, the badge says `Open, no adapter`: tick one that is connected.

## Optional display settings

After I open Web access on the kit, I can tick **Allow display changes this session**.
This allows all paired, signed-in browsers with HTTPS access to change **Reduce motion**,
**Edge glow**, **High contrast**, **Depth controls** and **Use theme colours for edge glow**.
Turn theme colours off for individual port colours. The choice takes effect when edge glow is on. The controls appear on the next phone refresh. The kit's Web access
badge shows when display changes are allowed. A tick shows the latest setting reported
by the running app. A request is queued and the tick updates on a later refresh. If the
app stops reporting a setting the tick disappears. I check the kit for save warnings
before relying on the change after a restart.

I untick the box to revoke permission. Closing access, reaching the time limit or
choosing **Forget paired devices** also cancels permission and discards pending changes.
Each new window starts read only. Headless access stays read only. There is no remote
control of tabs, radio settings, services, keyboard input or commands.

## Optional rail switching

A second box, **Allow rail switching this session**, lets paired, signed-in browsers switch the **GPS**, **SDR** and **USB** rails. It is off for every new window and has nothing to do with the display box. The Web access badge says when it is on.

- The rail is switched by the app itself, the same way as on Home. If Home would warn me first, the phone shows the same warning and asks. The app checks that warning again before it switches, and does nothing if it has changed.
- Turning USB off can cut the Wi-Fi the phone is using. The warning says so when the internal card is on that rail.
- **LoRa is not offered.** Switching it on starts Meshtastic, which transmits, and nobody at the phone can see whether the antenna is fitted. I switch it on the kit.
- It is limited to 12 requests a minute, and it is cancelled by the same things that cancel the display permission.

## The pairing code

A phone that reaches the page is asked to pair. Tap **Show a code on the kit** on the phone. The kit shows a single six-digit code on its own screen for two minutes; type that code on the phone to pair it. The tab shows the code and its countdown while it is up.

- Five tries per code; a used-up code is gone and you tap for a new one.
- Three used-up codes in a row lock pairing for fifteen minutes.
- A paired phone is remembered by an HttpOnly, SameSite cookie, and only the hash of its pass is stored on the kit.

**Paired devices** shows how many phones are paired. **Forget paired devices** clears them all, so each must pair again.

## The kit password

After pairing, a phone must enter the kit password before it sees any status. The first phone to pair sets that password, with at least eight characters; it is kept only as a PBKDF2 hash and compared in constant time. Five wrong tries lock login for fifteen minutes. The browser remembers the login for up to a year.

## Security notes

- **Fails closed.** Nothing is served unless a window is open, and the window shuts itself. Turning the Settings flag off shuts any open window at once.
- **Chosen adapters only.** It serves on the interfaces you tick, never loopback or virtual ones, and follows address changes while open.
- **Its own certificate.** The page is HTTPS. The kit makes a one-off certificate authority limited to the addresses being served, signs one leaf certificate, then destroys the authority's key. A `/cert` page helps you install and trust it on the phone.
- **Request checks.** Every request is checked against the address being served (a Host header check) and rate-limited per address, with a stricter limit on asking for a code. State-changing requests must come from the same origin. No other website is given permission to read the pages, nothing is cached, and only a fixed list of pages exists, so an address can never name a file on the kit.
- **The time limit ignores the clock.** It counts from boot, sleep included, so setting the time from GPS or the network cannot keep a window open longer.

Only hashes of the pass and password are saved. The temporary display permission stays in memory. Display requests require the matching HTTPS origin and a current permission issued by the kit.

## Credits

The security layer is from Spectral by Stephen Paul, used under the MIT licence.

See also [Network Assessment](Network-Assessment) and [Power & Telemetry](Power-&-Telemetry).

When I leave the tab, I can still see the countdown and choose **Close web access** on the kit. Closing the Ops app ends its access window. For headless use, see `aiov2_ctl --webaccess --help`.

![The Web access tab with the access window and adapter selection](img/demo/web-access.webp)
