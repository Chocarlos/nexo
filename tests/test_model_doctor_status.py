from __future__ import annotations

import json
import shutil
import tempfile
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.doctor import DoctorCheck, DoctorReport, DoctorRunner
from nexo.llm_providers.factory import ProviderRegistry
from nexo.llm_providers.health import ProviderHealth
from nexo.model_router import ModelRoutingPolicy
from nexo.model_selection import ModelSelectionPolicy
from nexo.models import ModelProfile, ModelRegistry
from tests.fake_model_providers import FakeLlamaCppProvider, FakeOllamaProvider
from tests.http_test_utils import start_loopback_server


def _registry() -> ModelRegistry:
    return ModelRegistry.from_payload(
        {
            "model_selection": {
                "mode": "manual",
                "default_backend": "local_cpp",
                "allow_runtime_switching": True,
                "fallback_order": ["local_default", "cloud_fallback"],
            },
            "local_default": {"provider": "ollama", "model": "deepseek"},
            "local_fast": {"provider": "ollama", "model": "llama3.2"},
            "local_cpp": {
                "provider": "llamacpp",
                "model": "qwen.gguf",
                "enabled": True,
                "base_url": "http://127.0.0.1:8080",
                "performance_profile": "balanced",
            },
            "cloud_fallback": {"provider": "none", "model": ""},
        },
        fallback_model="llama3",
    )


def _providers(registry: ModelRegistry) -> ProviderRegistry:
    return ProviderRegistry(
        model_registry=registry,
        providers={
            "local_default": FakeOllamaProvider(alias="local_default", model="deepseek"),
            "local_fast": FakeOllamaProvider(alias="local_fast", model="llama3.2"),
            "local_cpp": FakeLlamaCppProvider(alias="local_cpp", model="qwen.gguf"),
        },
    )


def _context() -> SimpleNamespace:
    registry = _registry()
    providers = _providers(registry)
    selection_policy = ModelSelectionPolicy(
        settings=Settings(),
        model_registry=registry,
        providers=providers,
    )
    runtime = selection_policy.selection_snapshot(requested_alias="local_cpp")
    return SimpleNamespace(
        pending_action=None,
        pending_patch=None,
        pending_plan=None,
        agent_runtime=None,
        shell_runner=MagicMock(),
        patcher=MagicMock(),
        inventory=MagicMock(),
        project_context=SimpleNamespace(
            profile=SimpleNamespace(
                root_path=Path.cwd(),
                data_dir=Path(tempfile.gettempdir()),
                project_name="demo",
                log_file=Path(tempfile.gettempdir()) / "nexo-test.log",
            )
        ),
        activity_logger=MagicMock(),
        current_mode="programacion",
        last_task_state=None,
        reasoning_effort_override="",
        show_reasoning=False,
        max_command_output_chars=4000,
        max_file_read_chars=8000,
        model_status="deepseek OK",
        embedding_status="sentence-transformers activo",
        dream_status={},
        session_turn_count=0,
        workflow_store=None,
        context_drift=None,
        learning_runtime=None,
        pipeline=None,
        operational_memory=None,
        event_bus=None,
        safety_monitor=None,
        repair_callback=None,
        command_plugin_diagnostics=(),
        model_registry=registry,
        model_caller=SimpleNamespace(
            runtime_snapshot=lambda requested_alias="local_cpp": runtime,
            selection_snapshot=lambda requested_alias="local_cpp": runtime,
        ),
        model_runtime=runtime,
        model_config_manager=SimpleNamespace(user_file=Path.cwd() / "user_models.yaml"),
        provider_registry=providers,
        model_reload_callback=None,
    )


class ModelDoctorStatusTests(unittest.TestCase):
    def test_doctor_reports_socket_probe_failure_as_optional_warning(self) -> None:
        runner = DoctorRunner(workspace=Path.cwd())
        with patch("nexo.doctor.socket.socket", side_effect=OSError("sandbox")):
            check = runner._check_api_port()

        self.assertEqual(check.name, "api")
        self.assertEqual(check.status, "WARN")
        self.assertTrue(check.optional)
        self.assertEqual(check.message, "No se pudo sondear la API local")

    def test_http_routes_exports_dispatch_functions(self) -> None:
        from nexo.http_routes import dispatch_get, dispatch_post

        self.assertTrue(callable(dispatch_get))
        self.assertTrue(callable(dispatch_post))

    def test_doctor_runner_reports_llamacpp_backend(self) -> None:
        registry = _registry()
        providers = _providers(registry)
        selection = ModelSelectionPolicy(
            settings=Settings(),
            model_registry=registry,
            providers=providers,
        ).selection_snapshot(requested_alias="local_cpp")

        report = DoctorRunner(
            workspace=Path.cwd(),
            model_registry=registry,
            provider_registry=providers,
            selection_snapshot=selection,
            requests_get=lambda *args, **kwargs: MagicMock(
                status_code=200,
                json=lambda: {"models": [{"name": "deepseek"}]},
                raise_for_status=lambda: None,
            ),
        ).run()

        rendered = report.render()
        self.assertIn("Backend local_cpp (llama.cpp) disponible", rendered)
        self.assertIn("Seleccion de modelos: manual -> local_cpp", rendered)

    def test_doctor_strict_ignores_optional_warnings(self) -> None:
        report = DoctorReport(
            checks=(
                DoctorCheck("python", "OK", "Python OK"),
                DoctorCheck("ollama", "WARN", "Ollama no respondio", optional=True),
            )
        )

        self.assertEqual(report.exit_code_for(strict=True), 0)
        self.assertEqual(report.to_dict()["status"], "OK")
        self.assertEqual(report.to_dict()["summary"]["blocking_warn"], 0)

    def test_render_reports_zero_blocking_warns_for_optional_checks(self) -> None:
        # NX-DOCTOR: el smoke de cierre no debe reportar warnings falsos por
        # backends offline / config; solo advertencias bloqueantes cuentan.
        report = DoctorReport(
            checks=(
                DoctorCheck("python", "OK", "Python OK"),
                DoctorCheck("ollama", "WARN", "Ollama no respondio", optional=True),
                DoctorCheck("api", "WARN", "API local no activa", optional=True),
            )
        )
        rendered = report.render()
        self.assertIn("warn=0", rendered)
        self.assertIn("opcional=2", rendered)
        self.assertEqual(report.optional_warn_count, 2)
        self.assertEqual(report.to_dict()["summary"]["optional_warn"], 2)
        # Un check opcional usa el marcador no-alarmante, no [!].
        self.assertIn("[-] Ollama no respondio", rendered)

    def test_render_surfaces_blocking_warn(self) -> None:
        report = DoctorReport(
            checks=(
                DoctorCheck("python", "OK", "Python OK"),
                DoctorCheck("workspace", "WARN", "Workspace sin marcadores", optional=False),
            )
        )
        rendered = report.render()
        self.assertIn("warn=1", rendered)
        self.assertIn("[!] Workspace sin marcadores", rendered)
        self.assertEqual(report.exit_code_for(strict=True), 1)

    def test_model_status_command_renders_active_backend(self) -> None:
        result = BuiltinCommandPlugin().handle("/model status", _context())

        self.assertTrue(result.handled)
        self.assertIn("Alias: local_cpp", result.user_message or "")
        self.assertIn("Provider: llama.cpp", result.user_message or "")
        self.assertIn("Perfil: balanced", result.user_message or "")

    def test_model_command_set_backend_reloads_runtime(self) -> None:
        context = _context()
        registry = context.model_registry
        manager = MagicMock()
        manager.load_registry.return_value = registry
        reload_callback = MagicMock()
        context.model_config_manager = manager
        context.model_reload_callback = reload_callback
        context.model_caller = SimpleNamespace(
            runtime_snapshot=lambda requested_alias="local_default": {
                "selection": {"mode": "manual", "default_backend": requested_alias},
                "active": {"alias": requested_alias, "provider": "ollama", "model": "deepseek"},
            },
            selection_snapshot=lambda requested_alias="local_default": {
                "selection": {"mode": "manual", "default_backend": requested_alias},
                "active": {"alias": requested_alias, "provider": "ollama", "model": "deepseek"},
            },
        )

        result = BuiltinCommandPlugin().handle("/model set backend local_default", context)

        self.assertTrue(result.handled)
        manager.update_selection.assert_called_once_with(mode="manual", default_backend="local_default")
        reload_callback.assert_called_once_with(registry)
        self.assertIn("Backend por defecto cambiado a Ollama.", result.user_message or "")
        self.assertIn("- local_default", result.user_message or "")

    def test_status_snapshot_mentions_active_backend(self) -> None:
        result = BuiltinCommandPlugin().handle("/status", _context())

        self.assertTrue(result.handled)
        self.assertIn("Modelo activo: local_cpp, llama.cpp, modo=manual, perfil=balanced", result.user_message or "")

    def test_cloud_provider_healthcheck_is_blocked_without_egress_opt_in(self) -> None:
        registry = ModelRegistry.from_payload(
            {
                "cloud_fallback": {
                    "enabled": True,
                    "provider": "openai_compatible_cloud",
                    "model": "gpt-x",
                    "base_url": "https://api.example.com/v1",
                    "api_key_env": "EXAMPLE_KEY",
                }
            },
            fallback_model="llama3",
        )
        settings = Settings(allow_cloud_fallback=False, ask_before_cloud=True)
        providers = ProviderRegistry.from_settings(settings, registry)
        probe = MagicMock()
        probe.healthcheck.side_effect = AssertionError("no cloud egress")
        providers.providers["cloud_fallback"] = probe

        health = providers.health_for_alias("cloud_fallback")

        self.assertFalse(health.available)
        self.assertIn("bloqueado", health.error or "")
        probe.healthcheck.assert_not_called()

    def test_cloud_provider_healthcheck_runs_when_egress_opted_in(self) -> None:
        registry = ModelRegistry.from_payload(
            {
                "cloud_fallback": {
                    "enabled": True,
                    "provider": "openai_compatible_cloud",
                    "model": "gpt-x",
                    "base_url": "https://api.example.com/v1",
                    "api_key_env": "EXAMPLE_KEY",
                }
            },
            fallback_model="llama3",
        )
        # El healthcheck hace egress autenticado: solo corre con egress opt-in real
        # (allow_cloud_fallback=1 Y ask_before_cloud=0), no con la mera capacidad.
        settings = Settings(allow_cloud_fallback=True, ask_before_cloud=False)
        providers = ProviderRegistry.from_settings(settings, registry)
        probe = MagicMock()
        probe.healthcheck.return_value = ProviderHealth(
            provider="openai_compatible_cloud",
            alias="cloud_fallback",
            available=True,
            endpoint="https://api.example.com/v1",
            model="gpt-x",
        )
        providers.providers["cloud_fallback"] = probe

        health = providers.health_for_alias("cloud_fallback")

        self.assertTrue(health.available)
        probe.healthcheck.assert_called_once_with(force=False)

    def test_cloud_provider_healthcheck_blocked_when_ask_before_cloud(self) -> None:
        # Seguridad (D1): con capacidad cloud pero ask_before_cloud=1, el healthcheck
        # NO debe hacer egress autenticado con la API key sin aprobación del usuario.
        registry = ModelRegistry.from_payload(
            {
                "cloud_fallback": {
                    "enabled": True,
                    "provider": "openai_compatible_cloud",
                    "model": "gpt-x",
                    "base_url": "https://api.example.com/v1",
                    "api_key_env": "EXAMPLE_KEY",
                }
            },
            fallback_model="llama3",
        )
        settings = Settings(allow_cloud_fallback=True, ask_before_cloud=True)
        providers = ProviderRegistry.from_settings(settings, registry)
        probe = MagicMock()
        probe.healthcheck.side_effect = AssertionError("no cloud egress sin aprobacion")
        providers.providers["cloud_fallback"] = probe

        health = providers.health_for_alias("cloud_fallback")

        self.assertFalse(health.available)
        probe.healthcheck.assert_not_called()


class ModelHttpEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="nexo-model-http-"))
        (self.tmp / ".git").mkdir(parents=True, exist_ok=True)
        models = self.tmp / "models.yaml"
        models.write_text(
            (
                "model_selection:\n"
                "  mode: manual\n"
                "  default_backend: local_cpp\n"
                "  allow_runtime_switching: true\n"
                "local_default:\n  provider: ollama\n  model: deepseek\n"
                "local_fast:\n  provider: ollama\n  model: llama3.2\n"
                "local_cpp:\n"
                "  provider: llamacpp\n"
                "  model: qwen.gguf\n"
                "  enabled: true\n"
                "  base_url: http://127.0.0.1:8080\n"
                "  performance_profile: balanced\n"
                "cloud_fallback:\n  provider: none\n  model: ''\n"
            ),
            encoding="utf-8",
        )
        self.engine = ChatbotEngine._create_for_project(
            Settings(workspace_path=self.tmp, models_file=models),
            self.tmp,
        )
        fake_registry = _providers(self.engine.model_registry)
        self.engine.provider_registry = fake_registry
        self.engine.model_caller.providers = fake_registry
        self.engine.model_selection_policy.providers = fake_registry
        self.engine.model_caller.selection_policy.providers = fake_registry
        self.server, self.port = start_loopback_server(self.engine.agent_runtime, engine=self.engine)

    def tearDown(self) -> None:
        try:
            self.server.shutdown()
        finally:
            self.server.server_close()
            shutil.rmtree(self.tmp, ignore_errors=True)

    def _get(self, path: str) -> tuple[int, dict]:
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=self._auth_headers())
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read())

    def _post(self, path: str, payload: dict) -> tuple[int, dict]:
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(payload).encode(),
            headers=self._auth_headers({"Content-Type": "application/json"}),
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read())

    def _auth_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = dict(extra or {})
        headers["X-Nexo-Token"] = str(getattr(self.server, "nexo_auth_token", ""))
        return headers

    def test_http_model_endpoints_expose_selection_and_provider_health(self) -> None:
        status, body = self._get("/models/status")
        self.assertEqual(status, 200)
        self.assertEqual(body["active"]["alias"], "local_cpp")
        self.assertEqual(body["active"]["provider"], "llamacpp")

        status, body = self._get("/models/providers")
        self.assertEqual(status, 200)
        self.assertTrue(any(item["alias"] == "local_cpp" for item in body["providers"]))

        status, body = self._get("/models/selection")
        self.assertEqual(status, 200)
        self.assertEqual(body["selection"]["default_backend"], "local_cpp")

    def test_http_models_exposes_static_readiness_without_live_healthcheck(self) -> None:
        status, body = self._get("/models")

        self.assertEqual(status, 200)
        local_cpp = body["models"]["local_cpp"]
        self.assertTrue(local_cpp["configuration_ready"])
        self.assertTrue(local_cpp["runtime_ready"])
        self.assertFalse(local_cpp["runtime_health_checked"])
        self.assertNotIn("runtime_available", local_cpp)
        self.assertIn("/models/providers", body["availability_hint"])

    def test_http_models_and_capabilities_do_not_resolve_credentials_for_blocked_cloud(self) -> None:
        registry = self.engine.model_registry
        self.engine.model_registry = ModelRegistry(
            local_default=registry.local_default,
            local_fast=registry.local_fast,
            cloud_fallback=ModelProfile(
                provider="openai", model="fixture", base_url="https://example.invalid/v1", api_key_env="FIXTURE_API_KEY"
            ),
        )
        with (
            patch.object(
                self.server.RequestHandlerClass,
                "model_routing_policy",
                ModelRoutingPolicy(privacy_mode="privacy_strict", allow_cloud_fallback=True),
            ),
            patch(
                "nexo.models._resolve_credential", side_effect=AssertionError("unexpected keyring access")
            ) as resolve,
        ):
            status, models = self._get("/models")
            self.assertEqual(status, 200)
            self.assertFalse(models["models"]["cloud_fallback"]["runtime_ready"])
            self.assertFalse(models["egress_policy"]["cloud_fallback_allowed"])
            status, capabilities = self._get("/capabilities")
            self.assertEqual(status, 200)
            self.assertFalse(capabilities["cloud_fallback_allowed"])

        resolve.assert_not_called()

    def test_http_models_providers_reports_live_unavailable_provider(self) -> None:
        self.engine.provider_registry.providers["local_cpp"].available = False
        self.engine.provider_registry.providers["local_cpp"].endpoint = "http://user:secret@127.0.0.1:8080"
        self.engine.provider_registry.providers[
            "local_cpp"
        ].error = "llama.cpp offline at http://user:secret@127.0.0.1:8080 token=abc123"

        status, body = self._get("/models/providers")

        self.assertEqual(status, 200)
        local_cpp = next(item for item in body["providers"] if item["alias"] == "local_cpp")
        self.assertFalse(local_cpp["available"])
        self.assertEqual(local_cpp["endpoint"], "http://[REDACTED]@127.0.0.1:8080")
        self.assertNotIn("secret", local_cpp["error"])
        self.assertNotIn("abc123", local_cpp["error"])

    def test_http_models_selection_post_updates_policy(self) -> None:
        status, body = self._post(
            "/models/selection",
            {
                "mode": "auto",
                "default_backend": "local_default",
                "allow_runtime_switching": False,
                "fallback_order": ["local_default", "cloud_fallback"],
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["selection"]["mode"], "auto")
        self.assertEqual(body["selection"]["default_backend"], "local_default")
        self.assertFalse(body["selection"]["allow_runtime_switching"])

        status, body = self._get("/models/selection")
        self.assertEqual(status, 200)
        self.assertEqual(body["selection"]["mode"], "auto")
        self.assertEqual(body["selection"]["default_backend"], "local_default")
        self.assertFalse(body["selection"]["allow_runtime_switching"])

    def test_http_model_benchmark_is_available(self) -> None:
        status, benchmark = self._post("/models/benchmark", {})
        self.assertEqual(status, 200)
        self.assertIn("aliases", benchmark)
        self.assertIn("local_cpp", benchmark["aliases"])

    def test_http_model_provider_test_endpoint_is_available(self) -> None:
        status, body = self._post("/models/provider/local_cpp/test", {})
        self.assertEqual(status, 200)
        self.assertTrue(body["health"]["available"])
        self.assertNotIn("api_key_env", json.dumps(body))


if __name__ == "__main__":
    unittest.main()
