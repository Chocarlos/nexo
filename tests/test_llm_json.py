from __future__ import annotations

import unittest
from dataclasses import dataclass

from nexo.llm_json import (
    JsonModelResult,
    call_json_model_with_retries,
    estimate_tokens,
    estimate_tokens_for_messages,
)


@dataclass
class FakeModelResult:
    response: str


class FakeModelCaller:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self._index = 0
        self.calls: list[tuple] = []

    def call_model(self, messages, model_alias, *, task_reason, notify_on_fallback):
        self.calls.append((messages, model_alias, task_reason))
        response = self._responses[min(self._index, len(self._responses) - 1)]
        self._index += 1
        return FakeModelResult(response=response)


class TestEstimateTokens(unittest.TestCase):
    def test_empty_text_returns_one(self) -> None:
        self.assertEqual(estimate_tokens(""), 1)

    def test_none_returns_one(self) -> None:
        self.assertEqual(estimate_tokens(None), 1)  # type: ignore[arg-type]

    def test_four_chars_roughly_one_token(self) -> None:
        self.assertEqual(estimate_tokens("abcd"), 1)

    def test_hundred_chars_roughly_twenty_five_tokens(self) -> None:
        self.assertAlmostEqual(estimate_tokens("a" * 100), 25, delta=2)

    def test_non_string_coerced(self) -> None:
        result = estimate_tokens(12345)
        self.assertGreater(result, 0)


class TestEstimateTokensForMessages(unittest.TestCase):
    def test_empty_list_returns_zero(self) -> None:
        self.assertEqual(estimate_tokens_for_messages([]), 0)

    def test_sums_content_tokens(self) -> None:
        messages = [
            {"role": "system", "content": "a" * 40},
            {"role": "user", "content": "b" * 40},
        ]
        total = estimate_tokens_for_messages(messages)
        self.assertGreater(total, 0)
        single = estimate_tokens("a" * 40)
        self.assertAlmostEqual(total, single * 2, delta=4)

    def test_missing_content_key_counted_as_one(self) -> None:
        messages = [{"role": "user"}]
        total = estimate_tokens_for_messages(messages)
        self.assertEqual(total, 1)


class TestCallJsonModelWithRetries(unittest.TestCase):
    def _call(self, responses: list[str], max_retries: int = 2) -> JsonModelResult:
        caller = FakeModelCaller(responses)
        return call_json_model_with_retries(
            model_caller=caller,
            messages=[{"role": "user", "content": "dame JSON"}],
            model_alias="local_fast",
            task_reason="test",
            max_retries=max_retries,
        )

    def test_success_on_first_attempt(self) -> None:
        result = self._call(['```json\n{"ok": true}\n```'])
        self.assertIsNotNone(result.payload)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(result.errors, ())

    def test_success_after_one_retry(self) -> None:
        result = self._call(["not json at all", '```json\n{"ok": true}\n```'])
        self.assertIsNotNone(result.payload)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(len(result.errors), 1)

    def test_exhausted_retries_returns_none_payload(self) -> None:
        result = self._call(["bad", "bad", "bad"], max_retries=2)
        self.assertIsNone(result.payload)
        self.assertEqual(result.attempts, 3)
        self.assertEqual(len(result.errors), 3)

    def test_max_retries_zero_means_one_attempt(self) -> None:
        result = self._call(["bad"], max_retries=0)
        self.assertIsNone(result.payload)
        self.assertEqual(result.attempts, 1)

    def test_raw_response_captured(self) -> None:
        raw = '```json\n{"x": 1}\n```'
        result = self._call([raw])
        self.assertIn("{", result.raw_response)

    def test_estimated_tokens_positive(self) -> None:
        result = self._call(['```json\n{"ok": true}\n```'])
        self.assertGreater(result.estimated_tokens, 0)

    def test_repair_messages_added_on_retry(self) -> None:
        caller = FakeModelCaller(["bad json", '```json\n{"ok": true}\n```'])
        call_json_model_with_retries(
            model_caller=caller,
            messages=[{"role": "user", "content": "q"}],
            model_alias="local_fast",
            task_reason="test",
            max_retries=1,
        )
        # Second call should have more messages (original + assistant + repair user)
        self.assertGreater(len(caller.calls[1][0]), len(caller.calls[0][0]))

    def test_repair_message_instructs_json_format(self) -> None:
        caller = FakeModelCaller(["bad json", '```json\n{"ok": true}\n```'])
        call_json_model_with_retries(
            model_caller=caller,
            messages=[{"role": "user", "content": "q"}],
            model_alias="local_fast",
            task_reason="test",
            max_retries=1,
        )
        repair_message = caller.calls[1][0][-1]
        self.assertIn("JSON", repair_message["content"])
        self.assertEqual(repair_message["role"], "user")

    def test_sensitive_data_in_response_redacted_in_repair_message(self) -> None:
        secret_response = "api_key=synthetic-sensitive-value not json"
        caller = FakeModelCaller([secret_response, '```json\n{"ok": true}\n```'])
        call_json_model_with_retries(
            model_caller=caller,
            messages=[{"role": "user", "content": "q"}],
            model_alias="local_fast",
            task_reason="test",
            max_retries=1,
        )
        repair_messages = caller.calls[1][0]
        assistant_msg = next(m for m in repair_messages if m["role"] == "assistant")
        self.assertNotIn("synthetic-sensitive-value", assistant_msg["content"])

    def test_result_is_frozen_dataclass(self) -> None:
        result = self._call(['```json\n{"a": 1}\n```'])
        with self.assertRaises((AttributeError, TypeError)):
            result.attempts = 99  # type: ignore[misc]


if __name__ == "__main__":
    unittest.main()
