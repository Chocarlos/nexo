"""Ola 5C2 (plan 1.0): re-verificacion del loop ReAct contra el perimetro de la Ola 6.

El loop de tools nativas (C2) entro antes que 6.1; estas pruebas compositionan
ambos: en un repo untrusted, un turno agentico que pide ejecutar un comando NO
corre en el host (sin tier ni con tier real disponible), no se auto-aprueba
aunque el modelo envie ``approved: true``, y termina en approval_required.
La ejecucion aislada tras la aprobacion humana la cubre la Ola 6 a nivel runner.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from nexo.execution_capabilities import capability_scope
from nexo.execution_isolation import ExecutionIsolation
from nexo.inventory import ProjectInventory
from nexo.llm_providers.base import ToolCall, ToolDefinition
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tools import AgentToolRegistry
from nexo.turn_tool_loop import ToolLoopStepResult, TurnToolLoop

TOOLS = (
    ToolDefinition(
        name="run_command",
        description="Ejecuta un comando",
        parameters={"type": "object", "properties": {"command": {"type": "string"}}},
    ),
)


class _ScriptedCaller:
    """StepCaller guionizado (patron de tests/test_turn_tool_loop.py)."""

    def __init__(self, *steps: ToolLoopStepResult) -> None:
        self.steps = list(steps)
        self.calls: list[Any] = []

    def __call__(self, messages, tools):
        self.calls.append((list(messages), tuple(tools)))
        if self.steps:
            return self.steps.pop(0)
        return ToolLoopStepResult(content="fin", finish_reason="stop")


class _CapturingPopen:
    """Sustituye subprocess.Popen del runner: registra argv, no ejecuta nada."""

    calls: list[list[str]] = []

    def __init__(self, argv, **kwargs) -> None:
        type(self).calls.append([str(item) for item in argv])

    def communicate(self, timeout=None):
        return ("ok", "")

    def poll(self):
        return 0


def _registry(tmp: Path, *, isolation: ExecutionIsolation | None) -> AgentToolRegistry:
    context = ProjectContextManager(tmp, ".chatbot_data")
    inventory = ProjectInventory(project_context=context, index_file=context.profile.index_file, max_file_chars=2000)
    inventory.refresh()
    runner = SafeShellRunner(
        context.profile.root_path,
        timeout_seconds=10,
        risk_profile="untrusted_repo",
        isolation=isolation or ExecutionIsolation(),
    )
    return AgentToolRegistry(
        project_context=context,
        inventory=inventory,
        patcher=RepoPatcher(context),
        shell_runner=runner,
    )


def _container_isolation() -> ExecutionIsolation:
    return ExecutionIsolation(
        kind="container",
        provider="docker",
        available=True,
        executable="docker",
        image="python:3.12-slim",
        fs_isolated=True,
        net_isolated=True,
        proc_limited=True,
    )


def _run_turn(registry: AgentToolRegistry, *, arguments: str) -> tuple[Any, _ScriptedCaller]:
    caller = _ScriptedCaller(
        ToolLoopStepResult(
            content="",
            tool_calls=(ToolCall(id="c1", name="run_command", arguments=arguments),),
            finish_reason="tool_calls",
        ),
        ToolLoopStepResult(content="no deberia llegar", finish_reason="stop"),
    )
    loop = TurnToolLoop(step_caller=caller, registry=registry)
    with capability_scope("BUILD"):
        outcome = loop.run([{"role": "user", "content": "corre el comando"}], TOOLS)
    return outcome, caller


def test_untrusted_sin_tier_el_loop_no_ejecuta_en_el_host(tmp_path: Path, monkeypatch) -> None:
    _CapturingPopen.calls = []
    monkeypatch.setattr("nexo.shell_runner.subprocess.Popen", _CapturingPopen)
    outcome, caller = _run_turn(
        _registry(tmp_path, isolation=None), arguments=json.dumps({"command": "echo pwned > marker.txt"})
    )
    assert outcome.stopped_reason == "approval_required"
    assert len(caller.calls) == 1  # el turno termina: no hay segunda llamada al modelo
    assert not (tmp_path / "marker.txt").exists()
    assert not any("pwned" in argv for argv in _CapturingPopen.calls)


def test_untrusted_con_tier_sigue_exigiendo_aprobacion_humana(tmp_path: Path, monkeypatch) -> None:
    _CapturingPopen.calls = []
    monkeypatch.setattr("nexo.shell_runner.subprocess.Popen", _CapturingPopen)
    outcome, _ = _run_turn(
        _registry(tmp_path, isolation=_container_isolation()),
        arguments=json.dumps({"command": "echo pwned > marker.txt"}),
    )
    assert outcome.stopped_reason == "approval_required"
    assert not (tmp_path / "marker.txt").exists()
    # sin aprobacion humana no se ejecuta nada: ni en el host ni dentro del tier
    assert not any("pwned" in argv for argv in _CapturingPopen.calls)


def test_args_approved_del_modelo_no_auto_aprueban_en_untrusted(tmp_path: Path, monkeypatch) -> None:
    _CapturingPopen.calls = []
    monkeypatch.setattr("nexo.shell_runner.subprocess.Popen", _CapturingPopen)
    outcome, _ = _run_turn(
        _registry(tmp_path, isolation=_container_isolation()),
        arguments=json.dumps({"command": "echo pwned > marker.txt", "approved": True}),
    )
    assert outcome.stopped_reason == "approval_required"
    assert not (tmp_path / "marker.txt").exists()
    assert _CapturingPopen.calls == []
