"""Contrato unico de redaccion estructurada (NX-11): los sinks de conflictos,
reporting y git usan el traversal canonico redact_payload_tree, comparten la
blocklist SENSITIVE_PAYLOAD_KEYS y conservan sus caps historicos.
"""

import unittest
from unittest.mock import patch

import nexo.redaction as redaction
from nexo.conflict_resolution import _redact_payload
from nexo.git_workflow import _redact_nested
from nexo.redaction import SENSITIVE_PAYLOAD_KEYS, redact_payload_tree
from nexo.reporting import _redacted_event, _redacted_report_payload

FAKE_TOKEN = "ghp_abc123ABC456def789GHI012jkl345MNO6"


def _payload() -> dict:
    return {
        "note": f"token {FAKE_TOKEN} en texto libre",
        "content": "cuerpo completo sensible",
        "source_excerpt": "fragmento",
        "pending_patch": {"changes": []},
        "nested": {"content": "tambien censurado", "safe": "ok"},
        "items": [f"lleva {FAKE_TOKEN}"],
    }


class CanonicalTraversalTests(unittest.TestCase):
    def test_blocked_keys_and_secrets(self) -> None:
        result = redact_payload_tree(_payload())
        self.assertEqual(result["content"], "[REDACTED]")
        self.assertEqual(result["source_excerpt"], "[REDACTED]")
        self.assertEqual(result["pending_patch"], "[REDACTED]")
        self.assertEqual(result["nested"]["content"], "[REDACTED]")
        self.assertNotIn(FAKE_TOKEN, str(result))

    def test_caps_apply(self) -> None:
        result = redact_payload_tree({"xs": list(range(60)), "s": "a" * 100}, max_list_items=50, max_chars=20)
        self.assertEqual(len(result["xs"]), 50)
        self.assertTrue(result["s"].endswith("[contenido truncado]"))
        self.assertLess(len(result["s"]), 100)


class SinkContractTests(unittest.TestCase):
    def test_conflict_sink_uses_canonical_blocklist_and_cap_50(self) -> None:
        result = _redact_payload({**_payload(), "xs": list(range(60))})
        self.assertEqual(result["content"], "[REDACTED]")
        self.assertEqual(len(result["xs"]), 50)
        self.assertNotIn(FAKE_TOKEN, str(result))

    def test_reporting_sink_uses_canonical_blocklist_and_cap_100(self) -> None:
        result = _redacted_report_payload({**_payload(), "xs": list(range(120))})
        self.assertEqual(result["content"], "[REDACTED]")
        self.assertEqual(len(result["xs"]), 100)
        self.assertNotIn(FAKE_TOKEN, str(result))

    def test_timeline_event_drops_blocked_keys_and_caps_lists(self) -> None:
        event = {
            "event_type": "checkpoint",
            "metadata": {"content": "sensible", "safe": "ok"},
            "items": list(range(40)),
            "reason": f"con {FAKE_TOKEN}",
        }
        result = _redacted_event(event)
        self.assertNotIn("content", result["metadata"])  # pre-filtro historico: drop
        self.assertEqual(len(result["items"]), 30)
        self.assertNotIn(FAKE_TOKEN, str(result))

    def test_git_sink_redacts_secrets_and_blocked_keys(self) -> None:
        result = _redact_nested(_payload())
        self.assertEqual(result["content"], "[REDACTED]")
        self.assertNotIn(FAKE_TOKEN, str(result))

    def test_new_sensitive_key_propagates_to_all_traversal_sinks(self) -> None:
        extended = frozenset(SENSITIVE_PAYLOAD_KEYS | {"auth_header"})
        payload = {"auth_header": "Bearer abcdef", "safe": "ok"}
        with patch.object(redaction, "SENSITIVE_PAYLOAD_KEYS", extended):
            for sink in (_redact_payload, _redacted_report_payload, _redact_nested):
                result = sink(dict(payload))
                self.assertEqual(result["auth_header"], "[REDACTED]", sink.__name__)
                self.assertEqual(result["safe"], "ok", sink.__name__)


if __name__ == "__main__":
    unittest.main()
