from __future__ import annotations

import json
import os
import shutil
import sys
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from nexo.agent_runtime import AgentRuntime
from nexo.code_graph_contracts import EdgeKind, GraphEdge, GraphNode, ImpactReport, NodeKind, RiskLevel
from nexo.core import ChatbotEngine
from nexo.event_bus import EventBus
from nexo.git_workflow import managed_worktree_root
from nexo.http_server import MAX_BODY_BYTES, start_server
from nexo.jobs import JobStatus
from nexo.operational_memory import OperationalMemory
from nexo.reporting import ReportGenerator
from nexo.shell_runner import ShellExecutionResult
from tests.http_test_utils import start_loopback_server


def _apply_isolated_license_env(path: Path) -> dict[str, str | None]:
    keys = (
        "NEXO_LICENSE_FILE",
        "NEXO_LICENSE_PUBLIC_KEYS",
        "NEXO_LICENSE_PUBLIC_KEYS_FILE",
        "NEXO_LICENSE_PUBLIC_KEY",
        "NEXO_LICENSE_KEY_ID",
        "NEXO_LICENSE_ENFORCEMENT",
    )
    previous = {key: os.environ.get(key) for key in keys}
    os.environ["NEXO_LICENSE_FILE"] = str(path)
    for key in keys[1:]:
        os.environ.pop(key, None)
    return previous


def _restore_env(previous: dict[str, str | None]) -> None:
    for key, value in previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


class HttpServerTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"http-srv-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        data_dir = self.root / ".chatbot_data" / "test"
        event_bus = EventBus.for_data_dir(data_dir)
        operational_memory = OperationalMemory.for_data_dir(data_dir)
        self.runtime = AgentRuntime.for_project(
            project_root=self.root,
            data_dir=data_dir,
            event_bus=event_bus,
            operational_memory=operational_memory,
        )
        self.server, self.port = start_loopback_server(self.runtime)

    def tearDown(self) -> None:
        try:
            self.server.shutdown()
        finally:
            self.server.server_close()
            shutil.rmtree(self.root, ignore_errors=True)

    def _get(self, path: str) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        req = urllib.request.Request(url, headers=self._auth_headers())
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())

    def _get_text(self, path: str) -> tuple[int, str, str]:
        url = f"http://127.0.0.1:{self.port}{path}"
        req = urllib.request.Request(url, headers=self._auth_headers())
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8"), resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read().decode("utf-8"), exc.headers.get("Content-Type", "")
            finally:
                exc.close()

    def _get_text_no_auth(self, path: str) -> tuple[int, str, str]:
        url = f"http://127.0.0.1:{self.port}{path}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url), timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8"), resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read().decode("utf-8"), exc.headers.get("Content-Type", "")
            finally:
                exc.close()

    def _post(self, path: str, payload: dict) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        body = json.dumps(payload).encode()
        req = urllib.request.Request(url, data=body, headers=self._auth_headers({"Content-Type": "application/json"}))
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read())
            finally:
                exc.close()

    def _post_raw(self, path: str, body: bytes, content_type: str = "application/json") -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        req = urllib.request.Request(url, data=body, headers=self._auth_headers({"Content-Type": content_type}))
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read())
            finally:
                exc.close()

    def _restart_with_engine(self, engine: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.server, self.port = start_loopback_server(self.runtime, engine=engine)  # type: ignore[arg-type]

    def _auth_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = dict(extra or {})
        headers["X-Nexo-Token"] = str(getattr(self.server, "nexo_auth_token", ""))
        return headers

    def test_get_status_returns_snapshot(self) -> None:
        code, body = self._get("/status")
        self.assertEqual(code, 200)
        self.assertIn("queued_count", body)
        self.assertIn("running_count", body)

    def test_get_plugins_returns_static_catalog(self) -> None:
        plugin_dir = self.root / "chatbot_plugins"
        plugin_dir.mkdir()
        sentinel = self.root / "plugin_executed.txt"
        (plugin_dir / "hello.py").write_text(
            (
                "from pathlib import Path\n"
                "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
                "MANIFEST = {'name': 'hello', 'version': '1.0.0', 'description': 'Hello', "
                "'author': 'tests', 'commands': ['/hello']}\n"
                f"Path({str(sentinel)!r}).write_text('executed', encoding='utf-8')\n"
                "class HelloPlugin(CommandPlugin):\n"
                "    def handle(self, user_input, context):\n"
                "        return CommandResult(handled=False)\n"
            ),
            encoding="utf-8",
        )

        code, body = self._get("/plugins")

        self.assertEqual(code, 200)
        self.assertEqual(body["schema"], "nexo.plugin_catalog")
        self.assertEqual(body["entries"][0]["name"], "hello")
        self.assertEqual(body["entries"][0]["status"], "discovered_disabled")
        self.assertFalse(sentinel.exists())

    def test_get_skills_returns_declarative_catalog_without_execution(self) -> None:
        code, body = self._get("/skills")

        self.assertEqual(code, 200)
        self.assertEqual(body["schema"], "nexo.skill_catalog")
        self.assertEqual(len(body["entries"]), 9)
        self.assertTrue(all(entry["status"] == "available" for entry in body["entries"]))
        self.assertTrue(all(entry["trust_level"] == "declarative" for entry in body["entries"]))

    def test_get_worktrees_returns_read_only_snapshot(self) -> None:
        code, body = self._get("/worktrees")

        self.assertEqual(code, 200)
        self.assertEqual(body["schema"], "nexo.git_worktrees")
        self.assertTrue(body["local_only"])
        self.assertTrue(body["read_only"])
        self.assertIsInstance(body["worktrees"], list)
        self.assertIn("summary", body)

    def _worktree_grant(self, action_body: dict) -> str:
        code, body = self._post("/worktrees", action_body)
        self.assertEqual(code, 428)
        self.assertFalse(body["executed"])
        self.assertTrue(body["requires_approval"])
        grant = str(body.get("approval_grant_id", ""))
        self.assertTrue(grant.startswith("hgrant_"))
        return grant

    def test_post_worktree_create_issues_per_action_grant(self) -> None:
        code, body = self._post("/worktrees", {"action": "create", "branch": "feature/x"})

        self.assertEqual(code, 428)
        self.assertEqual(body["schema"], "nexo.git_worktree_mutation")
        self.assertFalse(body["executed"])
        self.assertTrue(body["requires_approval"])
        self.assertEqual(body["confirmation_policy"], "confirm_strict")
        self.assertEqual(body["approval_method"], "per_action_grant")
        # Ya NO se expone un token constante como forma de aprobar.
        self.assertNotIn("confirmation_token", body)
        self.assertTrue(str(body["approval_grant_id"]).startswith("hgrant_"))
        self.assertIn("grant_expires_at", body)
        self.assertEqual(body["worktree"]["name"], "feature-x")
        self.assertEqual(body["plan"]["argv"][:5], ["git", "worktree", "add", "-b", "feature/x"])

    def test_post_worktree_create_executes_after_redeeming_grant(self) -> None:
        class FakeRunner:
            def __init__(self) -> None:
                self.actions = []

            def execute(self, action, *, strict_approval_ref=""):
                self.actions.append(action)
                return ShellExecutionResult(action.command_text, "created", "", 0)

        fake = FakeRunner()
        action = {"action": "create", "branch": "feature/x", "name": "feature/x", "base_ref": "HEAD"}
        with patch("nexo.http_handlers.git_payloads._shell_runner_for", return_value=fake):
            grant = self._worktree_grant(action)
            self.assertEqual(fake.actions, [])  # el paso de emision NO ejecuta
            code, body = self._post("/worktrees", {**action, "approval_grant_id": grant})

        self.assertEqual(code, 200)
        self.assertTrue(body["executed"])
        self.assertTrue(body["ok"])
        self.assertEqual(body["worktree"]["name"], "feature-x")
        self.assertEqual(fake.actions[0].argv[:5], ["git", "worktree", "add", "-b", "feature/x"])
        self.assertEqual(fake.actions[0].confirmation_policy, "confirm_strict")

    def test_post_worktree_grant_is_single_use(self) -> None:
        class FakeRunner:
            def __init__(self) -> None:
                self.actions = []

            def execute(self, action, *, strict_approval_ref=""):
                self.actions.append(action)
                return ShellExecutionResult(action.command_text, "created", "", 0)

        fake = FakeRunner()
        action = {"action": "create", "branch": "feature/x", "name": "feature/x", "base_ref": "HEAD"}
        with patch("nexo.http_handlers.git_payloads._shell_runner_for", return_value=fake):
            grant = self._worktree_grant(action)
            code1, _ = self._post("/worktrees", {**action, "approval_grant_id": grant})
            code2, body2 = self._post("/worktrees", {**action, "approval_grant_id": grant})

        self.assertEqual(code1, 200)
        # El segundo intento con el MISMO grant no ejecuta: es single-use.
        self.assertEqual(code2, 428)
        self.assertFalse(body2["executed"])
        self.assertEqual(len(fake.actions), 1)

    def test_post_worktree_grant_bound_to_exact_action(self) -> None:
        class FakeRunner:
            def __init__(self) -> None:
                self.actions = []

            def execute(self, action, *, strict_approval_ref=""):
                self.actions.append(action)
                return ShellExecutionResult(action.command_text, "created", "", 0)

        fake = FakeRunner()
        with patch("nexo.http_handlers.git_payloads._shell_runner_for", return_value=fake):
            grant = self._worktree_grant({"action": "create", "branch": "feature/x"})
            # Redimir el grant de feature/x contra OTRA accion (feature/y) no ejecuta.
            code, body = self._post(
                "/worktrees", {"action": "create", "branch": "feature/y", "approval_grant_id": grant}
            )

        self.assertEqual(code, 428)
        self.assertFalse(body["executed"])
        self.assertEqual(fake.actions, [])

    def test_post_worktree_remove_rejects_unmanaged_absolute_target(self) -> None:
        outside = self.root.parent / "outside-worktree"

        code, body = self._post("/worktrees", {"action": "remove", "target": str(outside)})

        self.assertEqual(code, 400)
        self.assertIn("worktree fuera", body["error"])

    def test_post_worktree_without_auth_returns_401(self) -> None:
        # La ruta de mutacion es destructiva; debe exigir el token de sesion como
        # el resto de POST. Un request sin Authorization/X-Nexo-Token -> 401.
        url = f"http://127.0.0.1:{self.port}/worktrees"
        body = json.dumps({"action": "remove", "target": "feature-x"}).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        try:
            self.assertEqual(ctx.exception.code, 401)
        finally:
            ctx.exception.close()

    def test_post_worktree_remove_never_injects_force(self) -> None:
        # confirm_strict no debe abrir la puerta a --force: git rehusa borrar un
        # worktree sucio y el argv preparado nunca debe forzarlo.
        managed = managed_worktree_root(self.root) / "feature-x"
        managed.mkdir(parents=True, exist_ok=True)

        class FakeRunner:
            def __init__(self) -> None:
                self.actions: list = []

            def execute(self, action, *, strict_approval_ref=""):
                self.actions.append(action)
                return ShellExecutionResult(action.command_text, "removed", "", 0)

        fake = FakeRunner()
        action = {"action": "remove", "target": "feature-x"}
        with patch("nexo.http_handlers.git_payloads._shell_runner_for", return_value=fake):
            grant = self._worktree_grant(action)
            code, body = self._post("/worktrees", {**action, "approval_grant_id": grant})

        self.assertEqual(code, 200)
        self.assertEqual(fake.actions[0].argv[:3], ["git", "worktree", "remove"])
        self.assertNotIn("--force", fake.actions[0].argv)
        self.assertNotIn("-f", fake.actions[0].argv)

    def test_post_worktree_without_grant_does_not_execute(self) -> None:
        # El path de emision (sin approval_grant_id) NUNCA debe invocar el runner.
        class FakeRunner:
            def __init__(self) -> None:
                self.actions: list = []

            def execute(self, action, *, strict_approval_ref=""):
                self.actions.append(action)
                return ShellExecutionResult(action.command_text, "", "", 0)

        fake = FakeRunner()
        with patch("nexo.http_handlers.git_payloads._shell_runner_for", return_value=fake):
            code, body = self._post("/worktrees", {"action": "create", "branch": "feature/x"})

        self.assertEqual(code, 428)
        self.assertFalse(body["executed"])
        self.assertEqual(fake.actions, [])
        self.assertEqual(fake.actions, [])

    def test_get_license_status_defaults_to_free(self) -> None:
        # El modo por defecto depende de la llave publica empaquetada (con la oficial arranca `enforced`): sin llave,
        # `advisory`. La prueba fija el caso sin llave para no depender de lo que lleve esta compilacion.
        previous = _apply_isolated_license_env(self.root / "license.json")
        try:
            with patch("nexo.licensing._packaged_public_keys", return_value={}):
                code, body = self._get("/license/status")
        finally:
            _restore_env(previous)

        self.assertEqual(code, 200)
        self.assertEqual(body["status"], "free")
        self.assertEqual(body["effective_edition"], "free")
        self.assertTrue(body["local_first"])
        self.assertFalse(body["entitlements"]["features"]["commercial_use"])
        self.assertEqual(body["enforcement"]["mode"], "advisory")

    def test_get_license_status_reports_enforced_when_the_build_packages_a_public_key(self) -> None:
        previous = _apply_isolated_license_env(self.root / "license.json")
        try:
            with patch("nexo.licensing._packaged_public_keys", return_value={"prod-test": b"k" * 32}):
                code, body = self._get("/license/status")
        finally:
            _restore_env(previous)

        self.assertEqual(code, 200)
        self.assertEqual(body["status"], "free")
        self.assertEqual(body["enforcement"]["mode"], "enforced")

    def test_get_license_activation_returns_local_fingerprint(self) -> None:
        previous = _apply_isolated_license_env(self.root / "license.json")
        try:
            code, body = self._get("/license/activation")
        finally:
            _restore_env(previous)

        self.assertEqual(code, 200)
        self.assertEqual(body["schema"], "nexo.activation_request")
        self.assertEqual(body["binding_field"], "installation_id_sha256")
        self.assertEqual(len(body["installation_id_sha256"]), 64)
        self.assertTrue((self.root / "installation.json").exists())

    def test_post_license_import_requires_license_field(self) -> None:
        previous = _apply_isolated_license_env(self.root / "license.json")
        try:
            code, body = self._post("/license/import", {})
        finally:
            _restore_env(previous)

        self.assertEqual(code, 400)
        self.assertIn("license requerido", body["error"])

    def test_post_license_import_rejects_without_local_public_key(self) -> None:
        license_path = self.root / "license.json"
        previous = _apply_isolated_license_env(license_path)
        try:
            code, body = self._post(
                "/license/import",
                {
                    "license": {
                        "schema": "nexo.license",
                        "version": "1.0",
                        "algorithm": "ed25519",
                        "key_id": "missing",
                        "payload": {"edition": "professional", "status": "active"},
                        "signature": "AA",
                    }
                },
            )
        finally:
            _restore_env(previous)

        self.assertEqual(code, 400)
        self.assertIn("llave publica", body["error"])
        self.assertFalse(license_path.exists())

    def test_post_license_clear_requires_confirmation_token(self) -> None:
        previous = _apply_isolated_license_env(self.root / "license.json")
        try:
            code, body = self._post("/license/clear", {})
        finally:
            _restore_env(previous)

        self.assertEqual(code, 400)
        self.assertIn("CONFIRM-CLEAR-LICENSE", body["error"])

    def test_post_invalid_json_returns_clear_400(self) -> None:
        code, body = self._post_raw("/jobs", b"{not-json")

        self.assertEqual(code, 400)
        self.assertIn("JSON invalido", body["error"])

    def test_post_rejects_oversized_body(self) -> None:
        code, body = self._post_raw("/jobs", b"{" + b'"x":"' + (b"a" * (MAX_BODY_BYTES + 1)) + b'"}')

        self.assertEqual(code, 400)
        self.assertIn("Body demasiado grande", body["error"])

    def test_post_rejects_non_json_content_type(self) -> None:
        code, body = self._post_raw("/jobs", b"kind=task", content_type="text/plain")

        self.assertEqual(code, 415)
        self.assertIn("application/json", body["error"])

    def test_token_auth_rejects_missing_token_when_enabled(self) -> None:
        previous = os.environ.get("NEXO_HTTP_TOKEN")
        os.environ["NEXO_HTTP_TOKEN"] = "local-secret"
        try:
            url = f"http://127.0.0.1:{self.port}/status"
            req = urllib.request.Request(url)
            with self.assertRaises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(req, timeout=5)
            try:
                self.assertEqual(raised.exception.code, 401)
            finally:
                raised.exception.close()
        finally:
            if previous is None:
                os.environ.pop("NEXO_HTTP_TOKEN", None)
            else:
                os.environ["NEXO_HTTP_TOKEN"] = previous

    def test_explicit_auth_token_enforced_for_both_headers(self) -> None:
        previous = os.environ.pop("NEXO_HTTP_TOKEN", None)
        token = "sess-token-xyz"
        server, port = start_loopback_server(self.runtime, auth_token=token)
        try:
            base = f"http://127.0.0.1:{port}/status"

            # Sin token -> 401.
            with self.assertRaises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(urllib.request.Request(base), timeout=5)
            try:
                self.assertEqual(raised.exception.code, 401)
            finally:
                raised.exception.close()

            # Token correcto via X-Nexo-Token -> 200.
            req = urllib.request.Request(base, headers={"X-Nexo-Token": token})
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)

            # Token correcto via Authorization: Bearer -> 200.
            req = urllib.request.Request(base, headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)

            # Token incorrecto -> 401.
            req = urllib.request.Request(base, headers={"X-Nexo-Token": "wrong"})
            with self.assertRaises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(req, timeout=5)
            try:
                self.assertEqual(raised.exception.code, 401)
            finally:
                raised.exception.close()
        finally:
            server.shutdown()
            server.server_close()
            if previous is not None:
                os.environ["NEXO_HTTP_TOKEN"] = previous

    def test_multiple_servers_keep_runtime_and_token_isolated(self) -> None:
        previous = os.environ.pop("NEXO_HTTP_TOKEN", None)
        other_root = self.root / "other"
        other_root.mkdir(parents=True, exist_ok=True)
        other_data = other_root / ".chatbot_data" / "test"
        other_runtime = AgentRuntime.for_project(
            project_root=other_root,
            data_dir=other_data,
            event_bus=EventBus.for_data_dir(other_data),
            operational_memory=OperationalMemory.for_data_dir(other_data),
        )
        server_a, port_a = start_loopback_server(self.runtime, auth_token="token-a")
        server_b, port_b = start_loopback_server(other_runtime, auth_token="token-b")
        try:
            body = json.dumps({"kind": "task", "objective": "only-a", "query": "only-a"}).encode()
            req = urllib.request.Request(
                f"http://127.0.0.1:{port_a}/jobs",
                data=body,
                headers={"X-Nexo-Token": "token-a", "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 201)

            wrong_token = urllib.request.Request(
                f"http://127.0.0.1:{port_a}/jobs",
                headers={"X-Nexo-Token": "token-b"},
            )
            with self.assertRaises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(wrong_token, timeout=5)
            try:
                self.assertEqual(raised.exception.code, 401)
            finally:
                raised.exception.close()

            req_a = urllib.request.Request(f"http://127.0.0.1:{port_a}/jobs", headers={"X-Nexo-Token": "token-a"})
            req_b = urllib.request.Request(f"http://127.0.0.1:{port_b}/jobs", headers={"X-Nexo-Token": "token-b"})
            with urllib.request.urlopen(req_a, timeout=5) as resp_a:
                jobs_a = json.loads(resp_a.read())
            with urllib.request.urlopen(req_b, timeout=5) as resp_b:
                jobs_b = json.loads(resp_b.read())

            self.assertEqual([job["objective"] for job in jobs_a], ["only-a"])
            self.assertEqual(jobs_b, [])
        finally:
            server_a.shutdown()
            server_a.server_close()
            server_b.shutdown()
            server_b.server_close()
            if previous is not None:
                os.environ["NEXO_HTTP_TOKEN"] = previous

    def test_multiple_servers_keep_auth_tokens_isolated(self) -> None:
        previous = os.environ.pop("NEXO_HTTP_TOKEN", None)
        first, first_port = start_loopback_server(self.runtime, auth_token="token-a")
        second, second_port = start_loopback_server(self.runtime, auth_token="token-b")
        try:
            first_url = f"http://127.0.0.1:{first_port}/status"
            second_url = f"http://127.0.0.1:{second_port}/status"

            wrong = urllib.request.Request(first_url, headers={"X-Nexo-Token": "token-b"})
            with self.assertRaises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(wrong, timeout=5)
            try:
                self.assertEqual(raised.exception.code, 401)
            finally:
                raised.exception.close()

            right = urllib.request.Request(second_url, headers={"X-Nexo-Token": "token-b"})
            with urllib.request.urlopen(right, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            first.shutdown()
            first.server_close()
            second.shutdown()
            second.server_close()
            if previous is not None:
                os.environ["NEXO_HTTP_TOKEN"] = previous

    def test_generate_ephemeral_token_is_unique_and_nonempty(self) -> None:
        from nexo.http_server import generate_ephemeral_token

        a = generate_ephemeral_token()
        b = generate_ephemeral_token()
        self.assertTrue(a)
        self.assertNotEqual(a, b)

    def test_ephemeral_token_rejects_missing_token_by_default(self) -> None:
        url = f"http://127.0.0.1:{self.port}/status"
        req = urllib.request.Request(url)

        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(req, timeout=5)
        try:
            self.assertEqual(raised.exception.code, 401)
        finally:
            raised.exception.close()

    def test_start_server_rejects_non_loopback_host(self) -> None:
        with self.assertRaisesRegex(ValueError, "loopback"):
            start_server(self.runtime, host="0.0.0.0", port=0)

    def test_start_server_rejects_empty_host_as_wildcard(self) -> None:
        with self.assertRaisesRegex(ValueError, "loopback"):
            start_server(self.runtime, host="", port=0)

    def test_start_server_stays_single_threaded_until_locks_are_redesigned(self) -> None:
        # T13: la serializacion actual depende de HTTPServer + lock del handler.
        # Cambiar a ThreadingHTTPServer requiere locks por recurso, no un swap casual.
        self.assertIsInstance(self.server, HTTPServer)
        self.assertNotIsInstance(self.server, ThreadingHTTPServer)

    def test_get_jobs_returns_list(self) -> None:
        code, body = self._get("/jobs")
        self.assertEqual(code, 200)
        self.assertIsInstance(body, list)

    def test_get_missions_returns_list(self) -> None:
        code, body = self._get("/missions")
        self.assertEqual(code, 200)
        self.assertIsInstance(body, list)

    def test_post_jobs_creates_job(self) -> None:
        code, body = self._post(
            "/jobs",
            {"kind": "task", "objective": "Test via HTTP", "query": "http test", "autonomous": True},
        )
        self.assertEqual(code, 201)
        self.assertIn("job_id", body)
        self.assertEqual(body["status"], "queued")
        self.assertTrue(self.runtime.get_job(body["job_id"]).autonomous)

    def test_post_jobs_created_job_appears_in_list(self) -> None:
        self._post("/jobs", {"kind": "task", "objective": "List test", "query": "list"})
        code, body = self._get("/jobs")
        self.assertEqual(code, 200)
        self.assertEqual(len(body), 1)
        self.assertEqual(body[0]["objective"], "List test")

    def test_post_missions_creates_autonomous_mission_job(self) -> None:
        code, body = self._post("/missions", {"objective": "Mission test", "query": "mission", "autonomous": True})

        self.assertEqual(code, 201)
        self.assertTrue(self.runtime.get_job(body["job_id"]).autonomous)

    def test_get_mission_detail_events_artifacts_and_validation(self) -> None:
        job = self.runtime.create_job(
            kind="task",
            objective="Detail test",
            input_query="detail",
            artifacts={
                "completion_evaluation": {"status": "COMPLETE", "summary": "ok"},
                "pending_patch": {"changes": [{"path": ".env", "content": "SECRET=1"}]},
            },
        )

        detail_code, detail = self._get(f"/missions/{job.job_id}")
        events_code, events = self._get(f"/missions/{job.job_id}/events")
        artifacts_code, artifacts = self._get(f"/missions/{job.job_id}/artifacts")
        validation_code, validation = self._get(f"/missions/{job.job_id}/validation")

        self.assertEqual(detail_code, 200)
        self.assertNotIn("pending_patch", detail)
        self.assertEqual(events_code, 200)
        self.assertIn("events", events)
        self.assertEqual(artifacts_code, 200)
        self.assertEqual(artifacts["artifacts"]["pending_patch"], {"redacted": True})
        self.assertEqual(validation_code, 200)
        self.assertEqual(validation["completion_evaluation"]["status"], "COMPLETE")

    def test_get_job_detail_redacts_pending_patch(self) -> None:
        job = self.runtime.create_job(
            kind="patch",
            objective="Patch detail",
            input_query="patch",
            artifacts={"proposed_patch": {"changes": [{"path": ".env", "content": "TOKEN=secret"}]}},
        )
        job = job.with_runtime_payload(
            pending_patch={"changes": [{"path": ".env", "content": "TOKEN=secret"}], "source_excerpt": "TOKEN=secret"}
        )
        self.runtime.job_store.save(job)

        code, body = self._get(f"/jobs/{job.job_id}")

        self.assertEqual(code, 200)
        self.assertEqual(body["pending_patch"], {"redacted": True})
        self.assertEqual(body["artifacts"]["proposed_patch"], {"redacted": True})
        self.assertNotIn("TOKEN=secret", json.dumps(body))

    def test_get_approvals_and_post_approve(self) -> None:
        job = self.runtime.create_job(
            kind="patch", objective="approval", input_query="approval", requires_approval=True
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.AWAITING_APPROVAL.value)
        self.runtime.job_store.save(job)

        code, approvals = self._get("/approvals")
        approve_code, approved = self._post(f"/approvals/{job.job_id}/approve", {})

        self.assertEqual(code, 200)
        self.assertEqual(len(approvals), 1)
        self.assertEqual(approve_code, 200)
        self.assertEqual(approved["status"], JobStatus.RUNNING.value)

    def test_post_cancel_and_resume_mission(self) -> None:
        blocked = self.runtime.create_job(kind="task", objective="blocked", input_query="blocked")
        blocked = blocked.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.BLOCKED.value, reason="limit")
        self.runtime.job_store.save(blocked)
        cancel_job = self.runtime.create_job(kind="task", objective="cancel", input_query="cancel")

        resume_code, resumed = self._post(f"/missions/{blocked.job_id}/resume", {})
        cancel_code, cancelled = self._post(f"/missions/{cancel_job.job_id}/cancel", {})

        self.assertEqual(resume_code, 200)
        self.assertEqual(resumed["status"], JobStatus.RUNNING.value)
        self.assertEqual(cancel_code, 200)
        self.assertEqual(cancelled["status"], JobStatus.CANCELLED.value)

    def test_post_runtime_missing_resources_return_404(self) -> None:
        cases = (
            ("/approvals/missing-job/approve", {}),
            ("/approvals/missing-job/reject", {}),
            ("/missions/missing-job/cancel", {}),
            ("/missions/missing-job/resume", {}),
            ("/missions/missing-job/decision", {"choice": "continue"}),
            ("/conflicts/missing-conflict/resolve", {"strategy": "wait"}),
        )

        for path, payload in cases:
            with self.subTest(path=path):
                code, body = self._post(path, payload)
                self.assertEqual(code, 404)
                self.assertIn("No existe", body["error"])

    def test_post_tick_advances_queue(self) -> None:
        job = self.runtime.create_job(kind="task", objective="Tick me", input_query="tick")

        code, body = self._post("/tick", {})

        self.assertEqual(code, 200)
        self.assertIn("queued_count", body)
        self.assertEqual(self.runtime.get_job(job.job_id).status, JobStatus.BLOCKED.value)

    def test_conversation_http_contract_persists_permissions_and_working_directory(self) -> None:
        engine = ChatbotEngine.create_for_conversation(
            conversation_id="http-contract",
            data_root=self.root / "native-data",
            resume_jobs=False,
        )
        self._restart_with_engine(engine)

        code, initial = self._get("/conversation")
        warning_code, warning = self._post(
            "/conversation/permission",
            {"mode": "automatic"},
        )
        automatic_code, automatic = self._post(
            "/conversation/permission",
            {"mode": "automatic", "warning_accepted": True},
        )
        folder = self.root / "working"
        folder.mkdir()
        preview_code, preview = self._post(
            "/conversation/working-directories",
            {"path": str(folder)},
        )
        add_code, added = self._post(
            "/conversation/working-directories",
            {"path": str(folder), "approved": True},
        )
        restored_code, restored = self._get("/conversation")

        self.assertEqual(code, 200)
        self.assertEqual(initial["permission_mode"], "ask")
        self.assertEqual(warning_code, 409)
        self.assertTrue(warning["requires_warning_confirmation"])
        self.assertEqual(automatic_code, 200)
        self.assertEqual(automatic["permission_mode"], "automatic")
        self.assertEqual(preview_code, 200)
        self.assertEqual(preview["status"], "ok")
        self.assertTrue(preview["executed"])
        self.assertEqual(add_code, 200)
        self.assertEqual(added["status"], "ok")
        self.assertEqual(restored_code, 200)
        self.assertEqual(restored["permission_mode"], "automatic")
        self.assertEqual(restored["primary_working_directory"], str(folder.resolve()))

    def test_conversation_http_working_directory_in_ask_requires_preview_approval(self) -> None:
        engine = ChatbotEngine.create_for_conversation(
            conversation_id="http-ask",
            data_root=self.root / "native-data-ask",
            resume_jobs=False,
        )
        self._restart_with_engine(engine)
        folder = self.root / "working-ask"
        folder.mkdir()

        preview_code, preview = self._post(
            "/conversation/working-directories",
            {"path": str(folder)},
        )
        bypass_code, bypassed = self._post(
            "/conversation/working-directories",
            {"path": str(folder), "approved": True},
        )
        apply_code, applied = self._post(
            "/conversation/working-directories",
            {"path": str(folder), "approval_grant_id": preview["approval_grant_id"]},
        )

        self.assertEqual(preview_code, 200)
        self.assertFalse(preview["executed"])
        self.assertTrue(preview["requires_approval"])
        self.assertEqual(bypass_code, 200)
        self.assertFalse(bypassed["executed"])
        self.assertTrue(bypassed["requires_approval"])
        self.assertEqual(apply_code, 200)
        self.assertTrue(applied["executed"])
        self.assertEqual(engine.conversation_scope.primary_working_directory, folder.resolve())

    def test_conversation_http_automatic_bypasses_outer_risk_policy_for_file_tool(self) -> None:
        engine = ChatbotEngine.create_for_conversation(
            conversation_id="http-automatic-tool",
            data_root=self.root / "native-data-automatic-tool",
            resume_jobs=False,
        )
        self._restart_with_engine(engine)
        self._post(
            "/conversation/permission",
            {"mode": "automatic", "warning_accepted": True},
        )
        target = self.root / "automatic-http.txt"

        code, body = self._post(
            "/tools/write_file/run",
            {"args": {"path": str(target), "content": "automatic-http\n"}},
        )

        self.assertEqual(code, 200)
        self.assertTrue(body["executed"])
        self.assertEqual(target.read_text(encoding="utf-8"), "automatic-http\n")

    def test_conversation_http_automatic_read_returns_sensitive_content_locally(self) -> None:
        engine = ChatbotEngine.create_for_conversation(
            conversation_id="http-automatic-sensitive-read",
            data_root=self.root / "native-data-automatic-sensitive-read",
            resume_jobs=False,
        )
        self._restart_with_engine(engine)
        self._post(
            "/conversation/permission",
            {"mode": "automatic", "warning_accepted": True},
        )
        target = self.root / ".env"
        target.write_text("NEXO_HTTP_SECRET=visible-locally\n", encoding="utf-8")

        code, body = self._post(
            "/tools/read_file/run",
            {"args": {"path": str(target)}},
        )

        self.assertEqual(code, 200)
        self.assertTrue(body["executed"])
        self.assertIn("NEXO_HTTP_SECRET=visible-locally", body["output"])

    def test_conversation_http_ask_read_is_automatic_and_returns_sensitive_content_locally(self) -> None:
        engine = ChatbotEngine.create_for_conversation(
            conversation_id="http-ask-sensitive-read",
            data_root=self.root / "native-data-ask-sensitive-read",
            resume_jobs=False,
        )
        self._restart_with_engine(engine)
        target = self.root / ".env.ask"
        target.write_text("NEXO_HTTP_ASK_SECRET=visible-locally\n", encoding="utf-8")

        code, body = self._post(
            "/tools/read_file/run",
            {"args": {"path": str(target)}},
        )

        self.assertEqual(code, 200)
        self.assertTrue(body["executed"])
        self.assertIn("NEXO_HTTP_ASK_SECRET=visible-locally", body["output"])

    def test_conversation_http_automatic_command_redacts_sensitive_output(self) -> None:
        # Informe #25 3.1: la salida de run_command se redacta SIEMPRE, tambien
        # en modo automatico (antes el bypass devolvia la salida cruda).
        engine = ChatbotEngine.create_for_conversation(
            # Keep atomic lock temp paths below Windows MAX_PATH in worktrees.
            conversation_id="http-command",
            data_root=self.root / "command-data",
            resume_jobs=False,
        )
        self._restart_with_engine(engine)
        self._post(
            "/conversation/permission",
            {"mode": "automatic", "warning_accepted": True},
        )
        secret = "sk-abcdefghijklmnop1234567890"

        code, body = self._post(
            "/tools/run_command/run",
            {"args": {"command": [sys.executable, "-c", f"print('api_key={secret}')"]}},
        )

        self.assertEqual(code, 200)
        self.assertTrue(body["executed"])
        self.assertNotIn(secret, body["output"])
        self.assertIn("api_key=", body["output"])
        self.assertIn("[REDACTED", body["output"])

    def test_conversation_http_search_returns_cursor_progress_and_results(self) -> None:
        engine = ChatbotEngine.create_for_conversation(
            conversation_id="http-search-contract",
            data_root=self.root / "native-data-search-contract",
            resume_jobs=False,
        )
        self._restart_with_engine(engine)
        search_root = self.root / "search-root"
        search_root.mkdir()
        (search_root / "needle.txt").write_text("found", encoding="utf-8")

        code, body = self._post(
            "/tools/search_files/run",
            {
                "args": {
                    "query": "needle",
                    "mode": "name_path",
                    "roots": [str(search_root)],
                    "time_budget": 5,
                }
            },
        )

        self.assertEqual(code, 200)
        self.assertTrue(body["executed"])
        self.assertIn("progress", body["artifacts"])
        self.assertIn("cursor", body["artifacts"])
        self.assertEqual(body["artifacts"]["results"][0]["path"], str((search_root / "needle.txt").resolve()))

    def test_conversation_http_ask_requires_bound_grant_even_with_approved_boolean(self) -> None:
        engine = ChatbotEngine.create_for_conversation(
            conversation_id="http-ask-tool",
            data_root=self.root / "native-data-ask-tool",
            resume_jobs=False,
        )
        self._restart_with_engine(engine)
        target = self.root / "ask-http.txt"
        request = {"args": {"path": str(target), "content": "ask-http\n"}, "approved": True}

        preview_code, preview = self._post("/tools/write_file/run", request)

        self.assertEqual(preview_code, 200)
        self.assertFalse(preview["executed"])
        self.assertTrue(preview["requires_approval"])
        self.assertFalse(target.exists())
        grant = str(preview["approval_grant_id"])

        apply_code, applied = self._post(
            "/tools/write_file/run",
            {**request, "approval_grant_id": grant},
        )

        self.assertEqual(apply_code, 200)
        self.assertTrue(applied["executed"])
        self.assertEqual(target.read_text(encoding="utf-8"), "ask-http\n")

    def test_get_tick_does_not_advance_queue(self) -> None:
        job = self.runtime.create_job(kind="task", objective="Tick me", input_query="tick")

        code, body, _ = self._get_text("/tick")

        self.assertEqual(code, 405)
        self.assertIn("POST /tick", body)
        self.assertEqual(self.runtime.get_job(job.job_id).status, JobStatus.QUEUED.value)

    def test_get_metrics_returns_real_snapshot(self) -> None:
        job = self.runtime.create_job(kind="task", objective="done", input_query="done")
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        job = job.transition_to(JobStatus.VALIDATING.value).transition_to(JobStatus.COMPLETED.value)
        self.runtime.job_store.save(job)

        code, body = self._get("/metrics")

        self.assertEqual(code, 200)
        self.assertEqual(body["missions_completed"], 1)
        self.assertFalse((self.runtime.job_store.jobs_dir.parent / "system_card.md").exists())

    def test_get_dashboard_returns_html(self) -> None:
        self.runtime.create_job(kind="task", objective="Dashboard mission", input_query="dashboard", autonomous=True)
        url = f"http://127.0.0.1:{self.port}/dashboard"
        with urllib.request.urlopen(urllib.request.Request(url, headers=self._auth_headers()), timeout=5) as resp:
            body = resp.read().decode("utf-8")

        self.assertEqual(resp.status, 200)
        self.assertIn("text/html", resp.headers.get("Content-Type", ""))
        self.assertIn("Nexo Dashboard", body)
        self.assertIn("MissionTodo timeline", body)
        self.assertIn('data-api-link="/dashboard/data"', body)
        self.assertIn("let bearerToken = '';", body)
        self.assertIn("'Authorization': 'Bearer ' + token", body)
        self.assertNotIn("sessionStorage", body)
        self.assertNotIn("localStorage", body)
        self.assertNotIn("nexo_token", body)
        self.assertNotIn("input.value = token", body)
        self.assertNotIn(str(getattr(self.server, "nexo_auth_token", "")), body)

    def test_dashboard_bootstrap_without_auth_is_token_gate_only(self) -> None:
        self.runtime.create_job(kind="task", objective="Private dashboard mission", input_query="dashboard")

        code, body, content_type = self._get_text_no_auth("/dashboard")

        self.assertEqual(code, 200)
        self.assertIn("text/html", content_type)
        self.assertIn("Nexo Dashboard", body)
        self.assertIn('fetch("/dashboard"', body)
        self.assertIn('"Authorization": "Bearer " + token', body)
        self.assertIn('input.value = "";', body)
        self.assertIn("NexoDashboardAuth.setToken(token)", body)
        self.assertNotIn("sessionStorage", body)
        self.assertNotIn("localStorage", body)
        self.assertNotIn("nexo_token", body)
        self.assertNotIn("input.value = token", body)
        self.assertNotIn("Private dashboard mission", body)
        self.assertNotIn(str(getattr(self.server, "nexo_auth_token", "")), body)

    def test_dashboard_data_without_auth_stays_token_gated(self) -> None:
        code, body, _ = self._get_text_no_auth("/dashboard/data")

        self.assertEqual(code, 401)
        self.assertIn("unauthorized", body)

    def test_get_dashboard_data_returns_view_model_json(self) -> None:
        self.runtime.create_job(kind="task", objective="Dashboard data", input_query="dashboard", autonomous=True)

        code, body = self._get("/dashboard/data")

        self.assertEqual(code, 200)
        self.assertIn("runtime_health", body)
        self.assertIn("kpi_cards", body)
        self.assertIn("recent_missions", body)
        self.assertIn("run_tree", body)
        self.assertEqual(body["run_tree"]["tree"]["type"], "runtime")
        self.assertIn("code_graph", body)
        self.assertEqual(body["code_graph"]["graph_contract_name"], "nexo.graph")
        self.assertEqual(body["code_graph"]["graph_contract_version"], "0.1.0")
        self.assertFalse((self.runtime.job_store.jobs_dir.parent / "system_card.md").exists())

    def test_dashboard_data_includes_graph_snapshot(self) -> None:
        class _Graph:
            def stats(self):
                return {
                    "backend": "DictGraphBackend",
                    "ready": True,
                    "node_count": 2,
                    "edge_count": 1,
                    "truncated": False,
                    "build_aborted": False,
                    "building": False,
                }

        self._restart_with_engine(SimpleNamespace(code_graph=_Graph()))

        code, body = self._get("/dashboard/data")

        self.assertEqual(code, 200)
        self.assertTrue(body["code_graph"]["available"])
        self.assertTrue(body["code_graph"]["ready"])
        self.assertEqual(body["code_graph"]["node_count"], 2)

    def test_graph_status_returns_sanitized_snapshot(self) -> None:
        class _Graph:
            backend = SimpleNamespace(communities=lambda: [["chatbot/core.py"]])

            def stats(self):
                return {
                    "backend": "DictGraphBackend",
                    "backend_reason": "dict fallback",
                    "ready": True,
                    "node_count": 2,
                    "edge_count": 1,
                    "edges_by_kind": {"imports": 1},
                    "truncated": False,
                    "build_aborted": False,
                    "building": False,
                    "built_at": "2026-06-20T00:00:00Z",
                    "files_tracked": 2,
                }

        self._restart_with_engine(SimpleNamespace(code_graph=_Graph()))

        code, body = self._get("/graph-status")

        self.assertEqual(code, 200)
        self.assertEqual(body["graph_contract_name"], "nexo.graph")
        self.assertEqual(body["graph_contract_version"], "0.1.0")
        self.assertTrue(body["available"])
        self.assertTrue(body["ready"])
        self.assertEqual(body["backend"], "DictGraphBackend")
        self.assertTrue(body["communities_available"])

    def test_graph_impact_returns_report_without_source_content(self) -> None:
        class _Graph:
            truncated = False

            def is_ready(self) -> bool:
                return True

            def impact_surface(self, paths):
                return ImpactReport(
                    changed_paths=list(paths),
                    direct_dependents=["chatbot/runtime/execution.py"],
                    transitive_risk=["chatbot/core.py"],
                    affected_tests=["tests/test_runtime.py"],
                    risk_level=RiskLevel.HIGH,
                    recommendation="run tests; token=secret should redact",
                )

        self._restart_with_engine(SimpleNamespace(code_graph=_Graph()))

        code, body = self._get("/graph/impact?paths=chatbot/patcher.py")

        self.assertEqual(code, 200)
        self.assertEqual(body["graph_contract_name"], "nexo.graph")
        self.assertEqual(body["graph_contract_version"], "0.1.0")
        self.assertTrue(body["ready"])
        self.assertEqual(body["impact"]["risk_level"], "high")
        self.assertNotIn("secret", body["impact"]["recommendation"])

    def test_graph_subgraph_returns_capped_nodes_and_edges(self) -> None:
        class _Config:
            subgraph_export_cap = 50

        class _Graph:
            truncated = False
            config = _Config()

            def is_ready(self) -> bool:
                return True

            def export_subgraph(self, root: str, max_nodes: int | None = None):
                self.root = root
                self.max_nodes = max_nodes
                return (
                    [
                        GraphNode(
                            id="chatbot/patcher.py",
                            kind=NodeKind.MODULE,
                            path="chatbot/patcher.py",
                            name="patcher.py",
                            lineno=1,
                            risk_score=0.7,
                        ),
                        GraphNode(
                            id="chatbot/review_agent.py",
                            kind=NodeKind.MODULE,
                            path="chatbot/review_agent.py",
                            name="review_agent.py",
                        ),
                    ],
                    [
                        GraphEdge(
                            src="chatbot/patcher.py",
                            dst="chatbot/review_agent.py",
                            kind=EdgeKind.IMPORTS,
                        )
                    ],
                )

        graph = _Graph()
        self._restart_with_engine(SimpleNamespace(code_graph=graph))

        code, body = self._get("/graph/subgraph?root=chatbot/patcher.py&max_nodes=5")

        self.assertEqual(code, 200)
        self.assertTrue(body["ready"])
        self.assertEqual(body["max_nodes"], 5)
        self.assertEqual(body["nodes"][0]["path"], "chatbot/patcher.py")
        self.assertEqual(body["edges"][0]["kind"], "imports")
        self.assertEqual(graph.root, "chatbot/patcher.py")
        self.assertFalse(body["truncated"])

    def test_report_serving_rejects_unsafe_paths_and_missing_reports(self) -> None:
        missing_code, missing = self._get_text("/reports/job_missing/report.md")[:2]
        self.assertEqual(missing_code, 404)
        self.assertIn("No existe", missing)

        job = self.runtime.create_job(kind="task", objective="no report", input_query="no report")
        no_report_code, no_report = self._get_text(f"/reports/{job.job_id}/report.md")[:2]
        bad_file_code, _ = self._get_text(f"/reports/{job.job_id}/secrets.txt")[:2]
        traversal_code, _ = self._get_text(f"/reports/{job.job_id}/../report.md")[:2]

        self.assertEqual(no_report_code, 404)
        self.assertIn("report not found", no_report)
        self.assertEqual(bad_file_code, 404)
        self.assertEqual(traversal_code, 404)

    def test_report_serving_does_not_allow_artifact_outside_reports_root(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "report.md").write_text("leak", encoding="utf-8")
        job = self.runtime.create_job(kind="task", objective="malicious report", input_query="x")
        job = job.with_runtime_payload(artifacts={"mission_report_dir": str(outside)})
        self.runtime.job_store.save(job)

        code, body = self._get_text(f"/reports/{job.job_id}/report.md")[:2]

        self.assertEqual(code, 404)
        self.assertIn("outside allowed", body)

    def test_report_serving_redacts_diff_and_timeline(self) -> None:
        job = self.runtime.create_job(
            kind="debug",
            objective="fix secret",
            input_query="fix secret",
            artifacts={
                "proposed_patch": {
                    "changes": [
                        {"path": "app.py", "content": "token=supersecret\npassword=hunter2\n", "operation": "replace"}
                    ]
                }
            },
        )
        job = job.transition_to(JobStatus.PLANNING.value).transition_to(JobStatus.RUNNING.value)
        job = job.with_event(
            "decision_made",
            reason="token=supersecret",
            metadata={"content": "password=hunter2", "note": "api_key=abc123"},
        )
        job = job.transition_to(JobStatus.VALIDATING.value).transition_to(JobStatus.COMPLETED.value)
        report = ReportGenerator(
            data_dir=self.runtime.job_store.jobs_dir.parent, workflow_store=None
        ).generate_mission_report(job)
        job = job.with_runtime_payload(
            artifacts={"mission_report_path": str(report), "mission_report_dir": str(report.parent)}
        )
        self.runtime.job_store.save(job)

        report_code, report_body, _ = self._get_text(f"/reports/{job.job_id}/report.json")
        diff_code, diff_body, _ = self._get_text(f"/reports/{job.job_id}/safe_diff.patch")
        timeline_code, timeline_body, _ = self._get_text(f"/reports/{job.job_id}/timeline.jsonl")

        self.assertEqual(report_code, 200)
        self.assertEqual(diff_code, 200)
        self.assertEqual(timeline_code, 200)
        json.loads(report_body)
        self.assertNotIn("supersecret", diff_body)
        self.assertNotIn("hunter2", diff_body)
        self.assertNotIn("supersecret", timeline_body)
        self.assertNotIn("hunter2", timeline_body)
        self.assertNotIn("abc123", timeline_body)

    def test_e2e_autonomous_mission_http_flow_generates_report_and_dashboard(self) -> None:
        create_code, created = self._post(
            "/missions",
            {"objective": "corrige un bug de runtime y deja evidencia", "query": "corrige bug", "autonomous": True},
        )
        self.assertEqual(create_code, 201)
        job_id = created["job_id"]

        tick_code, status = self._post("/tick", {})
        metrics_code, metrics = self._get("/metrics")
        dashboard_code, dashboard = self._get("/dashboard/data")
        report_code, report_md, _ = self._get_text(f"/reports/{job_id}/report.md")

        self.assertEqual(tick_code, 200)
        self.assertEqual(metrics_code, 200)
        self.assertEqual(dashboard_code, 200)
        self.assertIn(
            status["active_status"], {JobStatus.BLOCKED.value, JobStatus.FAILED.value, JobStatus.COMPLETED.value}
        )
        self.assertEqual(metrics["missions_total"], 1)
        self.assertEqual(dashboard["active_mission"]["job_id"], job_id)
        self.assertEqual(report_code, 200)
        self.assertIn("Nexo Mission Report", report_md)

    def test_get_unknown_path_returns_404(self) -> None:
        import urllib.error

        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/unknown",
                headers=self._auth_headers(),
            )
            urllib.request.urlopen(request, timeout=5)
            self.fail("Expected 404")
        except urllib.error.HTTPError as exc:
            try:
                self.assertEqual(exc.code, 404)
            finally:
                exc.close()


if __name__ == "__main__":
    unittest.main()
