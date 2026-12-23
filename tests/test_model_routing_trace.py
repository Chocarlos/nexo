import json
import threading
from contextvars import copy_context
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from nexo.llm_providers.base import ModelResponse
from nexo.model_routing_trace import capture_routing, current_trace, record_focus, record_selection
from nexo.models import ModelProfile
from nexo.ollama_client import ChatClientError
from nexo.provider_egress import EgressApprovalRequired
from tests.test_project_cloud_wiring import build_caller


@pytest.fixture
def caller(tmp_path, monkeypatch):
    result, _, _ = build_caller(tmp_path, monkeypatch)
    for alias in ("local_default", "cloud_fallback"):
        provider = MagicMock()
        provider.generate.return_value = ModelResponse(provider="test", alias=alias, model="test", content="ok")
        result.providers.providers[alias] = provider
    return result


def call(caller, alias):
    return caller._call_profile_and_collect(
        [{"role": "system", "content": "password=never-persist"}, {"role": "user", "content": "private prompt"}],
        caller.model_registry.resolve(alias),
        alias_override=alias,
        cloud_grant_expires_at=4102444800.0,
    )


def test_real_caller_observes_calls_and_cannot_leak_previous_turn(caller):
    with capture_routing() as trace:
        assert call(caller, "cloud_fallback")[0] == "ok"
        first = trace.seal()
    assert first["cloud_used"] and first["cloud_status"] == "returned"
    assert first["fallback_chain"] == ["cloud_fallback"]
    assert first["data_sent"] == ["prompt_text", "conversation_context"]
    assert "private prompt" not in json.dumps(first) and "never-persist" not in json.dumps(first)
    with capture_routing() as trace:
        second = trace.seal()
    assert second["effective_model_id"] == "none" and second["call_count"] == 0
    assert not second["cloud_used"] and not second["data_sent"]


def test_failed_cloud_dispatch_is_unconfirmed_not_a_false_local_turn(caller):
    caller.providers.providers["cloud_fallback"].generate.side_effect = OSError("password=secret-error")
    with capture_routing() as trace:
        with pytest.raises(OSError):
            call(caller, "cloud_fallback")
        facts = trace.seal()
    assert facts["cloud_used"] and facts["cloud_status"] == "unconfirmed"
    assert facts["data_sent"] == ["prompt_text", "conversation_context"]
    assert "secret-error" not in json.dumps(facts)


def test_policy_denial_has_no_provider_attempt_even_with_an_old_approval(caller):
    caller.settings = replace(caller.settings, allow_cloud_fallback=False)
    with capture_routing() as trace:
        with pytest.raises(ChatClientError, match="Cloud bloqueado"):
            call(caller, "cloud_fallback")
        facts = trace.seal()
    caller.providers.providers["cloud_fallback"].generate.assert_not_called()
    assert facts["call_count"] == 0 and facts["cloud_status"] == "none"


def test_provider_attachment_gate_does_not_claim_cloud_contact(caller):
    pending = EgressApprovalRequired([SimpleNamespace(provider="test")], [SimpleNamespace(request_id="pending")])
    caller.providers.providers["cloud_fallback"].generate.side_effect = pending
    with capture_routing() as trace:
        with pytest.raises(EgressApprovalRequired):
            call(caller, "cloud_fallback")
        facts = trace.seal()
    assert facts["cloud_status"] == "awaiting_approval"
    assert not facts["cloud_used"] and not facts["data_sent"]


def test_concurrent_real_calls_keep_separate_execution_facts(caller):
    barrier = threading.Barrier(2)
    snapshots = {}

    def worker(alias):
        with capture_routing() as trace:
            barrier.wait(5)
            call(caller, alias)
            snapshots[alias] = trace.seal()

    threads = [threading.Thread(target=worker, args=(alias,)) for alias in ("local_default", "cloud_fallback")]
    for worker_thread in threads:
        worker_thread.start()
    for worker_thread in threads:
        worker_thread.join(10)
        assert not worker_thread.is_alive()
    assert snapshots["local_default"]["fallback_chain"] == ["local_default"]
    assert not snapshots["local_default"]["cloud_used"]
    assert snapshots["cloud_fallback"]["fallback_chain"] == ["cloud_fallback"]
    assert snapshots["cloud_fallback"]["cloud_used"]


def test_trace_bounds_and_exception_restore_and_late_worker(caller):
    with capture_routing() as outer:
        record_focus("revision", "requested")
        with pytest.raises(RuntimeError), capture_routing():
            raise RuntimeError("controlled")
        assert current_trace() is outer
        late = copy_context()
        for _ in range(70):
            call(caller, "local_default")
        facts = outer.seal()
        late.run(record_focus, "depuracion", "wrong")
        assert outer.seal() == facts
    assert current_trace() is None
    assert facts["effective_mode"] == "revision"
    assert facts["call_count"] == 70 and len(facts["fallback_chain"]) == 64 and facts["truncated"]


def test_in_flight_cloud_is_uncertain_when_its_trace_is_sealed(caller):
    started, release = threading.Event(), threading.Event()

    def generate(_request):
        started.set()
        assert release.wait(5)
        return ModelResponse(provider="test", alias="cloud_fallback", model="cloud", content="ok")

    caller.providers.providers["cloud_fallback"].generate.side_effect = generate
    with capture_routing() as trace:
        context = copy_context()
        worker = threading.Thread(target=context.run, args=(call, caller, "cloud_fallback"))
        worker.start()
        try:
            assert started.wait(5)
            sealed = trace.seal()
            assert sealed["cloud_status"] == "unconfirmed" and sealed["cloud_used"]
            assert sealed["data_sent"] == ["prompt_text", "conversation_context"]
        finally:
            release.set()
            worker.join(10)
        assert not worker.is_alive() and trace.seal() == sealed


def test_actual_engine_observes_the_pinned_focus_before_deterministic_response(tmp_path, monkeypatch):
    from nexo.core import ChatbotEngine
    from nexo.router import RouteDecision
    from nexo.turn_modes import set_response_mode

    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")
    engine = ChatbotEngine.create_for_conversation(
        conversation_id="a",
        data_root=tmp_path / "data",
        primary_working_directory=root,
        open_as_project=True,
        resume_jobs=False,
    )
    set_response_mode(engine.session, "pinned", "revision")
    route = RouteDecision(
        mode_override="depuracion",
        model_alias="local_fast",
        requires_retrieval=False,
        deep_analysis=False,
        deterministic_response="controlled",
        reason="test",
    )
    monkeypatch.setattr("nexo.core_turns.TaskRouter.route", lambda *args, **kwargs: route)
    with capture_routing() as trace:
        assert engine.process("Consulta general") == "controlled"
        facts = trace.seal()
    assert facts["effective_mode"] == "revision" and facts["mode_observed"]
    assert facts["call_count"] == 0 and facts["effective_model_id"] == "none"


def test_model_paths_and_sensitive_selection_reason_never_enter_metadata(caller):
    profile = replace(caller.model_registry.local_default, model="C:/Users/private/model.gguf")
    with capture_routing() as trace:
        record_selection("password=synthetic-secret C:/Users/private/config.json")
        caller._call_profile_and_collect(
            [{"role": "user", "content": "private"}], profile, alias_override="local_default"
        )
        facts = trace.seal()
    encoded = json.dumps(facts)
    assert "C:/Users" not in encoded and "synthetic-secret" not in encoded
    assert facts["effective_model_id"] == "ollama:unknown"
    assert facts["reasons"] == ["Detalle de seleccion omitido por privacidad."]


def test_real_loopback_http_call_is_recorded_without_persisting_its_payload(caller):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            body = json.dumps({"choices": [{"message": {"content": "controlled reply"}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    worker.start()
    try:
        profile = ModelProfile(
            provider="openai_compatible_local", model="loopback", base_url=f"http://127.0.0.1:{server.server_port}/v1"
        )
        with capture_routing() as trace:
            text, _ = caller._call_profile_and_collect(
                [{"role": "user", "content": "private wire content"}], profile, alias_override="loopback_probe"
            )
            facts = trace.seal()
        assert text == "controlled reply" and received[0]["messages"][0]["content"] == "private wire content"
        assert facts["effective_model_id"] == "openai_compatible_local:loopback"
        assert facts["call_count"] == 1 and not facts["cloud_used"]
        assert "private wire content" not in json.dumps(facts)
    finally:
        server.shutdown()
        server.server_close()
        worker.join(5)
        assert not worker.is_alive()
