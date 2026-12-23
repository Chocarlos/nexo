"""P1-A: ciclo de vida HTTP de extremo a extremo contra un daemon REAL.

Complementa test_http_server.py (que prueba endpoints aislados, a menudo con estado
pre-sembrado) con un flujo CONTIGUO accionado por un cliente HTTP real:
crear mision -> pausar por aprobacion -> /status -> /approvals -> aprobar -> cerrar ->
descargar reporte. Todo el TRANSPORTE es HTTP real; solo se siembran los dos cambios
de estado que dependen de un modelo vivo (la pausa sensible y el cierre con reporte),
porque no hay proveedor en CI. Mas los casos borde: auth invalida, reporte inexistente,
JSON malformado y apagado limpio sin proceso zombie.
"""

from __future__ import annotations

import json
import shutil
import socket
import unittest
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from nexo.agent_runtime import AgentRuntime
from nexo.event_bus import EventBus
from nexo.jobs import JobStatus
from nexo.operational_memory import OperationalMemory
from nexo.reporting import ReportGenerator
from tests.http_test_utils import start_loopback_server


class HttpFullLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"http-e2e-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        data_dir = self.root / ".chatbot_data" / "test"
        self.runtime = AgentRuntime.for_project(
            project_root=self.root,
            data_dir=data_dir,
            event_bus=EventBus.for_data_dir(data_dir),
            operational_memory=OperationalMemory.for_data_dir(data_dir),
        )
        self.token = "e2e-token"
        self.server, self.port = start_loopback_server(self.runtime, auth_token=self.token)

    def tearDown(self) -> None:
        try:
            self.server.shutdown()
        finally:
            self.server.server_close()
            shutil.rmtree(self.root, ignore_errors=True)

    # --- helpers --------------------------------------------------------
    def _headers(self, extra: dict[str, str] | None = None, token: str | None = None) -> dict[str, str]:
        headers = dict(extra or {})
        headers["X-Nexo-Token"] = self.token if token is None else token
        return headers

    def _get(self, path: str, token: str | None = None) -> tuple[int, object]:
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=self._headers(token=token))
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read().decode("utf-8", "replace")
            finally:
                exc.close()

    def _get_text(self, path: str, token: str | None = None) -> tuple[int, str]:
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=self._headers(token=token))
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read().decode("utf-8", "replace")
            finally:
                exc.close()

    def _post(self, path: str, payload: dict, token: str | None = None) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(payload).encode(),
            headers=self._headers({"Content-Type": "application/json"}, token=token),
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read())
            finally:
                exc.close()

    # --- tests ----------------------------------------------------------
    def test_full_mission_lifecycle_with_approval_over_http(self) -> None:
        # 1) Crear mision por HTTP real.
        code, created = self._post(
            "/missions",
            {"objective": "corrige bug y deja evidencia", "query": "corrige", "autonomous": True},
        )
        self.assertEqual(code, 201)
        assert isinstance(created, dict)
        job_id = str(created["job_id"])
        self.assertEqual(created["status"], JobStatus.QUEUED.value)

        # 2) Sembrar la pausa por aprobacion (sin modelo vivo): el modelo habria
        #    pausado en una accion sensible. Solo se siembra el ESTADO interno; el
        #    transporte de aprobacion de abajo es HTTP real.
        job = self.runtime.get_job(job_id)
        job = replace(job, requires_approval=True)
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.AWAITING_APPROVAL.value)
        self.runtime.job_store.save(job)

        # 3) /status refleja la aprobacion pendiente (HTTP real).
        s_code, status = self._get("/status")
        self.assertEqual(s_code, 200)
        assert isinstance(status, dict)
        self.assertGreaterEqual(int(status.get("pending_approvals_count", 0) or 0), 1)

        # 4) /approvals lista la mision (HTTP real).
        a_code, approvals = self._get("/approvals")
        self.assertEqual(a_code, 200)
        self.assertIn(job_id, json.dumps(approvals))

        # 5) Aprobar por endpoint (HTTP real) -> RUNNING.
        ap_code, approved = self._post(f"/approvals/{job_id}/approve", {})
        self.assertEqual(ap_code, 200)
        self.assertEqual(approved["status"], JobStatus.RUNNING.value)

        # 6) Sembrar cierre + reporte real (sin modelo); la DESCARGA es HTTP real.
        job = self.runtime.get_job(job_id)
        job = job.transition_to(JobStatus.VALIDATING.value).transition_to(JobStatus.COMPLETED.value)
        report = ReportGenerator(
            data_dir=self.runtime.job_store.jobs_dir.parent, workflow_store=None
        ).generate_mission_report(job)
        job = job.with_runtime_payload(
            artifacts={"mission_report_path": str(report), "mission_report_dir": str(report.parent)}
        )
        self.runtime.job_store.save(job)

        # 7) Detalle de mision por HTTP refleja COMPLETED.
        d_code, detail = self._get(f"/missions/{job_id}")
        self.assertEqual(d_code, 200)
        assert isinstance(detail, dict)
        self.assertEqual(detail["status"], JobStatus.COMPLETED.value)

        # 8) Descargar el reporte por HTTP real.
        r_code, report_md = self._get_text(f"/reports/{job_id}/report.md")
        self.assertEqual(r_code, 200)
        self.assertIn("Nexo Mission Report", report_md)

    def test_invalid_auth_is_rejected(self) -> None:
        code, _ = self._get_text("/status", token="wrong-token")
        self.assertEqual(code, 401)
        # Sin token tampoco pasa.
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/status")
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(raised.exception.code, 401)

    def test_missing_report_returns_client_error(self) -> None:
        code, _ = self._get_text("/reports/job-nonexistent/report.md")
        self.assertGreaterEqual(code, 400)
        self.assertNotEqual(code, 200)

    def test_malformed_create_body_returns_400_and_daemon_survives(self) -> None:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/missions",
            data=b"{not valid json",
            headers=self._headers({"Content-Type": "application/json"}),
        )
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(raised.exception.code, 400)
        # El daemon sigue sirviendo tras el error.
        ok, _ = self._get("/health")
        self.assertEqual(ok, 200)

    def test_clean_shutdown_releases_port_no_zombie(self) -> None:
        server, port = start_loopback_server(self.runtime, auth_token="tmp")
        req = urllib.request.Request(f"http://127.0.0.1:{port}/health", headers={"X-Nexo-Token": "tmp"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
        server.shutdown()
        server.server_close()
        # El puerto queda libre: no hay listener zombie sosteniendolo.
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", port))


if __name__ == "__main__":
    unittest.main()
