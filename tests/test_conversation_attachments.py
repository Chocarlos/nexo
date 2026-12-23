from __future__ import annotations

import errno
import hashlib
import importlib
import json
import os
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import BinaryIO

import pytest

import nexo.conversation_attachments as attachment_store_module
from nexo.attachment_thumbnails import (
    MAX_THUMBNAIL_EDGE,
    AttachmentThumbnailService,
    ThumbnailUnavailableError,
)
from nexo.conversation_attachments import (
    COPY_CHUNK_BYTES,
    DEFAULT_MAX_PROVIDER_BYTES,
    DEFAULT_MAX_THUMBNAIL_BYTES,
    AttachmentContentTooLarge,
    AttachmentError,
    AttachmentNotFoundError,
    AttachmentOwnershipError,
    AttachmentRef,
    AttachmentSource,
    AttachmentStageCancelled,
    AttachmentStageItem,
    ConversationAttachmentStore,
)


def _store(
    tmp_path: Path,
    *,
    conversation_id: str = "conversation-a",
    audit_callback=None,
) -> ConversationAttachmentStore:
    return ConversationAttachmentStore(
        tmp_path / conversation_id,
        conversation_id,
        audit_callback=audit_callback,
    )


def _files(directory: Path) -> list[Path]:
    return sorted(path for path in directory.iterdir() if path.is_file() or path.is_symlink())


def test_stage_freezes_byte_identical_copy_after_original_is_renamed_and_deleted(tmp_path: Path) -> None:
    payload = b"cabecera\x00contenido privado\n" * 257
    original = tmp_path / "outside" / "report.bin"
    original.parent.mkdir()
    original.write_bytes(payload)
    store = _store(tmp_path)

    ref = store.stage(original, source=AttachmentSource.PICKER)
    moved = original.with_name("renamed-after-stage.bin")
    original.rename(moved)
    moved.unlink()

    assert ref.size_bytes == len(payload)
    assert store.read_bytes(ref.attachment_id, conversation_id="conversation-a") == payload


def test_stage_uses_sha256_identity_and_deduplicates_deterministically(tmp_path: Path) -> None:
    payload = b"same bytes, independent picker metadata"
    first_source = tmp_path / "first.txt"
    second_source = tmp_path / "second.txt"
    first_source.write_bytes(payload)
    second_source.write_bytes(payload)
    store = _store(tmp_path)

    first = store.stage(
        first_source,
        source=AttachmentSource.PICKER,
        display_name="first-name.txt",
    )
    duplicate = store.stage(
        second_source,
        source=AttachmentSource.DROP,
        display_name="different-name.txt",
    )

    expected_hash = hashlib.sha256(payload).hexdigest()
    assert first.sha256 == expected_hash
    assert first.attachment_id == f"att_{expected_hash}"
    assert duplicate == first
    assert store.list() == (first,)
    assert len(_files(tmp_path / "conversation-a" / "attachments" / "blobs")) == 1


def test_two_store_instances_deduplicate_concurrent_stages(tmp_path: Path) -> None:
    source = tmp_path / "concurrent.bin"
    source.write_bytes(os.urandom(COPY_CHUNK_BYTES + 37))
    first_store = _store(tmp_path)
    second_store = _store(tmp_path)
    ready = threading.Barrier(2)

    def stage(store: ConversationAttachmentStore):
        ready.wait(timeout=5)
        return store.stage(source, source=AttachmentSource.DROP)

    with ThreadPoolExecutor(max_workers=2) as pool:
        refs = tuple(pool.map(stage, (first_store, second_store)))

    assert refs[0] == refs[1]
    assert first_store.list() == (refs[0],)
    assert len(_files(tmp_path / "conversation-a" / "attachments" / "blobs")) == 1
    assert _files(tmp_path / "conversation-a" / "attachments" / "partials") == []


def test_cancellation_removes_partial_without_creating_ref_or_audit(tmp_path: Path) -> None:
    source = tmp_path / "cancel.bin"
    source.write_bytes(b"x" * (COPY_CHUNK_BYTES * 2 + 1))
    cancellation = threading.Event()
    audits: list[tuple[str, dict[str, object]]] = []
    store = _store(tmp_path, audit_callback=lambda event, payload: audits.append((event, payload)))

    def cancel_after_first_chunk(_progress) -> None:
        cancellation.set()

    with pytest.raises(AttachmentStageCancelled):
        store.stage(
            source,
            source=AttachmentSource.CLIPBOARD,
            progress_callback=cancel_after_first_chunk,
            cancellation=cancellation,
        )

    assert store.list() == ()
    assert _files(tmp_path / "conversation-a" / "attachments" / "partials") == []
    assert _files(tmp_path / "conversation-a" / "attachments" / "blobs") == []
    assert audits == []


def test_stage_resolves_symlink_to_regular_file_and_keeps_private_copy(tmp_path: Path) -> None:
    target = tmp_path / "canonical-target.txt"
    target.write_bytes(b"canonical bytes")
    link = tmp_path / "picker-link.txt"
    try:
        link.symlink_to(target)
    except (NotImplementedError, OSError):
        # Windows sin privilegio de symlink conserva cobertura determinista en
        # test_stage_rejects_identity_change_between_stat_and_open...
        return
    store = _store(tmp_path)

    ref = store.stage(link, source=AttachmentSource.PICKER)
    target.unlink()
    link.unlink()

    assert ref.display_name == target.name
    assert store.read_bytes(ref.attachment_id, conversation_id="conversation-a") == b"canonical bytes"


def test_stage_rejects_identity_change_between_stat_and_open_without_private_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "authorized-before-open.txt"
    source.write_bytes(b"must never be copied after identity change")
    store = _store(tmp_path)
    real_fstat = attachment_store_module.os.fstat
    fstat_calls = 0

    def mismatched_first_fstat(descriptor: int):
        nonlocal fstat_calls
        actual = real_fstat(descriptor)
        fstat_calls += 1
        if fstat_calls == 1:
            return SimpleNamespace(
                st_mode=actual.st_mode,
                st_dev=actual.st_dev,
                st_ino=actual.st_ino + 1,
            )
        return actual

    monkeypatch.setattr(attachment_store_module.os, "fstat", mismatched_first_fstat)

    with pytest.raises(AttachmentError, match="cambio durante la autorizacion"):
        store.stage(source, source=AttachmentSource.PICKER)

    assert store.list() == ()
    assert _files(tmp_path / "conversation-a" / "attachments" / "partials") == []
    assert _files(tmp_path / "conversation-a" / "attachments" / "blobs") == []
    assert not (tmp_path / "conversation-a" / "attachments" / "refs.json").exists()


def test_private_root_ref_and_thumbnail_link_guards_reject_before_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_root = tmp_path / "guarded-conversation"
    attachments_root = conversation_root / "attachments"
    original_is_symlink = Path.is_symlink

    def attachments_link(candidate: Path) -> bool:
        return candidate == attachments_root or original_is_symlink(candidate)

    monkeypatch.setattr(Path, "is_symlink", attachments_link)
    with pytest.raises(AttachmentError, match="directorio privado"):
        ConversationAttachmentStore(conversation_root, "guarded-conversation")
    assert not attachments_root.exists()

    monkeypatch.setattr(Path, "is_symlink", original_is_symlink)
    store = _store(tmp_path)
    source = tmp_path / "guarded-image.png"
    source.write_bytes(b"private image bytes")
    ref = store.stage(source, source=AttachmentSource.PICKER, mime_type="image/png")
    store.write_thumbnail(ref.attachment_id, b"bounded thumbnail", conversation_id="conversation-a")
    refs_file = tmp_path / "conversation-a" / "attachments" / "refs.json"
    thumbnails_directory = tmp_path / "conversation-a" / "attachments" / "thumbnails"
    thumbnail = tmp_path / "conversation-a" / "attachments" / "thumbnails" / f"{ref.attachment_id}.png"

    def refs_link(candidate: Path) -> bool:
        return candidate == refs_file or original_is_symlink(candidate)

    monkeypatch.setattr(Path, "is_symlink", refs_link)
    with pytest.raises(AttachmentError, match="indice privado"):
        store.list(conversation_id="conversation-a")

    def thumbnails_directory_link(candidate: Path) -> bool:
        return candidate == thumbnails_directory or original_is_symlink(candidate)

    monkeypatch.setattr(Path, "is_symlink", thumbnails_directory_link)
    with pytest.raises(AttachmentError, match="directorio privado"):
        store.write_thumbnail(ref.attachment_id, b"replacement", conversation_id="conversation-a")

    def thumbnail_link(candidate: Path) -> bool:
        return candidate == thumbnail or original_is_symlink(candidate)

    monkeypatch.setattr(Path, "is_symlink", thumbnail_link)
    with pytest.raises(AttachmentError, match="Miniatura privada"):
        store.read_thumbnail(ref.attachment_id, conversation_id="conversation-a")


def test_private_ref_and_thumbnail_reparse_points_fail_closed_without_platform_skip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _store(tmp_path)
    source = tmp_path / "reparse-source.png"
    source.write_bytes(b"private bytes")
    ref = store.stage(source, source=AttachmentSource.PICKER, mime_type="image/png")
    refs_file = tmp_path / "conversation-a" / "attachments" / "refs.json"
    thumbnail = tmp_path / "conversation-a" / "attachments" / "thumbnails" / f"{ref.attachment_id}.png"
    thumbnail.write_bytes(b"simulated reparse placeholder")
    real_lstat = attachment_store_module.os.lstat
    simulated_reparse = refs_file

    def reparse_lstat(path, *args, **kwargs):
        actual = real_lstat(path, *args, **kwargs)
        if Path(path) == simulated_reparse:
            return SimpleNamespace(st_mode=actual.st_mode, st_file_attributes=0x0400)
        return actual

    monkeypatch.setattr(attachment_store_module.os, "lstat", reparse_lstat)
    with pytest.raises(AttachmentError, match="indice privado"):
        store.list(conversation_id="conversation-a")

    simulated_reparse = thumbnail
    with pytest.raises(AttachmentError, match="Miniatura privada"):
        store.write_thumbnail(ref.attachment_id, b"preview", conversation_id="conversation-a")
    assert thumbnail.read_bytes() == b"simulated reparse placeholder"


def test_thumbnail_read_rejects_hardlink_and_replacement_between_lstat_and_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _store(tmp_path)
    source = tmp_path / "thumbnail-source.png"
    source.write_bytes(b"private bytes")
    ref = store.stage(source, source=AttachmentSource.PICKER, mime_type="image/png")
    store.write_thumbnail(ref.attachment_id, b"trusted-thumbnail", conversation_id="conversation-a")
    thumbnail = tmp_path / "conversation-a" / "attachments" / "thumbnails" / f"{ref.attachment_id}.png"
    alias = tmp_path / "thumbnail-hardlink.png"
    os.link(thumbnail, alias)
    with pytest.raises(AttachmentError, match="Miniatura privada invalida"):
        store.read_thumbnail(ref.attachment_id, conversation_id="conversation-a")

    alias.unlink()
    replacement = tmp_path / "replacement-thumbnail.png"
    displaced = tmp_path / "displaced-thumbnail.png"
    replacement.write_bytes(b"replacement-owner")
    real_open = attachment_store_module.os.open
    swapped = False

    def replace_before_open(path, flags, *args, **kwargs):
        nonlocal swapped
        if Path(path) == thumbnail and not swapped:
            swapped = True
            thumbnail.rename(displaced)
            replacement.rename(thumbnail)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(attachment_store_module.os, "open", replace_before_open)
    with pytest.raises(AttachmentError, match="Miniatura privada invalida"):
        store.read_thumbnail(ref.attachment_id, conversation_id="conversation-a")
    assert thumbnail.read_bytes() == b"replacement-owner"
    assert displaced.read_bytes() == b"trusted-thumbnail"


def test_enospc_during_fsync_leaves_no_ghost_ref_blob_or_partial(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "no-space.bin"
    source.write_bytes(b"bytes copied before fsync fails")
    store = _store(tmp_path)

    def fail_fsync(_descriptor: int) -> None:
        raise OSError(errno.ENOSPC, "fake disk full")

    monkeypatch.setattr(attachment_store_module.os, "fsync", fail_fsync)

    with pytest.raises(OSError) as raised:
        store.stage(source, source=AttachmentSource.PICKER)

    assert raised.value.errno == errno.ENOSPC
    assert store.list() == ()
    assert _files(tmp_path / "conversation-a" / "attachments" / "partials") == []
    assert _files(tmp_path / "conversation-a" / "attachments" / "blobs") == []
    assert not (tmp_path / "conversation-a" / "attachments" / "refs.json").exists()


class _ReadSizeGuard:
    def __init__(self, stream: BinaryIO, requested_sizes: list[int]) -> None:
        self._stream = stream
        self._requested_sizes = requested_sizes

    def read(self, size: int = -1) -> bytes:
        self._requested_sizes.append(size)
        if size < 0 or size > COPY_CHUNK_BYTES:
            raise AssertionError(f"lectura no acotada: {size}")
        return self._stream.read(size)

    def __enter__(self) -> _ReadSizeGuard:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stream.close()


def test_sparse_file_larger_than_100_mib_is_staged_with_bounded_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logical_size = 101 * 1024 * 1024 + 13
    source = tmp_path / "large-sparse.bin"
    with source.open("wb") as handle:
        handle.seek(logical_size - 1)
        handle.write(b"z")
    store = _store(tmp_path)
    requested_sizes: list[int] = []
    real_fdopen = attachment_store_module.os.fdopen

    def guarded_fdopen(fd: int, mode: str = "r", *args, **kwargs):
        stream = real_fdopen(fd, mode, *args, **kwargs)
        if mode == "rb":
            return _ReadSizeGuard(stream, requested_sizes)
        return stream

    monkeypatch.setattr(attachment_store_module.os, "fdopen", guarded_fdopen)

    ref = store.stage(source, source=AttachmentSource.DROP)

    assert ref.size_bytes == logical_size
    assert requested_sizes
    assert max(requested_sizes) <= COPY_CHUNK_BYTES
    assert min(requested_sizes) > 0


def test_unknown_id_and_cross_conversation_access_are_rejected(tmp_path: Path) -> None:
    source = tmp_path / "owned.txt"
    source.write_text("owned", encoding="utf-8")
    store = _store(tmp_path, conversation_id="owner-conversation")
    ref = store.stage(source, source=AttachmentSource.PICKER)

    with pytest.raises(AttachmentOwnershipError):
        store.metadata(ref.attachment_id, conversation_id="other-conversation")
    with pytest.raises(AttachmentOwnershipError):
        store.read_bytes(ref.attachment_id, conversation_id="other-conversation")
    with pytest.raises(AttachmentNotFoundError):
        store.metadata(f"att_{'0' * 64}", conversation_id="owner-conversation")


def test_archive_preserves_data_while_cleanup_removes_private_state(tmp_path: Path) -> None:
    source = tmp_path / "archive.txt"
    source.write_bytes(b"keep until conversation deletion")
    store = _store(tmp_path)
    ref = store.stage(source, source=AttachmentSource.PICKER)
    store.write_thumbnail(ref.attachment_id, b"thumbnail", conversation_id="conversation-a")

    assert store.archive(conversation_id="conversation-a") == (ref,)
    assert store.read_bytes(ref.attachment_id, conversation_id="conversation-a") == source.read_bytes()
    assert store.read_thumbnail(ref.attachment_id, conversation_id="conversation-a") == b"thumbnail"

    store.cleanup_conversation(conversation_id="conversation-a")

    assert store.list() == ()
    assert (tmp_path / "conversation-a" / "attachments").is_dir()
    with pytest.raises(AttachmentNotFoundError):
        store.metadata(ref.attachment_id, conversation_id="conversation-a")


def test_existing_conversation_constructors_never_recreate_a_missing_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing_root = tmp_path / "existing-conversation"
    existing_root.mkdir()
    scope_store = SimpleNamespace(conversation_dir=lambda conversation_id: tmp_path / conversation_id)

    store = ConversationAttachmentStore.for_existing_scope(scope_store, "existing-conversation")
    assert store.list(conversation_id="existing-conversation") == ()

    missing_root = tmp_path / "missing-conversation"
    with pytest.raises(AttachmentNotFoundError, match="no esta disponible"):
        ConversationAttachmentStore.for_existing_conversation(missing_root, "missing-conversation")
    assert not missing_root.exists()

    with pytest.raises(AttachmentOwnershipError, match="no corresponde"):
        ConversationAttachmentStore.for_existing_conversation(existing_root, "different-conversation")

    race_root = tmp_path / "race-conversation"
    race_root.mkdir()
    attachments_root = race_root / "attachments"
    real_mkdir = Path.mkdir
    real_os_mkdir = attachment_store_module.os.mkdir

    def remove_conversation_before_private_mkdir(
        candidate: Path,
        mode: int = 0o777,
        parents: bool = False,
        exist_ok: bool = False,
    ) -> None:
        if candidate == attachments_root:
            race_root.rmdir()
        real_mkdir(candidate, mode=mode, parents=parents, exist_ok=exist_ok)

    if os.name == "posix":

        def remove_conversation_before_private_mkdir_posix(
            candidate,
            mode: int = 0o777,
            *,
            dir_fd=None,
        ) -> None:
            if candidate == attachments_root.name and dir_fd is not None:
                race_root.rmdir()
            real_os_mkdir(candidate, mode=mode, dir_fd=dir_fd)

        monkeypatch.setattr(attachment_store_module.os, "mkdir", remove_conversation_before_private_mkdir_posix)
    else:
        monkeypatch.setattr(Path, "mkdir", remove_conversation_before_private_mkdir)
    with pytest.raises(AttachmentError, match="owner capturado|desaparecio durante la operacion"):
        ConversationAttachmentStore.for_existing_conversation(race_root, "race-conversation")
    if os.name == "nt":
        assert race_root.is_dir()
    else:
        assert not race_root.exists()
    assert not attachments_root.exists()


def test_existing_conversation_constructor_rejects_owner_swap_after_initial_capture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_root = tmp_path / "owner-swap"
    quarantine_root = tmp_path / "owner-swap.quarantine"
    conversation_root.mkdir()
    real_capture = attachment_store_module._capture_directory_identity
    swapped = False

    def capture_then_swap(path: Path, *, label: str):
        nonlocal swapped
        identity = real_capture(path, label=label)
        if label == "root de conversacion existente" and not swapped:
            swapped = True
            conversation_root.rename(quarantine_root)
            conversation_root.mkdir()
        return identity

    monkeypatch.setattr(attachment_store_module, "_capture_directory_identity", capture_then_swap)

    with pytest.raises(AttachmentError, match="identidad"):
        ConversationAttachmentStore.for_existing_conversation(conversation_root, "owner-swap")

    assert swapped is True
    assert not (conversation_root / "attachments").exists()
    assert not (quarantine_root / "attachments").exists()


def test_missing_identity_bound_delete_keeps_normal_mutations_but_destructive_cleanup_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing_source = tmp_path / "existing.bin"
    existing_source.write_bytes(b"preexisting attachment")
    source = tmp_path / "blocked-mutation.bin"
    source.write_bytes(b"must remain outside private storage")
    store = _store(tmp_path)
    existing_ref = store.stage(existing_source, source=AttachmentSource.PICKER)
    partial = tmp_path / "conversation-a" / "attachments" / "partials" / "preexisting.part"
    partial.write_bytes(b"preexisting-private-state")
    staged = store.stage(source, source=AttachmentSource.PICKER)
    updated = store.update_extraction_status(
        existing_ref.attachment_id,
        "extracted",
        conversation_id="conversation-a",
    )
    assert updated.extraction_status == "extracted"
    store.write_thumbnail(
        existing_ref.attachment_id,
        b"bounded-thumbnail",
        conversation_id="conversation-a",
    )
    assert store.read_thumbnail(existing_ref.attachment_id, conversation_id="conversation-a") == b"bounded-thumbnail"

    monkeypatch.setattr(attachment_store_module, "_unlink_exact_artifact", lambda *_args, **_kwargs: False)
    with pytest.raises(AttachmentError, match="eliminar fisicamente"):
        store.delete(existing_ref.attachment_id, conversation_id="conversation-a")
    with pytest.raises(AttachmentError, match="limpiar todos"):
        store.cleanup_partials()
    with pytest.raises(AttachmentError, match="limpiar todos"):
        store.cleanup_conversation(conversation_id="conversation-a")
    assert store.metadata(existing_ref.attachment_id, conversation_id="conversation-a") == updated
    assert store.metadata(staged.attachment_id, conversation_id="conversation-a") == staged


def test_identity_bound_delete_is_only_required_when_an_artifact_exists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _store(tmp_path)
    monkeypatch.setattr(
        attachment_store_module,
        "_require_identity_bound_delete",
        lambda: (_ for _ in ()).throw(AssertionError("capability should not be consulted")),
    )

    assert store.delete("att_" + "0" * 64, conversation_id="conversation-a") is False
    assert store.cleanup_partials() == 0
    store.cleanup_conversation(conversation_id="conversation-a")


@pytest.mark.skipif(os.name == "nt", reason="Ejercita la capacidad POSIX ausente")
def test_missing_posix_delete_capability_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    victim = tmp_path / "victim"
    victim.write_bytes(b"owned")
    identity = attachment_store_module._file_identity(os.lstat(victim))
    monkeypatch.setattr(attachment_store_module, "_POSIX_DESCRIPTOR_DELETE_AVAILABLE", False)

    with pytest.raises(attachment_store_module.AttachmentIdentityDeleteUnavailable):
        attachment_store_module._require_identity_bound_delete()
    with pytest.raises(attachment_store_module.AttachmentIdentityDeleteUnavailable):
        attachment_store_module._unlink_exact_artifact(victim, expected_identity=identity)


def test_delete_and_cleanup_fail_closed_if_the_conversation_root_disappears(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "lifecycle.bin"
    source.write_bytes(b"lifecycle")
    store = _store(tmp_path)
    ref = store.stage(source, source=AttachmentSource.PICKER)
    conversation_root = tmp_path / "conversation-a"
    shutil.rmtree(conversation_root)

    with pytest.raises(AttachmentError, match="ausente o invalido"):
        store.delete(ref.attachment_id, conversation_id="conversation-a")
    assert not conversation_root.exists()

    cleanup_source = tmp_path / "cleanup-race.bin"
    cleanup_source.write_bytes(b"cleanup-race")
    cleanup_store = _store(tmp_path, conversation_id="cleanup-race")
    cleanup_ref = cleanup_store.stage(cleanup_source, source=AttachmentSource.PICKER)
    cleanup_root = tmp_path / "cleanup-race"
    quarantine_root = tmp_path / "cleanup-race.quarantine"
    removal_ready = threading.Event()
    release_removal = threading.Event()
    outcome: dict[str, object] = {}
    real_unlink_exact = attachment_store_module._unlink_exact_artifact

    def barrier_unlink_exact(path: Path, *, expected_identity) -> bool:
        if not removal_ready.is_set():
            removal_ready.set()
            assert release_removal.wait(3.0)
        return real_unlink_exact(path, expected_identity=expected_identity)

    def cleanup_in_thread() -> None:
        try:
            cleanup_store.cleanup_conversation(conversation_id="cleanup-race")
            outcome["cleaned"] = True
        except BaseException as exc:
            outcome["error"] = exc

    monkeypatch.setattr(attachment_store_module, "_unlink_exact_artifact", barrier_unlink_exact)
    thread = threading.Thread(target=cleanup_in_thread)
    thread.start()
    assert removal_ready.wait(3.0)
    cleanup_root.rename(quarantine_root)
    cleanup_root.mkdir()
    new_private = cleanup_root / "attachments"
    for directory in (new_private, new_private / "blobs", new_private / "partials", new_private / "thumbnails"):
        directory.mkdir(exist_ok=True)
    new_blob = new_private / "blobs" / cleanup_ref.sha256
    new_blob.write_bytes(b"new-owner-blob")
    new_sentinel = new_private / "partials" / "new-owner.part"
    new_sentinel.write_bytes(b"new-owner-partial")
    release_removal.set()
    thread.join(timeout=5.0)

    assert not thread.is_alive()
    assert isinstance(outcome.get("error"), AttachmentError)
    assert "cleaned" not in outcome
    assert new_blob.read_bytes() == b"new-owner-blob"
    assert new_sentinel.read_bytes() == b"new-owner-partial"
    assert (quarantine_root / "attachments" / "refs.json").is_file()
    assert (quarantine_root / "attachments" / "blobs" / cleanup_ref.sha256).read_bytes() == cleanup_source.read_bytes()


def test_delete_removes_ref_blob_and_thumbnail_without_touching_other_files(tmp_path: Path) -> None:
    source = tmp_path / "delete.txt"
    source.write_bytes(b"delete only private attachment state")
    store = _store(tmp_path)
    ref = store.stage(source, source=AttachmentSource.PICKER)
    store.write_thumbnail(ref.attachment_id, b"thumbnail", conversation_id="conversation-a")
    unrelated = tmp_path / "conversation-a" / "keep-me.txt"
    unrelated.write_text("outside attachment root", encoding="utf-8")

    assert store.delete(ref.attachment_id, conversation_id="conversation-a") is True
    assert store.delete(ref.attachment_id, conversation_id="conversation-a") is False
    assert store.list() == ()
    assert _files(tmp_path / "conversation-a" / "attachments" / "blobs") == []
    assert _files(tmp_path / "conversation-a" / "attachments" / "thumbnails") == []
    assert unrelated.read_text(encoding="utf-8") == "outside attachment root"


def test_provider_read_cap_is_enforced_before_returning_content(tmp_path: Path) -> None:
    source = tmp_path / "bounded.bin"
    source.write_bytes(b"0123456789")
    store = _store(tmp_path)
    ref = store.stage(source, source=AttachmentSource.PICKER)

    with pytest.raises(AttachmentContentTooLarge):
        store.read_bytes(ref.attachment_id, conversation_id="conversation-a", max_bytes=9)
    assert store.read_bytes(ref.attachment_id, conversation_id="conversation-a", max_bytes=10) == b"0123456789"
    assert (
        store.read_bytes(
            ref.attachment_id,
            conversation_id="conversation-a",
            max_bytes=64 * 1024 * 1024,
        )
        == b"0123456789"
    )
    assert DEFAULT_MAX_PROVIDER_BYTES == 32 * 1024 * 1024
    assert (
        b"".join(
            store.iter_bytes(
                ref.attachment_id,
                conversation_id="conversation-a",
                max_bytes=32 * 1024 * 1024,
                chunk_size=3,
            )
        )
        == b"0123456789"
    )


def test_thumbnail_storage_rejects_traversal_cross_owner_and_oversize(tmp_path: Path) -> None:
    source = tmp_path / "image.png"
    source.write_bytes(b"not decoded by storage-level test")
    store = _store(tmp_path)
    ref = store.stage(source, source=AttachmentSource.PICKER, mime_type="image/png")
    service = AttachmentThumbnailService(store)

    with pytest.raises(ValueError):
        store.write_thumbnail("../escape.png", b"x", conversation_id="conversation-a")
    with pytest.raises(ValueError):
        store.read_thumbnail("../escape.png", conversation_id="conversation-a")
    with pytest.raises(AttachmentOwnershipError):
        service.read(ref.attachment_id, conversation_id="conversation-b")
    with pytest.raises(AttachmentContentTooLarge):
        store.write_thumbnail(
            ref.attachment_id,
            b"x" * (DEFAULT_MAX_THUMBNAIL_BYTES + 1),
            conversation_id="conversation-a",
        )
    with pytest.raises(ValueError):
        store.write_thumbnail(
            ref.attachment_id,
            b"x",
            conversation_id="conversation-a",
            max_bytes=DEFAULT_MAX_THUMBNAIL_BYTES + 1,
        )
    with pytest.raises(ValueError):
        service.create(
            ref.attachment_id,
            conversation_id="conversation-a",
            max_width=MAX_THUMBNAIL_EDGE + 1,
        )

    assert not (tmp_path / "conversation-a" / "attachments" / "escape.png").exists()
    assert _files(tmp_path / "conversation-a" / "attachments" / "thumbnails") == []


def test_attachment_ref_json_contract_rejects_coercion_and_extra_fields(tmp_path: Path) -> None:
    source = tmp_path / "strict.txt"
    source.write_bytes(b"strict contract")
    store = _store(tmp_path)
    ref = store.stage(source, source=AttachmentSource.PICKER)

    with pytest.raises(ValueError):
        AttachmentRef.from_dict({**ref.to_dict(), "size_bytes": str(ref.size_bytes)})
    with pytest.raises(ValueError):
        AttachmentRef.from_dict({**ref.to_dict(), "unexpected": True})
    with pytest.raises(ValueError):
        AttachmentRef.from_dict({**ref.to_dict(), "attachment_id": f" {ref.attachment_id}"})


def test_pillow_thumbnail_output_is_dimension_and_weight_bounded(tmp_path: Path) -> None:
    source = tmp_path / "source-image.png"
    try:
        image_module = importlib.import_module("PIL.Image")
    except ImportError:
        source.write_bytes(b"Pillow optional dependency unavailable")
        store = _store(tmp_path)
        ref = store.stage(source, source=AttachmentSource.DROP, mime_type="image/png")
        with pytest.raises(ThumbnailUnavailableError, match="Pillow"):
            AttachmentThumbnailService(store).create(ref.attachment_id, conversation_id="conversation-a")
        return
    image_module.new("RGB", (640, 320), color=(17, 33, 65)).save(source, format="PNG")
    store = _store(tmp_path)
    ref = store.stage(source, source=AttachmentSource.DROP, mime_type="image/png")
    service = AttachmentThumbnailService(store)

    with pytest.raises(AttachmentContentTooLarge):
        service.create(ref.attachment_id, conversation_id="conversation-a", max_bytes=1)

    thumbnail = service.create(
        ref.attachment_id,
        conversation_id="conversation-a",
        max_width=64,
        max_height=48,
        max_bytes=DEFAULT_MAX_THUMBNAIL_BYTES,
    )

    assert (thumbnail.width, thumbnail.height) == (64, 32)
    assert thumbnail.size_bytes == len(thumbnail.payload) <= DEFAULT_MAX_THUMBNAIL_BYTES
    assert service.read(ref.attachment_id, conversation_id="conversation-a") == thumbnail.payload


def test_refs_manifest_and_audit_never_persist_source_path_or_file_content(tmp_path: Path) -> None:
    secret_content = "api_key=NEVER_PERSIST_THIS_ATTACHMENT_CONTENT_123456789"
    original = tmp_path / "picker-origin-should-not-persist" / "credentials.txt"
    original.parent.mkdir()
    original.write_text(secret_content, encoding="utf-8")
    audits: list[tuple[str, dict[str, object]]] = []
    store = _store(tmp_path, audit_callback=lambda event, payload: audits.append((event, payload)))

    ref = store.stage(
        original,
        source=AttachmentSource.PICKER,
        display_name="credentials.txt",
    )
    store.read_bytes(ref.attachment_id, conversation_id="conversation-a")

    manifest = (tmp_path / "conversation-a" / "attachments" / "refs.json").read_text(encoding="utf-8")
    serialized_ref = json.dumps(ref.to_dict(), ensure_ascii=False)
    serialized_audit = json.dumps(audits, ensure_ascii=False)
    for persisted in (manifest, serialized_ref, serialized_audit):
        assert str(original.resolve()) not in persisted
        assert secret_content not in persisted
        assert "NEVER_PERSIST_THIS_ATTACHMENT_CONTENT" not in persisted
    assert [event for event, _payload in audits] == ["attachment_staged", "sensitive_attachment_read"]
    assert all(
        set(payload) <= {"attachment_id", "conversation_id", "mime_type", "size_bytes", "display_name"}
        for _, payload in audits
    )


def test_stage_many_commits_one_manifest_and_reports_zero_based_item_progress(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = tmp_path / "first.txt"
    second = tmp_path / "second.bin"
    third = tmp_path / "third.csv"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    third.write_bytes(b"third")
    store = _store(tmp_path)
    progress = []
    write_calls = 0
    real_write_refs = store._write_refs

    def counted_write_refs(refs: dict[str, AttachmentRef]) -> None:
        nonlocal write_calls
        write_calls += 1
        real_write_refs(refs)

    monkeypatch.setattr(store, "_write_refs", counted_write_refs)
    operation_id = "f2:" + ("a" * 125)
    assert len(operation_id) == 128
    result = store.stage_many(
        (
            AttachmentStageItem(first, AttachmentSource.PICKER),
            AttachmentStageItem(second, AttachmentSource.DROP),
            AttachmentStageItem(third, AttachmentSource.CLIPBOARD),
        ),
        operation_id=operation_id,
        progress_callback=progress.append,
        cancellation=threading.Event(),
    )

    assert write_calls == 1
    assert result.operation_id == operation_id
    assert result.preexisting_refs == ()
    assert result.created_refs == result.refs
    assert store.list() == tuple(sorted(result.refs, key=lambda ref: (ref.created_at, ref.attachment_id)))
    assert [(item.item_index, item.item_count) for item in progress] == [(0, 3), (1, 3), (2, 3)]
    assert [item.operation_id for item in progress] == [operation_id] * 3
    assert [item.display_name for item in progress] == ["first.txt", "second.bin", "third.csv"]
    assert [item.batch_bytes_copied for item in progress] == [5, 11, 16]

    with pytest.raises(ValueError, match="operation_id"):
        store.stage_many(
            (AttachmentStageItem(first, AttachmentSource.PICKER),),
            operation_id=operation_id + "x",
        )


def test_stage_many_failure_rolls_back_new_refs_and_blobs_but_preserves_preexisting_dedup(
    tmp_path: Path,
) -> None:
    audits: list[tuple[str, dict[str, object]]] = []
    store = _store(tmp_path, audit_callback=lambda event, payload: audits.append((event, payload)))
    shared = tmp_path / "shared.bin"
    new = tmp_path / "new.bin"
    missing = tmp_path / "missing.bin"
    shared.write_bytes(b"preexisting shared bytes")
    new.write_bytes(b"must roll back")
    preexisting = store.stage(shared, source=AttachmentSource.PICKER)
    audits.clear()

    operation_id = "operation-retry-002"
    with pytest.raises(FileNotFoundError, match="no encontrado"):
        store.stage_many(
            (
                AttachmentStageItem(new, AttachmentSource.CLIPBOARD),
                AttachmentStageItem(missing, AttachmentSource.PICKER),
                AttachmentStageItem(shared, AttachmentSource.DROP),
            ),
            operation_id=operation_id,
            cancellation=threading.Event(),
        )

    assert store.list() == (preexisting,)
    assert [path.name for path in _files(tmp_path / "conversation-a" / "attachments" / "blobs")] == [preexisting.sha256]
    assert _files(tmp_path / "conversation-a" / "attachments" / "partials") == []
    assert audits == []

    missing.write_bytes(b"retry now succeeds")
    retried = store.stage_many(
        (
            AttachmentStageItem(new, AttachmentSource.CLIPBOARD),
            AttachmentStageItem(missing, AttachmentSource.PICKER),
            AttachmentStageItem(shared, AttachmentSource.DROP),
        ),
        operation_id=operation_id,
        cancellation=threading.Event(),
    )

    assert retried.operation_id == operation_id
    assert retried.preexisting_refs == (preexisting,)
    assert retried.refs[-1] == preexisting
    assert len(retried.created_refs) == 2
    assert {ref.attachment_id for ref in store.list()} == {ref.attachment_id for ref in retried.refs}


def test_stage_many_reports_incomplete_rollback_when_identity_cleanup_returns_false(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "rollback-visible.bin"
    missing = tmp_path / "missing-after-first-item.bin"
    source.write_bytes(b"orphan must remain detectable")
    store = _store(tmp_path)
    real_remove = store._remove_owned_artifact

    def refuse_blob_cleanup(artifact, *, allow_relocated: bool = True) -> bool:
        if artifact.path.parent.name == "blobs":
            return False
        return real_remove(artifact, allow_relocated=allow_relocated)

    monkeypatch.setattr(store, "_remove_owned_artifact", refuse_blob_cleanup)

    with pytest.raises(AttachmentError, match="Rollback incompleto"):
        store.stage_many(
            (
                AttachmentStageItem(source, AttachmentSource.PICKER),
                AttachmentStageItem(missing, AttachmentSource.PICKER),
            ),
            operation_id="rollback-visible-005",
        )

    assert store.list() == ()
    assert len(_files(tmp_path / "conversation-a" / "attachments" / "blobs")) == 1
    assert _files(tmp_path / "conversation-a" / "attachments" / "partials") == []


def test_stage_many_cancellation_rolls_back_every_item_in_the_operation(tmp_path: Path) -> None:
    first = tmp_path / "first-cancel.bin"
    second = tmp_path / "second-cancel.bin"
    first.write_bytes(b"first batch item")
    second.write_bytes(b"second batch item")
    store = _store(tmp_path)
    cancellation = threading.Event()

    def cancel_during_second(progress) -> None:
        if progress.item_index == 1:
            cancellation.set()

    with pytest.raises(AttachmentStageCancelled):
        store.stage_many(
            (
                AttachmentStageItem(first, AttachmentSource.PICKER),
                AttachmentStageItem(second, AttachmentSource.DROP),
            ),
            operation_id="operation-cancel-003",
            progress_callback=cancel_during_second,
            cancellation=cancellation,
        )

    assert store.list() == ()
    assert _files(tmp_path / "conversation-a" / "attachments" / "blobs") == []
    assert _files(tmp_path / "conversation-a" / "attachments" / "partials") == []


def test_failed_batch_never_deletes_blob_repaired_for_preexisting_ref(tmp_path: Path) -> None:
    shared = tmp_path / "preexisting-missing-blob.bin"
    missing = tmp_path / "missing-second.bin"
    shared.write_bytes(b"preexisting ref must survive")
    store = _store(tmp_path)
    preexisting = store.stage(shared, source=AttachmentSource.PICKER)
    blob = tmp_path / "conversation-a" / "attachments" / "blobs" / preexisting.sha256
    blob.unlink()

    with pytest.raises(FileNotFoundError):
        store.stage_many(
            (
                AttachmentStageItem(shared, AttachmentSource.DROP),
                AttachmentStageItem(missing, AttachmentSource.PICKER),
            ),
            operation_id="operation-preexisting-repair-004",
            cancellation=threading.Event(),
        )

    assert store.list() == (preexisting,)
    assert blob.read_bytes() == shared.read_bytes()
    assert _files(tmp_path / "conversation-a" / "attachments" / "partials") == []


def test_same_size_corrupt_orphan_blob_is_never_published_as_a_ref(tmp_path: Path) -> None:
    source = tmp_path / "authorized.bin"
    source.write_bytes(b"AAAA")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    store = _store(tmp_path)
    orphan = tmp_path / "conversation-a" / "attachments" / "blobs" / digest
    orphan.write_bytes(b"BBBB")

    with pytest.raises(AttachmentError, match="Hash"):
        store.stage(source, source=AttachmentSource.PICKER)

    assert store.list() == ()
    assert orphan.read_bytes() == b"BBBB"
    assert not (tmp_path / "conversation-a" / "attachments" / "refs.json").exists()
    assert _files(tmp_path / "conversation-a" / "attachments" / "partials") == []


@pytest.mark.parametrize("schema_version", [True, 1.0, "1", None, -1])
def test_corrupt_manifest_schema_version_fails_closed_as_attachment_error(
    tmp_path: Path,
    schema_version: object,
) -> None:
    store = _store(tmp_path)
    refs_file = tmp_path / "conversation-a" / "attachments" / "refs.json"
    refs_file.write_text(
        json.dumps(
            {
                "schema": attachment_store_module.ATTACHMENT_STORE_SCHEMA,
                "schema_version": schema_version,
                "conversation_id": "conversation-a",
                "refs": [],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(AttachmentError, match="Version"):
        store.list()


def test_iter_bytes_does_not_hold_store_lock_while_consumer_is_paused(tmp_path: Path) -> None:
    source = tmp_path / "stream.bin"
    source.write_bytes(b"abcdef")
    store = _store(tmp_path)
    peer = _store(tmp_path)
    ref = store.stage(source, source=AttachmentSource.PICKER)
    iterator = store.iter_bytes(
        ref.attachment_id,
        conversation_id="conversation-a",
        chunk_size=2,
    )
    assert next(iterator) == b"ab"
    completed = threading.Event()
    observed: dict[str, object] = {}

    def inspect_while_paused() -> None:
        try:
            observed["metadata"] = peer.metadata(ref.attachment_id, conversation_id="conversation-a")
            peer.delete(ref.attachment_id, conversation_id="conversation-a")
        except BaseException as exc:  # captured for deterministic assertion on the caller thread
            observed["delete_error"] = exc
        finally:
            completed.set()

    thread = threading.Thread(target=inspect_while_paused)
    thread.start()
    finished_without_consumer_resume = completed.wait(1.0)
    iterator.close()
    thread.join(timeout=2.0)

    assert finished_without_consumer_resume is True
    assert observed["metadata"] == ref
    assert isinstance(observed.get("delete_error"), AttachmentError)
    assert "lector activo" in str(observed["delete_error"])
    assert peer.delete(ref.attachment_id, conversation_id="conversation-a") is True


def test_authorized_backend_opener_is_id_scoped_verified_and_never_audits_a_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "picker-private" / "reveal.txt"
    source.parent.mkdir()
    source.write_bytes(b"backend opener bytes")
    audits: list[tuple[str, dict[str, object]]] = []
    store = _store(tmp_path, audit_callback=lambda event, payload: audits.append((event, payload)))
    ref = store.stage(source, source=AttachmentSource.PICKER)
    opened_streams: list[BinaryIO] = []

    def fake_os_opener(stream: BinaryIO) -> None:
        opened_streams.append(stream)
        assert stream.read() == source.read_bytes()
        with pytest.raises(AttachmentError, match="lector activo"):
            store.delete(ref.attachment_id, conversation_id="conversation-a")

    store.invoke_authorized_opener(
        fake_os_opener,
        attachment_id=ref.attachment_id,
        conversation_id="conversation-a",
    )

    assert len(opened_streams) == 1
    assert opened_streams[0].closed
    private_blob = tmp_path / "conversation-a" / "attachments" / "blobs" / ref.sha256
    assert private_blob.parent.name == "blobs"
    assert private_blob.name == ref.sha256
    serialized = json.dumps({"ref": ref.to_dict(), "audits": audits}, ensure_ascii=False)
    assert str(source.resolve()) not in serialized
    assert str(private_blob) not in serialized
    assert "file://" not in serialized
    assert [event for event, _payload in audits] == ["attachment_staged", "attachment_read"]
    assert all("path" not in str(key).casefold() for _event, payload in audits for key in payload)

    private_blob.write_bytes(b"x" * ref.size_bytes)
    with pytest.raises(AttachmentError, match="Hash"):
        store.invoke_authorized_opener(
            fake_os_opener,
            attachment_id=ref.attachment_id,
            conversation_id="conversation-a",
        )
    private_blob.write_bytes(source.read_bytes())

    calls = 0

    def must_not_open(_stream: BinaryIO) -> None:
        nonlocal calls
        calls += 1

    with pytest.raises(AttachmentOwnershipError):
        store.invoke_authorized_opener(
            must_not_open,
            attachment_id=ref.attachment_id,
            conversation_id="conversation-b",
        )
    with pytest.raises(ValueError):
        store.invoke_authorized_opener(
            must_not_open,
            attachment_id="../reveal.txt",
            conversation_id="conversation-a",
        )

    original_is_symlink = Path.is_symlink

    def blob_link(candidate: Path) -> bool:
        return candidate == private_blob or original_is_symlink(candidate)

    monkeypatch.setattr(Path, "is_symlink", blob_link)
    with pytest.raises(AttachmentError, match="link ni reparse"):
        store.invoke_authorized_opener(
            must_not_open,
            attachment_id=ref.attachment_id,
            conversation_id="conversation-a",
        )
    assert calls == 0


def test_stage_root_move_before_manifest_never_resurrects_or_contaminates_quarantine(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "long-stage.bin"
    source.write_bytes(b"stage-barrier" * (COPY_CHUNK_BYTES // 8))
    store = _store(tmp_path)
    conversation_root = tmp_path / "conversation-a"
    quarantine_root = tmp_path / "conversation-a.quarantine"
    manifest_ready = threading.Event()
    release_manifest = threading.Event()
    outcome: dict[str, object] = {}
    real_write_refs = store._write_refs

    def barrier_write_refs(refs: dict[str, AttachmentRef]) -> None:
        if refs and not manifest_ready.is_set():
            manifest_ready.set()
            assert release_manifest.wait(3.0)
        real_write_refs(refs)

    def stage_in_thread() -> None:
        try:
            outcome["ref"] = store.stage(source, source=AttachmentSource.PICKER)
        except BaseException as exc:
            outcome["error"] = exc

    monkeypatch.setattr(store, "_write_refs", barrier_write_refs)
    thread = threading.Thread(target=stage_in_thread)
    thread.start()
    assert manifest_ready.wait(3.0)
    conversation_root.rename(quarantine_root)
    release_manifest.set()
    thread.join(timeout=5.0)

    assert not thread.is_alive()
    assert isinstance(outcome.get("error"), AttachmentError)
    assert "ref" not in outcome
    assert not conversation_root.exists()
    private_root = quarantine_root / "attachments"
    assert not (private_root / "refs.json").exists()
    assert _files(private_root / "blobs") == []
    assert _files(private_root / "partials") == []


def test_stage_binds_partial_creation_to_verified_directory_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "directory-bound-stage.bin"
    source.write_bytes(b"directory-bound staging")
    store = _store(tmp_path)
    partials = tmp_path / "conversation-a" / "attachments" / "partials"
    displaced = partials.with_name("partials.quarantine")
    real_open = attachment_store_module.os.open
    attempted = False

    def swap_before_partial_create(path, flags, *args, **kwargs):
        nonlocal attempted
        candidate = Path(path)
        is_partial_create = (
            not attempted
            and candidate.name.startswith("stage-")
            and candidate.name.endswith(".part")
            and bool(flags & os.O_CREAT)
        )
        if is_partial_create:
            attempted = True
            if os.name == "posix":
                partials.rename(displaced)
                partials.mkdir()
            else:
                with pytest.raises(PermissionError):
                    partials.rename(displaced)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(attachment_store_module.os, "open", swap_before_partial_create)

    if os.name == "posix":
        with pytest.raises(AttachmentError, match="parcial|Rollback incompleto"):
            store.stage(source, source=AttachmentSource.PICKER)
        assert _files(partials) == []
        assert len(_files(displaced)) == 1
    else:
        ref = store.stage(source, source=AttachmentSource.PICKER)
        assert store.read_bytes(ref.attachment_id, conversation_id="conversation-a") == source.read_bytes()
        assert not displaced.exists()
    assert attempted is True


def test_delete_root_move_before_manifest_preserves_quarantine_and_never_resurrects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "delete-race.bin"
    source.write_bytes(b"delete-race")
    store = _store(tmp_path)
    ref = store.stage(source, source=AttachmentSource.PICKER)
    conversation_root = tmp_path / "conversation-a"
    quarantine_root = tmp_path / "conversation-a.quarantine"
    manifest_ready = threading.Event()
    release_manifest = threading.Event()
    outcome: dict[str, object] = {}
    real_write_refs = store._write_refs

    def barrier_write_refs(refs: dict[str, AttachmentRef]) -> None:
        if not manifest_ready.is_set():
            manifest_ready.set()
            assert release_manifest.wait(3.0)
        real_write_refs(refs)

    def delete_in_thread() -> None:
        try:
            outcome["deleted"] = store.delete(ref.attachment_id, conversation_id="conversation-a")
        except BaseException as exc:
            outcome["error"] = exc

    monkeypatch.setattr(store, "_write_refs", barrier_write_refs)
    thread = threading.Thread(target=delete_in_thread)
    thread.start()
    assert manifest_ready.wait(3.0)
    conversation_root.rename(quarantine_root)
    release_manifest.set()
    thread.join(timeout=5.0)

    assert not thread.is_alive()
    assert isinstance(outcome.get("error"), AttachmentError)
    assert "deleted" not in outcome
    assert not conversation_root.exists()
    manifest = json.loads((quarantine_root / "attachments" / "refs.json").read_text(encoding="utf-8"))
    assert [item["attachment_id"] for item in manifest["refs"]] == [ref.attachment_id]
    assert (quarantine_root / "attachments" / "blobs" / ref.sha256).read_bytes() == source.read_bytes()


def test_delete_after_manifest_never_unlinks_files_from_a_reassigned_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "delete-after-manifest.bin"
    source.write_bytes(b"old-owner-bytes")
    store = _store(tmp_path)
    ref = store.stage(source, source=AttachmentSource.PICKER)
    store.write_thumbnail(ref.attachment_id, b"old-owner-thumbnail", conversation_id="conversation-a")
    conversation_root = tmp_path / "conversation-a"
    quarantine_root = tmp_path / "conversation-a.quarantine"
    removal_ready = threading.Event()
    release_removal = threading.Event()
    outcome: dict[str, object] = {}
    real_unlink_exact = attachment_store_module._unlink_exact_artifact

    def barrier_unlink_exact(path: Path, *, expected_identity) -> bool:
        if not removal_ready.is_set():
            removal_ready.set()
            assert release_removal.wait(3.0)
        return real_unlink_exact(path, expected_identity=expected_identity)

    def delete_in_thread() -> None:
        try:
            outcome["deleted"] = store.delete(ref.attachment_id, conversation_id="conversation-a")
        except BaseException as exc:
            outcome["error"] = exc

    monkeypatch.setattr(attachment_store_module, "_unlink_exact_artifact", barrier_unlink_exact)
    thread = threading.Thread(target=delete_in_thread)
    thread.start()
    assert removal_ready.wait(3.0)
    conversation_root.rename(quarantine_root)
    conversation_root.mkdir()
    new_private = conversation_root / "attachments"
    for directory in (new_private, new_private / "blobs", new_private / "partials", new_private / "thumbnails"):
        directory.mkdir(exist_ok=True)
    new_blob = new_private / "blobs" / ref.sha256
    new_thumbnail = new_private / "thumbnails" / f"{ref.attachment_id}.png"
    new_blob.write_bytes(b"new-owner-blob")
    new_thumbnail.write_bytes(b"new-owner-thumbnail")
    release_removal.set()
    thread.join(timeout=5.0)

    assert not thread.is_alive()
    assert isinstance(outcome.get("error"), AttachmentError)
    assert "deleted" not in outcome
    assert new_blob.read_bytes() == b"new-owner-blob"
    assert new_thumbnail.read_bytes() == b"new-owner-thumbnail"
    old_private = quarantine_root / "attachments"
    assert (old_private / "blobs" / ref.sha256).read_bytes() == source.read_bytes()
    assert (old_private / "thumbnails" / f"{ref.attachment_id}.png").read_bytes() == b"old-owner-thumbnail"


def test_thumbnail_root_move_at_atomic_commit_cleans_partial_without_resurrection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "thumbnail-race.png"
    source.write_bytes(b"image bytes")
    store = _store(tmp_path)
    ref = store.stage(source, source=AttachmentSource.PICKER, mime_type="image/png")
    conversation_root = tmp_path / "conversation-a"
    quarantine_root = tmp_path / "conversation-a.quarantine"
    thumbnail = conversation_root / "attachments" / "thumbnails" / f"{ref.attachment_id}.png"
    commit_ready = threading.Event()
    release_commit = threading.Event()
    outcome: dict[str, object] = {}
    real_replace = attachment_store_module.os.replace

    def barrier_replace(source_path, target_path, *args, **kwargs) -> None:
        targets_thumbnail = Path(target_path) == thumbnail or (
            Path(target_path).name == thumbnail.name and kwargs.get("dst_dir_fd") is not None
        )
        if targets_thumbnail:
            commit_ready.set()
            assert release_commit.wait(3.0)
        real_replace(source_path, target_path, *args, **kwargs)

    def write_in_thread() -> None:
        try:
            store.write_thumbnail(ref.attachment_id, b"bounded-preview", conversation_id="conversation-a")
            outcome["written"] = True
        except BaseException as exc:
            outcome["error"] = exc

    monkeypatch.setattr(attachment_store_module.os, "replace", barrier_replace)
    thread = threading.Thread(target=write_in_thread)
    thread.start()
    assert commit_ready.wait(3.0)
    if os.name == "nt":
        with pytest.raises(PermissionError):
            conversation_root.rename(quarantine_root)
    else:
        conversation_root.rename(quarantine_root)
    release_commit.set()
    thread.join(timeout=5.0)

    assert not thread.is_alive()
    if os.name == "nt":
        assert outcome == {"written": True}
        assert conversation_root.is_dir()
        assert thumbnail.read_bytes() == b"bounded-preview"
        assert not quarantine_root.exists()
    else:
        assert isinstance(outcome.get("error"), AttachmentError)
        assert "written" not in outcome
        assert not conversation_root.exists()
        assert quarantine_root.is_dir()
        assert not (quarantine_root / "attachments" / "thumbnails" / f"{ref.attachment_id}.png").exists()


def _consume_blob_via(store: ConversationAttachmentStore, attachment_id: str, access: str) -> bytes:
    if access == "open_stream":
        with store.open_stream(attachment_id, conversation_id="conversation-a") as handle:
            return handle.read()
    if access == "read_bytes":
        return store.read_bytes(attachment_id, conversation_id="conversation-a")
    return b"".join(store.iter_bytes(attachment_id, conversation_id="conversation-a", chunk_size=2))


@pytest.mark.parametrize("access", ["open_stream", "read_bytes", "iter_bytes"])
def test_all_blob_read_ports_reject_real_external_hardlinks(tmp_path: Path, access: str) -> None:
    source = tmp_path / f"hardlink-{access}.bin"
    source.write_bytes(b"immutable private bytes")
    store = _store(tmp_path)
    ref = store.stage(source, source=AttachmentSource.PICKER)
    blob = tmp_path / "conversation-a" / "attachments" / "blobs" / ref.sha256
    external_alias = tmp_path / f"external-{access}.alias"
    os.link(blob, external_alias)

    with pytest.raises(AttachmentError, match="archivo regular privado"):
        _consume_blob_via(store, ref.attachment_id, access)

    assert external_alias.read_bytes() == source.read_bytes()
    assert store._read_leases == {}


@pytest.mark.parametrize("access", ["open_stream", "read_bytes", "iter_bytes"])
def test_all_blob_read_ports_reject_replacement_between_lstat_and_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    access: str,
) -> None:
    source = tmp_path / f"replacement-{access}.bin"
    source.write_bytes(b"same bytes and size, different identity")
    store = _store(tmp_path)
    ref = store.stage(source, source=AttachmentSource.PICKER)
    blob = tmp_path / "conversation-a" / "attachments" / "blobs" / ref.sha256
    displaced = tmp_path / f"displaced-{access}.bin"
    real_open = attachment_store_module.os.open
    replaced = False

    def replace_before_open(path, flags, *args, **kwargs):
        nonlocal replaced
        if Path(path) == blob and not replaced and flags & os.O_RDONLY == os.O_RDONLY:
            replaced = True
            blob.replace(displaced)
            blob.write_bytes(source.read_bytes())
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(attachment_store_module.os, "open", replace_before_open)
    with pytest.raises(AttachmentError, match="cambio durante la autorizacion"):
        _consume_blob_via(store, ref.attachment_id, access)

    assert replaced is True
    assert store._read_leases == {}


@pytest.mark.skipif(os.name == "nt", reason="Regresion POSIX; se ejecuta tambien bajo WSL")
def test_posix_descriptor_relative_delete_rejects_a_preexisting_leaf_replacement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    victim = tmp_path / "victim"
    replacement = tmp_path / "replacement-owner"
    victim.write_bytes(b"old-owner")
    replacement.write_bytes(b"replacement-owner")
    identity = attachment_store_module._file_identity(os.lstat(victim))
    real_unlink = attachment_store_module.os.unlink
    victim.unlink()
    replacement.replace(victim)
    unlink_attempted = False

    def observe_unlink(name, *, dir_fd=None) -> None:
        nonlocal unlink_attempted
        unlink_attempted = True
        real_unlink(name, dir_fd=dir_fd)

    monkeypatch.setattr(attachment_store_module.os, "unlink", observe_unlink)
    assert attachment_store_module._unlink_exact_artifact(victim, expected_identity=identity) is False

    assert unlink_attempted is False
    assert victim.read_bytes() == b"replacement-owner"


@pytest.mark.skipif(os.name == "nt", reason="Regresion POSIX; se ejecuta tambien bajo WSL")
def test_posix_descriptor_relative_delete_removes_the_verified_leaf(tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    victim.write_bytes(b"owned")
    identity = attachment_store_module._file_identity(os.lstat(victim))

    assert attachment_store_module._identity_bound_delete_available() is True
    assert attachment_store_module._unlink_exact_artifact(victim, expected_identity=identity) is True
    assert not victim.exists()


@pytest.mark.parametrize("cancel_first", [True, False])
def test_cancel_before_publication_rolls_back_and_late_cancel_is_refused(tmp_path: Path, cancel_first: bool) -> None:
    from unittest.mock import patch

    from nexo.attachment_cancellation import AttachmentStageCancellation

    source = tmp_path / "nota.txt"
    source.write_text("nota de prueba", encoding="utf-8")
    gate = AttachmentStageCancellation()
    store = _store(tmp_path)
    begin = gate.begin_publication

    def publication() -> bool:
        if cancel_first:
            assert gate.request_cancel()
        result = begin()
        if not cancel_first:
            assert not gate.request_cancel()
        return result

    with patch.object(gate, "begin_publication", side_effect=publication):
        if cancel_first:
            with pytest.raises(AttachmentStageCancelled):
                store.stage(source, source=AttachmentSource.CLIPBOARD, cancellation=gate)
            assert store.list() == ()
            assert _files(tmp_path / "conversation-a" / "attachments" / "blobs") == []
        else:
            ref = store.stage(source, source=AttachmentSource.CLIPBOARD, cancellation=gate)
            assert store.list() == (ref,)
