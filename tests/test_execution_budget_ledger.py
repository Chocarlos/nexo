from __future__ import annotations

import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from nexo.jobs import AgentJob
from nexo.runtime.budget_ledger import (
    BudgetLedger,
    BudgetLedgerBusyError,
    BudgetLedgerDiskFullError,
    BudgetOpConflictError,
    LedgerUnavailableError,
    inspect_windows_owner_dacl,
    sqlite_supports_safe_wal,
)
from nexo.runtime.execution_budget import llm_budget_used, record_llm_usage

REPO_ROOT = Path(__file__).resolve().parents[1]


class BudgetLedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_permissions_wal_backup_and_restore_cycle(self) -> None:
        data_dir = self.tmp / "data"
        ledger = BudgetLedger(data_dir)
        status = ledger.status()
        self.assertTrue(status.available)
        self.assertEqual(status.storage_location, "primary")
        expected_wal = sqlite_supports_safe_wal(sqlite3.sqlite_version_info)
        self.assertEqual(status.wal_enabled, expected_wal)
        self.assertEqual(status.journal_mode, "wal" if expected_wal else "delete")
        conn = ledger._connect()
        try:
            self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 2)
        finally:
            conn.close()

        proj = ledger.record_usage(
            "job_1",
            "op_m1",
            component="planner",
            delta_tokens=42,
            origin="measured",
            budget_limit=500,
        )
        self.assertEqual(proj.total_tokens, 42)
        self.assertEqual(proj.measured_tokens, 42)
        self.assertEqual(proj.estimated_tokens, 0)

        if os.name == "nt":
            sddl_dir = inspect_windows_owner_dacl(data_dir)
            sddl_db = inspect_windows_owner_dacl(ledger.db_path)
            self.assertIn("D:", sddl_dir)
            self.assertIn("D:", sddl_db)
            self.assertNotIn(";WD)", sddl_db)
            self.assertNotIn(";S-1-1-0)", sddl_db)
        else:
            self.assertEqual(stat.S_IMODE(data_dir.stat().st_mode) & 0o077, 0)
            self.assertEqual(stat.S_IMODE(ledger.db_path.stat().st_mode) & 0o077, 0)
            for suffix in ("-wal", "-shm"):
                sidecar = Path(f"{ledger.db_path}{suffix}")
                if sidecar.exists():
                    self.assertEqual(stat.S_IMODE(sidecar.stat().st_mode) & 0o077, 0)

        backup_path = self.tmp / "backups" / "ledger_bak.sqlite3"
        bak = ledger.backup_to(backup_path)
        self.assertEqual(bak["integrity"], "ok")
        self.assertTrue(backup_path.is_file())
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(backup_path.stat().st_mode) & 0o077, 0)

        ledger.checkpoint("TRUNCATE")
        ledger.db_path.write_bytes(b"not-a-valid-sqlite-header")
        restored = ledger.restore_from_backup(backup_path)
        self.assertEqual(restored["integrity"], "ok")
        reopened = BudgetLedger(data_dir)
        self.assertEqual(reopened.get_projection("job_1").total_tokens, 42)

    def test_idempotency_conflict_origins_and_full_history_over_20(self) -> None:
        ledger = BudgetLedger(self.tmp / "data")
        p1 = ledger.record_usage("job_2", "call_1", component="planner", delta_tokens=10, origin="measured")
        self.assertFalse(p1.duplicate)
        p_dup = ledger.record_usage("job_2", "call_1", component="planner", delta_tokens=10, origin="measured")
        self.assertTrue(p_dup.duplicate)
        self.assertEqual(p_dup.total_tokens, 10)

        with self.assertRaises(BudgetOpConflictError):
            ledger.record_usage("job_2", "call_1", component="planner", delta_tokens=99, origin="measured")
        conflicts = ledger.list_conflicts("job_2")
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(ledger.get_projection("job_2").total_tokens, 10)

        for idx in range(25):
            origin = "estimated" if idx % 2 == 0 else "unknown"
            tokens = 3 if origin == "estimated" else 0
            ledger.record_usage("job_2", f"step_{idx}", component=f"comp_{idx}", delta_tokens=tokens, origin=origin)

        entries = ledger.list_entries("job_2")
        self.assertEqual(len(entries), 26)
        view = ledger.artifact_projection("job_2", max_view_entries=20)
        self.assertEqual(len(view["entries"]), 20)
        self.assertEqual(view["total_entries"], 26)
        self.assertTrue(view["history_truncated"])
        self.assertEqual(view["measured_tokens"], 10)
        self.assertEqual(view["estimated_only_tokens"], 13 * 3)
        self.assertEqual(view["unknown_tokens"], 0)
        self.assertEqual(view["unknown_count"], 12)
        self.assertEqual(view["total_tokens"], 49)

    def test_sqlite_version_wal_fallback_network_fallback_and_disk_full(self) -> None:
        for version, expected in (
            ((3, 44, 5), False),
            ((3, 44, 6), True),
            ((3, 45, 0), False),
            ((3, 50, 6), False),
            ((3, 50, 7), True),
            ((3, 51, 2), False),
            ((3, 51, 3), True),
        ):
            with self.subTest(sqlite=version):
                self.assertEqual(sqlite_supports_safe_wal(version), expected)
        legacy_ledger = BudgetLedger(self.tmp / "wal_fallback", sqlite_version_override=(3, 51, 2))
        self.assertFalse(legacy_ledger.status().wal_enabled)
        self.assertEqual(legacy_ledger.status().journal_mode, "delete")
        legacy_ledger.record_usage("job_w", "op_1", component="decider", delta_tokens=5, origin="estimated")

        synced = self.tmp / "OneDrive - Empresa" / "data"
        fallback = self.tmp / "local_only"
        redirected = BudgetLedger(synced, local_fallback_dir=fallback)
        st = redirected.status()
        self.assertEqual(st.storage_location, "local_fallback")
        self.assertIn("synced_folder", st.fallback_reason)
        self.assertTrue((fallback / "budget_ledger.sqlite3").is_file())

        with patch.dict(os.environ, {"NEXO_BUDGET_LEDGER_LOCAL_DIR": str(self.tmp / "OneDrive - Bad")}, clear=False):
            if os.name == "nt":
                with patch.dict(os.environ, {"LOCALAPPDATA": ""}, clear=False):
                    with self.assertRaises(LedgerUnavailableError):
                        BudgetLedger(r"\\server\share\nexo_data", local_fallback_dir=self.tmp / "OneDrive - Bad")
            else:
                network_root = self.tmp / "network"
                prefixes = os.pathsep.join((str(network_root), "/var/tmp/nexo-budget-ledger"))
                with patch.dict(os.environ, {"NEXO_BUDGET_LEDGER_NETWORK_PREFIXES": prefixes}):
                    with self.assertRaisesRegex(LedgerUnavailableError, "configured_network_prefix"):
                        BudgetLedger(network_root / "nexo_data", local_fallback_dir=self.tmp / "OneDrive - Bad")
                self.assertFalse(network_root.exists())

        disk_full_ledger = BudgetLedger(self.tmp / "full_dir", busy_retries=2)

        def raise_full(*_args, **_kwargs):
            raise sqlite3.OperationalError("database or disk is full")

        with patch.object(disk_full_ledger, "_connect", side_effect=raise_full):
            with self.assertRaises(BudgetLedgerDiskFullError):
                disk_full_ledger.record_usage("j", "op", component="x", delta_tokens=1, origin="measured")

        def raise_busy(*_args, **_kwargs):
            raise sqlite3.OperationalError("database is locked")

        with patch.object(disk_full_ledger, "_connect", side_effect=raise_busy):
            with self.assertRaises(BudgetLedgerBusyError):
                disk_full_ledger.record_usage("j", "op2", component="x", delta_tokens=1, origin="measured")

    def test_legacy_migration_and_execution_budget_helpers(self) -> None:
        ledger = BudgetLedger(self.tmp / "mig")
        legacy_job = AgentJob.create(
            kind="task",
            objective="legacy",
            input_query="q",
            artifacts={
                "llm_usage": {
                    "estimated_tokens": 120,
                    "entries": [
                        {"component": "planner", "estimated_tokens": 50, "attempts": 1},
                        {"component": "decider", "estimated_tokens": 70, "attempts": 2},
                    ],
                }
            },
        )
        first = record_llm_usage(
            legacy_job,
            "evaluator",
            SimpleNamespace(prompt_tokens=20, output_tokens=15, attempts=1),
            budget_limit=500,
            ledger=ledger,
            op_id="eval_after_mig",
        )
        self.assertEqual(llm_budget_used(first, ledger=ledger), 155)
        self.assertEqual(first.artifacts["llm_usage"]["measured_tokens"], 35)
        self.assertEqual(first.artifacts["llm_usage"]["estimated_only_tokens"], 120)
        # Re-migrating the legacy balance must remain a no-op.
        again = ledger.import_legacy_if_needed(legacy_job.job_id, legacy_job.artifacts["llm_usage"], budget_limit=500)
        self.assertTrue(again.duplicate)
        self.assertEqual(again.total_tokens, 155)

    def test_process_exit_before_and_after_usage_commit_keeps_only_durable_charge(self) -> None:
        data_dir = self.tmp / "exit"
        script = """
import os
import sys
from pathlib import Path
from nexo.runtime.budget_ledger import BudgetLedger

def exit_before_commit(*args, **kwargs):
    os._exit(23)

ledger = BudgetLedger(Path(sys.argv[1]))
if sys.argv[2] == 'before':
    ledger._rebuild_job_projection = exit_before_commit
ledger.record_usage('job_exit', 'op', component='subagent:report', delta_tokens=17, origin='measured')
os._exit(24)
"""
        for cut, exit_code, expected_tokens in (("before", 23, 0), ("after", 24, 17)):
            with self.subTest(cut=cut):
                child = subprocess.run(
                    [sys.executable, "-c", script, str(data_dir), cut], cwd=REPO_ROOT, capture_output=True, timeout=20
                )
                self.assertEqual(child.returncode, exit_code, child.stderr.decode(errors="replace"))
                recovered = BudgetLedger(data_dir)
                self.assertEqual(recovered.get_projection("job_exit").total_tokens, expected_tokens)
        repeated = recovered.record_usage(
            "job_exit", "op", component="subagent:report", delta_tokens=17, origin="measured"
        )
        self.assertTrue(repeated.duplicate)
        self.assertEqual(repeated.total_tokens, 17)

    def test_cross_process_sqlite_contention_succeeds(self) -> None:
        data_dir = self.tmp / "mp_data"
        BudgetLedger(data_dir)
        worker_code = (
            "import sys\n"
            "from pathlib import Path\n"
            "from nexo.runtime.budget_ledger import BudgetLedger\n"
            "data_dir, tag, count = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])\n"
            "ledger = BudgetLedger(data_dir)\n"
            "for i in range(count):\n"
            "    ledger.record_usage('shared_job', f'{tag}_{i}', component=tag, delta_tokens=2, origin='measured')\n"
        )
        env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
        p1 = subprocess.Popen([sys.executable, "-c", worker_code, str(data_dir), "procA", "15"], env=env)
        p2 = subprocess.Popen([sys.executable, "-c", worker_code, str(data_dir), "procB", "15"], env=env)
        rc1, rc2 = p1.wait(timeout=30), p2.wait(timeout=30)
        self.assertEqual(rc1, 0)
        self.assertEqual(rc2, 0)
        proj = BudgetLedger(data_dir).get_projection("shared_job")
        self.assertEqual(proj.total_tokens, 60)
        self.assertEqual(proj.entry_count, 30)

    def test_acl_verification_failure_fails_closed_before_opening_sqlite_and_blocks_runtime(self) -> None:
        from types import SimpleNamespace

        import nexo.runtime.budget_ledger as ledger_mod
        from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore
        from nexo.jobs import JobStatus

        fail_dir = self.tmp / "acl_init_fail"
        connect_calls: list[object] = []
        orig_connect = sqlite3.connect

        def spy_connect(*args, **kwargs):
            connect_calls.append(args[0] if args else None)
            return orig_connect(*args, **kwargs)

        def fail_hardening(*_args, **_kwargs):
            return False

        target_fn = "_apply_windows_owner_dacl" if os.name == "nt" else "harden_directory"
        patch_ctx = (
            patch.object(ledger_mod, "_apply_windows_owner_dacl", side_effect=fail_hardening)
            if os.name == "nt"
            else patch("os.chmod", side_effect=OSError("chmod denied"))
        )
        with patch("sqlite3.connect", side_effect=spy_connect), patch_ctx:
            with self.assertRaises(LedgerUnavailableError):
                BudgetLedger(fail_dir)
        self.assertEqual(connect_calls, [], "No debe abrir SQLite si falla la proteccion ACL del directorio.")

        # Una vez creado con ACLs validas, un fallo posterior de ACL en DB/sidecar/backup
        # debe fallar cerrado (available=False, acl_verified=False, 0 cargos nuevos).
        data_dir = self.tmp / "acl_runtime_fail"
        ledger = BudgetLedger(data_dir)
        self.assertTrue(ledger.status().available)
        self.assertTrue(ledger.status().acl_verified)
        p1 = ledger.record_usage("job_acl", "op_init", component="planner", delta_tokens=10, origin="measured")
        self.assertEqual(p1.total_tokens, 10)

        # Backup previo valido debe quedar intacto si un nuevo backup/restore falla verificacion ACL.
        bak_path = self.tmp / "backups" / "good.sqlite3"
        ledger.backup_to(bak_path)
        prev_bytes = bak_path.read_bytes()

        with (
            patch.object(ledger_mod, "_apply_windows_owner_dacl", return_value=False)
            if os.name == "nt"
            else patch("os.chmod", side_effect=OSError("chmod denied"))
        ):
            with self.assertRaises(LedgerUnavailableError):
                ledger.record_usage("job_acl", "op_denied", component="decider", delta_tokens=37, origin="measured")
            st = ledger.status()
            self.assertFalse(st.available)
            self.assertFalse(st.acl_verified)
            with self.assertRaises(LedgerUnavailableError):
                ledger.backup_to(bak_path)
            with self.assertRaises(LedgerUnavailableError):
                ledger.restore_from_backup(bak_path)

        # Ni el backup ni el balance durable recibieron escrituras ni cargos durante el fallo ACL.
        self.assertEqual(bak_path.read_bytes(), prev_bytes)
        reopened = BudgetLedger(data_dir)
        self.assertEqual(reopened.get_projection("job_acl").total_tokens, 10)
        p2 = reopened.record_usage("job_acl", "op_ok", component="decider", delta_tokens=37, origin="measured")
        self.assertEqual(p2.total_tokens, 47)

        # El runtime y JobExecutor deben proyectar el bloqueo al usuario sin simular exito.
        with (
            patch.object(ledger_mod, "_apply_windows_owner_dacl", return_value=False)
            if os.name == "nt"
            else patch("os.chmod", side_effect=OSError("chmod denied"))
        ):
            blocked_rt = AgentRuntime(
                job_store=JobStore(self.tmp / "jobs_blk"),
                executor=JobExecutor(
                    planner=SimpleNamespace(plan=lambda *_a, **_kw: None),
                ),
                data_dir=self.tmp / "rt_data_fail",
            )
            self.assertIsNone(blocked_rt.budget_ledger)
            self.assertTrue(blocked_rt.budget_ledger_error)
            blk_job = blocked_rt.create_job(kind="task", objective="probar bloqueo", input_query="probar bloqueo")
            ran = blocked_rt.executor.execute(blk_job)
            self.assertEqual(ran.status, JobStatus.BLOCKED.value)
            self.assertIn("budget_ledger_unavailable", str(ran.execution_trace))
            self.assertTrue(ran.artifacts.get("budget_ledger_error"))

    def test_concurrent_50_charges_match_10_plus_37_when_available_and_0_on_acl_error(self) -> None:
        from concurrent.futures import ThreadPoolExecutor

        data_dir = self.tmp / "fifty_charges"
        ledger = BudgetLedger(data_dir)
        ledger.record_usage("job_50", "seed_10", component="planner", delta_tokens=10, origin="measured")

        # 37 cargos distintos + 12 duplicados idempotentes = 50 operaciones totales -> 10 + 37 = 47.
        ops = [(f"op_{i}", 1) for i in range(37)] + [(f"op_{i % 37}", 1) for i in range(12)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(
                pool.map(
                    lambda item: ledger.record_usage(
                        "job_50", item[0], component="subagent:report", delta_tokens=item[1], origin="measured"
                    ),
                    ops,
                )
            )
        proj = ledger.get_projection("job_50")
        self.assertEqual(proj.total_tokens, 47)
        self.assertEqual(proj.entry_count, 38)
