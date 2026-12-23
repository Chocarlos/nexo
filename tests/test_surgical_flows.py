"""Ola B: SEARCH/REPLACE en subagentes y barrido de prompts."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

from nexo.agent_profiles import default_agent_profile_registry
from nexo.contracts import ReasoningEffort
from nexo.patcher import PendingPatch, RepoPatcher
from nexo.post_patch import PostPatchReport, SemanticVerification, StructuralVerification
from nexo.project_context import ProjectContextManager
from nexo.subagent_runtime import build_subagent_tasks, run_subagents
from nexo.surgical_edits import SURGICAL_FORMAT_HINT, SURGICAL_FORMAT_INSTRUCTION

EXAMPLE = "def saludo():\n    return 'hola'\n\n\ndef despedida():\n    return 'adios'\n"


def _block(path: str, search: str, replace: str) -> str:
    return f"path={path}\n<<<<<<< SEARCH\n{search}=======\n{replace}>>>>>>> REPLACE\n"


def _report(*, status: str, detail: str) -> PostPatchReport:
    semantic = "PASS" if status == "PASS" else "FAIL"
    return PostPatchReport(
        structural=StructuralVerification(status="PASS"),
        semantic=SemanticVerification(
            status=semantic, attempted=True, detail=detail, returncode=0 if semantic == "PASS" else 1
        ),
    )


class SurgicalSubagentTests(unittest.TestCase):
    class _Caller:
        def __init__(self, response: str) -> None:
            self._response = response

        def call_model(self, messages, model_alias, *, task_reason: str = "", notify_on_fallback: bool = False):
            return SimpleNamespace(response=self._response)

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"surgical-sub-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "app.py").write_text(EXAMPLE, encoding="utf-8")
        (self.root / "other.py").write_text("SECRETO = 'no leer'\nOTRO = 1\nTERCERO = 3\n", encoding="utf-8")
        self.patcher = RepoPatcher(ProjectContextManager(self.root, ".chatbot_data"))

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _run(self, payload: dict, *, role: str = "debugger", scope=("app.py",), materialize: bool = True):
        tasks = build_subagent_tasks(
            roles=(role,),
            parent_job_id="job-parent",
            objective="arregla app.py",
            profile_registry=default_agent_profile_registry(),
            workspace_scope=scope,
        )
        return run_subagents(
            tasks=tasks,
            model_caller=self._Caller(json.dumps(payload)),
            parent_artifacts={},
            patch_materializer=self.patcher.materialize_proposed_patch if materialize else None,
        )

    @staticmethod
    def _payload(path: str, search: str, replace: str) -> dict:
        return {
            "summary": "fix",
            "tools_used": ["read_file", "propose_patch"],
            "proposed_patch": {"changes": [{"path": path, "edits": [{"search": search, "replace": replace}]}]},
        }

    def test_edits_are_staged_as_full_content(self) -> None:
        out = self._run(self._payload("app.py", "    return 'adios'\n", "    return 'chau'\n"))

        self.assertEqual(out["results"][0]["status"], "completed")
        staged = out["artifacts"]["subagent_proposed_patches"][0]["patch"]["changes"][0]
        self.assertEqual(staged["path"], "app.py")
        self.assertEqual(staged["content"], EXAMPLE.replace("'adios'", "'chau'"))
        self.assertNotIn("edits", staged)
        # El patch staged es consumible por el approval existente (contenido completo).
        restored = PendingPatch.from_dict(out["artifacts"]["subagent_proposed_patches"][0]["patch"])
        assert restored is not None
        self.assertIn("def saludo", restored.changes[0].content)

    def test_unmatched_edits_are_discarded_not_staged(self) -> None:
        out = self._run(self._payload("app.py", "def otra():\n    return 1\n    pass\n", "x\n"))

        self.assertNotIn("subagent_proposed_patches", out["artifacts"])
        findings = out["results"][0]["findings"]
        self.assertTrue(any("proposed_patch descartado" in item for item in findings))

    def test_out_of_scope_path_is_blocked_without_reading_the_file(self) -> None:
        out = self._run(self._payload("other.py", "SECRETO = 'otro'\nOTRO = 2\nTERCERO = 4\n", "x\n"))

        self.assertEqual(out["results"][0]["status"], "blocked")
        self.assertNotIn("subagent_proposed_patches", out["artifacts"])
        self.assertNotIn("no leer", json.dumps(out))

    def test_read_only_role_cannot_propose_edits(self) -> None:
        out = self._run(self._payload("app.py", "    return 'adios'\n", "x\n"), role="reviewer")

        self.assertEqual(out["results"][0]["status"], "blocked")
        self.assertNotIn("subagent_proposed_patches", out["artifacts"])

    def test_without_materializer_edits_never_get_staged(self) -> None:
        out = self._run(self._payload("app.py", "    return 'adios'\n", "x\n"), materialize=False)

        self.assertNotIn("subagent_proposed_patches", out["artifacts"])

    def test_full_content_patches_keep_working(self) -> None:
        payload = {
            "summary": "fix",
            "tools_used": ["propose_patch"],
            "proposed_patch": {"changes": [{"path": "app.py", "content": "x = 1\n"}]},
        }

        out = self._run(payload)

        self.assertEqual(out["artifacts"]["subagent_proposed_patches"][0]["patch"]["changes"][0]["content"], "x = 1\n")


class SurgicalPromptSweepTests(unittest.TestCase):
    def test_shared_instruction_mentions_format_and_fallback(self) -> None:
        for text in (SURGICAL_FORMAT_INSTRUCTION, SURGICAL_FORMAT_HINT):
            self.assertIn("SEARCH", text)
            self.assertIn("REPLACE", text)
            self.assertIn("path=", text)
            self.assertIn("completo", text)  # fallback explicito a archivo completo

    def test_runtime_prompt_texts_are_ascii_spanish(self) -> None:
        # Regla del repo: textos de runtime en espanol SIN acentos.
        for text in (SURGICAL_FORMAT_INSTRUCTION, SURGICAL_FORMAT_HINT):
            text.encode("ascii")

    def test_fix_guidance_in_system_prompt_prefers_surgical_blocks(self) -> None:
        from nexo.prompting import PromptComposer

        inventory = MagicMock()
        inventory.snapshot.files = []
        composer = PromptComposer(
            base_prompt="Eres un asistente tecnico.",
            project_name="Proj",
            project_root=Path(tempfile.mkdtemp()),
            inventory=inventory,
        )

        prompt = composer.build_system_prompt(
            user_input="arregla el bug",
            effective_mode="depuracion",
            route_reason="fix_request",
            learning_context="",
            dream_context="",
            recent_changes="",
            looks_like_error_trace=lambda t: False,
            looks_like_fix_request=lambda t: True,
            looks_like_generate_request=lambda t: False,
            reasoning_effort=ReasoningEffort.MEDIUM,
            prompt_profile="standard",
        )

        self.assertIn("SEARCH/REPLACE", prompt)
        self.assertIn("archivo completo", prompt)  # fallback explicito

    def test_response_contracts_prefer_surgical_for_edits_and_full_file_for_new_modules(self) -> None:
        from nexo.plan_engine import PlanEngine

        engine = PlanEngine(activity_logger=MagicMock())
        route = SimpleNamespace(reasoning_effort=SimpleNamespace(value="high"))
        for kind in ("debug_fix", "code_edit", "refactor_global"):
            interpretation = SimpleNamespace(kind=kind, output_paths=(), target_paths=("a.py",))
            contract = engine.response_contract(interpretation, route, "programacion")
            self.assertIn("SEARCH/REPLACE", contract, kind)
            self.assertIn("path=", contract, kind)
        generate = engine.response_contract(
            SimpleNamespace(kind="generate_module", output_paths=("nuevo.py",), target_paths=()), route, "programacion"
        )
        self.assertIn("contenido completo final", generate)  # archivos nuevos siguen siendo completos


class SurgicalTurnEndToEndTests(unittest.TestCase):
    """El turno REAL (response_cycle -> validator -> patcher) con un modelo que responde SEARCH/REPLACE."""

    def setUp(self) -> None:
        from nexo.config import Settings
        from nexo.core import ChatbotEngine

        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"surgical-turn-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        self.original = "".join(f"valor_{n} = {n}\n" for n in range(1, 801))
        (self.root / "config_larga.py").write_text(self.original, encoding="utf-8")
        self.engine = ChatbotEngine._create_for_project(Settings(workspace_path=self.root), self.root)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _run_turn(self, model_text: str):
        from unittest.mock import patch

        from nexo.router import RouteDecision

        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="fix_request",
        )
        with patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False):
            with patch.object(self.engine.response_cycle.prompt_composer, "pre_call_reflection", return_value=""):
                with patch.object(self.engine.response_cycle, "_call_model", return_value=model_text):
                    return self.engine.response_cycle.run(
                        "corrige valor_400 en config_larga.py",
                        "corrige valor_400 en config_larga.py",
                        retrieval=None,
                        route=route,
                        effective_mode="depuracion",
                        active_context=self.engine.active_context,
                        learning_profile=self.engine.learning_profile,
                        last_task_state=self.engine.last_task_state,
                    )

    def test_model_emits_only_the_block_and_the_turn_yields_a_full_content_patch(self) -> None:
        model_text = "Causa raiz: valor_400 estaba mal. Cambio quirurgico:\n\n" + _block(
            "config_larga.py", "valor_400 = 400\nvalor_401 = 401\n", "valor_400 = 4000\nvalor_401 = 401\n"
        )

        result = self._run_turn(model_text)

        self.assertIsNotNone(result.pending_patch)
        assert result.pending_patch is not None
        change = result.pending_patch.changes[0]
        self.assertEqual(change.path, "config_larga.py")
        self.assertEqual(change.content, self.original.replace("valor_400 = 400\n", "valor_400 = 4000\n"))
        self.assertLess(len(model_text), len(self.original) // 50)  # salida del modelo >50x menor
        # Aun no se aplico nada: la aprobacion/preview ven contenido completo.
        self.assertEqual((self.root / "config_larga.py").read_text(encoding="utf-8"), self.original)
        self.assertIn("-valor_400 = 400", self.engine.patcher.preview(result.pending_patch))
