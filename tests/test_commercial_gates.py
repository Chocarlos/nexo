import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from nexo.core import ChatbotEngine
from nexo.licensing import LicenseSnapshot
from tests.http_test_utils import start_loopback_server


class TestCommercialGates(unittest.TestCase):
    def setUp(self) -> None:
        self.env_patcher = patch.dict(os.environ, {"NEXO_LICENSE_ENFORCEMENT": "1"})
        self.env_patcher.start()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        from nexo.agent_runtime import AgentRuntime

        self.runtime = AgentRuntime.for_project(project_root=self.root, data_dir=self.root / ".nexo")
        self.engine = ChatbotEngine.create_for_conversation(
            conversation_id="http-gates-test", data_root=self.root / "native-data-gates"
        )
        self.auth_token = "test-token"
        self.server, self.port = start_loopback_server(self.runtime, engine=self.engine, auth_token=self.auth_token)

    def tearDown(self) -> None:
        self.env_patcher.stop()
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        close = getattr(self.engine, "close", None)
        if callable(close):
            close()

    def _get(self, path: str) -> tuple[int, str | bytes]:
        url = f"http://127.0.0.1:{self.port}{path}"
        req = urllib.request.Request(url, method="GET")
        req.add_header("Authorization", f"Bearer {self.auth_token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return res.status, res.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def _post(self, path: str, payload: dict) -> tuple[int, str | bytes]:
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/json"})
        req.add_header("Authorization", f"Bearer {self.auth_token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return res.status, res.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    @patch("nexo.licensing.LicenseService.status")
    def test_advanced_reports_free_journey_rejected(self, mock_status) -> None:
        from nexo.licensing import Entitlements

        mock_status.return_value = LicenseSnapshot(
            edition="free",
            effective_edition="free",
            status="valid",
            source="mock",
            entitlements=Entitlements(edition="free"),
        )
        endpoints = [
            "/dashboard/observability",
            "/dashboard/run-tree",
        ]
        for ep in endpoints:
            status, body = self._get(ep)
            self.assertEqual(status, 403, f"Endpoint {ep} should return 403")
            data = json.loads(body.decode("utf-8"))
            self.assertEqual(data.get("error"), "advanced_reports feature required")

        # HTML endpoint
        status, body = self._get("/dashboard")
        self.assertEqual(status, 403)
        self.assertIn("Feature requerido: advanced_reports", body.decode("utf-8"))

    @patch("nexo.licensing.LicenseService.status")
    def test_advanced_reports_enterprise_accepted(self, mock_status) -> None:
        from nexo.licensing import Entitlements

        mock_status.return_value = LicenseSnapshot(
            edition="enterprise",
            effective_edition="enterprise",
            status="valid",
            source="file",
            entitlements=Entitlements(
                edition="enterprise", features={"cloud_profiles": True, "advanced_reports": True}
            ),
        )
        endpoints = [
            "/dashboard/observability",
            "/dashboard/run-tree",
            "/dashboard/data",
        ]
        for ep in endpoints:
            status, body = self._get(ep)
            self.assertEqual(status, 200, f"Endpoint {ep} should return 200 in enterprise")

        status, body = self._get("/dashboard")
        self.assertEqual(status, 200)

    @patch("nexo.licensing.LicenseService.status")
    def test_cloud_profiles_free_journey_rejected(self, mock_status) -> None:
        from nexo.licensing import Entitlements

        mock_status.return_value = LicenseSnapshot(
            edition="free",
            effective_edition="free",
            status="valid",
            source="mock",
            entitlements=Entitlements(edition="free"),
        )
        status, body = self._post("/models/switch", {"alias": "cloud_fallback"})
        self.assertEqual(status, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertFalse(data.get("switched"))
        self.assertEqual(data.get("alias"), "cloud_fallback")
        self.assertIn("no disponible", data.get("reason", "").lower())

    @patch("nexo.licensing.LicenseService.status")
    def test_cloud_profiles_enterprise_accepted_but_requires_approval(self, mock_status) -> None:
        from nexo.licensing import Entitlements

        mock_status.return_value = LicenseSnapshot(
            edition="enterprise",
            effective_edition="enterprise",
            status="valid",
            source="file",
            entitlements=Entitlements(
                edition="enterprise", features={"cloud_profiles": True, "advanced_reports": True}
            ),
        )
        status, body = self._post("/models/switch", {"alias": "cloud_fallback"})
        self.assertEqual(status, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertFalse(data.get("switched"))
        self.assertTrue(data.get("requires_approval"))
        self.assertIn("aprobacion explicita", data.get("reason", "").lower())

    @patch("nexo.licensing.LicenseService.status")
    def test_dashboard_data_free_console_keeps_basic_view_and_strips_advanced(self, mock_status) -> None:
        """NEXO-2a4.22: la Console Free sigue viva; solo los datos de reportes avanzados se retiran."""
        from nexo.licensing import Entitlements

        mock_status.return_value = LicenseSnapshot(
            edition="free",
            effective_edition="free",
            status="valid",
            source="mock",
            entitlements=Entitlements(edition="free"),
        )
        status, body = self._get("/dashboard/data")
        self.assertEqual(status, 200)
        data = json.loads(body.decode("utf-8"))
        for key in (
            "runtime_health",
            "kpi_cards",
            "active_mission",
            "pending_approvals",
            "recent_events",
            "recent_missions",
        ):
            self.assertIn(key, data, f"{key} es dato Free de la Console")
        for key in ("run_tree", "code_graph", "files_risk", "tests", "reports"):
            self.assertNotIn(key, data, f"{key} es dato de advanced_reports")
        self.assertFalse(data["advanced_reports"]["available"])
        # Los endpoints de reportes avanzados siguen cerrados para Free.
        self.assertEqual(self._get("/dashboard/run-tree")[0], 403)
        self.assertEqual(self._get("/dashboard/observability")[0], 403)

    @patch("nexo.licensing.LicenseService.status")
    def test_dashboard_data_with_license_includes_advanced_sections(self, mock_status) -> None:
        from nexo.licensing import Entitlements

        mock_status.return_value = LicenseSnapshot(
            edition="professional",
            effective_edition="professional",
            status="valid",
            source="file",
            entitlements=Entitlements(edition="professional", features={"advanced_reports": True}),
        )
        status, body = self._get("/dashboard/data")
        self.assertEqual(status, 200)
        data = json.loads(body.decode("utf-8"))
        for key in ("run_tree", "code_graph", "files_risk", "tests", "reports"):
            self.assertIn(key, data)
        self.assertTrue(data["advanced_reports"]["available"])


if __name__ == "__main__":
    unittest.main()
