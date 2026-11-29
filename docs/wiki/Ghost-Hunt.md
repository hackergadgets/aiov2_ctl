**Ghost hunt** turns your uConsole into the box of blinking instruments from every ghost hunting programme you have ever watched: a twitching needle, a radar that sweeps, a lamp bar that climbs, a box that blurts out words. It is an optional tab in the [Ops App](Ops-App), and it is for fun.

> **This is theatre. The numbers are real. The ghosts are not.**
>
> Every instrument shows a real, passive measurement that the app's radios are already making, dressed up. Under each one, all the time, is a line beginning **Really:** that says what was measured and gives the number. None of it can detect a ghost, or anything else. A session you record is entertainment, not evidence of anything.

It is off unless you install it. Without it, nothing of it shows, runs or is mentioned in the app.

---

## Why you might want it

- **It is a proper toy.** Nine instruments, up to five on screen at once, laid out as a dashboard you rearrange with a tap. It takes its colours from your theme and feature colour, and works in dark, light and high contrast.
- **It is honest about being a toy.** Nothing is made up and no sensor is faked. If the room goes quiet the needles drop, because they are measuring the room. Read the **Really:** line and you learn what your radios are doing.
- **It leaves your device alone.** It only listens to what is already being received. It never switches a rail on, never starts a scan, never tunes a radio and never runs a command. A tool whose radio is off shows a calm prompt and waits for you.
- **It keeps your secrets.** No device address, name or position is ever written down.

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

The first time you open the tab it shows the explainer: the three sentences above, and one honest line about each tool. Press **Got it**. You can bring it back at any time with the **?** button.

After that you see the **dashboard**:

- **One main tile** on the left, with the instrument drawn large: its playful name and words, its picture, a big readout of the real number, and the full **Really:** caption.
- **Small tiles** on the right for the other tools that are on. Each has its name, its real number, a lamp bar and a short **Really:** caption.
- **Tap a small tile** and it swaps places with the main one. **Tap the main tile** and it grows to fill the dashboard; tap it again, or press **Esc**, and it shrinks back.
- The line across the top, which never goes away: *For fun. This cannot detect ghosts. Every reading here is a real radio or system measurement, named underneath.*
- **Buttons** along the bottom for sessions: **Record** / **Stop recording**, **Open session**, **Play** / **Pause**, **Step back**, **Step on** and **Back to live**. Move between them with the D-pad or arrow keys and press A or Enter.

Three things in the pictures always mean the same:

| You see | It means |
|---|---|
| A tile's border goes thick for a moment | That reading has just jumped. Nothing more. |
| Diagonal hatching over a picture | The reading is not sure, or is not live. The caption says which. |
| A lamp bar or needle climbing through your feature colour | A bigger number on that tool's own scale. |

### The TOOLS drawer

Press **TOOLS** to open the drawer. Each tool is a button; press one to switch it on or off. It happens straight away, with no restart, and the choice is remembered for next time. Up to five tools can be on at once (that is what fits the 1280 by 720 screen with every caption still readable), and one always stays on. Press **Close**, **TOOLS** again, or **Esc** to shut the drawer.

**Esc** always closes the innermost thing that is open: the explainer, then the session list, then the drawer, then an expanded main tile.

---

## The tools, and what each one really measures

The first four need nothing extra: they read what the Wi-Fi, Bluetooth, mesh and GPS pages already hold, the same way the **Signals** screensaver does.

| Tool | It looks like | Really | It cannot tell you |
|---|---|---|---|
| **ENERGY** | An arc with a needle | The average change in the signal strengths already being heard, over the last 10 seconds, in dB. Interference, a transmitter changing power, or anything moving near a radio path all cause it. | What caused the change, or where. |
| **PRESENCES** | A radar with a sweep and blips | How many things the radios can hear right now, with the breakdown ("14 Wi-Fi networks, 3 Bluetooth devices"). Each source has its own quarter and a stronger signal sits nearer the middle. | Where anything is. The radar is **not a map**: a radio gives a strength, never a bearing or a range. |
| **ARRIVALS** | Two counters, in and out | How many things are heard now that were not a minute ago, and how many were heard then but not now: devices coming into and going out of range, or switching on and off. | Who or what they are. |
| **STILLNESS** | A clock ring that fills | The time since any signal strength changed by more than 3 dB, or the number of things heard changed. Hatched while it can only say "at least this long". | Whether a room is empty. |

The other five read a little more. Each works **only when the thing it needs is already running**, because Ghost hunt never switches anything on by itself. Otherwise the tile says "NOT RUNNING" and tells you what to do.

| Tool | It looks like | Needs | Really | It cannot tell you |
|---|---|---|---|---|
| **VISITORS** | Blocks that appear and shrink | The Bluetooth page scanning | How many Bluetooth devices were heard for the first time in the last minute. A phone or earphones switching on or coming into range does this. So does a device changing its random address, which many do every few minutes. | Whether a "new" device is new at all. |
| **DISTURBANCE** | A lamp bar over a trace | The Wi-Fi **Sense** page watching | How much the Wi-Fi signal strength that Sense is watching is wobbling, in dB over the calm level Sense learned. Anything moving near the radio path, a microwave oven, or the router changing power all do this. Hatched while Sense is still learning the room. | What is moving, or where. |
| **STATIC** | A row of "EMF" lamps | The SDR on | Radio noise at the frequency the SDR is tuned to: how far its noise floor is above the quietest it has been since you opened the tab. Chargers, screens, motors and nearby transmitters all raise it. The scale is not calibrated. | Anything about magnetic fields. It is **radio noise, not a magnetic field**, and not an EMF meter. |
| **SPIRIT BOX** | A word and a number | The SDR on | Random radio noise picking from a fixed list of 32 plain words, and a number from 0 to 99. **Nobody is speaking.** The same noise always picks the same word; the next second's noise picks another. | Anything at all. The word means nothing. |
| **COLD SPOTS** | A map of the sky | GPS | Which GPS satellites have a weak signal (under 25 dB-Hz), drawn where they are in the sky, weak ones boxed. A weak one usually has a building, a tree, a wall or you between it and the aerial. Hatched and marked "not live" when it is showing the sky the GPS tab last saw. | Anything about temperature. "Cold" means a weak satellite signal. |

None of them says anything about people, presence, position or distance.

### The Spirit Box word list

This is the whole list. The Spirit Box cannot show any word that is not on it, and it is also shown on the tile itself. The words are household nouns chosen to mean nothing: no names, no feelings, and nothing that could pass for an answer to a question.

> LAMP, RIVER, PAPER, STONE, GARDEN, CLOCK, BREAD, TABLE, CLOUD, APPLE, KETTLE, PENCIL, CARPET, BUTTON, LADDER, MARBLE, SAUCER, TURNIP, BISCUIT, GRAVEL, TEAPOT, BUCKET, PILLOW, RIBBON, WALNUT, SPONGE, THIMBLE, BARLEY, PEBBLE, SADDLE, MUFFIN, LENTIL

### Tools that need a radio

Ghost hunt will not turn a radio on for you, however much a tool would like one. That is deliberate: rails cost battery, and a for-fun tab should never be the reason one is on.

- If the **SDR** is not running, STATIC and SPIRIT BOX say: *Turn on the SDR to use this. Ghost hunt never switches it on by itself.*
- If **Sense** is not watching, DISTURBANCE says: *Open Sense and start watching to use this.*
- If **GPS** has never been heard, COLD SPOTS says: *Turn on GPS and open its tab to use this.*

The ops app stops the SDR and GPS when you leave their own tabs, to save power. So today STATIC and SPIRIT BOX show their prompt whenever you are on the Ghost hunt tab, and COLD SPOTS shows the last sky the GPS tab saw, hatched and marked as not live. Their readings appear live only if the app is changed to keep those radios running while you are on this tab.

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

A tool that is waiting for its radio has `state` equal to `"prompt"`; a working one has `"ok"`.

