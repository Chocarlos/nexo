from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from nexo.agent_actions import load_json_payload
from nexo.redaction import redact_sensitive_text


@dataclass(frozen=True)
class JsonModelResult:
    payload: object | None
    raw_response: str
    errors: tuple[str, ...]
    estimated_tokens: int
    attempts: int


def call_json_model_with_retries(
    *,
    model_caller,
    messages: list,
    model_alias: str,
    task_reason: str,
    max_retries: int = 2,
    validate_payload: Callable[[object], None] | None = None,
) -> JsonModelResult:
    """Llama al modelo exigiendo JSON parseable, con reintentos de reparacion.

    ``messages`` acepta la union ``ModelMessageInput`` (dicts legacy u objetos
    ``ModelMessage`` tipados, p.ej. la conversacion completa del mini-loop de
    subagentes); ``call_model`` normaliza ambos. El hilo de reparacion anade
    el turno fallido del assistant y un user pidiendo el bloque ```json```.
    Un validador opcional puede rechazar el esquema con ValueError usando el
    mismo presupuesto de reintentos que los errores de sintaxis.
    """
    current_messages = list(messages)
    all_errors: list[str] = []
    raw_response = ""
    estimated_tokens = 0
    attempts = max(1, int(max_retries) + 1)
    for attempt in range(attempts):
        raw_result = model_caller.call_model(
            current_messages,
            model_alias,
            task_reason=task_reason,
            notify_on_fallback=False,
        )
        raw_response = redact_sensitive_text(getattr(raw_result, "response", raw_result), 6000)
        estimated_tokens += estimate_tokens_for_messages(current_messages) + estimate_tokens(raw_response)
        try:
            payload = load_json_payload(raw_response)
            if validate_payload is not None:
                validate_payload(payload)
            return JsonModelResult(
                payload=payload,
                raw_response=raw_response,
                errors=tuple(all_errors),
                estimated_tokens=estimated_tokens,
                attempts=attempt + 1,
            )
        except ValueError as exc:
            error = f"invalid_json_attempt_{attempt + 1}: {exc}"
            all_errors.append(error)
            current_messages = _repair_messages(messages, raw_response, error)
    return JsonModelResult(
        payload=None,
        raw_response=raw_response,
        errors=tuple(all_errors),
        estimated_tokens=estimated_tokens,
        attempts=attempts,
    )


def _message_text(message: object) -> str:
    """Texto plano de un mensaje dict legacy o ``ModelMessage`` (bloques tipados)."""
    if isinstance(message, dict):
        return str(message.get("content", ""))
    content = getattr(message, "content", "")
    if isinstance(content, str) or not isinstance(content, tuple):
        return str(content or "")
    parts: list[str] = []
    for part in content:
        text = getattr(part, "content", None)
        if text is None:
            text = getattr(part, "text", "")
        parts.append(str(text or ""))
    return "".join(parts)


def estimate_tokens_for_messages(messages: list) -> int:
    return sum(estimate_tokens(_message_text(message)) for message in messages)


def estimate_tokens(text: object) -> int:
    rendered = str(text or "")
    return max(1, (len(rendered) + 3) // 4)


def _repair_messages(
    original_messages: list,
    raw_response: str,
    error: str,
) -> list:
    return [
        *original_messages,
        {"role": "assistant", "content": redact_sensitive_text(raw_response, 1200)},
        {
            "role": "user",
            "content": (
                "La respuesta anterior no pudo parsearse como JSON valido. "
                f"Error: {error}. Devuelve exclusivamente un bloque ```json``` con el schema pedido, "
                "sin texto adicional."
            ),
        },
    ]
