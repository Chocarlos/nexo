"""Servidor stdio NDJSON del bridge. Espeja ``nexo/mcp_server.py``.

El servidor NO gestiona ``redirect_stdout``: eso lo hace ``run_stdio_bridge``
(guarda el stdout real, corre bajo ``redirect_stdout(sys.stderr)`` y pasa el
stdout real aqui). Asi cualquier ``print()`` del engine/librerias cae en stderr
y jamas corrompe el canal NDJSON.

``emit`` serializa con un lock porque los workers de turno/herramienta emiten en
paralelo con el hilo lector (por ejemplo, el ACK inmediato de cancelacion).
"""

from __future__ import annotations

import sys
import threading
from typing import Any, TextIO

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.bridge.multiplexer import (
    BridgeMultiplexer,
    EngineFactory,
    WorkspaceLockAuthorityPort,
)
from nexo.bridge.service_ports import (
    BridgeStatePort,
    ConversationAttachmentPort,
    ConversationLifecyclePort,
    CredentialSettingsPort,
    ModelSettingsPort,
    PublicCommandCatalogPort,
    RuntimeApprovalPort,
)


class BridgeStdioServer:
    def __init__(
        self,
        engine: Any | None = None,
        *,
        engine_factory: EngineFactory | None = None,
        initial_conversation_id: str = "desktop-default",
        state_port: BridgeStatePort | None = None,
        lifecycle: ConversationLifecyclePort | None = None,
        attachments: ConversationAttachmentPort | None = None,
        model_settings: ModelSettingsPort | None = None,
        commands: PublicCommandCatalogPort | None = None,
        credentials: CredentialSettingsPort | None = None,
        runtime_approvals: RuntimeApprovalPort | None = None,
        workspace_authority: WorkspaceLockAuthorityPort | None = None,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
    ) -> None:
        provided_factory = engine_factory is not None
        resolved_factory = engine_factory
        if resolved_factory is None:
            if engine is None:
                raise ValueError("engine o engine_factory es obligatorio")
            scope_id = str(getattr(getattr(engine, "conversation_scope", None), "conversation_id", "") or "")
            initial_conversation_id = scope_id or initial_conversation_id

            def fixed_engine_factory(conversation_id: str) -> Any:
                if conversation_id != initial_conversation_id:
                    raise ValueError("El engine fijo no pertenece a esa conversacion")
                return engine

            resolved_factory = fixed_engine_factory

        self._stdin = stdin if stdin is not None else sys.stdin
        self._stdout = stdout if stdout is not None else sys.stdout
        self._write_lock = threading.Lock()
        self._closed = False
        self._multiplexer = BridgeMultiplexer(
            resolved_factory,
            self._emit,
            initial_conversation_id=initial_conversation_id,
            state_port=state_port,
            lifecycle=lifecycle,
            attachments=attachments,
            model_settings=model_settings,
            commands=commands,
            credentials=credentials,
            runtime_approvals=runtime_approvals,
            workspace_authority=workspace_authority,
            defer_engine_creation=provided_factory,
        )

    def _emit(self, event: dict[str, Any]) -> None:
        line = protocol.encode_event(event) + "\n"
        with self._write_lock:
            if self._closed:
                return
            self._stdout.write(line)
            self._stdout.flush()

    def serve_forever(self) -> int:
        try:
            for raw in self._stdin:
                if not raw.strip():
                    continue
                try:
                    request = protocol.decode_request(raw)
                except ValueError as exc:
                    self._emit(events.error(str(exc)))
                    continue
                try:
                    keep_going = self._multiplexer.handle(request)
                except Exception as exc:  # noqa: BLE001 - un request nunca tumba el bridge
                    conversation_id: str | None = None
                    try:
                        conversation_id = protocol.request_conversation_id(request)
                    except ValueError:
                        pass
                    self._emit(
                        events.error(
                            f"{type(exc).__name__}: {exc}",
                            conversation_id=conversation_id,
                        )
                    )
                    continue
                if not keep_going:
                    break
        finally:
            self._multiplexer.close()
            self._multiplexer.wait(timeout=10)
            with self._write_lock:
                self._closed = True
        return 0
