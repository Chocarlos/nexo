from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from nexo.bridge.handlers import RequestContext
from nexo.bridge.handlers import model_management as management
from nexo.conversation_scope import ConversationScope
from nexo.http_handlers.http_action_grants import HttpActionGrantStore
from nexo.llm_providers.health import ProviderHealth
from nexo.models import ModelProfile, ModelRegistry


def test_pull_framing_bounds_an_unterminated_line_before_consuming_the_stream():
    consumed = []

    def chunks(**_kwargs):
        for index in range(1000):
            consumed.append(index)
            yield b"x" * 1024

    with pytest.raises(ValueError, match="demasiado grande"):
        list(management._pull_lines(SimpleNamespace(iter_content=chunks)))
    assert len(consumed) == 17


def test_pull_framing_accepts_split_json_and_a_final_line_without_newline():
    response = SimpleNamespace(
        iter_content=lambda **_kwargs: iter([b'{"status":', b'"pulling"}\n{', b'"status":"success"}'])
    )
    assert list(management._pull_lines(response)) == [b'{"status":"pulling"}', b'{"status":"success"}']


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(management, "_GRANTS", HttpActionGrantStore())
    local = ModelProfile(provider="ollama", model="tiny", base_url="http://127.0.0.1:11434")
    cloud = ModelProfile(provider="anthropic", model="claude", base_url="https://api.anthropic.com")
    registry = ModelRegistry(local, local, cloud)
    providers = Mock()
    providers.get.side_effect = lambda alias: SimpleNamespace(
        client=SimpleNamespace(base_url=registry.resolve(alias).base_url)
    )
    providers.health_for_alias.return_value = ProviderHealth("ollama", "local_default", True, latency_ms=4)
    providers.benchmark_path.return_value = tmp_path / "benchmark.json"
    caller = SimpleNamespace(providers=providers, selection_policy=None)
    manager = Mock()
    manager.reload_into.return_value = registry
    engine = SimpleNamespace(
        model_registry=registry,
        provider_registry=providers,
        model_caller=caller,
        model_config_manager=manager,
        project_context=SimpleNamespace(profile=SimpleNamespace(data_dir=tmp_path)),
    )
    session = SimpleNamespace(engine=engine, is_busy=lambda: False, _closed=False)
    session.sync_bindings_if_idle = lambda callback: False if session.is_busy() else (callback(engine) or True)
    emitted = []
    scope = ConversationScope("a", tmp_path / "scratch", primary_working_directory=tmp_path)
    context = RequestContext("model.action", "a", "request", emitted.append, lambda: scope, lambda: session)

    def call(operation, **args):
        emitted.clear()
        management.handle(context, {"type": "model.action", "operation": operation, **args})
        return emitted[-1]

    return SimpleNamespace(
        call=call,
        context=context,
        emitted=emitted,
        session=session,
        engine=engine,
        providers=providers,
        manager=manager,
    )


def test_catalog_no_network_and_native_providers(env):
    result = env.call("status")["result"]
    assert result["status"] == "ok"
    assert {p["provider"] for p in result["details"]["profiles"]} == {"ollama", "anthropic"}
    env.providers.health_for_alias.assert_not_called()
    assert env.call("connection", alias="local_default")["result"]["details"]["latency_ms"] == 4
    env.providers.health_for_alias.assert_called_once_with("local_default", force=True)


def test_cloud_connection_requires_explicit_bound_approval(env):
    plan = env.call("connection", alias="cloud_fallback")["result"]
    assert plan["status"] == "approval_required" and plan["approval_id"] and plan["expires_at"]
    env.providers.health_for_alias.assert_not_called()
    denied = env.call("connection", alias="local_default", approval_id=plan["approval_id"], confirmation_token="models")
    assert denied["type"] == "error"
    assert (
        env.call("connection", alias="cloud_fallback", approval_id=plan["approval_id"], confirmation_token="models")[
            "result"
        ]["status"]
        == "ok"
    )
    assert (
        env.call("connection", alias="cloud_fallback", approval_id=plan["approval_id"], confirmation_token="models")[
            "type"
        ]
        == "error"
    )


def test_download_requires_approval_and_rejects_mutated_payload(env, monkeypatch):
    download = Mock(return_value={"downloaded": True})
    monkeypatch.setattr(management, "_download", download)
    plan = env.call("download", alias="local_default", model="tiny")["result"]
    download.assert_not_called()
    assert (
        env.call(
            "download",
            alias="local_default",
            model="other",
            approval_id=plan["approval_id"],
            confirmation_token="models",
        )["type"]
        == "error"
    )
    assert (
        env.call(
            "download",
            alias="local_default",
            model="tiny",
            approval_id=plan["approval_id"],
            confirmation_token="models",
        )["result"]["status"]
        == "ok"
    )
    download.assert_called_once()
    assert (
        env.call(
            "download",
            alias="local_default",
            model="tiny",
            approval_id=plan["approval_id"],
            confirmation_token="models",
        )["type"]
        == "error"
    )
    assert env.call("download", alias="cloud_fallback")["result"]["status"] == "unavailable"


def test_fallback_reuses_manager_and_does_not_enable_cloud(env):
    plan = env.call("fallback", fallback_order=["local_fast", "local_default"])["result"]
    env.manager.update_selection.assert_not_called()
    assert (
        env.call(
            "fallback",
            fallback_order=["local_fast", "local_default"],
            approval_id=plan["approval_id"],
            confirmation_token="models",
        )["result"]["status"]
        == "ok"
    )
    env.manager.update_selection.assert_called_once_with(fallback_order=("local_fast", "local_default"))
    env.manager.reload_into.assert_called_once_with(env.engine.model_caller)


def test_benchmark_keeps_cloud_off_and_returns_actual_metrics(env, monkeypatch):
    benchmark = Mock(return_value={"aliases": {"local_default": {"status": "OK", "latency_ms": 8}}})
    monkeypatch.setattr(management, "run_backend_benchmark", benchmark)
    result = env.call("benchmark")["result"]
    assert result["details"]["aliases"]["local_default"]["latency_ms"] == 8
    assert benchmark.call_args.kwargs["allow_cloud"] is False


@pytest.mark.parametrize(
    "args",
    [
        {"operation": "connection", "alias": "unknown"},
        {"operation": "download", "alias": "local_default", "model": "bad\nmodel"},
        {"operation": "fallback", "fallback_order": [True]},
        {"operation": "fallback", "fallback_order": ["local_fast", "local_fast"]},
        {"operation": "status", "path": "secret"},
    ],
)
def test_invalid_inputs_fail_closed(env, args):
    operation = args.pop("operation")
    assert env.call(operation, **args)["type"] == "error"
    env.providers.health_for_alias.assert_not_called()
    env.manager.update_selection.assert_not_called()


def test_busy_turn_and_expired_or_restarted_grant(env, monkeypatch):
    plan = env.call("fallback", fallback_order=[])["result"]
    monkeypatch.setattr(management, "_GRANTS", HttpActionGrantStore())
    assert (
        env.call("fallback", fallback_order=[], approval_id=plan["approval_id"], confirmation_token="models")["type"]
        == "error"
    )
    env.session.is_busy = lambda: True
    assert env.call("benchmark")["type"] == "error"


def test_registry_wires_real_multiplexer(env, tmp_path):
    from tests.test_bridge_graph import _Client, _engine

    def factory(root, conversation):
        engine = _engine(root, conversation)
        engine.model_registry = env.engine.model_registry
        engine.provider_registry = env.providers
        return engine

    client = _Client(tmp_path / "wire", engine_factory=factory)
    try:
        assert client.call("model.action", operation="status")[-1]["result"]["status"] == "ok"
        client.events.clear()
        client.mux.handle({"type": "hello", "id": "hello"})
        ready = next(event for event in client.events if event["type"] == "ready")
        assert ready["capabilities"]["features"]["model_management"] == 1
    finally:
        client.mux.close()
