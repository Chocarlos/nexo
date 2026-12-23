from __future__ import annotations

import unittest

from nexo.redaction import (
    build_cloud_fallback_preview,
    contains_secret,
    count_secrets,
    redact_sensitive_text,
)


class RedactionHardeningTests(unittest.TestCase):
    def test_openai_style_key(self) -> None:
        out = redact_sensitive_text("clave sk-abcdefghijklmnop1234567890")
        self.assertNotIn("sk-abcdefghijklmnop1234567890", out)

    def test_short_openai_style_fixture_key(self) -> None:
        out = redact_sensitive_text("valor sk-supersecret123 de fixture")
        self.assertIn("[REDACTED_API_KEY]", out)
        self.assertNotIn("sk-supersecret123", out)

    def test_aws_access_key(self) -> None:
        out = redact_sensitive_text("AKIAIOSFODNN7EXAMPLE en el log")
        self.assertIn("[REDACTED_AWS_KEY]", out)
        self.assertNotIn("AKIAIOSFODNN7EXAMPLE", out)

    def test_basic_auth_base64_is_redacted(self) -> None:
        # base64 de "user:password" = dXNlcjpwYXNzd29yZA==; antes sobrevivia al
        # quedar tras el espacio que cortaba SECRET_ASSIGNMENT_RE.
        out = redact_sensitive_text("Authorization: Basic dXNlcjpwYXNzd29yZA==")
        self.assertNotIn("dXNlcjpwYXNzd29yZA==", out)
        self.assertIn("[REDACTED_TOKEN]", out)

    def test_basic_auth_does_not_redact_natural_language(self) -> None:
        # 'Basic <palabra>' sin forma base64 (sin digito/padding) no se redacta.
        text = "Basic internationalization es importante"
        self.assertEqual(redact_sensitive_text(text), text)

    def test_github_token(self) -> None:
        token = "ghp_" + "a" * 36
        out = redact_sensitive_text(f"token={token}")
        self.assertNotIn(token, out)

    def test_provider_env_api_key_assignment(self) -> None:
        out = redact_sensitive_text("OPENAI_API_KEY=plain-secret-value ANTHROPIC_API_KEY=another-secret")
        self.assertIn("OPENAI_API_KEY=[REDACTED]", out)
        self.assertIn("ANTHROPIC_API_KEY=[REDACTED]", out)
        self.assertNotIn("plain-secret-value", out)
        self.assertNotIn("another-secret", out)

    def test_quoted_assignment_values_are_redacted(self) -> None:
        samples = (
            "TOKEN='quoted-secret-value'",
            'api_key = "sk-abcdefghijklmnop1234567890"',
            "password: 'hunter2'",
        )
        for raw in samples:
            with self.subTest(raw=raw):
                out = redact_sensitive_text(raw)
                self.assertIn("[REDACTED]", out)
                self.assertNotIn("quoted-secret-value", out)
                self.assertNotIn("sk-abcdefghijklmnop1234567890", out)
                self.assertNotIn("hunter2", out)
                self.assertTrue(contains_secret(raw))

    def test_sensitive_mapping_value_is_redacted(self) -> None:
        token = "synthetic-" + "not-for-child"
        raw = f'{{"SECRET_TOKEN": "{token}", "safe": "ok"}}'
        out = redact_sensitive_text(raw)
        self.assertIn('"SECRET_TOKEN": "[REDACTED]"', out)
        self.assertNotIn(token, out)
        self.assertTrue(contains_secret(raw))

    def test_long_single_class_token_with_variation(self) -> None:
        token = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijkl"

        out = redact_sensitive_text(f"value={token}")

        self.assertIn("[REDACTED_TOKEN]", out)
        self.assertNotIn(token, out)
        self.assertTrue(contains_secret(token))
        self.assertEqual(count_secrets(token), 1)

    def test_private_key_block(self) -> None:
        block = "-----BEGIN RSA PRIVATE KEY-----\nABCDEF\n-----END RSA PRIVATE KEY-----"
        out = redact_sensitive_text(block)
        self.assertEqual(out, "[REDACTED_PRIVATE_KEY]")

    def test_connection_string_password(self) -> None:
        out = redact_sensitive_text("postgresql://admin:hunter2@host:5432/db")
        self.assertNotIn("hunter2", out)
        self.assertIn("admin:[REDACTED]@", out)

    def test_bearer_token(self) -> None:
        out = redact_sensitive_text("Authorization: Bearer abc.def.ghi1234567890")
        self.assertNotIn("abc.def.ghi1234567890", out)

    def test_jwt(self) -> None:
        jwt = "eyJhbGciOiJodfff.eyJzdWIiOiIxMjM0fff.SflKxwRJSMeKKF2QTfff"
        out = redact_sensitive_text(jwt)
        self.assertNotIn(jwt, out)

    def test_azure_account_key(self) -> None:
        out = redact_sensitive_text("AccountKey=base64secretvalue==;Other=1")
        self.assertNotIn("base64secretvalue", out)

    def test_clean_text_unchanged(self) -> None:
        text = "Este es un texto normal sin secretos."
        self.assertEqual(redact_sensitive_text(text), text)
        self.assertFalse(contains_secret(text))

    def test_count_secrets(self) -> None:
        text = "api_key=sk-aaaaaaaaaaaaaaaaaaaaaaaa and AKIAIOSFODNN7EXAMPLE"
        self.assertGreaterEqual(count_secrets(text), 2)

    def test_max_chars_still_truncates(self) -> None:
        out = redact_sensitive_text("x" * 100, 10)
        self.assertTrue(out.startswith("xxxxxxxxxx"))
        self.assertIn("truncado", out)


class CloudFallbackPreviewTests(unittest.TestCase):
    def test_preview_counts_and_redacts(self) -> None:
        preview = build_cloud_fallback_preview(
            purpose="refactor complejo",
            code_fragments=[
                "def f():\n    api_key = sk-abcdefghijklmnop1234567890",
                "def g():\n    return 1",
            ],
            file_paths=["chatbot/a.py", "chatbot/b.py"],
        )
        self.assertEqual(preview.code_fragments, 2)
        self.assertEqual(len(preview.file_paths), 2)
        self.assertGreaterEqual(preview.secrets_detected, 1)
        self.assertNotIn("sk-abcdefghijklmnop1234567890", preview.redacted_payload)
        rendered = preview.render()
        self.assertIn("Cloud fallback requerido", rendered)
        self.assertIn("refactor complejo", rendered)
        self.assertFalse(preview.approved)

    def test_preview_to_dict_has_no_payload(self) -> None:
        preview = build_cloud_fallback_preview(
            purpose="p",
            code_fragments=["secret token=ghp_aaaaaaaaaaaaaaaaaaaa"],
            file_paths=["x.py"],
        )
        data = preview.to_dict()
        self.assertNotIn("redacted_payload", data)
        self.assertIn("secrets_detected", data)


if __name__ == "__main__":
    unittest.main()
