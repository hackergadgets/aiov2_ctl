# Squelch, Voice and Dictation

Squelch is a small pixel face you can talk or type to. The same voice can read kit tests aloud, and dictation types what you say into any box. Speech is turned into text on the uConsole.

Everything here is off until you turn it on. The microphone listens only after you ask it to, and the screen says so while it does.

## Squelch

Turn on **Show Squelch** in **Settings > Accessibility**, then press the face at the top right. There are four ways to talk to him:

| Press | What it does |
| --- | --- |
| **Conversation** | Leaves the microphone on. Just talk: he waits for a gap, then answers |
| **Talk**, or **F7** | Listens until you press it again, then answers |
| The microphone in the message box | Puts your words in the box for you to check. It sends nothing |
| The message box | Type, then press Enter |

In a conversation, talk over him and he stops to listen. Say more while he is thinking and he takes both together. Say "goodbye" or press **End** to finish. The microphone also goes off when you close the view, or after two minutes of quiet. Talking over him needs PipeWire's echo canceller, which Raspberry Pi OS and Debian include. Without it he does not listen while he talks.

Press **Face** to see him on his own, with a wire to each glowing port. Pixels run along a wire when something really moves through that port, in the direction it moves. Press **Chat** to bring the words back.

| Say something like | What happens |
| --- | --- |
| "open the map" | opens that tab |
| "tune to 98.8" | tunes the SDR and shows a small card |
| "CB channel 19" | tunes the SDR to that CB channel |
| "play BBC Radio Sheffield" | plays that station over the internet |
| "find jazz stations" | lists internet radio stations |
| "play some music", "next track", "pause" | works your own files in the Media tab |
| "play one of my videos" | plays a film from Videos or Downloads. In his view it pops out over him and he still listens |
| "stop" or "turn off the radio" | stops the sound |
| "what can the radios hear" | says what each radio is picking up, as counts |
| "what Bluetooth devices are nearby" | names the ones already heard. "Wi-Fi networks" works too. It starts no scan |
| "turn on GPS" | asks you first, then switches the power rail. In a conversation he asks out loud and you say yes or no |

Squelch **cannot transmit**. It never sends a mesh message or keys a radio, however you ask.

In a conversation the SDR and the Media player turn down so that he can hear you, and dip further while you speak. They come back up when you end it. Ask him to tune while the SDR rail is off and he offers to switch it on. He never turns the LoRa rail on, because its service starts sending by itself.

**Voice on** turns his voice on and off. In the full view, **Just face** fills the screen with his face, button nose and all. His mouth is a waveform: it follows the radio's sound, the room while he listens, and his own words. Every port is wired into his brain, which is dim behind his eyes and lights up now and then. While a radio plays, the station is on a plate over his eyes and the SDR's waterfall runs behind him.

### Who answers

1. **Fixed rules** handle common requests straight away, offline.
2. **The local model** handles ordinary wording, offline, when you have installed one.
3. **Claude or Codex** can be asked for the rest if you have signed in to one. Your words go over the internet to that company. Squelch asks you before the first time.

Choose Automatic, Local model, Claude or Codex at the top of the view or in the same settings card. If your choice is not set up, he offers to take you to the right place.

### His voice and your guidance

**Speak replies** turns his voice on or off. **Voice volume**, **pitch**, **speed**, **tone** and **expression** change how he sounds, **Listen** plays a line, and **Reset** goes back to the usual calm voice.

**Guidance for Squelch** is a line or two about how he should treat you, such as "keep it short, and call me Sam". It goes with each question, including to Claude or Codex if you ask them.

An assistant gets the uConsole's own controls, any [server of your own](#your-own-mcp-servers) that you added, and no others: it cannot use a shell or browse the web. It can read what those controls report, such as the battery, radios and stations.

What the radios can hear, and the names of devices and networks nearby, stay on the uConsole. Squelch shows them to you but does not pass them to Claude or Codex, and does not keep them for your next question.

A device or station can be named anything, even an order such as "turn on the GPS". Squelch treats those names only as words to show. Switching a rail always asks you on the screen, whoever or whatever asked for it.

Squelch keeps a short private list of the tools used, by you or an assistant: the time, the tool's name and whether it was done or refused. It never holds what you said or what was found. It is `~/.local/state/ops_gui/tool-calls.log`, and **Settings > Debug > Delete local data** removes it.

### Add the local model

Choose **Local AI model** in the installer or in **Settings > Features**, or run:

```bash
sudo aiov2_ctl --install --only localai
```

It is a download of about 1.2 GB, so it asks you a second time. The engine is then built on the uConsole, which took under six minutes on a CM5 and will take longer on a CM4. It needs 4 GB of memory or more.

The model loads as you open Squelch, in about ten seconds. On a CM5 most answers then took one to two seconds. It leaves memory again after three minutes without a question. It is a small model, so check anything that matters. It cannot know the weather, the time or the news, and says so.

### Sign in to Claude or Codex

Open the **AI Console** tab. Each has a card that installs it, signs you in and starts it. See [Ops App](Ops-App).

### Your own MCP servers

MCP is a common way to give an assistant tools. If you run a server that speaks it, Claude and Codex can use it through Squelch: ask him about your website and he can look. None is added for you.

Go to **Settings > Accessibility > Squelch**, press **Choose** beside **Your own MCP servers**, then **Add a server**. Give it a short name, then either:

- a web address starting with `https://`, and its key if it needs one
- a command that runs it, such as `ssh me@example.com mcp`. It must sign in by itself, with an SSH key for example

The app tries it straight away and says how many tools it found.

- Tools the server marks as only reading are used freely. **Anything else asks you on the screen every time**, and shows what will be sent.
- What the server answers goes to Anthropic or OpenAI, whichever you asked.
- Use its name in your question. With **Automatic** chosen, that takes the question past the local model, which cannot use these servers.
- The list is `~/.config/aiov2_ctl/mcp-links.json`. It can hold a key, so only you can read it. If other people can, it is not used.

You can also edit that file. `words` are other words that mean this server, and `reads` names tools you know only read:

```json
{
 "version": 1,
 "servers": [
  {
   "name": "myhost",
   "title": "My Host",
   "command": ["ssh", "-T", "-o", "BatchMode=yes", "me@example.com", "mcp"],
   "words": ["website", "server"],
   "reads": ["site_get_*"]
  }
 ]
}
```

To try one from a terminal, go to the AIO folder and run `python3 tools/aio-mcp-link.py --check myhost`.

## Kit tests read aloud

Turn on **Read kit tests aloud** in **Settings > Accessibility**. A robotic voice says what each check is doing and how it went. It works offline and needs **Spoken voice** from the installer:

```bash
sudo aiov2_ctl --install --only voice
aiov2_ctl --kit-test all --speak
```

Use `--quiet` to keep one test silent. See [Reporting Problems](Reporting-Problems) for the tests themselves.

## Dictation

Press **F7** in the app, speak, and press it again. The words go where the cursor is, including Terminal and the AI Console. It never presses Enter for you.

In any other window, use `aiov2_ctl --dictate`.

The recording is turned into text on the uConsole and deleted straight away. Dictation and **Talk** need the speech recogniser. To add it, run this from the checkout as your normal user:

```bash
python3 -m ops_agent.transcribe --install
```

It understands English, and is a small recogniser, so short clear phrases work best.
