from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from nexo.command_execution import CommandExecutionResult, RunCommandService
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.file_mutation import FileMutationService, apply_unified_diff
from nexo.filesystem_scope import FilesystemLocation, FilesystemScopeResolver
from nexo.live_file_search import FileSearchMode, LiveFileSearchService
from nexo.platform_volumes import PlatformVolumeProvider
from nexo.project_context import ProjectContextManager


def _create_directory_link(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except OSError:
        if sys.platform != "win32":
            raise
    result = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise OSError(f"No se pudo crear junction de prueba: {result.stderr or result.stdout}")


def _remove_directory_link(link: Path) -> None:
    if link.is_symlink():
        link.unlink()
    else:
        link.rmdir()


def _process_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        process = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # type: ignore[attr-defined]
        if not process:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(process, ctypes.byref(exit_code)):  # type: ignore[attr-defined]
                return False
            return exit_code.value == 259
        finally:
            ctypes.windll.kernel32.CloseHandle(process)  # type: ignore[attr-defined]
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _force_kill_test_process(pid: int) -> None:
    if not _process_alive(pid):
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            check=False,
            capture_output=True,
        )
        return
    import signal

    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _resolver(
    tmp_path: Path, mode: PermissionMode = PermissionMode.ASK
) -> tuple[FilesystemScopeResolver, ConversationScopeStore]:
    data_root = tmp_path / "data"
    working = tmp_path / "working"
    working.mkdir(exist_ok=True)
    store = ConversationScopeStore(data_root)
    scope = store.create(f"scope-{mode.value}")
    scope = scope.with_primary_working_directory(working)
    scope = scope.with_permission_mode(mode, warning_accepted=mode is PermissionMode.AUTOMATIC)
    store.save(scope)
    context = ProjectContextManager.from_conversation_scope(
        scope,
        store.conversation_dir(scope.conversation_id) / "runtime",
        ".chatbot_data",
    )
    return FilesystemScopeResolver(context, scope), store


def test_resolver_classifies_active_external_and_symlink_escape(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path)
    active_file = tmp_path / "working" / "inside.txt"
    active_file.write_text("inside", encoding="utf-8")
    external_root = tmp_path / "outside"
    external_root.mkdir()
    external = external_root / "outside.txt"
    external.write_text("outside", encoding="utf-8")

    assert resolver.resolve(active_file).location is FilesystemLocation.PRIMARY
    assert resolver.resolve(external).location is FilesystemLocation.EXTERNAL

    link = tmp_path / "working" / "escape"
    _create_directory_link(link, external_root)
    escaped = resolver.resolve(link / "outside.txt")
    assert escaped.location is FilesystemLocation.EXTERNAL
    assert escaped.traversed_link is True


def test_resolver_detects_link_target_change_before_mutation(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path)
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "value.txt").write_text("first", encoding="utf-8")
    (second / "value.txt").write_text("second", encoding="utf-8")
    link = tmp_path / "working" / "changing"
    _create_directory_link(link, first)
    approved = resolver.resolve(link / "value.txt")
    _remove_directory_link(link)
    _create_directory_link(link, second)

    with pytest.raises(RuntimeError, match="destino real"):
        resolver.revalidate(approved)


def test_mutation_approval_is_invalidated_when_link_target_changes(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path, PermissionMode.ASK)
    service = FileMutationService(resolver)
    first = tmp_path / "approval-first"
    second = tmp_path / "approval-second"
    first.mkdir()
    second.mkdir()
    (first / "value.txt").write_text("first", encoding="utf-8")
    (second / "value.txt").write_text("second", encoding="utf-8")
    link = tmp_path / "working" / "approval-changing"
    _create_directory_link(link, first)

    preview = service.write_file(link / "value.txt", "updated")
    _remove_directory_link(link)
    _create_directory_link(link, second)
    invalidated = service.write_file(link / "value.txt", "updated", approved=True)

    assert preview.requires_approval
    assert invalidated.requires_approval
    assert invalidated.artifacts["approval_invalidated"] is True
    assert (first / "value.txt").read_text(encoding="utf-8") == "first"
    assert (second / "value.txt").read_text(encoding="utf-8") == "second"

    approved_again = service.write_file(link / "value.txt", "updated", approved=True)
    assert approved_again.ok
    assert (second / "value.txt").read_text(encoding="utf-8") == "updated"


def test_safe_mutation_cannot_use_approved_without_prior_preview(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path, PermissionMode.ASK)
    service = FileMutationService(resolver)
    target = tmp_path / "working" / "no-preview.txt"

    result = service.write_file(target, "blocked", approved=True)

    assert result.requires_approval
    assert result.artifacts["approval_invalidated"] is True
    assert not target.exists()


def test_write_approval_is_invalidated_if_destination_appears_after_preview(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path, PermissionMode.ASK)
    service = FileMutationService(resolver)
    target = tmp_path / "working" / "appeared.txt"

    preview = service.write_file(target, "agent-content")
    target.write_text("user-content", encoding="utf-8")
    invalidated = service.write_file(target, "agent-content", approved=True)

    assert preview.requires_approval
    assert invalidated.requires_approval
    assert invalidated.artifacts["approval_invalidated"] is True
    assert target.read_text(encoding="utf-8") == "user-content"


def test_shortcut_and_nested_mount_are_conservatively_external(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path)
    working = tmp_path / "working"
    shortcut = working / "outside.lnk"
    shortcut.write_bytes(b"shortcut-placeholder")
    mounted = working / "mounted"
    mounted.mkdir()
    nested = mounted / "value.txt"
    nested.write_text("mounted", encoding="utf-8")

    shortcut_result = resolver.resolve(shortcut)
    real_ismount = __import__("os").path.ismount

    def fake_ismount(value: object) -> bool:
        return Path(value) == mounted or real_ismount(value)

    with patch("nexo.filesystem_scope.os.path.ismount", side_effect=fake_ismount):
        mount_result = resolver.resolve(nested)

    assert shortcut_result.link_kind == "shortcut"
    assert shortcut_result.location is FilesystemLocation.EXTERNAL
    assert mount_result.link_kind == "mount"
    assert mount_result.location is FilesystemLocation.EXTERNAL


def test_mount_ancestor_of_authorized_root_is_not_an_escape(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path)
    target = tmp_path / "working" / "value.txt"
    target.write_text("authorized", encoding="utf-8")
    real_ismount = __import__("os").path.ismount

    def fake_ismount(value: object) -> bool:
        return Path(value) == tmp_path or real_ismount(value)

    with patch("nexo.filesystem_scope.os.path.ismount", side_effect=fake_ismount):
        resolved = resolver.resolve(target)

    assert resolved.location is FilesystemLocation.PRIMARY
    assert resolved.authorization_root == (tmp_path / "working").resolve()
    assert resolved.link_kind == "none"


def test_file_mutations_follow_permission_matrix(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path, PermissionMode.ACCEPT_EDITS)
    service = FileMutationService(resolver)
    inside = tmp_path / "working" / "new.txt"

    created = service.write_file(inside, "hello\n")
    assert created.ok
    assert inside.read_text(encoding="utf-8") == "hello\n"

    overwrite = service.write_file(inside, "changed\n")
    assert overwrite.status == "needs_approval"
    assert overwrite.strict is True
    assert inside.read_text(encoding="utf-8") == "hello\n"

    applied = service.write_file(inside, "changed\n", approved=True)
    assert applied.ok
    delete = service.delete_path(inside)
    assert delete.status == "needs_approval"
    assert inside.exists()


def test_automatic_mutates_external_and_deletes_without_internal_gate(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path, PermissionMode.AUTOMATIC)
    service = FileMutationService(resolver)
    external = tmp_path / "outside" / "file.txt"

    assert service.write_file(external, "automatic\n").ok
    assert external.exists()
    assert service.delete_path(external).ok
    assert not external.exists()


def test_file_mutation_diff_move_rename_overwrite_and_directory_delete(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path, PermissionMode.AUTOMATIC)
    service = FileMutationService(resolver)
    working = tmp_path / "working"
    source = working / "source.txt"
    destination = working / "destination.txt"
    source.write_text("alpha\nbeta\n", encoding="utf-8")
    destination.write_text("stale\n", encoding="utf-8")
    diff = "--- source.txt\n+++ source.txt\n@@ -1,2 +1,2 @@\n alpha\n-beta\n+gamma\n"

    patched = service.apply_file_diff(source, diff)
    moved = service.move_path(source, destination)
    renamed = service.rename_path(destination, "renamed.txt")
    renamed_path = working / "renamed.txt"
    folder = working / "folder"
    folder.mkdir()
    (folder / "nested.txt").write_text("nested", encoding="utf-8")
    deleted_folder = service.delete_path(folder)

    assert patched.ok
    assert moved.ok and moved.artifacts["overwrote"] is True
    assert renamed.ok and renamed_path.read_text(encoding="utf-8") == "alpha\ngamma\n"
    assert deleted_folder.ok and deleted_folder.artifacts["kind"] == "directorio"
    with pytest.raises(ValueError, match="nombre simple"):
        service.rename_path(renamed_path, "nested/name.txt")
    with pytest.raises(FileNotFoundError):
        service.move_path(working / "missing.txt", working / "other.txt")
    with pytest.raises(FileNotFoundError):
        service.apply_file_diff(working / "missing.txt", diff)
    with pytest.raises(FileNotFoundError):
        service.delete_path(working / "missing.txt")


def test_apply_unified_diff_validates_context() -> None:
    original = "alpha\nbeta\n"
    patch = "--- a.txt\n+++ a.txt\n@@ -1,2 +1,2 @@\n alpha\n-beta\n+gamma\n"
    assert apply_unified_diff(original, patch) == "alpha\ngamma\n"
    with pytest.raises(ValueError, match="no coincide"):
        apply_unified_diff("wrong\nbeta\n", patch)


def test_live_search_escalates_to_content_and_preserves_project(tmp_path: Path) -> None:
    resolver, store = _resolver(tmp_path)
    working = tmp_path / "working"
    (working / "a.txt").write_text("needle in content", encoding="utf-8")
    service = LiveFileSearchService(resolver, store)

    response = service.search_files(
        "needle",
        roots=[working],
        mode=FileSearchMode.AUTO,
        time_budget=5,
    )

    assert response.completed
    assert any(result.path.name == "a.txt" for result in response.results)
    assert "content" in response.escalations
    assert response.progress["completed"] is True
    assert response.progress["scanned_entries"] == response.scanned_entries
    assert resolver.conversation_scope is not None
    assert resolver.conversation_scope.project_id is None


def test_live_search_can_pause_resume_and_cancel_cursor(tmp_path: Path) -> None:
    resolver, store = _resolver(tmp_path)
    working = tmp_path / "working"
    for index in range(80):
        folder = working / f"folder-{index:03d}"
        folder.mkdir()
        (folder / "item.txt").write_text("nothing", encoding="utf-8")
    service = LiveFileSearchService(resolver, store)

    partial = service.search_files("absent", roots=[working], time_budget=0.001)
    assert partial.partial
    assert partial.cursor == partial.search_id
    cursor_file = service.searches_dir / f"{partial.search_id}.json"
    assert cursor_file.is_file()

    resumed = service.search_files(
        "absent",
        roots=[working],
        search_id=partial.search_id,
        time_budget=0.001,
    )
    assert resumed.scanned_entries >= partial.scanned_entries
    assert service.cancel(partial.search_id)
    assert not cursor_file.exists()


def test_live_search_rejects_two_concurrent_workers_for_same_cursor(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "needle.txt").write_text("needle", encoding="utf-8")
    resolver, store = _resolver(tmp_path)
    service = LiveFileSearchService(resolver, store)
    entered = threading.Event()
    release = threading.Event()
    original_scan = service._scan_one_directory

    def blocking_scan(state, *, event, deadline):
        entered.set()
        release.wait(2)
        return original_scan(state, event=event, deadline=deadline)

    service._scan_one_directory = blocking_scan  # type: ignore[method-assign]
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(
            service.search_files,
            "needle.txt",
            roots=[root],
            search_id="shared_cursor",
            time_budget=1.0,
        )
        assert entered.wait(1)
        with pytest.raises(RuntimeError, match="ya esta en curso"):
            service.search_files(
                "needle.txt",
                roots=[root],
                search_id="shared_cursor",
                time_budget=0.1,
            )
        release.set()
        first.result(timeout=3)
    assert "shared_cursor" not in service._events


def test_archiving_conversation_deletes_all_search_cursors(tmp_path: Path) -> None:
    resolver, store = _resolver(tmp_path)
    working = tmp_path / "working"
    for index in range(80):
        folder = working / f"archive-{index:03d}"
        folder.mkdir()
        (folder / "item.txt").write_text("nothing", encoding="utf-8")
    service = LiveFileSearchService(resolver, store)
    partial = service.search_files("absent", roots=[working], time_budget=0.001)

    removed = service.archive_conversation()

    assert removed == 1
    assert not tuple(service.searches_dir.glob("*.json"))
    restored = store.load(resolver.conversation_scope.conversation_id)
    assert restored.active_search_ids == ()


def test_live_search_result_limit_does_not_discard_continuation_cursor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolver, store = _resolver(tmp_path)
    working = tmp_path / "working"
    for index in range(30):
        (working / f"needle-{index:03d}.txt").write_text("match", encoding="utf-8")
    service = LiveFileSearchService(resolver, store)
    original_match = service._match_file

    def slow_match(*args, **kwargs):
        time.sleep(0.015)
        return original_match(*args, **kwargs)

    monkeypatch.setattr(service, "_match_file", slow_match)
    partial = service.search_files(
        "needle",
        roots=[working],
        mode=FileSearchMode.NAME_PATH,
        max_results=1,
        time_budget=0.008,
    )

    assert len(partial.results) == 1
    assert partial.partial
    assert partial.cursor == partial.search_id
    scanned_before = partial.scanned_entries

    resumed = service.search_files(
        "needle",
        roots=[working],
        mode=FileSearchMode.NAME_PATH,
        search_id=partial.search_id,
        max_results=1,
        time_budget=0.008,
    )

    assert resumed.scanned_entries > scanned_before


def test_live_search_cursor_redacts_sensitive_query_and_excerpts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolver, store = _resolver(tmp_path)
    working = tmp_path / "working"
    secret = "ghp_aaaaaaaaaaaaaaaaaaaa"
    for index in range(30):
        (working / f"file-{index:03d}.txt").write_text(f"token={secret}\n", encoding="utf-8")
    service = LiveFileSearchService(resolver, store)
    original_match = service._match_file

    def slow_match(*args, **kwargs):
        time.sleep(0.015)
        return original_match(*args, **kwargs)

    monkeypatch.setattr(service, "_match_file", slow_match)
    partial = service.search_files(
        secret,
        roots=[working],
        mode=FileSearchMode.CONTENT,
        time_budget=0.08,
    )

    assert partial.partial
    assert partial.results
    assert all(secret not in result.excerpt for result in partial.results)
    cursor_file = service.searches_dir / f"{partial.search_id}.json"
    persisted = cursor_file.read_text(encoding="utf-8")
    assert secret not in persisted
    assert "query_digest" in persisted

    resumed = service.search_files(
        secret,
        roots=[working],
        mode=FileSearchMode.CONTENT,
        search_id=partial.search_id,
        time_budget=0.08,
    )
    assert resumed.scanned_entries > partial.scanned_entries


def test_live_search_does_not_cross_linked_directory_boundary(tmp_path: Path) -> None:
    resolver, store = _resolver(tmp_path)
    working = tmp_path / "working"
    external = tmp_path / "external-search"
    external.mkdir()
    (external / "secret-target.txt").write_text("boundary-needle", encoding="utf-8")
    link = working / "linked"
    _create_directory_link(link, external)
    service = LiveFileSearchService(resolver, store)

    response = service.search_files(
        "boundary-needle",
        roots=[working],
        mode=FileSearchMode.CONTENT,
        time_budget=5,
    )

    assert response.completed
    assert not response.results


def test_platform_volumes_accept_explicit_root_without_enabling_network(tmp_path: Path) -> None:
    roots = PlatformVolumeProvider().list_roots(explicit_roots=(tmp_path,))
    assert any(volume.path == tmp_path.resolve() and volume.kind == "explicit" for volume in roots)


def test_run_command_requires_preview_then_runs_and_supports_cancellation(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path, PermissionMode.ASK)
    service = RunCommandService(resolver)
    command = [sys.executable, "-c", "print('ok')"]

    pending = service.run_command(command, cwd=tmp_path / "working")
    assert pending.status == "needs_approval"
    assert "Comando:" in pending.preview

    completed = service.run_command(command, cwd=tmp_path / "working", approved=True)
    assert completed.ok
    assert "ok" in completed.output

    cancel_event = threading.Event()
    cancel_event.set()
    cancel_command = [sys.executable, "-c", "import time; time.sleep(10)"]
    service.run_command(cancel_command, cwd=tmp_path / "working")
    cancelled = service.run_command(
        cancel_command,
        cwd=tmp_path / "working",
        approved=True,
        cancel_event=cancel_event,
    )
    assert cancelled.status == "cancelled"

    failed_command = [sys.executable, "-c", "raise SystemExit(3)"]
    service.run_command(failed_command, cwd=tmp_path / "working")
    failed = service.run_command(
        failed_command,
        cwd=tmp_path / "working",
        approved=True,
    )
    timeout_command = [sys.executable, "-c", "import time; time.sleep(5)"]
    service.run_command(timeout_command, cwd=tmp_path / "working")
    timed_out = service.run_command(
        timeout_command,
        cwd=tmp_path / "working",
        approved=True,
        timeout_seconds=0.01,
    )
    assert failed.status == "failed" and failed.returncode == 3
    assert timed_out.status == "timed_out"
    assert service.cancel("missing-command") is False
    assert service.cancel_all() == 0


def test_safe_command_cannot_use_approved_without_matching_preview(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path, PermissionMode.ASK)
    service = RunCommandService(resolver)
    command = [sys.executable, "-c", "print('should-not-run')"]

    missing = service.run_command(command, cwd=tmp_path / "working", approved=True)
    changed = service.run_command(
        [sys.executable, "-c", "print('different')"],
        cwd=tmp_path / "working",
        approved=True,
    )

    assert missing.requires_approval
    assert missing.artifacts["approval_invalidated"] is True
    assert changed.requires_approval
    assert changed.artifacts["approval_invalidated"] is True


def test_automatic_command_output_is_redacted_before_reaching_results(tmp_path: Path) -> None:
    # Informe #25 3.1: la salida destinada al modelo y a resultados de accion se
    # redacta SIEMPRE; el atajo del modo automatico fue la fuga original.
    resolver, _ = _resolver(tmp_path, PermissionMode.AUTOMATIC)
    service = RunCommandService(resolver)
    secret = "sk-abcdefghijklmnop1234567890"

    result = service.run_command(
        [sys.executable, "-c", f"print('api_key={secret}')"],
        cwd=tmp_path / "working",
    )

    assert result.ok
    assert secret not in result.output
    assert "api_key=" in result.output
    assert "[REDACTED" in result.output


def test_cancel_terminates_spawned_process_tree(tmp_path: Path) -> None:
    resolver, _ = _resolver(tmp_path, PermissionMode.AUTOMATIC)
    service = RunCommandService(resolver)
    child_pid_file = tmp_path / "child.pid"
    script = (
        "import pathlib,subprocess,sys,time; "
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
        f"pathlib.Path({str(child_pid_file)!r}).write_text(str(child.pid), encoding='utf-8'); "
        "time.sleep(60)"
    )
    outcome: dict[str, CommandExecutionResult] = {}

    def run() -> None:
        outcome["result"] = service.run_command(
            [sys.executable, "-c", script],
            cwd=tmp_path / "working",
            timeout_seconds=30,
        )

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    deadline = time.monotonic() + 10
    while not child_pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert child_pid_file.exists(), "el proceso padre no llego a crear su hijo"
    child_pid = int(child_pid_file.read_text(encoding="utf-8"))
    try:
        assert _process_alive(child_pid)
        assert service.cancel_all() == 1
        worker.join(timeout=10)
        assert not worker.is_alive()
        result = outcome["result"]
        assert result.status == "cancelled"
        deadline = time.monotonic() + 5
        while _process_alive(child_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _process_alive(child_pid)
    finally:
        _force_kill_test_process(child_pid)
