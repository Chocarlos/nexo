from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from nexo.contracts import ActionResult, AgentAction
from nexo.patcher import PatchOperation, PendingPatch, ProposedFileChange, RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.redaction import redact_sensitive_text
from nexo.retrieval import RetrievalEngine
from nexo.shell_runner import SafeShellRunner
from nexo.tool_evidence import ToolEvidenceLedger

MAX_ACTION_OUTPUT_CHARS = 1600


@dataclass
class AgentExecutionContext:
    project_context: ProjectContextManager
    inventory: Any | None = None
    patcher: RepoPatcher | None = None
    shell_runner: SafeShellRunner | None = None
    validator: Any | None = None
    workflow_store: Any | None = None
    operational_memory: Any | None = None
    tool_evidence_ledger: ToolEvidenceLedger | None = None
    max_read_chars: int = 6000
    max_output_chars: int = MAX_ACTION_OUTPUT_CHARS
    job_id: str = ""
    mission_id: str = ""
    evidence_source: str = "turn_prepass"
    tool_registry: Any | None = None


class ActionRegistry:
    def execute(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        registry_result = self._execute_public_filesystem_tool(action, context)
        if registry_result is not None:
            return registry_result
        if action.requires_confirmation:
            return self._record_evidence(
                action,
                context,
                ActionResult(
                    action_name=action.name,
                    status="blocked",
                    output="La accion requiere confirmacion explicita.",
                    artifacts={"requires_confirmation": True, "risk_level": action.risk_level},
                    error="requires_confirmation",
                ),
            )
        handler = getattr(self, f"_execute_{action.name}", None)
        if handler is None:
            return self._record_evidence(
                action,
                context,
                ActionResult(
                    action_name=action.name,
                    status="blocked",
                    output="Accion no registrada.",
                    artifacts={},
                    error="unknown_action",
                ),
            )
        try:
            result = handler(action, context)
        except Exception as exc:
            result = ActionResult(
                action_name=action.name,
                status="failed",
                output="",
                artifacts={},
                error=redact_sensitive_text(str(exc), 600),
            )
        return self._record_evidence(action, context, result)

    @staticmethod
    def _execute_public_filesystem_tool(
        action: AgentAction,
        context: AgentExecutionContext,
    ) -> ActionResult | None:
        from nexo.agent_action_filesystem import REGISTRY_RUNTIME_ACTIONS

        registry = context.tool_registry
        if registry is None or action.name not in REGISTRY_RUNTIME_ACTIONS:
            return None
        tool_result = registry.execute(
            action.name,
            _source=context.evidence_source,
            _job_id=context.job_id,
            _mission_id=context.mission_id,
            **action.args,
        )
        status = (
            "success"
            if bool(getattr(tool_result, "ok", False))
            else ("blocked" if str(getattr(tool_result, "status", "")) == "blocked" else "failed")
        )
        artifacts = dict(getattr(tool_result, "artifacts", {}) or {})
        if bool(getattr(tool_result, "requires_approval", False)):
            artifacts.setdefault("requires_confirmation", True)
        return ActionResult(
            action_name=action.name,
            status=status,
            output=str(getattr(tool_result, "output", "") or ""),
            artifacts=artifacts,
            error=(
                ""
                if status == "success"
                else str(getattr(tool_result, "blocked_reason", "") or getattr(tool_result, "status", "failed"))
            ),
        )

    @staticmethod
    def _record_evidence(
        action: AgentAction,
        context: AgentExecutionContext,
        result: ActionResult,
    ) -> ActionResult:
        if context.tool_evidence_ledger is None:
            return result
        record = context.tool_evidence_ledger.record_tool_result(
            tool_name=action.name,
            action_type=action.name,
            input_payload=action.args,
            result=result,
            workspace=context.project_context.profile.root_path,
            source=context.evidence_source,
            job_id=context.job_id,
            mission_id=context.mission_id,
        )
        artifacts = dict(result.artifacts)
        artifacts.setdefault("tool_evidence_id", record.evidence_id)
        return replace(result, artifacts=artifacts)

    def _execute_read_file(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        raw_path = str(action.args.get("path", ""))
        target, content = context.project_context.read_text_file(raw_path, max_chars=context.max_read_chars)
        rel_path = _relative_to_project(context.project_context, target)
        return _success(
            action,
            f"Archivo leido: {rel_path}\n{_safe_excerpt(content, context.max_output_chars)}",
            {"path": rel_path},
        )

    def _execute_list_directory(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        raw_path = str(action.args.get("path", "")) or None
        base, entries = context.project_context.list_entries(raw_path)
        return _success(
            action,
            "\n".join(entries[:80]),
            {"path": _relative_to_project(context.project_context, base), "entries": entries[:80]},
        )

    def _execute_search_code(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        if context.inventory is None:
            return _skipped(action, "Inventario no disponible para search_code.")
        query = str(action.args.get("query", ""))
        package = RetrievalEngine(context.inventory).assemble(
            query=query,
            mode=str(action.args.get("mode", "programacion") or "programacion"),
            active_context="",
            max_chunks=int(action.args.get("max_chunks", 6) or 6),
            max_chars=min(context.max_output_chars, 2400),
            max_tokens=1200,
        )
        return _success(
            action,
            _safe_excerpt(package.assembled_context, context.max_output_chars),
            {"selected_paths": list(package.selected_paths), "approx_tokens": package.approx_tokens},
        )

    def _execute_inspect_inventory(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        if context.inventory is None or not hasattr(context.inventory, "build_inventory_report"):
            return _skipped(action, "Inventario no disponible para inspect_inventory.")
        report = context.inventory.build_inventory_report()
        return _success(action, _safe_excerpt(report, context.max_output_chars), {"inventory_report": report[:2400]})

    def _execute_resolve_target(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        candidates = _candidate_paths(context.inventory, str(action.args.get("query", "")))
        return _success(action, "\n".join(candidates) or "Sin candidatos.", {"paths": candidates})

    def _execute_read_dependencies(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        path = str(action.args.get("path", ""))
        entry = _entry_for(context.inventory, path)
        dependencies = list(getattr(entry, "dependencies", []) or []) if entry else []
        return _success(
            action,
            "\n".join(dependencies) or "Sin dependencias detectadas.",
            {"path": path, "dependencies": dependencies},
        )

    def _execute_read_related_tests(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        path = str(action.args.get("path", ""))
        tests = _related_tests(context.inventory, path)
        return _success(action, "\n".join(tests) or "Sin tests relacionados detectados.", {"paths": tests})

    def _execute_inspect_recent_failures(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        memory = context.operational_memory
        if memory is None or not hasattr(memory, "render_failures"):
            return _skipped(action, "Operational memory no disponible para inspect_recent_failures.")
        rendered = memory.render_failures(limit=int(action.args.get("limit", 6) or 6))
        return _success(action, rendered, {"recent_failures": rendered})

    def _execute_consult_operational_memory(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        memory = context.operational_memory
        if memory is None or not hasattr(memory, "snapshot"):
            return _skipped(action, "Operational memory no disponible para consult_operational_memory.")
        snapshot = memory.snapshot()
        preferences = getattr(snapshot, "preferences", None)
        lines: list[str] = []
        if preferences:
            if getattr(preferences, "preferred_effort", ""):
                lines.append(f"preferred_effort={preferences.preferred_effort}")
            if getattr(preferences, "preferred_model_alias", ""):
                lines.append(f"preferred_model_alias={preferences.preferred_model_alias}")
            if getattr(preferences, "preferred_validation_depth", ""):
                lines.append(f"preferred_validation_depth={preferences.preferred_validation_depth}")
            if getattr(preferences, "preferred_context_windows", ()):
                lines.append("preferred_context_windows=" + ", ".join(preferences.preferred_context_windows[:6]))
        if not lines:
            lines.append("Sin preferencias operativas persistidas.")
        return _success(action, "\n".join(lines), {"preferences": lines})

    def _execute_analyze_failure(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        query = str(action.args.get("query", "") or action.args.get("trace", ""))
        summary = "Analisis preliminar: revisar archivos candidatos, dependencias y tests antes de proponer patch."
        if "traceback" in query.lower() or "error" in query.lower():
            summary = "Analisis preliminar: la solicitud contiene senal de error; priorizar stack trace, archivo objetivo y test relacionado."
        return _success(action, summary, {"query_excerpt": _safe_excerpt(query, 600)})

    def _execute_analyze_structure(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        if context.inventory and hasattr(context.inventory, "build_inventory_report"):
            report = context.inventory.build_inventory_report()
        else:
            report = context.project_context.build_project_overview()
        return _success(action, _safe_excerpt(report, context.max_output_chars), {})

    def _execute_inspect_project_structure(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        return self._execute_analyze_structure(action, context)

    def _execute_read_reference_files(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        paths = [str(item) for item in action.args.get("paths", []) or [] if str(item)]
        excerpts: list[str] = []
        for path in paths[:4]:
            try:
                target, content = context.project_context.read_text_file(path, max_chars=1600)
            except Exception as exc:
                excerpts.append(f"{path}: {redact_sensitive_text(str(exc), 600)}")
                continue
            excerpts.append(f"{_relative_to_project(context.project_context, target)}\n{_safe_excerpt(content, 900)}")
        return _success(action, "\n\n".join(excerpts) or "Sin referencias explicitas.", {"paths": paths[:4]})

    def _execute_infer_conventions(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        overview = context.project_context.build_project_overview(max_files=120)
        conventions = [
            "mantener estilo y estructura de carpetas existentes",
            "usar imports locales compatibles",
            "agregar tests directos si se crea modulo nuevo",
        ]
        return _success(action, "\n".join(conventions), {"overview": _safe_excerpt(overview, 1000)})

    def _execute_evaluate_progress(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        return _success(
            action, "Progreso evaluado; continuar con validacion o respuesta final.", {"goal_met_hint": True}
        )

    def _execute_propose_patch(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        pending_patch = _pending_patch_from_action(action, context)
        if pending_patch is None:
            return _skipped(action, "No hay contenido suficiente para preparar PendingPatch.")
        artifacts = {"pending_patch": pending_patch.to_dict(), "paths": list(pending_patch.paths)}
        return _success(action, "PendingPatch preparado; no se aplico al disco.", artifacts)

    def _execute_generate_file(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        path = str(action.args.get("path", ""))
        content = str(action.args.get("content", ""))
        if not path or not content:
            return _skipped(action, "generate_file requiere path y content para crear PendingPatch.")
        change = ProposedFileChange(
            path=path,
            content=content,
            language=Path(path).suffix.lower().lstrip(".") or "text",
            operation=PatchOperation.CREATE,
            reason=str(action.reason or "archivo generado por agente"),
        )
        patch = PendingPatch(
            changes=(change,), source_excerpt=_safe_excerpt(content, 800), origin_request=action.reason
        )
        return _success(
            action,
            "PendingPatch de archivo generado preparado; no se escribio al disco.",
            {"pending_patch": patch.to_dict()},
        )

    def _execute_prepare_diff(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        pending_patch = _pending_patch_from_action(action, context)
        if pending_patch is None:
            return _skipped(action, "prepare_diff requiere pending_patch, changes o response_text.")
        if context.patcher is None:
            return _success(action, "PendingPatch listo para preview.", {"pending_patch": pending_patch.to_dict()})
        preview = context.patcher.preview(pending_patch, max_chars=context.max_output_chars)
        return _success(action, preview, {"pending_patch": pending_patch.to_dict()})

    def _execute_validate_response(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        response = str(action.args.get("response", ""))
        if context.validator is None or not response:
            return _skipped(action, "Validator no disponible o respuesta vacia.")
        result = context.validator.validate(
            user_input=str(action.args.get("user_input", "")),
            response=response,
            effective_mode=str(action.args.get("mode", "programacion")),
            route_reason=str(action.args.get("route_reason", "")),
            retrieval_paths=tuple(str(item) for item in action.args.get("retrieval_paths", []) or []),
        )
        return _success(
            action,
            result.status,
            {"validation": result.to_dict() if hasattr(result, "to_dict") else {"status": result.status}},
        )

    def _execute_validate_patch(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        pending_patch = _pending_patch_from_action(action, context)
        if pending_patch is None:
            return _skipped(action, "No hay PendingPatch para validar.")
        return _success(
            action,
            "Patch preview validado estructuralmente; pendiente de confirmacion para aplicar.",
            {"paths": list(pending_patch.paths)},
        )

    def _execute_validate_generated_code(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        return _success(action, "Codigo generado queda sujeto a post-patch verifier tras aplicacion confirmada.", {})

    def _execute_run_relevant_tests(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        if context.shell_runner is None:
            return _skipped(action, "Shell runner no disponible.")
        pending = context.shell_runner.prepare_internal_test_action()
        if pending is None:
            return _skipped(action, "No existe carpeta tests/ para ejecutar.")
        if pending.requires_confirmation:
            return ActionResult(
                action_name=action.name,
                status="blocked",
                output="La politica de shell exige confirmacion para tests.",
                artifacts={"risk_class": pending.risk_class, "confirmation_policy": pending.confirmation_policy},
                error="tests_require_confirmation",
            )
        result = context.shell_runner.execute(pending)
        output = result.render(context.max_output_chars)
        status = "success" if result.returncode == 0 else "failed"
        return ActionResult(
            action_name=action.name,
            status=status,
            output=_safe_excerpt(output, context.max_output_chars),
            artifacts={"returncode": result.returncode, "command": result.command_text},
            error="" if result.returncode == 0 else "tests_failed",
        )

    def _execute_decide_next_action(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        return _success(action, "Decision delegada al AgentLoop.", {})

    def _execute_replan(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        return ActionResult(
            action_name=action.name, status="skipped", output="Replan solicitado.", artifacts={"replan": True}
        )

    def _execute_stop(self, action: AgentAction, context: AgentExecutionContext) -> ActionResult:
        return _success(action, "Stop solicitado por plan.", {"stop": True})

    _execute_select_relevant_files = _execute_resolve_target
    _execute_analyze_risks = _execute_analyze_failure
    _execute_suggest_tests = _execute_read_related_tests


def _pending_patch_from_action(action: AgentAction, context: AgentExecutionContext) -> PendingPatch | None:
    raw_patch = action.args.get("pending_patch")
    if isinstance(raw_patch, dict):
        return PendingPatch.from_dict(raw_patch)
    response_text = str(action.args.get("response_text", ""))
    if response_text.strip() and context.patcher is not None:
        return context.patcher.extract(response_text)
    raw_changes = action.args.get("changes", [])
    if not isinstance(raw_changes, list) or not raw_changes:
        return None
    changes: list[ProposedFileChange] = []
    for item in raw_changes:
        if not isinstance(item, dict):
            continue
        try:
            change = ProposedFileChange.from_dict(item)
        except ValueError:
            continue
        if not change.path.strip():
            continue
        changes.append(change)
    if not changes:
        return None
    return PendingPatch(
        changes=tuple(changes),
        source_excerpt=_safe_excerpt(json.dumps(raw_changes, ensure_ascii=False), 1000),
        origin_request=action.reason,
    )


def _candidate_paths(inventory: Any | None, query: str) -> list[str]:
    if inventory is None:
        return []
    try:
        snapshot = inventory.refresh()
    except Exception:
        snapshot = getattr(inventory, "snapshot", None)
    files = list(getattr(snapshot, "files", []) or [])
    lowered_terms = [part for part in re.split(r"\W+", query.lower()) if len(part) >= 3]
    scored: list[tuple[int, str]] = []
    for entry in files:
        path = str(getattr(entry, "path", ""))
        haystack = " ".join(
            [
                path.lower(),
                str(getattr(entry, "summary", "")).lower(),
                " ".join(getattr(entry, "keywords", []) or []).lower(),
            ]
        )
        score = sum(1 for term in lowered_terms if term in haystack)
        if score > 0:
            scored.append((score, path))
    return [path for _, path in sorted(scored, key=lambda item: (-item[0], item[1]))[:8]]


def _entry_for(inventory: Any | None, path: str):
    if inventory is None or not path:
        return None
    try:
        by_path = inventory.refresh().by_path()
    except Exception:
        by_path = getattr(getattr(inventory, "snapshot", None), "by_path", lambda: {})()
    return by_path.get(path.replace("\\", "/")) or by_path.get(path)


def _related_tests(inventory: Any | None, path: str) -> list[str]:
    if inventory is None:
        return []
    try:
        snapshot = inventory.refresh()
    except Exception:
        snapshot = getattr(inventory, "snapshot", None)
    tests = [str(item) for item in getattr(snapshot, "tests", []) or []]
    if not path:
        return tests[:8]
    stem = Path(path).stem.lower().replace("test_", "")
    return [item for item in tests if stem and stem in Path(item).stem.lower()][:8] or tests[:4]


def _relative_to_project(project_context: ProjectContextManager, path: Path) -> str:
    try:
        return path.resolve().relative_to(project_context.root_path).as_posix()
    except ValueError:
        return str(path)


def _success(action: AgentAction, output: str, artifacts: dict[str, object]) -> ActionResult:
    return ActionResult(
        action_name=action.name,
        status="success",
        output=_safe_excerpt(output, MAX_ACTION_OUTPUT_CHARS),
        artifacts=artifacts,
    )


def _skipped(action: AgentAction, output: str) -> ActionResult:
    return ActionResult(action_name=action.name, status="skipped", output=output, artifacts={})


def _safe_excerpt(text: str, max_chars: int) -> str:
    return redact_sensitive_text(text, max_chars)
