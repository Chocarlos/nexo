"""Ola C2: pruebas del seam del loop de tools del turno.

Verifica la puerta de entrada (provider con/sin tools, modo sin tools, sin
registry) y que cada paso del loop atraviese model_caller.call_model con las
tools del manifiesto.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from nexo.llm_providers.base import ModelProvider, ProviderError, ToolCall, ToolDefinition
from nexo.llm_providers.health import ProviderHealth
from nexo.tool_schemas import ToolDefinition as SchemaToolDefinition  # noqa: F401 - claridad
from nexo.tools import ToolResult, ToolSpec
from nexo.turn_tools_seam import maybe_run_turn_tool_loop, outcome_notice
from tests.test_turn_tool_loop import _base_registry


class _ToolsProvider(ModelProvider):
    name = "ollama"

    def __init__(self) -> None:
        self.alias = "local_default"
        self.model = "llama3"

    def healthcheck(self, *, force: bool = False) -> ProviderHealth:
        return ProviderHealth(
            provider=self.name, alias=self.alias, available=True, endpoint="http://x", model=self.model
        )

    def generate(self, request):  # pragma: no cover - el seam no llama directo
        raise ProviderError("el seam debe pasar por model_caller")

    def supports_tools(self) -> bool:
        return True


class _NoToolsProvider(_ToolsProvider):
    def supports_tools(self) -> bool:
        return False


def _flow(tmp: Path, *, provider: ModelProvider, mode: str = "EXPLORE"):
    registry = _base_registry(tmp)
    registry._specs["eco"] = ToolSpec(
        name="eco",
        description="Eco",
        risk_class="READ_ONLY",
        handler=lambda **kwargs: ToolResult(name="eco", status="ok", output="eco-ok"),
    )
    model_caller = MagicMock()
    model_caller._registry_lock = MagicMock()
    model_caller._registry_lock.__enter__ = lambda self: None
    model_caller._registry_lock.__exit__ = lambda self, *args: False
    model_caller.providers = {"local_default": provider}
    # paso 1: tool_call; pasos siguientes: respuesta textual (sin tool_calls).
    # El step caller del seam va por flow._call_model y lee el resultado del
    # model_caller.last_call_result (loop secuencial: el ultimo ES el paso).
    calls = {"n": 0}

    def _call_model(_messages, _alias, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            model_caller.last_call_result = MagicMock(
                response="voy a usar eco",
                tool_calls=(ToolCall(id="c1", name="eco", arguments="{}"),),
                finish_reason="tool_calls",
                prompt_tokens=10,
                output_tokens=4,
            )
            return "voy a usar eco"
        model_caller.last_call_result = MagicMock(
            response="eco respondio eco-ok", tool_calls=(), finish_reason="stop", prompt_tokens=20, output_tokens=6
        )
        return "eco respondio eco-ok"

    flow = MagicMock(tool_registry=registry, model_caller=model_caller)
    flow._call_model = MagicMock(side_effect=_call_model)
    flow.call_log = calls
    return flow, model_caller, mode


class TurnToolsSeamTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="seam-"))

    def test_sin_registry_devuelve_none(self) -> None:
        flow = MagicMock(tool_registry=None, model_caller=MagicMock())
        self.assertIsNone(
            maybe_run_turn_tool_loop(
                flow, messages=[], alias="local_default", reasoning_effort=None, effective_mode="EXPLORE"
            )
        )

    def test_provider_sin_tools_entra_al_loop(self) -> None:
        flow, model_caller, mode = _flow(self.tmp, provider=_NoToolsProvider(), mode="EXPLORE")
        result = maybe_run_turn_tool_loop(
            flow,
            messages=[{"role": "user", "content": "hola"}],
            alias="local_default",
            reasoning_effort=None,
            effective_mode=mode,
        )
        self.assertEqual(result.stopped_reason, "completed")
        self.assertEqual(result.steps[0].tool_name, "eco")

    def test_loop_por_model_caller_con_tools(self) -> None:
        flow, model_caller, mode = _flow(self.tmp, provider=_ToolsProvider(), mode="EXPLORE")
        outcome = maybe_run_turn_tool_loop(
            flow,
            messages=[{"role": "user", "content": "usa eco"}],
            alias="local_default",
            reasoning_effort=None,
            effective_mode=mode,
        )
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.stopped_reason, "completed")
        self.assertEqual(outcome.content, "eco respondio eco-ok")
        self.assertEqual(outcome.steps[0].tool_name, "eco")
        # Paso 1 (tool_call) + paso 2 (respuesta directa sin tools) + paso 3 (streaming final sin tools).
        self.assertEqual(flow._call_model.call_count, 3)
        self.assertEqual(flow._call_model.call_args_list[-1].kwargs.get("tools"), ())

    def test_cada_paso_lleva_tools_del_manifiesto(self) -> None:
        flow, model_caller, mode = _flow(self.tmp, provider=_ToolsProvider(), mode="EXPLORE")
        maybe_run_turn_tool_loop(
            flow,
            messages=[{"role": "user", "content": "usa eco"}],
            alias="local_default",
            reasoning_effort=None,
            effective_mode=mode,
        )
        first_call = flow._call_model.call_args_list[0]
        tools = first_call.kwargs.get("tools") or ()
        self.assertTrue(all(isinstance(tool, ToolDefinition) for tool in tools))
        self.assertIn("eco", [tool.name for tool in tools])
        # read-only del registry real tambien expuesta
        self.assertIn("read_file", [tool.name for tool in tools])

    def test_outcome_notice(self) -> None:
        from nexo.turn_tool_loop import ToolLoopOutcome

        self.assertIn("aprobacion", outcome_notice(ToolLoopOutcome(content="", stopped_reason="approval_required")))
        self.assertIn("iteraciones", outcome_notice(ToolLoopOutcome(content="", stopped_reason="max_iterations")))
        self.assertEqual("", outcome_notice(ToolLoopOutcome(content="ok", stopped_reason="completed")))


class TurnToolsSeamModeAliasTests(unittest.TestCase):
    """El modo conversacional en espanol se traduce al vocabulario de
    exposicion BUILD/DEBUG: el ciclo editar->probar vive en programacion y
    depuracion; explicacion/revision quedan solo-lectura."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="seam-mode-"))

    def _announced_tools(self, mode: str) -> tuple[ToolDefinition, ...]:
        flow, _model_caller, _ = _flow(self.tmp, provider=_ToolsProvider(), mode=mode)
        outcome = maybe_run_turn_tool_loop(
            flow,
            messages=[{"role": "user", "content": "trabaja"}],
            alias="local_default",
            reasoning_effort=None,
            effective_mode=mode,
        )
        self.assertIsNotNone(outcome)
        first_call = flow._call_model.call_args_list[0]
        tools = first_call.kwargs.get("tools") or ()
        self.assertTrue(tools)
        return tuple(tools)

    def test_programacion_expone_ciclo_editar_probar(self) -> None:
        tools = self._announced_tools("programacion")
        names = [tool.name for tool in tools]
        for tool in ("run_tests", "propose_patch", "apply_file_diff", "write_file", "read_file"):
            self.assertIn(tool, names)
        read_definition = next(tool for tool in tools if tool.name == "read_file")
        self.assertIn("start_line", read_definition.parameters["properties"])
        self.assertIn("end_line", read_definition.parameters["properties"])

    def test_depuracion_expone_ciclo_editar_probar(self) -> None:
        names = [tool.name for tool in self._announced_tools("depuracion")]
        for tool in ("run_tests", "propose_patch", "apply_file_diff"):
            self.assertIn(tool, names)

    def test_explicacion_y_revision_quedan_solo_lectura(self) -> None:
        for mode in ("explicacion", "revision"):
            with self.subTest(mode=mode):
                names = [tool.name for tool in self._announced_tools(mode)]
                self.assertIn("read_file", names)
                for tool in ("run_tests", "propose_patch", "apply_file_diff", "write_file"):
                    self.assertNotIn(tool, names)


class SeamTelemetryTests(unittest.TestCase):
    """#0223: el loop emite ProgressUpdate(tool_loop) y streamea su final."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="seam-tel-"))

    def test_adapter_emite_progress_por_paso(self) -> None:
        from nexo.contracts import ProgressUpdate

        flow, _model_caller, _mode = _flow(self.tmp, provider=_ToolsProvider(), mode="EXPLORE")
        updates: list[ProgressUpdate] = []
        outcome = maybe_run_turn_tool_loop(
            flow,
            messages=[{"role": "user", "content": "usa eco"}],
            alias="local_default",
            reasoning_effort=None,
            effective_mode="EXPLORE",
            progress_callback=updates.append,
        )
        self.assertIsNotNone(outcome)
        self.assertTrue(updates)
        self.assertTrue(all(update.stage == "tool_loop" for update in updates))
        first = updates[0]
        self.assertEqual(first.iteration, 1)
        self.assertIn("eco", first.message)
        self.assertIn("(1/", first.message)

    def test_streaming_solo_en_llamada_final_forzada(self) -> None:
        from nexo.contracts import ReasoningEffort

        flow, model_caller, _mode = _flow(self.tmp, provider=_ToolsProvider(), mode="EXPLORE")

        def _always_tool(_messages, _alias, **_kwargs):
            model_caller.last_call_result = MagicMock(
                response="eco",
                tool_calls=(ToolCall(id="c", name="eco", arguments="{}"),),
                finish_reason="tool_calls",
                prompt_tokens=1,
                output_tokens=1,
            )
            return "eco"

        flow._call_model = MagicMock(side_effect=_always_tool)
        sink: list[str] = []
        stream_sink = sink.append
        outcome = maybe_run_turn_tool_loop(
            flow,
            messages=[{"role": "user", "content": "trabaja"}],
            alias="local_default",
            reasoning_effort=ReasoningEffort.NONE,
            effective_mode="EXPLORE",
            stream_callback=stream_sink,
        )
        self.assertIsNotNone(outcome)
        kwargs_list = [call.kwargs for call in flow._call_model.call_args_list]
        # NONE -> 4 iteraciones + final forzado: los pasos SIN streaming.
        self.assertEqual(len(kwargs_list), 5)
        self.assertTrue(all(kwargs.get("stream_callback") is None for kwargs in kwargs_list[:-1]))
        self.assertIs(kwargs_list[-1].get("stream_callback"), stream_sink)
        self.assertEqual(kwargs_list[-1].get("tools"), ())


if __name__ == "__main__":
    unittest.main()
