from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from nexo.agent_loop import AgentLoopResult
from nexo.commands.base import CommandResult
from nexo.config import Settings
from nexo.contracts import (
    ActionResult,
    AgentAction,
    AgentGoal,
    AgentRuntimeState,
    ProgressUpdate,
    ReasoningEffort,
    TaskRuntimeState,
)
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.core import ChatbotEngine
from nexo.jobs import AgentJob, JobStatus
from nexo.ollama_client import ChatClientError, OllamaClientError
from nexo.patcher import PendingPatch, ProposedFileChange
from nexo.pipeline import PipelineInterpretation, PipelinePlan, PipelineRun
from nexo.response_cycle import ResponseCycleResult
from nexo.review_agent import ReviewDecision
from nexo.router import RouteDecision
from nexo.validator import ValidationResult, parse_validation_report


class CoreTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"core-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "example.py").write_text("print('hola')\n", encoding="utf-8")
        self.engine = ChatbotEngine._create_for_project(
            Settings(workspace_path=self.root),
            self.root,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _create_cloud_conversation_engine(
        self,
        settings: Settings,
        *,
        automatic: bool,
    ) -> ChatbotEngine:
        data_root = Path(tempfile.mkdtemp(prefix="nexo-core-cloud-"))
        self.addCleanup(lambda: shutil.rmtree(data_root, ignore_errors=True))
        scope_store = ConversationScopeStore(data_root)
        scope = scope_store.create(f"core-cloud-{uuid4().hex}").open_as_project(
            self.root,
            data_root=scope_store.data_root,
        )
        if automatic:
            scope = scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True)
        scope_store.save(scope)
        return ChatbotEngine._create_for_conversation_scope(settings, scope, scope_store)

    def test_drag_and_drop_path_is_treated_as_open(self) -> None:
        response = self.engine.process(f'"{self.root / "example.py"}"')
        self.assertIn("Archivo abierto", response)

    def test_drag_and_drop_external_file_opens_without_changing_project(self) -> None:
        external_root = Path(tempfile.mkdtemp(prefix="nexo-external-")).resolve()
        self.addCleanup(lambda: shutil.rmtree(external_root, ignore_errors=True))
        external_file = external_root / "outside.txt"
        external_file.write_text("contenido desde fuera del proyecto activo\n", encoding="utf-8")

        with patch.object(self.engine.client, "chat", side_effect=AssertionError("no debe llamar al modelo")):
            response = self.engine.process(f'"{external_file}"')

        self.assertIn("Archivo abierto", response)
        self.assertIn("contenido desde fuera del proyecto activo", response)
        self.assertEqual(self.engine.project_context.profile.root_path, self.root.resolve())
        recent = self.engine.tool_evidence_ledger.recent(limit=1)
        self.assertEqual(recent[-1].tool_name, "read_file")
        self.assertTrue(recent[-1].ok)

    def test_bare_directory_path_does_not_change_project(self) -> None:
        external_root = Path(tempfile.mkdtemp(prefix="nexo-external-project-")).resolve()
        self.addCleanup(lambda: shutil.rmtree(external_root, ignore_errors=True))
        (external_root / ".git").mkdir()

        with patch.object(self.engine.client, "chat", side_effect=AssertionError("no debe llamar al modelo")):
            response = self.engine.process(f'"{external_root}"')

        self.assertIn("No cambie el proyecto activo", response)
        self.assertIn("/add-working-directory", response)
        self.assertIn("/open-as-project", response)
        self.assertEqual(self.engine.project_context.profile.root_path, self.root.resolve())

    def test_external_project_file_is_read_and_offers_explicit_project_open(self) -> None:
        external_root = Path(tempfile.mkdtemp(prefix="nexo-external-project-")).resolve()
        self.addCleanup(lambda: shutil.rmtree(external_root, ignore_errors=True))
        (external_root / "pyproject.toml").write_text("[project]\nname='outside'\n", encoding="utf-8")
        external_file = external_root / "outside.py"
        external_file.write_text("print('outside')\n", encoding="utf-8")

        with patch.object(self.engine.client, "chat", side_effect=AssertionError("no debe llamar al modelo")):
            response = self.engine.process(f'"{external_file}"')

        self.assertIn("Archivo abierto", response)
        self.assertIn("No cambie el proyecto activo", response)
        self.assertIn(f"/open-as-project {external_root}", response)
        self.assertEqual(self.engine.project_context.profile.root_path, self.root.resolve())

    def test_natural_read_file_request_executes_tool_without_model(self) -> None:
        with patch.object(self.engine.client, "chat", side_effect=AssertionError("no debe llamar al modelo")):
            response = self.engine.process("lee example.py")

        self.assertIn("Archivo abierto", response)
        self.assertIn("print('hola')", response)
        recent = self.engine.tool_evidence_ledger.recent(limit=1)
        self.assertEqual(recent[-1].tool_name, "read_file")
        self.assertTrue(recent[-1].ok)

    def test_natural_list_directory_request_executes_tool_without_model(self) -> None:
        package = self.root / "pkg"
        package.mkdir()
        (package / "__init__.py").write_text("", encoding="utf-8")

        with patch.object(self.engine.client, "chat", side_effect=AssertionError("no debe llamar al modelo")):
            response = self.engine.process("lista la carpeta pkg")

        self.assertIn("Directorio listado", response)
        self.assertIn("__init__.py", response)
        recent = self.engine.tool_evidence_ledger.recent(limit=1)
        self.assertEqual(recent[-1].tool_name, "list_dir")
        self.assertTrue(recent[-1].ok)

    def test_windows_path_with_polite_suffix_resolves_only_the_real_file(self) -> None:
        rendered_path = str(self.root / "example.py")

        target = self.engine._resolve_local_input_target(f"lee {rendered_path} por favor")

        self.assertIsNotNone(target)
        assert target is not None
        self.assertEqual(target.path, (self.root / "example.py").resolve())
        self.assertEqual(target.action, "read_file")

    def test_embedded_path_extraction_handles_supported_forms(self) -> None:
        extract = self.engine._extract_embedded_local_path

        self.assertEqual(extract('lee "docs/read me.md"', operation="read_file"), "docs/read me.md")
        self.assertEqual(
            extract(r"lee C:\\repo\\example.py por favor", operation="read_file"),
            r"C:\\repo\\example.py",
        )
        self.assertEqual(extract("lista la carpeta pkg", operation="list_dir"), "pkg")
        self.assertEqual(extract("lee example.py", operation="read_file"), "example.py")
        self.assertEqual(extract("sin ruta", operation="read_file"), "")

    def test_accented_natural_status_routes_to_status_command(self) -> None:
        calls: list[str] = []

        def fake_try_handle(user_input: str, context, allow_legacy: bool = False) -> CommandResult:
            calls.append(user_input)
            return CommandResult(handled=True, user_message="estado operativo")

        with patch.object(self.engine.command_handler, "try_handle", side_effect=fake_try_handle):
            response = self.engine.process("qué falta")

        self.assertEqual(response, "estado operativo")
        self.assertEqual(calls, ["/status"])

    def test_create_for_project_resumes_active_agent_jobs(self) -> None:
        job = AgentJob.create(kind="debug", objective="resume runtime", input_query="resume")
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        self.engine.agent_runtime.job_store.create(job)

        reloaded = ChatbotEngine._create_for_project(Settings(workspace_path=self.root), self.root)

        self.assertEqual(reloaded.agent_runtime.active_job_id, job.job_id)
        resumed = reloaded.agent_runtime.get_job(job.job_id)
        self.assertEqual(resumed.status, JobStatus.RUNNING.value)
        self.assertEqual(resumed.execution_trace[-1]["event_type"], "resume_checkpoint")

    def test_engine_restores_pending_approval_after_restart(self) -> None:
        job = AgentJob.create(
            kind="patch", objective="approve after restart", input_query="patch", requires_approval=True
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.AWAITING_APPROVAL.value)
        self.engine.agent_runtime.job_store.create(job)

        reloaded = ChatbotEngine._create_for_project(Settings(workspace_path=self.root), self.root)

        self.assertIsNotNone(reloaded.pending_action)
        self.assertEqual(reloaded.pending_action.origin, f"agent_runtime:{job.job_id}")
        self.assertEqual(reloaded.agent_runtime.active_job_id, job.job_id)

        response = reloaded.process("/approve")

        self.assertIn("Aprobacion registrada", response)
        self.assertIsNone(reloaded.pending_action)
        self.assertEqual(reloaded.agent_runtime.get_job(job.job_id).status, JobStatus.RUNNING.value)

    def test_call_model_uses_cloud_fallback_when_ollama_fails(self) -> None:
        models_file = self.root / "models.yaml"
        models_file.write_text(
            (
                "local_default:\n"
                "  provider: ollama\n"
                "  model: llama3\n"
                "local_fast:\n"
                "  provider: ollama\n"
                "  model: llama3\n"
                "cloud_fallback:\n"
                "  provider: openai_compatible\n"
                "  model: gpt-4.1-mini\n"
                "  base_url: https://api.openai.com/v1\n"
                "  api_key_env: OPENAI_API_KEY\n"
            ),
            encoding="utf-8",
        )
        engine = self._create_cloud_conversation_engine(
            Settings(
                workspace_path=self.root,
                models_file=models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=False,
            ),
            automatic=True,
        )
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"choices": [{"message": {"content": "fallback ok"}}]}

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "chat", side_effect=OllamaClientError("offline")):
                with patch("nexo.ollama_client.requests.post", return_value=response):
                    result = engine.model_caller.call_model([{"role": "user", "content": "hola"}], "local_fast")

        self.assertEqual(result.response, "fallback ok")

    def test_answer_with_workflow_revises_response_when_validation_fails(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )

        with patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False):
            with patch.object(self.engine.response_cycle.prompt_composer, "pre_call_reflection", return_value=""):
                with patch.object(
                    self.engine.validator,
                    "validate",
                    side_effect=[
                        ValidationResult(
                            status="REVISE",
                            issues=("Falta precision.",),
                            guidance=("Cita mejor la evidencia.",),
                        ),
                        ValidationResult(status="PASS"),
                    ],
                ):
                    with patch.object(
                        self.engine.response_cycle,
                        "_call_model",
                        side_effect=["respuesta inicial", "respuesta inicial", "respuesta revisada"],
                    ):
                        result = self.engine.response_cycle.run(
                            "explica este modulo",
                            "explica este modulo",
                            retrieval=None,
                            route=route,
                            effective_mode="programacion",
                            active_context=self.engine.active_context,
                            learning_profile=self.engine.learning_profile,
                            last_task_state=self.engine.last_task_state,
                        )

        self.assertEqual(result.response, "respuesta revisada")
        self.assertIn("self_revision", result.nodes)
        self.assertEqual(result.validation.status, "PASS")
        self.assertIsNone(result.pending_patch)
        self.assertEqual(result.pipeline_run.interpretation.kind, "general")

    def test_parse_validation_report_extracts_issues_and_guidance(self) -> None:
        parsed = parse_validation_report(
            "STATUS: REVISE\nISSUES:\n- Falta evidencia\nGUIDANCE:\n- Cita el archivo afectado"
        )

        self.assertEqual(parsed.status, "REVISE")
        self.assertEqual(parsed.issues, ("Falta evidencia",))
        self.assertEqual(parsed.guidance, ("Cita el archivo afectado",))

    def test_answer_with_workflow_performs_multiple_revision_passes_until_pass(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )

        with patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False):
            with patch.object(self.engine.response_cycle.prompt_composer, "pre_call_reflection", return_value=""):
                with patch.object(
                    self.engine.validator,
                    "validate",
                    side_effect=[
                        ValidationResult(status="REVISE", issues=("issue1", "issue2"), guidance=("ajuste1",)),
                        ValidationResult(status="REVISE", issues=("issue1",), guidance=("ajuste2",)),
                        ValidationResult(status="PASS"),
                    ],
                ) as mocked_validate:
                    with patch.object(
                        self.engine.response_cycle,
                        "_call_model",
                        side_effect=[
                            "respuesta inicial",
                            "respuesta inicial",
                            "respuesta revision 1",
                            "respuesta revision 2",
                        ],
                    ):
                        result = self.engine.response_cycle.run(
                            "explica este modulo",
                            "explica este modulo",
                            retrieval=None,
                            route=route,
                            effective_mode="programacion",
                            active_context=self.engine.active_context,
                            learning_profile=self.engine.learning_profile,
                            last_task_state=self.engine.last_task_state,
                        )

        self.assertEqual(result.response, "respuesta revision 2")
        self.assertEqual(result.validation.status, "PASS")
        self.assertGreaterEqual(result.nodes.count("self_revision"), 2)
        self.assertEqual(mocked_validate.call_count, 3)

    def test_repair_budget_exhaustion_converts_to_fail(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
            reasoning_effort=ReasoningEffort.LOW,
        )

        with patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False):
            with patch.object(self.engine.response_cycle.prompt_composer, "pre_call_reflection", return_value=""):
                with patch.object(
                    self.engine.validator,
                    "validate",
                    side_effect=[
                        ValidationResult(status="REVISE", issues=("issue1",), guidance=("ajuste1",)),
                        ValidationResult(status="REVISE", issues=("issue2",), guidance=("ajuste2",)),
                    ],
                ) as mocked_validate:
                    with patch.object(
                        self.engine.response_cycle,
                        "_call_model",
                        side_effect=["respuesta inicial", "respuesta inicial", "respuesta revision 1"],
                    ) as mocked_call:
                        result = self.engine.response_cycle.run(
                            "explica este modulo",
                            "explica este modulo",
                            retrieval=None,
                            route=route,
                            effective_mode="programacion",
                            active_context=self.engine.active_context,
                            learning_profile=self.engine.learning_profile,
                            last_task_state=self.engine.last_task_state,
                        )

        self.assertEqual(result.validation.status, "FAIL")
        self.assertIn("Repair budget agotado", result.validation.issues[-1])
        self.assertIn("Validacion final: FAIL", result.response)
        self.assertEqual(mocked_validate.call_count, 2)
        # TurnToolLoop ejecuta paso inicial + llamada final streaming=True, mas 1 revision.
        self.assertEqual(mocked_call.call_count, 3)
        revision_calls = [
            call
            for call in mocked_call.call_args_list
            if str(call.kwargs.get("task_reason", "")).startswith("revision:")
        ]
        self.assertEqual(len(revision_calls), 1)

    def test_revise_response_passes_explicit_issues_to_second_call(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )
        validation = ValidationResult(
            status="REVISE",
            issues=("La ruta propuesta no existe.",),
            guidance=("Usa nexo/router.py como archivo valido.",),
        )

        with patch.object(self.engine.response_cycle, "_call_model", return_value="respuesta corregida") as mocked_call:
            self.engine.response_cycle.revise_response(
                user_input="corrige este modulo",
                response="respuesta inicial",
                validation=validation,
                route=route,
                effective_mode="programacion",
                context_text="",
            )

        revision_messages = mocked_call.call_args.args[0]
        final_user_message = revision_messages[-1]["content"]
        self.assertIn("La ruta propuesta no existe.", final_user_message)
        self.assertIn("Usa nexo/router.py", final_user_message)
        self.assertIn("corrige este modulo", final_user_message)

    def test_revise_response_with_empty_issues_still_runs(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )
        validation = ValidationResult(
            status="REVISE",
            issues=(),
            guidance=(),
        )

        with patch.object(self.engine.response_cycle, "_call_model", return_value="respuesta corregida") as mocked_call:
            result = self.engine.response_cycle.revise_response(
                user_input="resume este modulo",
                response="respuesta inicial",
                validation=validation,
                route=route,
                effective_mode="programacion",
                context_text="contexto previo",
            )

        self.assertEqual(result, "respuesta corregida")
        revision_messages = mocked_call.call_args.args[0]
        final_user_message = revision_messages[-1]["content"]
        self.assertIn("Sin observaciones adicionales", final_user_message)
        self.assertIn("resume este modulo", final_user_message)

    def test_response_cycle_revision_model_error_keeps_preliminary_response(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )
        validation = ValidationResult(
            status="REVISE",
            issues=("Falta evidencia de ejecucion.",),
            guidance=("No afirmes que corriste tests sin evidencia.",),
        )

        with patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False):
            with patch.object(self.engine.response_cycle.prompt_composer, "pre_call_reflection", return_value=""):
                with patch.object(self.engine.validator, "validate", return_value=validation) as mocked_validate:
                    with patch.object(
                        self.engine.review_agent,
                        "evaluate",
                        return_value=ReviewDecision(
                            status="REVISE",
                            score=28,
                            validation=validation,
                            notes=validation.issues,
                        ),
                    ):
                        with patch.object(
                            self.engine.response_cycle,
                            "_call_model",
                            side_effect=[
                                "respuesta preliminar",
                                "respuesta preliminar",
                                ChatClientError("timeout del proveedor durante revision"),
                            ],
                        ) as mocked_call:
                            result = self.engine.response_cycle.run(
                                "verifica este modulo",
                                "verifica este modulo",
                                retrieval=None,
                                route=route,
                                effective_mode="programacion",
                                active_context=self.engine.active_context,
                                learning_profile=self.engine.learning_profile,
                                last_task_state=self.engine.last_task_state,
                            )

        self.assertIn("respuesta preliminar", result.response)
        self.assertIn("Auto-revision incompleta", result.response)
        self.assertIn("timeout del proveedor durante revision", result.response)
        self.assertEqual(result.validation.status, "REVISE")
        self.assertIn("self_revision", result.nodes)
        self.assertEqual(mocked_validate.call_count, 1)
        # TurnToolLoop ejecuta paso inicial + llamada final streaming=True, mas 1 revision fallida.
        self.assertEqual(mocked_call.call_count, 3)
        revision_calls = [
            call
            for call in mocked_call.call_args_list
            if str(call.kwargs.get("task_reason", "")).startswith("revision:")
        ]
        self.assertEqual(len(revision_calls), 1)
        self.assertIsNotNone(result.last_task_state)
        self.assertEqual(result.last_task_state.status, "review_warning")

    def test_load_learning_context_feeds_system_prompt(self) -> None:
        self.engine.reflection_store.append(
            {
                "turn": 1,
                "route_reason": "fix_request",
                "assumption": "La consulta pudo resolverse con contexto local.",
                "ignored_signal": "No se recuperaron archivos relevantes.",
                "optimization": "Aumentar o reajustar chunks si faltan archivos clave.",
            }
        )
        self.engine.reflection_store.append(
            {
                "turn": 2,
                "route_reason": "fix_request",
                "assumption": "La consulta pudo resolverse con contexto local.",
                "ignored_signal": "No se recuperaron archivos relevantes.",
                "optimization": "Aumentar o reajustar chunks si faltan archivos clave.",
            }
        )
        self.engine.memory_store.append({"user": "quiero diff aplicable"})
        self.engine.memory_store.append({"user": "prefiero patch con diff"})

        self.engine.learning_context = self.engine._load_learning_context()
        prompt = self.engine.response_cycle._system_prompt_for(
            "revisa este modulo",
            "programacion",
            "consulta_general",
        )

        self.assertIn("Aprendizajes persistentes del proyecto", prompt)
        self.assertIn("Patron recurrente", prompt)
        self.assertIn("Preferencia del usuario", prompt)

    def test_learning_context_persists_across_sessions(self) -> None:
        self.engine.reflection_store.append(
            {
                "turn": 1,
                "route_reason": "fix_request",
                "assumption": "La consulta pudo resolverse con contexto local.",
                "ignored_signal": "No se recuperaron archivos relevantes.",
                "optimization": "Aumentar o reajustar chunks si faltan archivos clave.",
            }
        )
        self.engine.reflection_store.append(
            {
                "turn": 2,
                "route_reason": "fix_request",
                "assumption": "La consulta pudo resolverse con contexto local.",
                "ignored_signal": "No se recuperaron archivos relevantes.",
                "optimization": "Aumentar o reajustar chunks si faltan archivos clave.",
            }
        )
        self.engine.memory_store.append({"user": "prefiero patch aplicable"})
        self.engine.memory_store.append({"user": "quiero diff aplicable"})

        reloaded = ChatbotEngine._create_for_project(
            Settings(workspace_path=self.root),
            self.root,
        )
        prompt = reloaded.response_cycle._system_prompt_for(
            "revisa este modulo",
            "programacion",
            "consulta_general",
        )

        self.assertIn("Aprendizajes persistentes del proyecto", prompt)
        self.assertIn("Patron recurrente", prompt)
        self.assertIn("Preferencia del usuario", prompt)

    def test_dream_context_feeds_system_prompt(self) -> None:
        self.engine.project_context.profile.dream_file.write_text(
            "# Estado consolidado del proyecto\n\n## Patrones aprendidos\n- Priorizar rollback automatico\n",
            encoding="utf-8",
        )

        prompt = self.engine.response_cycle._system_prompt_for(
            "revisa este modulo",
            "programacion",
            "consulta_general",
        )

        self.assertIn("Estado consolidado local", prompt)
        self.assertIn("Priorizar rollback automatico", prompt)

    def test_background_tick_can_run_autonomous_dream_cycle(self) -> None:
        self.engine.turn_count = 4
        self.engine.last_dream_turn = 0
        self.engine.last_dream_at = ""

        with patch.object(self.engine.agent_runtime, "tick", return_value=None):
            with patch.object(
                self.engine.learning_runtime,
                "maybe_run_dream_cycle",
                return_value=MagicMock(
                    ran=True,
                    last_dream_turn=4,
                    last_dream_at="2026-05-11T10:00:00",
                    snapshot=MagicMock(profile=self.engine.learning_profile, context=self.engine.learning_context),
                ),
            ) as mocked_dream:
                result = self.engine.background_tick()

        self.assertTrue(result["dream_ran"])
        self.assertTrue(mocked_dream.called)
        self.assertEqual(self.engine.last_dream_turn, 4)

    def test_show_reasoning_prefixes_response_with_reasoning_phase(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )

        with patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False):
            with patch.object(self.engine.response_cycle.prompt_composer, "pre_call_reflection", return_value=""):
                with patch.object(self.engine.validator, "validate", return_value=ValidationResult(status="PASS")):
                    with patch.object(self.engine.response_cycle, "_call_model", return_value="respuesta final"):
                        result = self.engine.response_cycle.run(
                            "explica este modulo",
                            "explica este modulo",
                            retrieval=None,
                            route=route,
                            effective_mode="programacion",
                            active_context=self.engine.active_context,
                            learning_profile=self.engine.learning_profile,
                            last_task_state=self.engine.last_task_state,
                            show_reasoning=True,
                        )

        self.assertIn("<reasoning_phase>", result.response)
        self.assertIn("</reasoning_phase>", result.response)

    def test_learning_context_detects_project_conventions(self) -> None:
        (self.root / "nexo").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "nexo" / "storage.py").write_text("def load():\n    return {}\n", encoding="utf-8")
        (self.root / "nexo" / "router.py").write_text(
            "from nexo.storage import load\n\ndef route():\n    return load()\n",
            encoding="utf-8",
        )
        self.engine.inventory.refresh(force=True)

        learning_context = self.engine._load_learning_context()

        self.assertIn("imports absolutos", learning_context.lower())
        self.assertIn("snake_case", learning_context)

    def test_project_convention_lines_are_cached(self) -> None:
        (self.root / "nexo").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "nexo" / "storage.py").write_text("def load():\n    return {}\n", encoding="utf-8")
        self.engine.inventory.refresh(force=True)
        self.engine._convention_cache = None

        with patch.object(
            self.engine.project_context,
            "read_text_file",
            wraps=self.engine.project_context.read_text_file,
        ) as mocked_read:
            first = self.engine._project_convention_lines()
            first_count = mocked_read.call_count
            second = self.engine._project_convention_lines()

        self.assertEqual(first, second)
        self.assertGreaterEqual(first_count, 1)
        self.assertEqual(mocked_read.call_count, first_count)

    def test_learning_profile_refresh_is_deferred_until_requested(self) -> None:
        self.engine._refresh_learning_profile(force=True)

        with patch.object(
            self.engine.learning_engine,
            "build_profile",
            wraps=self.engine.learning_engine.build_profile,
        ) as mocked_build:
            self.engine._maybe_reflect(
                RouteDecision(
                    mode_override=None,
                    model_alias="local_fast",
                    requires_retrieval=True,
                    deep_analysis=True,
                    deterministic_response=None,
                    reason="fix_request",
                ),
                retrieval=None,
                response="respuesta",
            )
            self.assertEqual(mocked_build.call_count, 0)
            self.engine._refresh_learning_profile()
            self.engine._refresh_learning_profile()

        self.assertEqual(mocked_build.call_count, 1)

    def test_dynamic_context_is_compressed_by_relevance_before_prompt(self) -> None:
        items = (
            "nota generica inicial",
            "Iteracion 2: dependencia critica agregada nexo/router.py",
            "rollback automatico por fallo en tests/test_router.py",
            "priorizo riesgo historico alto en nexo/core.py",
            "comentario secundario",
            "patch pendiente para nexo/router.py",
        )

        compressed = self.engine.response_cycle._compress_dynamic_context(items)

        self.assertLessEqual(len(compressed), 5)
        self.assertIn("rollback automatico por fallo en tests/test_router.py", compressed)
        self.assertIn("priorizo riesgo historico alto en nexo/core.py", compressed)
        self.assertNotIn("nota generica inicial", compressed)

    def test_call_model_uses_cloud_fallback_when_local_response_looks_truncated(self) -> None:
        models_file = self.root / "models.yaml"
        models_file.write_text(
            (
                "local_default:\n"
                "  provider: ollama\n"
                "  model: llama3\n"
                "local_fast:\n"
                "  provider: ollama\n"
                "  model: llama3\n"
                "cloud_fallback:\n"
                "  provider: openai_compatible\n"
                "  model: gpt-4.1-mini\n"
                "  base_url: https://api.openai.com/v1\n"
                "  api_key_env: OPENAI_API_KEY\n"
            ),
            encoding="utf-8",
        )
        engine = self._create_cloud_conversation_engine(
            Settings(
                workspace_path=self.root,
                models_file=models_file,
                allow_cloud_fallback=True,
                ask_before_cloud=False,
            ),
            automatic=True,
        )
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"choices": [{"message": {"content": "respuesta completa"}}]}
        truncated = "```python\n" + ("print('hola')\n" * 5)

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch.object(engine.client, "chat", return_value=truncated):
                with patch("nexo.ollama_client.requests.post", return_value=response):
                    result = engine.model_caller.call_model([{"role": "user", "content": "hola"}], "local_default")

        self.assertEqual(result.response, "respuesta completa")
        self.assertEqual(result.used_alias, "cloud_fallback")
        self.assertIn("fallback cloud", result.notice.lower())

    def test_model_candidates_skip_disabled_cloud_fallback(self) -> None:
        models_file = self.root / "models.yaml"
        models_file.write_text(
            (
                "local_default:\n"
                "  provider: ollama\n"
                "  model: llama3:latest\n"
                "local_fast:\n"
                "  provider: ollama\n"
                "  model: llama3.2:latest\n"
                "cloud_fallback:\n"
                "  provider: none\n"
                '  model: ""\n'
            ),
            encoding="utf-8",
        )
        # Sin red: un Ollama local con otros modelos filtraria los candidatos y el test dependeria del equipo.
        with patch.dict(os.environ, {"OLLAMA_BASE_URL": "http://127.0.0.1:9"}):
            engine = ChatbotEngine._create_for_project(
                Settings(workspace_path=self.root, models_file=models_file),
                self.root,
            )

            candidates = engine.model_caller.model_candidates("local_fast")

        self.assertEqual([candidate[0] for candidate in candidates], ["local_fast", "local_default"])
        self.assertEqual(candidates[0][0], "local_fast")
        self.assertEqual(candidates[0][1].model, "llama3.2:latest")
        self.assertNotIn("cloud_fallback", [candidate[0] for candidate in candidates])

    def test_call_model_reports_disabled_cloud_fallback_when_requested_directly(self) -> None:
        models_file = self.root / "models.yaml"
        models_file.write_text(
            (
                "local_default:\n"
                "  provider: ollama\n"
                "  model: llama3:latest\n"
                "local_fast:\n"
                "  provider: ollama\n"
                "  model: llama3.2:latest\n"
                "cloud_fallback:\n"
                "  provider: none\n"
                '  model: ""\n'
            ),
            encoding="utf-8",
        )
        engine = ChatbotEngine._create_for_project(
            Settings(workspace_path=self.root, models_file=models_file),
            self.root,
        )

        with self.assertRaises(ChatClientError) as raised:
            engine.model_caller.call_model([{"role": "user", "content": "hola"}], "cloud_fallback")

        self.assertIn("cloud_fallback esta desactivado", str(raised.exception))

    def test_call_model_reports_ollama_recovery_when_no_provider_is_available(self) -> None:
        models_file = self.root / "models.yaml"
        models_file.write_text(
            (
                "local_default:\n"
                "  provider: none\n"
                '  model: ""\n'
                "local_fast:\n"
                "  provider: none\n"
                '  model: ""\n'
                "cloud_fallback:\n"
                "  provider: none\n"
                '  model: ""\n'
            ),
            encoding="utf-8",
        )
        engine = ChatbotEngine._create_for_project(
            Settings(workspace_path=self.root, models_file=models_file),
            self.root,
        )

        with self.assertRaises(ChatClientError) as raised:
            engine.model_caller.call_model([{"role": "user", "content": "hola"}], "local_default")

        self.assertIn("Ollama no está disponible en localhost:11434", str(raised.exception))
        self.assertIn("/doctor", str(raised.exception))

    def test_response_cycle_emits_progress_updates(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )
        updates: list[ProgressUpdate] = []

        with patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False):
            with patch.object(self.engine.response_cycle.prompt_composer, "pre_call_reflection", return_value=""):
                with patch.object(self.engine.validator, "validate", return_value=ValidationResult(status="PASS")):
                    with patch.object(self.engine.response_cycle, "_call_model", return_value="respuesta final"):
                        result = self.engine.response_cycle.run(
                            "explica este modulo",
                            "explica este modulo",
                            retrieval=None,
                            route=route,
                            effective_mode="programacion",
                            active_context=self.engine.active_context,
                            learning_profile=self.engine.learning_profile,
                            last_task_state=self.engine.last_task_state,
                            progress_callback=updates.append,
                        )

        self.assertEqual(result.response, "respuesta final")
        stages = [update.stage for update in updates]
        self.assertIn("interpret", stages)
        self.assertIn("gather", stages)
        self.assertIn("model", stages)

    def test_review_agent_reject_blocks_pending_patch(self) -> None:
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
                with patch.object(self.engine.validator, "validate", return_value=ValidationResult(status="PASS")):
                    with patch.object(
                        self.engine.response_cycle,
                        "_call_model",
                        return_value=("```python path=example.py\nprint('adios')\n```\n"),
                    ):
                        with patch.object(
                            self.engine.review_agent,
                            "evaluate",
                            return_value=ReviewDecision(
                                status="REJECT",
                                score=10,
                                validation=ValidationResult(status="REVISE", issues=("issue",)),
                                notes=("Patch rechazado",),
                            ),
                        ):
                            result = self.engine.response_cycle.run(
                                "corrige example.py",
                                "corrige example.py",
                                retrieval=None,
                                route=route,
                                effective_mode="depuracion",
                                active_context=self.engine.active_context,
                                learning_profile=self.engine.learning_profile,
                                last_task_state=self.engine.last_task_state,
                            )

        self.assertIsNone(result.pending_patch)
        self.assertIn("rechazo la propuesta", result.response.lower())
        self.assertIn("score=10/50", result.response)
        self.assertIn("review", result.nodes)

    def test_process_runs_generic_command_followup_when_requested(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="fix_request",
        )
        pending_patch = PendingPatch(
            changes=(
                ProposedFileChange(
                    path="example.py",
                    content="print('reintento')\n",
                    language="python",
                ),
            )
        )
        pipeline_run = PipelineRun(
            interpretation=PipelineInterpretation(
                raw_query="regen",
                effective_query="regen",
                kind="fix",
                target_paths=("example.py",),
                reference_paths=(),
                output_paths=("example.py",),
                expects_patch=True,
            ),
            plan=PipelinePlan(
                steps=("respond",),
                read_targets=("example.py",),
                subtasks=(),
                response_contract="diff",
                should_validate=True,
            ),
            gathered_files=(),
            gathered_context="",
            task_state=TaskRuntimeState(status="running", current_step="respond", loop_iteration=1),
        )
        command_calls: list[tuple[str, int]] = []

        def fake_try_handle(user_input: str, context) -> CommandResult:
            command_calls.append((user_input, context.patch_retry_count))
            if user_input == "/demo-followup":
                return CommandResult(
                    handled=True,
                    user_message="rollback",
                    clear_pending_patch=True,
                    inject_followup="continua con el siguiente paso",
                    followup_progress_message="Ejecutando follow-up automatico.",
                    preserve_patch_retry_count=True,
                    patch_retry_count=1,
                )
            return CommandResult(handled=False)

        with patch.object(self.engine.command_handler, "try_handle", side_effect=fake_try_handle):
            with patch("nexo.core.TaskRouter.route", return_value=route):
                with patch.object(self.engine.response_cycle, "build_retrieval_context", return_value=None):
                    with patch.object(
                        self.engine.response_cycle,
                        "run",
                        return_value=ResponseCycleResult(
                            response="nuevo patch listo",
                            prompt_tokens=0,
                            nodes=("router", "review"),
                            validation=ValidationResult(status="PASS"),
                            pending_patch=pending_patch,
                            pipeline_run=pipeline_run,
                            last_task_state=pipeline_run.task_state,
                            last_model_alias_used="local_fast",
                            model_notice="",
                        ),
                    ):
                        result = self.engine.process("/demo-followup")

        self.assertEqual(result, "nuevo patch listo")
        self.assertEqual(command_calls[0], ("/demo-followup", 0))
        self.assertEqual(command_calls[1], ("continua con el siguiente paso", 1))
        self.assertEqual(self.engine.patch_retry_count, 1)
        self.assertIsNotNone(self.engine.pending_patch)
        self.assertEqual(self.engine.pending_patch.paths, ("example.py",))

    def test_turn_prepass_patch_is_used_only_when_response_cycle_has_no_patch(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="fix_request",
        )
        agentic_patch = PendingPatch(
            changes=(ProposedFileChange(path="agentic.py", content="VALUE = 1\n", language="python"),)
        )
        goal = AgentGoal("fix", "fix", "debug_fix")
        agentic_result = AgentLoopResult(
            goal=goal,
            final_state=AgentRuntimeState(
                goal=goal,
                completed_actions=(AgentAction(name="search_code", args={"query": "fix"}),),
                status="blocked",
            ),
            action_results=(ActionResult("generate_file", "success", "patch", {}),),
            gathered_context="observacion",
            pending_patch=agentic_patch,
            status="blocked",
        )
        pipeline_run = PipelineRun(
            interpretation=PipelineInterpretation(
                raw_query="fix",
                effective_query="fix",
                kind="fix_request",
                target_paths=("example.py",),
                reference_paths=(),
                output_paths=("example.py",),
                expects_patch=True,
            ),
            plan=PipelinePlan(
                steps=("respond",),
                read_targets=("example.py",),
                subtasks=(),
                response_contract="diff",
                should_validate=True,
            ),
            gathered_files=(),
            gathered_context="",
            task_state=TaskRuntimeState(status="running", current_step="respond", loop_iteration=0),
        )

        with patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False):
            with patch("nexo.core.TaskRouter.route", return_value=route):
                with patch.object(self.engine.response_cycle, "build_retrieval_context", return_value=None):
                    with patch.object(self.engine, "_run_agentic_prepass", return_value=agentic_result):
                        with patch.object(
                            self.engine.response_cycle,
                            "run",
                            return_value=ResponseCycleResult(
                                response="respuesta sin patch",
                                prompt_tokens=0,
                                nodes=("router",),
                                validation=ValidationResult(status="PASS"),
                                pending_patch=None,
                                pipeline_run=pipeline_run,
                                last_task_state=pipeline_run.task_state,
                                last_model_alias_used="local_fast",
                                model_notice="",
                            ),
                        ):
                            self.engine.process("fix example.py")

        self.assertIsNotNone(self.engine.pending_patch)
        self.assertEqual(self.engine.pending_patch.paths, ("agentic.py",))
        stored_job = self.engine.agent_runtime.get_job(self.engine.agent_runtime.active_job_id)
        self.assertEqual(stored_job.pending_patch["changes"][0]["path"], "agentic.py")
        self.assertEqual(stored_job.artifacts["persistent_job_bridge"]["pending_patch_source"], "turn_agentic_prepass")
        bridged_actions = stored_job.artifacts["persistent_job_bridge"]["prepass_completed_actions_runtime"]
        self.assertEqual(bridged_actions[0]["action_type"], "retrieve_context")
        self.assertEqual(bridged_actions[0]["bridge_status"], "ok")

    def test_response_cycle_patch_takes_precedence_over_turn_prepass_patch(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="fix_request",
        )
        agentic_patch = PendingPatch(
            changes=(ProposedFileChange(path="agentic.py", content="VALUE = 1\n", language="python"),)
        )
        cycle_patch = PendingPatch(
            changes=(ProposedFileChange(path="cycle.py", content="VALUE = 2\n", language="python"),)
        )
        goal = AgentGoal("fix", "fix", "debug_fix")
        agentic_result = AgentLoopResult(
            goal=goal,
            final_state=AgentRuntimeState(goal=goal, status="blocked"),
            action_results=(ActionResult("generate_file", "success", "patch", {}),),
            gathered_context="observacion",
            pending_patch=agentic_patch,
            status="blocked",
        )
        pipeline_run = PipelineRun(
            interpretation=PipelineInterpretation(
                raw_query="fix",
                effective_query="fix",
                kind="fix_request",
                target_paths=("cycle.py",),
                reference_paths=(),
                output_paths=("cycle.py",),
                expects_patch=True,
            ),
            plan=PipelinePlan(
                steps=("respond",),
                read_targets=("cycle.py",),
                subtasks=(),
                response_contract="diff",
                should_validate=True,
            ),
            gathered_files=(),
            gathered_context="",
            task_state=TaskRuntimeState(status="running", current_step="respond", loop_iteration=0),
        )

        with patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False):
            with patch("nexo.core.TaskRouter.route", return_value=route):
                with patch.object(self.engine.response_cycle, "build_retrieval_context", return_value=None):
                    with patch.object(self.engine, "_run_agentic_prepass", return_value=agentic_result):
                        with patch.object(
                            self.engine.response_cycle,
                            "run",
                            return_value=ResponseCycleResult(
                                response="respuesta con patch",
                                prompt_tokens=0,
                                nodes=("router",),
                                validation=ValidationResult(status="PASS"),
                                pending_patch=cycle_patch,
                                pipeline_run=pipeline_run,
                                last_task_state=pipeline_run.task_state,
                                last_model_alias_used="local_fast",
                                model_notice="",
                            ),
                        ):
                            self.engine.process("fix cycle.py")

        self.assertIsNotNone(self.engine.pending_patch)
        self.assertEqual(self.engine.pending_patch.paths, ("cycle.py",))
        stored_job = self.engine.agent_runtime.get_job(self.engine.agent_runtime.active_job_id)
        self.assertEqual(stored_job.pending_patch["changes"][0]["path"], "cycle.py")
        self.assertTrue(stored_job.artifacts["persistent_job_bridge"]["patch_conflict"])
        self.assertEqual(stored_job.artifacts["persistent_job_bridge"]["pending_patch_source"], "response_cycle")

    def test_generic_followup_resets_patch_retry_count_before_next_turn(self) -> None:
        command_calls: list[tuple[str, int]] = []

        def fake_try_handle(user_input: str, context) -> CommandResult:
            command_calls.append((user_input, context.patch_retry_count))
            if user_input == "Sí, aplicar":
                return CommandResult(
                    handled=True,
                    user_message="followup lanzado",
                    clear_pending_patch=True,
                    inject_followup="continua con otro flujo",
                )
            return CommandResult(handled=True, user_message="ok")

        self.engine.patch_retry_count = 2

        with patch.object(self.engine.command_handler, "try_handle", side_effect=fake_try_handle):
            result = self.engine.process("Sí, aplicar")

        self.assertEqual(result, "ok")
        self.assertEqual(command_calls[0], ("Sí, aplicar", 2))
        self.assertEqual(command_calls[1], ("continua con otro flujo", 0))
        self.assertEqual(self.engine.patch_retry_count, 0)

    def test_model_status_line_delegates_to_model_caller(self) -> None:
        status = self.engine._model_status_line()

        self.assertIsInstance(status, str)
        self.assertIn("local_default", status)
        self.assertIn("local_fast", status)
        self.assertIn("cloud_fallback", status)

    def test_background_tick_returns_dict_with_expected_keys(self) -> None:
        with patch.object(self.engine.agent_runtime, "tick", return_value=None):
            result = self.engine.background_tick()

        self.assertIn("job_id", result)
        self.assertIn("job_status", result)
        self.assertIn("dream_ran", result)
        self.assertIn("dream_status", result)

    def test_background_tick_runs_dream_cycle_when_due(self) -> None:
        from nexo.dream_scheduler import DreamScheduleStatus

        due_status = DreamScheduleStatus(
            due=True,
            reasons=("intervalo de turnos cumplido",),
            last_dream_at="",
            last_dream_turn=0,
            turn_interval=10,
            interval_seconds=14400,
            turns_until_due=0,
            seconds_until_due=0,
        )
        with patch.object(self.engine.agent_runtime, "tick", return_value=None):
            with patch.object(
                self.engine.learning_runtime.dream_scheduler,
                "evaluate",
                return_value=due_status,
            ):
                with patch.object(
                    self.engine.learning_runtime,
                    "maybe_run_dream_cycle",
                    return_value=MagicMock(
                        ran=True,
                        last_dream_turn=5,
                        last_dream_at="2026-01-01T00:00:00",
                        snapshot=MagicMock(profile=self.engine.learning_profile, context=""),
                    ),
                ) as mock_dream:
                    result = self.engine.background_tick()

        mock_dream.assert_called_once()
        self.assertTrue(result["dream_ran"])

    def test_assisted_analysis_routes_through_process_turn(self) -> None:
        from nexo.response_cycle import ResponseCycleResult
        from nexo.validator import ValidationResult

        fake_result = ResponseCycleResult(
            response="analisis completado",
            prompt_tokens=10,
            nodes=("router", "gather", "call_model"),
            validation=ValidationResult(status="PASS"),
            pending_patch=None,
            pipeline_run=None,
            last_task_state=None,
            last_model_alias_used="local_fast",
            model_notice="",
        )
        with patch.object(self.engine.response_cycle, "run", return_value=fake_result):
            with patch.object(self.engine.response_cycle, "build_retrieval_context", return_value=None):
                response = self.engine.process("analiza los riesgos del modulo de autenticacion")

        self.assertIsInstance(response, str)
        self.assertNotEqual(response, "")

    def test_process_forwards_stream_callback_to_response_cycle(self) -> None:
        route = RouteDecision(
            mode_override=None,
            model_alias="local_fast",
            requires_retrieval=True,
            deep_analysis=False,
            deterministic_response=None,
            reason="consulta_general",
        )
        observed_callbacks: list[object] = []
        fake_result = ResponseCycleResult(
            response="analisis completado",
            prompt_tokens=10,
            nodes=("router", "gather", "call_model"),
            validation=ValidationResult(status="PASS"),
            pending_patch=None,
            pipeline_run=None,
            last_task_state=None,
            last_model_alias_used="local_fast",
            model_notice="",
        )

        def fake_run(*args, **kwargs):
            observed_callbacks.append(kwargs.get("stream_callback"))
            return fake_result

        with patch("nexo.core.TaskRouter.route", return_value=route):
            with patch.object(self.engine.response_cycle, "build_retrieval_context", return_value=None):
                with patch.object(self.engine.response_cycle, "run", side_effect=fake_run):
                    response = self.engine.process(
                        "analiza los riesgos del modulo de autenticacion",
                        stream_callback=lambda chunk: None,
                    )

        self.assertEqual(response, "analisis completado")
        self.assertEqual(len(observed_callbacks), 1)
        self.assertTrue(callable(observed_callbacks[0]))

    def test_assisted_analysis_bypasses_mission_controller(self) -> None:
        from nexo.intent_classifier import IntentClassification, IntentKind

        intent = IntentClassification(
            kind=IntentKind.ASSISTED_ANALYSIS,
            confidence=0.95,
            mode_hint="revision",
            reasoning_effort="high",
            requires_tools=True,
        )

        with patch.object(self.engine.intent_classifier, "classify", return_value=intent):
            with patch.object(self.engine.mission_controller, "run", side_effect=AssertionError("no mission")):
                with patch.object(self.engine, "_process_turn", return_value="revision directa") as mocked_turn:
                    response = self.engine.process("revisa el sistema de jobs")

        self.assertEqual(response, "revision directa")
        self.assertEqual(mocked_turn.call_args.kwargs["classified_intent"].kind, IntentKind.ASSISTED_ANALYSIS)

    def test_model_status_line_reports_missing_local_model(self) -> None:
        models_file = self.root / "models.yaml"
        models_file.write_text(
            (
                "local_default:\n"
                "  provider: ollama\n"
                "  model: missing-model:latest\n"
                "local_fast:\n"
                "  provider: ollama\n"
                "  model: llama3.2:latest\n"
                "cloud_fallback:\n"
                "  provider: none\n"
                '  model: ""\n'
            ),
            encoding="utf-8",
        )
        engine = ChatbotEngine._create_for_project(
            Settings(workspace_path=self.root, models_file=models_file),
            self.root,
        )

        with patch.object(engine.client, "list_models", return_value=("llama3.2:latest",)):
            status = engine._model_status_line()

        self.assertIn("local_default=ollama:missing-model:latest [missing]", status)
        self.assertIn("local_fast=ollama:llama3.2:latest [ok]", status)


if __name__ == "__main__":
    unittest.main()
