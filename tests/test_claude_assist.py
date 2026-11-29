"""
Tests for the opt-in "Ask Claude" reasoning layer (ops_gui.claude_assist).

Pure: no network. These cover request building, the strict privacy whitelist
(a planted PII marker must never reach the request body), the rendered user
message, and response parsing for a normal reply, a refusal and malformed JSON.

    python3 -m unittest tests.test_claude_assist
"""
import json
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import claude_assist as ca  # noqa: E402

BSSID = "18:0c:7a:8f:1d:81"
OTHER_BSSID = "aa:bb:cc:dd:ee:ff"

# A dossier shaped exactly like assess_drilldown.explain returns, PLUS some
# planted identity fields that MUST NOT leak into the request (render_dossier
# is a whitelist). The planted strings below appear nowhere else on purpose.
PLANTED_EMAIL = "shane-secret@example.invalid"
PLANTED_NAME = "Shane-Real-Name-Marker"
PLANTED_HOST = "shanes-uconsole-hostname"


def dossier():
    return {
        "subject": BSSID,
        "ssid": "Home",
        "ownership_known": True,
        "evidence": [
            {"bssid": BSSID, "vendor": "18:0c:7a", "band": "2.4 GHz", "channel": 6,
             "signal": -52, "security_class": "open", "security_grade": "weak",
             "mine": False, "same_device_as_mine": False, "is_subject": True},
            {"bssid": OTHER_BSSID, "vendor": "18:0c:7a", "band": "5 GHz", "channel": 44,
             "signal": -40, "security_class": "wpa2", "security_grade": "ok",
             "mine": True, "same_device_as_mine": False, "is_subject": False},
        ],
        "verdict": "likely_evil_twin",
        "confidence": "high",
        "summary": "An open clone of your secured network.",
        "reasons": ["Open where yours is secured.", "Classic evil-twin lure."],
        "actions": ["Do not connect to it."],
        # --- planted identity fields that must never be sent ---
        "owner_email": PLANTED_EMAIL,
        "owner_name": PLANTED_NAME,
        "device_hostname": PLANTED_HOST,
        "state_file_path": "/home/shane/.config/ops_gui/settings.json",
    }


class RenderTests(unittest.TestCase):
    def test_render_includes_network_data(self):
        text = ca.render_dossier(dossier())
        self.assertIn("Home", text)
        self.assertIn(BSSID, text)
        self.assertIn(OTHER_BSSID, text)
        self.assertIn("likely_evil_twin", text)
        self.assertIn("high", text)
        self.assertIn("Classic evil-twin lure.", text)
        self.assertIn("2.4 GHz", text)

    def test_render_omits_planted_identity(self):
        text = ca.render_dossier(dossier())
        for leak in (PLANTED_EMAIL, PLANTED_NAME, PLANTED_HOST, "settings.json"):
            self.assertNotIn(leak, text)

    def test_render_handles_empty(self):
        text = ca.render_dossier({})
        self.assertIn("(no name)", text)
        self.assertIsInstance(text, str)


class BuildRequestTests(unittest.TestCase):
    def test_url_headers_and_body(self):
        url, headers, body_bytes = ca.build_request(dossier(), "sk-test-KEY-123")
        self.assertEqual(url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(headers["x-api-key"], "sk-test-KEY-123")
        self.assertEqual(headers["anthropic-version"], "2023-06-01")
        self.assertEqual(headers["content-type"], "application/json")

        body = json.loads(body_bytes.decode("utf-8"))
        self.assertEqual(body["model"], "claude-sonnet-5-5")
        self.assertIn("messages", body)
        self.assertEqual(body["messages"][0]["role"], "user")
        self.assertIn("max_tokens", body)
        self.assertIn("system", body)

    def test_default_model_and_override(self):
        _, _, b1 = ca.build_request(dossier(), "k")
        self.assertEqual(json.loads(b1)["model"], "claude-sonnet-5-5")
        _, _, b2 = ca.build_request(dossier(), "k", model="claude-opus-4-8")
        self.assertEqual(json.loads(b2)["model"], "claude-opus-4-8")

    def test_body_has_bssid_but_not_pii_and_not_key(self):
        _, _, body_bytes = ca.build_request(dossier(), "sk-SECRET-KEY-xyz")
        raw = body_bytes.decode("utf-8")
        # The real network finding is present...
        self.assertIn(BSSID, raw)
        # ...but the key is header-only, never in the body...
        self.assertNotIn("sk-SECRET-KEY-xyz", raw)
        # ...and no planted identity field leaked through.
        for leak in (PLANTED_EMAIL, PLANTED_NAME, PLANTED_HOST, "settings.json"):
            self.assertNotIn(leak, raw)


class ParseResponseTests(unittest.TestCase):
    def test_normal_response(self):
        resp = {"stop_reason": "end_turn",
                "content": [{"type": "text", "text": "Hello "},
                            {"type": "text", "text": "world."}]}
        ok, text = ca.parse_response(resp)
        self.assertTrue(ok)
        self.assertEqual(text, "Hello world.")

    def test_refusal_with_details(self):
        resp = {"stop_reason": "refusal",
                "stop_details": {"explanation": "Declined for policy reasons."},
                "content": []}
        ok, text = ca.parse_response(resp)
        self.assertFalse(ok)
        self.assertIn("Declined for policy reasons.", text)

    def test_refusal_without_details(self):
        ok, text = ca.parse_response({"stop_reason": "refusal"})
        self.assertFalse(ok)
        self.assertTrue(text)

    def test_malformed(self):
        for bad in (None, "nope", 42, {}, {"content": "notalist"},
                    {"content": [{"type": "image"}]}):
            ok, text = ca.parse_response(bad)
            self.assertFalse(ok)
            self.assertTrue(text)


if __name__ == "__main__":
    unittest.main()

