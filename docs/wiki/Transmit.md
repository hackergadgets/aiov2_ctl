# Transmit

This kit is receive-first. Transmit is the one gated, audited path, it is off by default, and there is no transmit-capable radio fitted yet.

Every send on this project goes through one checked path, [ops_agent.txguard](SDR). The Transmit tab is a thin screen over that path: it builds a frame, shows the gating state, and runs a dry-run preview. Nothing here opens a radio.

## The one gated path

Every mode (APRS, the signalling modes, the remote-key builders, the RDS bench tone) hands its built samples to `txguard.send()`. That function checks every rail **before** a radio is ever opened, so nothing half-formed can reach an antenna. A request that breaks a rail raises a refusal and is logged; it is never transmitted.

The rails `send()` enforces:

- **Frequency guard.** A typo guard, not an authorisation gate. It allows the ISM centres and the UK amateur allocations, and nothing else, so a mistyped frequency cannot land in an aviation, marine or public-safety band. It also checks the edges of a wide signal, not just the centre.
- **Time and byte caps.** No single run transmits for longer than 30 seconds, a send is a bounded burst of at most 20 frames (never a continuous carrier), and synthesis is capped by both sample count and bytes so it cannot exhaust memory.
- **Low default power.** Gain starts at the bottom; raising it is a deliberate act.
- **Radio lock.** One transmission at a time, taken and given back under a lock, so two senders cannot key up together.
- **Audit log.** Every emission, and every dry run, is written as one line to the on-kit audit log, so a report can cite exactly what left the antenna. The log lives at `~/.local/state/aiov2/tx-audit.log`.
- **Refuse before radio.** A malformed or disallowed request raises a refusal before any radio is opened, so nothing partial is emitted.

## Dry run

`dry_run=True` validates every rail and logs the intent without transmitting. This is how the tests and the Transmit tab exercise the path: with no transmit radio fitted, the preview builds the frame, runs every rail and writes the log line, all without opening a radio. The tab's only button is **Preview (dry run)**; there is no ungated path on the screen.

A real send refuses when no transmit-capable radio is present, which is the normal state of this kit.

## The callsign gate for ham bands

A transmission on an amateur band is refused outright when no station callsign is configured. The amateur bands are the UK Ofcom allocations (so 2 m ends at 146.0 MHz, 70 cm is 430 to 440 MHz, and 4 m at 70 MHz exists). An ISM centre that also sits inside a ham band, such as 433.92 MHz in 70 cm, is treated as ISM, so the callsign gate does not apply to it.

The callsign is the station identifier (one to six letters or digits, with an optional 0 to 15 SSID). This exists because transmitting on an amateur band requires a licence for that band, and the station must identify itself. Set the callsign in **Settings > Transmit** (`tx_callsign`); the tab shows the callsign rail before any send.

## Single target, no broadcast

Every send names a single recipient. A broadcast or wildcard target (`ALL`, `QST`, `CQ`, `*`, the all-ones MAC, an empty target) is refused, so a transmission cannot be aimed at everyone by accident.

## UK and Europe defaults

- **APRS** defaults to **144.800 MHz**, the UK APRS channel (not the North American 144.390 MHz).
- The ISM centres are **315, 390, 433.92, 868.3 and 915 MHz**; the signalling and remote modes default to **433.92 MHz**, the common European ISM channel.
- The RDS bench tone uses the FM broadcast band (88 to 108 MHz) under its own guard.
- Set your Meshtastic region separately; see [LoRa Mesh](LoRa-Mesh).

## Off by default, and how to enable it

Transmit is off by default. Even when switched on, every send still passes every rail above, and with no transmit radio fitted a real send still refuses. To enable it, set your station callsign and options in **Settings > Transmit**.

## The law and your responsibility

Transmitting on the amateur bands requires a valid amateur licence for the band you use, and you must identify your station with your callsign. The frequency guard and the callsign gate reduce accidents; they do not grant permission. Staying within your licence, your region's regulations and the law is your responsibility.

## See also

- [SDR](SDR) for the receive side.
- [LoRa Mesh](LoRa-Mesh) for the mesh radio and its own send controls.
