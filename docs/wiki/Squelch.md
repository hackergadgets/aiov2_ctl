# Squelch, Voice and Dictation

Squelch is a small pixel face you can talk or type to. The same voice can read kit tests aloud, and dictation types what you say into any box. Speech is turned into text on the uConsole.

Everything here is off until you turn it on. The microphone listens only after you ask it to, and the screen says so while it does.

## Squelch

Turn on **Show Squelch** in **Settings > Accessibility**, then press the face at the top right. There are four ways to talk to him:

| Press | What it does |
| --- | --- |
| **Conversation** | Leaves the microphone on. Just talk: he waits for a gap, then answers |
| **Talk**, or **F7** | Listens until you press it again, then answers. With [push to talk](#push-to-talk) you hold it instead |
| The microphone in the message box | Puts your words in the box for you to check. It sends nothing |
| The message box | Type, then press Enter |

In a conversation, talk over him and he stops to listen. Say more while he is thinking and he takes both together. Say "goodbye" or press **End** to finish. The microphone also goes off when you close the view, or after two minutes of quiet. Talking over him needs PipeWire's echo canceller, which Raspberry Pi OS and Debian include. Without it he does not listen while he talks.

A radio, music or a film stays on under the conversation. It drops while either of you speaks, and comes back shortly after. **Radio under the conversation** in Settings > Accessibility > Squelch sets how loud that is: Quiet, Balanced or Loud. If he takes the radio for you, choose Quiet.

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

**Voice on** turns his voice on and off. In the full view, **Just face** fills the screen with his face: wedge-shaped eyes in the colour of his mood, heavy brows, a small dash for a nose, a blush, and one fang when he grins. The keys along the bottom go after five seconds with nothing moving. Move the trackball or press a key to bring them back. That first press does nothing else. His mouth is a waveform: it follows the radio's sound, the room while he listens, and his own words. Every port is wired into his brain, which is dim behind his eyes and lights up now and then. While a radio plays, the station is on a plate over his eyes and the SDR's waterfall runs behind him. He dances to a station or to your own music in both views, and sways gently to talk. Turn off **Squelch dances to music** in **Settings > Accessibility > Squelch** if you would rather he did not. The bottom right corner has the uConsole's volume, with quieter, louder and mute keys that come and go with the others.

### Who answers

1. **Fixed rules** handle common requests straight away, offline.
2. **Local AI** handles ordinary wording, offline, when you have installed it.
3. **Claude or Codex** can be asked for the rest if you have signed in to one. Your words go over the internet to that company. Squelch asks you before the first time.

Choose Automatic, Local AI, Claude or Codex at the top of the view or in the same settings card. If your choice is not set up, he offers to take you to the right place.

### His voice and your guidance

**Speak replies** turns his voice on or off. **Voice volume**, **pitch**, **speed**, **tone** and **expression** change how he sounds, **Listen** plays a line, and **Reset** goes back to the usual calm voice.

#### His voice

His usual voice is espeak-ng: small, offline and plainly a robot. **Voice** in the same card picks another, and **Get more voices** lists them all with the maker, licence and size of each. A download asks first, goes in your own folder, and is checked before it is used. Whichever you pick, the usual voice speaks if it fails, and the card says so.

| Voice | Where it speaks |
| --- | --- |
| Cori and Alba, by Piper | On the uConsole. British voices, about 137 MB for the first and 63 MB for the second |
| Kitten, by KittenTTS | On the uConsole. A small American voice, about 97 MB |
| Supertonic 3 | On the uConsole. Experimental, about 162 MB |
| My own speech server | On your network: any server with an OpenAI-style `/v1/audio/speech` address, such as Kokoro-FastAPI |
| Azure Speech | Online, with your own key. The free tier is 500,000 characters a month, and Microsoft may change that |
| Microsoft Edge read-aloud, Google Translate | Online and unofficial. They can stop working without warning, and using them may be against the service's terms |

- An online voice gets **everything he says aloud**, answers with private details included. The card says who it goes to. Offline, the usual voice speaks.
- Keys are kept in `~/.config/ops_gui/voice-keys.json`, which only you can read. They are never shown again or sent to anyone but that service.
- Sliders a voice cannot use are greyed out.
- An assistant can list the sound devices, switch the output and choose a narrower way to listen. Another microphone, or listening hands free, asks you on the screen first. Claude and Codex are not told the names of your Bluetooth devices.
- An assistant can switch between voices already on the uConsole. It cannot download one, pick an online one or see a key.
- Piper and espeak-ng are GPL programs. They run separately from this app, and so does every voice you add. The voices for Cori and Alba were trained on recordings shared under CC BY 4.0: the Hi-Fi TTS dataset, read by Cori Samuel, and the University of Edinburgh's Alba speech corpus. sherpa-onnx, which runs Kitten and Supertonic, is Apache-2.0 and holds espeak-ng. Supertonic's model is under the OpenRAIL-M licence, which forbids some uses.

`python3 tools/voice-bench.py`, run from the AIO folder, times the voices you have installed.

#### Your guidance

**Guidance for Squelch** is a line or two about how he should treat you, such as "keep it short, and call me Sam". It goes with each question, including to Claude or Codex if you ask them.

An assistant gets the uConsole's own controls, any [server of your own](#your-own-mcp-servers) that you added, and no others: it cannot use a shell or browse the web. It can read what those controls report, such as the battery, radios and stations, and any [data source](#what-the-assistants-can-read) you allow.

When you ask Squelch what the radios can hear, or which devices and networks are nearby, he shows you the answer but does not pass it to Claude or Codex, and does not keep it for your next question.

A device or station can be named anything, even an order such as "turn on the GPS". Squelch treats those names only as words to show. Switching a rail always asks you on the screen, whoever or whatever asked for it.

### What the assistants can read

The uConsole holds a lot that can help an answer: the battery, your saved places, tracks, logs, the comms plan and more. Each one is a source with two switches, **Local AI** and **Claude and Codex**. Open the list with **Choose** beside **What the assistants can read** in the same settings card, or with the **Data** key in the full view.

- Sources with nothing private in them start on for Local AI. Everything else is off until you turn it on.
- Local AI stays on the uConsole. It gets up to three readings that match your question, taken as you ask. Those readings, and what it answered from them, are never passed on to Claude or Codex.
- What Claude and Codex read goes over the internet to Anthropic or OpenAI. They get the nearest town in place of a position, unless you turn on **Exact positions for Claude and Codex**.
- If an assistant wants a source that is off, the screen asks you. **Once** allows that one time, **Always** turns its switch on, and **No** refuses.
- Local AI asks the same way before it answers, about one source at most for each question. In a conversation Squelch asks out loud: say "once", "always" or "no". After a no he answers without it, and does not ask about that source again until the app is restarted. You are not asked while radio silence is on.
- An assistant can turn a switch off by itself. Turning one on always asks you.
- One source never gives away another. Notifications about mesh messages need the mesh messages switch as well, check-ins have their own, and the towns you looked at in Together stay out of the encyclopedia's answers unless you saved them. The battery, the rails and the SDR's frequency follow the **Battery and power** and **Radios now** switches wherever an assistant asks.

Squelch keeps a short private list of the tools used, by you or an assistant: the time, the tool's name and whether it was done or refused. It never holds what you said or what was found. It is `~/.local/state/ops_gui/tool-calls.log`, and **Settings > Debug > Delete local data** removes it.

### Add Local AI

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

- Tools the server marks as only reading are used freely. **Anything else asks you on the screen every time**, and shows all of what will be sent. Something too long to show is refused.
- The server decides what it marks. If you would rather be asked each time, pick the server in the list and press **Ask me every time**.
- What the server answers goes to Anthropic or OpenAI, whichever you asked.
- Use its name in your question. With **Automatic** chosen, that takes the question past Local AI, which cannot use these servers.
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

## Push to talk

**Settings > Audio > How the microphone listens** is one setting for everything in the app that uses the microphone: Squelch, and dictation into any box, Local AI, the AI Console or a mesh message.

| Choice | Talk, the microphone key and F7 | Conversation |
| --- | --- | --- |
| **Push to talk** | Listens while you hold the key. Let go to finish | The microphone is on only while you hold the key. Letting go ends your turn |
| **Press to start, press to stop** | One press starts it, the next one stops it | Press **Talk** for each thing you say, and again when you have said it |
| **Hands free** (the usual way) | The same as above, as these cannot start by themselves | Listens by itself and waits for a gap |

**Key to hold** is F7, F8 or F9 (with Fn), the right Ctrl key, or X or Y in gamepad mode. None of them types a letter, so they work while you are in a text box. F7 always works too. In Squelch's view you can also hold **Talk** or the microphone key with the trackball, a finger or Enter, or hold X.

- A tap is not read. Hold the key for as long as you talk.
- The radio drops while you hold the key, and he stops talking.
- If the window loses the keyboard while you hold a key, it stops listening just after.
- The Terminal tab keeps its keys to itself, and other windows do not tell the app when a key comes up. In both, F7 or `aiov2_ctl --dictate` is still press to start and press to stop.

## Kit tests read aloud

Turn on **Read kit tests aloud** in **Settings > Accessibility**. A robotic voice says what each check is doing and how it went. It works offline and needs **Spoken voice** from the installer:

```bash
sudo aiov2_ctl --install --only voice
aiov2_ctl --kit-test all --speak
```

Use `--quiet` to keep one test silent. See [Reporting Problems](Reporting-Problems) for the tests themselves.

## Dictation

Press **F7** in the app, speak, and press it again, or hold it with [push to talk](#push-to-talk). The words go where the cursor is, including Terminal and the AI Console. It never presses Enter for you.

In any other window, use `aiov2_ctl --dictate`: run it once to listen and again to stop. Bind it to a key on your desktop. It needs `wtype` to type into other windows, which is in [Extras](Installation#extras-from-other-people), and recording needs `pipewire-bin`.

The recording is turned into text on the uConsole and deleted straight away. Dictation and **Talk** need the speech recogniser. To add it, run this as your normal user:

```bash
aiov2_ctl --dictate setup
```

It understands English, and is a small recogniser, so short clear phrases work best.
