# Network Assessment

The `--assess` command is a defensive self-assessment of your own network. It is read-only: it looks at what the passive tools and the owner-confirmed checks already see, and turns it into plain advice. It sends nothing unless you confirm the device check, and it never touches the active Wi-Fi modes. It is for checking and fixing problems on your own kit, not for acting on anyone else's.

## Three modes, one radio

The Wi-Fi tools fall into three modes. It helps to keep them apart.

- **Passive** listens only. A scan, a survey and Sense all just read what is already in the air and send nothing. This is the default and needs no permission beyond root for monitor mode.
- **Defensive** is this page. It reasons over the passive data and the owner-confirmed LAN checks to tell you where your own network is weak and how to fix it. It still sends nothing of its own, except the LAN checks you confirm.
- **Offensive** is the opt-in active testing path, kept well away from here. `--assess` never calls it.

`--assess` lives entirely in the first two modes.

## What it checks

```bash
aiov2_ctl --assess posture [--mine aa:bb:cc:dd:ee:ff,...] [--json]
aiov2_ctl --assess devices [--iface eth0] [--yes] [--json]
aiov2_ctl --assess link --bssid AA:BB:CC:DD:EE:FF [--channel 6] [--seconds 20] [--json]
```

### posture

Looks at the access points around you, with a focus on the ones that are yours.

- **Encryption**: classifies each network as Open, WEP, WPA, WPA2, WPA3, OWE or Enterprise, and flags the weak ones. Open and WEP are serious; the original WPA with TKIP is worth replacing.
- **Management frames**: flags your networks that do not protect them (802.11w), since that is what lets someone knock your devices off.
- **WPS**: flags access points that leave WPS on, since its push-button and PIN setup have known attacks that can recover the Wi-Fi password.
- **Evil twins and look-alikes**: spots the same network name coming from more than one address, a known name turning up on a brand-new address, or one name offering more than one security setting. A router's own 2.4 and 5 GHz radios, and a mesh node of yours, are recognised as one piece of kit (same vendor, a near address and the same security) and collapsed into a single calm row, rather than each reading as a twin. But a weak or open access point wearing your own network's name is flagged hard as a possible evil twin, because that is just what an impostor looks like. On any look-alike finding, **Look closer** opens a drill-down (below).
- **Hidden names and odd beacons**: notes networks that hide their name (which is not a security control) so you can account for them.
- **Channels**: reuses the channel advice to point out congestion and the quieter channels to move to.

Each finding reads as three plain lines: what was found, why it matters, and how to fix it.

### Look closer

On a look-alike finding, **Look closer** builds a dossier for that one access point from the passive scan alone: its address and vendor, the bands and security it shows, how it compares with the network you know, and a plain, rule-based verdict, from "could not be judged yet" up to "likely an evil twin", with what to do next. It still sends nothing and transmits nothing.

An opt-in **Ask Claude** layer can reason over that same dossier for a second opinion in plain words. It is off unless you switch it on and add an API key in Settings > Wi-Fi, and the drill-down never calls it by itself. What it sends is the passive finding already on your screen, and nothing else.

### My access points

By default `--assess` treats the access points this machine is connected to as yours, and everything else as someone else's. A finding about an access point that is not yours is shown for information only; it is never framed as something to act on. Use `--mine` to name any extra addresses that are yours, for example a second access point you are not joined to at the moment.

### devices

Inventories the hosts on your own network and flags exposed or insecure services on them: telnet (23 and 2323), SMB (445 and 139), VNC (5900), RDP (3389), raw printing (9100), MQTT (1883) and FTP (21). Each flag carries the maker of the card, where known, and a plain fix such as "disable telnet, use SSH".

Without `--yes` it only lists the hosts the system already knows, and sends nothing. With `--yes` it adds the owner-confirmed ARP sweep of your own subnet and the ordinary TCP port check, exactly the same checks as `--net sweep` and `--net ports`, which only ever run on a private network this machine is on.

### link

Follows one device's signal over a short window on one channel, reusing the same passive listening that Sense uses, and reports its signal level, any drop-outs, the trend over the window and which band it is on. It is handy for debugging a device that keeps falling off the network.

## In the Ops app

The Wi-Fi tab has a **Defensive** page. "Check my networks" runs the posture assessment and shows each finding as a card: what, why and how to fix. A look-alike finding carries a **Look closer** button for its drill-down, with **Ask Claude** as well once you have switched it on. "Check my devices" lists your hosts, and offers the same owner-confirmation as the Network tab before it sends the sweep and port check. Nothing else on the page sends anything.

The Network tab has more for a network you own: **Listen 30s**, **Sweep my subnet**, **Check ports**, **Scan** (Quick, Profile, Deep or Gentle) and a **Speed test** against your own server. All but Listen send traffic. See [Network](Ops-App#network). These checks are bench tested.

See also [Wi-Fi and Bluetooth](Wi-Fi-and-Bluetooth) and [CLI Usage](CLI-Usage).

## Passive traffic and MQTT

On Network, enable the passive traffic monitor in Settings > Network and start listening on your authorised private wired subnet. Traffic summaries are shown live; no packet capture is saved. The same Network tab shows MQTT bridge connection status. Broker settings are in Settings > Network.

See [CLI Usage](CLI-Usage) for headless tools.

## Network scan report

After running a scan on the Network tab, press **Report** to open a draft report of the last result. The app includes the scan details and results and saves the HTML as `report.html` in the scan's output folder. Review it before sharing.

<!-- image: network-scan-report.png - the draft HTML network scan report -->
