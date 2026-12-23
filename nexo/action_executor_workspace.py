"""Rebind action services to a mission workspace without retaining base writers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from nexo.command_execution import RunCommandService
from nexo.conversation_scope import ConversationScope, ConversationScopeStore
from nexo.data_paths import workspace_data_dir
from nexo.execution_isolation import known_isolation
from nexo.filesystem_scope import FilesystemScopeResolver, ResolvedFilesystemPath
from nexo.inventory import ProjectInventory
from nexo.live_file_search import LiveFileSearchService
from nexo.lsp.manager import LspManager
from nexo.patcher import RepoPatcher
from nexo.platform_volumes import PlatformVolume, PlatformVolumeProvider
from nexo.post_patch import PostPatchVerifier
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tools import AgentToolRegistry
from nexo.validator import ResponseValidator

if TYPE_CHECKING:
    from nexo.agent_actions import ActionExecutor


class WorktreeScopeResolver(FilesystemScopeResolver):
    """Permission changes remain live; file paths stay inside the isolated root."""

    def resolve(self, raw_path: Path | str, *, cwd: Path | None = None) -> ResolvedFilesystemPath:
        resolved = super().resolve(raw_path, cwd=cwd)
        if not resolved.canonical_path.is_relative_to(self.project_context.profile.root_path):
            raise PermissionError("La ruta sale del worktree aislado de la mision.")
        return resolved


class WorktreeVolumeProvider(PlatformVolumeProvider):
    def __init__(self, root: Path) -> None:
        self.root = root

    def list_roots(
        self,
        *,
        include_removable: bool = False,
        include_network: bool = False,
        explicit_roots: tuple[Path, ...] = (),
    ) -> tuple[PlatformVolume, ...]:
        selected = tuple(path.resolve() for path in explicit_roots) or (self.root,)
        if any(not path.is_relative_to(self.root) for path in selected):
            raise PermissionError("La raiz sale del worktree aislado de la mision.")
        return tuple(PlatformVolume(path, path.name, "fixed", path.is_dir()) for path in selected)


class WorktreeFileSearchService(LiveFileSearchService):
    def _select_roots(self, roots: Sequence[Path | str] | None) -> tuple[Path, ...]:
        return tuple(self.scope_resolver.resolve(path).canonical_path for path in super()._select_roots(roots))


def clone_action_executor(executor: ActionExecutor, workspace_path: Path) -> ActionExecutor:
    from nexo.agent_actions import ActionExecutor

    original = executor.tool_registry
    context = ProjectContextManager.from_project_path(
        Path(workspace_path),
        workspace_data_dir(Path(workspace_path)).name,
        ignored_dirs=executor.project_context.ignored_dirs,
        max_scan_depth=executor.project_context.max_scan_depth,
    )
    old_inventory = executor.inventory or (original.inventory if original else None)
    old_runner = executor.shell_runner or (original.shell_runner if original else None)
    old_patcher = executor.patcher or (original.patcher if original else None)
    old_verifier = executor.verifier or (original.verifier if original else None)
    parent_scope = executor.permission_scope_resolver or (original.filesystem_scope_resolver if original else None)
    locks = executor.workspace_locks or (original.workspace_locks if original else None)
    ledger = executor.tool_evidence_ledger or (original.tool_evidence_ledger if original else None)
    embeddings = executor.embedding_store or (original.embedding_store if original else None)
    inventory = (
        ProjectInventory(
            project_context=context,
            index_file=context.profile.index_file,
            max_file_chars=old_inventory.max_file_chars,
            max_index_files=old_inventory.max_index_files,
        )
        if old_inventory is not None
        else None
    )
    runner = (
        SafeShellRunner(
            context.profile.root_path,
            timeout_seconds=old_runner.timeout_seconds,
            isolation=known_isolation(old_runner),
            risk_profile=str(getattr(old_runner.risk_policy, "risk_profile", "") or ""),
        )
        if old_runner is not None
        else None
    )
    patcher = (
        RepoPatcher(
            context,
            record_store=old_patcher.record_store,
            snapshot_store=old_patcher.snapshot_store,
            risk_profile=str(getattr(old_patcher.risk_policy, "risk_profile", "") or ""),
        )
        if old_patcher is not None
        else None
    )
    if patcher is not None:
        patcher.workspace_locks = locks
    verifier = (
        PostPatchVerifier(
            inventory=inventory,
            validator=ResponseValidator(project_context=context, inventory=inventory, patcher=patcher),
            shell_runner=runner,
            activity_logger=old_verifier.activity_logger,
        )
        if old_verifier is not None and inventory is not None and patcher is not None and runner is not None
        else None
    )

    # El LSP del clon apunta al root del worktree y hereda perfil de riesgo y
    # aislamiento del runner clonado. Sin code_graph: el grafo de la base indexa
    # otro arbol y respondera con rutas que no existen aqui.
    lsp_manager = (
        LspManager(
            context.profile.root_path,
            risk_policy=getattr(runner, "risk_policy", None),
            isolation=known_isolation(runner),
        )
        if executor.lsp_manager is not None
        else None
    )

    def isolated(scope: ConversationScope) -> ConversationScope:
        return replace(
            scope,
            primary_working_directory=context.profile.root_path,
            scratch_directory=context.profile.data_dir / "scratch",
            additional_working_directories=(),
        )

    resolver = (
        WorktreeScopeResolver(context, parent=parent_scope, projection=isolated) if parent_scope is not None else None
    )
    commands = (
        RunCommandService(
            resolver,
            max_output_chars=executor.max_output_chars,
            risk_policy=getattr(runner, "risk_policy", None),
            isolation=known_isolation(runner),
        )
        if resolver is not None
        else None
    )
    registry = None
    if (
        original is not None
        and inventory is not None
        and patcher is not None
        and runner is not None
        and resolver is not None
    ):
        volumes = WorktreeVolumeProvider(context.profile.root_path)
        search_scope = resolver.conversation_scope
        search = None
        if search_scope is not None:
            # Cursores y active_search_ids pertenecen al worktree; nunca resetear
            # ni reanudar una busqueda de la conversacion base al clonar.
            search_store = ConversationScopeStore(context.profile.data_dir / "search_scope")
            local_scope = search_store.create(search_scope.conversation_id)
            search_store.save(
                replace(search_scope, scratch_directory=local_scope.scratch_directory, active_search_ids=())
            )
            search = WorktreeFileSearchService(
                resolver,
                search_store,
                volume_provider=volumes,
                extraction_registry=original.file_extraction_registry,
            )
        registry = AgentToolRegistry(
            project_context=context,
            inventory=inventory,
            patcher=patcher,
            shell_runner=runner,
            verifier=verifier,
            tool_evidence_ledger=ledger,
            embedding_store=embeddings,
            event_bus=original.event_bus,
            filesystem_scope_resolver=resolver,
            file_extraction_registry=original.file_extraction_registry,
            platform_volume_provider=volumes,
            live_file_search_service=search,
            workspace_locks=locks,
            run_command_service=commands,
            tool_approval_broker=original.tool_approval_broker,
            max_read_chars=executor.max_read_chars,
            max_output_chars=executor.max_output_chars,
            risk_profile=original._risk_profile,
            operational_memory=getattr(original, "operational_memory", None),
        )
    return ActionExecutor(
        project_context=context,
        inventory=inventory,
        shell_runner=runner,
        patcher=patcher,
        verifier=verifier,
        tool_evidence_ledger=ledger,
        embedding_store=embeddings,
        workspace_locks=locks,
        lsp_manager=lsp_manager,
        permission_scope_resolver=resolver,
        run_command_service=commands,
        tool_registry=registry,
        max_read_chars=executor.max_read_chars,
        max_output_chars=executor.max_output_chars,
    )
