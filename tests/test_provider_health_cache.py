"""Cluster de rendimiento de salud de providers: caches y early-exit.

Fija la semantica anadida para que un backend caido no congele las superficies
(TUI, REPL, turnos): cache negativa de OllamaClient.list_models, cache TTL del
healthcheck de red en ProviderRegistry (con la politica siempre evaluada en
vivo) y early-exit del probe de llama.cpp ante ConnectionError.
"""

from __future__ import annotations

import threading
import unittest
from unittest.mock import MagicMock, patch

import requests

from nexo.llm_providers.factory import HEALTH_CACHE_TTL_SECONDS, ProviderRegistry
from nexo.llm_providers.health import ProviderHealth
from nexo.llm_providers.llamacpp_provider import LlamaCppProvider
from nexo.ollama_client import OllamaClient, OllamaClientError


class ListModelsNegativeCacheTests(unittest.TestCase):
    def _client(self) -> OllamaClient:
        return OllamaClient(base_url="http://localhost:11434", model="llama3", timeout_seconds=120)

    def test_fallo_de_conexion_no_repaga_la_red_dentro_del_ttl(self) -> None:
        client = self._client()
        with patch("nexo.ollama_client.requests.get", side_effect=requests.ConnectionError("refused")) as mocked_get:
            with self.assertRaises(OllamaClientError) as first:
                client.list_models()
            with self.assertRaises(OllamaClientError) as second:
                client.list_models()
        # La segunda llamada relanza el error cacheado sin tocar la red.
        self.assertEqual(mocked_get.call_count, 1)
        self.assertEqual(str(first.exception), str(second.exception))

    def test_force_bypasa_la_cache_negativa(self) -> None:
        client = self._client()
        with patch("nexo.ollama_client.requests.get", side_effect=requests.ConnectionError("refused")) as mocked_get:
            with self.assertRaises(OllamaClientError):
                client.list_models()
            with self.assertRaises(OllamaClientError):
                client.list_models(force=True)
        self.assertEqual(mocked_get.call_count, 2)

    def test_exito_limpia_la_cache_negativa_y_puebla_la_positiva(self) -> None:
        client = self._client()
        ok_response = MagicMock()
        ok_response.raise_for_status.return_value = None
        ok_response.json.return_value = {"models": [{"name": "llama3:latest"}]}
        with patch(
            "nexo.ollama_client.requests.get",
            side_effect=[requests.ConnectionError("refused"), ok_response],
        ) as mocked_get:
            with self.assertRaises(OllamaClientError):
                client.list_models()
            names = client.list_models(force=True)  # recuperacion (Ollama vuelve)
            cached = client.list_models()  # cache positiva, sin red extra
        self.assertEqual(names, ("llama3:latest",))
        self.assertEqual(cached, ("llama3:latest",))
        self.assertEqual(mocked_get.call_count, 2)
        self.assertIsNone(client._models_error_cache)

    def test_list_models_usa_timeout_acotado_no_el_del_chat(self) -> None:
        client = self._client()  # timeout de chat: 120s
        ok_response = MagicMock()
        ok_response.raise_for_status.return_value = None
        ok_response.json.return_value = {"models": []}
        with patch("nexo.ollama_client.requests.get", return_value=ok_response) as mocked_get:
            client.list_models(force=True)
        self.assertEqual(mocked_get.call_args.kwargs["timeout"], 5)


class _FakeProfile:
    """Perfil minimo con la superficie que health_for_alias consume."""

    def __init__(self, alias: str, *, enabled: bool = True) -> None:
        self.alias = alias
        self.provider = "ollama"
        self.model = "llama3"
        self.base_url = ""
        self.enabled = enabled
        self.performance_profile = ""
        self.max_context_tokens = 0

    def runtime_blocker(self) -> str:
        return ""


def _registry_with_provider(profile: _FakeProfile) -> tuple[ProviderRegistry, MagicMock]:
    model_registry = MagicMock()
    model_registry.resolve.return_value = profile
    model_registry.aliases.return_value = (profile.alias,)
    provider = MagicMock()
    provider.healthcheck.return_value = ProviderHealth(
        provider="ollama",
        alias=profile.alias,
        available=False,
        endpoint="http://localhost:11434",
        model="llama3",
        latency_ms=1,
        error="no disponible",
        capabilities=("chat",),
    )
    registry = ProviderRegistry(model_registry=model_registry, providers={profile.alias: provider})
    return registry, provider


class ProviderHealthCacheTests(unittest.TestCase):
    def test_healthcheck_de_red_se_cachea_dentro_del_ttl(self) -> None:
        registry, provider = _registry_with_provider(_FakeProfile("local_default"))
        first = registry.health_for_alias("local_default")
        second = registry.health_for_alias("local_default")
        provider.healthcheck.assert_called_once()
        self.assertEqual(first.error, second.error)

    def test_force_repite_el_healthcheck(self) -> None:
        registry, provider = _registry_with_provider(_FakeProfile("local_default"))
        registry.health_for_alias("local_default")
        registry.health_for_alias("local_default", force=True)
        self.assertEqual(provider.healthcheck.call_count, 2)

    def test_force_se_propaga_al_provider(self) -> None:
        # force debe atravesar TODAS las caches: el provider lo recibe para
        # perforar tambien la cache negativa de list_models (medir de verdad).
        registry, provider = _registry_with_provider(_FakeProfile("local_default"))
        registry.health_for_alias("local_default", force=True)
        provider.healthcheck.assert_called_once_with(force=True)
        registry.health_for_alias("local_default")  # hit de cache: no repite red
        provider.healthcheck.assert_called_once()

    def test_ttl_expirado_repite_el_healthcheck(self) -> None:
        registry, provider = _registry_with_provider(_FakeProfile("local_default"))
        fake_now = {"t": 1000.0}
        with patch("nexo.llm_providers.factory.time.time", side_effect=lambda: fake_now["t"]):
            registry.health_for_alias("local_default")
            registry.health_for_alias("local_default")
            fake_now["t"] += HEALTH_CACHE_TTL_SECONDS + 1.0
            registry.health_for_alias("local_default")
        self.assertEqual(provider.healthcheck.call_count, 2)

    def test_politica_disabled_se_evalua_en_vivo_aunque_haya_cache(self) -> None:
        profile = _FakeProfile("local_default", enabled=True)
        registry, provider = _registry_with_provider(profile)
        registry.health_for_alias("local_default")  # puebla la cache de red
        profile.enabled = False  # cambio de configuracion en vivo
        health = registry.health_for_alias("local_default")
        # La rama de politica corta antes de la cache: ni la consulta ni repite red.
        self.assertFalse(health.available)
        self.assertEqual(health.error, "desactivado por configuracion")
        provider.healthcheck.assert_called_once()

    def test_all_health_reusa_la_cache(self) -> None:
        registry, provider = _registry_with_provider(_FakeProfile("local_default"))
        registry.all_health()
        registry.all_health()
        provider.healthcheck.assert_called_once()


class AllHealthConcurrencyTests(unittest.TestCase):
    def test_all_health_sondea_en_paralelo_y_conserva_el_orden(self) -> None:
        # Dos backends apagados no deben sumar sus timeouts: con una barrera de
        # 2 partes, la sonda secuencial se bloquearia; en paralelo ambas pasan.
        barrier = threading.Barrier(2, timeout=5)
        aliases = ("local_default", "local_fast")
        model_registry = MagicMock()
        model_registry.resolve.side_effect = lambda alias: _FakeProfile(alias)
        model_registry.aliases.return_value = aliases
        providers = {}
        for alias in aliases:

            def _probe(*, force: bool = False, _alias: str = alias) -> ProviderHealth:
                barrier.wait()
                return ProviderHealth(provider="ollama", alias=_alias, available=False, error="no disponible")

            provider = MagicMock()
            provider.healthcheck.side_effect = _probe
            providers[alias] = provider
        registry = ProviderRegistry(model_registry=model_registry, providers=providers)
        health = registry.all_health(force=True)
        self.assertEqual(tuple(item.alias for item in health), aliases)
        for provider in providers.values():
            provider.healthcheck.assert_called_once_with(force=True)


class LlamaCppProbeTests(unittest.TestCase):
    def test_connection_error_corta_sin_probar_mas_endpoints(self) -> None:
        provider = LlamaCppProvider(alias="local_cpp", model="modelo.gguf", base_url="http://127.0.0.1:8080")
        with patch(
            "nexo.llm_providers.llamacpp_provider.requests.get",
            side_effect=requests.ConnectionError("refused"),
        ) as mocked_get:
            health = provider.healthcheck()
        self.assertFalse(health.available)
        # Puerto cerrado: probar /v1/models y /models del mismo host es coste inutil.
        self.assertEqual(mocked_get.call_count, 1)

    def test_http_error_sigue_probando_endpoints_alternativos(self) -> None:
        provider = LlamaCppProvider(alias="local_cpp", model="modelo.gguf", base_url="http://127.0.0.1:8080")
        not_found = MagicMock()
        not_found.raise_for_status.side_effect = requests.HTTPError("404")
        ok = MagicMock()
        ok.status_code = 200
        ok.raise_for_status.return_value = None
        with patch(
            "nexo.llm_providers.llamacpp_provider.requests.get",
            side_effect=[not_found, ok],
        ) as mocked_get:
            health = provider.healthcheck()
        # Un server sin /health pero con /v1/models sigue reportandose disponible.
        self.assertTrue(health.available)
        self.assertEqual(mocked_get.call_count, 2)


if __name__ == "__main__":
    unittest.main()
