# MeshCore

MeshCore is a second mesh engine for the LoRa radio, offered inside the [LoRa tab](LoRa-Mesh) as an alternative to Meshtastic. It is opt-in, and like the rest of the LoRa tab it receives first: sending stays gated and off by default. It is bench tested.

## Opt-in, in two steps

MeshCore is not shown until you ask for it:

1. **Offer it at all.** Turn on **MeshCore as an engine** in Settings > Mesh and GPS. Off (the default), the LoRa tab is Meshtastic only and nothing changes.
2. **Choose it in the tab.** The LoRa tab then has a **Mesh on the LoRa radio** picker: MeshCore or Meshtastic. The tab shows which one is in charge ("Radio owned by: MeshCore").

One mesh has the radio at a time. Switching to MeshCore stops `meshtasticd` and waits for it to let go of the radio first; switching back starts `meshtasticd` again. The LoRa rail still decides whether the radio runs at all.

If you run a MeshCore program of your own instead, set **Radio owner** in Settings > LoRa so this app leaves the radio to it. See [Who the radio belongs to](LoRa-Mesh#who-the-radio-belongs-to).

## Receiving first

As with Meshtastic, receiving is the default. MeshCore runs as a plain companion: it never repeats, shares no position and answers no telemetry. Those settings are locked on each time it connects, and if the radio's settings cannot be read it refuses to connect rather than guess they are off.

## Sending stays gated and off

Sending has two gates, both off by default:

- **Allow sending on MeshCore** in Settings > Mesh and GPS must be on before the MeshCore engine may transmit at all. Off, it is listen only.
- The tab's own **Allow sending** switch, as on the Meshtastic path, has to be turned on each time, because a message goes out over the air.

Until both are on, a send is refused and the tab reports it; nothing goes out. A MeshCore message is at most 133 bytes of text, and the tab says when a message is too long before you send.

## Why choose one or the other

- **Meshtastic** is the default and needs nothing extra beyond `meshtasticd`.
- **MeshCore** is there if your mesh runs MeshCore radios. It needs the MeshCore companion client installed; it is imported only if present and never bundled, because its licence could not be confirmed here.

See [LoRa Mesh](LoRa-Mesh) for the tab itself, its pages and the send flow.
