"""
Defensive Wi-Fi drill-down: a dossier for ONE look-alike finding.

The posture report (ops_gui.assess) raises a card for a suspicious SSID and
hands back a `subject` BSSID. This module turns that one subject into a dossier:
every access point now announcing the same name, what each one is, and a
rule-based verdict in plain words. It is the "Look closer" behind a finding.

Everything here is read-only reasoning over data the passive scan already
produced (the same AP rows ops_gui.assess works on). It sends no frame, makes no
network request, calls no model and needs no API key. It never reaches the
active Wi-Fi modes. Pure, so it can be tested without a radio or a screen.

Dossier shape (the return of explain), kept deliberately stable so an opt-in
external-reasoning layer could be bolted on later WITHOUT changing this file:

    {
      "subject":    "aa:bb:cc:dd:ee:ff",   # the BSSID asked about
      "ssid":       "Home",                # the name it shares, or ""
      "ownership_known": True,             # did we know which APs are yours
      "evidence": [                        # one row per BSSID sharing the SSID
        {
          "bssid": "...", "vendor": "aa:bb:cc", "band": "2.4 GHz",
          "channel": 6, "signal": -52,
          "security_class": "wpa2", "security_grade": "ok",
          "mine": False, "same_device_as_mine": True, "is_subject": True,
        }, ...
      ],
      "verdict":    "own_router",          # own_router | benign_mesh |
                                           # unknown_lookalike | likely_evil_twin
      "confidence": "high",                # low | medium | high
      "summary":    "A plain paragraph ...",
      "reasons":    ["...", ...],          # structured reasons behind the verdict
      "actions":    ["...", ...],          # what the owner can do, passively
    }

    # ---- external-reasoning seam -------------------------------------------
    # The structured `evidence` + `verdict`/`confidence`/`reasons` are kept
    # separate from the prose `summary`/`actions` on purpose. An opt-in layer
    # (owner's choice, a separate decision) could take this dossier and return a
    # richer narrative, WITHOUT this module ever calling out: no HTTP, no model,
    # no API key lives here, and none should be added. Pass the dossier out;
    # never let a reasoning layer reach back into the radio.
"""
from . import assess


def _signal_of(ap):
    """The AP's signal in dBm, from whichever key the scan used, or None."""
    for key in ("signal_dbm", "signal", "dbm"):
        v = ap.get(key)
        if isinstance(v, (int, float)):
            return v
    return None


def _ssid_of(ap):
    return (ap.get("ssid") or "").strip()


def _find_subject(subject, aps):
    """The AP row for the subject BSSID, or None."""
    want = assess.norm_bssid(subject)
    if not want:
        return None
    for ap in aps:
        if assess.norm_bssid(ap.get("bssid")) == want:
            return ap
    return None


def _evidence_row(ap, owned_aps, my, subject_norm):
    bssid = assess.norm_bssid(ap.get("bssid"))
    klass, grade = assess.classify_encryption(ap.get("security"))
    same_device = any(assess.same_radio_group(bssid, ob, ap, oap)
                      for ob, oap in owned_aps.items() if ob != bssid)
    return {
        "bssid": bssid,
        "vendor": assess._oui(bssid),
        "band": assess.band_of_channel(ap.get("channel")),
        "channel": ap.get("channel"),
        "signal": _signal_of(ap),
        "security_class": klass,
        "security_grade": grade,
        "mine": bssid in my,
        "same_device_as_mine": same_device,
        "is_subject": bssid == subject_norm,
    }


def explain(subject, aps, networks=None, registry=None, my_bssids=None, connected=None):
    """Build the drill-down dossier for one subject BSSID. Pure and deterministic.

    `aps` is the passive scan's AP rows (ssid, bssid, channel, signal_dbm,
    security, ...), exactly as ops_gui.assess consumes them. `my_bssids`/
    `connected` say which APs are the owner's own. `networks` and `registry` are
    accepted for parity with assess.posture_report and future use.
    """
    aps = [a for a in (aps or []) if isinstance(a, dict)]
    subject_norm = assess.norm_bssid(subject)
    my = assess.detect_my_aps(aps, my_bssids, connected)
    ownership_known = bool(my)

    subject_ap = _find_subject(subject_norm, aps)
    ssid = _ssid_of(subject_ap) if subject_ap else ""

    # Every AP sharing the subject's SSID (the subject included). With no SSID we
    # fall back to the subject alone, so the dossier is still well formed.
    if ssid:
        group = [a for a in aps if _ssid_of(a) == ssid and assess.norm_bssid(a.get("bssid"))]
    else:
        group = [subject_ap] if subject_ap else []

    owned_aps = {assess.norm_bssid(a.get("bssid")): a
                 for a in group if assess.norm_bssid(a.get("bssid")) in my}

    evidence = [_evidence_row(a, owned_aps, my, subject_norm) for a in group]
    evidence.sort(key=lambda r: (not r["is_subject"], not r["mine"], r["bssid"]))

    verdict, confidence, reasons, actions = _judge(
        subject_norm, subject_ap, ssid, evidence, owned_aps, ownership_known)
    summary = _summary(ssid, subject_norm, verdict, evidence, ownership_known)

    return {
        "subject": subject_norm,
        "ssid": ssid,
        "ownership_known": ownership_known,
        "evidence": evidence,
        "verdict": verdict,
        "confidence": confidence,
        "summary": summary,
        "reasons": reasons,
        "actions": actions,
    }


def _judge(subject_norm, subject_ap, ssid, evidence, owned_aps, ownership_known):
    """The rule-based verdict. Returns (verdict, confidence, reasons, actions)."""
    subj = next((r for r in evidence if r["is_subject"]), None)

    if subject_ap is None or subj is None:
        return ("unknown_lookalike", "low",
                ["The subject address was not in the current scan, so there is nothing to compare."],
                ["Re-run the scan near where the network is heard, then look closer again."])

    if subj["mine"]:
        return ("own_router", "high",
                ["This is an address you have marked as your own."],
                ["Nothing to do. This is your own access point."])

    if not ownership_known:
        return ("unknown_lookalike", "medium",
                ["You have not marked any access point as yours, so ownership cannot be judged.",
                 f'Several radios announce "{ssid}", which is normal for a mesh but also what a clone looks '
                 f'like.' if len(evidence) > 1 else f'Only one radio announces "{ssid}" right now.'],
                ["Mark your own access points (connect to your network, or pass their addresses) and look "
                 "closer again so this can tell yours apart.",
                 "Do not treat this as hostile on name alone."])

    # Ownership is known and the subject is foreign.
    if subj["same_device_as_mine"]:
        return ("own_router", "high",
                ["Same vendor prefix, an address right next to one of yours and the same security: this is one "
                 "of your own routers putting the name on another band, or an adjacent mesh node.",
                 "A look-alike would not usually sit on your vendor's prefix one address away."],
                ["Nothing to do. Mark this address as yours so it stops being flagged."])

    owned_secured = any(r["security_grade"] in ("ok", "strong") for r in evidence if r["mine"])
    if subj["security_class"] == "open" and owned_secured:
        return ("likely_evil_twin", "high",
                [f'This address broadcasts "{ssid}" with NO password while your own copy is secured.',
                 "An open clone of a secured network is the classic evil-twin lure: a device that trusts the "
                 "name joins it with no password, and whoever runs it can then watch that traffic."],
                ["Do not connect to it, and tell nearby users to ignore it.",
                 "If it is not your own kit, treat it as hostile; consider reporting it.",
                 "Stay passive: only listen, never touch or interfere with it."])

    # Same vendor as one of mine, same security, but farther than one physical
    # device (same_radio_group already said no) => a benign mesh/extender node.
    my_vendors = {r["vendor"] for r in evidence if r["mine"] and r["vendor"]}
    my_classes = {r["security_class"] for r in evidence if r["mine"]}
    if subj["vendor"] in my_vendors and subj["security_class"] in my_classes:
        return ("benign_mesh", "medium",
                ["Same vendor and the same security as your own access point, but a farther address than a "
                 "single router's two bands.",
                 "This looks like another node of your own mesh or an extender rather than a stranger."],
                ["Confirm it is your own mesh node or extender, then mark its address as yours.",
                 "If you did not add a node or extender, treat it as a look-alike and watch it."])

    return ("unknown_lookalike", "medium",
            [f'A foreign address is announcing your network name "{ssid}" on a different vendor prefix.',
             "It is secured, so it is not the open evil-twin trap, but it is not obviously your own kit either."],
            ["Check whether it is yours (a mesh node or extender you forgot).",
             "If it is not yours, do not act on another party's radio; just keep an eye on it.",
             "Stay passive: only listen, never touch it."])


def _summary(ssid, subject_norm, verdict, evidence, ownership_known):
    """A plain-words paragraph tying the verdict to the evidence."""
    name = f'"{ssid}"' if ssid else "this network"
    n = len(evidence)
    others = max(n - 1, 0)
    heard = (f"{n} access points now announce {name}" if n > 1
             else f"only {subject_norm} announces {name} right now")
    phrases = {
        "own_router":
            f"{subject_norm} looks like your own router or mesh node showing {name} on another band. "
            f"{heard.capitalize()}; this one shares your vendor and sits next to an address you own, so it is "
            f"not a separate device to worry about.",
        "benign_mesh":
            f"{subject_norm} looks like another node of your own network for {name}. {heard.capitalize()}; it "
            f"uses your vendor and the same security as your kit, but a farther address, which fits a mesh node "
            f"or extender rather than a stranger. Confirm it is yours and mark it.",
        "unknown_lookalike":
            f"{subject_norm} announces {name} but could not be tied to your own kit. {heard.capitalize()}. It "
            f"is not the open evil-twin trap, but you should check whether it is a radio of yours before "
            f"trusting it." if ownership_known else
            f"{subject_norm} announces {name}, and no access point is marked as yours yet, so ownership cannot "
            f"be judged. {heard.capitalize()}. Mark your own radios and look closer again.",
        "likely_evil_twin":
            f"{subject_norm} is broadcasting {name} with no password while your own copy is secured. "
            f"{heard.capitalize()}. An open clone of your secured name is the classic evil-twin trap: do not "
            f"connect to it, and do not touch it. Treat it as hostile if it is not your own kit.",
    }
    tail = f" {others} other radio(s) share the name." if others and verdict != "likely_evil_twin" else ""
    return phrases.get(verdict, heard) + tail

