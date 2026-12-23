"""Regression tests for security/contract hardening in
``chatbot/http_handlers/payloads.py``.

Cubre dos hallazgos verificados:

* Finding #43 (contract): ``configuration_ready`` debe significar
  "el perfil esta habilitado y tiene los campos minimos" (enabled + configured),
  no la disponibilidad de la credencial cloud (runtime_ready).
* Finding #5 (security): los payloads de salud de proveedor deben redaccionar
  el ``endpoint`` (base_url) y sanear el ``error`` antes de exponerlos por HTTP.
"""

from __future__ import annotations

import unittest

from nexo.http_handlers.payloads import (
    HttpPayloadMixin,
    _safe_provider_health_payload,
)


class _FakeRegistry:
    """Registry minimo: ``_models_static_public_payload`` solo usa ``to_dict``."""

    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def to_dict(self) -> dict:
        return self._payload


class _Mixin(HttpPayloadMixin):
    """Sub-clase concreta para poder invocar el metodo del mixin aislado."""


class ConfigurationReadyContractTest(unittest.TestCase):
    """Finding #43: configuration_ready = enabled AND configured."""

    def _build(self, profile: dict) -> dict:
        registry = _FakeRegistry({"some_alias": dict(profile)})
        out = _Mixin()._models_static_public_payload(registry)
        return out["some_alias"]

    def test_cloud_profile_configured_but_no_credential_is_configuration_ready(self) -> None:
        # Perfil cloud completamente configurado (provider+model) y habilitado,
        # pero SIN credencial resuelta -> runtime_ready=False. El contrato dice que
        # configuration_ready debe seguir siendo True (habilitado + campos minimos).
        profile = self._build(
            {
                "provider": "openai_compatible_cloud",
                "model": "gpt-x",
                "enabled": True,
                "configured": True,
                "runtime_ready": False,  # no hay secreto disponible
                "base_url": "https://api.example.com",
                "api_key_env": "EXAMPLE_API_KEY",
            }
        )
        self.assertTrue(
            profile["configuration_ready"],
            "un perfil habilitado y configurado debe reportar configuration_ready=True "
            "aunque la credencial cloud no este disponible (runtime_ready=False)",
        )
        # runtime_ready se conserva intacto para compatibilidad historica.
        self.assertFalse(profile["runtime_ready"])

    def test_disabled_but_configured_profile_is_not_configuration_ready(self) -> None:
        # "habilitado" es parte del contrato: un perfil deshabilitado pero configurado
        # NO debe reportarse como configuration_ready.
        profile = self._build(
            {
                "provider": "ollama",
                "model": "deepseek",
                "enabled": False,
                "configured": True,
                "runtime_ready": False,
            }
        )
        self.assertFalse(profile["configuration_ready"])

    def test_enabled_and_configured_profile_is_configuration_ready(self) -> None:
        profile = self._build(
            {
                "provider": "llamacpp",
                "model": "qwen.gguf",
                "enabled": True,
                "configured": True,
                "runtime_ready": True,
            }
        )
        self.assertTrue(profile["configuration_ready"])

    def test_unconfigured_profile_is_not_configuration_ready(self) -> None:
        profile = self._build(
            {
                "provider": "none",
                "model": "",
                "enabled": True,
                "configured": False,
                "runtime_ready": False,
            }
        )
        self.assertFalse(profile["configuration_ready"])

    def test_api_key_env_is_still_scrubbed(self) -> None:
        # No debilitar la redaccion existente al tocar el mismo bucle.
        profile = self._build(
            {
                "provider": "openai_compatible_cloud",
                "model": "gpt-x",
                "enabled": True,
                "configured": True,
                "runtime_ready": True,
                "api_key_env": "EXAMPLE_API_KEY",
                "base_url": "https://user:secret@api.example.com",
            }
        )
        self.assertNotIn("api_key_env", profile)
        # base_url con credencial incrustada debe quedar redaccionada.
        self.assertNotIn("secret", profile["base_url"])


class ProviderHealthRedactionTest(unittest.TestCase):
    """Finding #5: endpoint redaccionado y error saneado en payloads de salud."""

    def test_endpoint_credentials_are_redacted(self) -> None:
        out = _safe_provider_health_payload({"alias": "cloud", "endpoint": "https://user:secret@api.example.com/v1"})
        self.assertNotIn("secret", out["endpoint"])
        self.assertNotIn("user:secret", out["endpoint"])
        self.assertIn("[REDACTED]", out["endpoint"])

    def test_error_text_is_sanitized_of_secrets(self) -> None:
        out = _safe_provider_health_payload(
            {
                "alias": "cloud",
                "endpoint": "https://api.example.com",
                "error": "fallo con api_key=sk-abcdef0123456789abcdef0123456789",
            }
        )
        self.assertNotIn("sk-abcdef0123456789abcdef0123456789", out["error"])

    def test_error_echoing_endpoint_is_replaced_with_redacted_endpoint(self) -> None:
        endpoint = "https://user:secret@api.example.com"
        out = _safe_provider_health_payload(
            {
                "alias": "cloud",
                "endpoint": endpoint,
                "error": f"offline at {endpoint}",
            }
        )
        self.assertNotIn(endpoint, out["error"])
        self.assertNotIn("secret", out["error"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
