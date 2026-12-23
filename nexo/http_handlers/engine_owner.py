"""Unico propietario del estado de proyecto activo del servidor HTTP (A09).

El handler HTTP expone ``engine``, ``runtime``, ``tool_registry``, ``model_registry``
y ``workspace_root`` como atributos de clase, y el worker de ``POST /tick`` y el
daemon ejecutan ``runtime.tick``. Cambiar de proyecto debe mover todo a la vez:
si no, ``POST /jobs`` crea el job en el runtime B mientras ``/tick`` sigue
procesando el A y el job se queda en ``queued``.

``HttpEngineOwner`` es el unico sitio que escribe esos atributos. Calcula la
instantanea completa ANTES de tocar nada (si falla, el estado anterior queda
intacto) y despues la aplica bajo un lock.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nexo.http_handlers.tick_worker import CoalescingTickWorker


@dataclass(frozen=True)
class _ProjectView:
    engine: Any
    runtime: Any
    tool_registry: Any
    model_registry: Any
    workspace_root: Path | None


def _engine_workspace_root(engine: Any) -> Path | None:
    profile = getattr(getattr(engine, "project_context", None), "profile", None)
    root = getattr(profile, "root_path", None)
    if root is None:
        root = getattr(getattr(engine, "settings", None), "workspace_path", None)
    return Path(root) if root else None


class HttpEngineOwner:
    def __init__(self, handler_cls: type, tick_worker: CoalescingTickWorker | None = None) -> None:
        self._handler_cls = handler_cls
        self._tick_worker = tick_worker
        self._lock = threading.RLock()

    @property
    def engine(self) -> Any:
        return getattr(self._handler_cls, "engine", None)

    def set_workspace_root(self, root: Path) -> None:
        """Actualiza solo la raiz cuando no hay engine cableado (modo degradado)."""
        with self._lock:
            self._handler_cls.workspace_root = root

    def adopt_engine(self, engine: Any, root: Path | None = None) -> None:
        """Sustituye el engine entero (``workspace/open``)."""
        self._apply(self._view_of(engine, root))

    def resync(self, root: Path | None = None) -> None:
        """Realinea runtime, registries, raiz y tick con el engine actual.

        Lo usa ``conversation/project``, donde el engine se adopta in-place y su
        runtime cambia sin que el handler se entere.
        """
        engine = self.engine
        if engine is None:
            return
        self._apply(self._view_of(engine, root))

    @staticmethod
    def _view_of(engine: Any, root: Path | None) -> _ProjectView:
        runtime = engine.agent_runtime
        if not callable(getattr(runtime, "tick", None)):
            raise ValueError("el runtime del engine no expone tick()")
        return _ProjectView(
            engine=engine,
            runtime=runtime,
            tool_registry=getattr(engine, "tool_registry", None),
            model_registry=getattr(engine, "model_registry", None),
            workspace_root=root if root is not None else _engine_workspace_root(engine),
        )

    def _apply(self, view: _ProjectView) -> None:
        with self._lock:
            cls = self._handler_cls
            cls.engine = view.engine
            cls.runtime = view.runtime
            cls.tool_registry = view.tool_registry
            cls.model_registry = view.model_registry
            cls.workspace_root = view.workspace_root
            if self._tick_worker is not None:
                self._tick_worker.rebind(view.runtime.tick)


def engine_owner_for(handler: Any) -> HttpEngineOwner:
    """Propietario del servidor del handler; crea uno para handlers sueltos (tests)."""
    cls = handler.__class__
    owner = getattr(cls, "engine_owner", None)
    if owner is None:
        owner = HttpEngineOwner(cls, getattr(cls, "tick_worker", None))
        cls.engine_owner = owner
    return owner
