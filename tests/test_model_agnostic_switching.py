"""Pruebas de conmutacion agnostica en caliente sobre los 4 adaptadores (I7.3)."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from nexo.bridge import protocol
from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.bridge.production_services import (
    ConversationCatalogLifecycleAdapter,
    ConversationModelSettingsAdapter,
)
from nexo.config import Settings
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.hooks import HookRegistry
from nexo.llm_providers.anthropic_provider import AnthropicProvider
from nexo.llm_providers.base import ModelRequest
from nexo.llm_providers.factory import ProviderRegistry
from nexo.llm_providers.llamacpp_provider import LlamaCppProvider
from nexo.llm_providers.ollama_provider import OllamaProvider
from nexo.llm_providers.openai_compatible_provider import OpenAICompatibleProvider
from nexo.model_inventory import ModelInventoryService
from nexo.model_targets import ConversationModelSettingsService
from nexo.models import ModelRegistry
from nexo.ollama_client import OllamaClient
from nexo.operational_memory import OperationalMemory
from nexo.patch_record import PatchRecord, PatchRecordStore
from nexo.project_context import ProjectContextManager


def _start_four_backend_server():
    calls: list[str] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/api/tags":
                self._write_json(200, {"models": [{"name": "llama3.2"}]})
                return
            if self.path == "/api/show":
                self._write_json(200, {"capabilities": ["completion", "tools"]})
                return
            if self.path.endswith("/models"):
                self._write_json(
                    200,
                    {
                        "data": [
                            {"id": "qwen.gguf"},
                            {"id": "gpt-4.1-mini"},
                            {"id": "claude-test", "display_name": "Claude Test", "capabilities": {}},
                        ]
                    },
                )
                return
            self.send_error(404)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length:
                self.rfile.read(length)
            if self.path == "/api/show":
                self._write_json(200, {"capabilities": ["completion", "tools"]})
                return
            calls.append(self.path)
            if self.path == "/api/chat":
                self._write_json(
                    200,
                    {
                        "model": "llama3.2",
                        "message": {"role": "assistant", "content": "respuesta ollama"},
                        "done": True,
                        "prompt_eval_count": 8,
                        "eval_count": 4,
                    },
                )
                return
            if self.path == "/llamacpp/v1/chat/completions":
                self._write_json(
                    200,
                    {
                        "choices": [{"message": {"content": "respuesta llamacpp"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 9, "completion_tokens": 5},
                    },
                )
                return
            if self.path == "/compat/v1/chat/completions":
                self._write_json(
                    200,
                    {
                        "choices": [{"message": {"content": "respuesta openai_compat"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 6},
                    },
                )
                return
            if self.path == "/v1/messages":
                self._write_json(
                    200,
                    {
                        "content": [{"type": "text", "text": "respuesta anthropic"}],
                        "usage": {"input_tokens": 11, "output_tokens": 7},
                        "stop_reason": "end_turn",
                    },
                )
                return
            self.send_error(404)

        def _write_json(self, code: int, payload: dict[str, object]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format: str, *args: object) -> None:
            del format, args

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}", calls


def test_hot_switching_across_four_adapters_preserves_state_and_enforces_egress(tmp_path: Path, monkeypatch) -> None:
    server, base_url, http_calls = _start_four_backend_server()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test-secret-123456789")
    try:
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        extra_dir = tmp_path / "shared-docs"
        extra_dir.mkdir()
        data_dir = tmp_path / "data"
        data_dir.mkdir()

        registry = ModelRegistry.from_payload(
            {
                "model_selection": {
                    "mode": "auto",
                    "default_backend": "local_default",
                    "allow_runtime_switching": True,
                    "fallback_order": ["local_default", "local_cpp", "local_oai", "cloud_fallback"],
                },
                "local_default": {"provider": "ollama", "model": "llama3.2", "enabled": True, "base_url": base_url},
                "local_fast": {"provider": "ollama", "model": "llama3.2", "enabled": True, "base_url": base_url},
                "local_cpp": {
                    "provider": "llamacpp",
                    "model": "qwen.gguf",
                    "enabled": True,
                    "base_url": f"{base_url}/llamacpp/v1",
                },
                "local_oai": {
                    "provider": "openai_compatible",
                    "model": "gpt-4.1-mini",
                    "enabled": True,
                    "base_url": f"{base_url}/compat/v1",
                    "api_key_env": "OPENAI_API_KEY",
                },
                "cloud_fallback": {
                    "provider": "anthropic",
                    "model": "claude-test",
                    "enabled": True,
                    "base_url": "https://api.anthropic.com",
                    "api_key_env": "ANTHROPIC_API_KEY",
                },
            },
            fallback_model="llama3.2",
        )
        providers = ProviderRegistry(
            model_registry=registry,
            providers={
                "local_default": OllamaProvider(
                    alias="local_default",
                    model="llama3.2",
                    client=OllamaClient(base_url=base_url, model="llama3.2"),
                ),
                "local_fast": OllamaProvider(
                    alias="local_fast",
                    model="llama3.2",
                    client=OllamaClient(base_url=base_url, model="llama3.2"),
                ),
                "local_cpp": LlamaCppProvider(alias="local_cpp", model="qwen.gguf", base_url=f"{base_url}/llamacpp/v1"),
                "local_oai": OpenAICompatibleProvider(
                    alias="local_oai",
                    model="gpt-4.1-mini",
                    base_url=f"{base_url}/compat/v1",
                    api_key_env="OPENAI_API_KEY",
                ),
                "cloud_fallback": AnthropicProvider(alias="cloud_fallback", model="claude-test", base_url=base_url),
            },
        )
        # Empieza con politica local estricta: cloud bloqueado por licencia / egress
        monkeypatch.setattr(
            "nexo.cloud_license_gate.cloud_profiles_block_reason",
            lambda: "sin licencia",
        )
        settings = Settings(model_privacy_mode="local_only", allow_cloud_fallback=False, ask_before_cloud=True)
        inventory = ModelInventoryService(
            settings=settings,
            model_registry=registry,
            provider_registry=providers,
            ollama_client=OllamaClient(base_url=base_url, model="llama3.2"),
        )
        scope_store = ConversationScopeStore(data_dir)
        catalog = ConversationCatalog(scope_store)
        conv_id = catalog.create("conv-switch-1", title="Hot Switch", activate=True).conversation_id
        scope = scope_store.update(
            conv_id,
            lambda current: replace(
                current,
                primary_working_directory=workspace,
                additional_working_directories=(extra_dir,),
                permission_mode=PermissionMode.ACCEPT_EDITS,
                model_target_id="ollama:llama3.2",
            ),
        )
        model_settings_svc = ConversationModelSettingsService(targets=inventory)
        model_adapter = ConversationModelSettingsAdapter(
            inventory=inventory, settings_service=model_settings_svc, scope_store=scope_store
        )

        memory = OperationalMemory.for_data_dir(data_dir)
        memory.record_failure(
            module_path="app.py",
            error_signature="assert fail",
            successful_fix_summary="Conservar politica de pruebas",
        )
        project_ctx = ProjectContextManager(
            workspace,
            ".chatbot_data",
            data_dir_override=data_dir,
            discover_project_root=False,
        )
        hook_registry = HookRegistry(project_ctx)
        patch_store = PatchRecordStore(data_dir)
        checkpoint = PatchRecord(
            patch_id="patch-1",
            mission_id="mission-1",
            affected_paths=("app.py",),
            pre_patch_hash={"app.py": "sha-pre"},
            post_patch_hash={"app.py": "sha-post"},
            timestamp="2026-12-08T00:00:00Z",
            risk_class="low",
            applied_by="agent",
        )
        patch_store.record(checkpoint)
        resolver = SimpleNamespace(conversation_scope=scope)

        class _LiveEngine:
            def __init__(self) -> None:
                self.model_registry = registry
                self.tool_registry = SimpleNamespace(filesystem_scope_resolver=resolver)
                self.permission_mode = PermissionMode.ACCEPT_EDITS
                self.hooks = hook_registry
                self.history: list[dict[str, str]] = []
                self.session = SimpleNamespace(messages=[], tool_events=[])
                self.pending_patch = None
                self.pending_action = None
                self.pending_plan = None
                self.agent_runtime = None
                self.event_bus = None
                self.conversation_scope = scope
                self.conversation_scope_store = scope_store
                self.model_target_binding = None
                self.model_target_allow_runtime_switching = True
                self.response_cycle = SimpleNamespace(model_target_binding=None)

            def process(
                self,
                text: str,
                progress_callback=None,
                stream_callback=None,
                attachment_ids=(),
            ) -> str:
                del progress_callback, stream_callback, attachment_ids
                binding = self.model_target_binding
                alias = binding.profile_alias if binding is not None else "local_default"
                provider = providers.get(alias)
                assert provider is not None
                resp = provider.generate(
                    ModelRequest(
                        alias=alias,
                        model=binding.target.model if binding is not None else "llama3.2",
                        messages=[*self.history, {"role": "user", "content": text}],
                    )
                )
                self.history.append({"role": "user", "content": text})
                self.history.append({"role": "assistant", "content": resp.content})
                self.session.messages.append({"role": "user", "content": text})
                self.session.messages.append({"role": "assistant", "content": resp.content})
                return resp.content

            def close(self) -> None:
                return None

        engine = _LiveEngine()
        emitted: list[dict[str, object]] = []
        mux = BridgeMultiplexer(
            engine_factory=lambda _conv_id: engine,
            emit=emitted.append,
            initial_conversation_id=conv_id,
            lifecycle=ConversationCatalogLifecycleAdapter(catalog),
            model_settings=model_adapter,
        )

        # 1) Ollama -> 2) llama.cpp en modo local_only estricto
        for req_id, target_id, prompt, expected_reply in (
            (1, "ollama:llama3.2", "turno 1", "respuesta ollama"),
            (2, "llamacpp:qwen.gguf", "turno 2", "respuesta llamacpp"),
        ):
            mux.handle(
                {"type": protocol.REQ_MODEL_SET, "id": req_id, "conversation_id": conv_id, "model_id": target_id}
            )
            mux.wait(20)
            mux.handle({"type": protocol.REQ_CHAT, "id": req_id + 10, "conversation_id": conv_id, "text": prompt})
            mux.wait(20)
            assert engine.history[-1]["content"] == expected_reply, f"emitted={emitted[-8:]}"

        # Sin licencia ni politica cloud, conmutar a proveedores cloud (OpenAI-compat / Anthropic) falla cerrado
        for blocked_id, blocked_target in ((20, "openai_compatible:gpt-4.1-mini"), (21, "anthropic:claude-test")):
            mux.handle(
                {
                    "type": protocol.REQ_MODEL_SET,
                    "id": blocked_id,
                    "conversation_id": conv_id,
                    "model_id": blocked_target,
                }
            )
            mux.wait(20)
        assert any(
            event.get("type") == protocol.EVT_ERROR and "cloud_profiles: sin licencia" in str(event.get("message", ""))
            for event in emitted
        )
        assert engine.model_target_binding is not None
        assert engine.model_target_binding.target.target_id == "llamacpp:qwen.gguf"

        # 3) Con licencia y politica cloud habilitadas explicitamente: OpenAI-compatible -> 4) Anthropic
        monkeypatch.setattr(
            "nexo.cloud_license_gate.cloud_profiles_block_reason",
            lambda: "",
        )
        inventory.settings = replace(
            settings,
            model_privacy_mode="hybrid",
            allow_cloud_fallback=True,
            ask_before_cloud=False,
        )
        inventory.invalidate(invalidate_ollama=False)
        for req_id, target_id, prompt, expected_reply in (
            (22, "openai_compatible:gpt-4.1-mini", "turno 3", "respuesta openai_compat"),
            (23, "anthropic:claude-test", "turno 4", "respuesta anthropic"),
        ):
            mux.handle(
                {"type": protocol.REQ_MODEL_SET, "id": req_id, "conversation_id": conv_id, "model_id": target_id}
            )
            mux.wait(20)
            assert any(
                event.get("type") == protocol.EVT_MODEL_CHANGED
                and isinstance(event.get("model"), dict)
                and event["model"].get("target_id") == target_id  # type: ignore[union-attr]
                for event in emitted
            ), f"emitted={emitted[-6:]}"
            mux.handle({"type": protocol.REQ_CHAT, "id": req_id + 10, "conversation_id": conv_id, "text": prompt})
            mux.wait(20)
            assert engine.history[-1]["content"] == expected_reply, f"emitted={emitted[-8:]}"
        mux.close()

        assert engine.history[-1]["content"] == "respuesta anthropic"
        assert len(engine.history) == 8  # 4 turnos completos consecutivos
        # Verifica preservacion estricta tras los 4 adaptadores
        assert scope_store.load(conv_id).primary_working_directory == workspace
        assert scope_store.load(conv_id).additional_working_directories == (extra_dir,)
        assert resolver.conversation_scope.primary_working_directory == workspace
        assert len(memory.snapshot().failure_patterns) == 1
        assert scope_store.load(conv_id).permission_mode is PermissionMode.ACCEPT_EDITS
        assert engine.permission_mode is PermissionMode.ACCEPT_EDITS
        assert engine.hooks is hook_registry
        assert patch_store.list_all() == (checkpoint,)
        assert {"/api/chat", "/llamacpp/v1/chat/completions", "/compat/v1/chat/completions", "/v1/messages"}.issubset(
            set(http_calls)
        )
    finally:
        server.shutdown()
        server.server_close()
