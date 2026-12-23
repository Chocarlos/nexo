"""#0229: auto-compaction al 82% del budget con cola viva y fallback silencioso.

El gate vive solo en la preparacion inicial del turno: cuando el prompt ocupa
mas del 82% del budget de input y hay >= 8 mensajes de historial, compacta
(modelo local_fast con anclaje determinista; fallback al extractor con anclas
si el modelo falla) y reconstruye los mensajes conservando los 4 ultimos.
"""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from nexo.cancellation import OperationCancelled
from nexo.config import Settings
from nexo.contracts import ReasoningEffort
from nexo.core import ChatbotEngine
from nexo.prompt_cache import SUMMARY_MARKER
from nexo.turn_context import approx_message_tokens

GOOD_COMPACT_OUTPUT = """OBJETIVO ACTIVO:
- Cerrar el gate del modulo de pagos

ARCHIVOS LEIDOS Y MODIFICADOS:
- nexo/payments.py: leido

DECISIONES TOMADAS:
- Reintentar con backoff

ERRORES PENDIENTES:
- (sin datos)
"""

_ROUTE = SimpleNamespace(
    reason="consulta_general", reasoning_effort=ReasoningEffort.MEDIUM, prefer_cloud_fallback=False
)


class AutoCompactionTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"autocompact-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "example.py").write_text("x = 1\n", encoding="utf-8")
        self.settings = Settings(workspace_path=self.root)
        self.engine = ChatbotEngine._create_for_project(self.settings, self.root)
        self.cycle = self.engine.response_cycle
        self.nodes = []
        self.progress = []
        for index in range(6):
            self.engine.session.memory.add("user", f"pregunta {index} sobre nexo/pagos.py")
            self.engine.session.memory.add("assistant", f"respuesta {index} con detalle de `procesar_pago`")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _prepare(self, *, over_budget: bool):
        enforce_calls = {"n": 0}

        def fake_enforce(messages, _profile, _effort):
            # La primera pasada rebasa; el prompt RECONSTRUIDO tras compactar
            # ya debe quedar muy por debajo (como en produccion).
            enforce_calls["n"] += 1
            tokens = 9_500 if (over_budget and enforce_calls["n"] == 1) else 100
            return messages, tokens, 10_000, 200

        with patch.object(self.cycle, "_enforce_prompt_budget", side_effect=fake_enforce):
            return self.cycle._prepare_initial_messages(
                nodes=self.nodes,
                progress_callback=self.progress.append,
                alias="local_fast",
                user_input="sigue",
                agent_query="sigue con el gate",
                effective_mode="programacion",
                route=_ROUTE,
                context_text="",
            )

    def test_umbral_rebasado_compacta_con_cola_viva(self) -> None:
        calls: list[dict] = []

        def fake_call_model(messages, alias, **kwargs):
            calls.append({"alias": alias, **kwargs})
            return SimpleNamespace(response=GOOD_COMPACT_OUTPUT)

        with patch.object(self.engine.model_caller, "call_model", side_effect=fake_call_model):
            messages, prompt_tokens, _budget_in, _budget_r, _budget_out = self._prepare(over_budget=True)

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["task_reason"], "auto_compact")
        self.assertEqual(calls[0]["alias"], "local_fast")
        # Cola viva: 4 mensajes literales + resumen estructurado en el prompt.
        history, summary = self.engine.session.memory.snapshot()
        self.assertEqual(len(history), 4)
        self.assertTrue(summary.startswith("Resumen compactado"))
        self.assertTrue(any(SUMMARY_MARKER in str(m.get("content", "")) for m in messages))
        self.assertEqual(self.nodes, ["auto_compact"])
        self.assertEqual(self.progress[0].stage, "compact")
        # Los tokens devueltos son los del prompt RECONSTRUIDO, no los 9500.
        self.assertLess(prompt_tokens, 9_500)

    def test_bajo_umbral_no_compacta(self) -> None:
        with patch.object(self.engine.model_caller, "call_model") as fake_call:
            self._prepare(over_budget=False)
        fake_call.assert_not_called()
        history, _ = self.engine.session.memory.snapshot()
        self.assertEqual(len(history), 8)  # el trim por chunks del historial deja 8

    def test_historial_corto_no_compacta_aunque_rebase(self) -> None:
        self.engine.session.memory.compact("previo", keep_recent=2)  # deja 2 mensajes
        self.engine.session.memory.add("user", "otra pregunta sobre nexo/pagos.py")
        self.engine.session.memory.add("assistant", "otra respuesta")
        with patch.object(self.engine.model_caller, "call_model") as fake_call:
            self._prepare(over_budget=True)
        fake_call.assert_not_called()

    def test_fallo_del_modelo_cae_al_extractor_determinista(self) -> None:
        with patch.object(self.engine.model_caller, "call_model", side_effect=RuntimeError("sin modelo")):
            messages, _tokens, _in, _r, _out = self._prepare(over_budget=True)
        history, summary = self.engine.session.memory.snapshot()
        self.assertEqual(len(history), 4)  # compacto igual (fallback silencioso)
        # El fallback conserva anclas deterministas del extractor mejorado.
        self.assertIn("nexo/pagos.py", summary)
        self.assertIn("procesar_pago", summary)
        self.assertTrue(any(SUMMARY_MARKER in str(m.get("content", "")) for m in messages))

    def test_preparaciones_de_fallback_no_compactan(self) -> None:
        with patch.object(
            self.engine.model_caller,
            "call_model",
            return_value=SimpleNamespace(response=GOOD_COMPACT_OUTPUT),
        ) as call:
            self._prepare(over_budget=True)
            for _ in range(4):
                self.cycle.memory.add("user", "mensaje largo")
            with patch.object(self.cycle, "_enforce_prompt_budget", side_effect=lambda m, *_: (m, 9500, 10000, 200)):
                self.cycle._prepare_messages_for_alias(
                    alias="local_fast",
                    user_input="sigue",
                    agent_query="sigue",
                    effective_mode="programacion",
                    route=_ROUTE,
                    context_text="",
                )
        self.assertEqual(call.call_count, 1)
        self.assertEqual(self.nodes, ["auto_compact"])

    def test_umbral_exacto_y_sin_caller_no_disparan(self) -> None:
        self.assertFalse(self.cycle._should_auto_compact(8200, 10000))
        self.assertTrue(self.cycle._should_auto_compact(8201, 10000))
        with patch.object(self.cycle, "model_caller", None):
            self.assertFalse(self.cycle._should_auto_compact(9500, 10000))

    def test_salida_invalida_hace_fallback_y_cancelacion_no_se_traga(self) -> None:
        with patch.object(self.engine.model_caller, "call_model", return_value=SimpleNamespace(response="invalido")):
            self._prepare(over_budget=True)
        self.assertIn("nexo/pagos.py", self.cycle.memory.snapshot()[1])
        for _ in range(4):
            self.cycle.memory.add("user", "continuar")
        before = self.cycle.memory.snapshot()
        with patch.object(self.engine.model_caller, "call_model", side_effect=OperationCancelled("stop")):
            with self.assertRaises(OperationCancelled):
                self._prepare(over_budget=True)
        self.assertEqual(self.cycle.memory.snapshot(), before)

    def test_prompt_real_reconstruido_baja_tokens(self) -> None:
        memory = self.cycle.memory
        memory.max_messages = 20
        memory.load(
            messages=[
                {"role": "user" if i % 2 == 0 else "assistant", "content": f"{i}: " + "x" * 3000} for i in range(12)
            ],
            summary="",
        )
        tail = memory.snapshot()[0][-4:]
        profile = SimpleNamespace(
            max_context_tokens=12000, reasoning_budget_tokens=lambda _: 0, output_budget_tokens=lambda: 2000
        )
        kwargs = {
            "alias": "local_fast",
            "user_input": "sigue",
            "agent_query": "sigue",
            "effective_mode": "programacion",
            "route": _ROUTE,
            "context_text": "",
        }
        with (
            patch.object(self.cycle, "_model_profile", return_value=profile),
            patch.object(self.cycle, "_build_turn_messages", side_effect=lambda **_: memory.build_messages("base")),
            patch.object(
                self.engine.model_caller, "call_model", return_value=SimpleNamespace(response=GOOD_COMPACT_OUTPUT)
            ),
        ):
            original = self.cycle._prepare_messages_for_alias(**kwargs)
            rebuilt = self.cycle._prepare_initial_messages(
                nodes=self.nodes, progress_callback=self.progress.append, **kwargs
            )
        self.assertGreater(original[1], int(original[2] * 0.82))
        self.assertLess(rebuilt[1], original[1])
        self.assertEqual(rebuilt[1], approx_message_tokens(rebuilt[0]))
        self.assertEqual(memory.snapshot()[0], tail)
        self.assertTrue(any(SUMMARY_MARKER in m["content"] for m in rebuilt[0]))

    def test_caller_del_turno_compacta_antes_de_rebaseline_y_modelo(self) -> None:
        events = []

        def enforce(messages, *_):
            return messages, 9500, 9000, 200

        def compact(*args, **kwargs):
            self.assertEqual(events[-1].stage, "compact")
            return SimpleNamespace(response=GOOD_COMPACT_OUTPUT)

        with (
            patch.object(self.cycle, "_enforce_prompt_budget", side_effect=enforce),
            patch.object(self.engine.model_caller, "call_model", side_effect=compact) as compactor,
            patch.object(self.cycle, "_cloud_rebaseline_allowed", return_value=True),
            patch("nexo.response_cycle_flow.run_turn_tool_loop_result", return_value=None),
            patch.object(self.cycle, "_call_model", return_value="listo") as final,
        ):
            result = self.cycle._generate_initial_response(
                strategy_decision=SimpleNamespace(preferred_model_alias="local_fast"),
                user_input="sigue",
                agent_query="sigue",
                effective_mode="programacion",
                route=_ROUTE,
                context_text="",
                nodes=self.nodes,
                progress_callback=events.append,
                stream_callback=None,
            )
        self.assertEqual(result[0], "listo")
        self.assertEqual(compactor.call_count, 1)
        self.assertEqual(self.nodes, ["auto_compact", "prompt_rebaseline", "call_model"])
        self.assertEqual(final.call_args.args[1], "cloud_fallback")
        self.assertTrue(any(SUMMARY_MARKER in m["content"] for m in final.call_args.args[0]))

    def test_fallback_largo_prioriza_rutas_anteriores_y_ancla_ledger(self) -> None:
        memory = self.cycle.memory
        memory.max_messages = 20
        memory.load(
            messages=[
                {"role": "user" if i % 2 == 0 else "assistant", "content": "x " * 150 + f" archivo{i}.py"}
                for i in range(8)
            ],
            summary="Objetivo previo en previo.py",
        )
        with (
            patch.object(self.engine.model_caller, "call_model", side_effect=RuntimeError("sin modelo")),
            patch.object(
                self.cycle,
                "tool_evidence_ledger",
                SimpleNamespace(
                    recent=lambda **_: [SimpleNamespace(ok=True, source="turn_tool_loop", affected_path="ledger.py")]
                ),
            ),
        ):
            self._prepare(over_budget=True)
        summary = memory.snapshot()[1]
        self.assertIn("previo.py", summary)
        self.assertIn("archivo0.py", summary)
        self.assertIn("ledger.py", summary)
        self.assertLessEqual(len(summary), memory.summary_max_chars)

    def test_prefijo_fallback_sobre_resumen_estructurado_no_se_pierde_al_anclar(self) -> None:
        memory = self.cycle.memory
        memory.max_messages = 20
        memory.load(
            messages=[
                {"role": "user" if i % 2 == 0 else "assistant", "content": "x " * 150 + f" archivo{i}.py"}
                for i in range(8)
            ],
            summary=GOOD_COMPACT_OUTPUT,
        )
        with (
            patch.object(self.engine.model_caller, "call_model", side_effect=RuntimeError("sin modelo")),
            patch.object(
                self.cycle,
                "tool_evidence_ledger",
                SimpleNamespace(
                    recent=lambda **_: [SimpleNamespace(ok=True, source="turn_tool_loop", affected_path="ledger.py")]
                ),
            ),
        ):
            self._prepare(over_budget=True)
        summary = memory.snapshot()[1]
        for index in range(4):
            self.assertIn(f"archivo{index}.py", summary)


if __name__ == "__main__":
    unittest.main()
