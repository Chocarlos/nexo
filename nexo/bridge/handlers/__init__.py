"""Registro de handlers de request del bridge (F2.12).

Permite que metodos bridge nuevos vivan en modulos ``nexo/bridge/handlers/*.py``
sin crecer ``session.py``. ``BridgeMultiplexer`` recibe un mapa
``tipo de request -> handler`` y lo consulta UNA vez, justo antes de caer a
``BridgeSession``: el request ya paso la validacion de tipo, de
``conversation_id`` y de conversacion conocida, y hereda la misma creacion
diferida de engine que el fall-through.

El registro falla cerrado al construir el multiplexor: solo acepta tipos de
``protocol.REQUEST_TYPES`` que de verdad llegan a esa busqueda. Un tipo
desconocido, global o resuelto por una rama propia del multiplexor se rechaza en
vez de quedar como handler muerto.

Un handler corre en el hilo lector (o en el worker de creacion diferida) y debe
ser no bloqueante: el trabajo largo va a un worker propio, como los turnos de
``BridgeSession``. Si lanza, el multiplexor publica un ``error`` redactado con el
mismo formato que sus handlers propios (``"<tipo>: <Excepcion>: <detalle>"``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeAlias

import nexo.bridge.protocol as protocol

if TYPE_CHECKING:  # pragma: no cover - solo tipado
    from nexo.bridge.session import BridgeSession
    from nexo.conversation_scope import ConversationScope

Emit: TypeAlias = Callable[[dict[str, Any]], None]

# Tipos que BridgeMultiplexer.handle resuelve con ramas propias ANTES de consultar
# el registro, ademas de los globales. tests/test_bridge_handler_registry.py
# verifica este espejo contra el despacho real del multiplexor.
MULTIPLEXER_REQUEST_TYPES: frozenset[str] = protocol.GLOBAL_REQUEST_TYPES | frozenset(
    {
        protocol.REQ_CONVERSATION_ACTIVATE,
        protocol.REQ_CONVERSATION_RENAME,
        protocol.REQ_CONVERSATION_ARCHIVE,
        protocol.REQ_CONVERSATION_RESTORE,
        protocol.REQ_CONVERSATION_DELETE,
        protocol.REQ_ATTACHMENT_STAGE,
        protocol.REQ_ATTACHMENT_REMOVE,
        protocol.REQ_ATTACHMENT_CANCEL,
        protocol.REQ_ATTACHMENT_THUMBNAIL,
        protocol.REQ_ATTACHMENT_OPEN,
        protocol.REQ_ATTACHMENT_REVEAL,
        protocol.REQ_ATTACHMENT_EXTRACTION,
        protocol.REQ_MODEL_LIST,
        protocol.REQ_MODEL_SET,
        protocol.REQ_EFFORT_SET,
        protocol.REQ_COMMANDS_LIST,
        protocol.REQ_CREDENTIALS_LIST,
        protocol.REQ_CREDENTIALS_SET,
        protocol.REQ_CREDENTIALS_DELETE,
    }
)
# Lo que llega al registro: los conversacionales que hoy caen a BridgeSession y
# todo tipo nuevo de protocol.REQUEST_TYPES que no tenga rama propia.
REGISTRABLE_REQUEST_TYPES: frozenset[str] = protocol.REQUEST_TYPES - MULTIPLEXER_REQUEST_TYPES


def _run_now(action: Callable[[], object]) -> None:
    """Ejecuta ``action`` en el hilo actual (sin diferir)."""

    action()


@dataclass(frozen=True)
class RequestContext:
    """Lo mismo que usan los handlers propios del multiplexor, sin acoplarse a el.

    - ``emit``: emisor del multiplexor (sella eventos tras el cierre y sincroniza
      el catalogo con ``runtime.status``/``queued_position``).
    - ``scope()``: ``ConversationScope`` autoritativo de la conversacion.
    - ``session()``: ``BridgeSession`` de la conversacion (engine, estado de turno
      y aprobaciones), creada perezosamente igual que en el fall-through.
    """

    request_type: str
    conversation_id: str
    request_id: Any
    emit: Emit
    scope: Callable[[], ConversationScope]
    session: Callable[[], BridgeSession]
    sessions: Callable[[], tuple[BridgeSession, ...]] = lambda: ()
    # Puerto de adjuntos real (None si el runtime no lo configuro): lo usan handlers que necesitan el store.
    attachments: Callable[[], object | None] = lambda: None
    defer: Callable[[Callable[[], object]], None] = _run_now


RequestHandler: TypeAlias = Callable[[RequestContext, Mapping[str, Any]], None]


def validate_request_handlers(handlers: Mapping[str, RequestHandler]) -> dict[str, RequestHandler]:
    """Devuelve una copia validada del registro; falla cerrado ante tipos que no llegarian."""

    validated: dict[str, RequestHandler] = {}
    for request_type, handler in handlers.items():
        if request_type not in protocol.REQUEST_TYPES:
            raise ValueError(f"Tipo de request desconocido para un handler registrado: {request_type!r}")
        if request_type not in REGISTRABLE_REQUEST_TYPES:
            raise ValueError(f"El multiplexor ya resuelve {request_type}; no admite handler registrado")
        if not callable(handler):
            raise TypeError(f"El handler de {request_type} debe ser invocable")
        validated[request_type] = handler
    return validated
