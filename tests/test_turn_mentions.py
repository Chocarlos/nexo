"""Desktop mention syntax reaches the real chat context without persistent authority."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from nexo.config import Settings
from nexo.context_mentions import parse_mentions, strip_mentions
from nexo.contracts import ReasoningEffort
from nexo.core import ChatbotEngine
from nexo.project_context import ProjectContextManager
from nexo.response_cycle_result import ResponseCycleResult
from nexo.router import RouteDecision
from nexo.turn_mention_context import MAX_TURN_MENTIONS, build_turn_mention_context
from nexo.validator import ValidationResult
from tests.fake_model_providers import FakeOllamaProvider


@pytest.mark.parametrize("mention", ['@"src/my file.py"', '@file:"src/my file.py"'])
def test_desktop_and_explicit_quoted_syntax(mention: str) -> None:
    selection = parse_mentions(f"Explica {mention}, por favor")
    assert [(spec.kind, spec.locator) for spec in selection.specs] == [("file", "src/my file.py")]
    assert strip_mentions(f"Explica {mention} ahora") == "Explica ahora"


@pytest.mark.parametrize("path", ["src/área.py", "src/$&.py", 'src/a"b.py', "src\\file.py"])
def test_json_escaping_matches_composer(path: str) -> None:
    assert parse_mentions(f"@{json.dumps(path)}").specs[0].locator == path


def test_alias_dedup_and_non_mentions() -> None:
    assert len(parse_mentions('@file:a.py @"a.py" @file:"a.py"').specs) == 1
    assert not parse_mentions('a@file.example @filename @different @"unterminated').specs
    assert not parse_mentions('@file:"unterminated').specs


@pytest.fixture
def context(tmp_path: Path):
    (tmp_path / ".git").mkdir()
    ctx = ProjectContextManager(tmp_path, ".nexo_data")
    inventory = SimpleNamespace(snapshot=SimpleNamespace(files=()))

    def build(text: str, **kwargs) -> str:
        return build_turn_mention_context(
            ctx,
            inventory,
            text,
            max_tokens=kwargs.get("max_tokens", 7000),
            max_chars=kwargs.get("max_chars", 4200),
        )

    return build


def test_sensitive_and_escaped_sources_never_load_bytes(tmp_path: Path, context) -> None:
    (tmp_path / ".env").write_text("DO_NOT_READ_SECRET", encoding="utf-8")
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("DO_NOT_READ_OUTSIDE", encoding="utf-8")
    with patch.object(Path, "read_bytes", side_effect=AssertionError("forbidden read")):
        rendered = context(f"@file:.env @file:../outside.txt @{json.dumps(str(outside))}")
    assert "fuente sensible bloqueada" in rendered
    assert "ruta rechazada" in rendered
    assert "DO_NOT_READ" not in rendered


def test_redaction_and_unavailable_sources_are_explicit(tmp_path: Path, context) -> None:
    secret = "sk-" + "aB12" * 12
    (tmp_path / "notes.txt").write_text(f"api_key={secret}\nVISIBLE", encoding="utf-8")
    (tmp_path / "image.png").write_bytes(b"BINARY_CONTENT")
    rendered = context('@"notes.txt" @file:missing.txt @file:image.png @diff @current')
    assert secret not in rendered
    assert "VISIBLE" in rendered
    assert "archivo inexistente" in rendered
    assert "sin extraccion" in rendered
    assert "sin proveedor de diff" in rendered
    assert "sin archivo actual" in rendered
    assert "BINARY_CONTENT" not in rendered


def test_permission_errors_do_not_abort_turn_or_leak_error(context) -> None:
    with patch("nexo.turn_mention_context.ContextMentionResolver.resolve_spec", side_effect=PermissionError("PRIVATE")):
        rendered = context("@file:a.py")
    assert "no se pudo leer" in rendered
    assert "PRIVATE" not in rendered


def test_size_token_and_render_budgets_are_honest(tmp_path: Path, context) -> None:
    (tmp_path / "huge.txt").write_text("x" * 512001, encoding="utf-8")
    with patch.object(Path, "read_bytes", side_effect=AssertionError("oversize read")):
        assert "limite de tamano" in context("@file:huge.txt")
    (tmp_path / "long.txt").write_text("VISIBLE " * 600, encoding="utf-8")
    assert "por presupuesto" in context("@file:long.txt", max_tokens=1)
    assert "VISIBLE" not in context("@file:long.txt", max_tokens=1)
    assert "vista previa recortada" in context("@file:long.txt")
    rendered = context("@file:long.txt", max_chars=150)
    assert len(rendered) <= 150
    assert rendered.endswith("[contexto de menciones truncado]")


def test_mention_count_caps_io_and_no_mentions_do_no_work(context) -> None:
    from nexo.context_mentions import ContextMentionResolver

    original = ContextMentionResolver.resolve_spec
    with patch.object(ContextMentionResolver, "resolve_spec", autospec=True, side_effect=original) as resolve:
        assert context("Pregunta sin menciones") == ""
        assert resolve.call_count == 0
        rendered = context(" ".join(f"@file:f{index}.py" for index in range(MAX_TURN_MENTIONS + 2)))
        assert resolve.call_count == MAX_TURN_MENTIONS
        assert "Se omitieron 2 menciones por limite de cantidad" in rendered


def test_folder_and_symbol_keep_existing_semantics(tmp_path: Path, context) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("x = 42", encoding="utf-8")
    rendered = context('@folder:"src" @symbol:no_such_symbol')
    assert "a.py" in rendered
    assert "sin coincidencia" in rendered


def test_symbol_cannot_bypass_sensitive_source_guard(tmp_path: Path) -> None:
    from tests.test_context_mentions import make_chunk, make_entry

    (tmp_path / ".git").mkdir()
    (tmp_path / "secrets.py").write_text("PRIVATE_SYMBOL_BODY = 42", encoding="utf-8")
    entry = make_entry("secrets.py", [make_chunk("PRIVATE_SYMBOL_BODY", "secrets.py", 1, 1)])
    ctx = ProjectContextManager(tmp_path, ".nexo_data")
    inventory = SimpleNamespace(snapshot=SimpleNamespace(files=(entry,)))
    with patch.object(ctx, "read_text_file", side_effect=AssertionError("sensitive source read")):
        rendered = build_turn_mention_context(
            ctx, inventory, "@symbol:PRIVATE_SYMBOL_BODY", max_tokens=7000, max_chars=4200
        )
    assert "PRIVATE_SYMBOL_BODY = 42" not in rendered
    assert "fuente sensible bloqueada" in rendered


def test_symbol_from_stale_index_cannot_escape_workspace(tmp_path: Path) -> None:
    from tests.test_context_mentions import make_chunk, make_entry

    (tmp_path / ".git").mkdir()
    entry = make_entry("../outside.py", [make_chunk("outside", "../outside.py", 1, 1)])
    ctx = ProjectContextManager(tmp_path, ".nexo_data")
    inventory = SimpleNamespace(snapshot=SimpleNamespace(files=(entry,)))
    with patch.object(ctx, "read_text_file", side_effect=AssertionError("outside source read")):
        rendered = build_turn_mention_context(ctx, inventory, "@symbol:outside", max_tokens=7000, max_chars=4200)
    assert "ruta rechazada" in rendered


def test_real_turn_pipeline_delivers_context_to_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Sin red: un Ollama local con otros modelos descartaria los perfiles del engine antes de llegar al provider.
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    (tmp_path / ".git").mkdir()
    (tmp_path / "my file.txt").write_text("value = MENTION_PROVIDER_SENTINEL", encoding="utf-8")
    engine = ChatbotEngine._create_for_project(Settings(workspace_path=tmp_path), tmp_path)
    requests = []

    class CapturingProvider(FakeOllamaProvider):
        def generate(self, request):
            requests.append(request)
            return super().generate(request)

    providers = {
        profile.alias: CapturingProvider(alias=profile.alias, model=profile.model, response_text="El valor es 42.")
        for profile in engine.model_registry.iter_profiles()
    }
    with (
        patch.dict(engine.model_caller.providers.providers, providers, clear=True),
        patch.object(engine, "_run_agentic_prepass", return_value=None),
    ):
        response = engine.process('Explica @"my file.txt"', mission_mode="EXPLORE")
    assert response
    assert requests
    assert any(
        "Contexto de menciones del turno" in repr(request.messages)
        and "MENTION_PROVIDER_SENTINEL" in repr(request.messages)
        for request in requests
    )


def test_chat_injects_mentions_before_retrieval_and_at_model_boundary(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / "my file.py").write_text("MENTION_ONLY_SENTINEL = 42\n", encoding="utf-8")
    engine = ChatbotEngine._create_for_project(Settings(workspace_path=tmp_path), tmp_path)
    route = RouteDecision(
        mode_override=None,
        model_alias="local_fast",
        requires_retrieval=False,
        deep_analysis=False,
        deterministic_response="respuesta por regla",
        reason="consulta_general",
        reasoning_effort=ReasoningEffort.NONE,
    )
    result = ResponseCycleResult(
        response="respuesta del modelo",
        prompt_tokens=10,
        nodes=("call_model",),
        validation=ValidationResult(status="PASS"),
        pending_patch=None,
        pipeline_run=None,
        last_task_state=None,
        last_model_alias_used="local_fast",
        model_notice="",
    )
    contexts: list[str] = []
    wire_messages: list[list[dict[str, str]]] = []

    def cycle(user_input, agent_query, retrieval, selected_route, mode, **kwargs):
        assert selected_route.deterministic_response is None
        contexts.append(kwargs["active_context"])
        messages, *_ = engine.response_cycle._prepare_messages_for_alias(
            alias="local_fast",
            user_input=user_input,
            agent_query=agent_query,
            effective_mode=mode,
            route=selected_route,
            context_text=kwargs["active_context"],
        )
        wire_messages.append(messages)
        return result

    original_context = engine.active_context
    text = 'Explica @"my file.py"'
    with (
        patch("nexo.core_turns.TaskRouter.route", return_value=route),
        patch.object(engine, "_run_agentic_prepass", return_value=None),
        patch.object(engine.response_cycle, "build_retrieval_context", return_value=None) as retrieval,
        patch.object(engine.response_cycle, "run", side_effect=cycle),
    ):
        assert engine.process(text, mission_mode="EXPLORE") == "respuesta del modelo"
        assert "MENTION_ONLY_SENTINEL" in retrieval.call_args.kwargs["active_context"]
        assert "MENTION_ONLY_SENTINEL" in contexts[0]
        assert "MENTION_ONLY_SENTINEL" in repr(wire_messages[0])
        assert engine.active_context == original_context
        history, _ = engine.memory.snapshot()
        assert [item for item in history if item["role"] == "user"][-1]["content"] == text
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=False,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
            reasoning_effort=ReasoningEffort.NONE,
        )
        with patch("nexo.core_turns.TaskRouter.route", return_value=route):
            engine.process("Otra pregunta general", mission_mode="EXPLORE")
        assert "MENTION_ONLY_SENTINEL" not in contexts[1]
        assert "MENTION_ONLY_SENTINEL" not in repr(wire_messages[1])
