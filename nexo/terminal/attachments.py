"""Logica de adjuntos del compositor (F3/S8, NEXO-7d6.4, tui-preview-spec §3).

El lote de adjuntos pertenece al compositor hasta la aceptacion del chat: ``chat`` admite
``attachment_ids`` y el controlador expone ``attachment_ids()`` para que el
compositor lo acompañe al mensaje. Las operaciones del contrato se
envian desde la pantalla de adjuntos con las constantes ``REQ_*`` del
protocolo (el detector AST de ``tests/test_terminal_bridge_parity.py`` solo
cuenta argumentos de envio, no dicciones ni comentarios).

Reglas de producto aplicadas aqui:

- Contenido no confiable: nombres, MIME y textos extraidos se tratan como
  datos inertes; la UI los pinta con ``markup=False``/``terminal_literal``.
- Falla cerrada: una ruta dudosa nunca se interpreta (ni escapes, ni
  esquemas URI, ni symlinks se resuelven aqui); se valida lo minimo local y
  el bridge es quien resuelve scope, tipo y secretos, devolviendo el motivo.
- Errores honestos: el motivo del rechazo que devuelve el bridge se muestra
  tal cual; no se inventa exito.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from typing import Any

import nexo.bridge.protocol as protocol

#: Tope conservador de una ruta pegada (MAX_PATH de Windows es 260).
MAX_PASTED_PATH_CHARS = 260

#: Limite del lote que acompaña al chat (el contrato fija 64 ids por request).
MAX_BATCH_ITEMS = protocol.MAX_ATTACHMENT_STAGE_ITEMS

_VALID_SOURCES = ("picker", "drop", "clipboard")


def detect_pasted_path(text: str, root: os.PathLike[str] | None = None) -> str | None:
    """Devuelve la ruta si ``text`` pegado o soltado es una ruta existente.

    Conservador a proposito: una sola linea, sin caracteres de control (los
    escapes ANSI literalmente pegados jamas se interpretan), sin esquema URI,
    que existe en disco. Todo lo demas es texto normal del mensaje y devuelve
    ``None``: el envio del chat NO lo convierte en adjunto por accidente.
    La ruta se devuelve tal cual (puede ser relativa); quien envia la
    absolutiza con ``os.path.abspath`` antes de ``attachment.stage``.
    """

    candidate = text.strip()
    if not candidate or len(candidate) > MAX_PASTED_PATH_CHARS:
        return None
    if "\n" in candidate or "\r" in candidate or "\t" in candidate:
        return None
    if not candidate.isprintable():
        return None
    lowered = candidate.casefold()
    if lowered.startswith("file://") or "://" in lowered:
        return None
    if not os.path.isabs(candidate) and not candidate.startswith(("./", ".\\", "../", "..\\")):
        if not os.path.splitext(candidate)[1] or any(char.isspace() for char in candidate):
            return None
    try:
        source = os.path.join(root, candidate) if root is not None else candidate
        if not os.path.isfile(source):
            return None
    except OSError:
        return None
    return candidate


@dataclass(frozen=True)
class AttachmentItem:
    """Proyeccion inerte del ``AttachmentRef`` publico del contrato.

    Deliberadamente sin ruta: el DTO del bridge no cruza ``source_path`` y la
    TUI tampoco (reabrir el fichero original solo lo autoriza el backend).
    """

    attachment_id: str
    display_name: str
    mime_type: str
    size_bytes: int
    source: str
    extraction_status: str
    sha256: str = ""
    created_at: str = ""


def _item_from_ref(ref: dict[str, Any]) -> AttachmentItem:
    """Construye el item desde el evento ``attachment.staged`` (allowlist)."""

    def _text(key: str) -> str:
        value = ref.get(key)
        return value if isinstance(value, str) else ""

    size = ref.get("size_bytes")
    return AttachmentItem(
        attachment_id=_text("attachment_id"),
        display_name=_text("display_name"),
        mime_type=_text("mime_type"),
        size_bytes=size if isinstance(size, int) and size >= 0 else 0,
        source=_text("source"),
        extraction_status=_text("extraction_status"),
        sha256=_text("sha256"),
        created_at=_text("created_at"),
    )


class AttachmentController:
    """Estado del lote de adjuntos de una conversacion.

    La UI lo toca desde su hilo (los callbacks de ``BridgeRequests`` ya corren
    en el hilo UI); el candado solo protege por si el host decide alimentar
    ``handle_bridge_event`` desde otro hilo. Idempotente: repetir un evento
    no duplica ni rompe el lote.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, AttachmentItem] = {}
        self._order: list[str] = []
        self._staging = False
        self._operation_id = ""
        self._error = ""

    # -- consultas ------------------------------------------------------------

    def items(self) -> tuple[AttachmentItem, ...]:
        with self._lock:
            return tuple(self._items[key] for key in self._order)

    def count(self) -> int:
        with self._lock:
            return len(self._order)

    def attachment_ids(self) -> list[str]:
        """Ids del lote, en el orden en que se stagearon (acompañan al chat)."""

        with self._lock:
            return list(self._order)

    @property
    def staging(self) -> bool:
        return self._staging

    @property
    def operation_id(self) -> str:
        """``operation_id`` de la copia en vuelo (lo publica solo el backend)."""

        return self._operation_id

    @property
    def error(self) -> str:
        return self._error

    # -- validacion local (falla cerrada antes de gastar el request) ----------

    def validate_stage_path(self, raw_path: str) -> str | None:
        """Motivo local por el que ``raw_path`` no se puede stagear, o ``None``.

        Espeja las validaciones del bridge (``_validate_stage_items``) para no
        encolar requests condenados; el backend sigue siendo la autoridad y su
        motivo prevalece si discrepa.
        """

        candidate = raw_path.strip()
        if not candidate:
            return "La ruta esta vacia"
        if not candidate.isprintable() or "://" in candidate:
            return "Ruta no valida"
        if not os.path.isabs(candidate):
            return "La ruta debe ser absoluta"
        return None

    def can_stage(self) -> str | None:
        """Motivo por el que no se puede añadir otro adjunto, o ``None``."""

        if self._staging:
            return "Ya hay una copia de adjuntos en curso"
        if len(self._order) >= MAX_BATCH_ITEMS:
            return f"El lote ya tiene {MAX_BATCH_ITEMS} adjuntos"
        return None

    # -- mutaciones desde la UI ------------------------------------------------

    def mark_stage_started(self) -> None:
        with self._lock:
            self._staging = True
            self._error = ""

    # -- aplicacion de eventos del bridge --------------------------------------

    def apply_staged(self, event: dict[str, Any]) -> tuple[AttachmentItem, ...]:
        """``attachment.staged``: el lote publico ya pertenece a la conversacion.

        Devuelve los items NUEVOS (los repetidos se ignoran: idempotente).
        """

        attachments = event.get("attachments")
        if not isinstance(attachments, list):
            return ()
        added: list[AttachmentItem] = []
        with self._lock:
            self._staging = False
            self._error = ""
            self._operation_id = ""
            for ref in attachments:
                if not isinstance(ref, dict):
                    continue
                item = _item_from_ref(ref)
                if not item.attachment_id or item.attachment_id in self._items:
                    continue
                self._items[item.attachment_id] = item
                self._order.append(item.attachment_id)
                added.append(item)
        return tuple(added)

    def apply_progress(self, event: dict[str, Any]) -> None:
        """``attachment.progress``: memoriza el ``operation_id`` para cancelar."""

        operation_id = event.get("operation_id")
        with self._lock:
            if self._staging and isinstance(operation_id, str) and operation_id:
                self._operation_id = operation_id

    def apply_removed(self, event: dict[str, Any]) -> str:
        """``attachment.removed``: retira el adjunto del lote y devuelve su id."""

        attachment_id = event.get("attachment_id")
        if not isinstance(attachment_id, str) or not attachment_id:
            return ""
        with self._lock:
            self._items.pop(attachment_id, None)
            if attachment_id in self._order:
                self._order.remove(attachment_id)
        return attachment_id

    def apply_error(self, message: str) -> None:
        """Error correlacionado (stage cancelado, rechazo del bridge...)."""

        with self._lock:
            self._staging = False
            self._operation_id = ""
            self._error = message

    def discard_sent(self, attachment_ids: tuple[str, ...]) -> None:
        """Retira del borrador los IDs aceptados por el bridge, sin borrarlos del store."""
        for attachment_id in attachment_ids:
            self.apply_removed({"attachment_id": attachment_id})

    def clear(self) -> None:
        """Cambio de conversacion: el lote no se arrastra entre conversaciones."""

        with self._lock:
            self._items.clear()
            self._order.clear()
            self._staging = False
            self._operation_id = ""
            self._error = ""
