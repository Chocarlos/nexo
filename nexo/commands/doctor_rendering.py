from __future__ import annotations

import json
from collections.abc import Callable

from nexo.commands.base import CommandContext, CommandResult
from nexo.doctor import DoctorRunner


def graph_snapshot(context: CommandContext) -> dict[str, object] | None:
    """Snapshot sanitizado del code graph para /doctor (stats(), nunca contenido)."""
    graph = getattr(getattr(context, "patcher", None), "code_graph", None)
    if graph is None:
        return None
    try:
        snapshot = graph.stats()
    except Exception:  # noqa: BLE001 - el grafo nunca rompe el doctor
        return None
    return snapshot if isinstance(snapshot, dict) else None


def handle_doctor_command(
    context: CommandContext,
    normalized: str,
    *,
    ollama_status: Callable[[], str],
    doctor_model_backend_lines: Callable[[CommandContext], list[str]],
    cloud_status: Callable[[], str],
    dream_status_summary: Callable[[dict[str, object] | None], str],
    plugin_status: Callable[[tuple[str, ...]], str],
) -> CommandResult:
    report = DoctorRunner(
        workspace=context.project_context.profile.root_path,
        data_dir=context.project_context.profile.data_dir,
        model_registry=context.model_registry,
        provider_registry=context.provider_registry,
        selection_snapshot=(context.model_runtime if isinstance(context.model_runtime, dict) else {}),
        tool_registry=getattr(context, "tool_registry", None),
        tool_evidence_ledger=getattr(context, "tool_evidence_ledger", None),
        graph_snapshot=graph_snapshot(context),
        conversation_scope=getattr(context, "conversation_scope", None),
    ).run()
    if "--json" in normalized.split():
        rendered = json.dumps(report.to_dict(), ensure_ascii=False, indent=2)
        return CommandResult(
            handled=True,
            user_message=rendered,
            memory_note="Se ejecuto el diagnostico local del entorno en JSON.",
            context_note=rendered,
        )
    rendered = "\n".join(
        [
            report.render(),
            "",
            "Contexto Nexo",
            f"- Proyecto: {context.project_context.profile.project_name}",
            f"- Modo interno actual: {context.current_mode}",
            f"- Ollama: {ollama_status()}",
            f"- Modelo configurado: {context.model_status or 'sin diagnostico'}",
            *doctor_model_backend_lines(context),
            f"- Cloud fallback: {cloud_status()}",
            f"- Plugins: {plugin_status(context.command_plugin_diagnostics)}",
            f"- Embeddings: {context.embedding_status or 'sin diagnostico'}",
            f"- Auto Dream: {dream_status_summary(context.dream_status)}",
            f"- Archivo de actividad: {context.project_context.profile.log_file}",
        ]
    )
    return CommandResult(
        handled=True,
        user_message=rendered,
        memory_note="Se ejecuto el diagnostico local del entorno.",
        context_note=rendered,
    )
