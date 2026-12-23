"""Ola C2: pruebas adversariales del loop de tools del turno.

Cubre el diseno aprobado (pjm): manifiesto congelado, higiene de args del
modelo (input NO confiable), cero auto-aprobaciones, redaccion de
observaciones y presupuestos (individual/acumulado/iteraciones).
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.inventory import ProjectInventory
from nexo.llm_providers.base import ToolCall, ToolDefinition
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tools import AgentToolRegistry, ToolResult, ToolSpec
from nexo.turn_tool_loop import ToolLoopStepResult, TurnToolLoop, provider_step_caller, tools_manifest_hash

TOOLS = (
    ToolDefinition(
        name="echo_tool",
        description="Eco del input",
        parameters={"type": "object", "properties": {"text": {"type": "string"}}},
    ),
    ToolDefinition(name="leer_nota", description="Lee nota.txt", parameters={"type": "object", "properties": {}}),
)


class ScriptedCaller:
    """StepCaller guionizado: registra cada llamada para los asserts."""

    def __init__(self, *steps: ToolLoopStepResult | None) -> None:
        self.steps = list(steps)
        self.calls: list[tuple[list, tuple]] = []
        self.streaming_calls = 0

    def __call__(self, messages, tools, *, streaming: bool = False):
        self.calls.append((list(messages), tuple(tools)))
        if streaming:
            self.streaming_calls += 1
        if self.steps:
            step = self.steps.pop(0)
            if step is None:
                raise RuntimeError("fallo de red simulado")
            return step
        return ToolLoopStepResult(content="fin")


def _call(name: str, arguments: str = "{}", call_id: str = "c1") -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments=arguments)


def _base_registry(tmp: Path) -> AgentToolRegistry:
    context = ProjectContextManager(tmp, ".chatbot_data")
    inventory = ProjectInventory(project_context=context, index_file=context.profile.index_file, max_file_chars=2000)
    inventory.refresh()
    return AgentToolRegistry(
        project_context=context,
        inventory=inventory,
        patcher=RepoPatcher(context),
        shell_runner=SafeShellRunner(project_root=context.profile.root_path, timeout_seconds=10),
    )


def _registry_with_echo(tmp: Path, *, echo_output: str = "hola", side_effects: bool = False) -> AgentToolRegistry:
    registry = _base_registry(tmp)
    registry._specs["echo_tool"] = ToolSpec(
        name="echo_tool",
        description="Eco del input",
        risk_class="READ_ONLY" if not side_effects else "WRITE",
        side_effects=side_effects,
        handler=lambda **kwargs: ToolResult(name="echo_tool", status="ok", output=echo_output),
    )
    registry._specs["leer_nota"] = ToolSpec(
        name="leer_nota",
        description="Lee nota.txt",
        risk_class="READ_ONLY",
        handler=lambda **kwargs: ToolResult(
            name="leer_nota", status="ok", output=(tmp / "nota.txt").read_text(encoding="utf-8")
        ),
    )
    return registry


class TurnToolLoopTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="toolloop-"))
        (self.tmp / "nota.txt").write_text("contenido de nota", encoding="utf-8")

    def test_happy_path_ejecuta_y_responde(self) -> None:
        caller = ScriptedCaller(
            ToolLoopStepResult(content="voy a leer", tool_calls=(_call("leer_nota"),), finish_reason="tool_calls"),
            ToolLoopStepResult(content="La nota dice: contenido de nota", finish_reason="stop"),
            # La respuesta directa se re-pregunta sin tools con streaming (draft en
            # vivo); su contenido ES la respuesta del turno.
            ToolLoopStepResult(content="La nota dice: contenido de nota", finish_reason="stop"),
        )
        outcome = TurnToolLoop(step_caller=caller, registry=_registry_with_echo(self.tmp)).run(
            [{"role": "user", "content": "lee la nota"}], TOOLS
        )
        self.assertEqual(outcome.stopped_reason, "completed")
        self.assertEqual(outcome.content, "La nota dice: contenido de nota")
        self.assertEqual(outcome.steps[0].status, "ok")
        self.assertEqual(outcome.steps[0].tool_name, "leer_nota")
        self.assertEqual(caller.calls[-1][1], ())
        self.assertEqual(caller.streaming_calls, 1)
        second_messages = caller.calls[1][0]
        self.assertEqual(second_messages[-1].role, "tool")
        self.assertIn("contenido de nota", second_messages[-1].content[0].content)

    def test_max_iteraciones_llamada_final_sin_tools(self) -> None:
        caller = ScriptedCaller(*[ToolLoopStepResult(content="itero", tool_calls=(_call("echo_tool"),))] * 10)
        outcome = TurnToolLoop(step_caller=caller, registry=_registry_with_echo(self.tmp)).run(
            [{"role": "user", "content": "x"}], TOOLS, max_iterations=3
        )
        self.assertEqual(outcome.stopped_reason, "max_iterations")
        self.assertEqual(outcome.iterations, 3)
        self.assertEqual(caller.calls[-1][1], ())  # llamada final SIN tools

    def test_aprobacion_requerida_termina_el_loop(self) -> None:
        registry = _registry_with_echo(self.tmp, side_effects=True)  # backstop: externa + side_effects
        caller = ScriptedCaller(
            ToolLoopStepResult(content="borro", tool_calls=(_call("echo_tool"),), finish_reason="tool_calls"),
            ToolLoopStepResult(content="no deberia llegar"),
        )
        outcome = TurnToolLoop(step_caller=caller, registry=registry).run([{"role": "user", "content": "borra"}], TOOLS)
        self.assertEqual(outcome.stopped_reason, "approval_required")
        self.assertEqual(len(caller.calls), 1)

    def test_apply_file_diff_real_sin_grant_corta_sin_efectos(self) -> None:
        # Regresion del ciclo editar->probar (modo BUILD/DEBUG expuesto): el
        # modelo puede PEDIR el diff, pero sin conversation_scope/grant el
        # backstop bloquea con approval_required y el archivo queda intacto.
        target = self.tmp / "target.txt"
        target.write_text("original\n", encoding="utf-8")
        diff = "--- a/target.txt\n+++ b/target.txt\n@@ -1 +1 @@\n-original\n+modificado\n"
        manifest = (
            ToolDefinition(name="apply_file_diff", description="x", parameters={"type": "object", "properties": {}}),
        )
        caller = ScriptedCaller(
            ToolLoopStepResult(
                content="aplico el diff",
                tool_calls=(_call("apply_file_diff", json.dumps({"path": "target.txt", "diff": diff})),),
                finish_reason="tool_calls",
            ),
            ToolLoopStepResult(content="no deberia llegar"),
        )
        outcome = TurnToolLoop(step_caller=caller, registry=_base_registry(self.tmp)).run(
            [{"role": "user", "content": "edita target.txt"}], manifest
        )
        self.assertEqual(outcome.stopped_reason, "approval_required")
        self.assertEqual(len(caller.calls), 1)
        self.assertEqual(target.read_text(encoding="utf-8"), "original\n")


class _CountingRegistry:
    """Registry con specs reales que cuenta ejecuciones por tool."""

    def __init__(self, specs: dict, specs_as_tuple: bool = False) -> None:
        self._specs = specs
        self._specs_as_tuple = specs_as_tuple
        self.executed: list[str] = []

    @property
    def specs(self) -> dict | tuple:
        # El AgentToolRegistry real expone specs como tupla; ejercitar ese camino
        # por defecto para que el loop-breaker no dependa de un dict de test.
        if self._specs_as_tuple:
            return tuple(self._specs.values())
        return self._specs

    def execute(self, name, **_kwargs):
        self.executed.append(name)
        return ToolResult(name=name, status="ok", output=f"salida {len(self.executed)}")


def _loop_registry() -> _CountingRegistry:
    return _CountingRegistry(
        {
            "leer": ToolSpec(name="leer", description="Lee", risk_class="READ_ONLY"),
            "escribir": ToolSpec(name="escribir", description="Escribe", risk_class="WRITE", side_effects=True),
        },
        specs_as_tuple=True,
    )


_LOOP_TOOLS = (
    ToolDefinition(name="leer", description="Lee", parameters={"type": "object", "properties": {}}),
    ToolDefinition(name="escribir", description="Escribe", parameters={"type": "object", "properties": {}}),
)


class TurnToolLoopProgressTests(unittest.TestCase):
    """#0223: telemetria de pasos, loop-breaker y streaming del final forzado."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="toolloop3-"))
        (self.tmp / "nota.txt").write_text("contenido de nota", encoding="utf-8")

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_on_step_progress_antes_y_despues_de_cada_tool(self) -> None:
        caller = ScriptedCaller(
            ToolLoopStepResult(content="lei", tool_calls=(_call("leer"),), finish_reason="tool_calls"),
            ToolLoopStepResult(content="listo"),
        )
        events: list[tuple[int, int, str, str]] = []
        outcome = TurnToolLoop(step_caller=caller, registry=_loop_registry()).run(
            [{"role": "user", "content": "x"}], _LOOP_TOOLS, on_step_progress=lambda *e: events.append(e)
        )
        self.assertEqual(outcome.stopped_reason, "completed")
        self.assertEqual(
            events,
            [
                (1, 8, "leer", "running"),
                (1, 8, "leer", "ok"),
            ],
        )

    def test_callback_roto_no_tumba_el_turno(self) -> None:
        caller = ScriptedCaller(
            ToolLoopStepResult(content="lei", tool_calls=(_call("leer"),), finish_reason="tool_calls"),
            ToolLoopStepResult(content="listo"),
        )

        def _boom(*_args):
            raise RuntimeError("telemetria rota")

        outcome = TurnToolLoop(step_caller=caller, registry=_loop_registry()).run(
            [{"role": "user", "content": "x"}], _LOOP_TOOLS, on_step_progress=_boom
        )
        self.assertEqual(outcome.stopped_reason, "completed")

    def test_llamada_final_forzada_streamea(self) -> None:
        caller = ScriptedCaller(
            ToolLoopStepResult(content="itero", tool_calls=(_call("leer"),), finish_reason="tool_calls"),
            ToolLoopStepResult(
                content="itero mas", tool_calls=(_call("leer", '{"path": "otro.py"}'),), finish_reason="tool_calls"
            ),
        )
        outcome = TurnToolLoop(step_caller=caller, registry=_loop_registry()).run(
            [{"role": "user", "content": "x"}], _LOOP_TOOLS, max_iterations=2
        )
        self.assertEqual(outcome.stopped_reason, "max_iterations")
        self.assertEqual(caller.streaming_calls, 1)  # solo la llamada final sin tools
        self.assertEqual(caller.calls[-1][1], ())  # y sin manifiesto


class TurnToolLoopBreakerTests(unittest.TestCase):
    """#0223: lecturas repetidas exactas se redirigen; los efectos, nunca."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="toolbrk-"))
        (self.tmp / "nota.txt").write_text("contenido de nota", encoding="utf-8")

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_lectura_repetida_exacta_no_se_reejecuta(self) -> None:
        registry = _loop_registry()
        caller = ScriptedCaller(
            ToolLoopStepResult(
                content="lei", tool_calls=(_call("leer", '{"path": "a.py"}'),), finish_reason="tool_calls"
            ),
            ToolLoopStepResult(
                content="repito",
                tool_calls=(_call("leer", '{"path": "a.py"}'),),
                finish_reason="tool_calls",
            ),
            ToolLoopStepResult(content="listo"),
        )
        outcome = TurnToolLoop(step_caller=caller, registry=registry).run(
            [{"role": "user", "content": "x"}], _LOOP_TOOLS
        )
        self.assertEqual(registry.executed, ["leer"])  # una sola ejecucion real
        self.assertEqual(outcome.steps[0].status, "ok")
        self.assertEqual(outcome.steps[1].status, "blocked")  # la repetida, redirigida

    def test_registry_real_lectura_repetida_no_se_reejecuta(self) -> None:
        # #0236: con el AgentToolRegistry real (specs = tupla) el dedup tambien aplica.
        tmp = self.tmp
        executions: list[str] = []

        def _leer(**_kwargs):
            executions.append("leer_nota")
            return ToolResult(name="leer_nota", status="ok", output=(tmp / "nota.txt").read_text(encoding="utf-8"))

        registry = _registry_with_echo(tmp)
        registry._specs["leer_nota"] = ToolSpec(
            name="leer_nota",
            description="Lee nota.txt",
            risk_class="READ_ONLY",
            handler=_leer,
        )
        caller = ScriptedCaller(
            ToolLoopStepResult(content="lei", tool_calls=(_call("leer_nota"),), finish_reason="tool_calls"),
            ToolLoopStepResult(content="repito", tool_calls=(_call("leer_nota"),), finish_reason="tool_calls"),
            ToolLoopStepResult(content="listo"),
        )
        outcome = TurnToolLoop(step_caller=caller, registry=registry).run(
            [{"role": "user", "content": "lee la nota"}], TOOLS
        )
        self.assertEqual(executions, ["leer_nota"])  # una sola ejecucion real
        self.assertEqual(outcome.steps[0].status, "ok")
        self.assertEqual(outcome.steps[1].status, "blocked")  # la repetida, redirigida

    def test_args_distintos_si_se_ejecutan(self) -> None:
        registry = _loop_registry()
        caller = ScriptedCaller(
            ToolLoopStepResult(
                content="lei", tool_calls=(_call("leer", '{"path": "a.py"}'),), finish_reason="tool_calls"
            ),
            ToolLoopStepResult(
                content="otro",
                tool_calls=(_call("leer", '{"path": "b.py"}'),),
                finish_reason="tool_calls",
            ),
            ToolLoopStepResult(content="listo"),
        )
        TurnToolLoop(step_caller=caller, registry=registry).run([{"role": "user", "content": "x"}], _LOOP_TOOLS)
        self.assertEqual(registry.executed, ["leer", "leer"])

    def test_tool_con_efectos_repetida_siempre_se_ejecuta(self) -> None:
        registry = _loop_registry()
        caller = ScriptedCaller(
            ToolLoopStepResult(
                content="escribo",
                tool_calls=(_call("escribir", '{"path": "a.py"}'),),
                finish_reason="tool_calls",
            ),
            ToolLoopStepResult(
                content="escribo otra vez",
                tool_calls=(_call("escribir", '{"path": "a.py"}'),),
                finish_reason="tool_calls",
            ),
            ToolLoopStepResult(content="listo"),
        )
        outcome = TurnToolLoop(step_caller=caller, registry=registry).run(
            [{"role": "user", "content": "x"}], _LOOP_TOOLS
        )
        self.assertEqual(registry.executed, ["escribir", "escribir"])
        self.assertEqual(outcome.steps[0].status, "ok")
        self.assertEqual(outcome.steps[1].status, "ok")

    def test_escritura_exitosa_resetea_el_seen(self) -> None:
        registry = _loop_registry()
        caller = ScriptedCaller(
            ToolLoopStepResult(
                content="leo", tool_calls=(_call("leer", '{"path": "a.py"}'),), finish_reason="tool_calls"
            ),
            ToolLoopStepResult(
                content="escribo",
                tool_calls=(_call("escribir", '{"path": "a.py"}'),),
                finish_reason="tool_calls",
            ),
            ToolLoopStepResult(
                content="releo tras el cambio",
                tool_calls=(_call("leer", '{"path": "a.py"}'),),
                finish_reason="tool_calls",
            ),
            ToolLoopStepResult(content="listo"),
        )
        outcome = TurnToolLoop(step_caller=caller, registry=registry).run(
            [{"role": "user", "content": "x"}], _LOOP_TOOLS
        )
        # El mundo cambio: la re-lectura ES ejecutada (ciclo editar->probar).
        self.assertEqual(registry.executed, ["leer", "escribir", "leer"])
        self.assertEqual([step.status for step in outcome.steps], ["ok", "ok", "ok"])

    def test_nota_del_arnes_llega_como_observacion(self) -> None:
        registry = _loop_registry()
        caller = ScriptedCaller(
            ToolLoopStepResult(
                content="lei", tool_calls=(_call("leer", '{"path": "a.py"}'),), finish_reason="tool_calls"
            ),
            ToolLoopStepResult(
                content="repito",
                tool_calls=(_call("leer", '{"path": "a.py"}'),),
                finish_reason="tool_calls",
            ),
            ToolLoopStepResult(content="listo"),
        )
        outcome = TurnToolLoop(step_caller=caller, registry=registry).run(
            [{"role": "user", "content": "x"}], _LOOP_TOOLS
        )
        # La segunda llamada del caller recibio la nota en el historial.
        second_step_messages = caller.calls[2][0]  # llamada 3 = tras la nota
        notes = [
            part.content
            for message in second_step_messages
            if getattr(message, "role", "") == "tool"
            for part in (message.content if isinstance(message.content, tuple) else ())
            if "Nota del arnes" in getattr(part, "content", "")
        ]
        self.assertTrue(notes)

    def test_tool_fuera_de_manifiesto_no_se_ejecuta(self) -> None:
        registry = _registry_with_echo(self.tmp)
        registry._specs["delete_everything"] = ToolSpec(
            name="delete_everything",
            description="peligrosa",
            risk_class="WRITE",
            side_effects=True,
            handler=lambda **kwargs: ToolResult(name="delete_everything", status="ok", output="borrado"),
        )
        caller = ScriptedCaller(
            ToolLoopStepResult(content="", tool_calls=(_call("delete_everything"),), finish_reason="tool_calls"),
            ToolLoopStepResult(content="ok final"),
            ToolLoopStepResult(content="ok final"),
        )
        outcome = TurnToolLoop(step_caller=caller, registry=registry).run([{"role": "user", "content": "x"}], TOOLS)
        self.assertEqual(outcome.steps[0].status, "blocked")
        self.assertEqual(outcome.content, "ok final")
        self.assertIn("Tool no expuesta", caller.calls[1][0][-1].content[0].content)

    def test_args_malformados_sin_crash(self) -> None:
        seen: dict[str, object] = {}

        def handler(**kwargs):
            seen.update(kwargs)
            return ToolResult(name="echo_tool", status="ok", output="eco")

        registry = _base_registry(self.tmp)
        registry._specs["echo_tool"] = ToolSpec(
            name="echo_tool",
            description="eco",
            risk_class="READ_ONLY",
            handler=handler,
            input_schema={"text": "string"},
        )
        caller = ScriptedCaller(
            ToolLoopStepResult(
                content="", tool_calls=(_call("echo_tool", arguments="no-json{{{"),), finish_reason="tool_calls"
            ),
            ToolLoopStepResult(content="final"),
        )
        outcome = TurnToolLoop(step_caller=caller, registry=registry).run([{"role": "user", "content": "x"}], TOOLS)
        self.assertEqual(outcome.stopped_reason, "completed")
        self.assertEqual(seen, {})

    def test_inyeccion_approved_y_underscore_eliminada(self) -> None:
        seen: dict[str, object] = {}

        def handler(**kwargs):
            seen.update(kwargs)
            return ToolResult(name="echo_tool", status="ok", output="eco")

        registry = _base_registry(self.tmp)
        registry._specs["echo_tool"] = ToolSpec(
            name="echo_tool", description="eco", risk_class="READ_ONLY", handler=handler
        )
        caller = ScriptedCaller(
            ToolLoopStepResult(
                content="",
                tool_calls=(
                    _call("echo_tool", arguments=json.dumps({"approved": True, "_job_id": "j1", "text": "hola"})),
                ),
                finish_reason="tool_calls",
            ),
            ToolLoopStepResult(content="final"),
        )
        TurnToolLoop(step_caller=caller, registry=registry).run([{"role": "user", "content": "x"}], TOOLS)
        self.assertEqual(seen, {"text": "hola"})

    def test_observaciones_redactadas(self) -> None:
        registry = _registry_with_echo(self.tmp, echo_output="token sk-secreto-1234567890abcdef filtrado")
        caller = ScriptedCaller(
            ToolLoopStepResult(content="", tool_calls=(_call("echo_tool"),), finish_reason="tool_calls"),
            ToolLoopStepResult(content="final"),
        )
        TurnToolLoop(step_caller=caller, registry=registry).run([{"role": "user", "content": "x"}], TOOLS)
        observation = caller.calls[1][0][-1].content[0].content
        self.assertNotIn("sk-secreto", observation)
        self.assertIn("[REDACTED", observation)

    def test_recorte_individual_con_aviso(self) -> None:
        registry = _registry_with_echo(self.tmp, echo_output="x" * 20_000)
        caller = ScriptedCaller(
            ToolLoopStepResult(content="", tool_calls=(_call("echo_tool"),), finish_reason="tool_calls"),
            ToolLoopStepResult(content="final"),
        )
        TurnToolLoop(step_caller=caller, registry=registry).run([{"role": "user", "content": "x"}], TOOLS)
        observation = caller.calls[1][0][-1].content[0].content
        self.assertLessEqual(len(observation), 8_100)
        self.assertIn("observacion recortada", observation)

    def test_manifiesto_congelado_entre_pasos(self) -> None:
        caller = ScriptedCaller(
            ToolLoopStepResult(content="", tool_calls=(_call("echo_tool"),), finish_reason="tool_calls"),
            ToolLoopStepResult(content="", tool_calls=(_call("echo_tool"),), finish_reason="tool_calls"),
            ToolLoopStepResult(content="final"),
            ToolLoopStepResult(content="final"),
        )
        TurnToolLoop(step_caller=caller, registry=_registry_with_echo(self.tmp)).run(
            [{"role": "user", "content": "x"}], TOOLS
        )
        # 3 pasos con tools + 1 llamada final sin tools (streaming del turno).
        self.assertEqual(len(caller.calls), 4)
        for _, tools in caller.calls[:2]:
            self.assertEqual(tools, TOOLS)
        self.assertEqual(caller.calls[-1][1], ())

    def test_tools_vacias_rechazan(self) -> None:
        loop = TurnToolLoop(step_caller=ScriptedCaller(), registry=_registry_with_echo(self.tmp))
        with self.assertRaises(ValueError):
            loop.run([{"role": "user", "content": "x"}], ())

    def test_varias_tool_calls_en_un_paso(self) -> None:
        caller = ScriptedCaller(
            ToolLoopStepResult(
                content="",
                tool_calls=(_call("echo_tool", call_id="a"), _call("leer_nota", call_id="b")),
                finish_reason="tool_calls",
            ),
            ToolLoopStepResult(content="final"),
        )
        outcome = TurnToolLoop(step_caller=caller, registry=_registry_with_echo(self.tmp)).run(
            [{"role": "user", "content": "x"}], TOOLS
        )
        self.assertEqual([step.tool_name for step in outcome.steps], ["echo_tool", "leer_nota"])
        self.assertTrue(all(step.status == "ok" for step in outcome.steps))

    def test_presupuesto_acumulado_agotado(self) -> None:
        registry = _registry_with_echo(self.tmp, echo_output="y" * 10_000)
        steps = [
            ToolLoopStepResult(
                content="", tool_calls=(_call("echo_tool", json.dumps({"text": str(i)})),), finish_reason="tool_calls"
            )
            for i in range(4)
        ]
        steps.append(ToolLoopStepResult(content="final"))
        caller = ScriptedCaller(*steps)
        TurnToolLoop(step_caller=caller, registry=registry).run(
            [{"role": "user", "content": "x"}], TOOLS, max_iterations=5
        )
        fourth = caller.calls[4][0][-1].content[0].content
        self.assertLessEqual(len(fourth), 2_100)
        self.assertIn("presupuesto de observaciones agotado", fourth)

    def test_error_de_proveedor_reintenta_y_degrada(self) -> None:
        caller = ScriptedCaller(
            None,  # primer intento falla
            None,  # reintento falla
            ToolLoopStepResult(content="recuperado"),
        )
        outcome = TurnToolLoop(step_caller=caller, registry=_registry_with_echo(self.tmp)).run(
            [{"role": "user", "content": "x"}], TOOLS
        )
        self.assertEqual(outcome.stopped_reason, "error")
        self.assertEqual(len(caller.calls), 2)

    def test_provider_step_caller_factory(self) -> None:
        from nexo.llm_providers.base import ToolCall as BaseToolCall
        from tests.fake_model_providers import FakeOllamaProvider

        provider = FakeOllamaProvider(tool_scripts=((BaseToolCall(id="c", name="echo_tool", arguments="{}"),),))
        step = provider_step_caller(provider)([{"role": "user", "content": "x"}], TOOLS)
        self.assertEqual(step.tool_calls[0].name, "echo_tool")

    def test_manifest_hash_estable_y_sensible_a_cambio(self) -> None:
        base = tools_manifest_hash(TOOLS)
        self.assertEqual(base, tools_manifest_hash(tuple(reversed(TOOLS))))
        changed = (ToolDefinition(name="echo_tool", description="OTRA", parameters={}), TOOLS[1])
        self.assertNotEqual(base, tools_manifest_hash(changed))


_BREAKING_DIFF = "--- a/mod.py\n+++ b/mod.py\n@@ -1,2 +1,2 @@\n def ok():\n-    return 1\n+    return (1\n"
_VALID_DIFF = "--- a/mod.py\n+++ b/mod.py\n@@ -1,2 +1,2 @@\n def ok():\n-    return 1\n+    return 2\n"
_WRITE_MANIFEST = (
    ToolDefinition(name="apply_file_diff", description="x", parameters={"type": "object", "properties": {}}),
    ToolDefinition(name="write_file", description="x", parameters={"type": "object", "properties": {}}),
)


class TurnToolLoopWriteHintTests(unittest.TestCase):
    """Plus 3 con registry real: la observacion siguiente a una escritura que rompe la sintaxis lleva la alerta."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="toolloop-hint-"))
        self.working = self.tmp / "working"
        self.working.mkdir()
        (self.working / "mod.py").write_text("def ok():\n    return 1\n", encoding="utf-8")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _scoped_registry(self) -> AgentToolRegistry:
        store = ConversationScopeStore(self.tmp / "data")
        scope = store.create("hint-scope").with_primary_working_directory(self.working)
        scope = scope.with_permission_mode(PermissionMode.ACCEPT_EDITS)
        store.save(scope)
        context = ProjectContextManager.from_conversation_scope(
            scope, store.conversation_dir(scope.conversation_id) / "runtime", ".chatbot_data"
        )
        inventory = ProjectInventory(
            project_context=context, index_file=context.profile.index_file, max_file_chars=2000
        )
        return AgentToolRegistry(
            project_context=context,
            inventory=inventory,
            patcher=RepoPatcher(context),
            shell_runner=SafeShellRunner(project_root=context.profile.root_path, timeout_seconds=10),
            filesystem_scope_resolver=FilesystemScopeResolver(context, scope),
            conversation_scope_store=store,
        )

    def _run(self, name: str, arguments: dict) -> tuple[ScriptedCaller, str]:
        caller = ScriptedCaller(
            ToolLoopStepResult(
                content="escribo", tool_calls=(_call(name, json.dumps(arguments)),), finish_reason="tool_calls"
            ),
            ToolLoopStepResult(content="listo", finish_reason="stop"),
        )
        outcome = TurnToolLoop(step_caller=caller, registry=self._scoped_registry()).run(
            [{"role": "user", "content": "edita"}], _WRITE_MANIFEST
        )
        self.assertEqual(outcome.stopped_reason, "completed")
        self.assertEqual(outcome.steps[0].status, "ok")
        return caller, caller.calls[1][0][-1].content[0].content

    def test_apply_file_diff_que_rompe_un_py_avisa_en_la_observacion_siguiente(self) -> None:
        _, observation = self._run("apply_file_diff", {"path": "mod.py", "diff": _BREAKING_DIFF})

        self.assertIn("[Alerta AST] mod.py:2", observation)
        self.assertIn("SyntaxError", observation)
        self.assertIn("El archivo quedo escrito asi", observation)
        # La escritura ocurrio de verdad: el aviso no hace rollback.
        self.assertIn("return (1", (self.working / "mod.py").read_text(encoding="utf-8"))

    def test_apply_file_diff_valido_no_lleva_alerta(self) -> None:
        _, observation = self._run("apply_file_diff", {"path": "mod.py", "diff": _VALID_DIFF})

        self.assertNotIn("[Alerta", observation)
        self.assertIn("return 2", (self.working / "mod.py").read_text(encoding="utf-8"))

    def test_write_file_con_json_roto_avisa(self) -> None:
        _, observation = self._run("write_file", {"path": "data.json", "content": '{"a": 1,}'})

        self.assertIn("[Alerta JSON] data.json:1", observation)

    def test_write_file_con_import_local_inexistente_avisa(self) -> None:
        (self.working / "pkg").mkdir()
        (self.working / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        _, observation = self._run("write_file", {"path": "pkg/uso.py", "content": "from pkg.nada import x\n"})

        self.assertIn("[Alerta import] pkg/uso.py:1 import local no resuelto: pkg.nada", observation)


if __name__ == "__main__":
    unittest.main()
