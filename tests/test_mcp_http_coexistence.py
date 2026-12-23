"""P1-C: coexistencia HTTP + MCP sobre un mismo .chatbot_data (Opcion B).

Dos engines independientes (HTTP via app_factory, MCP via build_project_adapter)
operan sobre el mismo directorio de datos. Estos tests prueban que las primitivas
cross-process ya existentes (JobStore + escrituras atomicas + WorkspaceLockManager)
evitan corrupcion y clobbering, segun el contrato en docs/mcp-http-contract.md.
"""

from __future__ import annotations

import json
import shutil
import threading
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.agent_runtime import JobStore
from nexo.jobs import AgentJob
from nexo.workspace_locks import WorkspaceLockManager


class McpHttpCoexistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"coexist-{uuid4().hex}"
        self.data_dir = self.root / ".chatbot_data" / "test"
        self.jobs_dir = self.data_dir / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_two_engines_share_job_store_without_corruption(self) -> None:
        # Dos engines -> dos JobStore independientes sobre el mismo jobs/.
        http_store = JobStore(self.jobs_dir)
        mcp_store = JobStore(self.jobs_dir)

        j1 = http_store.create(AgentJob.create(kind="task", objective="http job", input_query="a"))
        j2 = mcp_store.create(AgentJob.create(kind="task", objective="mcp job", input_query="b"))

        # Cada store ve AMBOS jobs (estado persistente compartido, writes atomicos).
        self.assertEqual({j.job_id for j in http_store.list()}, {j1.job_id, j2.job_id})
        self.assertEqual({j.job_id for j in mcp_store.list()}, {j1.job_id, j2.job_id})
        # Recarga limpia desde un tercer store (sin corrupcion).
        self.assertEqual(JobStore(self.jobs_dir).get(j1.job_id).objective, "http job")
        self.assertEqual(JobStore(self.jobs_dir).get(j2.job_id).objective, "mcp job")

    def test_concurrent_saves_never_corrupt_job_file(self) -> None:
        http_store = JobStore(self.jobs_dir)
        mcp_store = JobStore(self.jobs_dir)
        base = http_store.create(AgentJob.create(kind="task", objective="shared", input_query="x"))
        errors: list[str] = []

        def writer(store: JobStore, tag: str) -> None:
            try:
                for i in range(60):
                    store.save(base.with_runtime_payload(final_result=f"{tag}-{i}"))
            except Exception as exc:  # pragma: no cover - solo si hay corrupcion
                errors.append(repr(exc))

        t_http = threading.Thread(target=writer, args=(http_store, "http"))
        t_mcp = threading.Thread(target=writer, args=(mcp_store, "mcp"))
        t_http.start()
        t_mcp.start()
        t_http.join()
        t_mcp.join()

        self.assertEqual(errors, [])
        # El archivo final es JSON valido y recarga limpio (os.replace -> sin torn write).
        target = self.jobs_dir / f"{base.job_id}.json"
        json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(JobStore(self.jobs_dir).get(base.job_id).job_id, base.job_id)

    def test_workspace_lock_blocks_cross_engine_clobber(self) -> None:
        http_locks = WorkspaceLockManager.for_data_dir(self.data_dir)
        mcp_locks = WorkspaceLockManager.for_data_dir(self.data_dir)

        acquired = http_locks.acquire(job_id="job-http", targets=("app.py",), mode="write")
        self.assertEqual(acquired.state, "locked_write")

        # El segundo engine NO puede pisar el mismo target: conflicto fail-closed.
        conflict = mcp_locks.acquire(job_id="job-mcp", targets=("app.py",), mode="write")
        self.assertEqual(conflict.state, "conflict_pending")
        self.assertTrue(conflict.conflicts)

    def test_write_access_fence_authorizes_owner_and_rejects_foreign_engine(self) -> None:
        http_locks = WorkspaceLockManager.for_data_dir(self.data_dir)
        mcp_locks = WorkspaceLockManager.for_data_dir(self.data_dir)

        fence = http_locks.acquire(job_id="job-http", targets=("app.py",), mode="write").to_dict()

        # El dueno con su fence valido puede escribir.
        self.assertTrue(http_locks.validate_write_access("job-http", targets=("app.py",), lock_result=fence))
        # Un engine ajeno (otro job) es rechazado aun presentando el fence del dueno.
        self.assertFalse(mcp_locks.validate_write_access("job-mcp", targets=("app.py",), lock_result=fence))
        # Y sin fence, nadie pasa la verja (fail-closed).
        self.assertFalse(mcp_locks.validate_write_access("job-mcp", targets=("app.py",), lock_result=None))


if __name__ == "__main__":
    unittest.main()
