"""A made-up sound server for tests: it answers `pactl` and `wpctl` in their own words, and remembers what it was told."""

PIPEWIRE_INFO = """Server String: /run/user/1000/pulse/native
Library Protocol Version: 35
Server Protocol Version: 35
Is Local: yes
Server Name: PulseAudio (on PipeWire 1.4.2)
Server Version: 15.0.0
Default Sample Specification: float32le 2ch 48000Hz
Default Channel Map: front-left,front-right
Default Sink: {sink}
Default Source: {source}
Cookie: 7a1c:55e0
"""

SINK = """Sink #{number}
\tState: SUSPENDED
\tName: {name}
\tDescription: {label}
\tDriver: PipeWire
\tSample Specification: s16le 2ch 48000Hz
\tChannel Map: front-left,front-right
\tOwner Module: 4294967295
\tMute: {mute}
\tVolume: front-left: {raw} /  {level}% / -20.81 dB,   front-right: {raw} /  {level}% / -20.81 dB
\t        balance 0.00
\tBase Volume: 65536 / 100% / 0.00 dB
\tMonitor Source: {name}.monitor
\tLatency: 0 usec, configured 0 usec
\tFlags: HARDWARE DECIBEL_VOLUME LATENCY
\tProperties:
\t\talsa.card = "1"
\t\tnode.nick = "Name: not this one"
\t\tdevice.class = "sound"
\t\tnode.name = "{name}"
\t\tmedia.class = "Audio/Sink"
\tPorts:
\t\tanalog-output-speaker: Speakers (type: Speaker, priority: 10000, availability unknown)
\tActive Port: analog-output-speaker
\tFormats:
\t\tpcm

"""
SOURCE = """Source #{number}
\tState: RUNNING
\tName: {name}
\tDescription: {label}
\tDriver: PipeWire
\tSample Specification: s16le 1ch 48000Hz
\tChannel Map: mono
\tOwner Module: 4294967295
\tMute: {mute}
\tVolume: mono: {raw} /  {level}% / -8.00 dB
\t        balance 0.00
\tBase Volume: 65536 / 100% / 0.00 dB
\tMonitor of Sink: {of}
\tLatency: 0 usec, configured 0 usec
\tFlags: HARDWARE HW_MUTE_CTRL HW_VOLUME_CTRL DECIBEL_VOLUME LATENCY
\tProperties:
\t\tdevice.class = "{kind}"
\t\tnode.name = "{name}"
\tFormats:
\t\tpcm

"""

SPEAKER = "alsa_output.platform-107c000000.audio.stereo-fallback"
HDMI = "alsa_output.platform-107c701400.hdmi.hdmi-stereo"
HEADSET = "bluez_output.AA_BB_CC_DD_EE_01.1"
USB_MIC = "alsa_input.usb-C-Media_Electronics_Inc._USB_PnP_Sound_Device-00.mono-fallback"
BT_MIC = "bluez_input.AA:BB:CC:DD:EE:01"
ECHO = "aio-squelch-mic"
OUTPUTS = ((SPEAKER, "Built-in Audio Stereo", 45), (HDMI, "Built-in Audio Digital Stereo (HDMI)", 40))
INPUTS = ((USB_MIC, "USB PnP Sound Device Mono", 74),)

PLAIN_SINKS = """Sink #0
\tState: IDLE
\tName: alsa_output.pci-0000_00_1f.3.analog-stereo
\tDescription: Built-in Audio Analog Stereo
\tDriver: module-alsa-card.c
\tMute: no
\tVolume: front-left: 26214 /  40% / -23.88 dB,   front-right: 39322 /  60% / -13.31 dB
\t        balance 0.33
\tBase Volume: 65536 / 100% / 0.00 dB
\tMonitor Source: alsa_output.pci-0000_00_1f.3.analog-stereo.monitor
\tProperties:
\t\tdevice.description = "Built-in Audio"
\t\tdevice.class = "sound"
"""
PLAIN_SOURCES = """Source #0
\tState: IDLE
\tName: alsa_output.pci-0000_00_1f.3.analog-stereo.monitor
\tDescription: Monitor of Built-in Audio Analog Stereo
\tMute: no
\tVolume: front-left: 65536 / 100% / 0.00 dB,   front-right: 65536 / 100% / 0.00 dB
\tMonitor of Sink: alsa_output.pci-0000_00_1f.3.analog-stereo
\tProperties:
\t\tdevice.class = "monitor"

Source #1
\tState: RUNNING
\tName: alsa_input.pci-0000_00_1f.3.analog-stereo
\tDescription: Built-in Audio Analog Stereo
\tMute: yes
\tVolume: front-left: 84937 / 130% / 6.75 dB,   front-right: 84937 / 130% / 6.75 dB
\t        balance 0.00
\tMonitor of Sink: n/a
\tProperties:
\t\tdevice.class = "sound"
"""

WPCTL = """PipeWire 'pipewire-0' [1.4.2, kit@uconsole, cookie:123]
 └─ Clients:
        33. WirePlumber                         [1.4.2, kit@uconsole, pid:900]

Audio
 ├─ Devices:
 │      45. Built-in Audio                      [alsa]
 │
 ├─ Sinks:
 │  *   55. Built-in Audio Stereo               [vol: 0.45]
 │      56. Built-in Audio Digital Stereo (HDMI) [vol: 0.40 MUTED]
 │
 ├─ Sources:
 │  *   57. USB PnP Sound Device Mono           [vol: 0.74]
 │      58. Squelch                             [vol: 1.00]
 │
 ├─ Filters:
 │
 └─ Streams:

Video
 ├─ Devices:
 │
 ├─ Sources:
 │  *   70. Camera                              [vol: 1.00]
 │
 └─ Streams:

Settings
 └─ Default Configured Devices:
"""
NAMES = {"55": SPEAKER, "56": HDMI, "57": USB_MIC, "58": ECHO, "70": "camera"}


class Server:
    """What `run` and `which` need to be. `streams` is {number: name of the output it plays on}."""

    def __init__(self, up=True):
        self.up, self.asked = up, []
        self.outputs, self.inputs = [list(row) for row in OUTPUTS], [list(row) for row in INPUTS]
        self.muted, self.sink, self.source = set(), SPEAKER, USB_MIC
        self.streams = {"81": SPEAKER, "82": HDMI}

    def which(self, name):
        return "/usr/bin/" + name if name in ("pactl", "parecord", "pacat") else None

    def number(self, name):
        rows = [row[0] for row in self.outputs + self.inputs]
        return str(55 + rows.index(name)) if name in rows else "0"

    def changes(self):
        return [" ".join(argv[1:]) for argv in self.asked if argv[1].startswith(("set-", "move-"))]

    def listing(self, rows, form):
        return "".join(form.format(number=self.number(name), name=name, label=label, level=level, raw=level * 655, of="n/a", kind="sound",
                                   mute="yes" if name in self.muted else "no") for name, label, level in rows)

    def run(self, argv):
        self.asked.append(argv)
        if not self.up:
            return None
        what, rest = argv[1], argv[2:]
        if what == "info":
            return PIPEWIRE_INFO.format(sink=self.sink, source=self.source)
        if argv[1:] == ["list", "sinks"]:
            return self.listing(self.outputs, SINK)
        if argv[1:] == ["list", "sources"]:
            copy = SOURCE.format(number=1, name=SPEAKER + ".monitor", label="Monitor of Built-in Audio Stereo", level=100, raw=65536, of=SPEAKER,
                                 kind="monitor", mute="no")
            echo = SOURCE.format(number=2, name=ECHO, label="Squelch", level=100, raw=65536, of="n/a", kind="sound", mute="no")
            return copy + echo + self.listing(self.inputs, SOURCE)
        if argv[1:] == ["list", "short", "sink-inputs"]:
            return "".join(f"{stream}\t{self.number(name)}\t80\tPipeWire\tfloat32le 2ch 48000Hz\n" for stream, name in self.streams.items())
        if what == "set-default-sink":
            self.sink = rest[0]
        elif what == "set-default-source":
            self.source = rest[0]
        elif what == "move-sink-input":
            self.streams[rest[0]] = rest[1]
        elif what == "set-source-volume":
            next(row for row in self.inputs if row[0] == rest[0])[2] = int(rest[1][:-1])
        elif what == "set-source-mute":
            (self.muted.add if rest[1] == "1" else self.muted.discard)(rest[0])
        elif what == "get-sink-volume":
            return f"Volume: front-left: 1 / {next(row[2] for row in self.outputs if row[0] == self.sink)}% / 0 dB"
        elif what == "get-sink-mute":
            return "Mute: no"
        return ""
