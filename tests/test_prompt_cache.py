from __future__ import annotations

import unittest

from nexo.prompt_cache import PromptPrefixTracker


class TestPromptPrefixTracker(unittest.TestCase):
    def setUp(self) -> None:
        self.tracker = PromptPrefixTracker()

    def test_empty_messages_returns_empty_hash_and_false(self) -> None:
        digest, stable = self.tracker.stable_prefix_hash([])
        self.assertEqual(digest, "")
        self.assertFalse(stable)

    def test_single_system_message_returns_hash_and_true(self) -> None:
        messages = [{"role": "system", "content": "Eres un asistente."}]
        digest, stable = self.tracker.stable_prefix_hash(messages)
        self.assertNotEqual(digest, "")
        self.assertTrue(stable)

    def test_multiple_consecutive_system_messages_included(self) -> None:
        messages = [
            {"role": "system", "content": "parte 1"},
            {"role": "system", "content": "parte 2"},
        ]
        digest, stable = self.tracker.stable_prefix_hash(messages)
        self.assertTrue(stable)
        self.assertNotEqual(digest, "")

    def test_stops_at_non_system_message(self) -> None:
        messages = [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "hola"},
            {"role": "system", "content": "otro system"},
        ]
        digest_partial, _ = self.tracker.stable_prefix_hash(messages)
        digest_only_first, _ = self.tracker.stable_prefix_hash(messages[:1])
        self.assertEqual(digest_partial, digest_only_first)

    def test_stops_at_context_message(self) -> None:
        messages = [
            {"role": "system", "content": "instrucciones generales"},
            {"role": "system", "content": "Contexto tecnico activo: archivos del repo"},
        ]
        digest_stopped, _ = self.tracker.stable_prefix_hash(messages)
        digest_first_only, _ = self.tracker.stable_prefix_hash(messages[:1])
        self.assertEqual(digest_stopped, digest_first_only)

    def test_same_input_produces_same_hash(self) -> None:
        messages = [{"role": "system", "content": "deterministic"}]
        d1, _ = self.tracker.stable_prefix_hash(messages)
        d2, _ = self.tracker.stable_prefix_hash(messages)
        self.assertEqual(d1, d2)

    def test_different_content_produces_different_hash(self) -> None:
        messages_a = [{"role": "system", "content": "version A"}]
        messages_b = [{"role": "system", "content": "version B"}]
        d_a, _ = self.tracker.stable_prefix_hash(messages_a)
        d_b, _ = self.tracker.stable_prefix_hash(messages_b)
        self.assertNotEqual(d_a, d_b)

    def test_hash_is_hex_string(self) -> None:
        messages = [{"role": "system", "content": "check hex"}]
        digest, _ = self.tracker.stable_prefix_hash(messages)
        self.assertTrue(all(c in "0123456789abcdef" for c in digest))

    def test_only_user_message_returns_empty_false(self) -> None:
        messages = [{"role": "user", "content": "hello"}]
        digest, stable = self.tracker.stable_prefix_hash(messages)
        self.assertEqual(digest, "")
        self.assertFalse(stable)

    def test_assistant_message_terminates_system_scan(self) -> None:
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "assistant", "content": "resp"},
            {"role": "system", "content": "sys2"},
        ]
        d_with_tail, _ = self.tracker.stable_prefix_hash(messages)
        d_first_only, _ = self.tracker.stable_prefix_hash(messages[:1])
        self.assertEqual(d_with_tail, d_first_only)


if __name__ == "__main__":
    unittest.main()
