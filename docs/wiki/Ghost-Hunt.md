**Ghost hunt** turns your uConsole into the box of blinking instruments from every ghost hunting programme you have ever watched: a twitching needle, a radar that sweeps, a lamp bar that climbs, a box that sweeps the radio dial for fragments. It is an optional tab in the [Ops App](Ops-App), and it is for fun.

> **This is theatre. The numbers are real. The ghosts are not.**
>
> Every instrument shows a real, passive measurement that the app's radios are already making, dressed up. Under each one, all the time, is a line beginning **Really:** that says what was measured and gives the number. None of it can detect a ghost, or anything else. A session you record is entertainment, not evidence of anything.

It is off unless you install it. Without it, nothing of it shows, runs or is mentioned in the app.

---

## Why you might want it

- **It is a proper toy.** Nine instruments, up to five on screen at once, in a dashboard you tap through three layouts: one big with the rest small, all the same size, or one at a time. It takes its colours from your theme and feature colour, and works in dark, light and high contrast.
- **It is honest about being a toy.** Nothing is made up and no sensor is faked. If the room goes quiet the needles drop, because they are measuring the room. Read the **Really:** line and you learn what your radios are doing.
- **It leaves your device alone.** It only listens to what is already being received. It never switches a rail on without asking, never starts a scan, never tunes a radio unasked and never runs a command. A tool whose radio is off shows a calm prompt and waits for you.
- **It keeps your secrets.** No device address, name or position is ever written down.
- **It is easy to leave.** A **Turn off** button on the tab switches Ghost hunt off there and then. It comes straight back from Settings > Features.

---

## Installing and removing it

It is the installer's `ghost` feature, titled **Ghost hunt (for fun)**. It is not in the usual set, so you ask for it:

```bash
sudo aiov2_ctl --install --only ghost
```

or tick it in `sudo aiov2_ctl --install --pick`, or in the installer window (`aiov2_ctl --installer`). It needs the ops app, and installs no packages: it writes one empty file, `~/.local/share/aiov2_ctl/ghost/enabled`, as you. Restart the ops app and the tab appears after Help (and after Wiki, if you have it).

To remove it:

```bash
sudo aiov2_ctl --uninstall --only ghost
```

That removes only the `enabled` file. Any sessions you recorded, and the small file that remembers which tools you had on, are left where they are until you delete them (see [Deleting sessions](#deleting-sessions)).

---

## The screen

The first time you open the tab it plays a short onboarding: three steps you move through with **Next**, a row of pips showing where you are.

1. **GHOST HUNT.** One instrument drawn large, with the three sentences that never change, the last one catching like a lamp: *this is theatre, the numbers are real, the ghosts are not.* Under it, the one honest promise: it only listens, it never switches a radio on without asking, for fun, not evidence.
2. **What each instrument really reads.** The instruments as cards, grouped by what each one needs: the ones ready now, the ones that want a radio, and so on. Each card is a name and a line on what it really reads, for example **STATIC**, *radio noise, not magnetism*.
3. **Keys.** A short guide to the keys (`1`-`9` switch instrument, `L` change the layout, `0` open TOOLS, `?` replay this guide), then **Begin**.

Press **Begin** on the last step to start. The **?** button plays the whole guide again at any time. In high contrast everything appears at once, with no flicker.

After that you see the **dashboard**. Across the top is the line that never goes away, *For fun. This cannot detect ghosts. Every reading here is a real radio or system measurement, named underneath*, and four buttons: **LAYOUT**, **TOOLS**, **?** and **Turn off**. Along the bottom are the session buttons: **Record** / **Stop recording**, **Open session**, **Play** / **Pause**, **Step back**, **Step on** and **Live**. Move between them with the D-pad or arrow keys and press A or Enter.

Each tile shows its instrument drawn behind dark glass with faint scanlines, a big readout of the real number, the full **Really:** caption, and a small badge in the corner saying the instrument's state.

The instruments fill the board in one of three layouts. Tap **LAYOUT** (or press `L`) to cycle them:

- **FOCUS** (the usual look): one instrument large, the others small down the side. **Tap a small tile** to make it the large one. **Tap the large one** and it grows to fill the board; tap it again, or press **Esc**, and it shrinks back.
- **EQUAL**: every instrument the same size, in a grid that fills the board.
- **SOLO**: one instrument at a time, filling the board. Tap it to step on to the next.

The order you put the tools in, and which layout you are in, are both remembered.

Things in the pictures always mean the same:

| You see | It means |
|---|---|
| A **JUMPED UP** or **JUMPED DOWN** badge, the tile's border thick for a moment, and a lamp snapping to white | That reading has just jumped, and which way. Nothing more. |
| A small badge in the tile's corner | The instrument's own state in a word (for example on and waiting, or what it is still waiting for). |
| Diagonal hatching over an instrument | The reading is not sure, or is not live. The caption says which. |
| Lamps or a needle climbing through your feature colour | A bigger number on that tool's own scale. |
| A thin white mark left behind on a needle, or dim lamps above the lit ones | The highest that reading has been in the last few seconds. It holds, then falls back. |
| A blinking red dot and **REC** | A session is being recorded. Red is used for nothing else here. |

Nothing on the screen moves unless a real number moved. A needle trembles by at most a degree, and only as much as the last few readings really differed. The radar's sweep rests when nothing is heard. A silent room shows calm instruments.

The instruments sit in dark glass in every theme, the light one included, so the lamps read the same everywhere. In high contrast the scanlines and fades are left out, fills are solid, and lamp states are also written as words (**3/5**).

### The TOOLS drawer

Press **TOOLS** (or the `0` key) to open the drawer. Each tool is a button; press one to switch it on or off. It happens straight away, with no restart, and the choice is remembered for next time. Up to five tools can be on at once (that is what fits the 1280 by 720 screen with every caption still readable), and one always stays on. Press **Close**, **TOOLS** again, or **Esc** to shut the drawer.

At the bottom of the drawer is **Tick sound**. It is **off** unless you switch it on. When on, the device gives one soft tick when a reading jumps, never more than one a second, and never in a silent room. The **M** key switches it on and off from anywhere on the tab.

**Esc** always closes the innermost thing that is open: the opening screen, then the session list, then the drawer, then an expanded main tile.

---

## The tools, and what each one really measures

The first four need nothing extra: they read what the Wi-Fi, Bluetooth, mesh and GPS pages already hold, the same way the **Signals** screensaver does.

| Tool | It looks like | Really | It cannot tell you |
|---|---|---|---|
| **ENERGY** | Flux lamps: five lamps in your feature colours, the top one white when the scale is full | The average change in the signal strengths already being heard, over the last 10 seconds, in dB. Interference, a transmitter changing power, or anything moving near a radio path all cause it. | What caused the change, or where. |
| **PRESENCES** | Sweep: a radar with a sweeping wedge and a blip for each thing heard | How many things the radios can hear right now, with the breakdown ("14 Wi-Fi networks, 3 Bluetooth devices"). Each source has its own quarter and a stronger signal sits nearer the middle (the near ring). | Where anything is. The radar is **not a map**: a blip's bearing is arbitrary, because a radio gives a strength, never a bearing or a range. |
| **ARRIVALS** | Paired counters, in and out, over a tick timeline of the last minute | How many things are heard now that were not a minute ago, and how many were heard then but not now: devices coming into and going out of range, or switching on and off. | Who or what they are. |
| **STILLNESS** | A clock ring that fills slowly | The time since any signal strength changed by more than 3 dB, or the number of things heard changed. Hatched while it can only say "at least this long". | Whether a room is empty. |

The other five read a little more. Each works **only when the thing it needs is already running**, because Ghost hunt never switches anything on by itself. Otherwise the tile says "NOT RUNNING" and tells you what to do. For the SDR and GPS it also asks, once, whether to switch the rail on.

| Tool | It looks like | Needs | Really | It cannot tell you |
|---|---|---|---|---|
| **VISITORS** | A first-heard log, one line for each newcomer (no device is named) | The Bluetooth page scanning | How many Bluetooth devices were heard for the first time in the last minute. A phone or earphones switching on or coming into range does this. So does a device changing its random address, which many do every few minutes. | Whether a "new" device is new at all. |
| **DISTURBANCE** | A trace of the last minute, flat while the room is calm | The Wi-Fi **Sense** page watching | How much the Wi-Fi signal strength that Sense is watching is wobbling, in dB over the calm level Sense learned. Anything moving near the radio path, a microwave oven, or the router changing power all do this. Hatched while Sense is still learning the room. | What is moving, or where. |
| **STATIC** | A noise needle on an arc, with a peak mark | The SDR on | Radio noise at the frequency the SDR is tuned to: how far its noise floor is above the quietest it has been since you opened the tab. Chargers, screens, motors and nearby transmitters all raise it. The scale is not calibrated. | Anything about magnetic fields. It is **radio noise, not a magnetic field**, and not an EMF meter. |
| **SPIRIT BOX** | A frequency readout, a level meter, and the frequencies it has recently caught | The SDR on, started by you | A real sweep of the FM broadcast band on the software radio you started. It steps along the band's 100 kHz channels at the rate you choose, up or down the dial, playing a short fragment of whatever is on each one, and can linger briefly on a channel carrying a live station. It catches a station, **never a voice**: nobody is speaking to you. | Anything at all. A caught station is a radio transmitter, not a message. |
| **COLD SPOTS** | A sky dome, each satellite coloured by its strength | GPS | Which GPS satellites have a weak signal (under 25 dB-Hz), drawn where they are in the sky, weak ones boxed. A weak one usually has a building, a tree, a wall or you between it and the aerial. Hatched and marked "not live" when it is showing the sky the GPS tab last saw. | Anything about temperature. "Cold" means a weak satellite signal. |
| **STATIONS** | FM frequency, peak dB above noise and the number of sweep passes where it appeared | SPIRIT BOX sweeping with the SDR already on | Carriers found by measuring the power in each 100 kHz FM channel of the SDR's spectrum, so a station is listed on its own channel. Repeated FFT readings in the same pass count once. The dB figure is relative to the uncalibrated noise floor. | A verified station identity or a calibrated field-strength measurement. |

None of them says anything about people, presence, position or distance.

### How the Spirit Box sweep works

The Spirit Box drives the software radio you have already started, the way a hand-held spirit box drives its tuner. It steps across the FM broadcast band, from 87.5 to 108 MHz, one 100 kHz channel at a time (the same channel raster the SDR tab's FM band uses), and spends a set time on each. The sound stays on the whole time, so each step is a short fragment of whatever is on that channel: a snatch of a station, or the hiss between stations. The readout is the frequency it caught, a level meter, the last few frequencies it caught, and a line saying how it is sweeping. It tunes only while the SDR is on, and it never switches the radio on by itself: it asks first. It only listens; it never transmits. Everything you hear is a real broadcast or plain radio noise: it catches a station, never a voice, and nobody is speaking to you. It is for fun, not evidence.

Right-click the SPIRIT BOX tile for its menu to change the sweep. The choices are kept with your other Ghost hunt settings and take effect straight away:

| Choice | What it does |
| --- | --- |
| **Sweep faster / slower** | The time on each channel: 100, 150, 200, 250, 300 or 350 ms. It starts at 200 ms. |
| **Sweep down / up the dial** | The direction. At the end of the band it wraps round to the other end. |
| **On a station** | How long it may stay on a channel carrying a live station: no linger (it never stops), 1 second (the setting it starts with) or 3 seconds. It moves on sooner if the station fades. |

A few things it does so that the sound keeps coming:

- **Squelch is held open while it sweeps**, whatever you had set in the SDR tab, so an empty channel gives hiss rather than silence. Your squelch setting, your station and your mode are put back when the sweep stops.
- **It retunes the hardware as rarely as it can.** The dongle captures a little over 2 MHz at once, and stepping inside that window is instant and silent. Only when the sweep leaves the window does the dongle itself have to move, which makes a short gap in the sound, about once every 2 MHz. That gap is the dongle restarting, not a message.
- **If the SDR drops out** (its rail sags, its USB lead is knocked, or samples stop arriving) the tile says *waiting for the SDR* and the sweep waits on the channel it was on. When the radio comes back it carries on by itself from there. It does not switch the rail on to get it back. The SDR tab's status line says which kind of drop-out it was.

### Tools that need a radio

Ghost hunt will not turn a radio on by itself, however much a tool would like one. Rails cost battery, so a for-fun tab should only be the reason one is on when you say so.

When a tool you have switched on needs the SDR or GPS and that rail is off, the app asks with its usual question, for example *Ghost needs SDR - turn the SDR rail on?* Say yes and the rail comes on and the tool starts reading. Say no and the tool keeps its calm prompt. It does not ask again until you change which tools are on.

- If the **SDR** is not running, STATIC and SPIRIT BOX say: *Turn on the SDR to use this, or say yes if asked. Ghost hunt never switches it on by itself.*
- If **Sense** is not watching, DISTURBANCE says: *Open Sense and start watching to use this.*
- If **GPS** has never been heard, COLD SPOTS says: *Turn on GPS to use this, or say yes if asked.*

The ops app keeps the SDR running in the background once you have started it, so STATIC reads live and the SPIRIT BOX can sweep while you are on the Ghost hunt tab. If the SDR is off, both show their prompt and nothing is tuned. GPS is stopped when you leave its tab, so COLD SPOTS shows the last sky the GPS tab saw, hatched and marked as not live.

---

## Sessions

**Record** writes a session: one line every 2 seconds holding the time, how many things each source hears and their strengths (rounded), the four original meters, and the reading of every tool that is on, with its **Really:** caption. The first line says what the file is and *entertainment: not evidence of anything*.

What is never written: a device address, a device name, a position, or where a satellite was in the sky (the sky at a known time gives away roughly where you were, so only each satellite's strength is kept).

A recording stops by itself after four hours, or when its file reaches 20 MB, whichever comes first, and the tab says why. It is also stopped when the app closes.

Sessions are kept only on the device, in

```
~/.local/share/aiov2_ctl/ghost/sessions/
```

The folder can be opened only by you (0700) and each file read only by you (0600). Nothing is sent anywhere. The tools you have on are remembered in `~/.local/share/aiov2_ctl/ghost/state.json`, also readable only by you.

**Open session** lists the saved sessions, newest first; choose one with A or Enter. The dashboard then redraws the recording, with the tools that were on when it was made, marked **REPLAY** with the time it was recorded. **Play** runs it at its own speed, **Step back** and **Step on** go a line at a time, and **Back to live** returns to what the radios hear now. In a replay, COLD SPOTS puts its satellites on a ring and says that their places were not recorded.

**Stations list** opens the full list while live or at the replay cursor. To add the STATIONS tile, open
**TOOLS** and select it or press **N**. Starting a recording starts a fresh station tally. The recording keeps
it even if the tile is off. Click or tap a station, or select it and press Enter, to open SDR and tune its
frequency in WFM. A running sweep or other receiver activity requires confirmation. If the SDR rail is off,
AIO asks before turning it on. Live sweep finds also appear under **FM station** in SDR beside the built-in
presets. Repeat passes refresh the heard history while preserving your names, notes and favourites.
Replaying a saved session leaves the remembered list as it was.

Sessions recorded before the tools existed (version 1 of the file) still replay, as the four original meters.

### Deleting sessions

Delete one session:

```bash
rm ~/.local/share/aiov2_ctl/ghost/sessions/ghost-20261128-140322.jsonl
```

or all of them:

```bash
rm -r ~/.local/share/aiov2_ctl/ghost/sessions
```

---

## For scripts

A script driving the ops app can use the Ghost hunt page without touching the screen. The page object has:

| Call | What it does |
|---|---|
| `page.ghost_state()` | Everything as plain data: which tools are on, which is the main tile, what is open, whether it is recording or replaying, and each tool's reading (`value`, `readout`, `says`, `really`, `short`, `state`, `unsure`). |
| `page.ghost_set_tool("static", True)` | Switches a tool on or off. Returns an empty string, or the words saying why nothing changed. |
| `page.ghost_set_main("static")` | Makes a tool that is on the main tile. |
| `page.ghost_open("drawer", True)` | Opens or closes `"drawer"`, `"explainer"` or `"expanded"`. |
| `page.ghost_escape()` | Does what Esc does. |
| `page.ghost_tick()` | Takes a reading now. |
| `page.ghost_sound(True)` | Switches the tick sound on or off. It is off by default. |

A tool that is waiting for its radio has `state` equal to `"prompt"`; a working one has `"ok"`.

