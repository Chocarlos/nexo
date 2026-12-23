"""Una aprobacion cloud no reanuda un loop nativo si el mundo cambio durante la pausa.

``native_cloud_scope`` y ``continue_native_result`` son la unica puerta entre el grant cloud y los efectos: aqui se
prueba que fallan cerrados ante Skill revocada, politica debilitada, manifiesto cambiado, snapshot manipulado,
propietario ausente y respuestas con herramientas fuera de fase.
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.jobs import AgentJob
from nexo.llm_providers.base import ToolCall, ToolDefinition
from nexo.native_tool_state import NativeToolCheckpoint, NativeToolLoopError, capture_skill_snapshots
from nexo.runtime import native_tool_continuation
from nexo.runtime.native_tool_continuation import continue_native_result, native_cloud_scope
from nexo.skills.execution import enforcement_mode, initialize_skill_artifacts
from nexo.tool_schemas import registry_tool_definitions


@pytest.fixture(scope="module")
def engine(tmp_path_factory: pytest.TempPathFactory) -> ChatbotEngine:
    root = tmp_path_factory.mktemp("native-guards")
    (root / ".git").mkdir()
    return ChatbotEngine._create_for_project(Settings(workspace_path=root), root)


def _runtime(engine: ChatbotEngine, error: str = "") -> SimpleNamespace:
    owner = None if error else engine
    return SimpleNamespace(executor=SimpleNamespace(_effective_action_executor=lambda job: (owner, error)))


def _job(engine: ChatbotEngine) -> AgentJob:
    artifacts: dict[str, object] = {}
    initialize_skill_artifacts(engine.project_context.profile.root_path, "inspect", artifacts, engine.tool_registry)
    return AgentJob.create(kind="task", objective="guards", input_query="x", artifacts=artifacts)


def _snapshot(engine: ChatbotEngine, **overrides: object) -> SimpleNamespace:
    tools = registry_tool_definitions(engine.tool_registry, limit=1024)
    fields: dict[str, object] = {
        "max_iterations": 4,
        "iteration": 2,
        "phase": "tools",
        "tools": tools,
        "observation_budget": 24_000,
        # El modo vivo del proceso: el test de politica debilitada lo baja despues de crear el checkpoint.
        "skill_enforcement": enforcement_mode(),
    }
    fields.update(overrides)
    return SimpleNamespace(native_loop=NativeToolCheckpoint(**fields))  # type: ignore[arg-type]


def test_a_unchanged_world_resumes_with_the_owner_registry(engine: ChatbotEngine) -> None:
    with native_cloud_scope(_runtime(engine), _job(engine), _snapshot(engine)) as registry:
        assert registry is engine.tool_registry


def test_no_checkpoint_means_no_native_scope(engine: ChatbotEngine) -> None:
    with native_cloud_scope(_runtime(engine), _job(engine), SimpleNamespace(native_loop=None)) as registry:
        assert registry is None


def test_a_weakened_skill_policy_blocks_the_resume(engine: ChatbotEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_tool_continuation, "enforcement_mode", lambda: "off")
    with pytest.raises(NativeToolLoopError, match="politica de Skills"):
        with native_cloud_scope(_runtime(engine), _job(engine), _snapshot(engine)):
            pytest.fail("the scope must not open")


def test_a_skill_that_changed_during_the_pause_blocks_the_resume(engine: ChatbotEngine) -> None:
    job = _job(engine)
    digests = dict(job.artifacts["skill_digests"])  # type: ignore[arg-type]
    assert digests, "the fixture needs at least one Skill"
    tampered = dict.fromkeys(digests, "0" * 64)
    job = replace(job, artifacts={**job.artifacts, "skill_digests": tampered})
    with pytest.raises(NativeToolLoopError, match="Skill fue revocada o cambio"):
        with native_cloud_scope(_runtime(engine), job, _snapshot(engine)):
            pytest.fail("the scope must not open")


def test_a_changed_tool_manifest_blocks_the_resume(engine: ChatbotEngine) -> None:
    live = registry_tool_definitions(engine.tool_registry, limit=1024)
    drifted = (ToolDefinition(live[0].name, live[0].description + " (alterada)", live[0].parameters), *live[1:])
    with pytest.raises(NativeToolLoopError, match="manifiesto de herramientas"):
        with native_cloud_scope(_runtime(engine), _job(engine), _snapshot(engine, tools=drifted)):
            pytest.fail("the scope must not open")


def test_a_tampered_skill_snapshot_is_rejected(engine: ChatbotEngine) -> None:
    with native_tool_continuation_skill_scope(engine):
        snapshots = capture_skill_snapshots()
    assert snapshots
    forged = snapshots[0].replace('"skill_ids"', '"skill_ids_x"')
    with pytest.raises(NativeToolLoopError, match="snapshot privado de Skills"):
        with native_cloud_scope(_runtime(engine), _job(engine), _snapshot(engine, skill_snapshots=(forged,))):
            pytest.fail("the scope must not open")


def test_a_missing_owner_workspace_blocks_the_resume(engine: ChatbotEngine) -> None:
    with pytest.raises(NativeToolLoopError, match="workspace propietario"):
        with native_cloud_scope(_runtime(engine, error="worktree retirado"), _job(engine), _snapshot(engine)):
            pytest.fail("the scope must not open")


def _result(response: str = "", calls: tuple[ToolCall, ...] = ()) -> SimpleNamespace:
    return SimpleNamespace(response=response, tool_calls=calls, finish_reason="", prompt_tokens=0, output_tokens=0)


def test_tool_calls_without_a_checkpoint_are_refused(engine: ChatbotEngine) -> None:
    call = ToolCall("c1", "read_file", "{}")
    with pytest.raises(NativeToolLoopError, match="sin un checkpoint nativo"):
        continue_native_result(
            SimpleNamespace(), _job(engine), SimpleNamespace(native_loop=None), _result(calls=(call,)), None
        )


def test_plain_text_without_a_checkpoint_passes_through(engine: ChatbotEngine) -> None:
    result = _result("hola")
    assert (
        continue_native_result(SimpleNamespace(), _job(engine), SimpleNamespace(native_loop=None), result, None)
        is result
    )


def test_tool_calls_in_the_final_phase_are_refused(engine: ChatbotEngine) -> None:
    snapshot = _snapshot(engine, phase="final", iteration=4, max_iterations=4)
    call = ToolCall("c1", "read_file", "{}")
    with pytest.raises(NativeToolLoopError, match="fase final"):
        continue_native_result(SimpleNamespace(), _job(engine), snapshot, _result(calls=(call,)), engine.tool_registry)


def test_a_checkpoint_without_its_registry_is_refused(engine: ChatbotEngine) -> None:
    with pytest.raises(NativeToolLoopError, match="registry propietario"):
        continue_native_result(SimpleNamespace(), _job(engine), _snapshot(engine), _result("x"), None)


def native_tool_continuation_skill_scope(engine: ChatbotEngine):
    """Abre el scope de Skills de un job real para que capture_skill_snapshots tenga algo que capturar."""
    from nexo.skills.execution import scope_for_job
    from nexo.skills.execution_context import skill_scopes

    job = _job(engine)
    scope = scope_for_job(job, engine.tool_registry, engine.project_context.profile.root_path)
    return skill_scopes((scope,))
