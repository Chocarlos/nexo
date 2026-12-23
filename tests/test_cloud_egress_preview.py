from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from nexo.bridge.runtime_approvals import DurableRuntimeApprovalAdapter
from nexo.bridge.session import _approval_fingerprint, _detect_pending_approval
from nexo.cloud_retry_store import CloudRetryStore
from nexo.config import Settings
from nexo.conversation_scope import ConversationScopeStore
from nexo.core import ChatbotEngine
from nexo.execution_isolation import ExecutionIsolation
from nexo.jobs import AgentJob, JobStatus
from nexo.llm_providers.base import NonFallbackProviderError, ToolResultContent
from nexo.model_caller import (
    CloudAttachmentPreview,
    CloudFallbackApprovalRequest,
    CloudFallbackApprovalRequired,
)
from nexo.ollama_client import ChatClientError, OllamaClientError
from nexo.project_cloud_policy import CURRENT_CLOUD_CONSENT_VERSION, ProjectCloudPolicyStore
from nexo.provider_egress import EgressApprovalRequired
from nexo.redaction import build_cloud_fallback_preview
from nexo.runtime.approvals import ApprovalGate
from nexo.runtime.storage import JobStore
from nexo.tool_schemas import registry_tool_definitions
from nexo.turn_tool_loop import ToolLoopStepResult, TurnToolLoop


class CloudEgressPreviewTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"egress-{uuid4().hex[:8]}"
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
        scope = self.scope_store.create(f"cloud-{uuid4().hex[:8]}").open_as_project(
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

    def _approval_request(
        self,
        engine: ChatbotEngine,
        *,
        marker: str,
        preview=None,
    ) -> CloudFallbackApprovalRequest:
        assert engine.conversation_scope is not None
        conversation_id = engine.conversation_scope.conversation_id
        payload_hash = hashlib.sha256(marker.encode("utf-8")).hexdigest()
        attachment_manifest_hash = hashlib.sha256(b"[]").hexdigest()
        destination = "https://api.openai.com/v1"
        attempt_id = engine.model_caller._cloud_attempt_id(
            candidate_alias="cloud_fallback",
            provider="openai_compatible",
            model="gpt-4.1-mini",
            payload_hash=payload_hash,
            conversation_id=conversation_id,
            destination=destination,
            retention="request",
            delivery="inline",
            attachment_manifest_hash=attachment_manifest_hash,
        )
        return CloudFallbackApprovalRequest(
            attempt_id=attempt_id,
            selected_cloud_profile="cloud_fallback",
            provider="openai_compatible",
            model="gpt-4.1-mini",
            conversation_id=conversation_id,
            destination=destination,
            retention="request",
            delivery="inline",
            attachment_manifest_hash=attachment_manifest_hash,
            reason="ollama no estuvo disponible",
            preview=preview
            or build_cloud_fallback_preview(
                purpose="ollama no estuvo disponible",
                code_fragments=["sin secretos"],
                file_paths=(),
            ),
            payload_hash=payload_hash,
            requested_alias="local_fast",
            failed_alias="local_fast",
        )

    def _approved_cloud_job(
        self,
        engine: ChatbotEngine,
        request: CloudFallbackApprovalRequest,
        *,
        job_id: str | None = None,
    ) -> AgentJob:
        job = AgentJob(
            job_id=job_id or f"job-cloud-{uuid4().hex[:8]}",
            kind="cloud_fallback",
            objective="aprobar cloud",
            input_query="retry snapshot",
            status=JobStatus.AWAITING_APPROVAL.value,
            requires_approval=True,
            artifacts={
                "cloud_fallback_approval": request.to_dict(),
                "pending_action": engine.model_caller.cloud_fallback_pending_action(request),
            },
        )
        self.assertEqual(engine.model_caller.stage_cloud_fallback_approval_from_job(job, request), request.attempt_id)
        return ApprovalGate().approve(job)

    def _capture_text_cloud_request(
        self,
        engine: ChatbotEngine,
        text: str,
    ) -> CloudFallbackApprovalRequest:
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "list_models", return_value=("llama3",)):
                with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                    with patch("nexo.ollama_client.requests.post") as mocked_post:
                        with self.assertRaises(CloudFallbackApprovalRequired) as raised:
                            engine.model_caller.call_model([{"role": "user", "content": text}], "local_fast")
        mocked_post.assert_not_called()
        return raised.exception.request

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_automatic_cloud_egress_preview_generated(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=False,
            ),
            self.root,
        )
        assert engine.model_caller.permission_scope_resolver is not None
        resolver = engine.model_caller.permission_scope_resolver
        scope = resolver.conversation_scope
        store = engine.conversation_scope_store
        assert scope is not None and store is not None
        # Como el producto: se persiste y luego se refleja en memoria (A01).
        resolver.conversation_scope = store.update(
            scope.conversation_id,
            lambda current: current.with_permission_mode("automatic", warning_accepted=True),
        )
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"choices": [{"message": {"content": "fallback ok"}}]}

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                with patch("nexo.ollama_client.requests.post", return_value=response) as mocked_post:
                    result = engine.model_caller.call_model(
                        [{"role": "user", "content": "please fix"}],
                        "local_fast",
                    )

        self.assertEqual(result.response, "fallback ok")
        self.assertEqual(result.used_alias, "cloud_fallback")
        self.assertIsNotNone(result.cloud_egress_preview)
        preview = result.cloud_egress_preview
        assert preview is not None
        self.assertEqual(preview["selected_cloud_profile"], "cloud_fallback")
        self.assertIn("provider", preview)
        self.assertNotIn("redacted_payload", preview)  # to_dict excludes payload
        payload = mocked_post.call_args.kwargs["json"]
        self.assertIn("please fix", str(payload["messages"]))

    def test_ask_before_cloud_requires_approval_before_egress_and_grant_is_one_shot(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            ),
            self.root,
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
        approval_payload = request.to_dict()
        self.assertEqual(approval_payload["approval_kind"], "cloud_fallback")
        self.assertEqual(approval_payload["status"], "pending")
        self.assertTrue(approval_payload["payload_hash"])
        self.assertEqual(approval_payload["conversation_id"], engine.conversation_scope.conversation_id)
        self.assertEqual(approval_payload["destination"], "https://api.openai.com/v1")
        self.assertEqual(approval_payload["retention"], "request")
        self.assertEqual(approval_payload["delivery"], "inline")
        self.assertEqual(approval_payload["attachments"], [])
        self.assertEqual(approval_payload["attachment_count"], 0)
        self.assertNotIn("preview_rendered", approval_payload)
        self.assertNotIn("redacted_payload_preview", approval_payload)
        self.assertNotIn("file_paths", approval_payload)
        self.assertNotIn(secret, str(approval_payload))

        approved_job = self._approved_cloud_job(engine, request)
        grant_id = engine.model_caller.grant_cloud_fallback_once_from_job(approved_job)
        self.assertEqual(grant_id, request.attempt_id)

        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"choices": [{"message": {"content": "fallback ok"}}]}
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "list_models", return_value=("llama3",)):
                with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                    with patch("nexo.ollama_client.requests.post", return_value=response) as mocked_post:
                        result = engine.model_caller.call_model(messages, "local_fast")

        self.assertEqual(result.used_alias, "cloud_fallback")
        self.assertEqual(result.response, "fallback ok")
        mocked_post.assert_called_once()
        self.assertTrue(engine.model_caller._cloud_egress_grants[request.attempt_id]["consumed"])

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "list_models", return_value=("llama3",)):
                with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                    with patch("nexo.ollama_client.requests.post") as mocked_post:
                        with self.assertRaises(CloudFallbackApprovalRequired):
                            engine.model_caller.call_model(messages, "local_fast")
        mocked_post.assert_not_called()

    def test_cloud_grant_is_bound_to_approved_payload_hash(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            ),
            self.root,
        )
        first_messages = [{"role": "user", "content": "PROMPT_A token=ghp_aaaaaaaaaaaaaaaaaaaa"}]
        second_messages = [{"role": "user", "content": "PROMPT_B token=ghp_aaaaaaaaaaaaaaaaaaaa"}]

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "list_models", return_value=("llama3",)):
                with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                    with self.assertRaises(CloudFallbackApprovalRequired) as raised:
                        engine.model_caller.call_model(first_messages, "local_fast")

        approved_job = self._approved_cloud_job(engine, raised.exception.request)
        self.assertEqual(
            engine.model_caller.grant_cloud_fallback_once_from_job(approved_job),
            raised.exception.request.attempt_id,
        )

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "list_models", return_value=("llama3",)):
                with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                    with patch("nexo.ollama_client.requests.post") as mocked_post:
                        with self.assertRaises(CloudFallbackApprovalRequired) as second_approval:
                            engine.model_caller.call_model(second_messages, "local_fast")

        mocked_post.assert_not_called()
        self.assertNotEqual(raised.exception.request.attempt_id, second_approval.exception.request.attempt_id)
        self.assertNotEqual(raised.exception.request.payload_hash, second_approval.exception.request.payload_hash)

    def test_cloud_manifest_binds_conversation_destination_and_survives_job_roundtrip(self) -> None:
        settings = Settings(
            workspace_path=self.root,
            models_file=self.models_file,
            allow_cloud_fallback=True,
            ask_before_cloud=True,
        )
        engine_a = self._create_engine(settings, self.root)
        engine_b = self._create_engine(settings, self.root)
        secret = "ghp_aaaaaaaaaaaaaaaaaaaa"
        request_a = self._capture_text_cloud_request(engine_a, f"token={secret} same prompt")
        request_b = self._capture_text_cloud_request(engine_b, f"token={secret} same prompt")

        self.assertNotEqual(request_a.conversation_id, request_b.conversation_id)
        self.assertNotEqual(request_a.payload_hash, request_b.payload_hash)
        self.assertNotEqual(request_a.attempt_id, request_b.attempt_id)
        payload = request_a.to_dict()
        self.assertEqual(payload["attachments"], [])
        self.assertEqual(payload["delivery"], "inline")
        self.assertEqual(payload["retention"], "request")
        self.assertEqual(payload["destination"], "https://api.openai.com/v1")
        self.assertNotIn(secret, json.dumps(payload, sort_keys=True))
        self.assertFalse(
            {"preview_rendered", "redacted_payload_preview", "redacted_payload", "file_paths"}.intersection(payload)
        )

        approved_job = self._approved_cloud_job(
            engine_a,
            request_a,
            job_id="job_cloud_manifest_roundtrip",
        )
        approved = approved_job.artifacts["cloud_fallback_approval"]
        self.assertIsInstance(approved, dict)
        assert isinstance(approved, dict)
        self.assertEqual(engine_a.model_caller.grant_cloud_fallback_once(approved), "")
        self.assertEqual(engine_a.model_caller.grant_cloud_fallback_once(request_a), "")

        def tampered_job(**changes: object) -> AgentJob:
            cloned = AgentJob.from_dict(json.loads(json.dumps(approved_job.to_dict())))
            artifact = cloned.artifacts["cloud_fallback_approval"]
            assert isinstance(artifact, dict)
            artifact.update(changes)
            return cloned

        self.assertEqual(
            engine_a.model_caller.grant_cloud_fallback_once_from_job(tampered_job(content="DO_NOT_PERSIST")),
            "",
        )
        self.assertEqual(
            engine_a.model_caller.grant_cloud_fallback_once_from_job(tampered_job(approved="true")),
            "",
        )
        self.assertEqual(
            engine_a.model_caller.grant_cloud_fallback_once_from_job(tampered_job(status="granted")),
            "",
        )
        self.assertEqual(
            engine_a.model_caller.grant_cloud_fallback_once_from_job(tampered_job(approved_at="")),
            "",
        )
        self.assertEqual(
            engine_a.model_caller.grant_cloud_fallback_once_from_job(
                tampered_job(grant_attempt_id=request_a.attempt_id)
            ),
            "",
        )
        self.assertEqual(
            engine_a.model_caller.grant_cloud_fallback_once_from_job(
                tampered_job(conversation_id=request_b.conversation_id)
            ),
            "",
        )
        self.assertEqual(
            engine_a.model_caller.grant_cloud_fallback_once_from_job(
                tampered_job(destination="https://other.example/v1")
            ),
            "",
        )
        self.assertEqual(
            engine_a.model_caller.grant_cloud_fallback_once_from_job(tampered_job(approval_scope_digest="0" * 64)),
            "",
        )
        cross_job_payload = json.loads(json.dumps(approved_job.to_dict()))
        cross_job_payload["job_id"] = "job_cloud_manifest_other"
        cross_job = AgentJob.from_dict(cross_job_payload)
        self.assertEqual(engine_a.model_caller.grant_cloud_fallback_once_from_job(cross_job), "")

        store = JobStore(self.root / "cloud-manifest-jobs")
        store.save(approved_job)
        reloaded = store.get(approved_job.job_id)
        reloaded_payload = reloaded.artifacts["cloud_fallback_approval"]
        self.assertIsInstance(reloaded_payload, dict)
        roundtripped = CloudFallbackApprovalRequest.from_dict(reloaded_payload)
        self.assertEqual(roundtripped.conversation_id, request_a.conversation_id)
        self.assertEqual(roundtripped.destination, request_a.destination)
        self.assertEqual(roundtripped.attachments, ())
        concurrent_results: list[str] = []

        def grant_from_same_job() -> None:
            concurrent_results.append(engine_a.model_caller.grant_cloud_fallback_once_from_job(reloaded))

        threads = [threading.Thread(target=grant_from_same_job) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(concurrent_results.count(request_a.attempt_id), 1)
        self.assertEqual(concurrent_results.count(""), 3)
        self.assertEqual(reloaded_payload["status"], "grant_issued")
        self.assertTrue(reloaded_payload["grant_registered"])
        self.assertEqual(reloaded_payload["grant_attempt_id"], request_a.attempt_id)
        self.assertEqual(engine_a.model_caller.grant_cloud_fallback_once_from_job(reloaded), "")

    def test_cloud_staging_and_grant_are_bound_to_the_exact_pending_action(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            ),
            self.root,
        )
        request = self._approval_request(engine, marker="confused-deputy")
        unrelated = AgentJob(
            job_id="job-unrelated-approval",
            kind="shell_action",
            objective="borrar archivo",
            input_query="borrar",
            status=JobStatus.AWAITING_APPROVAL.value,
            requires_approval=True,
            artifacts={
                "cloud_fallback_approval": request.to_dict(),
                "pending_action": {
                    "action_id": "delete:other",
                    "action_type": "delete_file",
                    "requires_confirmation": True,
                },
            },
        )
        self.assertEqual(engine.model_caller.stage_cloud_fallback_approval_from_job(unrelated, request), "")

        job = AgentJob(
            job_id="job-cloud-action-binding",
            kind="analysis",
            objective="aprobar cloud",
            input_query="cloud",
            status=JobStatus.AWAITING_APPROVAL.value,
            requires_approval=True,
            artifacts={
                "cloud_fallback_approval": request.to_dict(),
                "pending_action": engine.model_caller.cloud_fallback_pending_action(request),
            },
        )
        self.assertEqual(engine.model_caller.stage_cloud_fallback_approval_from_job(job, request), request.attempt_id)
        job.artifacts["pending_action"] = {
            "action_id": "delete:other",
            "action_type": "delete_file",
            "requires_confirmation": True,
        }
        approved_wrong_action = ApprovalGate().approve(job)
        self.assertEqual(engine.model_caller.grant_cloud_fallback_once_from_job(approved_wrong_action), "")

    def test_cloud_grant_uses_action_evidence_not_historical_job_approval_timestamp(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            ),
            self.root,
        )
        request = self._approval_request(engine, marker="historical-approval")
        job = AgentJob(
            job_id="job-cloud-reapproval",
            kind="analysis",
            objective="aprobar cloud otra vez",
            input_query="cloud",
            status=JobStatus.AWAITING_APPROVAL.value,
            requires_approval=True,
            approved_at="2026-07-15T00:00:00Z",
            artifacts={
                "cloud_fallback_approval": request.to_dict(),
                "pending_action": engine.model_caller.cloud_fallback_pending_action(request),
            },
        )
        self.assertEqual(engine.model_caller.stage_cloud_fallback_approval_from_job(job, request), request.attempt_id)
        approved = ApprovalGate().approve(job)
        approval = approved.artifacts["cloud_fallback_approval"]
        self.assertNotEqual(approved.approved_at, approval["approved_at"])
        self.assertEqual(engine.model_caller.grant_cloud_fallback_once_from_job(approved), request.attempt_id)
        grants = approved.artifacts["approval_grants"]
        self.assertEqual(sum(bool(grant.get("consumed")) for grant in grants), 1)

    def test_cloud_contract_rejects_secret_cost_metadata(self) -> None:
        engine = self._create_engine(
            Settings(workspace_path=self.root, models_file=self.models_file),
            self.root,
        )
        preview = build_cloud_fallback_preview(
            purpose="cloud",
            code_fragments=["seguro"],
            file_paths=(),
            cost_estimate="sk-ant-api03-aaaaaaaaaaaaaaaaaaaa",
        )
        with self.assertRaisesRegex(ValueError, "cost_estimate"):
            self._approval_request(engine, marker="secret-cost", preview=preview)

    def test_cloud_contract_rejects_local_or_encoded_path_cost_metadata(self) -> None:
        engine = self._create_engine(
            Settings(workspace_path=self.root, models_file=self.models_file),
            self.root,
        )
        for cost in (
            "cost=/home/exampleuser/private",
            "cost=C:/Users/ExampleUser/private",
            "x=file:///home/exampleuser",
            "%2Fhome%2Fexampleuser",
            "C%3A%2FUsers%2FExampleUser",
        ):
            with self.subTest(cost=cost):
                preview = build_cloud_fallback_preview(
                    purpose="cloud",
                    code_fragments=["seguro"],
                    file_paths=(),
                    cost_estimate=cost,
                )
                with self.assertRaisesRegex(ValueError, "cost_estimate"):
                    self._approval_request(engine, marker=cost, preview=preview)

    def test_cloud_manifest_rejects_noncanonical_strings_and_attachment_overflow(self) -> None:
        engine = self._create_engine(
            Settings(workspace_path=self.root, models_file=self.models_file),
            self.root,
        )
        request = self._approval_request(engine, marker="canonical")
        for field, value in (
            ("provider", " OPENAI_COMPATIBLE "),
            ("model", " gpt-4.1-mini "),
            ("selected_cloud_profile", " cloud_fallback "),
        ):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    CloudFallbackApprovalRequest.from_dict({**request.to_dict(), field: value})

        attachment = CloudAttachmentPreview(
            attachment_id="att-1",
            conversation_id=request.conversation_id,
            display_name="safe.pdf",
            size_bytes=3,
            media_type="application/pdf",
            destination=request.destination,
            retention="request",
            delivery="inline",
            sha256=hashlib.sha256(b"pdf").hexdigest(),
        )
        with self.assertRaisesRegex(ValueError, "maximo de adjuntos"):
            replace(request, attachments=(attachment,) * 65)

    def test_cloud_manifest_rejects_credentialed_destination_before_contact(self) -> None:
        destinations = (
            "https://user:secret@example.com/v1",
            "https://user:secret/v1",
            "https://example.com:secret/v1",
            "https://user:pass%40example.com/v1",
            "https://example.com:999999/v1",
            "https://exa mple.com/v1",
            "https://example.com/v1/sk-ant-api03-aaaaaaaaaaaaaaaaaaaa",
            "https://example.com/v1/ghp_aaaaaaaaaaaaaaaaaaaa",
            "https://example.com/v1/token=secret-value",
        )
        for destination in destinations:
            with self.subTest(destination=destination):
                self.models_file.write_text(
                    (
                        "local_default:\n  provider: ollama\n  model: llama3\n"
                        "local_fast:\n  provider: ollama\n  model: llama3\n"
                        "cloud_fallback:\n  provider: openai_compatible\n  model: gpt-4.1-mini\n"
                        f'  base_url: "{destination}"\n  api_key_env: OPENAI_API_KEY\n'
                    ),
                    encoding="utf-8",
                )
                engine = self._create_engine(
                    Settings(
                        workspace_path=self.root,
                        models_file=self.models_file,
                        allow_cloud_fallback=True,
                        ask_before_cloud=True,
                    ),
                    self.root,
                )
                with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
                    with patch.object(engine.client, "list_models", return_value=("llama3",)):
                        with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                            with patch("nexo.ollama_client.requests.post") as mocked_post:
                                with self.assertRaisesRegex(
                                    NonFallbackProviderError,
                                    "destination inseguro",
                                ) as raised:
                                    engine.model_caller.call_model(
                                        [{"role": "user", "content": "hola"}],
                                        "local_fast",
                                    )
                mocked_post.assert_not_called()
                self.assertNotIn("secret", str(raised.exception).lower())

    def test_cloud_attachment_preview_rejects_paths_whitespace_and_secret_mime(self) -> None:
        base = {
            "attachment_id": "att-1",
            "conversation_id": "conversation-1",
            "display_name": "safe.pdf",
            "size_bytes": 3,
            "media_type": "application/pdf",
            "destination": "https://api.anthropic.com",
            "retention": "request",
            "delivery": "inline",
            "sha256": hashlib.sha256(b"pdf").hexdigest(),
        }
        mutations = (
            {"attachment_id": "C:/Users/alice/secret.pdf"},
            {"attachment_id": "https://example.com/file"},
            {"conversation_id": "conversation-1\n"},
            {"display_name": "safe.pdf\n"},
            {"media_type": "application/pdf\t"},
            {"media_type": "application/pdf;token=ghp_aaaaaaaaaaaaaaaaaaaa"},
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                with self.assertRaises(ValueError):
                    CloudAttachmentPreview(**{**base, **mutation})

    def test_discarded_cloud_grant_does_not_authorize_later_egress(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            ),
            self.root,
        )
        messages = [{"role": "user", "content": "same prompt token=ghp_aaaaaaaaaaaaaaaaaaaa"}]

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "list_models", return_value=("llama3",)):
                with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                    with self.assertRaises(CloudFallbackApprovalRequired) as raised:
                        engine.model_caller.call_model(messages, "local_fast")

        approved_job = self._approved_cloud_job(engine, raised.exception.request)
        grant_id = engine.model_caller.grant_cloud_fallback_once_from_job(approved_job)
        engine.model_caller.discard_cloud_fallback_grant(grant_id)

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "list_models", return_value=("llama3",)):
                with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                    with patch("nexo.ollama_client.requests.post") as mocked_post:
                        with self.assertRaises(CloudFallbackApprovalRequired):
                            engine.model_caller.call_model(messages, "local_fast")

        mocked_post.assert_not_called()

    def test_cloud_grant_registration_is_fail_closed_for_invalid_payloads(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            ),
            self.root,
        )
        request = self._approval_request(engine, marker="object")

        self.assertEqual(engine.model_caller.grant_cloud_fallback_once(request), "")
        engine.model_caller.discard_cloud_fallback_grant("")
        self.assertEqual(engine.model_caller.grant_cloud_fallback_once_from_job(SimpleNamespace(artifacts=[])), "")
        self.assertEqual(engine.model_caller.grant_cloud_fallback_once_from_job(SimpleNamespace(artifacts={})), "")
        self.assertEqual(engine.model_caller.grant_cloud_fallback_once({"approval_kind": "other"}), "")
        self.assertEqual(
            engine.model_caller.grant_cloud_fallback_once({"approval_kind": "cloud_fallback", "status": "pending"}),
            "",
        )
        missing_hash = {
            **request.to_dict(),
            "status": "approved",
            "approved": True,
            "payload_hash": "",
        }
        self.assertEqual(engine.model_caller.grant_cloud_fallback_once(missing_hash), "")

    def test_cloud_grant_consumption_rejects_scope_mismatches(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            ),
            self.root,
        )
        request = self._approval_request(engine, marker="mismatch")
        base_grant = {
            "attempt_id": request.attempt_id,
            "selected_cloud_profile": request.selected_cloud_profile,
            "provider": request.provider,
            "model": request.model,
            "conversation_id": request.conversation_id,
            "destination": request.destination,
            "retention": request.retention,
            "delivery": request.delivery,
            "attachment_manifest_hash": request.attachment_manifest_hash,
            "payload_hash": request.payload_hash,
            "consumed": False,
        }
        for key, value in (
            ("consumed", True),
            ("selected_cloud_profile", "other_cloud"),
            ("provider", "other_provider"),
            ("model", "other-model"),
            ("conversation_id", "other-conversation"),
            ("destination", "https://other.example/v1"),
            ("retention", "session"),
            ("delivery", "files"),
            ("attachment_manifest_hash", "other-hash"),
            ("payload_hash", "other-hash"),
        ):
            with self.subTest(key=key):
                engine.model_caller._cloud_egress_grants[request.attempt_id] = {**base_grant, key: value}
                self.assertFalse(engine.model_caller._consume_cloud_fallback_grant(request))

    def test_truncated_local_response_requires_cloud_approval_before_egress(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            ),
            self.root,
        )
        truncated = "```python\n" + ("print('hola')\n" * 5)

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "list_models", return_value=("llama3",)):
                with patch.object(engine.client, "chat", return_value=truncated):
                    with patch("nexo.ollama_client.requests.post") as mocked_post:
                        with self.assertRaises(CloudFallbackApprovalRequired) as raised:
                            engine.model_caller.call_model([{"role": "user", "content": "hola"}], "local_default")

        mocked_post.assert_not_called()
        self.assertIn("truncada", raised.exception.request.reason)

    def test_cloud_approval_request_becomes_runtime_approval_with_preview(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            ),
            self.root,
        )
        secret = "ghp_aaaaaaaaaaaaaaaaaaaa"
        preview = build_cloud_fallback_preview(
            purpose="ollama no estuvo disponible",
            code_fragments=[f"token={secret}"],
            file_paths=["chatbot/model_caller.py"],
        )
        request = self._approval_request(engine, marker="runtime-approval", preview=preview)
        turn_job = engine.agent_runtime.start_turn_job(
            kind="analysis",
            objective="usar cloud fallback",
            input_query="usar cloud fallback",
        )

        rendered = engine._handle_cloud_fallback_approval_required(
            turn_job=turn_job,
            approval_required=CloudFallbackApprovalRequired(request),
            interpretation=SimpleNamespace(target_paths=(), reference_paths=(), output_paths=()),
            pipeline_run=None,
        )

        pending = engine.agent_runtime.get_job(turn_job.job_id)
        self.assertEqual(pending.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertTrue(pending.requires_approval)
        self.assertIn("/approve", rendered)
        approval = pending.artifacts["cloud_fallback_approval"]
        self.assertEqual(approval["approval_kind"], "cloud_fallback")
        self.assertEqual(approval["status"], "pending")
        self.assertEqual(approval["conversation_id"], engine.conversation_scope.conversation_id)
        self.assertEqual(approval["destination"], "https://api.openai.com/v1")
        self.assertEqual(approval["retention"], "request")
        self.assertEqual(approval["delivery"], "inline")
        self.assertEqual(approval["attachments"], [])
        self.assertNotIn("preview_rendered", approval)
        self.assertNotIn("redacted_payload_preview", approval)
        self.assertNotIn("file_paths", approval)
        self.assertNotIn(secret, str(approval))
        self.assertEqual(pending.artifacts["pending_action"]["action_type"], "cloud_fallback")
        # Core now persists the complete authoritative F4 action contract.
        self.assertEqual(
            engine.model_caller.stage_cloud_fallback_approval_from_job(pending, request),
            request.attempt_id,
        )
        engine.agent_runtime.job_store.save(pending)

        approved = engine.agent_runtime.approve_job(turn_job.job_id)
        approved_payload = approved.artifacts["cloud_fallback_approval"]
        self.assertEqual(approved_payload["status"], "grant_issued")
        self.assertTrue(approved_payload["approved"])
        self.assertTrue(approved_payload["grant_registered"])
        self.assertFalse(engine.model_caller._cloud_egress_grants[request.attempt_id]["consumed"])

    def test_cancel_cloud_approval_marks_artifact_rejected(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            ),
            self.root,
        )
        request = self._approval_request(engine, marker="cancel")
        turn_job = engine.agent_runtime.start_turn_job(
            kind="analysis",
            objective="usar cloud fallback",
            input_query="usar cloud fallback",
        )
        engine._handle_cloud_fallback_approval_required(
            turn_job=turn_job,
            approval_required=CloudFallbackApprovalRequired(request),
            interpretation=SimpleNamespace(target_paths=(), reference_paths=(), output_paths=()),
            pipeline_run=None,
        )
        pending = engine.agent_runtime.get_job(turn_job.job_id)
        pending.artifacts["pending_action"] = engine.model_caller.cloud_fallback_pending_action(request)
        self.assertEqual(
            engine.model_caller.stage_cloud_fallback_approval_from_job(pending, request),
            request.attempt_id,
        )
        engine.agent_runtime.job_store.save(pending)

        rendered = engine.process("/cancel")

        self.assertIn("cancelado", rendered.lower())
        cancelled = engine.agent_runtime.get_job(turn_job.job_id)
        approval = cancelled.artifacts["cloud_fallback_approval"]
        self.assertEqual(approval["status"], "rejected")
        self.assertFalse(approval["approved"])

    def _stage_real_durable_retry(self, engine: ChatbotEngine, *, secret: str = "private-marker"):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "list_models", return_value=("llama3",)):
                with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                    with patch("nexo.ollama_client.requests.post"):
                        with self.assertRaises(CloudFallbackApprovalRequired) as raised:
                            engine.model_caller.call_model(
                                [{"role": "user", "content": f"analiza {secret}"}],
                                "local_fast",
                            )
        self.assertIsNotNone(raised.exception.retry_snapshot)
        job = engine.agent_runtime.start_turn_job(
            kind="analysis",
            objective="cloud durable",
            input_query="private snapshot owned by runtime",
        )
        engine._handle_cloud_fallback_approval_required(
            turn_job=job,
            approval_required=raised.exception,
            interpretation=SimpleNamespace(target_paths=(), reference_paths=(), output_paths=()),
            pipeline_run=None,
        )
        pending = engine.agent_runtime.get_job(job.job_id)
        public = _detect_pending_approval(engine)
        assert public is not None
        return pending, public

    def test_native_cloud_loop_requires_each_grant_and_survives_engine_restart(self) -> None:
        settings = Settings(
            workspace_path=self.root,
            models_file=self.models_file,
            allow_cloud_fallback=True,
            ask_before_cloud=True,
        )
        (self.root / "native_context.py").write_text("QA_NATIVE_ANSWER = 42\n", encoding="utf-8")
        engine = self._create_engine(settings)
        tools = tuple(tool for tool in registry_tool_definitions(engine.tool_registry) if tool.name == "read_file")
        self.assertEqual(len(tools), 1)

        def step(messages, definitions):
            result = engine.model_caller.call_model(messages, "local_fast", tools=definitions)
            return ToolLoopStepResult(result.response, result.tool_calls, result.finish_reason)

        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}),
            patch.object(engine.client, "list_models", return_value=("llama3",)),
            patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")),
            patch.object(engine.client, "chat_detailed", side_effect=OllamaClientError("offline")),
            patch("nexo.ollama_client.requests.post") as post,
            self.assertRaises(CloudFallbackApprovalRequired) as raised,
        ):
            TurnToolLoop(step_caller=step, registry=engine.tool_registry).run(
                [{"role": "user", "content": "Read native_context.py"}], tools, max_iterations=2
            )
        post.assert_not_called()
        job = engine.agent_runtime.start_turn_job(kind="analysis", objective="native cloud", input_query="inspect")
        engine._handle_cloud_fallback_approval_required(
            turn_job=job,
            approval_required=raised.exception,
            interpretation=SimpleNamespace(target_paths=(), reference_paths=(), output_paths=()),
            pipeline_run=None,
        )
        first = engine.agent_runtime.get_job(job.job_id)
        from nexo.skills.execution import scope_for_job

        skill_scope = scope_for_job(first, engine.tool_registry, self.root)
        self.assertFalse(skill_scope.invalid_reason, skill_scope.invalid_reason)
        first_digest = first.artifacts["cloud_fallback_approval"]["retry_binding_digest"]
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "native-read-1",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": '{"path":"native_context.py"}'},
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        }
        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}),
            patch("nexo.ollama_client.requests.post", return_value=response) as post,
            patch.object(engine.tool_registry, "execute", wraps=engine.tool_registry.execute) as execute,
        ):
            waiting, message = engine.agent_runtime.resolve_cloud_egress_approval(job.job_id)
        self.assertEqual(waiting.status, JobStatus.AWAITING_APPROVAL.value, message)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(execute.call_count, 1)
        self.assertEqual(waiting.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertEqual(waiting.task_state["status"], "awaiting_approval")
        digest = waiting.artifacts["cloud_fallback_approval"]["retry_binding_digest"]
        self.assertNotEqual(digest, first_digest)
        store = CloudRetryStore.for_data_dir(engine.agent_runtime.data_dir)
        snapshot = store.load(job.job_id, expected_fingerprint=digest)
        self.assertEqual(snapshot.native_loop.iteration, 2)
        self.assertEqual(len(snapshot.native_loop.steps), 1)
        self.assertEqual(snapshot.native_loop.steps[0].status, "ok")
        observations = [
            block
            for message in snapshot.messages
            if not isinstance(message.content, str)
            for block in message.content
            if isinstance(block, ToolResultContent)
        ]
        self.assertEqual(len(observations), 1)
        self.assertIn("QA_NATIVE_ANSWER = 42", observations[0].content)
        with self.assertRaises(ValueError):
            store.load(job.job_id, expected_fingerprint=first_digest)

        with patch("nexo.execution_isolation.ExecutionIsolation.detect", return_value=ExecutionIsolation()):
            restarted = ChatbotEngine._create_for_conversation_scope(
                settings, engine.conversation_scope, self.scope_store
            )
        response.json.return_value = {"choices": [{"message": {"content": "The answer is 42"}}]}
        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}),
            patch("nexo.ollama_client.requests.post", return_value=response) as post,
            patch.object(restarted.tool_registry, "execute", wraps=restarted.tool_registry.execute) as execute,
        ):
            completed, output = restarted.agent_runtime.resolve_cloud_egress_approval(job.job_id)
        self.assertEqual(post.call_count, 1)
        execute.assert_not_called()
        self.assertEqual(completed.status, JobStatus.COMPLETED.value)
        self.assertEqual(output, "The answer is 42")
        self.assertEqual(completed.artifacts["native_tool_loop_result"]["tool_steps"], 1)
        self.assertFalse(store._path(job.job_id).exists())

    def test_stop_accepted_during_a_native_resume_cancels_before_any_tool_runs(self) -> None:
        settings = Settings(
            workspace_path=self.root,
            models_file=self.models_file,
            allow_cloud_fallback=True,
            ask_before_cloud=True,
        )
        (self.root / "native_context.py").write_text("QA_NATIVE_ANSWER = 42\n", encoding="utf-8")
        engine = self._create_engine(settings)
        tools = tuple(tool for tool in registry_tool_definitions(engine.tool_registry) if tool.name == "read_file")

        def step(messages, definitions):
            result = engine.model_caller.call_model(messages, "local_fast", tools=definitions)
            return ToolLoopStepResult(result.response, result.tool_calls, result.finish_reason)

        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}),
            patch.object(engine.client, "list_models", return_value=("llama3",)),
            patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")),
            patch.object(engine.client, "chat_detailed", side_effect=OllamaClientError("offline")),
            patch("nexo.ollama_client.requests.post"),
            self.assertRaises(CloudFallbackApprovalRequired) as raised,
        ):
            TurnToolLoop(step_caller=step, registry=engine.tool_registry).run(
                [{"role": "user", "content": "Read native_context.py"}], tools, max_iterations=2
            )
        job = engine.agent_runtime.start_turn_job(kind="analysis", objective="native cloud", input_query="inspect")
        engine._handle_cloud_fallback_approval_required(
            turn_job=job,
            approval_required=raised.exception,
            interpretation=SimpleNamespace(target_paths=(), reference_paths=(), output_paths=()),
            pipeline_run=None,
        )
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "native-read-1",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": '{"path":"native_context.py"}'},
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        }

        def provider_call_then_stop(*args, **kwargs):
            # El usuario pulsa STOP mientras el proveedor aprobado responde con una llamada nativa.
            engine.agent_runtime.request_cancel_job(job.job_id)
            return response

        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}),
            patch("nexo.ollama_client.requests.post", side_effect=provider_call_then_stop) as post,
            patch.object(engine.tool_registry, "execute", wraps=engine.tool_registry.execute) as execute,
        ):
            cancelled, message = engine.agent_runtime.resolve_cloud_egress_approval(job.job_id)

        self.assertEqual(cancelled.status, JobStatus.CANCELLED.value, message)
        self.assertEqual(post.call_count, 1)
        execute.assert_not_called()  # la cancelacion aceptada gana a la herramienta pendiente
        self.assertFalse(CloudRetryStore.for_data_dir(engine.agent_runtime.data_dir)._path(job.job_id).exists())
        self.assertEqual(engine.agent_runtime.get_job(job.job_id).status, JobStatus.CANCELLED.value)

    def test_durable_runtime_approval_retries_exact_private_snapshot_and_cleans_terminal(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            )
        )
        secret = "ghp_private_retry_marker_123456789"
        pending, public = self._stage_real_durable_retry(engine, secret=secret)
        artifact = pending.artifacts["cloud_fallback_approval"]
        memory_before = engine.memory.snapshot()
        self.assertNotIn(secret, json.dumps(pending.to_dict()))
        retry_path = CloudRetryStore.for_data_dir(engine.agent_runtime.data_dir)._path(pending.job_id)
        self.assertTrue(retry_path.exists())
        # Simula reinicio: el grant es solo runtime y el retry se recupera del
        # snapshot autenticado, no de estado en memoria.
        engine.model_caller._cloud_egress_grants.clear()
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"choices": [{"message": {"content": "respuesta durable"}}]}
        original_commit = engine.agent_runtime.commit_cloud_fallback_retry

        def commit_then_restart(job_id):
            committed = original_commit(job_id)
            engine.model_caller._cloud_egress_grants.clear()
            return committed

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.agent_runtime, "commit_cloud_fallback_retry", side_effect=commit_then_restart):
                with patch("nexo.ollama_client.requests.post", return_value=response) as post:
                    rendered = DurableRuntimeApprovalAdapter().resolve(
                        engine,
                        engine.conversation_scope,
                        decision="approve",
                        conversation_id=engine.conversation_scope.conversation_id,
                        turn_id="t-approve",
                        job_id=pending.job_id,
                        token="",
                        expected_fingerprint=_approval_fingerprint(public),
                    )
        self.assertEqual(rendered, "respuesta durable")
        self.assertIn(secret, str(post.call_args.kwargs["json"]["messages"]))
        completed = engine.agent_runtime.get_job(pending.job_id)
        self.assertEqual(completed.status, JobStatus.COMPLETED.value)
        self.assertNotIn("cloud_fallback_approval", completed.artifacts)
        self.assertNotIn("approval_grants", completed.artifacts)
        self.assertEqual(completed.artifacts["cloud_fallback_result"]["attempt_id"], artifact["attempt_id"])
        self.assertFalse(retry_path.exists())
        self.assertEqual(engine.memory.snapshot(), memory_before)
        with self.assertRaisesRegex(ValueError, "ya no esta pendiente"):
            DurableRuntimeApprovalAdapter().resolve(
                engine,
                engine.conversation_scope,
                decision="approve",
                conversation_id=engine.conversation_scope.conversation_id,
                turn_id="t-double",
                job_id=pending.job_id,
                token="",
                expected_fingerprint=_approval_fingerprint(public),
            )

    def test_expired_cloud_receipt_cannot_dispatch_after_retry_is_committed(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            )
        )
        pending, _public = self._stage_real_durable_retry(engine)
        runtime = engine.agent_runtime
        caller = engine.model_caller
        resume = caller.resume_cloud_fallback_snapshot

        def resume_after_expiry(snapshot, running):
            caller._cloud_egress_grants.clear()
            with patch("nexo.provider_egress.time.time", return_value=4_102_444_800.0):
                return resume(snapshot, running)

        with (
            patch.object(caller, "resume_cloud_fallback_snapshot", side_effect=resume_after_expiry),
            patch("nexo.ollama_client.requests.post") as post,
        ):
            terminal, _message = runtime.resolve_cloud_egress_approval(pending.job_id)

        post.assert_not_called()
        self.assertEqual(terminal.status, JobStatus.FAILED.value)
        self.assertFalse(CloudRetryStore.for_data_dir(runtime.data_dir)._path(pending.job_id).exists())
        self.assertFalse(runtime.get_job(pending.job_id).requires_approval)

    def test_cli_and_http_approve_resume_the_same_durable_cloud_snapshot(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            )
        )

        cli_job, _ = self._stage_real_durable_retry(engine, secret="cli-resume-marker")
        with patch.object(
            engine.model_caller,
            "resume_cloud_fallback_snapshot",
            return_value=SimpleNamespace(response="respuesta por CLI"),
        ):
            rendered = engine.process(f"/approve {cli_job.job_id}")
        self.assertEqual(rendered, "respuesta por CLI")
        self.assertEqual(engine.agent_runtime.get_job(cli_job.job_id).status, JobStatus.COMPLETED.value)

        http_job, _ = self._stage_real_durable_retry(engine, secret="http-resume-marker")
        response: dict[str, object] = {}

        class _Handler:
            runtime = engine.agent_runtime

            @staticmethod
            def _read_body() -> dict[str, object]:
                return {}

            @staticmethod
            def _json(code: int, payload: dict[str, object]) -> None:
                response["code"] = code
                response["payload"] = payload

        with patch.object(
            engine.model_caller,
            "resume_cloud_fallback_snapshot",
            return_value=SimpleNamespace(response="respuesta por HTTP"),
        ):
            from nexo.http_routes_runtime import _dispatch_runtime_action_post

            _dispatch_runtime_action_post(_Handler(), f"/approvals/{http_job.job_id}/approve")
        self.assertEqual(response["code"], 200)
        self.assertEqual(
            response["payload"],
            {
                "job_id": http_job.job_id,
                "status": JobStatus.COMPLETED.value,
                "response": "respuesta por HTTP",
            },
        )
        self.assertEqual(engine.agent_runtime.get_job(http_job.job_id).status, JobStatus.COMPLETED.value)

    def test_runtime_cloud_resume_closes_terminally_before_reraising_control_interrupt(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            )
        )
        pending, _ = self._stage_real_durable_retry(engine, secret="interrupt-marker")
        retry_path = CloudRetryStore.for_data_dir(engine.agent_runtime.data_dir)._path(pending.job_id)
        interrupt = KeyboardInterrupt("stop after durable cleanup")

        with patch.object(engine.model_caller, "resume_cloud_fallback_snapshot", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt) as raised:
                engine.agent_runtime.resolve_cloud_egress_approval(pending.job_id)

        self.assertIs(raised.exception, interrupt)
        failed = engine.agent_runtime.get_job(pending.job_id)
        self.assertEqual(failed.status, JobStatus.FAILED.value)
        self.assertFalse(failed.requires_approval)
        self.assertNotIn("cloud_fallback_approval", failed.artifacts)
        self.assertFalse(retry_path.exists())

    def test_runtime_provider_egress_consumption_interrupt_closes_cloud_retry(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            )
        )
        pending, _ = self._stage_real_durable_retry(engine, secret="provider-interrupt-marker")
        engine.agent_runtime.approve_job(pending.job_id)
        committed = engine.agent_runtime.commit_cloud_fallback_retry(pending.job_id)
        committed.artifacts["provider_egress_approval"] = {"status": "pending"}
        engine.agent_runtime.job_store.save(committed)
        retry_path = CloudRetryStore.for_data_dir(engine.agent_runtime.data_dir)._path(pending.job_id)
        interrupt = KeyboardInterrupt("stop after egress consumption")

        with (
            patch.object(engine.agent_runtime, "approve_provider_egress_retry", return_value=committed),
            patch.object(engine.agent_runtime, "commit_cloud_fallback_retry", return_value=committed),
            patch.object(
                engine.model_caller,
                "resume_cloud_fallback_snapshot",
                return_value=SimpleNamespace(response="should not complete"),
            ),
            patch.object(engine.model_caller, "mark_provider_egress_consumed_from_job", side_effect=interrupt),
        ):
            with self.assertRaises(KeyboardInterrupt) as raised:
                engine.agent_runtime.resolve_cloud_egress_approval(pending.job_id)

        self.assertIs(raised.exception, interrupt)
        failed = engine.agent_runtime.get_job(pending.job_id)
        self.assertEqual(failed.status, JobStatus.FAILED.value)
        self.assertFalse(failed.requires_approval)
        self.assertNotIn("cloud_fallback_approval", failed.artifacts)
        self.assertFalse(retry_path.exists())

    def test_runtime_cloud_resume_save_failure_closes_retry(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            )
        )
        pending, _ = self._stage_real_durable_retry(engine, secret="save-failure-marker")
        retry_path = CloudRetryStore.for_data_dir(engine.agent_runtime.data_dir)._path(pending.job_id)
        original_save = engine.agent_runtime.job_store.save
        committed_saves = 0

        def fail_only_post_resume_save(current: AgentJob) -> AgentJob:
            nonlocal committed_saves
            approval = current.artifacts.get("cloud_fallback_approval")
            if (
                current.status == JobStatus.RUNNING.value
                and isinstance(approval, dict)
                and approval.get("status") == "retry_committed"
            ):
                committed_saves += 1
                if committed_saves == 2:
                    raise OSError("transient storage failure")
            return original_save(current)

        with (
            patch.object(
                engine.model_caller,
                "resume_cloud_fallback_snapshot",
                return_value=SimpleNamespace(response="should not complete"),
            ),
            patch.object(engine.agent_runtime.job_store, "save", side_effect=fail_only_post_resume_save),
        ):
            failed, message = engine.agent_runtime.resolve_cloud_egress_approval(pending.job_id)

        self.assertEqual(failed.status, JobStatus.FAILED.value)
        self.assertIn("forma segura", message)
        self.assertFalse(failed.requires_approval)
        self.assertNotIn("cloud_fallback_approval", failed.artifacts)
        self.assertFalse(retry_path.exists())

    def test_runtime_provider_egress_consumption_rejection_fails_closed(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            )
        )
        pending, _ = self._stage_real_durable_retry(engine, secret="provider-rejected-marker")
        engine.agent_runtime.approve_job(pending.job_id)
        # Igual que approve_provider_egress_retry en produccion: grant emitido, retry aun sin comprometer.
        approved = engine.agent_runtime.job_store.get(pending.job_id)
        approved.artifacts["provider_egress_approval"] = {"status": "pending"}
        engine.agent_runtime.job_store.save(approved)

        with (
            patch.object(engine.agent_runtime, "approve_provider_egress_retry", return_value=approved),
            patch.object(
                engine.model_caller,
                "resume_cloud_fallback_snapshot",
                return_value=SimpleNamespace(response="must not complete"),
            ),
            patch.object(engine.model_caller, "mark_provider_egress_consumed_from_job", return_value=False),
        ):
            failed, message = engine.agent_runtime.resolve_cloud_egress_approval(pending.job_id)

        self.assertEqual(failed.status, JobStatus.FAILED.value)
        self.assertIn("no pudo cerrarse", message)
        self.assertNotIn("cloud_fallback_approval", failed.artifacts)

    def test_runtime_stages_second_provider_approval_from_same_snapshot(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            )
        )
        pending, _ = self._stage_real_durable_retry(engine, secret="second-provider-marker")
        required = EgressApprovalRequired.__new__(EgressApprovalRequired)
        NonFallbackProviderError.__init__(required, "provider approval pending")

        def stage(job_id: str, _required: object) -> AgentJob:
            running = engine.agent_runtime.job_store.get(job_id)
            staged = replace(
                running.transition_to(JobStatus.AWAITING_APPROVAL.value, reason="provider pending"),
                requires_approval=True,
            )
            engine.agent_runtime.job_store.save(staged)
            return staged

        with (
            patch.object(engine.model_caller, "resume_cloud_fallback_snapshot", side_effect=required),
            patch.object(engine.agent_runtime, "stage_provider_egress_retry", side_effect=stage) as staged,
        ):
            waiting, message = engine.agent_runtime.resolve_cloud_egress_approval(pending.job_id)

        self.assertEqual(waiting.status, JobStatus.AWAITING_APPROVAL.value)
        self.assertTrue(waiting.requires_approval)
        self.assertIn("segunda aprobacion", message)
        staged.assert_called_once_with(pending.job_id, required)

    def test_runtime_closes_retry_if_second_provider_approval_cannot_persist(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            )
        )
        pending, _ = self._stage_real_durable_retry(engine, secret="provider-stage-failure-marker")
        required = EgressApprovalRequired.__new__(EgressApprovalRequired)
        NonFallbackProviderError.__init__(required, "provider approval pending")

        with (
            patch.object(engine.model_caller, "resume_cloud_fallback_snapshot", side_effect=required),
            patch.object(
                engine.agent_runtime,
                "stage_provider_egress_retry",
                side_effect=OSError("durable stage failed"),
            ),
            self.assertRaisesRegex(OSError, "durable stage failed"),
        ):
            engine.agent_runtime.resolve_cloud_egress_approval(pending.job_id)

        failed = engine.agent_runtime.get_job(pending.job_id)
        self.assertEqual(failed.status, JobStatus.FAILED.value)
        self.assertNotIn("cloud_fallback_approval", failed.artifacts)

    def test_runtime_cloud_resume_rejects_job_without_durable_approval(self) -> None:
        engine = self._create_engine(Settings(workspace_path=self.root, models_file=self.models_file))
        job = engine.agent_runtime.create_job(
            kind="cloud_fallback",
            objective="missing approval",
            input_query="missing approval",
        )

        with self.assertRaisesRegex(ValueError, "no tiene una aprobacion cloud durable"):
            engine.agent_runtime.resolve_cloud_egress_approval(job.job_id)

    def test_runtime_cloud_resume_fails_closed_when_snapshot_digest_is_missing(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            )
        )
        pending, _ = self._stage_real_durable_retry(engine, secret="missing-digest-marker")
        original_commit = engine.agent_runtime.commit_cloud_fallback_retry

        def commit_without_digest(job_id: str) -> AgentJob:
            committed = original_commit(job_id)
            approval = dict(committed.artifacts["cloud_fallback_approval"])
            approval.pop("retry_binding_digest", None)
            artifacts = dict(committed.artifacts)
            artifacts["cloud_fallback_approval"] = approval
            committed = replace(committed, artifacts=artifacts)
            engine.agent_runtime.job_store.save(committed)
            return committed

        with patch.object(
            engine.agent_runtime,
            "commit_cloud_fallback_retry",
            side_effect=commit_without_digest,
        ):
            failed, message = engine.agent_runtime.resolve_cloud_egress_approval(pending.job_id)

        self.assertEqual(failed.status, JobStatus.FAILED.value)
        self.assertIn("no existe un snapshot durable", message)
        self.assertNotIn("cloud_fallback_approval", failed.artifacts)

    def test_runtime_cloud_resume_fails_closed_without_model_caller(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            )
        )
        pending, _ = self._stage_real_durable_retry(engine, secret="missing-caller-marker")
        original_commit = engine.agent_runtime.commit_cloud_fallback_retry

        def commit_then_remove_caller(job_id: str) -> AgentJob:
            committed = original_commit(job_id)
            engine.agent_runtime.model_caller = None
            return committed

        with patch.object(
            engine.agent_runtime,
            "commit_cloud_fallback_retry",
            side_effect=commit_then_remove_caller,
        ):
            failed, message = engine.agent_runtime.resolve_cloud_egress_approval(pending.job_id)

        self.assertEqual(failed.status, JobStatus.FAILED.value)
        self.assertIn("forma segura", message)
        self.assertNotIn("cloud_fallback_approval", failed.artifacts)

    def test_http_cancel_revokes_pending_provider_egress_before_terminal_state(self) -> None:
        engine = self._create_engine(Settings(workspace_path=self.root, models_file=self.models_file))
        job = engine.agent_runtime.create_job(
            kind="cloud_fallback",
            objective="cancel provider egress",
            input_query="cancel provider egress",
        )
        job = replace(
            job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.AWAITING_APPROVAL.value),
            requires_approval=True,
            artifacts={"provider_egress_approval": {"status": "pending"}},
        )
        engine.agent_runtime.job_store.save(job)
        response: dict[str, object] = {}

        class _Handler:
            runtime = engine.agent_runtime

            @staticmethod
            def _read_body() -> dict[str, object]:
                return {}

            @staticmethod
            def _json(code: int, payload: dict[str, object]) -> None:
                response["code"] = code
                response["payload"] = payload

        def revoke(current: AgentJob) -> tuple[str, ...]:
            current.artifacts["provider_egress_approval"]["status"] = "rejected"
            return ("egress-request",)

        with patch.object(engine.model_caller, "reject_provider_egress_from_job", side_effect=revoke) as reject:
            from nexo.http_routes_runtime import _dispatch_runtime_action_post

            _dispatch_runtime_action_post(_Handler(), f"/missions/{job.job_id}/cancel")

        self.assertEqual(response["code"], 200)
        self.assertEqual(response["payload"], {"job_id": job.job_id, "status": JobStatus.CANCELLED.value})
        reject.assert_called_once()
        cancelled = engine.agent_runtime.get_job(job.job_id)
        self.assertEqual(cancelled.status, JobStatus.CANCELLED.value)
        self.assertEqual(cancelled.artifacts["provider_egress_approval"]["status"], "rejected")

    def test_durable_runtime_approval_rejects_tamper_double_approval_and_rejection_cleans(self) -> None:
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            )
        )
        pending, public = self._stage_real_durable_retry(engine)
        store = CloudRetryStore.for_data_dir(engine.agent_runtime.data_dir)
        retry_path = store._path(pending.job_id)
        envelope = json.loads(retry_path.read_text(encoding="utf-8"))
        envelope["payload"]["reason"] = "tampered"
        retry_path.write_text(json.dumps(envelope), encoding="utf-8")
        adapter = DurableRuntimeApprovalAdapter()
        with self.assertRaisesRegex(ValueError, "alterado"):
            adapter.resolve(
                engine,
                engine.conversation_scope,
                decision="approve",
                conversation_id=engine.conversation_scope.conversation_id,
                turn_id="t1",
                job_id=pending.job_id,
                token="",
                expected_fingerprint=_approval_fingerprint(public),
            )
        self.assertEqual(engine.agent_runtime.get_job(pending.job_id).status, JobStatus.AWAITING_APPROVAL.value)
        rejected_after_tamper = adapter.resolve(
            engine,
            engine.conversation_scope,
            decision="reject",
            conversation_id=engine.conversation_scope.conversation_id,
            turn_id="t-reject-tampered",
            job_id=pending.job_id,
            token="",
            expected_fingerprint=_approval_fingerprint(public),
        )
        self.assertIn("rechazado", rejected_after_tamper.lower())
        self.assertEqual(engine.agent_runtime.get_job(pending.job_id).status, JobStatus.BLOCKED.value)
        self.assertFalse(retry_path.exists())

        pending2, public2 = self._stage_real_durable_retry(engine, secret="reject-me")
        rendered = adapter.resolve(
            engine,
            engine.conversation_scope,
            decision="reject",
            conversation_id=engine.conversation_scope.conversation_id,
            turn_id="t2",
            job_id=pending2.job_id,
            token="",
            expected_fingerprint=_approval_fingerprint(public2),
        )
        self.assertIn("rechazado", rendered.lower())
        self.assertFalse(store._path(pending2.job_id).exists())
        with self.assertRaisesRegex(ValueError, "ya no esta pendiente"):
            adapter.resolve(
                engine,
                engine.conversation_scope,
                decision="reject",
                conversation_id=engine.conversation_scope.conversation_id,
                turn_id="t3",
                job_id=pending2.job_id,
                token="",
                expected_fingerprint=_approval_fingerprint(public2),
            )

    def test_cloud_provider_under_non_fallback_alias_is_policy_blocked(self) -> None:
        self.models_file.write_text(
            (
                "local_default:\n"
                "  provider: openai_compatible\n"
                "  model: gpt-4.1-mini\n"
                "  base_url: https://api.openai.com/v1\n"
                "  api_key_env: OPENAI_API_KEY\n"
                'local_fast:\n  provider: none\n  model: ""\n'
                'cloud_fallback:\n  provider: none\n  model: ""\n'
            ),
            encoding="utf-8",
        )
        engine = self._create_engine(
            Settings(
                workspace_path=self.root,
                models_file=self.models_file,
                allow_cloud_fallback=False,
                ask_before_cloud=True,
                model_privacy_mode="privacy_strict",
            ),
            self.root,
        )

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch("nexo.ollama_client.requests.post") as mocked_post:
                with self.assertRaises(ChatClientError):
                    engine.model_caller.call_profile(
                        [{"role": "user", "content": "hola"}],
                        engine.model_registry.local_default,
                    )

        mocked_post.assert_not_called()

    def test_no_preview_when_local_succeeds(self) -> None:
        # Availability belongs to this fixture, independently of installed models.
        with patch("nexo.ollama_client.OllamaClient.list_models", return_value=("llama3",)):
            engine = self._create_engine(
                Settings(workspace_path=self.root, models_file=self.models_file),
                self.root,
            )
            with patch.object(engine.client, "chat", return_value="local answer"):
                result = engine.model_caller.call_model([{"role": "user", "content": "hola"}], "local_fast")
        self.assertEqual(result.used_alias, "local_fast")
        self.assertIsNone(result.cloud_egress_preview)


if __name__ == "__main__":
    unittest.main()
