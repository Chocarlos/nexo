from __future__ import annotations

import io
import json
import os
import shutil
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from nexo.agent_runtime import AgentRuntime, JobStore
from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.http_contracts import (
    RATE_LIMIT_MAX_REQUESTS,
    _safe_artifacts,
    _safe_conflict_payload,
    _safe_job_dict,
    _string_tuple,
    _validation_payload,
    redact_base_url,
)
from nexo.http_handlers.payloads import HttpPayloadMixin
from nexo.http_handlers.transport import HttpTransportMixin
from nexo.http_routes_control import dispatch_control_post
from nexo.http_routes_runtime import dispatch_runtime_get
from nexo.http_server import _is_loopback_host, _is_loopback_request_host, _JobAPIHandler
from nexo.jobs import AgentJob
from nexo.model_router import ModelRoutingPolicy


class _RecordingHandler(HttpTransportMixin):
    _unauth_request_times: list[float] = []
    _auth_request_times: list[float] = []

    def __init__(self, runtime=None) -> None:
        self.runtime = runtime
        self.headers: dict[str, str] = {}
        self.rfile = io.BytesIO()
        self.wfile = io.BytesIO()
        self.status_code: int | None = None
        self.response_headers: dict[str, str] = {}

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, name: str, value: str) -> None:
        self.response_headers[name] = value

    def end_headers(self) -> None:
        pass


class _PayloadHandler(HttpPayloadMixin, _RecordingHandler):
    def __init__(self, runtime, *, engine=None) -> None:
        super().__init__(runtime=runtime)
        self.engine = engine
        self.tool_registry = getattr(engine, "tool_registry", None) if engine is not None else None
        self.model_registry = getattr(engine, "model_registry", None) if engine is not None else None
        self.workspace_root = getattr(getattr(engine, "settings", None), "workspace_path", None)
        self.model_routing_policy = ModelRoutingPolicy()


class HttpContractsCoverageTests(unittest.TestCase):
    def test_contract_helpers_redact_and_normalize_payloads(self) -> None:
        self.assertEqual(_string_tuple([" a ", "", "b "]), ("a", "b"))
        self.assertEqual(_string_tuple(" one, two ,, three "), ("one", "two", "three"))
        self.assertEqual(_string_tuple(123), ())
        self.assertEqual(redact_base_url("https://user:secret@example.com/v1"), "https://[REDACTED]@example.com/v1")

        job = AgentJob.create(kind="patch", objective="o", input_query="q").with_runtime_payload(
            pending_patch={"changes": [{"path": ".env", "content": "TOKEN=secret"}]}
        )
        for index in range(25):
            job = job.with_event("step", reason=f"event-{index}")
        safe_job = _safe_job_dict(job.to_dict())
        self.assertEqual(safe_job["pending_patch"], {"redacted": True})
        self.assertEqual(len(safe_job["execution_trace"]), 20)

        safe_artifacts = _safe_artifacts(
            {
                "pending_patch": {"content": "TOKEN=secret"},
                "raw_response_model": "api_key=abc123",
                "nested": {"content": "remove", "source_excerpt": "remove", "note": "token=123"},
                "items": list(range(25)),
                "custom": object(),
            }
        )
        self.assertEqual(safe_artifacts["pending_patch"], {"redacted": True})
        self.assertNotIn("abc123", safe_artifacts["raw_response_model"])
        self.assertEqual(safe_artifacts["nested"], {"note": "token=[REDACTED]"})
        self.assertEqual(len(safe_artifacts["items"]), 20)
        self.assertIsInstance(safe_artifacts["custom"], str)

        self.assertEqual(_safe_conflict_payload("invalid"), {})
        self.assertEqual(
            _safe_conflict_payload({"content": "supersecret", "note": "token=1"}),
            {"note": "token=[REDACTED]"},
        )

        validation = _validation_payload(
            SimpleNamespace(
                job_id="job-1",
                status="blocked",
                task_state={"status": "waiting"},
                artifacts={
                    "completion_evaluation": {"summary": "ok"},
                    "validation_report": {"issue": "token=123"},
                    "post_patch_verification": {"result": "pass"},
                },
            )
        )
        self.assertEqual(validation["job_id"], "job-1")
        self.assertEqual(validation["completion_evaluation"]["summary"], "ok")
        self.assertEqual(validation["validation_report"]["issue"], "token=[REDACTED]")

    def test_jobs_listing_redacts_artifacts_like_detail(self) -> None:
        # SEC regression: GET /jobs y /missions deben redactar `artifacts` igual que la
        # ruta de detalle (_mission_detail), no solo quitar el pending_patch de nivel
        # superior. Antes el listado serializaba con _safe_job_dict y egresaba
        # proposed_patch (contenido completo de archivos) y planner_raw_response crudos.
        aws_secret = "AKIAEXAMPLETOKEN0001"
        gh_token = "ghp_0123456789abcdefABCD"
        job = AgentJob.create(
            kind="patch",
            objective="o",
            input_query="q",
            artifacts={
                "proposed_patch": {"changes": [{"path": "config.py", "content": f"key={aws_secret}"}]},
                "planner_raw_response": f"plan referencia {gh_token}",
            },
        )
        for route in ("/jobs", "/missions"):
            captured: list[tuple[int, object]] = []
            handler = SimpleNamespace(
                runtime=SimpleNamespace(list_jobs=lambda job=job: [job]),
                _json=lambda code, payload, captured=captured: captured.append((code, payload)),
            )
            self.assertTrue(dispatch_runtime_get(handler, SimpleNamespace(path=route)))
            self.assertEqual(len(captured), 1)
            code, payload = captured[0]
            self.assertEqual(code, 200)
            blob = json.dumps(payload)
            self.assertNotIn(aws_secret, blob, f"{route}: proposed_patch content egresado crudo")
            self.assertNotIn(gh_token, blob, f"{route}: planner_raw_response egresado sin redactar")
            self.assertEqual(payload[0]["artifacts"]["proposed_patch"], {"redacted": True})


class HttpTransportCoverageTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"http-helper-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        self.runtime = AgentRuntime.for_project(
            project_root=self.root,
            data_dir=self.root / ".chatbot_data" / "test",
        )
        self.handler = _RecordingHandler(runtime=self.runtime)
        self.handler.__class__._unauth_request_times = []
        self.handler.__class__._auth_request_times = []

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_read_body_rejects_invalid_length_and_non_object_json(self) -> None:
        self.handler.headers = {"Content-Length": "nope"}
        with self.assertRaisesRegex(ValueError, "Content-Length invalido"):
            self.handler._read_body()

        self.handler.headers = {"Content-Length": "-1"}
        with self.assertRaisesRegex(ValueError, "Content-Length invalido"):
            self.handler._read_body()

        payload = json.dumps(["not", "object"]).encode("utf-8")
        self.handler.headers = {"Content-Length": str(len(payload))}
        self.handler.rfile = io.BytesIO(payload)
        with self.assertRaisesRegex(ValueError, "debe ser objeto"):
            self.handler._read_body()

    def test_auth_rate_limit_and_method_not_allowed_helpers(self) -> None:
        self.handler.auth_token = "local-secret"
        with patch.dict(os.environ, {"NEXO_HTTP_TOKEN": "local-secret"}, clear=False):
            self.handler.headers = {"X-Nexo-Token": "local-secret"}
            self.assertTrue(self.handler._authorized())
            self.handler.headers = {"X-Nexo-Token": "secreto-ñ"}
            self.assertFalse(self.handler._authorized())
            self.handler.headers = {}
            self.assertFalse(self.handler._authorized())
        self.handler.headers = {}
        self.assertFalse(self.handler._authorized())

        now = time.monotonic()
        self.handler.__class__._unauth_request_times = []
        self.handler.__class__._auth_request_times = [now] * RATE_LIMIT_MAX_REQUESTS
        self.handler.auth_token = "test-token"
        self.handler.headers = {"X-Nexo-Token": "test-token"}
        self.assertFalse(self.handler._preflight_ok(require_json=False))
        self.assertEqual(self.handler.status_code, 429)

        self.handler = _RecordingHandler(runtime=self.runtime)
        self.handler._method_not_allowed()
        self.assertEqual(self.handler.status_code, 405)
        self.assertEqual(self.handler.response_headers["Allow"], "GET, POST")
        self.assertEqual(self.handler.response_headers["Cache-Control"], "no-store, max-age=0")
        self.assertEqual(self.handler.response_headers["X-Frame-Options"], "DENY")

    def test_response_helpers_emit_security_headers(self) -> None:
        for writer, payload in (
            (self.handler._json, {"ok": True}),
            (self.handler._html, "<p>ok</p>"),
            (self.handler._text, "ok"),
        ):
            with self.subTest(writer=writer.__name__):
                self.handler.response_headers = {}
                writer(200, payload)
                self.assertEqual(self.handler.response_headers["Cache-Control"], "no-store, max-age=0")
                self.assertEqual(self.handler.response_headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(self.handler.response_headers["X-Frame-Options"], "DENY")
                self.assertEqual(self.handler.response_headers["Cross-Origin-Opener-Policy"], "same-origin")
                self.assertEqual(self.handler.response_headers["Cross-Origin-Resource-Policy"], "same-origin")
                self.assertEqual(
                    self.handler.response_headers["Permissions-Policy"],
                    "camera=(), geolocation=(), microphone=()",
                )
                self.assertEqual(self.handler.response_headers["Referrer-Policy"], "no-referrer")
                self.assertIn("frame-ancestors 'none'", self.handler.response_headers["Content-Security-Policy"])

    def test_unauthorized_attempts_consume_rate_limit(self) -> None:
        # Regresion NEXO-AUDIT-021 + #0308: los intentos no autenticados gastan su
        # propia cubeta hasta recibir 429, sin agotar ni bloquear peticiones con
        # token valido (cubetas aisladas).
        self.handler.__class__._unauth_request_times = []
        self.handler.__class__._auth_request_times = []
        self.handler.auth_token = "real-token"
        self.handler.headers = {}  # sin credenciales -> 401, pero cuenta en su cubeta
        for _ in range(RATE_LIMIT_MAX_REQUESTS):
            self.assertFalse(self.handler._preflight_ok(require_json=False))
            self.assertEqual(self.handler.status_code, 401)
        # Rafaga sin credenciales saturada -> 429 en su propia cubeta.
        self.assertFalse(self.handler._preflight_ok(require_json=False))
        self.assertEqual(self.handler.status_code, 429)
        # Un token valido conserva su cubeta limpia y NO recibe 429.
        self.handler.headers = {"X-Nexo-Token": "real-token"}
        self.assertTrue(self.handler._preflight_ok(require_json=False))

    def test_serve_report_file_uses_report_path_parent_and_json_content_type(self) -> None:
        report_dir = self.runtime.job_store.jobs_dir.parent / "reports" / "job-1"
        report_dir.mkdir(parents=True, exist_ok=True)
        report_file = report_dir / "report.json"
        report_file.write_text('{"ok": true}', encoding="utf-8")
        job = self.runtime.create_job(kind="task", objective="report", input_query="report")
        job = job.with_runtime_payload(artifacts={"mission_report_path": str(report_file)})
        self.runtime.job_store.save(job)

        self.handler._serve_report_file(f"/reports/{job.job_id}/report.json")

        self.assertEqual(self.handler.status_code, 200)
        self.assertEqual(self.handler.response_headers["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(self.handler.wfile.getvalue().decode("utf-8"), '{"ok": true}')

    def test_serve_report_file_rejects_bad_shapes_early(self) -> None:
        self.handler._serve_report_file("/reports/only-two-parts")
        self.assertEqual(self.handler.status_code, 404)


class HttpPayloadCoverageTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"http-payload-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
        (self.root / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
        self.engine = ChatbotEngine._create_for_project(Settings(workspace_path=self.root), self.root)
        self.handler = _PayloadHandler(self.engine.agent_runtime, engine=self.engine)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_workspace_payload_and_diagnostics_fallbacks(self) -> None:
        with patch("nexo.test_runner.TestFrameworkDetector.detect", side_effect=RuntimeError("boom")):
            payload = self.handler._workspace_payload()
        self.assertEqual(payload["detected_stack"], "python, node")
        self.assertEqual(payload["test_command"], "")

        with patch("nexo.patch_record.PatchRecordStore.for_data_dir", side_effect=RuntimeError("missing")):
            diagnostics = self.handler._diagnostics_payload()
        self.assertIn("workspace", diagnostics)
        self.assertEqual(diagnostics["workspace"]["root"], str(self.root))

    def test_project_root_uses_runtime_root_or_safe_cwd_fallback(self) -> None:
        detached = _PayloadHandler(self.engine.agent_runtime, engine=None)
        self.assertEqual(detached._project_root(), self.root.resolve())

        legacy_runtime = AgentRuntime(job_store=JobStore(self.root / "legacy-data" / "jobs"))
        legacy = _PayloadHandler(legacy_runtime, engine=None)
        self.assertEqual(legacy._project_root(), Path.cwd())
        self.assertNotEqual(legacy._project_root(), legacy_runtime.job_store.jobs_dir.parent.parent)

    def test_model_payload_and_selection_cover_registry_fallbacks(self) -> None:
        handler = _PayloadHandler(self.engine.agent_runtime, engine=None)
        handler.model_registry = None
        self.assertEqual(handler._models_payload()["available"], False)

        profile = SimpleNamespace(provider="ollama", model="llama3", performance_profile="fast")
        fake_registry = SimpleNamespace(
            selection=SimpleNamespace(to_dict=lambda: {"default_backend": "bogus"}),
            aliases=lambda: {"local_default", "cloud_fallback"},
            resolve=lambda alias: profile,
        )
        selection = handler._models_selection_payload(registry=fake_registry)
        self.assertEqual(selection["active"]["alias"], "local_default")
        self.assertEqual(selection["active"]["provider"], "ollama")

    def test_web_and_runtime_helpers_cover_exception_branches(self) -> None:
        with patch.object(self.handler, "_web_runner", side_effect=RuntimeError("disabled")):
            self.assertEqual(self.handler._web_tools_status()["enabled"], False)
            self.assertEqual(self.handler._web_audit_payload()["count"], 0)

        with patch.object(self.engine.agent_runtime, "list_jobs", side_effect=RuntimeError("no jobs")):
            with patch.object(
                self.engine.agent_runtime.workspace_locks,
                "list_locks",
                side_effect=RuntimeError("no locks"),
            ):
                payload = self.handler._active_runtime_work()
        self.assertEqual(payload, {"active_jobs": [], "locks": []})

    def test_reload_engine_and_run_tool_cover_error_paths(self) -> None:
        detached = _PayloadHandler(self.engine.agent_runtime, engine=None)
        self.assertFalse(detached._reload_engine_for(self.root))

        with patch("nexo.core.ChatbotEngine._create_for_project", side_effect=RuntimeError("reload failed")):
            with self.assertRaisesRegex(ValueError, "no se pudo reinicializar el engine"):
                self.handler._reload_engine_for(self.root)

        spec = SimpleNamespace(
            risk_class="UNKNOWN",
            requires_approval=False,
            redaction_policy="strict",
            contract=lambda: {"audit_event_type": "tool_run"},
        )
        tool_registry = MagicMock()
        tool_registry.get.return_value = spec
        tool_registry.execute.side_effect = TypeError("token=secret faltante")
        denied_policy = SimpleNamespace(
            effective_decision=lambda _risk_class: SimpleNamespace(
                confirmation_policy="deny",
                reason="blocked by policy",
                requires_confirmation=False,
            )
        )

        detached.tool_registry = None
        with self.assertRaisesRegex(ValueError, "tool registry no disponible"):
            detached._run_tool("list_dir", {})

        detached.tool_registry = MagicMock()
        detached.tool_registry.get.side_effect = KeyError("missing")
        with self.assertRaisesRegex(ValueError, "tool desconocida"):
            detached._run_tool("missing", {})

        detached.tool_registry = tool_registry
        with patch.object(detached, "_active_risk_policy", return_value=denied_policy):
            denied = detached._run_tool("apply_patch", {})
        self.assertEqual(denied["blocked"], True)

        allow_policy = SimpleNamespace(
            effective_decision=lambda _risk_class: SimpleNamespace(
                confirmation_policy="allow",
                reason="",
                requires_confirmation=False,
            )
        )
        with patch.object(detached, "_active_risk_policy", return_value=allow_policy):
            blocked = detached._run_tool("apply_patch", {"args": {}})
        self.assertEqual(blocked["executed"], False)
        self.assertIn("argumentos invalidos", blocked["reason"])
        # El reason redacta el secreto del mensaje de excepcion (hardening Codex).
        self.assertIn("[REDACTED]", blocked["reason"])
        self.assertNotIn("token=secret", blocked["reason"])

        tool_registry.execute.side_effect = None
        tool_registry.execute.return_value = SimpleNamespace(
            ok=False,
            status="blocked",
            requires_approval=True,
            output="token=secret",
            blocked_reason="blocked token=secret",
            artifacts={
                "pending_patch": {"content": "TOKEN=secret"},
                "note": "token=secret",
            },
        )
        with patch.object(detached, "_active_risk_policy", return_value=allow_policy):
            redacted = detached._run_tool("apply_patch", {"args": {}})
        self.assertEqual(redacted["artifacts"]["pending_patch"], {"redacted": True})
        self.assertEqual(redacted["artifacts"]["note"], "token=[REDACTED]")
        # El reason del run_tool tambien se redacta (hardening Codex; protege el secreto).
        self.assertIn("[REDACTED]", redacted["reason"])
        self.assertNotIn("token=secret", redacted["reason"])


class HttpServerSmallBranchTests(unittest.TestCase):
    def test_loopback_helper_and_legacy_methods(self) -> None:
        self.assertTrue(_is_loopback_host("127.0.0.1"))
        self.assertTrue(_is_loopback_host("::1"))
        self.assertFalse(_is_loopback_host("example.invalid"))
        self.assertTrue(_is_loopback_request_host("127.0.0.1:7654"))
        self.assertTrue(_is_loopback_request_host("localhost.:7654"))
        self.assertTrue(_is_loopback_request_host("[::1]:7654"))
        self.assertFalse(_is_loopback_request_host(""))
        self.assertFalse(_is_loopback_request_host("attacker.example:7654"))
        self.assertFalse(_is_loopback_request_host("user@127.0.0.1:7654"))

        handler = object.__new__(_JobAPIHandler)
        called: list[str] = []
        handler._method_not_allowed = lambda: called.append("405")
        handler.do_HEAD()
        handler.do_PUT()
        handler.do_PATCH()
        handler.do_DELETE()
        handler.do_OPTIONS()
        handler.log_message("ignored %s", "message")
        self.assertEqual(called, ["405", "405", "405", "405", "405"])

    def test_control_post_endpoints_discard_bodies_before_responding(self) -> None:
        calls: list[str] = []
        handler = SimpleNamespace(
            _discard_body=lambda: calls.append("discard"),
            _json=lambda code, payload: calls.append(f"json:{code}:{sorted(payload)}"),
            _benchmark_models=lambda: {"aliases": ["local_cpp"]},
            _test_model_provider=lambda alias: {"alias": alias, "health": {"available": True}},
        )

        self.assertTrue(dispatch_control_post(handler, SimpleNamespace(path="/models/benchmark")))
        self.assertTrue(dispatch_control_post(handler, SimpleNamespace(path="/models/provider/local_cpp/test")))
        self.assertEqual(
            calls,
            [
                "discard",
                "json:200:['aliases']",
                "discard",
                "json:200:['alias', 'health']",
            ],
        )


if __name__ == "__main__":
    unittest.main()
