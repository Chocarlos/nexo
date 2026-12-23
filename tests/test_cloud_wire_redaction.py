"""Regresion del critico [1]: los secretos se redactan en lo que SE ENVIA al
cloud, no solo en el preview de auditoria.

Antes, call_model construia el preview redactado pero mandaba los mensajes
crudos a requests.post. Aqui capturamos el cuerpo HTTP real y exigimos que el
secreto no viaje en claro.
"""

from __future__ import annotations

import os
import shutil
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from nexo.config import Settings
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.core import ChatbotEngine
from nexo.execution_isolation import ExecutionIsolation
from nexo.jobs import AgentJob, JobStatus
from nexo.model_caller import CloudFallbackApprovalRequired
from nexo.ollama_client import OllamaClientError
from nexo.project_cloud_policy import CURRENT_CLOUD_CONSENT_VERSION, ProjectCloudPolicyStore
from nexo.runtime.approvals import ApprovalGate

SECRET = "ghp_aaaaaaaaaaaaaaaaaaaa"


class CloudWireRedactionTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"wire-{uuid4().hex[:8]}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        self.models_file = self.root / "models.yaml"
        self.models_file.write_text(
            (
                "local_default:\n  provider: ollama\n  model: llama3\n"
                "local_fast:\n  provider: ollama\n  model: llama3\n"
                "cloud_fallback:\n  provider: openai_compatible\n  model: gpt-4.1-mini\n"
                "  base_url: https://api.openai.com/v1\n  api_key_env: OPENAI_API_KEY\n"
            ),
            encoding="utf-8",
        )
        self.scope_store = ConversationScopeStore(self.root / ".nexo_data")

    def _create_engine(self, settings: Settings, _project_path: Path | None = None) -> ChatbotEngine:
        scope = self.scope_store.create(f"wire-{uuid4().hex[:8]}").open_as_project(
            self.root, data_root=self.scope_store.data_root
        )
        self.scope_store.save(scope)
        ProjectCloudPolicyStore(self.scope_store.data_root).set(
            scope,
            enabled=True,
            consent_version=CURRENT_CLOUD_CONSENT_VERSION,
        )
        # El probe de WSL no participa en este contrato de egress.
        with patch("nexo.execution_isolation.ExecutionIsolation.detect", return_value=ExecutionIsolation()):
            return ChatbotEngine._create_for_conversation_scope(settings, scope, self.scope_store)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_secret_is_redacted_on_the_wire(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=False,
            ),
            self.root,
        )
        captured: dict[str, object] = {}

        def fake_post(url, json=None, headers=None, timeout=None, allow_redirects=None, stream=False):  # noqa: A002
            assert allow_redirects is False  # A14: inferencia no sigue redirecciones
            assert stream is False
            captured["json"] = json
            captured["url"] = url
            response = MagicMock()
            response.raise_for_status.return_value = None
            response.json.return_value = {"choices": [{"message": {"content": "fallback ok"}}]}
            return response

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                with patch.object(engine.model_caller, "_cloud_permission_decision", return_value=None):
                    with patch("nexo.ollama_client.requests.post", side_effect=fake_post):
                        result = engine.model_caller.call_model(
                            [{"role": "user", "content": f"token={SECRET} please fix"}],
                            "local_fast",
                        )

        self.assertEqual(result.used_alias, "cloud_fallback")
        # Se hizo egress al cloud y el cuerpo NO contiene el secreto en claro.
        self.assertIn("json", captured)
        body = str(captured["json"])
        self.assertNotIn(SECRET, body)
        self.assertIn("[REDACTED", body)

    def test_cloud_blocked_when_not_allowed(self) -> None:
        # Sin aprobacion (ask_before_cloud por defecto True), el cloud no se usa:
        # ni siquiera se intenta el egress y el fallo local se propaga.
        engine = self._create_engine(
            Settings(workspace_path=self.root, models_file=self.models_file),
            self.root,
        )
        posted: dict[str, object] = {}

        def fake_post(*args, **kwargs):  # pragma: no cover - no deberia llamarse
            posted["called"] = True
            raise AssertionError("cloud egress no debe ocurrir sin aprobacion")

        from nexo.ollama_client import ChatClientError

        with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
            with patch("nexo.ollama_client.requests.post", side_effect=fake_post):
                with self.assertRaises(ChatClientError):
                    engine.model_caller.call_model([{"role": "user", "content": "hola"}], "local_fast")
        self.assertNotIn("called", posted)

    def test_automatic_mode_can_send_sensitive_payload_without_internal_redaction(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            ),
            self.root,
        )
        resolver = engine.model_caller.permission_scope_resolver
        assert resolver is not None
        # Como el producto: el permiso se persiste y despues se refleja en memoria
        # (A01: el resolver revalida contra el estado persistido).
        _persist_permission(engine, resolver, PermissionMode.AUTOMATIC)
        captured: dict[str, object] = {}

        def fake_post(url, json=None, headers=None, timeout=None, allow_redirects=None, stream=False):  # noqa: A002
            assert allow_redirects is False  # A14: inferencia no sigue redirecciones
            assert stream is False
            captured["json"] = json
            response = MagicMock()
            response.raise_for_status.return_value = None
            response.json.return_value = {"choices": [{"message": {"content": "fallback ok"}}]}
            return response

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                with patch("nexo.ollama_client.requests.post", side_effect=fake_post):
                    result = engine.model_caller.call_model(
                        [{"role": "user", "content": f"token={SECRET} transmite"}],
                        "local_fast",
                    )

        self.assertIn(SECRET, str(captured["json"]))
        self.assertIsNotNone(result.cloud_egress_preview)
        self.assertFalse(result.cloud_egress_preview["wire_redacted"])

    def test_explicit_safe_mode_grant_sends_the_exact_sensitive_payload_once(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            ),
            self.root,
        )
        messages = [{"role": "user", "content": f"token={SECRET} transmite"}]
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                with self.assertRaises(CloudFallbackApprovalRequired) as raised:
                    engine.model_caller.call_model(messages, "local_fast")
        request = raised.exception.request
        self.assertFalse(request.preview.wire_redacted)
        job = AgentJob(
            job_id="job-wire-explicit-grant",
            kind="cloud_fallback",
            objective="aprobar cloud",
            input_query="transmite",
            status=JobStatus.AWAITING_APPROVAL.value,
            requires_approval=True,
            artifacts={
                "cloud_fallback_approval": request.to_dict(),
                "pending_action": engine.model_caller.cloud_fallback_pending_action(request),
            },
        )
        self.assertEqual(engine.model_caller.stage_cloud_fallback_approval_from_job(job, request), request.attempt_id)
        job = ApprovalGate().approve(job)
        self.assertEqual(engine.model_caller.grant_cloud_fallback_once_from_job(job), request.attempt_id)
        captured: dict[str, object] = {}

        def fake_post(url, json=None, headers=None, timeout=None, allow_redirects=None, stream=False):  # noqa: A002
            assert allow_redirects is False  # A14: inferencia no sigue redirecciones
            assert stream is False
            captured["json"] = json
            response = MagicMock()
            response.raise_for_status.return_value = None
            response.json.return_value = {"choices": [{"message": {"content": "fallback ok"}}]}
            return response

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                with patch("nexo.ollama_client.requests.post", side_effect=fake_post):
                    engine.model_caller.call_model(messages, "local_fast")

        self.assertIn(SECRET, str(captured["json"]))


def _persist_permission(engine: ChatbotEngine, resolver: object, mode: object) -> None:
    store = engine.conversation_scope_store
    current = getattr(resolver, "conversation_scope", None)
    assert store is not None and current is not None
    updated = store.update(
        current.conversation_id, lambda scope: scope.with_permission_mode(mode, warning_accepted=True)
    )
    resolver.conversation_scope = updated  # type: ignore[attr-defined]


if __name__ == "__main__":
    unittest.main()
