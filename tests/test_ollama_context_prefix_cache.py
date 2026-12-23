from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

from nexo.activity import ActivityLogger
from nexo.config import Settings
from nexo.llm_providers.base import ToolCall, ToolDefinition
from nexo.model_caller import ModelCaller
from nexo.models import ModelProfile, ModelRegistry
from nexo.ollama_client import OllamaClient
from nexo.ollama_execution import resolve_ollama_advanced
from nexo.prompt_cache import PromptPrefixTracker, request_prefix_identity
from nexo.tool_schemas import registry_tool_definitions
from nexo.turn_tool_loop import ToolLoopStepResult, TurnToolLoop
from tests.test_turn_tool_loop import _registry_with_echo


def test_context_precedence_prefers_explicit_then_profile_then_setting() -> None:
    assert resolve_ollama_advanced({"num_ctx": 16384, "options": {"num_ctx": 9000}}, 8192, 4096)[0]["num_ctx"] == 16384
    assert resolve_ollama_advanced({}, 8192, 4096)[0]["num_ctx"] == 8192
    assert resolve_ollama_advanced({}, 0, 4096)[0]["num_ctx"] == 4096
    assert "num_ctx" not in resolve_ollama_advanced({}, 0, 0)[0]


def test_real_ollama_request_prefix_changes_only_when_effective_configuration_changes(tmp_path: Path) -> None:
    observed: list[dict[str, object]] = []
    context_length = 32768

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def reply(self, data):
            payload = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            self.reply({"models": [{"name": "fixture:latest"}]})

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/api/show":
                self.reply(
                    {
                        "template": "fixture",
                        "model_info": {
                            "general.architecture": "llama",
                            "llama.context_length": context_length,
                        },
                    }
                )
            else:
                observed.append(request)
                self.reply({"message": {"content": "OK"}, "done": True, "prompt_eval_count": 10, "eval_count": 2})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base_url = f"http://127.0.0.1:{server.server_port}"
            settings = Settings(
                workspace_path=tmp_path,
                ollama_base_url=base_url,
                ollama_model="fixture:latest",
                request_timeout_seconds=300,
                ollama_num_ctx=4096,
            )
            config = tmp_path / "models.yaml"
            config.write_text(
                "local_default:\n"
                "  provider: ollama\n"
                "  model: fixture:latest\n"
                "  max_context_tokens: 8192\n"
                "  advanced: {num_ctx: 16384}\n",
                encoding="utf-8",
            )
            model_registry = ModelRegistry.load(config, settings.ollama_model)
            client = OllamaClient(base_url, settings.ollama_model, timeout_seconds=settings.request_timeout_seconds)
            caller = ModelCaller(
                client=client,
                settings=settings,
                model_registry=model_registry,
                activity_logger=ActivityLogger(tmp_path / "activity.log"),
            )
            tool_one = ToolDefinition("read_demo", "Read fixture", {"type": "object"})
            tool_two = ToolDefinition("search_demo", "Search fixture", {"type": "object"})
            result = []
            for tools in ((tool_one, tool_two), (tool_one, tool_two), (tool_one,)):
                result.append(
                    caller.call_model(
                        [{"role": "system", "content": "Static prompt"}, {"role": "user", "content": "Consulta"}],
                        "local_default",
                        tools=tools,
                    )
                )
            assert result[0].prompt_prefix_hash and result[0].prompt_prefix_hash == result[1].prompt_prefix_hash
            assert result[1].prompt_prefix_hash != result[2].prompt_prefix_hash
            assert observed[0]["options"]["num_ctx"] == 16384
            assert client.timeout_seconds == 300

            context_length = 4096
            client.show_model(settings.ollama_model, force=True)
            caller.call_model(
                [{"role": "system", "content": "Static prompt"}, {"role": "user", "content": "Otra consulta"}],
                "local_default",
                tools=(tool_one,),
            )
            assert observed[-1]["options"]["num_ctx"] == 4096
            assert "16384 a 4096" in (tmp_path / "activity.log").read_text(encoding="utf-8")
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_live_revocation_denies_the_launch_and_rebuilds_the_next_view(tmp_path: Path) -> None:
    registry = _registry_with_echo(tmp_path)
    initial = registry_tool_definitions(registry, mode="BUILD")
    seen: list[set[str]] = []

    def step(messages, tools, *, streaming=False):
        seen.append({tool.name for tool in tools})
        if len(seen) == 1:
            registry._specs.pop("echo_tool")
            return ToolLoopStepResult(
                content="", tool_calls=(ToolCall("late", "echo_tool", json.dumps({"text": "revoked"})),)
            )
        return ToolLoopStepResult(content="Listo")

    result = TurnToolLoop(step_caller=step, registry=registry).run(
        [{"role": "user", "content": "Comprueba revocacion."}],
        initial,
        live_definitions=lambda: registry_tool_definitions(registry, mode="BUILD"),
    )
    assert result.stopped_reason == "completed"
    assert result.steps[0].status == "blocked"
    assert "echo_tool" in seen[0] and "echo_tool" not in seen[1]


def test_request_fingerprint_binds_permission_revision_and_message_boundaries() -> None:
    profile = ModelProfile(provider="ollama", model="fixture:latest")
    tracker = PromptPrefixTracker()
    scope = SimpleNamespace(conversation_id="a", policy_generation=1, permission_mode="ask", network_access=False)

    def digest(messages):
        identity = request_prefix_identity(
            profile,
            advanced={},
            tools=(),
            scope=scope,
            reasoning_effort="",
            json_mode=False,
            timeout=120,
            backend_template="",
        )
        return tracker.stable_prefix_hash(messages, request_identity=identity)[0]

    one = [{"role": "system", "content": "a\n\nb"}]
    two = [{"role": "system", "content": "a"}, {"role": "system", "content": "b"}]
    old = digest(one)
    assert old != digest(two)
    scope.policy_generation += 1
    assert old != digest(one)
