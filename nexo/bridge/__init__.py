"""Bridge de escritorio de Nexo: sidecar stdio NDJSON para la app premium.

La app de escritorio (Electron) lanza ``nexo bridge`` como proceso hijo y habla
con el por stdio (sin red, sin token, sin URL). El sidecar hospeda un
``ChatbotEngine`` y enruta cada chat por ``engine.process`` con streaming,
emitiendo eventos NDJSON (token/phase/message/approval).

Entrypoint: ``run_stdio_bridge`` (cableado en ``nexo.cli`` como ``nexo bridge``).
Espeja ``nexo/mcp_server.py::run_stdio_server``: guarda el stdout real y corre
todo bajo ``redirect_stdout(sys.stderr)`` para blindar el canal NDJSON.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
from collections.abc import Callable, Iterable
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nexo.bridge.multiplexer import BridgeMultiplexer, SharedWorkspaceLockAuthority
from nexo.bridge.protocol import CONTRACT_NAME, PROTOCOL_VERSION
from nexo.bridge.server import BridgeStdioServer
from nexo.bridge.service_ports import FileBridgeStatePort
from nexo.platform_paths import default_nexo_data_dir
from nexo.stdio_encoding import force_utf8, private_protocol_stdin

__all__ = [
    "run_stdio_bridge",
    "build_production_bridge",
    "ProductionBridge",
    "BridgeStdioServer",
    "BridgeMultiplexer",
    "CONTRACT_NAME",
    "PROTOCOL_VERSION",
]


DEFAULT_DESKTOP_CONVERSATION_ID = "desktop-default"
WARM_ISOLATION_ENV = "NEXO_BRIDGE_WARM_ISOLATION"


def _select_initial_conversation(catalog: Any, fallback_conversation_id: str) -> str:
    """Preserva la ultima conversacion activa y crea el fallback solo en fresco."""

    from nexo.conversation_catalog import ConversationNotFoundError

    active = catalog.active_conversation_id
    if active is not None:
        return active
    try:
        fallback = catalog.get(fallback_conversation_id)
    except ConversationNotFoundError:
        return catalog.create(fallback_conversation_id, activate=True).conversation_id
    if fallback.archived_at is not None:
        catalog.restore(fallback_conversation_id)
    return catalog.activate(fallback_conversation_id).conversation_id


def _build_engine(
    workspace: str | None,
    *,
    data_root: str | None = None,
    conversation_id: str = DEFAULT_DESKTOP_CONVERSATION_ID,
    working_directory: str | None = None,
    resume_jobs: bool = False,
) -> Any:
    from nexo.core import ChatbotEngine

    selected_directory = workspace or working_directory
    engine = ChatbotEngine.create_for_conversation(
        conversation_id=conversation_id,
        data_root=Path(data_root).expanduser().resolve() if data_root else None,
        primary_working_directory=(Path(selected_directory).expanduser().resolve() if selected_directory else None),
        open_as_project=bool(workspace),
        resume_jobs=resume_jobs,
    )
    _probe_isolation_in_background(engine)
    return engine


def _probe_isolation_in_background(engine: Any) -> None:
    """Pide al runner que detecte el tier de aislamiento en un hilo, sin bloquear la creacion del motor.

    Detectarlo puede arrancar WSL2 (varios segundos con la distro parada). El motor ya no lo hace al crearse,
    pero la primera vez que Diagnostico, Cuenta o el doctor lo pidan, ese sondeo bloquearia el despachador del
    puente: resolverlo aparte lo deja listo. `NEXO_BRIDGE_WARM_ISOLATION=0` lo desactiva (el tier se detecta
    entonces al primer uso, en el hilo que lo pida).
    """
    if os.environ.get(WARM_ISOLATION_ENV, "1").strip().lower() in {"0", "false", "no", "off"}:
        return
    resolve = getattr(getattr(engine, "shell_runner", None), "resolve_isolation_in_background", None)
    if callable(resolve):
        resolve()


def _build_engine_factory(
    workspace: str | None,
    *,
    data_root: str | None,
    working_directory: str | None,
    bootstrap_conversation_id: str = DEFAULT_DESKTOP_CONVERSATION_ID,
    bootstrap_engine: Any | None = None,
):
    bootstrap_lock = threading.Lock()
    bootstrap_available = True

    def create(conversation_id: str) -> Any:
        nonlocal bootstrap_available, bootstrap_engine
        bootstrap_workspace: str | None = None
        bootstrap_directory: str | None = None
        with bootstrap_lock:
            if conversation_id == bootstrap_conversation_id and bootstrap_available:
                bootstrap_available = False
                if bootstrap_engine is not None:
                    selected = bootstrap_engine
                    bootstrap_engine = None
                    return selected
                bootstrap_workspace = workspace
                bootstrap_directory = working_directory
        return _build_engine(
            bootstrap_workspace,
            data_root=data_root,
            conversation_id=conversation_id,
            working_directory=bootstrap_directory,
            # El pool restaura running como interrupted; construir un engine no
            # puede reejecutar automaticamente un job previo.
            resume_jobs=False,
        )

    return create


def run_stdio_bridge(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="nexo bridge",
        description="Sidecar stdio (NDJSON) de la app de escritorio de Nexo.",
    )
    parser.add_argument(
        "--workspace",
        default=None,
        help="compatibilidad: carpeta seleccionada explicitamente para abrir como proyecto",
    )
    parser.add_argument("--working-directory", default=None, help="carpeta principal sin abrirla como proyecto")
    parser.add_argument("--data-root", default=None, help="directorio nativo de datos de Nexo")
    parser.add_argument(
        "--conversation-id",
        default=DEFAULT_DESKTOP_CONVERSATION_ID,
        help="conversacion persistente que debe abrir el sidecar",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.workspace and args.working_directory:
        parser.error("--workspace y --working-directory son mutuamente excluyentes")

    # Guarda el stdout REAL antes del redirect: el protocolo NDJSON se escribe
    # ahi; todo print() del engine (construccion + turnos) cae en stderr.
    real_stdout = sys.stdout
    # UTF-8 explicito en el canal (no depender de PYTHONIOENCODING del padre).
    force_utf8(real_stdout)
    # El pipe NDJSON queda privado: los subprocesos heredan os.devnull (ver helper).
    protocol_stdin = private_protocol_stdin(sys.stdin)
    force_utf8(protocol_stdin)
    with redirect_stdout(sys.stderr):
        production = build_production_bridge(
            data_root=args.data_root,
            conversation_id=args.conversation_id,
            workspace=args.workspace,
            working_directory=args.working_directory,
        )
        try:
            server = BridgeStdioServer(
                engine_factory=production.engine_factory,
                initial_conversation_id=production.initial_conversation_id,
                state_port=FileBridgeStatePort(production.data_root),
                stdout=real_stdout,
                stdin=protocol_stdin,
                **production.ports,
            )
            return server.serve_forever()
        finally:
            production.engine_factory.close_unused()


@dataclass(frozen=True)
class ProductionBridge:
    """Puertos de produccion del bridge, sin transporte ni estado bridge-owned.

    Desktop los envuelve en ``BridgeStdioServer`` (NDJSON); la cara terminal los
    monta en un ``BridgeMultiplexer`` in-process (ADR-0004). Cada cliente elige
    su ``BridgeStatePort``: el checkpoint del pool es propio de cada proceso.
    """

    data_root: Path
    initial_conversation_id: str
    engine_factory: Any
    bootstrap_engine: Any
    ports: dict[str, Any]


def build_production_bridge(
    *,
    data_root: str | Path | None,
    conversation_id: str,
    workspace: str | None = None,
    working_directory: str | None = None,
    lifecycle_factory: Callable[[Any, Path], Any] | None = None,
    restrict_attachment_sources: bool = False,
) -> ProductionBridge:
    """Ensambla engine de arranque y puertos de produccion del bridge.

    Por defecto (Desktop) la conversacion inicial es la ACTIVA del catalogo compartido.
    ``lifecycle_factory(catalog, data_root)`` permite a otra superficie (la TUI) aportar su
    propio ``ConversationLifecyclePort`` con conversacion activa propia; el objeto devuelto
    debe ofrecer ``ensure_initial(fallback_conversation_id)``.
    """

    resolved_root = (
        Path(data_root).expanduser().resolve() if data_root else default_nexo_data_dir().expanduser().resolve()
    )
    from nexo.isolation_settings import apply_saved_preferences

    # Antes de construir ningun engine: el tier se detecta con el entorno ya aplicado.
    apply_saved_preferences(resolved_root)
    from nexo.attachment_derived import local_semantic_analyzer_for
    from nexo.bridge.leased_engines import LeasedEngineFactory
    from nexo.bridge.production_services import (
        ConversationAttachmentServiceAdapter,
        ConversationCatalogLifecycleAdapter,
        ConversationModelSettingsAdapter,
        DesktopCredentialSettingsAdapter,
        PublicCommandCatalogAdapter,
    )
    from nexo.bridge.runtime_approvals import DurableRuntimeApprovalAdapter
    from nexo.conversation_catalog import ConversationCatalog
    from nexo.conversation_lease import ConversationLeaseBusy
    from nexo.conversation_scope import ConversationScopeStore
    from nexo.model_inventory import ModelInventoryService
    from nexo.model_targets import ConversationModelSettingsService
    from nexo.models import is_cloud_egress_profile

    scope_store = ConversationScopeStore(resolved_root)
    catalog = ConversationCatalog(scope_store)
    lifecycle: Any
    if lifecycle_factory is None:
        lifecycle = ConversationCatalogLifecycleAdapter(catalog)
        initial_conversation_id = _select_initial_conversation(catalog, conversation_id)
    else:
        lifecycle = lifecycle_factory(catalog, resolved_root)
        initial_conversation_id = lifecycle.ensure_initial(conversation_id)
    engine_factory = LeasedEngineFactory(
        _build_engine_factory(
            workspace,
            data_root=str(resolved_root),
            working_directory=working_directory,
            bootstrap_conversation_id=initial_conversation_id,
        ),
        resolved_root,
    )
    try:
        bootstrap_engine = engine_factory.prime(initial_conversation_id)
    except ConversationLeaseBusy:
        # Otra instancia (terminal o Desktop) ya hospeda la conversacion inicial: se abre
        # otra en lugar de fallar al arrancar. La terminal mueve solo su puntero propio;
        # Desktop mueve la activa del catalogo (NEXO-7d6.10.3).
        engine_factory.close_unused()
        initial_conversation_id = lifecycle.create(title="", activate=True).conversation_id
        engine_factory = LeasedEngineFactory(
            _build_engine_factory(
                workspace,
                data_root=str(resolved_root),
                working_directory=working_directory,
                bootstrap_conversation_id=initial_conversation_id,
            ),
            resolved_root,
        )
        bootstrap_engine = engine_factory.prime(initial_conversation_id)
    try:
        provider_registry = bootstrap_engine.provider_registry
        if provider_registry is None:
            raise RuntimeError("ProviderRegistry no disponible para el inventario Desktop")
        model_inventory = ModelInventoryService(
            settings=bootstrap_engine.settings,
            model_registry=bootstrap_engine.model_registry,
            provider_registry=provider_registry,
            ollama_client=bootstrap_engine.client,
            cloud_contact_policy=lambda profile: not is_cloud_egress_profile(profile),
        )
        ports: dict[str, Any] = {
            "lifecycle": lifecycle,
            "attachments": ConversationAttachmentServiceAdapter(
                scope_store,
                semantic_analyzer=local_semantic_analyzer_for(bootstrap_engine.client),
                restrict_attachment_sources=restrict_attachment_sources,
            ),
            "model_settings": ConversationModelSettingsAdapter(
                model_inventory,
                ConversationModelSettingsService(model_inventory),
                scope_store,
            ),
            "commands": PublicCommandCatalogAdapter(),
            "credentials": DesktopCredentialSettingsAdapter(bootstrap_engine.model_registry),
            "runtime_approvals": DurableRuntimeApprovalAdapter(),
            "workspace_authority": SharedWorkspaceLockAuthority(resolved_root),
        }
        return ProductionBridge(
            data_root=resolved_root,
            initial_conversation_id=initial_conversation_id,
            engine_factory=engine_factory,
            bootstrap_engine=bootstrap_engine,
            ports=ports,
        )
    except BaseException:
        engine_factory.close_unused()
        raise
