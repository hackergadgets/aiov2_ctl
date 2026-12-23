# Squelch, Voice and Dictation

Squelch is a small pixel face you can talk or type to. The same voice can read kit tests aloud, and dictation types what you say into any box. Speech is turned into text on the uConsole.

Everything here is off until you turn it on. The microphone listens only after you ask it to, and shows a face while it does.

## Squelch

Turn on **Show Squelch** in **Settings > Accessibility**, then press the face at the top right. Press **Talk** and speak, or type.

| Say something like | What happens |
| --- | --- |
| "open the map" | opens that tab |
| "tune to 98.8" | tunes the SDR and shows a small card |
| "CB channel 19" | tunes the SDR to that CB channel |
| "play BBC Radio Sheffield" | plays that station over the internet |
| "find jazz stations" | lists internet radio stations |
| "stop" | stops the sound |
| "turn on GPS" | asks you on the screen, then switches the power rail |

Squelch **cannot transmit**. It never sends a mesh message or keys a radio, however you ask.

### Who answers

1. **Fixed rules** handle common requests straight away, offline.
2. **The local model** handles ordinary wording, offline, when you have installed one.
3. **Claude or Codex** can be asked for the rest if you have signed in to one. Your words go over the internet to that company. Squelch asks you before the first time.

Choose Automatic, Local model, Claude or Codex in the same settings card. **Speak replies** turns the robotic voice on or off for short answers.

An assistant gets the uConsole's own controls and no others: it cannot use a shell or browse the web. It can read what those controls report, such as the battery, radios and stations.

### Add the local model

Choose **Local AI model** in the installer or in **Settings > Features**, or run:

```bash
sudo aiov2_ctl --install --only localai
```

It is a download of about 1.2 GB, so it asks you a second time. The engine is then built on the uConsole, which took under six minutes on a CM5 and will take longer on a CM4. It needs 4 GB of memory or more.

The model loads as you open Squelch, in about ten seconds. On a CM5 most answers then took one to two seconds. It leaves memory again after three minutes without a question. It is a small model, so check anything that matters.

### Sign in to Claude or Codex

Open the **AI Console** tab. Each has a card that installs it, signs you in and starts it. See [Ops App](Ops-App).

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
