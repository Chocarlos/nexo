"""#0223: lean prepass — cuando el turno hablaria tools nativas, el contexto
ensamblado pasa a menciones + indice compacto de rutas candidatas."""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from nexo.code_graph_contracts import NodeKind
from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.llm_providers.base import ModelProvider
from nexo.llm_providers.health import ProviderHealth
from nexo.router import RouteDecision
from nexo.subagent_evidence import render_path_signature
from nexo.turn_context_flow import assemble_lean_context
from nexo.turn_tools_seam import lean_prepass_enabled
from nexo.validator import ValidationResult

_ROUTE = RouteDecision(
    mode_override=None,
    model_alias="local_fast",
    requires_retrieval=False,
    deep_analysis=False,
    deterministic_response=None,
    reason="consulta_general",
)


class _ToolsFakeProvider(ModelProvider):
    name = "ollama"

    def __init__(self) -> None:
        self.alias = "local_fast"
        self.model = "qwen"

    def healthcheck(self, *, force: bool = False) -> ProviderHealth:
        return ProviderHealth(
            provider=self.name, alias=self.alias, available=True, endpoint="http://x", model=self.model
        )

    def generate(self, request):  # pragma: no cover - el ciclo parchea _call_model
        raise RuntimeError("no se llama directo")

    def supports_tools(self) -> bool:
        return True


class _FakeGraph:
    def is_ready(self) -> bool:
        return True

    def nodes_in_path(self, path: str) -> list:
        if path != "a.py":
            return []
        return [SimpleNamespace(kind=NodeKind.FUNCTION, name="proceso", lineno=3)]


class LeanGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"lean-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        self.engine = ChatbotEngine._create_for_project(Settings(workspace_path=self.root), self.root)
        self.cycle = self.engine.response_cycle

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_gate_apagado_sin_providers(self) -> None:
        self.cycle.model_caller.providers = {}
        self.assertFalse(lean_prepass_enabled(self.cycle, "local_fast", "programacion"))

    def test_gate_prendido_con_provider_de_tools(self) -> None:
        self.cycle.model_caller.providers = {"local_fast": _ToolsFakeProvider()}
        self.assertTrue(lean_prepass_enabled(self.cycle, "local_fast", "programacion"))

    def test_indice_de_rutas_sin_grafo_y_dedup(self) -> None:
        retrieval = SimpleNamespace(selected_paths=("a.py", "b.py"))
        pipeline_run = SimpleNamespace(plan=SimpleNamespace(read_targets=("b.py", "c.py")))
        context = assemble_lean_context("menciones", None, retrieval, pipeline_run)
        self.assertIn("- a.py\n- b.py\n- c.py", context)
        self.assertTrue(context.startswith("menciones"))

    def test_indice_sin_candidatos_devuelve_solo_menciones(self) -> None:
        context = assemble_lean_context(
            "menciones",
            None,
            SimpleNamespace(selected_paths=()),
            SimpleNamespace(plan=SimpleNamespace(read_targets=())),
        )
        self.assertEqual(context, "menciones")

    def test_indice_con_grafo_lleva_firmas(self) -> None:
        retrieval = SimpleNamespace(selected_paths=("a.py",))
        pipeline_run = SimpleNamespace(plan=SimpleNamespace(read_targets=()))
        context = assemble_lean_context("menciones", _FakeGraph(), retrieval, pipeline_run)
        self.assertIn("a.py: proceso:3 function", context)

    def test_indice_tope_12_rutas(self) -> None:
        retrieval = SimpleNamespace(selected_paths=tuple(f"m{i}.py" for i in range(15)))
        pipeline_run = SimpleNamespace(plan=SimpleNamespace(read_targets=()))
        context = assemble_lean_context("", None, retrieval, pipeline_run)
        self.assertEqual(len(context.strip().splitlines()) - 1, 12)  # -1 por el encabezado

    def test_run_lean_con_tools_sin_cuerpos_repetidos(self) -> None:
        self.cycle.model_caller.providers = {"local_fast": _ToolsFakeProvider()}
        captured: dict[str, str] = {}
        original_prepare = self.cycle._prepare_messages_for_alias

        def _spy(**kwargs):
            captured["context_text"] = str(kwargs.get("context_text", ""))
            return original_prepare(**kwargs)

        with (
            patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False),
            patch.object(self.cycle.prompt_composer, "pre_call_reflection", return_value=""),
            patch.object(self.cycle.validator, "validate", return_value=ValidationResult(status="PASS")),
            patch.object(self.cycle, "_call_model", return_value="respuesta unica"),
            patch.object(self.cycle, "_prepare_messages_for_alias", side_effect=_spy),
        ):
            result = self.cycle.run(
                "explica esto",
                "explica esto",
                retrieval=None,
                route=_ROUTE,
                effective_mode="programacion",
                active_context=self.engine.active_context,
                learning_profile=self.engine.learning_profile,
                last_task_state=self.engine.last_task_state,
            )
        self.assertIn("gather_lean", result.nodes)
        self.assertNotIn("Contexto virtualizado:", captured["context_text"])
        self.assertNotIn("Lecturas dirigidas por pipeline", captured["context_text"])
        self.assertNotIn("gather_lean", [n for n in result.nodes if n == "gather"])  # sanity: no gather clasico


class RenderPathSignatureTests(unittest.TestCase):
    def test_sin_grafo_devuelve_solo_la_ruta(self) -> None:
        self.assertEqual(render_path_signature(None, "x.py"), "x.py")

    def test_con_grafo_devuelve_firma(self) -> None:
        self.assertEqual(render_path_signature(_FakeGraph(), "a.py"), "a.py: proceso:3 function")

    def test_ruta_sin_simbolos_devuelve_solo_la_ruta(self) -> None:
        self.assertEqual(render_path_signature(_FakeGraph(), "otro.py"), "otro.py")


if __name__ == "__main__":
    unittest.main()
