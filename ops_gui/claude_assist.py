"""
Opt-in "Ask Claude" reasoning layer for the defensive Wi-Fi drill-down.

This is the external-reasoning seam that ops_gui.assess_drilldown deliberately
left open: it takes a finished dossier (the structured evidence + verdict that
the PURE, offline drill-down already produced) and asks the Anthropic API to
turn it into a richer narrative for the owner.

STRICT privacy contract, because this is the ONE place in the defensive path
that reaches the network at all:

  * Nothing here runs unless the owner turned it on AND supplied their OWN API
    key. Off by default; the drill-down itself never calls this.
  * The request carries ONLY the finding's network data (verdict, ssid, the
    evidence rows, the rule-based reasons). render_dossier is a whitelist, so a
    field added to the dossier later cannot leak: the user's name, email,
    device id, hostnames, file paths and anything about the app or device
    identity are never included because they are never read.
  * The API key goes in the `x-api-key` header ONLY. It is never placed in the
    body, never returned, never logged.
  * Zero third-party dependencies: the one network call uses the Python stdlib
    urllib.request, NOT the `anthropic` SDK and NOT `requests`. That is
    deliberate - this is an opt-in extra on a Debian-13 externally-managed
    uConsole, and it must add nothing to install.

Everything except ask_claude() is pure and has no I/O, so it is unit-tested
without a radio, a screen, a key or a network.
"""
import json
import urllib.error
import urllib.request

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"
DEFAULT_MODEL = "claude-sonnet-5-5"
MAX_TOKENS = 1024

SYSTEM_PROMPT = (
    "You are a defensive Wi-Fi security assistant. You are given a read-only "
    "dossier about ONE access point that shares a network name with the owner's "
    "own network, built from a passive scan. Explain, in plain words for a "
    "non-expert owner, what the finding means and what it does not mean, whether "
    "it looks like the owner's own kit or a possible look-alike, and the safe, "
    "passive next steps. Never advise transmitting, jamming, deauthenticating or "
    "otherwise interfering with any radio. Stay calm and factual; do not overstate "
    "the threat. The dossier is the only information you have; do not ask for more."
)


def render_dossier(dossier):
    """The user-message text, built from a WHITELIST of the dossier's network
    fields only. Pure. Never reads anything outside these keys, so no user or
    device identity can leak even if the dossier later grows other fields."""
    dossier = dossier or {}
    ssid = dossier.get("ssid") or "(no name)"
    verdict = dossier.get("verdict") or "unknown"
    confidence = dossier.get("confidence") or "unknown"

    lines = [
        "Defensive Wi-Fi drill-down finding (passive scan, read-only).",
        "",
        'Network name (SSID): "%s"' % ssid,
        "Rule-based verdict: %s (confidence: %s)" % (verdict, confidence),
    ]

    summary = dossier.get("summary")
    if summary:
        lines += ["", "Summary of the finding:", str(summary)]

    evidence = [r for r in (dossier.get("evidence") or []) if isinstance(r, dict)]
    if evidence:
        lines += ["", "Access points heard announcing this name:"]
        for r in evidence:
            tags = []
            if r.get("is_subject"):
                tags.append("this is the subject")
            if r.get("mine"):
                tags.append("marked as yours")
            elif r.get("same_device_as_mine"):
                tags.append("same device as one of yours")
            sig = r.get("signal")
            sig_txt = ("%s dBm" % sig) if isinstance(sig, (int, float)) else "signal unknown"
            lines.append(
                "- BSSID %s | vendor %s | %s | channel %s | %s | security %s/%s%s" % (
                    r.get("bssid") or "?",
                    r.get("vendor") or "unknown",
                    r.get("band") or "band unknown",
                    r.get("channel"),
                    sig_txt,
                    r.get("security_class") or "?",
                    r.get("security_grade") or "?",
                    (" | " + "; ".join(tags)) if tags else "",
                )
            )

    reasons = [str(x) for x in (dossier.get("reasons") or []) if x]
    if reasons:
        lines += ["", "Why the rule-based check reached that verdict:"]
        lines += ["- " + r for r in reasons]

    lines += ["", "Please explain this finding to the owner and suggest safe, passive next steps."]
    return "\n".join(lines)


def build_request(dossier, api_key, model=DEFAULT_MODEL):
    """Build (url, headers, body_bytes) for the Anthropic Messages API. Pure.

    The api_key is placed in the x-api-key HEADER only; it is never written into
    the body. Returns the body as bytes ready for a POST."""
    headers = {
        "x-api-key": api_key,
        "anthropic-version": API_VERSION,
        "content-type": "application/json",
    }
    body = {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": render_dossier(dossier)}],
    }
    body_bytes = json.dumps(body).encode("utf-8")
    return API_URL, headers, body_bytes


def parse_response(resp_json):
    """(ok, text) from a parsed Messages API response. Pure, guards malformed input.

    A refusal (stop_reason == "refusal") returns (False, explanation). Otherwise
    the text blocks of `content` are concatenated into (True, text)."""
    if not isinstance(resp_json, dict):
        return (False, "The reply from the API was not in the expected form.")

    if resp_json.get("stop_reason") == "refusal":
        details = resp_json.get("stop_details")
        msg = None
        if isinstance(details, dict):
            msg = details.get("explanation") or details.get("message")
        elif isinstance(details, str):
            msg = details
        return (False, msg or "Claude declined to analyse this finding.")

    content = resp_json.get("content")
    if not isinstance(content, list):
        return (False, "The reply from the API contained no readable text.")

    parts = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    text = "".join(parts).strip()
    if not text:
        return (False, "The reply from the API contained no readable text.")
    return (True, text)


def ask_claude(dossier, api_key, model=DEFAULT_MODEL, timeout=30):
    """The ONLY function here that does I/O. POST the dossier to the Anthropic
    API with the owner's key and return (ok, text).

    Uses the Python stdlib urllib.request on purpose (no `anthropic` SDK, no
    `requests`): zero extra dependencies for an opt-in feature. Never prints or
    logs the key or the raw response; every failure becomes a short friendly
    message."""
    if not (api_key or "").strip():
        return (False, "No API key is set. Add one in Settings to use Ask Claude.")

    url, headers, body_bytes = build_request(dossier, api_key, model=model)
    req = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
        return parse_response(json.loads(raw))
    except urllib.error.HTTPError as e:
        # The body may carry an error reason; surface its type only, never the key.
        reason = None
        try:
            payload = json.loads(e.read().decode("utf-8", "replace"))
            err = payload.get("error") if isinstance(payload, dict) else None
            if isinstance(err, dict):
                reason = err.get("type") or err.get("message")
        except Exception:
            reason = None
        if e.code in (401, 403):
            return (False, "The API rejected the key (check it in Settings).")
        if e.code == 429:
            return (False, "The API is rate-limiting right now; try again shortly.")
        return (False, "The API returned an error (HTTP %s)%s." % (
            e.code, (": " + str(reason)) if reason else ""))
    except urllib.error.URLError as e:
        return (False, "Could not reach the API (network error: %s)." % (
            getattr(e, "reason", "") or "unknown"))
    except (TimeoutError, OSError):
        return (False, "The request to the API timed out or failed.")
    except (ValueError, json.JSONDecodeError):
        return (False, "The reply from the API could not be read.")

