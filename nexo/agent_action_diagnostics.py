from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nexo.agent_actions import ActionExecutionResult, ActionExecutor, AgentAction
    from nexo.test_diagnosis import TestFailureReport


def execute_diagnose_test_failure(executor: ActionExecutor, action: AgentAction) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult
    from nexo.test_diagnosis import diagnose_test_output

    raw_stdout = action.args.get("stdout")
    raw_returncode = action.args.get("returncode")
    if raw_stdout is not None or raw_returncode is not None:
        try:
            returncode = int(raw_returncode) if raw_returncode is not None else 1
        except (TypeError, ValueError):
            returncode = 1
        report = diagnose_test_output(
            stdout=str(raw_stdout or ""),
            stderr=str(action.args.get("stderr", "") or ""),
            command=str(action.args.get("command", "") or ""),
            returncode=returncode,
        )
        return diagnosis_result(executor, action, report, ran=False)

    if executor.shell_runner is None:
        raise ValueError("Shell runner no disponible.")
    explicit_command = str(action.args.get("command", "")).strip()
    pending = executor._resolve_test_pending(explicit_command)
    if pending is None:
        completed = action.with_status(
            "completed",
            result={"status": "SKIP", "diagnosis_outcome": "skipped", "detail": "No existe tests/."},
        )
        return ActionExecutionResult(completed, "No hay suite de tests local para diagnosticar (SKIP).")
    requires_grant = pending.requires_confirmation or str(pending.confirmation_policy or "").strip() not in {
        "",
        "auto_approve",
    }
    if requires_grant:
        completed = action.with_status(
            "completed",
            result={
                "status": "NEEDS_OUTPUT",
                "diagnosis_outcome": "unknown",
                "detail": "Pasa stdout/returncode del run_tests previo para diagnosticar sin reejecutar.",
            },
        )
        return ActionExecutionResult(
            completed,
            "Diagnostico requiere la salida del run_tests previo (comando no auto-aprobable).",
        )
    try:
        result = executor.shell_runner.execute(pending)
    except subprocess.TimeoutExpired:
        timed = action.with_status(
            "failed",
            result={"diagnosis_outcome": "unknown", "timed_out": True},
        )
        return ActionExecutionResult(timed, "Diagnostico abortado por timeout.", blocked_reason="tests_timeout")
    report = diagnose_test_output(
        stdout=result.stdout,
        stderr=result.stderr,
        command=result.command_text,
        returncode=result.returncode,
    )
    return diagnosis_result(executor, action, report, ran=True)


def diagnosis_result(
    executor: ActionExecutor,
    action: AgentAction,
    report: TestFailureReport,
    *,
    ran: bool,
) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    completed = action.with_status(
        "completed",
        result={
            "diagnosis": report.to_dict(),
            "diagnosis_outcome": report.outcome,
            "summary": report.render(executor.max_output_chars),
            "ran_tests": ran,
            "returncode": report.returncode,
        },
    )
    return ActionExecutionResult(completed, report.render(600))


def lsp_target_paths(action: AgentAction) -> list[str]:
    paths: list[str] = []
    raw_paths = action.args.get("paths")
    if isinstance(raw_paths, (list, tuple)):
        paths.extend(str(p).strip() for p in raw_paths if str(p).strip())
    single = str(action.args.get("path", "") or "").strip()
    if single:
        paths.append(single)
    return list(dict.fromkeys(paths))


def execute_run_lsp_check(executor: ActionExecutor, action: AgentAction) -> ActionExecutionResult:
    from nexo.agent_actions import ActionExecutionResult

    if executor.lsp_manager is None:
        completed = action.with_status(
            "completed",
            result={
                "lsp_available": False,
                "diagnostics": [],
                "error_count": 0,
                "fallback_reason": "lsp_manager no configurado en este runtime",
            },
        )
        return ActionExecutionResult(completed, "LSP no disponible (sin lsp_manager); diagnostico omitido.")

    paths = executor._lsp_target_paths(action)
    if not paths:
        completed = action.with_status(
            "completed",
            result={
                "lsp_available": False,
                "diagnostics": [],
                "error_count": 0,
                "fallback_reason": "sin archivos objetivo (path/paths)",
            },
        )
        return ActionExecutionResult(completed, "run_lsp_check sin archivos objetivo (SKIP).")

    all_diagnostics: list[dict[str, object]] = []
    available = False
    reasons: list[str] = []
    for path in paths:
        query = executor.lsp_manager.get_diagnostics(path)
        if query.available:
            available = True
            for item in query.payload:
                all_diagnostics.append(item.to_dict() if hasattr(item, "to_dict") else dict(item))
        elif query.fallback_reason:
            reasons.append(str(query.fallback_reason))

    error_count = sum(1 for d in all_diagnostics if str(d.get("severity")) == "error")
    warning_count = sum(1 for d in all_diagnostics if str(d.get("severity")) == "warning")
    completed = action.with_status(
        "completed",
        result={
            "lsp_available": available,
            "diagnostics": all_diagnostics[:200],
            "error_count": error_count,
            "warning_count": warning_count,
            "checked_paths": list(paths),
            "fallback_reason": "" if available else (reasons[0] if reasons else "lsp no disponible"),
        },
    )
    if not available:
        reason = reasons[0] if reasons else "sin servidor LSP"
        return ActionExecutionResult(
            completed,
            f"LSP no disponible ({reason}); diagnostico omitido honestamente.",
        )
    return ActionExecutionResult(
        completed,
        f"LSP: {error_count} error(es), {warning_count} warning(s), "
        f"{len(all_diagnostics)} diagnostico(s) en {len(paths)} archivo(s).",
    )
