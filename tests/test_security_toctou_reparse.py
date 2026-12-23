from __future__ import annotations

import os
from pathlib import Path

import pytest

from nexo import file_mutation
from nexo.conversation_scope import PermissionMode
from tests.test_file_mutation_workspace_fences import Env
from tests.test_filesystem_services import _create_directory_link, _remove_directory_link


@pytest.mark.parametrize("tool", ["write_file", "apply_file_diff"])
def test_reparse_at_mutation_boundary_blocks_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    env = Env(tmp_path, PermissionMode.ACCEPT_EDITS)
    service = env.registry.file_mutation_service
    parent = env.working / "directory"
    parent.mkdir()
    target = parent / "fixture.txt"
    if tool == "apply_file_diff":
        target.write_text("base\n", encoding="utf-8")
    arguments = {
        "write_file": {"path": str(target), "content": "fixture\n"},
        "apply_file_diff": {"path": str(target), "diff": "@@ -1 +1 @@\n-base\n+fixture\n"},
    }
    revalidate = service.scope_resolver.revalidate
    lstat = Path.lstat

    def simulated_reparse(candidate: Path):
        metadata = lstat(candidate)
        if candidate == parent:
            from types import SimpleNamespace

            return SimpleNamespace(st_mode=metadata.st_mode, st_file_attributes=0x0400)
        return metadata

    def after_validation(resolved):
        refreshed = revalidate(resolved)
        monkeypatch.setattr(Path, "lstat", simulated_reparse)
        return refreshed

    monkeypatch.setattr(service.scope_resolver, "revalidate", after_validation)
    result = env.registry.execute(tool, _source="agent_runtime", **arguments[tool])
    assert result.status == "blocked"
    assert result.blocked_reason == "mutation_path_changed"
    if tool == "write_file":
        assert not target.exists()
    else:
        assert target.read_text(encoding="utf-8") == "base\n"
    assert not tuple(parent.glob("*.tmp"))


def test_preexisting_directory_link_is_rejected(tmp_path: Path) -> None:
    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    real_directory = env.working / "real"
    real_directory.mkdir()
    link = env.working / "link"
    _create_directory_link(link, real_directory)
    try:
        result = env.registry.execute(
            "write_file", path=str(link / "fixture.txt"), content="fixture", _source="agent_runtime"
        )
        assert result.status == "blocked"
        assert result.blocked_reason == "mutation_path_changed"
        assert not tuple(real_directory.iterdir())
    finally:
        _remove_directory_link(link)


def test_directory_link_inserted_after_validation_stops_before_the_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(tmp_path, PermissionMode.ACCEPT_EDITS)
    resolver = env.registry.filesystem_scope_resolver
    parent = env.working / "directory"
    parent.mkdir()
    previous = env.working / "previous"
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "fixture.txt"
    sentinel.write_text("fixture\n", encoding="utf-8")
    revalidate = resolver.revalidate
    called = []

    def after_validation(resolved):
        refreshed = revalidate(resolved)
        parent.rename(previous)
        _create_directory_link(parent, outside)
        return refreshed

    def record_write(*args: object, **kwargs: object) -> None:
        called.append(True)

    monkeypatch.setattr(resolver, "revalidate", after_validation)
    monkeypatch.setattr(file_mutation, "atomic_write_text", record_write)
    monkeypatch.setattr(file_mutation, "_atomic_write_relative", record_write)
    try:
        result = env.registry.execute(
            "write_file", path=str(parent / sentinel.name), content="fixture", _source="agent_runtime"
        )
        assert result.status == "blocked" and result.blocked_reason == "mutation_path_changed"
        assert not called
        assert sentinel.read_text(encoding="utf-8") == "fixture\n"
        assert not tuple(outside.glob("*.tmp"))
    finally:
        if previous.exists() and os.path.lexists(parent):
            _remove_directory_link(parent)


def test_failed_publication_cleans_up_temporary_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path, PermissionMode.ACCEPT_EDITS)
    target = env.working / "fixture.txt"

    def unavailable_destination(*args: object, **kwargs: object) -> None:
        raise OSError("simulated publication failure")

    monkeypatch.setattr(os, "replace", unavailable_destination)
    result = env.registry.execute("write_file", path=str(target), content="fixture", _source="agent_runtime")
    assert result.status == "failed"
    assert not target.exists()
    assert not tuple(env.working.glob("*.tmp"))


def test_move_path_blocks_destination_link_swap_under_mutation_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(tmp_path, PermissionMode.ACCEPT_EDITS)
    source = env.working / "source.txt"
    source.write_text("payload\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "target.txt"
    sentinel.write_text("sentinel\n", encoding="utf-8")
    dest_dir = env.working / "dest"
    dest_dir.mkdir()
    real_dest_dir = env.working / "dest_real"
    revalidate = env.registry.filesystem_scope_resolver.revalidate
    called = False

    def swap_after_revalidate(resolved):
        nonlocal called
        refreshed = revalidate(resolved)
        if not called and resolved.lexical_path == dest_dir / "target.txt":
            called = True
            dest_dir.rename(real_dest_dir)
            _create_directory_link(dest_dir, outside)
        return refreshed

    monkeypatch.setattr(env.registry.filesystem_scope_resolver, "revalidate", swap_after_revalidate)
    try:
        result = env.registry.execute(
            "move_path",
            source=str(source),
            destination=str(dest_dir / "target.txt"),
            _source="agent_runtime",
        )
        assert result.status == "blocked"
        assert result.blocked_reason == "mutation_path_changed"
        assert source.read_text(encoding="utf-8") == "payload\n"
        assert sentinel.read_text(encoding="utf-8") == "sentinel\n"
    finally:
        if real_dest_dir.exists() and os.path.lexists(dest_dir):
            _remove_directory_link(dest_dir)


def test_reparse_detection_works_without_path_is_junction_for_py310_compat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nexo.bridge.handlers.library_actions_packages import package_state
    from nexo.live_file_search import FileSearchMode, LiveFileSearchService

    env = Env(tmp_path, PermissionMode.ASK)
    real_dir = env.working / "real_target"
    real_dir.mkdir()
    (real_dir / "secret.txt").write_text("hidden-needle", encoding="utf-8")
    link = env.working / "junc_escape"
    _create_directory_link(link, real_dir)
    # Simula Python 3.10/3.11 donde Path.is_junction no existe.
    monkeypatch.delattr(Path, "is_junction", raising=False)
    try:
        resolved = env.registry.filesystem_scope_resolver.resolve(link / "secret.txt")
        assert resolved.traversed_link is True
        assert resolved.link_kind in {"symlink", "junction"}
        assert resolved.link_path == link

        search = LiveFileSearchService(env.registry.filesystem_scope_resolver, env.registry.conversation_scope_store)
        response = search.search_files("hidden-needle", roots=[env.working], mode=FileSearchMode.CONTENT, time_budget=5)
        assert all(link not in item.path.parents and item.path != link for item in response.results)

        pkg_root = env.working / "pkg"
        pkg_root.mkdir()
        pkg_link = pkg_root / "linked_dir"
        _create_directory_link(pkg_link, real_dir)
        state_file = env.working / "state.json"
        state_file.write_text("{}", encoding="utf-8")
        try:
            with pytest.raises(ValueError, match="enlaces"):
                package_state(pkg_root, state_file)
        finally:
            _remove_directory_link(pkg_link)
    finally:
        _remove_directory_link(link)


@pytest.mark.parametrize("operation", ["create", "replace", "delete", "rename"])
def test_repo_patcher_blocks_junction_swap_between_snapshot_and_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    from nexo.filesystem_scope import MutationPathChangedError
    from nexo.patcher import PatchOperation, PendingPatch, ProposedFileChange, RepoPatcher

    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    root = env.context.profile.root_path
    sub = root / "sub"
    sub.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "target.py"
    sentinel.write_text("SENTINEL = True\n", encoding="utf-8")
    real_backup = root / "sub_real"

    if operation in {"replace", "delete"}:
        (sub / "target.py").write_text("ORIGINAL = True\n", encoding="utf-8")
    if operation == "rename":
        src = root / "src.py"
        src.write_text("SRC = True\n", encoding="utf-8")
        change = ProposedFileChange(
            path="src.py",
            new_path="sub/target.py",
            content="NEW = True\n",
            operation=PatchOperation.RENAME,
        )
    elif operation == "delete":
        change = ProposedFileChange(path="sub/target.py", content="", operation=PatchOperation.DELETE)
    elif operation == "create":
        change = ProposedFileChange(path="sub/target.py", content="PWNED = True\n", operation=PatchOperation.CREATE)
    else:
        change = ProposedFileChange(path="sub/target.py", content="PWNED = True\n", operation=PatchOperation.REPLACE)

    patcher = RepoPatcher(env.context)
    orig_snapshot = patcher.snapshot

    def swap_after_snapshot(pending):
        snap = orig_snapshot(pending)
        if sub.exists() and not real_backup.exists():
            sub.rename(real_backup)
            _create_directory_link(sub, outside)
        return snap

    monkeypatch.setattr(patcher, "snapshot", swap_after_snapshot)
    try:
        with pytest.raises(MutationPathChangedError):
            patcher.apply(PendingPatch(changes=(change,)))
        assert sentinel.read_text(encoding="utf-8") == "SENTINEL = True\n"
        assert not tuple(outside.glob("*.tmp"))
        if operation == "rename":
            assert (root / "src.py").read_text(encoding="utf-8") == "SRC = True\n"
    finally:
        if real_backup.exists() and os.path.lexists(sub):
            _remove_directory_link(sub)
        if real_backup.exists() and not os.path.lexists(sub):
            real_backup.rename(sub)


@pytest.mark.parametrize("operation", ["create", "replace", "delete", "rename"])
def test_repo_patcher_blocks_identity_drift_and_cleans_temp_inside_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    from nexo.filesystem_scope import GuardedParent, MutationPathChangedError
    from nexo.patcher import PatchOperation, PendingPatch, ProposedFileChange, RepoPatcher

    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    root = env.context.profile.root_path
    sub = root / "sub"
    sub.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "target.py"
    sentinel.write_text("SENTINEL = True\n", encoding="utf-8")

    if operation in {"replace", "delete"}:
        (sub / "target.py").write_text("ORIGINAL = True\n", encoding="utf-8")
    if operation == "rename":
        (root / "src.py").write_text("SRC = True\n", encoding="utf-8")
        change = ProposedFileChange(
            path="src.py",
            new_path="sub/target.py",
            content="NEW = True\n",
            operation=PatchOperation.RENAME,
        )
    elif operation == "delete":
        change = ProposedFileChange(path="sub/target.py", content="", operation=PatchOperation.DELETE)
    elif operation == "create":
        change = ProposedFileChange(path="sub/target.py", content="PWNED = True\n", operation=PatchOperation.CREATE)
    else:
        change = ProposedFileChange(path="sub/target.py", content="PWNED = True\n", operation=PatchOperation.REPLACE)

    patcher = RepoPatcher(env.context)
    # Prohibe cualquier segunda resolucion absoluta tras adquirir el guard en `_apply_change`.
    monkeypatch.setattr(
        patcher,
        "_absolute_path",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("no debe re-resolver rutas absolutas")),
    )

    wrapped_verify = GuardedParent.verify
    drift_armed = False

    def verify_with_simulated_swap(self: GuardedParent) -> None:
        wrapped_verify(self)
        if drift_armed and self.leaf_name == "target.py":
            raise MutationPathChangedError("swap simulado antes del commit")

    orig_stat_leaf = GuardedParent.stat_leaf

    def trigger_commit_leaf_swap(self: GuardedParent, temp_name: str, *, exist_ok: bool) -> None:
        # El padre sigue verificado, pero el leaf aparece sustituido justo antes del os.replace final -> limpia .tmp.
        raise MutationPathChangedError("leaf sustituido antes de commit")

    if operation in {"create", "replace"}:
        monkeypatch.setattr(GuardedParent, "_commit_replace", trigger_commit_leaf_swap)
    else:

        def trigger_drift(self: GuardedParent, *, allow_missing: bool):
            nonlocal drift_armed
            res = orig_stat_leaf(self, allow_missing=allow_missing)
            if self.leaf_name == "target.py":
                drift_armed = True
            return res

        monkeypatch.setattr(GuardedParent, "verify", verify_with_simulated_swap)
        monkeypatch.setattr(GuardedParent, "stat_leaf", trigger_drift)

    with pytest.raises(MutationPathChangedError):
        patcher.apply(PendingPatch(changes=(change,)))

    assert sentinel.read_text(encoding="utf-8") == "SENTINEL = True\n"
    # El padre verificado sigue intacto y limpia el temporal sin fuga.
    assert not tuple(sub.glob("*.tmp"))
    assert not tuple(outside.glob("*.tmp"))


def test_repo_patcher_restore_and_leaf_symlink_and_surfaces_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from nexo.agent_actions import ActionExecutor, AgentActionParser
    from nexo.filesystem_scope import MutationPathChangedError
    from nexo.patch_record import PatchRecordStore, hash_paths
    from nexo.patch_snapshot_store import PatchSnapshotStore
    from nexo.patcher import PatchOperation, PatchSnapshot, PendingPatch, ProposedFileChange, RepoPatcher, SnapshotEntry

    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    root = env.context.profile.root_path
    sub = root / "sub"
    sub.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "victim.py"
    sentinel.write_text("KEEP_ME\n", encoding="utf-8")
    real_backup = root / "sub_real"

    store = PatchRecordStore.for_data_dir(env.context.profile.data_dir)
    snap_store = PatchSnapshotStore.for_data_dir(env.context.profile.data_dir)
    patcher = RepoPatcher(env.context, record_store=store, snapshot_store=snap_store)

    # 1. Restore preexistente con junction hacia fuera bloquea sin borrar outside/victim.py.
    sub.rename(real_backup)
    _create_directory_link(sub, outside)
    try:
        with pytest.raises(MutationPathChangedError):
            patcher.restore(PatchSnapshot(entries=(SnapshotEntry(path="sub/victim.py", existed=False, content=""),)))
        assert sentinel.read_text(encoding="utf-8") == "KEEP_ME\n"
        # `hash_paths` y `_read_text_for_edit` tampoco cruzan enlaces internos/externos.
        with pytest.raises(MutationPathChangedError):
            hash_paths(root, ("sub/victim.py",))
        with pytest.raises(MutationPathChangedError):
            patcher._read_text_for_edit("sub/victim.py")
        # `ActionExecutor` rechaza enlace preexistente y tambien swap posterior al assess -> `mutation_path_changed`.
        real_executor = ActionExecutor(
            project_context=env.context,
            patcher=patcher,
            permission_scope_resolver=env.registry.filesystem_scope_resolver,
        )
        act = AgentActionParser().parse(
            '{"action_id":"a1","action_type":"apply_patch","args":{"changes":[{"path":"sub/victim.py","operation":"replace","content":"x=1\\n"}]}}'
        )[0]
        res_pre = real_executor.execute(act, job_id="job-toctou-pre")
        assert res_pre.action.status == "blocked"
        assert res_pre.blocked_reason == "policy_denied"
        assert sentinel.read_text(encoding="utf-8") == "KEEP_ME\n"
    finally:
        if real_backup.exists() and os.path.lexists(sub):
            _remove_directory_link(sub)
        if real_backup.exists() and not os.path.lexists(sub):
            real_backup.rename(sub)

    # Swap justo despues de assess/permiso dentro de ActionExecutor -> blocked_reason == "mutation_path_changed".
    orig_pre_hashes = patcher.pre_hashes_for

    def swap_after_pre_hashes(pending):
        hashes = orig_pre_hashes(pending)
        if sub.exists() and not real_backup.exists():
            sub.rename(real_backup)
            _create_directory_link(sub, outside)
        return hashes

    monkeypatch.setattr(patcher, "pre_hashes_for", swap_after_pre_hashes)
    try:
        act_swap = AgentActionParser().parse(
            '{"action_id":"a2","action_type":"apply_patch","args":{"changes":[{"path":"sub/victim.py","operation":"replace","content":"x=2\\n"}]}}'
        )[0]
        res = real_executor.execute(act_swap, job_id="job-toctou-swap")
        assert res.action.status == "blocked"
        assert res.blocked_reason == "mutation_path_changed"
        assert sentinel.read_text(encoding="utf-8") == "KEEP_ME\n"
    finally:
        monkeypatch.undo()
        if real_backup.exists() and os.path.lexists(sub):
            _remove_directory_link(sub)
            real_backup.rename(sub)

    # Misma proteccion por AgentToolRegistry (`apply_patch` / `rollback_patch`) cuando hay swap post-snapshot.
    from nexo.tools import AgentToolRegistry

    registry = AgentToolRegistry(
        project_context=env.context,
        inventory=env.registry.inventory,
        patcher=patcher,
        shell_runner=env.registry.shell_runner,
        filesystem_scope_resolver=env.registry.filesystem_scope_resolver,
    )
    orig_reg_snapshot = patcher.snapshot

    def swap_for_registry(pending):
        snap = orig_reg_snapshot(pending)
        if sub.exists() and not real_backup.exists():
            sub.rename(real_backup)
            _create_directory_link(sub, outside)
        return snap

    monkeypatch.setattr(patcher, "snapshot", swap_for_registry)
    try:
        reg_res = registry.execute(
            "apply_patch",
            pending_patch=PendingPatch(
                changes=(ProposedFileChange(path="sub/victim.py", operation=PatchOperation.REPLACE, content="x=3\n"),)
            ),
            approved=True,
            _source="agent_runtime",
        )
        assert reg_res.status == "blocked"
        assert reg_res.blocked_reason == "mutation_path_changed"
        assert sentinel.read_text(encoding="utf-8") == "KEEP_ME\n"
    finally:
        monkeypatch.undo()
        if real_backup.exists() and os.path.lexists(sub):
            _remove_directory_link(sub)
            real_backup.rename(sub)

    # 2. Leaf symlink simulado (dangling o reparse 0x0400) bloqueado incluso si target.exists() seria False.
    real_lstat = Path.lstat
    dangling_leaf = sub / "dangling.py"

    def fake_dangling_lstat(path_obj: Path):
        if path_obj == dangling_leaf:
            return SimpleNamespace(st_mode=0o100644, st_file_attributes=0x0400, st_dev=1, st_ino=99, st_size=0)
        return real_lstat(path_obj)

    monkeypatch.setattr(Path, "lstat", fake_dangling_lstat)
    with pytest.raises(MutationPathChangedError):
        patcher.apply(
            PendingPatch(
                changes=(ProposedFileChange(path="sub/dangling.py", content="x=1\n", operation=PatchOperation.CREATE),)
            )
        )
    monkeypatch.undo()

    # 3. `restore_patch_by_id` bloquea si una carpeta pasa a junction antes de revertir.
    clean_file = sub / "ok.py"
    clean_file.write_text("v1\n", encoding="utf-8")
    p = PendingPatch(changes=(ProposedFileChange(path="sub/ok.py", content="v2\n", operation=PatchOperation.REPLACE),))
    pre = patcher.pre_hashes_for(p)
    applied = patcher.apply(p)
    rec = patcher.record_apply(p, applied, pre_hashes=pre)
    assert rec is not None
    sub.rename(real_backup)
    _create_directory_link(sub, outside)
    try:
        with pytest.raises(MutationPathChangedError):
            patcher.restore_patch_by_id(rec.patch_id)
    finally:
        if real_backup.exists() and os.path.lexists(sub):
            _remove_directory_link(sub)
        if real_backup.exists() and not os.path.lexists(sub):
            real_backup.rename(sub)


def test_repo_patcher_partial_apply_rollback_guards_when_directory_swapped_mid_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nexo.patcher import PatchOperation, PendingPatch, ProposedFileChange, RepoPatcher

    env = Env(tmp_path, PermissionMode.AUTOMATIC)
    root = env.context.profile.root_path
    pkg = root / "pkg"
    pkg.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "a.py"
    sentinel.write_text("OUTSIDE_UNTOUCHED\n", encoding="utf-8")
    real_backup = root / "pkg_real"

    patcher = RepoPatcher(env.context)
    orig_apply_change = patcher._apply_change
    step = 0

    def swap_on_second(change):
        nonlocal step
        step += 1
        if step == 1:
            return orig_apply_change(change)
        # Antes del segundo cambio, reemplaza `pkg` por junction hacia `outside` y falla.
        pkg.rename(real_backup)
        _create_directory_link(pkg, outside)
        raise OSError("boom mid-apply")

    monkeypatch.setattr(patcher, "_apply_change", swap_on_second)
    try:
        pending = PendingPatch(
            changes=(
                ProposedFileChange(path="pkg/a.py", content="NEW_A\n", operation=PatchOperation.CREATE),
                ProposedFileChange(path="pkg/b.py", content="NEW_B\n", operation=PatchOperation.CREATE),
            )
        )
        with pytest.raises(RuntimeError):
            patcher.apply(pending)
        assert sentinel.read_text(encoding="utf-8") == "OUTSIDE_UNTOUCHED\n"
    finally:
        if real_backup.exists() and os.path.lexists(pkg):
            _remove_directory_link(pkg)
