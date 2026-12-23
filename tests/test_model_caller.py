from __future__ import annotations

import os
import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

from nexo.activity import ActivityLogger
from nexo.config import Settings
from nexo.conversation_scope import ConversationScopeStore
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.jobs import AgentJob, JobStatus
from nexo.model_caller import CloudFallbackApprovalRequired, ModelCaller
from nexo.models import ModelProfile, ModelRegistry
from nexo.ollama_client import OllamaClient, OllamaClientError
from nexo.project_cloud_policy import CURRENT_CLOUD_CONSENT_VERSION, ProjectCloudPolicyStore
from nexo.project_context import ProjectContextManager
from nexo.runtime.approvals import ApprovalGate


class FakeOllamaClient(OllamaClient):
    def __init__(self, models: tuple[str, ...]) -> None:
        super().__init__(base_url="http://localhost:11434", model="llama3", timeout_seconds=5)
        self._fake_models = models

    def list_models(self, *, force: bool = False, ttl_seconds: int = 15) -> tuple[str, ...]:
        return self._fake_models


class ModelCallerTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"model-caller-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _grant_project_consent(self, caller: ModelCaller, conversation_id: str) -> None:
        store = ConversationScopeStore(self.root / "policy-data")
        scope = store.create(conversation_id).open_as_project(self.root, data_root=store.data_root)
        store.save(scope)
        ProjectCloudPolicyStore(store.data_root).set(
            scope,
            enabled=True,
            consent_version=CURRENT_CLOUD_CONSENT_VERSION,
        )
        caller.permission_scope_resolver = FilesystemScopeResolver(
            ProjectContextManager(self.root, ".nexo_data"),
            scope,
            store,
        )

    def test_model_candidates_degrade_to_available_local_alias(self) -> None:
        caller = ModelCaller(
            client=FakeOllamaClient(("llama3.2:latest",)),
            settings=Settings(workspace_path=self.root),
            model_registry=ModelRegistry(
                local_default=ModelProfile(provider="ollama", model="deepseek-coder-v2:16b"),
                local_fast=ModelProfile(provider="ollama", model="llama3.2:latest"),
                cloud_fallback=ModelProfile(provider="none", model=""),
            ),
            activity_logger=ActivityLogger(self.root / "activity.log"),
        )

        candidates = caller.model_candidates("local_default")

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0][0], "local_fast")

    def test_model_caller_skips_cloud_fallback_when_api_key_missing(self) -> None:
        from unittest.mock import MagicMock

        from nexo.activity import ActivityLogger
        from nexo.model_caller import ModelCaller
        from nexo.models import ModelProfile, ModelRegistry

        registry = ModelRegistry(
            local_default=ModelProfile(provider="ollama", model="llama3"),
            local_fast=ModelProfile(provider="ollama", model="llama3"),
            cloud_fallback=ModelProfile(
                provider="openai_compatible",
                model="gpt-4.1-mini",
                base_url="https://api.openai.com/v1",
                api_key_env="NEXO_MISSING_KEY_FOR_TEST_XYZ",
            ),
        )
        client = MagicMock()
        client.list_models.return_value = ("llama3",)
        import tempfile
        from pathlib import Path

        log_path = Path(tempfile.gettempdir()) / "test_model_caller.log"
        caller = ModelCaller(
            client=client,
            settings=MagicMock(),
            model_registry=registry,
            activity_logger=ActivityLogger(log_path),
        )

        candidates = caller.model_candidates("local_default")
        aliases = [alias for alias, _ in candidates]
        self.assertNotIn("cloud_fallback", aliases)

    def test_model_caller_blocks_cloud_fallback_by_default_even_when_ready(self) -> None:
        registry = ModelRegistry(
            local_default=ModelProfile(provider="ollama", model="llama3"),
            local_fast=ModelProfile(provider="ollama", model="llama3"),
            cloud_fallback=ModelProfile(
                provider="openai_compatible_cloud",
                model="gpt",
                base_url="https://api.openai.com/v1",
                api_key_env="NEXO_TEST_KEY_PRESENT",
            ),
        )
        caller = ModelCaller(
            client=FakeOllamaClient(("llama3",)),
            settings=Settings(workspace_path=self.root),
            model_registry=registry,
            activity_logger=ActivityLogger(self.root / "activity.log"),
        )

        with unittest.mock.patch.dict(os.environ, {"NEXO_TEST_KEY_PRESENT": "sk-test"}, clear=False):
            aliases = [alias for alias, _ in caller.model_candidates("local_default", prefer_cloud_fallback=True)]

        self.assertNotIn("cloud_fallback", aliases)

    def test_model_caller_allows_cloud_with_project_consent_and_global_optin(self) -> None:
        registry = ModelRegistry(
            local_default=ModelProfile(provider="ollama", model="llama3"),
            local_fast=ModelProfile(provider="ollama", model="llama3"),
            cloud_fallback=ModelProfile(
                provider="openai_compatible_cloud",
                model="gpt",
                base_url="https://api.openai.com/v1",
                api_key_env="NEXO_TEST_KEY_PRESENT",
            ),
        )
        caller = ModelCaller(
            client=FakeOllamaClient(("llama3",)),
            settings=Settings(
                workspace_path=self.root,
                allow_cloud_fallback=True,
                ask_before_cloud=False,
            ),
            model_registry=registry,
            activity_logger=ActivityLogger(self.root / "activity.log"),
        )
        self._grant_project_consent(caller, "global-optin-project")

        with unittest.mock.patch.dict(os.environ, {"NEXO_TEST_KEY_PRESENT": "sk-test"}, clear=False):
            aliases = [alias for alias, _ in caller.model_candidates("local_default", prefer_cloud_fallback=True)]

        self.assertIn("cloud_fallback", aliases)

    def test_mutating_approved_message_cannot_change_cloud_wire_payload(self) -> None:
        registry = ModelRegistry.from_payload(
            {
                "model_selection": {
                    "mode": "auto",
                    "allow_runtime_switching": True,
                    "fallback_order": ["local_fast", "cloud_fallback"],
                },
                "local_default": {"provider": "ollama", "model": "llama3"},
                "local_fast": {"provider": "ollama", "model": "llama3"},
                "cloud_fallback": {
                    "provider": "openai_compatible",
                    "model": "fake-cloud",
                    "base_url": "http://127.0.0.1:9/v1",
                    "api_key_env": "NEXO_TEST_CLOUD_KEY",
                },
            },
            fallback_model="llama3",
        )
        client = MagicMock()
        client.list_models.return_value = ("llama3",)
        client.chat.side_effect = OllamaClientError("offline")
        caller = ModelCaller(
            client=client,
            settings=Settings(
                workspace_path=self.root,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            ),
            model_registry=registry,
            activity_logger=ActivityLogger(self.root / "activity.log"),
        )
        self._grant_project_consent(caller, "model-caller-mutation")
        messages = [{"role": "user", "content": "SAFE_BEFORE_APPROVAL"}]

        with unittest.mock.patch.dict(os.environ, {"NEXO_TEST_CLOUD_KEY": "test-key"}, clear=False):
            with self.assertRaises(CloudFallbackApprovalRequired) as raised:
                caller.call_model(messages, "local_fast")
            job = AgentJob(
                job_id="job-model-caller-mutation",
                kind="cloud_fallback",
                objective="aprobar cloud",
                input_query="SAFE_BEFORE_APPROVAL",
                status=JobStatus.AWAITING_APPROVAL.value,
                requires_approval=True,
                artifacts={
                    "cloud_fallback_approval": raised.exception.request.to_dict(),
                    "pending_action": caller.cloud_fallback_pending_action(raised.exception.request),
                },
            )
            self.assertEqual(
                caller.stage_cloud_fallback_approval_from_job(job, raised.exception.request),
                raised.exception.request.attempt_id,
            )
            job = ApprovalGate().approve(job)
            self.assertEqual(
                caller.grant_cloud_fallback_once_from_job(job),
                raised.exception.request.attempt_id,
            )
            messages[0]["content"] = "SECRET_AFTER_APPROVAL"
            with unittest.mock.patch("nexo.llm_providers.openai_compatible_provider.requests.post") as post:
                with self.assertRaises(CloudFallbackApprovalRequired) as changed:
                    caller.call_model(messages, "local_fast")

        post.assert_not_called()
        self.assertNotEqual(raised.exception.request.payload_hash, changed.exception.request.payload_hash)

    def test_ollama_cloud_model_is_skipped_when_cloud_policy_disabled(self) -> None:
        registry = ModelRegistry(
            local_default=ModelProfile(
                provider="ollama",
                model="gemma4:31b-cloud",
                base_url="http://localhost:11434",
            ),
            local_fast=ModelProfile(provider="ollama", model="llama3"),
            cloud_fallback=ModelProfile(provider="none", model=""),
        )
        caller = ModelCaller(
            client=FakeOllamaClient(("gemma4:31b-cloud", "llama3")),
            settings=Settings(workspace_path=self.root),
            model_registry=registry,
            activity_logger=ActivityLogger(self.root / "activity.log"),
        )

        aliases = [alias for alias, _ in caller.model_candidates("local_default")]

        self.assertNotIn("local_default", aliases)
        self.assertIn("local_fast", aliases)

    def test_ollama_cloud_model_requires_approval_when_cloud_policy_allows_capability(self) -> None:
        registry = ModelRegistry(
            local_default=ModelProfile(
                provider="ollama",
                model="gemma4:31b-cloud",
                base_url="http://localhost:11434",
            ),
            local_fast=ModelProfile(provider="ollama", model="llama3"),
            cloud_fallback=ModelProfile(provider="none", model=""),
        )
        caller = ModelCaller(
            client=FakeOllamaClient(("gemma4:31b-cloud", "llama3")),
            settings=Settings(workspace_path=self.root, allow_cloud_fallback=True, ask_before_cloud=True),
            model_registry=registry,
            activity_logger=ActivityLogger(self.root / "activity.log"),
        )
        self._grant_project_consent(caller, "model-caller-cloud")

        with self.assertRaises(CloudFallbackApprovalRequired) as raised:
            caller.call_model([{"role": "user", "content": "hola"}], "local_default")

        self.assertEqual(raised.exception.request.selected_cloud_profile, "local_default")
        self.assertEqual(raised.exception.request.provider, "ollama")
        self.assertEqual(raised.exception.request.model, "gemma4:31b-cloud")

    def test_call_model_incluye_el_manifiesto_de_tools_en_el_presupuesto(self) -> None:
        # NEXO-1x9: el presupuesto del prompt cuenta el manifiesto de tools, no solo los mensajes.
        from nexo.llm_providers.base import ModelResponse, ToolDefinition
        from nexo.llm_providers.factory import ProviderRegistry
        from nexo.text_tool_transport import manifest_token_budget
        from tests.test_turn_tools_seam import _ToolsProvider

        class _RecordingProvider(_ToolsProvider):
            def generate(self, request):
                self.request = request
                return ModelResponse(provider=self.name, alias=self.alias, model=self.model, content="ok")

        provider = _RecordingProvider()
        profiles = ModelRegistry(
            local_default=ModelProfile(provider="ollama", model="llama3"),
            local_fast=ModelProfile(provider="ollama", model="llama3"),
            cloud_fallback=ModelProfile(provider="none", model=""),
        )
        caller = ModelCaller(
            client=FakeOllamaClient(("llama3",)),
            settings=Settings(workspace_path=self.root),
            model_registry=profiles,
            providers=ProviderRegistry(profiles, {"local_default": provider}),
            activity_logger=ActivityLogger(self.root / "activity.log"),
        )
        caller.selection_policy = MagicMock()
        caller.selection_policy.choose.return_value = SimpleNamespace(
            candidate_aliases=("local_default",),
            selected_alias="local_default",
            mode="auto",
        )
        tools = (
            ToolDefinition(
                name="leer",
                description="Lee archivos del proyecto" * 20,
                parameters={"type": "object", "properties": {}},
            ),
        )

        caller.call_model([{"role": "user", "content": "hola"}], "local_default", tools=tools)
        con_tools = caller.selection_policy.choose.call_args.kwargs["approx_prompt_tokens"]
        self.assertGreaterEqual(con_tools, manifest_token_budget(tools))

        caller.selection_policy.choose.reset_mock()
        caller.call_model([{"role": "user", "content": "hola"}], "local_default")
        sin_tools = caller.selection_policy.choose.call_args.kwargs["approx_prompt_tokens"]
        self.assertEqual(con_tools - sin_tools, manifest_token_budget(tools))

    def test_model_candidates_passes_prompt_token_estimate_to_selection_policy(self) -> None:
        caller = ModelCaller(
            client=FakeOllamaClient(("llama3",)),
            settings=Settings(workspace_path=self.root),
            model_registry=ModelRegistry(
                local_default=ModelProfile(provider="ollama", model="llama3"),
                local_fast=ModelProfile(provider="ollama", model="llama3"),
                cloud_fallback=ModelProfile(provider="none", model=""),
            ),
            activity_logger=ActivityLogger(self.root / "activity.log"),
        )
        caller.selection_policy = MagicMock()
        caller.selection_policy.choose.return_value = SimpleNamespace(
            candidate_aliases=("local_default",),
            selected_alias="local_default",
            mode="auto",
        )

        caller.model_candidates("local_default", approx_prompt_tokens=12345)

        self.assertEqual(caller.selection_policy.choose.call_args.kwargs["approx_prompt_tokens"], 12345)

    def test_selection_snapshot_reenvia_force(self) -> None:
        caller = ModelCaller(
            client=FakeOllamaClient(("llama3",)),
            settings=Settings(workspace_path=self.root),
            model_registry=ModelRegistry(
                local_default=ModelProfile(provider="ollama", model="llama3"),
                local_fast=ModelProfile(provider="ollama", model="llama3"),
                cloud_fallback=ModelProfile(provider="none", model=""),
            ),
            activity_logger=ActivityLogger(self.root / "activity.log"),
        )
        caller.selection_policy = MagicMock()
        caller.selection_policy.selection_snapshot.return_value = {}

        caller.selection_snapshot(requested_alias="local_default", force=True)

        caller.selection_policy.selection_snapshot.assert_called_once_with(requested_alias="local_default", force=True)

    def test_runtime_snapshot_reenvia_force(self) -> None:
        caller = ModelCaller(
            client=FakeOllamaClient(("llama3",)),
            settings=Settings(workspace_path=self.root),
            model_registry=ModelRegistry(
                local_default=ModelProfile(provider="ollama", model="llama3"),
                local_fast=ModelProfile(provider="ollama", model="llama3"),
                cloud_fallback=ModelProfile(provider="none", model=""),
            ),
            activity_logger=ActivityLogger(self.root / "activity.log"),
        )
        caller.selection_policy = MagicMock()
        caller.selection_policy.selection_snapshot.return_value = {}

        caller.runtime_snapshot(requested_alias="local_default", force=True)

        caller.selection_policy.selection_snapshot.assert_called_once_with(requested_alias="local_default", force=True)

    def test_runtime_snapshot_force_default_es_false(self) -> None:
        caller = ModelCaller(
            client=FakeOllamaClient(("llama3",)),
            settings=Settings(workspace_path=self.root),
            model_registry=ModelRegistry(
                local_default=ModelProfile(provider="ollama", model="llama3"),
                local_fast=ModelProfile(provider="ollama", model="llama3"),
                cloud_fallback=ModelProfile(provider="none", model=""),
            ),
            activity_logger=ActivityLogger(self.root / "activity.log"),
        )
        caller.selection_policy = MagicMock()
        caller.selection_policy.selection_snapshot.return_value = {}

        caller.runtime_snapshot()

        caller.selection_policy.selection_snapshot.assert_called_once_with(requested_alias="local_default", force=False)


if __name__ == "__main__":
    unittest.main()
