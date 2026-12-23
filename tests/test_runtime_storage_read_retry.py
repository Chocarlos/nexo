"""El lector de jobs resiste el reemplazo atomico concurrente del archivo.

En Windows ``os.replace`` deniega la apertura (``PermissionError``) durante un instante. El escritor ya
reintentaba; el lector no, y un ``mission.list`` o un ``get_job`` concurrente con un tick del conductor caia.
"""

import threading
from pathlib import Path

import pytest

from nexo.jobs import AgentJob
from nexo.runtime.storage import JobStore
from nexo.storage import read_text_retry


def test_read_text_retry_survives_transient_permission_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "state.json"
    target.write_text("{}", encoding="utf-8")
    original = Path.read_text
    attempts = 0

    def flaky(self: Path, *args: object, **kwargs: object) -> str:
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise PermissionError(13, "Permission denied")
        return original(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", flaky)

    assert read_text_retry(target, backoff_seconds=0) == "{}"
    assert attempts == 3


def test_read_text_retry_gives_up_after_the_configured_retries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "state.json"
    target.write_text("{}", encoding="utf-8")
    attempts = 0

    def denied(self: Path, *args: object, **kwargs: object) -> str:
        nonlocal attempts
        attempts += 1
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "read_text", denied)

    with pytest.raises(PermissionError):
        read_text_retry(target, retries=2, backoff_seconds=0)
    assert attempts == 3


def test_read_text_retry_does_not_mask_other_errors(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        read_text_retry(tmp_path / "missing.json", backoff_seconds=0)


def test_job_store_get_survives_a_concurrent_atomic_writer(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs")
    job = store.create(AgentJob.create(kind="task", objective="lectura concurrente", input_query="x"))
    stop = threading.Event()
    failures: list[BaseException] = []

    def writer() -> None:
        try:
            while not stop.is_set():
                store.save(job)
        except BaseException as exc:  # noqa: BLE001 - el escritor tambien debe sobrevivir
            failures.append(exc)

    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    try:
        for _ in range(400):
            assert store.get(job.job_id).job_id == job.job_id
    finally:
        stop.set()
        thread.join(5)

    assert not failures


def test_iter_jobs_skips_a_job_removed_between_listing_and_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = JobStore(tmp_path / "jobs")
    kept = store.create(AgentJob.create(kind="task", objective="queda", input_query="x"))
    vanished = store.create(AgentJob.create(kind="task", objective="desaparece", input_query="y"))
    original = Path.read_text

    def read(self: Path, *args: object, **kwargs: object) -> str:
        if self.name == f"{vanished.job_id}.json":
            raise FileNotFoundError(2, "No such file")
        return original(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", read)

    assert [job.job_id for job in store.iter_jobs()] == [kept.job_id]
