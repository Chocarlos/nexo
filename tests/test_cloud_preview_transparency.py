"""P0-C: el preview de cloud fallback muestra modelo/tokens/timeout/coste y no filtra secretos."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.config import Settings
from nexo.conversation_scope import ConversationScopeStore
from nexo.core import ChatbotEngine
from nexo.model_caller import CloudFallbackApprovalRequired
from nexo.ollama_client import OllamaClientError
from nexo.redaction import build_cloud_fallback_preview


class CloudPreviewTransparencyUnitTests(unittest.TestCase):
    def test_render_includes_model_tokens_timeout_and_deny_hint(self) -> None:
        preview = build_cloud_fallback_preview(
            purpose="reparar bug",
            code_fragments=["def f(): return 1"],
            file_paths=["a.py"],
            model="gpt-4.1-mini",
            estimated_tokens=1234,
            timeout_s=120,
        )
        rendered = preview.render()
        self.assertIn("gpt-4.1-mini", rendered)
        self.assertIn("1234", rendered)
        self.assertIn("120s", rendered)
        self.assertIn("/deny", rendered)

        data = preview.to_dict()
        self.assertEqual(data["model"], "gpt-4.1-mini")
        self.assertEqual(data["estimated_tokens"], 1234)
        self.assertEqual(data["timeout_s"], 120)
        # Coste honesto: no se fabrica un numero si no hay tarifa.
        self.assertIn("no disponible", str(data["cost_estimate"]))

    def test_render_and_approval_dict_do_not_leak_secrets(self) -> None:
        secret = "ghp_aaaaaaaaaaaaaaaaaaaa"
        preview = build_cloud_fallback_preview(
            purpose="x",
            code_fragments=[f"token={secret}"],
            file_paths=[],
            model="gpt-4.1-mini",
            estimated_tokens=10,
            timeout_s=120,
        )
        self.assertNotIn(secret, preview.render())
        self.assertNotIn(secret, str(preview.to_approval_dict()))
        self.assertGreaterEqual(preview.secrets_detected, 1)

    def test_to_approval_dict_excludes_raw_payload_field(self) -> None:
        preview = build_cloud_fallback_preview(
            purpose="x", code_fragments=["a"], file_paths=[], model="m", estimated_tokens=5, timeout_s=30
        )
        data = preview.to_approval_dict()
        self.assertIn("preview_rendered", data)
        # El campo crudo nunca se serializa; solo la version *_preview redactada.
        self.assertNotIn("redacted_payload", data)


class CloudPreviewTransparencyIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"preview-{uuid4().hex}"
        self.data_root = Path(tempfile.mkdtemp(prefix="nexo-preview-conversation-"))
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

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.data_root, ignore_errors=True)

    def test_approval_request_preview_carries_transparency_fields(self) -> None:
        scope_store = ConversationScopeStore(self.data_root)
        scope = scope_store.create(f"preview-{uuid4().hex}").open_as_project(
            self.root,
            data_root=scope_store.data_root,
        )
        scope_store.save(scope)
        engine = ChatbotEngine._create_for_conversation_scope(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            ),
            scope,
            scope_store,
        )
        secret = "ghp_aaaaaaaaaaaaaaaaaaaa"
        messages = [{"role": "user", "content": f"token={secret} please fix"}]

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "list_models", return_value=("llama3",)):
                with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                    with patch("nexo.ollama_client.requests.post") as mocked_post:
                        with self.assertRaises(CloudFallbackApprovalRequired) as raised:
                            engine.model_caller.call_model(messages, "local_fast")

        mocked_post.assert_not_called()
        request = raised.exception.request
        payload = request.to_dict()
        # Campos de transparencia poblados con valores REALES del intento.
        self.assertEqual(payload["model"], "gpt-4.1-mini")
        self.assertGreater(int(payload["estimated_tokens"]), 0)
        self.assertEqual(int(payload["timeout_s"]), 120)  # default request_timeout_seconds
        self.assertIn("cost_estimate", payload)
        # El preview completo es efimero: se muestra desde el request vivo y no
        # se persiste junto al artefacto server-owned del JobStore.
        rendered = request.preview.render()
        self.assertIn("modelo destino", rendered)
        self.assertIn("timeout por intento", rendered)
        self.assertIn("/deny", rendered)
        # Sin fuga de secretos en ningun lado del payload de aprobacion.
        self.assertNotIn(secret, str(payload))


if __name__ == "__main__":
    unittest.main()
