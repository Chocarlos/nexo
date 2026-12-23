"""Borrado de una conversacion por el bridge, tambien la abierta o la que esta trabajando.

El catalogo se niega a borrar la conversacion activa y una con trabajo en curso, y esas salvaguardas se mantienen:
aqui se crean las condiciones (parar el trabajo, mover la activa) y el catalogo las vuelve a comprobar. Si algo no para
a tiempo no se borra nada. Vive aparte para que ``BridgeMultiplexer`` no siga creciendo (techo de LOC del hotspot).
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.bridge.service_ports import (
    ConversationLifecyclePort,
    payload_from_contract,
    payloads_from_contracts,
    summary_is_archived,
)

if TYPE_CHECKING:
    from nexo.bridge.runtime_pool import ConversationRuntimePool
    from nexo.bridge.session import BridgeSession

# Cuanto espera el borrado a que pare el trabajo de la conversacion antes de rendirse sin borrar nada.
_DELETE_STOP_SECONDS = 8.0
_BUSY_RUNTIME_STATUSES = frozenset(
    {protocol.RUNTIME_RUNNING, protocol.RUNTIME_QUEUED, protocol.RUNTIME_AWAITING_APPROVAL}
)


class ConversationDeleteMixin:
    """``conversation.delete`` para ``BridgeMultiplexer``: usa su estado y sus ayudantes (declarados abajo)."""

    if TYPE_CHECKING:
        # Estado y ayudantes que aporta el multiplexer.
        _lifecycle: ConversationLifecyclePort[Any] | None
        _lock: AbstractContextManager[Any]
        _pool: ConversationRuntimePool
        _sessions: dict[str, BridgeSession]
        _creating: set[str]
        _deferred_running: set[str]
        # Tipada con Any: el dataclass de las copias de adjuntos vive en multiplexer.py (importarlo haria un ciclo).
        _attachment_operations: dict[str, Any]
        _known_conversations: set[str]
        _archived_conversations: set[str]
        _active_conversation_id: str

        def _emit(self, event: dict[str, Any]) -> None: ...
        def _emit_catalog(self) -> None: ...
        def _emit_reconciled(self, reconciled: tuple[object, str] | None) -> None: ...
        def _persist_state(self) -> None: ...
        def _retire_session(self, conversation_id: str) -> None: ...
        def _reconcile_active_conversation(self) -> tuple[object, str] | None: ...
        def _sync_catalog_status(self, conversation_id: str, status: str, queued_position: int | None) -> None: ...

    def _handle_delete(self, request_id: Any, conversation_id: str, request: Mapping[str, Any]) -> None:
        """Borra una conversacion, tambien la abierta o la que esta trabajando.

        El catalogo se niega a borrar la activa o una con trabajo en curso, y esas salvaguardas se mantienen: aqui se
        crean las condiciones (parar el trabajo, mover la activa) y el catalogo las vuelve a comprobar. Si algo no
        para a tiempo no se borra nada y la conversacion sigue como estaba.
        """

        lifecycle = self._lifecycle
        if lifecycle is None:
            self._emit(events.error("Servicio de conversaciones no disponible", conversation_id=conversation_id))
            return
        expected_confirmation = f"borrar {conversation_id}"
        if request.get("confirmation") != expected_confirmation:
            self._emit(
                events.error(
                    f"confirmation debe ser exactamente: {expected_confirmation}",
                    conversation_id=conversation_id,
                    request_id=request_id,
                )
            )
            return
        expected_updated_at = request.get("expected_updated_at")
        if not isinstance(expected_updated_at, str) or not expected_updated_at.strip():
            self._emit(
                events.error(
                    "expected_updated_at es obligatorio",
                    conversation_id=conversation_id,
                    request_id=request_id,
                )
            )
            return
        expected_updated_at = expected_updated_at.strip()
        working = self._has_live_work(conversation_id)
        if not working:
            try:
                self._preflight_delete_timestamp(conversation_id, expected_updated_at)
            except Exception as exc:  # noqa: BLE001 - no cerrar engine ante conflicto optimista
                self._emit(
                    events.error(
                        f"{protocol.REQ_CONVERSATION_DELETE}: {type(exc).__name__}: {exc}",
                        conversation_id=conversation_id,
                        request_id=request_id,
                    )
                )
                return
        # Tambien con el catalogo quieto: retirar el runtime del conductor impide
        # que empiece un tick entre la comprobacion y la purga.
        if not self._stop_conversation_work(conversation_id):
            self._emit(
                events.error(
                    "La conversacion sigue trabajando; se pidio detenerla. Vuelve a intentar borrarla en unos segundos",
                    conversation_id=conversation_id,
                    request_id=request_id,
                    code="delete_work_pending",
                )
            )
            return
        vacated: tuple[object, str] | None = None
        try:
            if working:
                self._settle_catalog_status(conversation_id)
            vacated = self._vacate_active(conversation_id)
            self._retire_session(conversation_id)
            if working:
                expected_updated_at = self._current_updated_at(conversation_id)
            lifecycle.delete(conversation_id, confirmed=True, expected_updated_at=expected_updated_at)
        except Exception as exc:  # noqa: BLE001
            restored = self._restore_active(conversation_id) if vacated is not None else None
            self._emit(
                events.error(
                    f"{protocol.REQ_CONVERSATION_DELETE}: {type(exc).__name__}: {exc}",
                    conversation_id=conversation_id,
                    request_id=request_id,
                )
            )
            self._emit_reconciled(restored)
            if vacated is not None:
                self._emit_catalog()
            return
        reconciled = self._reconcile_active_conversation() or vacated
        self._emit(events.ack(request_id, conversation_id=conversation_id))
        with self._lock:
            self._known_conversations.discard(conversation_id)
            self._archived_conversations.discard(conversation_id)
        self._emit(events.conversation_deleted(conversation_id))
        self._emit_reconciled(reconciled)
        self._emit_catalog()

    def _has_live_work(self, conversation_id: str) -> bool:
        """Hay algo en marcha, en cola o esperando aprobacion para la conversacion."""

        with self._lock:
            session = self._sessions.get(conversation_id)
            background = conversation_id in self._creating or conversation_id in self._deferred_running
        if (
            background
            or self._pool.has_operation(conversation_id)
            or (session is not None and not session.is_stopped())
        ):
            return True
        summary = self._summary_payload(conversation_id)
        return summary is not None and summary.get("runtime_status") in _BUSY_RUNTIME_STATUSES

    def _background_is_idle(self, conversation_id: str) -> bool:
        with self._lock:
            quiet = (
                conversation_id not in self._creating
                and conversation_id not in self._deferred_running
                and not any(
                    operation.conversation_id == conversation_id for operation in self._attachment_operations.values()
                )
            )
        return quiet and not self._pool.has_operation(conversation_id)

    def _stop_conversation_work(self, conversation_id: str) -> bool:
        """Detiene lo que trabaja para la conversacion y espera, con tope, a que pare.

        Corre en el hilo lector: ningun request nuevo entra a la conversacion mientras tanto. No cierra ni borra
        nada; si algo no para a tiempo devuelve False y el llamador la deja como estaba.
        """

        deadline = time.monotonic() + _DELETE_STOP_SECONDS
        with self._lock:
            copies = tuple(
                operation
                for operation in self._attachment_operations.values()
                if operation.conversation_id == conversation_id
            )
        for operation in copies:
            if operation.cancel_event.request_cancel() and self._pool.cancel_queued(
                conversation_id, operation.operation_id
            ):
                with self._lock:
                    self._attachment_operations.pop(operation.operation_id, None)
        while True:
            # La sesion se vuelve a resolver en cada vuelta: con la creacion diferida del engine puede aparecer (y
            # arrancar un turno) mientras se espera, y ese trabajo tambien hay que detenerlo.
            with self._lock:
                session = self._sessions.get(conversation_id)
            if session is not None:
                session.halt(max(0.0, deadline - time.monotonic()))
            if self._background_is_idle(conversation_id) and (session is None or session.is_stopped()):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)

    def _settle_catalog_status(self, conversation_id: str) -> None:
        """Deja el catalogo sin estado de trabajo para una conversacion que ya no tiene nada vivo.

        Cubre lo que no sale del pool ni de una sesion (una aprobacion pendiente restaurada al arrancar). El
        catalogo se niega a borrar una conversacion que figure running, queued o awaiting_approval.
        """

        summary = self._summary_payload(conversation_id)
        if summary is None or summary.get("runtime_status") not in _BUSY_RUNTIME_STATUSES:
            return
        self._sync_catalog_status(conversation_id, protocol.RUNTIME_INTERRUPTED, None)
        summary = self._summary_payload(conversation_id)
        if summary is not None and summary.get("runtime_status") in _BUSY_RUNTIME_STATUSES:
            raise RuntimeError("No se pudo registrar que la conversacion dejo de trabajar")

    def _summary_payload(self, conversation_id: str) -> dict[str, Any] | None:
        if self._lifecycle is None:
            return None
        for summary in payloads_from_contracts(self._lifecycle.list_summaries(include_archived=True)):
            if summary.get("conversation_id") == conversation_id:
                return summary
        return None

    def _current_updated_at(self, conversation_id: str) -> str:
        summary = self._summary_payload(conversation_id)
        updated_at = summary.get("updated_at") if summary is not None else None
        if not isinstance(updated_at, str) or not updated_at.strip():
            raise ValueError("Conversacion desconocida")
        return updated_at

    def _vacate_active(self, conversation_id: str) -> tuple[object, str] | None:
        """Pasa la activa a otra conversacion antes de borrar la que esta abierta.

        Elige la mas reciente de las no archivadas; si no queda ninguna crea una vacia, como al archivar la unica.
        Devuelve el resumen y el cambio que hay que publicar, o None si la conversacion no era la activa.
        """

        lifecycle = self._lifecycle
        if lifecycle is None:
            return None
        with self._lock:
            is_active = conversation_id == self._active_conversation_id
        try:
            catalog_active = protocol.validate_conversation_id(lifecycle.get_active_conversation_id())
        except ValueError:
            catalog_active = ""
        if not is_active and catalog_active != conversation_id:
            return None
        candidates: dict[str, str] = {}
        for payload in payloads_from_contracts(lifecycle.list_summaries(include_archived=True)):
            try:
                other = protocol.validate_conversation_id(payload.get("conversation_id"))
            except ValueError:
                continue
            if other != conversation_id and not summary_is_archived(payload):
                candidates[other] = str(payload.get("updated_at", "") or "")
        if candidates:
            selected = _most_recent(candidates)
            summary: object = lifecycle.activate(selected)
            change = "active"
        else:
            summary = lifecycle.create(title="", activate=True)
            selected = protocol.validate_conversation_id(payload_from_contract(summary).get("conversation_id"))
            change = "created"
        with self._lock:
            self._active_conversation_id = selected
            self._known_conversations.add(selected)
        self._persist_state()
        return summary, change

    def _restore_active(self, conversation_id: str) -> tuple[object, str] | None:
        """Devuelve la activa a la conversacion cuyo borrado fallo; si ya no se puede, se queda donde esta."""

        if self._lifecycle is None:
            return None
        try:
            summary = self._lifecycle.activate(conversation_id)
        except Exception:  # noqa: BLE001 - en cuarentena o ya borrada
            return None
        with self._lock:
            self._active_conversation_id = conversation_id
        self._persist_state()
        return summary, "active"

    def _preflight_delete_timestamp(self, conversation_id: str, expected_updated_at: str) -> None:
        """Evita retirar una sesion cuando el token optimista ya es stale.

        El port ``delete`` vuelve a validar bajo su propia autoridad; este
        preflight no reemplaza ese gate, solo protege el engine antes del purge.
        """

        if self._lifecycle is None:
            raise RuntimeError("Servicio de conversaciones no disponible")
        for summary in payloads_from_contracts(self._lifecycle.list_summaries(include_archived=True)):
            if summary.get("conversation_id") != conversation_id:
                continue
            actual = summary.get("updated_at")
            if not isinstance(actual, str) or actual != expected_updated_at:
                raise ValueError("expected_updated_at no coincide")
            return
        raise ValueError("Conversacion desconocida")


def _most_recent(updated_at_by_id: Mapping[str, str]) -> str:
    """La conversacion tocada hace menos; a igual fecha, la de menor id para que el orden sea estable."""

    return max(sorted(updated_at_by_id), key=lambda conversation_id: updated_at_by_id[conversation_id])
