"""`/compact [foco]`: compactacion semantica de la conversacion (Ola D)."""

from __future__ import annotations

from nexo.commands.base import CommandContext, CommandResult
from nexo.compaction import (
    CompactionError,
    anchor_evidence_in_summary,
    build_compaction_messages,
    collect_modified_paths,
    collect_read_paths,
    parse_compaction,
)
from nexo.redaction import redact_sensitive_text

COMPACT_MODEL_ALIAS = "local_fast"
# Cola viva (#0229): los ultimos 2 pares usuario/asistente quedan literales.
COMPACT_KEEP_RECENT = 4


def handle_compact_command(raw: str, context: CommandContext) -> CommandResult:
    """Resume la conversacion con `local_fast` y reemplaza el resumen rodante.

    No toca el transcript visible (solo lo que el modelo ve en el siguiente turno). Si el modelo falla
    o devuelve un formato invalido NO se altera nada: el trim automatico sigue como fallback. Los
    ultimos COMPACT_KEEP_RECENT mensajes quedan literales (cola viva) y la seccion ARCHIVOS se ancla
    con las rutas reales del ledger y del patcher (#0229).
    """
    if context.memory_snapshot is None or context.model_caller is None:
        return CommandResult(handled=True, user_message="/compact no esta disponible en esta sesion.")
    messages, summary = context.memory_snapshot()
    if not messages and not summary.strip():
        return CommandResult(handled=True, user_message="No hay conversacion que compactar.")
    focus = raw.strip()[len("/compact") :].strip()
    prompt = build_compaction_messages(
        messages,
        summary,
        summary_max_chars=context.summary_max_chars,
        focus=focus,
    )
    try:
        result = context.model_caller.call_model(
            prompt,
            COMPACT_MODEL_ALIAS,
            task_reason="compact",
            notify_on_fallback=False,
        )
        compacted = parse_compaction(str(result.response), max_chars=context.summary_max_chars)
    except CompactionError as exc:
        return CommandResult(
            handled=True,
            user_message=f"No se compacto la conversacion: {exc}. Puedes reintentar o seguir; no se cambio nada.",
        )
    except Exception as exc:  # noqa: BLE001 - cualquier fallo del modelo deja la conversacion intacta
        detail = redact_sensitive_text(str(exc))[:200]
        return CommandResult(
            handled=True,
            user_message=(
                f"No se compacto la conversacion: el modelo local no respondio ({exc.__class__.__name__}"
                f"{': ' + detail if detail else ''}). No se cambio nada."
            ),
        )
    compacted = anchor_evidence_in_summary(
        compacted,
        read_paths=collect_read_paths(getattr(context, "tool_evidence_ledger", None)),
        modified_paths=collect_modified_paths(getattr(context, "patcher", None)),
        max_chars=context.summary_max_chars,
    )
    kept = min(COMPACT_KEEP_RECENT, len(messages))
    return CommandResult(
        handled=True,
        user_message=(
            f"Conversacion compactada: {len(messages) - kept} mensaje(s) al resumen; se resumen los "
            f"{len(messages)} mensaje(s) en {len(compacted)} caracteres "
            f"(objetivo, archivos, decisiones y errores pendientes, con las "
            f"rutas reales del registro); se conservan literales los {kept} mensaje(s) mas recientes."
        ),
        memory_note="Se compacto la conversacion en un resumen estructurado.",
        compact_summary=compacted,
        compact_keep_recent=COMPACT_KEEP_RECENT,
    )
