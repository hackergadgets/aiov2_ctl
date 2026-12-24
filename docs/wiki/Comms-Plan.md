# Comms Plan

A tab for how your group keeps in touch: a PACE plan, check-in times, contacts, repeaters and a list of channels worth knowing. It is receive only. Nothing here can key a radio or send a message.

Off by default. Turn it on in **Settings > Tabs > Comms plan**, and a **Comms plan** tab appears. Turning it off hides the tab and keeps the plan.

## The five sections

| Section | What it holds |
|---|---|
| **PACE** | Four ways to reach each other, tried in this order: Primary, Alternate, Contingency, Emergency. Each has a method and details |
| **Check-ins** | A time, who should be listening, how, and a note. Kept in time order |
| **Contacts** | A name, call sign, how to reach them, and a note |
| **Repeaters** | A name, the output and input frequencies in MHz, the tone, and a note |
| **Channels** | A fixed list to listen to, with who may transmit on each |

Choose a section along the top. Press Enter on a line to change it, or use **Add**, **Edit** and **Remove**. Times are 24 hour local time, and you can type 1830, 18.30 or 18:30.

The line above the list says when the next check-in is. It does not sound an alarm or send a notice. The **Check-in** tile for Home shows the next time and never who it is with. Turn it on in the **Home tiles** card in **Settings > General**.

## Listening

Press Enter on a channel, or **Listen** on a repeater, to open the SDR tab and tune to it. A repeater is tuned to its output in narrow FM. You need a receiver, and the usual question about its power rail still comes first.

The channels are for the UK: PMR446, the emergency, calling and mobile CB channels, marine channel 16, some amateur calling frequencies and the air emergency frequency. The line under the list gives the rule for transmitting, says whether the channel is open to listen to, and names the source. Check the rules where you are.

## Where it is kept

The plan is one file, `~/.config/ops-agent/comms/plan.json`, that only your user can open. It is not encrypted.

- It is never put in problem reports, recovery bundles or MQTT, and there is no export.
- Assistants cannot read it until you turn that on or say yes on the screen. See [what the assistants can read](Squelch#what-the-assistants-can-read).
- If part of the file is damaged, the next save keeps the original beside it. If a newer version of the app wrote it, it is shown but not changed.
