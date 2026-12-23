"""GAP-NEXO-003 + NEXO-AUDIT-008: Console web operacional + exencion de auth solo-loopback.

Verifica que el GET bootstrap de /console se sirve sin auth desde loopback sin
embeber el bearer en HTML, y que la exencion es SOLO para /console (los endpoints
de datos siguen 401 sin token).
"""

from __future__ import annotations

import shutil
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4

from nexo.agent_runtime import AgentRuntime
from nexo.console_web import render_console_html
from nexo.event_bus import EventBus
from nexo.operational_memory import OperationalMemory
from tests.http_test_utils import start_loopback_server


class ConsoleHtmlUnitTests(unittest.TestCase):
    def test_contains_title_and_does_not_embed_token(self) -> None:
        html = render_console_html("abc123")
        self.assertIn("Nexo Console", html)
        self.assertNotIn("abc123", html)
        self.assertNotIn("__NEXO_TOKEN__", html)

    def test_token_parameter_is_ignored_no_injection(self) -> None:
        # El token no debe aparecer en el HTML, ni siquiera escapado.
        html = render_console_html('"; alert(1); //')
        self.assertNotIn('"; alert(1); //', html)
        self.assertNotIn("EMBEDDED_TOKEN", html)

    def test_browser_auth_uses_page_memory_only(self) -> None:
        html = render_console_html("t")

        self.assertIn('let bearerToken = "";', html)
        self.assertIn('"Authorization": "Bearer " + token', html)
        self.assertNotIn("sessionStorage", html)
        self.assertNotIn("localStorage", html)
        self.assertNotIn("nexo_token", html)
        self.assertNotIn("let TOKEN", html)
        self.assertNotIn("TOKEN =", html)
        self.assertNotIn("getItem", html)
        self.assertNotIn("setItem", html)
        self.assertNotIn("input.value = token", html)

    def test_calls_real_endpoints_not_mock(self) -> None:
        html = render_console_html("t")
        for endpoint in (
            "/context/capabilities",
            "/missions",
            "/dashboard/data",
            "run_tree",
            "/license/status",
            "/license/import",
            "/license/clear",
            "/worktrees",
            "/skills",
            "Skills",
            'POST", "/worktrees',
            "createWorktree",
            "worktreeBase",
            "/approvals",
            "/diff",
            "/checkpoints",
            "worktree_name",
        ):
            self.assertIn(endpoint, html)

    def test_run_tree_explains_missing_advanced_reports(self) -> None:
        """NEXO-2a4.39: en Free el run-tree vacio se explica con advanced_reports.reason."""
        html = render_console_html("t")
        self.assertIn("d.advanced_reports", html)
        self.assertIn("available === false", html)
        self.assertIn("Reportes avanzados no incluidos en tu plan", html)
        # El motivo viene del servidor: se pinta como texto, nunca como HTML.
        self.assertIn("advanced.reason", html)
        self.assertNotIn("innerHTML = advanced", html)


class ConsoleWebServerTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"console-web-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        data_dir = self.root / ".chatbot_data" / "test"
        self.runtime = AgentRuntime.for_project(
            project_root=self.root,
            data_dir=data_dir,
            event_bus=EventBus.for_data_dir(data_dir),
            operational_memory=OperationalMemory.for_data_dir(data_dir),
        )
        self.server, self.port = start_loopback_server(self.runtime)
        self.token = str(getattr(self.server, "nexo_auth_token", ""))

    def tearDown(self) -> None:
        try:
            self.server.shutdown()
        finally:
            self.server.server_close()
            shutil.rmtree(self.root, ignore_errors=True)

    def _get_no_auth(self, path: str) -> tuple[int, str, str]:
        url = f"http://127.0.0.1:{self.port}{path}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url), timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8"), resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read().decode("utf-8"), exc.headers.get("Content-Type", "")
            finally:
                exc.close()

    def test_console_served_without_token_from_loopback(self) -> None:
        code, body, content_type = self._get_no_auth("/console")
        self.assertEqual(code, 200)
        self.assertIn("text/html", content_type)
        self.assertIn("Nexo Console", body)
        self.assertNotIn(self.token, body)
        self.assertNotIn("sessionStorage", body)
        self.assertNotIn("localStorage", body)

    def test_console_bootstrap_never_embeds_token(self) -> None:
        first_code, first_body, _ = self._get_no_auth("/console")
        self.assertEqual(first_code, 200)
        self.assertNotIn(self.token, first_body)
        self.assertNotIn("sessionStorage", first_body)
        self.assertNotIn("localStorage", first_body)
        second_code, second_body, _ = self._get_no_auth("/console")
        self.assertEqual(second_code, 200)
        self.assertIn("Nexo Console", second_body)
        self.assertNotIn(self.token, second_body)
        self.assertNotIn("sessionStorage", second_body)
        self.assertNotIn("localStorage", second_body)

    def test_exemption_is_only_for_console(self) -> None:
        # Regresion de seguridad: un endpoint de datos sin token sigue 401.
        code, _, _ = self._get_no_auth("/status")
        self.assertEqual(code, 401)

    def test_data_endpoint_with_token_still_works(self) -> None:
        url = f"http://127.0.0.1:{self.port}/status"
        req = urllib.request.Request(url, headers={"X-Nexo-Token": self.token})
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
