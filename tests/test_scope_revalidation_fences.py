from __future__ import annotations

from pathlib import Path

from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.file_mutation import FileMutationService
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.inventory import ProjectInventory
from nexo.mcp_adapter import McpAdapter
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tools import AgentToolRegistry


def _surface(tmp_path: Path, mode: PermissionMode, *, extra: Path | None = None):
    """Una superficie (adapter MCP) abierta sobre una conversacion persistida."""
    working = tmp_path / "working"
    working.mkdir(exist_ok=True)
    store = ConversationScopeStore(tmp_path / "data")
    scope = store.create("conv-a01").with_primary_working_directory(working)
    if extra is not None:
        scope = scope.with_additional_working_directory(extra)
    scope = scope.with_permission_mode(mode, warning_accepted=mode is PermissionMode.AUTOMATIC)
    store.save(scope)
    context = ProjectContextManager.from_conversation_scope(
        scope, store.conversation_dir(scope.conversation_id) / "runtime", ".chatbot_data"
    )
    resolver = FilesystemScopeResolver(context, scope)
    registry = AgentToolRegistry(
        project_context=context,
        inventory=ProjectInventory(
            project_context=context, index_file=context.profile.index_file, max_file_chars=100_000
        ),
        patcher=RepoPatcher(context),
        shell_runner=SafeShellRunner(working, timeout_seconds=5),
        filesystem_scope_resolver=resolver,
        conversation_scope_store=store,
    )
    adapter = McpAdapter(tool_registry=registry, enabled=True)
    return adapter, store, working, resolver


def test_a01_http_revokes_automatic_before_next_mcp_write(tmp_path: Path) -> None:
    adapter, store, working, _ = _surface(tmp_path, PermissionMode.AUTOMATIC)
    outside = tmp_path / "outside" / "a.txt"

    # El adapter abierto en automatic escribe fuera de las carpetas activas.
    first = adapter.call_tool("write_file", args={"path": str(outside), "content": "uno\n"})
    assert first.status == "ok", first
    assert outside.read_text(encoding="utf-8") == "uno\n"

    # Otra superficie (HTTP) revoca automatic->ask y lo persiste.
    store.update("conv-a01", lambda s: s.with_permission_mode(PermissionMode.ASK))

    second = adapter.call_tool("write_file", args={"path": str(outside), "content": "dos\n"})
    assert second.status == "approval_required", second
    assert outside.read_text(encoding="utf-8") == "uno\n"


def test_a01_removed_directory_invalidates_previous_grant(tmp_path: Path) -> None:
    extra = tmp_path / "extra"
    extra.mkdir()
    adapter, store, _, _ = _surface(tmp_path, PermissionMode.ASK, extra=extra)
    target = extra / "n.txt"
    target.write_text("previo", encoding="utf-8")  # sobrescribir exige aprobacion en ask
    args = {"path": str(target), "content": "x\n"}

    pending = adapter.call_tool("write_file", args=args)
    assert pending.status == "approval_required", pending
    assert adapter.broker.approve(pending.approval_id, confirmation_token="mcp write_file")
    # Otra superficie retira el directorio antes de que el host reintente.
    store.update("conv-a01", lambda s: s.without_working_directory(extra))

    retry = adapter.call_tool("write_file", args=args, approval_id=pending.approval_id)
    assert retry.status in {"blocked", "approval_required"}, retry
    assert retry.status != "ok"
    assert target.read_text(encoding="utf-8") == "previo"


def test_a01_stale_approved_flag_is_not_a_grant_after_revocation(tmp_path: Path) -> None:
    adapter, store, _, resolver = _surface(tmp_path, PermissionMode.AUTOMATIC)
    service = FileMutationService(resolver)
    outside = tmp_path / "outside" / "b.txt"
    store.update("conv-a01", lambda s: s.with_permission_mode(PermissionMode.ASK))

    # Un approved=True arrastrado de antes (sin previsualizacion bajo ask) no autoriza.
    result = service.write_file(outside, "stale\n", approved=True)
    assert result.status == "needs_approval"
    assert not outside.exists()


def test_a01_isolated_job_clone_follows_revocation(tmp_path: Path) -> None:
    from nexo.agent_actions import ActionExecutor

    adapter, store, _, resolver = _surface(tmp_path, PermissionMode.AUTOMATIC)
    executor = ActionExecutor(
        project_context=resolver.project_context,
        permission_scope_resolver=resolver,
        tool_registry=adapter._tools,
    )
    isolated = tmp_path / "isolated"
    isolated.mkdir()
    clone = executor.clone_for_workspace(isolated)
    clone_resolver = clone.permission_scope_resolver
    assert clone_resolver is not None
    clone_scope = clone_resolver.conversation_scope
    assert clone_scope is not None
    assert clone_scope.permission_mode is PermissionMode.AUTOMATIC
    assert clone_scope.primary_working_directory == clone.project_context.profile.root_path
    assert clone_scope.additional_working_directories == ()
    target = isolated / "result.txt"
    service = FileMutationService(clone_resolver)
    assert service.write_file(target, "authorized\n").status == "ok"

    # Revocacion desde otra superficie mientras el job aislado sigue vivo.
    store.update("conv-a01", lambda s: s.with_permission_mode(PermissionMode.ASK))

    revoked = clone_resolver.conversation_scope
    assert revoked is not None and revoked.permission_mode is PermissionMode.ASK
    assert service.write_file(target, "late\n", approved=True).status == "needs_approval"
    assert target.read_text(encoding="utf-8") == "authorized\n"


def test_a01_missing_persisted_scope_fails_closed(tmp_path: Path) -> None:
    _, store, _, resolver = _surface(tmp_path, PermissionMode.AUTOMATIC)
    fresh = resolver.conversation_scope
    assert fresh is not None and fresh.permission_mode is PermissionMode.AUTOMATIC

    store.scope_file("conv-a01").unlink()

    degraded = resolver.conversation_scope
    assert degraded is not None and degraded.permission_mode is PermissionMode.ASK


def test_a01_unchanged_scope_file_is_not_reparsed(tmp_path: Path, monkeypatch) -> None:
    _, store, working, resolver = _surface(tmp_path, PermissionMode.AUTOMATIC)
    assert resolver.conversation_scope is not None  # primera lectura: fija la identidad del fichero
    calls = []
    original = store.load
    monkeypatch.setattr(store, "load", lambda cid: calls.append(cid) or original(cid))

    for index in range(50):
        resolver.resolve(working / f"f{index}.txt")
    assert calls == []

    store.update("conv-a01", lambda s: s.with_permission_mode(PermissionMode.ASK))
    calls.clear()  # update() relee internamente; solo cuenta la relectura del resolver
    assert resolver.conversation_scope.permission_mode is PermissionMode.ASK
    assert resolver.conversation_scope.permission_mode is PermissionMode.ASK
    assert len(calls) == 1
