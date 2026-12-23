"""El catalogo compartido no pierde escrituras entre Desktop y TUI."""

from __future__ import annotations

import errno
import multiprocessing
import sys
import threading
import time
from collections.abc import Iterator
from multiprocessing.process import BaseProcess
from multiprocessing.synchronize import Event
from pathlib import Path

import pytest

import nexo.file_lock as locks
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import ConversationScopeStore
from nexo.file_lock import exclusive_file_lock


def _write_status(root: str, conversation_id: str, ready, start) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(Path(root)))
    save = catalog._save_state

    def slow_save() -> None:
        time.sleep(0.15)  # Amplifica leer-modificar-escribir concurrentes.
        save()

    catalog._save_state = slow_save
    ready.put(conversation_id)
    if not start.wait(15):
        raise TimeoutError("no se inicio la prueba")
    catalog.set_runtime_status(conversation_id, "awaiting_approval")


def test_two_processes_preserve_both_runtime_updates(tmp_path: Path) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path))
    for name in ("desktop", "terminal"):
        catalog.create(name)
    ctx = multiprocessing.get_context("spawn")
    ready = ctx.Queue()
    start = ctx.Event()
    children = [
        ctx.Process(target=_write_status, args=(str(tmp_path), name, ready, start)) for name in ("desktop", "terminal")
    ]
    try:
        for child in children:
            child.start()
        assert {ready.get(timeout=20), ready.get(timeout=20)} == {"desktop", "terminal"}
        start.set()
        for child in children:
            child.join(20)
            assert child.exitcode == 0
        assert catalog.get("desktop").runtime_status.value == "awaiting_approval"
        assert catalog.get("terminal").runtime_status.value == "awaiting_approval"
    finally:
        start.set()
        for child in children:
            if child.is_alive():
                child.terminate()
                child.join(5)
        ready.close()
        ready.join_thread()


def _hold_lock(path: str, ready: Event, release: Event) -> None:
    with exclusive_file_lock(Path(path)):
        ready.set()
        if not release.wait(15):
            raise TimeoutError("no se libero el centinela en la prueba")


@pytest.fixture
def held_lock(tmp_path: Path) -> Iterator[tuple[Path, BaseProcess, Event]]:
    ctx = multiprocessing.get_context("spawn")
    ready = ctx.Event()
    release = ctx.Event()
    lock_dir = tmp_path / "locks"
    lock_dir.mkdir()
    sentinel = lock_dir / "catalog.lock"
    child = ctx.Process(target=_hold_lock, args=(str(sentinel), ready, release))
    child.start()
    try:
        assert ready.wait(15)
        yield sentinel, child, release
    finally:
        if child.is_alive():
            release.set()
            child.join(5)
        if child.is_alive():
            child.kill()
            child.join(5)
        child.close()


@pytest.mark.parametrize("windows_timeout", [0.0, 0.05, 10.0])
def test_contended_lock_waits_or_fails_closed(
    held_lock: tuple[Path, BaseProcess, Event], windows_timeout: float
) -> None:
    sentinel, child, release = held_lock
    if sys.platform == "win32" and windows_timeout < 0.12:
        started = time.perf_counter()
        with (
            pytest.raises(OSError, match="Plazo agotado") as failure,
            exclusive_file_lock(sentinel, windows_timeout=windows_timeout),
        ):
            pytest.fail("se entro en la seccion critica con el lock ocupado")
        assert failure.value.errno == errno.EDEADLK
        assert windows_timeout <= time.perf_counter() - started < 0.8
        assert child.is_alive()
        release.set()
        with exclusive_file_lock(sentinel):
            assert sentinel.is_file()
        return

    # La demora fija es la duración de la sección crítica, con el dueño ya listo.
    timer = threading.Timer(0.12, release.set)
    started = time.perf_counter()
    timer.start()
    try:
        with exclusive_file_lock(sentinel, windows_timeout=windows_timeout):
            assert release.is_set()
            if sys.platform == "win32":
                assert time.perf_counter() - started < 0.8
    finally:
        timer.cancel()
        timer.join()


def test_process_death_releases_os_lock(held_lock: tuple[Path, BaseProcess, Event]) -> None:
    sentinel, child, _release = held_lock
    original = sentinel.stat()
    child.terminate()
    child.join(5)
    assert not child.is_alive()
    with exclusive_file_lock(sentinel):
        assert sentinel.is_file()
        assert sentinel.stat().st_ino == original.st_ino
        assert list(sentinel.parent.iterdir()) == [sentinel]


def test_reentrant_guard_and_exception_release(tmp_path: Path) -> None:
    sentinel = tmp_path / "catalog.lock"
    with pytest.raises(ValueError, match="prueba"):
        with exclusive_file_lock(sentinel), exclusive_file_lock(sentinel):
            raise ValueError("prueba")
    # Reentrar en el mismo hilo no vuelve a pedir al SO un lock ya poseido.
    with exclusive_file_lock(sentinel):
        assert sentinel.exists()


def test_lock_failure_never_mutates_catalog(monkeypatch, tmp_path: Path) -> None:
    catalog = ConversationCatalog(ConversationScopeStore(tmp_path))
    catalog.create("terminal")
    before = catalog.state_file.read_bytes()
    scope_before = catalog.scope_store.scope_file("terminal").read_bytes()

    def unavailable(_handle, *, windows_timeout: float) -> None:
        raise OSError("lock no disponible")

    monkeypatch.setattr(locks, "_lock_file", unavailable)
    with pytest.raises(OSError, match="lock no disponible"):
        catalog.set_runtime_status("terminal", "awaiting_approval")
    assert catalog.state_file.read_bytes() == before
    assert catalog.scope_store.scope_file("terminal").read_bytes() == scope_before
    # El fallo no envenena la guarda reentrante: el siguiente intento vuelve al SO.
    with pytest.raises(OSError, match="lock no disponible"):
        catalog.rename("terminal", "otro titulo")


def test_link_sentinel_is_rejected(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(locks, "is_link_or_reparse_point", lambda _path: True)
    with pytest.raises(OSError, match="enlace"), exclusive_file_lock(tmp_path / "catalog.lock"):
        pytest.fail("se entro sin lock valido")
