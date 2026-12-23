from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from nexo.config import Settings
from nexo.doctor import prefetch_ollama_tags


class EgressFailClosedSecurityTests(unittest.TestCase):
    def test_remote_ollama_environment_never_starts_prefetch(self) -> None:
        for value in ("https://ollama.example.test", "http://192.0.2.10:11434"):
            with self.subTest(value=value), patch.dict(os.environ, {"OLLAMA_BASE_URL": value}):
                self.assertIsNone(prefetch_ollama_tags())

    def test_ambiguous_cloud_opt_in_values_remain_disabled(self) -> None:
        for value in ("0", "false", "", " yes"):
            with self.subTest(value=value), patch.dict(os.environ, {"NEXO_ALLOW_CLOUD_FALLBACK": value}):
                self.assertFalse(Settings().allow_cloud_fallback)

    def test_ambiguous_confirmation_values_keep_cloud_confirmation_enabled(self) -> None:
        for value in ("false", "", " yes"):
            with self.subTest(value=value), patch.dict(os.environ, {"NEXO_ASK_BEFORE_CLOUD": value}):
                self.assertTrue(Settings().ask_before_cloud)

    def test_legacy_cloud_flags_fail_closed_and_explicit_nexo_wins(self) -> None:
        for legacy in ("true", "yes", " 1", "on"):
            with (
                self.subTest(legacy=legacy),
                patch.dict(os.environ, {"CHATBOT_ALLOW_CLOUD_FALLBACK": legacy}, clear=True),
            ):
                self.assertFalse(Settings().allow_cloud_fallback)
        with patch.dict(
            os.environ, {"CHATBOT_ALLOW_CLOUD_FALLBACK": "1", "NEXO_ALLOW_CLOUD_FALLBACK": "0"}, clear=True
        ):
            self.assertFalse(Settings().allow_cloud_fallback)
        with patch.dict(
            os.environ, {"CHATBOT_ALLOW_CLOUD_FALLBACK": "false", "NEXO_ALLOW_CLOUD_FALLBACK": "1"}, clear=True
        ):
            self.assertTrue(Settings().allow_cloud_fallback)

    def test_legacy_alias_alone_never_opens_cloud_egress(self) -> None:
        # CHATBOT_ALLOW_CLOUD_FALLBACK nunca fue un nombre real: no abre la nube.
        with patch.dict(os.environ, {"CHATBOT_ALLOW_CLOUD_FALLBACK": "1"}, clear=True):
            self.assertFalse(Settings().allow_cloud_fallback)
        with patch.dict(os.environ, {"CHATBOT_ASK_BEFORE_CLOUD": "0"}, clear=True):
            self.assertTrue(Settings().ask_before_cloud)

    def test_legacy_confirmation_ambiguity_stays_confirmed(self) -> None:
        with patch.dict(os.environ, {"CHATBOT_ASK_BEFORE_CLOUD": "false"}, clear=True):
            self.assertTrue(Settings().ask_before_cloud)
        with patch.dict(os.environ, {"CHATBOT_ASK_BEFORE_CLOUD": "0", "NEXO_ASK_BEFORE_CLOUD": "1"}, clear=True):
            self.assertTrue(Settings().ask_before_cloud)


if __name__ == "__main__":
    unittest.main()
