"""attachment.extraction.update: correccion persistente del preview extraido de un adjunto.

El usuario edita el texto que Nexo extrajo de un adjunto; la correccion se guarda cifrada con
comparacion de revision (CAS) y los turnos siguientes la consumen en lugar del texto automatico.
Es una feature negociada: solo se anuncia si el puerto de adjuntos real sabe corregir
(``correct_extraction``), de modo que un puerto antiguo no rompe el contrato core.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.attachment_artifacts import AttachmentArtifactConflictError
from nexo.bridge.attachment_payload import (
    CORRECTION_PREVIEW_MAX_CHARS,
    MAX_EXPECTED_REVISION,
    CorrectionPreviewRejected,
    protocol_safe_attachment_payload,
    validate_correction_preview,
)
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.conversation_attachments import AttachmentNotFoundError

FEATURE_NAME = "attachment_extraction_edit"
# Codigos de error: conflict, not_found, unavailable, invalid, error y rejected_<motivo> (type, length,
# control, secret, scheme, path, url). Siempre con este prefijo.
ERROR_CODE_PREFIX = "extraction_update_"
_ALLOWED_FIELDS = frozenset({"type", "id", "conversation_id", "attachment_id", "preview", "expected_revision"})


class _Rejected(Exception):
    """Rechazo con un codigo estable que el proceso principal traduce para la interfaz."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _validated(request: Mapping[str, Any]) -> tuple[str, str, int]:
    if set(request) - _ALLOWED_FIELDS:
        raise _Rejected("invalid", "Campos no admitidos en attachment.extraction.update")
    try:
        attachment_id = protocol.validate_attachment_ids([request.get("attachment_id")])[0]
    except (ValueError, IndexError) as exc:
        raise _Rejected("invalid", "attachment_id invalido") from exc
    preview = request.get("preview")
    if not isinstance(preview, str):
        raise _Rejected("invalid", "preview debe ser una cadena")
    if len(preview) > CORRECTION_PREVIEW_MAX_CHARS or "\x00" in preview:
        raise _Rejected("invalid", f"preview excede {CORRECTION_PREVIEW_MAX_CHARS} caracteres o contiene NUL")
    revision = request.get("expected_revision")
    # bool es subclase de int: se rechaza explicitamente para que True no valga como revision 1.
    if type(revision) is not int or not 1 <= revision <= MAX_EXPECTED_REVISION:
        raise _Rejected("invalid", "expected_revision debe ser un entero positivo")
    return attachment_id, preview, revision


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def fail(code: str, detail: str) -> None:
        # El ``code`` estable viaja en el campo ``code`` del evento error (la interfaz decide por el, no por el texto).
        context.emit(
            events.error(
                f"{context.request_type}: {detail}",
                conversation_id=context.conversation_id,
                request_id=context.request_id,
                code=f"{ERROR_CODE_PREFIX}{code}",
            )
        )

    def run() -> None:
        try:
            attachment_id, preview, expected_revision = _validated(request)
            corrector = getattr(context.attachments(), "correct_extraction", None)
            if not callable(corrector):
                raise _Rejected("unavailable", "El runtime no permite corregir extracciones")
            validate_correction_preview(preview)
            result = corrector(context.scope(), attachment_id, preview=preview, expected_revision=expected_revision)
            if not isinstance(result, Mapping):
                raise ValueError("La correccion no devolvio datos validos")
            extraction = protocol_safe_attachment_payload(result)
        except _Rejected as exc:
            fail(exc.code, str(exc))
        except CorrectionPreviewRejected as exc:
            fail(f"rejected_{exc.reason}", str(exc))
        except AttachmentArtifactConflictError:
            fail("conflict", "La extraccion cambio; vuelve a abrirla antes de guardar")
        except (AttachmentNotFoundError, FileNotFoundError):
            fail("not_found", "El adjunto ya no existe")
        except Exception as exc:  # noqa: BLE001 - frontera de transporte: solo el tipo, sin detalle interno
            fail("error", type(exc).__name__)
        else:
            context.emit(events.ack(context.request_id, conversation_id=context.conversation_id))
            context.emit(
                events.attachment_extraction(context.conversation_id, context.request_id, attachment_id, extraction)
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return dict.fromkeys(protocol.ATTACHMENT_EXTRACTION_EDIT_REQUEST_TYPES, handle)


def features(registry: Mapping[str, RequestHandler], attachments: object | None) -> dict[str, int]:
    """Se anuncia solo si el handler esta registrado Y el puerto real puede corregir."""

    registered = all(registry.get(name) is handle for name in handlers())
    capable = callable(getattr(attachments, "correct_extraction", None))
    return {FEATURE_NAME: 1} if registered and capable else {}
