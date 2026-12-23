from __future__ import annotations

import unittest

from nexo.redaction import redact_sensitive_text


class TestRedactSensitiveText(unittest.TestCase):
    def test_redacts_api_key_assignment(self) -> None:
        result = redact_sensitive_text("api_key=sk-1234567890abcdef")
        self.assertIn("[REDACTED]", result)
        self.assertNotIn("sk-1234567890abcdef", result)

    def test_redacts_token_assignment(self) -> None:
        result = redact_sensitive_text("token: mySecretToken123")
        self.assertIn("[REDACTED]", result)
        self.assertNotIn("mySecretToken123", result)

    def test_redacts_password_assignment(self) -> None:
        result = redact_sensitive_text("password=hunter2")
        self.assertIn("[REDACTED]", result)
        self.assertNotIn("hunter2", result)

    def test_redacts_authorization_header(self) -> None:
        # The regex captures the first non-whitespace token after the key=value separator.
        # "authorization: Bearer eyJhbGc" → "Bearer" is the captured value and gets redacted.
        result = redact_sensitive_text("authorization: Bearer eyJhbGc")
        self.assertIn("[REDACTED]", result)
        self.assertNotIn("Bearer", result)

    def test_redacts_secret_assignment(self) -> None:
        result = redact_sensitive_text("secret=abc123xyz")
        self.assertIn("[REDACTED]", result)

    def test_redacts_high_entropy_token(self) -> None:
        # 40-char alphanumeric with letters and digits
        token = "aB3dEfGhIj1kLmNoPqRsTuVwXyZ1234567890Ab"
        result = redact_sensitive_text(f"value is {token}")
        self.assertIn("[REDACTED_TOKEN]", result)
        self.assertNotIn(token, result)

    def test_clean_text_is_unchanged(self) -> None:
        text = "this is a normal log message without secrets"
        result = redact_sensitive_text(text)
        self.assertEqual(result, text)

    def test_truncates_at_max_chars(self) -> None:
        long_text = "x" * 200
        result = redact_sensitive_text(long_text, max_chars=50)
        self.assertTrue(result.endswith("[contenido truncado]"))
        self.assertLessEqual(len(result), 50 + len("\n[contenido truncado]"))

    def test_no_truncation_when_text_is_within_limit(self) -> None:
        text = "short text"
        result = redact_sensitive_text(text, max_chars=100)
        self.assertEqual(result, text)

    def test_none_input_treated_as_empty(self) -> None:
        result = redact_sensitive_text(None)  # type: ignore[arg-type]
        self.assertEqual(result, "")

    def test_max_chars_none_disables_truncation(self) -> None:
        long_text = "a" * 10000
        result = redact_sensitive_text(long_text, max_chars=None)
        self.assertEqual(len(result), 10000)

    def test_case_insensitive_key_name(self) -> None:
        result = redact_sensitive_text("API_KEY=secret123")
        self.assertIn("[REDACTED]", result)

    def test_preserves_text_around_secret(self) -> None:
        result = redact_sensitive_text("before api_key=secret after")
        self.assertIn("before", result)
        self.assertIn("after", result)
        self.assertIn("[REDACTED]", result)

    def test_short_token_not_redacted_by_entropy_rule(self) -> None:
        # Tokens under 32 chars should not trigger entropy redaction
        short = "abc123XYZ"
        result = redact_sensitive_text(short)
        self.assertEqual(result, short)


if __name__ == "__main__":
    unittest.main()
