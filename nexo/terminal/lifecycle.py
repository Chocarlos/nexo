"""Ciclo de vida de conversaciones de la TUI sobre el bridge (NEXO-7d6, bloque A1).

El bridge de produccion adopta la conversacion *activa del catalogo compartido* con
Desktop (``_select_initial_conversation``): una TUI abierta cambiaba la conversacion
activa de Desktop y al reves. La terminal necesita su propio puntero «activa». Este
adaptador lo guarda en ``<datos>/terminal/`` y nunca lee ni escribe el del catalogo;
todo lo demas (listar, crear, renombrar, archivar...) sigue siendo el mismo catalogo y
las mismas conversaciones.

Alcance: esto evita que una superficie mueva la conversacion activa de la otra. Que dos
procesos escriban el catalogo a la vez, o usen la MISMA conversacion, se cubre aparte
(lock entre procesos del catalogo y lease por conversacion).
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from nexo.bridge.production_services import ConversationCatalogLifecycleAdapter
from nexo.bridge.protocol import REQ_SHUTDOWN, REQ_STATUS
from nexo.conversation_catalog import (
    ConversationCatalog,
    ConversationConflictError,
    ConversationNotFoundError,
    ConversationSummary,
)
from nexo.storage import atomic_write_json, harden_directory

if TYPE_CHECKING:
    from nexo.terminal.bridge_client import TerminalBridgeClient

LOGGER = logging.getLogger(__name__)

POINTER_FILE = "active-conversation.json"
POINTER_SCHEMA = "nexo.terminal_active_conversation"


def request_status(bridge: TerminalBridgeClient) -> str:
    """Solicita un evento status del runtime de la conversacion activa."""
    return bridge.send(REQ_STATUS, conversation_id=bridge.active_conversation_id)


def request_shutdown(bridge: TerminalBridgeClient) -> str:
    """Pide el cierre global por el protocolo, sin cambiar la conversacion activa."""
    return bridge.send(REQ_SHUTDOWN)


class TerminalLifecycleAdapter(ConversationCatalogLifecycleAdapter):
    """``ConversationLifecyclePort`` con conversacion activa propia de la terminal."""

    def __init__(self, catalog: ConversationCatalog, state_dir: Path) -> None:
        super().__init__(catalog)
        self._state_dir = Path(state_dir)
        self._pointer = self._state_dir / POINTER_FILE
        self._pointer_lock = threading.RLock()
        self._active: str | None = self._read_pointer()

    # -- puntero propio ------------------------------------------------------

    def _read_pointer(self) -> str | None:
        try:
            payload = json.loads(self._pointer.read_text(encoding="utf-8", errors="strict"))
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError, json.JSONDecodeError):
            LOGGER.warning("puntero de conversacion de la terminal ilegible; se ignora")
            return None
        if isinstance(payload, dict) and payload.get("schema") == POINTER_SCHEMA:
            value = payload.get("active_conversation_id")
            if isinstance(value, str) and value:
                return value
        return None

    def _set_active(self, conversation_id: str) -> None:
        self._active = conversation_id
        try:
            self._state_dir.mkdir(parents=True, exist_ok=True)
            harden_directory(self._state_dir)
            atomic_write_json(
                self._pointer,
                {"schema": POINTER_SCHEMA, "active_conversation_id": conversation_id},
            )
        except OSError:
            # Sin persistir sigue valiendo en memoria; al reiniciar vuelve al respaldo.
            LOGGER.warning("no se pudo persistir la conversacion activa de la terminal", exc_info=True)

    def _is_usable(self, conversation_id: str) -> bool:
        try:
            return self._catalog.get(conversation_id).archived_at is None
        except (ConversationNotFoundError, ConversationConflictError, FileNotFoundError, ValueError):
            return False

    # -- arranque ------------------------------------------------------------

    def ensure_initial(self, fallback_conversation_id: str) -> str:
        """Conversacion con la que arranca la TUI.

        Respeta la ultima de la terminal; si no hay o ya no sirve, usa el respaldo
        (``cli-default``), que se crea o restaura SIN activarse en el catalogo
        compartido.
        """
        with self._pointer_lock:
            if self._active is not None and self._is_usable(self._active):
                return self._active
            try:
                found = self._catalog.get(fallback_conversation_id)
            except ConversationNotFoundError:
                found = self._catalog.create(fallback_conversation_id, activate=False)
            if found.archived_at is not None:
                found = self._catalog.restore(fallback_conversation_id)
            self._set_active(found.conversation_id)
            return found.conversation_id

    # -- ConversationLifecyclePort -------------------------------------------

    def get_active_conversation_id(self) -> str | None:
        with self._pointer_lock:
            if self._active is not None and self._is_usable(self._active):
                return self._active
            return None

    def create(self, *, title: str = "", activate: bool = True) -> ConversationSummary:
        summary = self._catalog.create(title=title or None, activate=False)
        if activate:
            with self._pointer_lock:
                self._set_active(summary.conversation_id)
        return summary

    def activate(self, conversation_id: str) -> ConversationSummary:
        summary = self._catalog.get(conversation_id)
        if summary.archived_at is not None:
            raise ConversationConflictError("La conversacion esta archivada")
        with self._pointer_lock:
            self._set_active(summary.conversation_id)
        return summary
