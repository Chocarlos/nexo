from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path
from typing import TypeVar

from nexo.config import Settings
from nexo.conversation_scope import CLI_CONVERSATION_ID, ConversationScope, ConversationScopeStore
from nexo.data_paths import adopt_legacy_data_dir_name
from nexo.platform_paths import default_nexo_data_dir

EngineT = TypeVar("EngineT", bound="EngineCreationMixin")


def _register_startup_project_or_raise(project_path: Path | str) -> None:
    from nexo.active_repos import ActiveRepoStartBlocked, register_startup_project

    blocked = register_startup_project(project_path)
    if blocked:
        raise ActiveRepoStartBlocked(blocked)


class EngineCreationMixin:
    """Constructores del engine fuera de la fachada monolitica."""

    @classmethod
    def create(cls: type[EngineT]) -> EngineT:
        settings = Settings()
        _register_startup_project_or_raise(settings.workspace_path)
        return cls._create_for_project(settings, settings.workspace_path)

    @classmethod
    def create_for_conversation(
        cls: type[EngineT],
        *,
        conversation_id: str | None = None,
        data_root: Path | None = None,
        primary_working_directory: Path | str | None = None,
        open_as_project: bool = False,
        resume_jobs: bool = True,
    ) -> EngineT:
        from nexo.app_factory import create_engine_for_conversation

        store = ConversationScopeStore(data_root)
        scope = store.get_or_create(conversation_id)
        if primary_working_directory is not None:
            if open_as_project:
                scope = scope.open_as_project(primary_working_directory, data_root=store.data_root)
                # El arranque con --workspace cuenta como activacion del repo
                # (NEXO-2a4.38): sin esto, volver a un repo arrancado antes de
                # abrir otro quedaba bloqueado por un limite nunca consumido.
                # Se registra antes de persistir el scope: si el limite comercial
                # lo rechaza, el scope conservado no adopta el proyecto bloqueado.
                _register_startup_project_or_raise(primary_working_directory)
            else:
                scope = scope.with_primary_working_directory(primary_working_directory)
            store.save(scope)
        elif scope.has_project and scope.primary_working_directory is not None:
            # Reinicio sobre el proyecto persistido de la conversacion: tambien
            # cuenta como repositorio activo.
            _register_startup_project_or_raise(scope.primary_working_directory)
        settings = Settings(workspace_path=_technical_root(scope))
        return create_engine_for_conversation(cls, settings, scope, store, resume_jobs=resume_jobs)

    @classmethod
    def _create_for_project(
        cls: type[EngineT],
        settings: Settings,
        project_path: Path,
        *,
        resume_jobs: bool = True,
        refresh_inventory: bool = True,
    ) -> EngineT:
        from nexo.app_factory import create_engine_for_project

        project_settings = replace(settings, workspace_path=Path(project_path).resolve())
        return create_engine_for_project(
            cls,
            project_settings,
            project_settings.workspace_path,
            resume_jobs=resume_jobs,
            refresh_inventory=refresh_inventory,
        )

    @classmethod
    def _create_for_conversation_scope(
        cls: type[EngineT],
        settings: Settings,
        scope: ConversationScope,
        store: ConversationScopeStore,
        *,
        resume_jobs: bool = True,
        refresh_inventory: bool = True,
    ) -> EngineT:
        from nexo.app_factory import create_engine_for_conversation

        conversation_settings = replace(settings, workspace_path=_technical_root(scope))
        return create_engine_for_conversation(
            cls,
            conversation_settings,
            scope,
            store,
            resume_jobs=resume_jobs,
            refresh_inventory=refresh_inventory,
        )

    @classmethod
    def create_readonly(
        cls: type[EngineT],
        *,
        conversation_id: str | None = CLI_CONVERSATION_ID,
        data_root: Path | None = None,
    ) -> EngineT:
        """Engine para comandos de solo-consulta: no reconcilia ni muta jobs.

        Sin refresh de inventario: status solo consulta el runtime y refrescar
        aqui recorreria y persistiria todo el repo (mismo criterio que
        _build_diagnostic_tools en app_factory).

        Consulta el runtime de la conversacion que usan ``nexo run`` y ``nexo ui``
        (``cli-default``), no el del proyecto del directorio actual: son almacenes
        distintos y status veia 0 jobs donde la conversacion tenia 1 (PJM#0256,
        NEXO-sv7.4). No crea la conversacion ni registra el repo como activo: si
        aun no existe, cae al runtime del proyecto como antes.
        """

        settings = Settings()
        existing = _existing_conversation_scope(conversation_id, data_root)
        if existing is not None:
            store, scope = existing
            return cls._create_for_conversation_scope(
                settings,
                scope,
                store,
                resume_jobs=False,
                refresh_inventory=False,
            )
        return cls._create_for_project(
            settings,
            settings.workspace_path,
            resume_jobs=False,
            refresh_inventory=False,
        )


def _existing_conversation_scope(
    conversation_id: str | None, data_root: Path | None
) -> tuple[ConversationScopeStore, ConversationScope] | None:
    if not conversation_id:
        return None
    root = data_root or default_nexo_data_dir()
    try:
        if (root.expanduser() / "conversations").is_dir():
            store = ConversationScopeStore(root)
            return store, store.load(conversation_id)
    except (OSError, ValueError):
        pass  # Scope ausente o ilegible: se consulta el runtime del proyecto.
    return None


def resolve_status_storage(settings: Settings) -> tuple[Path, Path, str | None]:
    """Devuelve workspace, almacen runtime e identidad sin crear un proyecto."""
    existing = _existing_conversation_scope(CLI_CONVERSATION_ID, None)
    if existing is not None:
        store, scope = existing
        project = scope.primary_working_directory
        root = project if scope.has_project and project is not None and project.is_dir() else scope.scratch_directory
        return root.resolve(), store.conversation_dir(scope.conversation_id) / "runtime", scope.conversation_id

    from nexo.project_context import ProjectContextManager

    root = ProjectContextManager._discover_root(settings.workspace_path.resolve())
    # Mismo layout que ProjectContextManager, incluida la carpeta heredada.
    project_id = hashlib.md5(str(root.absolute()).encode("utf-8")).hexdigest()
    data_dir = root / adopt_legacy_data_dir_name(root, settings.data_dir_name) / project_id
    return root, data_dir, None


def _technical_root(scope: ConversationScope) -> Path:
    if scope.has_project and scope.primary_working_directory is not None:
        return scope.primary_working_directory
    return scope.scratch_directory
