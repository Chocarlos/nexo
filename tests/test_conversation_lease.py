from __future__ import annotations

import multiprocessing
import time
from pathlib import Path

import pytest

from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_lease import ConversationLease, ConversationLeaseBusy
from nexo.conversation_scope import ConversationScopeStore


def _hold(root: str, ready) -> None:
    lease = ConversationLease.acquire(Path(root), "shared")
    try:
        catalog = ConversationCatalog(ConversationScopeStore(Path(root)))
        catalog.set_runtime_status("shared", "running")
        ready.set()
        time.sleep(30)
    finally:
        lease.close()


def _read_status(root: str, result) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(Path(root)))
    result.put(catalog.get("shared").runtime_status.value)


def test_same_process_has_one_owner_and_different_conversations_work(tmp_path: Path) -> None:
    first = ConversationLease.acquire(tmp_path, "shared")
    other = ConversationLease.acquire(tmp_path, "other")
    try:
        with pytest.raises(ConversationLeaseBusy):
            ConversationLease.acquire(tmp_path, "shared")
        with pytest.raises(ConversationLeaseBusy):
            ConversationLease.acquire(tmp_path, "SHARED")
    finally:
        first.close()
        other.close()
    first.close()  # idempotente
    replacement = ConversationLease.acquire(tmp_path, "shared")
    replacement.close()


def test_live_process_is_not_recovered_but_crashed_process_is(tmp_path: Path) -> None:
    ConversationCatalog(ConversationScopeStore(tmp_path)).create("shared")
    ctx = multiprocessing.get_context("spawn")
    ready = ctx.Event()
    result = ctx.Queue()
    owner = ctx.Process(target=_hold, args=(str(tmp_path), ready))
    reader = None
    owner.start()
    try:
        assert ready.wait(15)
        start = time.monotonic()
        with pytest.raises(ConversationLeaseBusy):
            ConversationLease.acquire(tmp_path, "shared")
        assert time.monotonic() - start < 2
        reader = ctx.Process(target=_read_status, args=(str(tmp_path), result))
        reader.start()
        assert result.get(timeout=15) == "running"
        reader.join(5)
        assert reader.exitcode == 0
        owner.terminate()
        owner.join(5)
        assert not owner.is_alive()
        reader = ctx.Process(target=_read_status, args=(str(tmp_path), result))
        reader.start()
        assert result.get(timeout=15) == "interrupted"
        reader.join(5)
        assert reader.exitcode == 0
        replacement = ConversationLease.acquire(tmp_path, "shared")
        replacement.close()
    finally:
        for child in (reader, owner):
            if child is not None and child.is_alive():
                child.terminate()
                child.join(5)
        result.close()
        result.join_thread()


@pytest.mark.parametrize("conversation_id", ["../escape", "", "x/y"])
def test_invalid_id_never_creates_lease(tmp_path: Path, conversation_id: str) -> None:
    with pytest.raises(ValueError):
        ConversationLease.acquire(tmp_path, conversation_id)
    assert not (tmp_path / "conversation-leases").exists()
