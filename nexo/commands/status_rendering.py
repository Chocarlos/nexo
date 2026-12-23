from __future__ import annotations

from typing import Any

from nexo.blocked_help import blocked_help_text
from nexo.commands.base import CommandContext, CommandResult


def handle_tool_status(context: CommandContext) -> CommandResult:
    tool_registry = getattr(context, "tool_registry", None)
    tool_evidence_ledger = getattr(context, "tool_evidence_ledger", None)
    registered = [spec.name for spec in tool_registry.specs] if tool_registry else []
    summary = tool_evidence_ledger.summarize(registered_tools=registered) if tool_evidence_ledger else None
    lines = ["Tool status"]
    lines.append(f"- Registradas: {len(registered)}" if registered else "- Registradas: no disponible")
    if registered and tool_registry is not None:
        lines.append("- Tools: " + ", ".join(registered[:16]))
        external = [
            spec.name for spec in tool_registry.specs if getattr(spec, "audit_label", "").startswith("mcp_external:")
        ]
        if external:
            lines.append("- MCP externas (aprobacion host): " + ", ".join(external[:32]))
    if summary is None:
        lines.append("- Usadas recientemente: sin ledger")
    else:
        lines.append("- Usadas recientemente: " + (", ".join(summary.used_tools[-12:]) or "ninguna"))
        if summary.last_success:
            lines.append(
                f"- Ultima tool OK: {summary.last_success.tool_name} "
                f"{summary.last_success.affected_path or ''} -> {summary.last_success.status}"
            )
        if summary.last_failure:
            lines.append(
                f"- Ultima tool fallida: {summary.last_failure.tool_name} "
                f"{summary.last_failure.affected_path or ''} -> {summary.last_failure.status}"
            )
        if summary.last_response_evidence_ok is not None:
            lines.append(
                "- Ultima respuesta con evidencia suficiente: " + ("si" if summary.last_response_evidence_ok else "no")
            )
    rendered = "\n".join(lines)
    return CommandResult(
        handled=True,
        user_message=rendered,
        memory_note="Se consulto el estado real de tools y evidencia.",
        context_note=rendered,
    )


def operational_status_inline(context: CommandContext) -> str:
    filesystem_ok = (
        context.project_context.profile.root_path.exists() and context.project_context.profile.root_path.is_dir()
    )
    tool_registry = getattr(context, "tool_registry", None)
    tool_evidence_ledger = getattr(context, "tool_evidence_ledger", None)
    registered = [spec.name for spec in tool_registry.specs] if tool_registry else []
    summary = tool_evidence_ledger.summarize(registered_tools=registered, limit=40) if tool_evidence_ledger else None
    parts = [
        f"Filesystem: {'OK' if filesystem_ok else 'ERROR'}",
        f"Tools: {'OK' if registered else 'ERROR'} ({len(registered)} registradas)",
    ]
    if summary and summary.last_success:
        parts.append(
            f"Ultima tool: {summary.last_success.tool_name} "
            f"{summary.last_success.affected_path or ''} -> {summary.last_success.status}"
        )
    else:
        parts.append("Ultima tool: ninguna registrada")
    if summary and summary.last_failure:
        parts.append(
            f"Ultima tool fallida: {summary.last_failure.tool_name} "
            f"{summary.last_failure.affected_path or ''} -> {summary.last_failure.status}"
        )
    if summary and summary.last_response_evidence_ok is not None:
        parts.append(
            "Ultima respuesta con evidencia suficiente: " + ("si" if summary.last_response_evidence_ok else "no")
        )
    return " | ".join(parts)


def project_effort_default(context: CommandContext) -> str:
    memory = getattr(context, "operational_memory", None)
    if not memory:
        return ""
    try:
        return str(memory.snapshot().preferences.preferred_effort or "")
    except Exception:
        return ""


def global_effort_default(context: CommandContext) -> str:
    manager = getattr(context, "user_config_manager", None)
    if not manager:
        return ""
    try:
        return str(manager.snapshot().preferences.default_reasoning_effort or "")
    except Exception:
        return ""


def render_runtime_operator_panel(snapshot) -> list[str]:
    if not snapshot or not getattr(snapshot, "active_job_id", ""):
        return []
    lines = [
        f"- Mision activa: {snapshot.active_job_id[:12]} | estado={snapshot.active_status or 'desconocido'} | modo={snapshot.active_mode or 'n/a'} | progreso={snapshot.progress_percent}%",
    ]
    if snapshot.active_objective:
        lines.append(f"- Objetivo: {snapshot.active_objective[:140]}")
    plan = list(getattr(snapshot, "active_plan", ()) or ())
    if plan:
        lines.append("- Plan: " + " -> ".join(str(item)[:50] for item in plan[:4]))
    todos = list(getattr(snapshot, "mission_todos", ()) or ())
    if todos:
        rendered = []
        for todo in todos[:7]:
            if isinstance(todo, dict):
                rendered.append(f"{todo.get('status', 'pending')}:{todo.get('title', '')}")
        if rendered:
            lines.append("- Progreso: " + " | ".join(rendered))
    if snapshot.next_action or snapshot.last_event:
        lines.append(
            f"- Ultima/proxima accion: {snapshot.last_event or 'sin evento'} | next={snapshot.next_action or 'evaluar'}"
        )
    if snapshot.files_read:
        lines.append("- Archivos leidos: " + ", ".join(snapshot.files_read[:4]))
    if snapshot.files_modified:
        lines.append("- Archivos modificados: " + ", ".join(snapshot.files_modified[:4]))
    if snapshot.tests_run:
        lines.append("- Tests: " + "; ".join(snapshot.tests_run[:2]))
    if snapshot.validation_status:
        lines.append(f"- Validacion: {snapshot.validation_status}")
    if snapshot.risk_summary:
        lines.append(f"- Riesgos: {snapshot.risk_summary}")
    blocked_reason = str(getattr(snapshot, "blocked_reason", "") or "")
    if blocked_reason:
        lines.append(f"- Bloqueo: {blocked_reason[:160]}")
        if help_text := blocked_help_text(blocked_reason):
            lines.append(f"  {help_text}")
    lines.append(f"- Aprobaciones pendientes: {snapshot.pending_approvals_count}")
    if snapshot.artifacts_path:
        lines.append(f"- Artifacts/job: {snapshot.artifacts_path}")
    if getattr(snapshot, "dashboard_url_hint", ""):
        lines.append(
            f"- Dashboard (hint, puerto por defecto): {snapshot.dashboard_url_hint} (si la API local esta activa)"
        )
    return lines


def handle_dream_status(context: CommandContext) -> CommandResult:
    status: dict[str, object] = context.dream_status or {}
    due = "si" if status.get("due") else "no"
    reasons_raw: Any = status.get("reasons", []) or []
    reasons = ", ".join(str(item) for item in reasons_raw) or "ninguno"
    seconds_until_due = status.get("seconds_until_due")
    seconds_text = "n/a" if seconds_until_due is None else f"{seconds_until_due}s"
    rendered = "\n".join(
        [
            "Estado Auto Dream",
            f"- Due ahora: {due}",
            f"- Motivos: {reasons}",
            f"- Ultimo dream: {status.get('last_dream_at') or 'nunca'}",
            f"- Ultimo turno consolidado: {status.get('last_dream_turn', 0)}",
            f"- Intervalo de turnos: {status.get('turn_interval', 0)}",
            f"- Intervalo autonomo: {status.get('interval_seconds', 0)}s",
            f"- Turnos hasta el siguiente: {status.get('turns_until_due', 0)}",
            f"- Tiempo hasta el siguiente: {seconds_text}",
            f"- Dream file: {status.get('dream_file', '')}",
            f"- Meta reflection: {status.get('meta_reflection_file', '')}",
        ]
    )
    return CommandResult(
        handled=True,
        user_message=rendered,
        memory_note="Se consulto el estado del scheduler Auto Dream.",
        context_note=rendered,
    )


def dream_status_summary(status: dict[str, object] | None) -> str:
    if not status:
        return "sin diagnostico"
    reasons_raw: Any = status.get("reasons", []) or []
    reasons = ", ".join(str(item) for item in reasons_raw)
    return f"due={'si' if status.get('due') else 'no'}; motivos={reasons or 'ninguno'}"
