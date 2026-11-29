# Network Assessment

The `--assess` command is a defensive self-assessment of your own network. It is read-only: it looks at what the passive tools and the owner-confirmed checks already see, and turns it into plain advice. It never transmits, and it never touches the active Wi-Fi modes. It is for checking and fixing problems on your own kit, not for acting on anyone else's.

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
- **WPS**: flags access points that leave WPS on, since its push-button and PIN setup have known attacks that can recover the Wi-Fi password.
- **Evil twins and duplicates**: spots the same network name coming from more than one address, a known name turning up on a brand-new address, or one name offering more than one security setting. These are normal for a mesh or an extender, and also exactly what an impostor looks like, so you are asked to confirm they are yours.
- **Hidden names and odd beacons**: notes networks that hide their name (which is not a security control) so you can account for them.
- **Channels**: reuses the channel advice to point out congestion and the quieter channels to move to.

Each finding reads as three plain lines: what was found, why it matters, and how to fix it.

### My access points

By default `--assess` treats the access points this machine is connected to as yours, and everything else as someone else's. A finding about an access point that is not yours is shown for information only; it is never framed as something to act on. Use `--mine` to name any extra addresses that are yours, for example a second access point you are not joined to at the moment.

### devices

Inventories the hosts on your own network and flags exposed or insecure services on them: telnet (23 and 2323), SMB (445 and 139), VNC (5900), RDP (3389), raw printing (9100), MQTT (1883) and FTP (21). Each flag carries the maker of the card, where known, and a plain fix such as "disable telnet, use SSH".

Without `--yes` it only lists the hosts the system already knows, and sends nothing. With `--yes` it adds the owner-confirmed ARP sweep of your own subnet and the ordinary TCP port check, exactly the same checks as `--net sweep` and `--net ports`, which only ever run on a private network this machine is on.

### link

Follows one device's signal over a short window on one channel, reusing the same passive listening that Sense uses, and reports its signal level, any drop-outs, the trend over the window and which band it is on. It is handy for debugging a device that keeps falling off the network.

## In the Ops app

The Wi-Fi tab has a **Defensive** page. "Check my networks" runs the posture assessment and shows each finding as a card: what, why and how to fix. "Check my devices" lists your hosts, and offers the same owner-confirmation as the Network tab before it sends the sweep and port check. Nothing on the tab transmits.

See also [Wi-Fi and Bluetooth](Wi-Fi-and-Bluetooth) and [CLI Usage](CLI-Usage).

