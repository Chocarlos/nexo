from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pytest

from nexo.jobs import AgentJob
from nexo.license_usage import LicenseUsageStore, default_license_usage_store
from nexo.licensing import (
    LICENSE_ENFORCEMENT_ENV,
    LICENSE_FILE_ENV,
    LicenseGate,
    LicenseService,
    LicenseStore,
)
from nexo.reporting import ReportGenerator


class FakeVerifier:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error

    def verify(self, document, *, installation_id_provider=None):
        if self.error is not None:
            raise self.error
        payload = document.get("payload", {})
        return dict(payload), {"signature": "valid", "key_id": "test"}


class MutableClock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


_JULY = datetime(2026, 7, 6, 12, 0, 0, tzinfo=timezone.utc)


def _july_clock() -> datetime:
    return _JULY


def _enforced_free_gate(tmp_path: Path) -> LicenseGate:
    # Sin licencia guardada -> snapshot free -> max_report_exports=1.
    service = LicenseService(store=LicenseStore(tmp_path / "license.json"), verifier=FakeVerifier())
    return LicenseGate(service=service)


def _generator(tmp_path: Path, gate: LicenseGate, usage: LicenseUsageStore) -> ReportGenerator:
    return ReportGenerator(
        data_dir=tmp_path / "data",
        workflow_store=None,
        license_gate=gate,
        usage_store=usage,
    )


def _enforced_enterprise_gate(base_dir: Path) -> LicenseGate:
    # Licencia enterprise valida via FakeVerifier: max_report_exports=-1 (sin limite).
    license_path = base_dir / "license.json"
    license_path.parent.mkdir(parents=True, exist_ok=True)
    license_path.write_text(
        json.dumps({"payload": {"edition": "enterprise", "status": "active"}}),
        encoding="utf-8",
    )
    service = LicenseService(store=LicenseStore(license_path), verifier=FakeVerifier())
    return LicenseGate(service=service)


def test_month_key_and_basic_recording_matches_file_shape(tmp_path) -> None:
    usage_path = tmp_path / "usage.json"
    store = LicenseUsageStore(usage_path, clock=_july_clock)

    assert store.month_key() == "2026-07"
    assert store.record_report_export() == 1
    assert store.record_report_export() == 2
    assert store.report_exports_this_month() == 2

    raw = json.loads(usage_path.read_text(encoding="utf-8"))
    assert raw["schema"] == "nexo.license_usage"
    assert raw["version"] == 1
    assert raw["report_exports"] == {"month": "2026-07", "count": 2}


def test_month_rollover_resets_counter(tmp_path) -> None:
    usage_path = tmp_path / "usage.json"
    clock = MutableClock(_JULY)
    store = LicenseUsageStore(usage_path, clock=clock)
    store.record_report_export()
    store.record_report_export()
    assert store.report_exports_this_month() == 2

    clock.now = datetime(2026, 8, 1, 0, 30, 0, tzinfo=timezone.utc)

    assert store.report_exports_this_month() == 0
    assert store.record_report_export() == 1
    raw = json.loads(usage_path.read_text(encoding="utf-8"))
    assert raw["report_exports"] == {"month": "2026-08", "count": 1}


def test_corrupt_usage_file_fails_open_and_recovers_on_record(tmp_path) -> None:
    usage_path = tmp_path / "usage.json"
    usage_path.write_text("{not json", encoding="utf-8")
    store = LicenseUsageStore(usage_path, clock=_july_clock)

    assert store.report_exports_this_month() == 0
    assert store.record_report_export() == 1

    raw = json.loads(usage_path.read_text(encoding="utf-8"))
    assert raw["report_exports"] == {"month": "2026-07", "count": 1}


def test_invalid_shape_fails_open_to_zero(tmp_path) -> None:
    usage_path = tmp_path / "usage.json"
    usage_path.write_text(json.dumps({"report_exports": []}), encoding="utf-8")
    store = LicenseUsageStore(usage_path, clock=_july_clock)

    assert store.report_exports_this_month() == 0


def test_write_oserror_fails_open_and_returns_memory_value(tmp_path) -> None:
    usage_path = tmp_path / "usage.json"
    store = LicenseUsageStore(usage_path, clock=_july_clock)
    assert store.record_report_export() == 1

    with mock.patch.object(Path, "replace", side_effect=OSError("disco lleno")):
        assert store.record_report_export() == 2

    # El archivo quedo sin actualizar: la lectura fail-open reporta lo persistido.
    assert store.report_exports_this_month() == 1


def test_concurrent_records_on_same_instance_count_all(tmp_path) -> None:
    usage_path = tmp_path / "usage.json"
    store = LicenseUsageStore(usage_path, clock=_july_clock)
    threads = [threading.Thread(target=store.record_report_export) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert store.report_exports_this_month() == 20
    raw = json.loads(usage_path.read_text(encoding="utf-8"))
    assert raw["report_exports"]["count"] == 20


def test_try_reserve_blocks_at_limit_without_incrementing(tmp_path) -> None:
    usage_path = tmp_path / "usage.json"
    store = LicenseUsageStore(usage_path, clock=_july_clock)

    assert store.try_reserve_report_export(2) == (True, 1)
    assert store.try_reserve_report_export(2) == (True, 2)
    assert store.try_reserve_report_export(2) == (False, 2)
    assert store.report_exports_this_month() == 2

    raw = json.loads(usage_path.read_text(encoding="utf-8"))
    assert raw["report_exports"] == {"month": "2026-07", "count": 2}


def test_try_reserve_none_or_negative_limit_never_blocks(tmp_path) -> None:
    # None (advisory/sin limite) y <0 (convencion enterprise -1) incrementan siempre.
    store = LicenseUsageStore(tmp_path / "usage.json", clock=_july_clock)

    assert store.try_reserve_report_export(None) == (True, 1)
    assert store.try_reserve_report_export(-1) == (True, 2)
    assert store.try_reserve_report_export(-5) == (True, 3)
    assert store.report_exports_this_month() == 3


def test_try_reserve_zero_limit_blocks_immediately(tmp_path) -> None:
    store = LicenseUsageStore(tmp_path / "usage.json", clock=_july_clock)

    assert store.try_reserve_report_export(0) == (False, 0)
    assert store.report_exports_this_month() == 0


def test_try_reserve_fails_open_on_write_oserror(tmp_path) -> None:
    store = LicenseUsageStore(tmp_path / "usage.json", clock=_july_clock)

    with mock.patch.object(Path, "replace", side_effect=OSError("disco lleno")):
        assert store.try_reserve_report_export(5) == (True, 1)

    # Sin persistencia, la lectura fail-open vuelve a lo escrito en disco (nada).
    assert store.report_exports_this_month() == 0


def test_enforced_free_limit_blocks_second_export_but_not_mission_report(tmp_path) -> None:
    with mock.patch.dict(os.environ, {LICENSE_ENFORCEMENT_ENV: "1"}):
        gate = _enforced_free_gate(tmp_path)
        usage = LicenseUsageStore(tmp_path / "usage.json", clock=_july_clock)
        generator = _generator(tmp_path, gate, usage)

        first = generator.generate("client-summary")
        assert first.exists()
        assert usage.report_exports_this_month() == 1

        with pytest.raises(ValueError, match="max_report_exports"):
            generator.generate("client-summary")

        # El report basico de mision no se gatea ni consume contador.
        job = AgentJob(
            job_id="job-usage-1",
            kind="task",
            objective="verificar report basico",
            input_query="verificar report basico",
        )
        mission_report = generator.generate_mission_report(job)
        assert mission_report.exists()
        assert usage.report_exports_this_month() == 1


def test_advisory_mode_allows_exports_and_counter_advances(tmp_path) -> None:
    with mock.patch.dict(os.environ, {LICENSE_ENFORCEMENT_ENV: "0"}):
        gate = _enforced_free_gate(tmp_path)
        usage = LicenseUsageStore(tmp_path / "usage.json", clock=_july_clock)
        generator = _generator(tmp_path, gate, usage)

        assert generator.generate("client-summary").exists()
        assert generator.generate("changelog").exists()
        assert usage.report_exports_this_month() == 2


def test_separate_instances_share_state_via_file(tmp_path) -> None:
    usage_path = tmp_path / "usage.json"
    store_a = LicenseUsageStore(usage_path, clock=_july_clock)
    store_b = LicenseUsageStore(usage_path, clock=_july_clock)

    assert store_a.record_report_export() == 1
    assert store_b.report_exports_this_month() == 1
    assert store_b.record_report_export() == 2
    assert store_a.report_exports_this_month() == 2


def test_concurrent_reserve_across_instances_respects_limit(tmp_path) -> None:
    # Probe TOCTOU inter-instancia: dos stores sobre el MISMO usage.json (el
    # runtime puede construir un ReportGenerator por superficie). Con lock por
    # instancia, ambos leian 0 y reservaban -> 2 exports con limite 1. El lock
    # a nivel de modulo (_PROCESS_LOCK) hace la reserva atomica en el proceso.
    usage_path = tmp_path / "usage.json"
    store_a = LicenseUsageStore(usage_path, clock=_july_clock)
    store_b = LicenseUsageStore(usage_path, clock=_july_clock)

    total_threads = 10
    barrier = threading.Barrier(total_threads)
    outcome_lock = threading.Lock()
    granted: list[int] = []

    def _worker(store: LicenseUsageStore) -> None:
        barrier.wait()
        allowed, count = store.try_reserve_report_export(1)
        if allowed:
            with outcome_lock:
                granted.append(count)

    threads = [
        threading.Thread(target=_worker, args=(store_a if index % 2 == 0 else store_b,))
        for index in range(total_threads)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert granted == [1], f"reservas concedidas: {granted} (esperado exactamente una)"
    assert store_a.report_exports_this_month() == 1
    assert store_b.report_exports_this_month() == 1


def test_default_store_lives_next_to_license_file(tmp_path) -> None:
    with mock.patch.dict(os.environ, {LICENSE_FILE_ENV: str(tmp_path / "license.json")}):
        store = default_license_usage_store()
        assert store.usage_path == tmp_path / "usage.json"


def test_limit_value_resolution_matches_check_limit_contract(tmp_path) -> None:
    # advisory -> None (nunca bloquea); enforced free -> 1; nombre ausente -> None;
    # enterprise (max_report_exports=-1) -> None (sin limite).
    with mock.patch.dict(os.environ, {LICENSE_ENFORCEMENT_ENV: "0"}):
        assert _enforced_free_gate(tmp_path).limit_value("max_report_exports") is None
    with mock.patch.dict(os.environ, {LICENSE_ENFORCEMENT_ENV: "1"}):
        assert _enforced_free_gate(tmp_path).limit_value("max_report_exports") == 1
        assert _enforced_free_gate(tmp_path).limit_value("limite_inexistente") is None
        assert _enforced_enterprise_gate(tmp_path / "enterprise").limit_value("max_report_exports") is None


def test_concurrent_generate_respects_export_limit(tmp_path) -> None:
    # Probe TOCTOU C2b: N threads sobre el MISMO generator con limite 1 deben
    # producir exactamente 1 export. Antes del fix (check_limit leia el contador
    # y record llegaba al final, sin seccion critica comun) los N threads
    # pasaban el check con contador 0 y se creaban N exports.
    with mock.patch.dict(os.environ, {LICENSE_ENFORCEMENT_ENV: "1"}):
        gate = _enforced_free_gate(tmp_path)
        usage = LicenseUsageStore(tmp_path / "usage.json", clock=_july_clock)
        generator = _generator(tmp_path, gate, usage)

        total_threads = 10
        barrier = threading.Barrier(total_threads)
        outcome_lock = threading.Lock()
        successes: list[Path] = []
        failures: list[str] = []

        def _worker() -> None:
            barrier.wait()
            try:
                target = generator.generate("client-summary")
            except ValueError as exc:
                with outcome_lock:
                    failures.append(str(exc))
            else:
                with outcome_lock:
                    successes.append(target)

        threads = [threading.Thread(target=_worker) for _ in range(total_threads)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert len(successes) == 1, f"exports creados: {len(successes)} (esperado exactamente 1)"
        assert len(failures) == total_threads - 1
        assert all("max_report_exports" in message for message in failures)
        assert usage.report_exports_this_month() == 1
        assert successes[0].exists()
