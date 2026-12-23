"""Helpers del payload Anthropic para el layout `tail` y el prompt caching (Ola D).

La API Messages solo admite `system` al inicio: los mensajes `system` que llegan DESPUES del
historial (resumen, contexto activo y guia del turno del layout `tail`) se pliegan en el siguiente
mensaje user, de modo que el prefijo [system estatico + historial] no cambia entre turnos. Con
`prompt_caching` (opt-in del perfil) se marcan dos puntos de corte `cache_control` efimeros:
fin del system y fin del historial (el mensaje anterior al user final).
"""

from __future__ import annotations

EPHEMERAL: dict[str, str] = {"type": "ephemeral"}


def fold_late_context(
    content: str | list[dict[str, object]],
    late_context: list[str],
    *,
    after_tool_results: bool = False,
) -> str | list[dict[str, object]]:
    """Antepone (o, tras tool_results, pospone) el contexto tardio al contenido de un mensaje user."""
    text = "\n\n".join(part for part in late_context if part)
    late_context.clear()
    if not text:
        return content
    if isinstance(content, str):
        return f"{text}\n\n{content}"
    block: dict[str, object] = {"type": "text", "text": text}
    if after_tool_results:
        # La API exige que los tool_result abran el mensaje user.
        return [*content, block]
    return [block, *content]


def trailing_context_message(late_context: list[str]) -> dict[str, object] | None:
    """Mensaje user para contexto tardio sin un user posterior al que plegarse."""
    text = "\n\n".join(part for part in late_context if part)
    late_context.clear()
    if not text:
        return None
    return {"role": "user", "content": [{"type": "text", "text": text}]}


def system_payload(system_parts: list[str], *, prompt_caching: bool) -> str | list[dict[str, object]] | None:
    """`system` del payload: texto plano o, con caching, un bloque con punto de corte efimero."""
    text = "\n\n".join(part for part in system_parts if part)
    if not text:
        return None
    if not prompt_caching:
        return text
    return [{"type": "text", "text": text, "cache_control": dict(EPHEMERAL)}]


def mark_history_breakpoint(messages: list[dict[str, object]]) -> bool:
    """Marca `cache_control` en el ultimo bloque del mensaje previo al user final (fin del historial)."""
    if len(messages) < 2:
        return False
    target = messages[-2]
    content = target.get("content")
    if isinstance(content, str):
        if not content:
            return False
        target["content"] = [{"type": "text", "text": content, "cache_control": dict(EPHEMERAL)}]
        return True
    if isinstance(content, list) and content and isinstance(content[-1], dict):
        content[-1] = {**content[-1], "cache_control": dict(EPHEMERAL)}
        return True
    return False
