from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import nexo
from nexo import cli as main


class _Snapshot:
    def __init__(self, payload: dict[str, object]) -> None:
        self._payload = payload

    def to_dict(self) -> dict[str, object]:
        return dict(self._payload)


class MainCliTests(unittest.TestCase):
    def _run_cli(self, argv: list[str]) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            with self.assertRaises(SystemExit) as raised:
                main.main(argv)
        return int(raised.exception.code or 0), output.getvalue()

    def test_help_aliases_exit_without_repl(self) -> None:
        for alias in ("--help", "-h", "help"):
            with self.subTest(alias=alias):
                code, output = self._run_cli([alias])

                self.assertEqual(code, 0)
                self.assertIn("Nexo CLI", output)
                self.assertIn("nexo [comando] [opciones]", output)
                self.assertIn("doctor", output)
                self.assertIn("product-check", output)
                self.assertIn("license", output)
                self.assertIn("activation", output)
                self.assertIn("bridge", output)

    def test_version_aliases_exit_without_repl(self) -> None:
        for alias in ("--version", "-V", "version"):
            with self.subTest(alias=alias):
                code, output = self._run_cli([alias])

                self.assertEqual(code, 0)
                self.assertIn(f"nexo-agent {nexo.__version__}", output)

    def test_skills_cli_exposes_builtin_catalog_as_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            code, output = self._run_cli(["skills", "list", "--workspace", temp, "--json"])

        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertEqual(payload["schema"], "nexo.skill_catalog")
        self.assertEqual(len(payload["entries"]), 9)
        self.assertTrue(all(entry["source"] == "builtin" for entry in payload["entries"]))

    def test_help_and_version_reject_trailing_arguments(self) -> None:
        for args in (["--help", "doctor"], ["--version", "extra"]):
            with self.subTest(args=args):
                code, output = self._run_cli(args)
                self.assertEqual(code, 2)
                self.assertIn("no acepta argumentos adicionales", output)

    def test_unknown_command_is_usage_error_before_app_start(self) -> None:
        with patch.object(main, "_create_cli_engine", side_effect=AssertionError("engine must not start")):
            code, output = self._run_cli(["dcotor"])
        self.assertEqual(code, 2)
        self.assertIn("Comando desconocido: dcotor", output)

    def test_cli_writes_utf8_when_stdout_is_an_ansi_pipe(self) -> None:
        # En Windows un stdout redirigido usa cp1252: sin forzar UTF-8, '✓'
        # reventaria con UnicodeEncodeError y las salidas --json no serian UTF-8.
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        stderr = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        with patch.object(main.sys, "stdout", stdout), patch.object(main.sys, "stderr", stderr):
            with self.assertRaises(SystemExit) as raised:
                main.main(["zzñ✓"])
            stdout.flush()

        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(stdout.encoding, "utf-8")
        self.assertEqual(stderr.encoding, "utf-8")
        self.assertIn("Comando desconocido: zzñ✓".encode(), stdout.buffer.getvalue())

    def test_doctor_rejects_unknown_option_before_running_checks(self) -> None:
        with patch.object(main, "_build_doctor_runner", side_effect=AssertionError("doctor must not run")):
            code, output = self._run_cli(["doctor", "--jsno"])
        self.assertEqual(code, 2)
        self.assertIn("Opcion no reconocida", output)

    def test_status_returns_json_without_reconcile_side_effect(self) -> None:
        from nexo.core import ChatbotEngine

        snapshot = {"active_job_id": "", "can_continue": False, "conversation_id": None, "workspace": None}
        with (
            patch.object(main, "read_status", return_value=(snapshot, {})) as read,
            patch.object(ChatbotEngine, "create_readonly", side_effect=AssertionError("status built an engine")),
            patch.object(ChatbotEngine, "create", side_effect=AssertionError("status built an engine")),
        ):
            code, output = self._run_cli(["status", "--json"])

        read.assert_called_once_with(include_model=False)
        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertEqual(payload["active_job_id"], "")
        self.assertFalse(payload["can_continue"])
        self.assertEqual(payload["dashboard_url_hint"], "http://127.0.0.1:7654/dashboard")
        self.assertEqual(payload["dashboard_url_hint_status"], "unverified")
        self.assertIn("--http-port 7654", payload["dashboard_url_hint_note"])
        # Sin conversacion ni proyecto conocidos, la identidad se declara vacia (forma estable).
        self.assertIsNone(payload["conversation_id"])
        self.assertIsNone(payload["workspace"])

    def test_status_json_declares_the_conversation_it_describes(self) -> None:
        # NEXO-sv7.4: el estado dice QUE conversacion y carpeta describe.
        snapshot = {"active_job_id": "", "conversation_id": "cli-default", "workspace": str(Path("/datos/scratch"))}
        with patch.object(main, "read_status", return_value=(snapshot, {})):
            code, output = self._run_cli(["status", "--json"])

        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertEqual(payload["conversation_id"], "cli-default")
        self.assertEqual(payload["workspace"], str(Path("/datos/scratch")))

    def test_status_default_renders_human_text(self) -> None:
        snapshot = {
            "active_job_id": "job-123",
            "active_objective": "Revisar patch",
            "active_status": "running",
            "active_phase": "execute",
            "progress_percent": 40,
            "running_count": 1,
            "queued_count": 0,
            "blocked_count": 0,
            "completed_count": 2,
            "pending_approvals_count": 1,
            "can_continue": True,
        }
        with patch.object(main, "read_status", return_value=(snapshot, {})) as read:
            code, output = self._run_cli(["status"])

        read.assert_called_once_with(include_model=True)
        self.assertEqual(code, 0)
        self.assertIn("Nexo Status", output)
        self.assertIn("Misiones", output)
        self.assertIn("completadas=2", output)
        self.assertIn("pendientes=1", output)
        self.assertIn("objetivo: Revisar patch", output)
        self.assertIn("progreso=40%", output)
        self.assertIn("Dashboard: http://127.0.0.1:7654/dashboard (unverified)", output)

    def test_create_readonly_does_not_refresh_project_inventory(self) -> None:
        # PJM#0260: `nexo status` es solo-consulta; construir su engine no debe
        # recorrer ni persistir el repo (antes: >20s en repo Nexo). Se ejerce
        # el create_readonly() real sobre un workspace temporal y se espia
        # ProjectInventory.refresh: con el codigo actual se llamaria
        # (refresh_inventory=True por defecto) y tras el arreglo no.
        import nexo.engine_creation
        from nexo.config import Settings
        from nexo.core import ChatbotEngine
        from nexo.inventory import ProjectInventory

        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            refreshed: list[ProjectInventory] = []
            real_refresh = ProjectInventory.refresh

            def _spy(self: ProjectInventory, *args: object, **kwargs: object):
                refreshed.append(self)
                return real_refresh(self, *args, **kwargs)

            with (
                patch.object(nexo.engine_creation, "Settings", lambda: Settings(workspace_path=workspace)),
                patch.object(ProjectInventory, "refresh", _spy),
            ):
                # data_root aislado: no debe leer la conversacion cli-default real del usuario.
                engine = ChatbotEngine.create_readonly(data_root=workspace / "datos-aislados")

        self.assertIsNotNone(engine)
        self.assertEqual(refreshed, [])

    def test_license_status_json_is_read_only(self) -> None:
        service = unittest.mock.MagicMock()
        service.status.return_value = _Snapshot(
            {
                "status": "free",
                "effective_edition": "free",
                "source": "default_free",
                "entitlements": {"features": {"cli": True}, "limits": {}},
                "messages": [],
            }
        )
        with patch.object(main, "default_license_service", return_value=service):
            code, output = self._run_cli(["license", "status", "--json"])

        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertEqual(payload["effective_edition"], "free")
        service.status.assert_called_once()

    def test_license_rejects_unknown_option_and_extra_positionals(self) -> None:
        with patch.object(main, "default_license_service", side_effect=AssertionError("service must not start")):
            for args in (["license", "status", "--jsno"], ["license", "status", "extra"]):
                with self.subTest(args=args):
                    code, output = self._run_cli(args)
                    self.assertEqual(code, 2)
                    self.assertIn("nexo license", output)

    def test_license_import_missing_path_is_usage_error(self) -> None:
        code, output = self._run_cli(["license", "import"])

        self.assertEqual(code, 2)
        self.assertIn("nexo license import", output)

    def test_license_activation_json(self) -> None:
        service = unittest.mock.MagicMock()
        service.activation_request.return_value = {
            "schema": "nexo.activation_request",
            "version": "1.0",
            "installation_id_sha256": "b" * 64,
            "binding_field": "installation_id_sha256",
        }
        with patch.object(main, "default_license_service", return_value=service):
            code, output = self._run_cli(["license", "activation", "--json"])

        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertEqual(payload["installation_id_sha256"], "b" * 64)
        service.activation_request.assert_called_once()

    def test_license_clear_requires_confirmation_token(self) -> None:
        service = unittest.mock.MagicMock()
        service.clear_license.side_effect = ValueError("confirmacion requerida: CONFIRM-CLEAR-LICENSE")
        with patch.object(main, "default_license_service", return_value=service):
            code, output = self._run_cli(["license", "clear"])

        self.assertEqual(code, 1)
        self.assertIn("CONFIRM-CLEAR-LICENSE", output)
        service.clear_license.assert_called_once_with("")

    def test_beta_check_cli_json_uses_report_exit_code(self) -> None:
        class FakeDoctorRunner:
            def run(self) -> object:
                return object()

        class FakeBetaReport:
            def to_dict(self) -> dict[str, object]:
                return {"name": "fake.beta", "status": "PASS"}

            def render_markdown(self) -> str:
                return "# fake beta\n"

            def exit_code_for(self, *, strict: bool = False) -> int:
                return 7 if strict else 0

        with patch.object(main, "_build_doctor_runner", return_value=FakeDoctorRunner()):
            with patch("nexo.beta_readiness.run_beta_check", return_value=FakeBetaReport()) as run_beta_check:
                code, output = self._run_cli(["beta-check", "--json", "--strict", "--out", ".test_tmp/beta-cli"])

        self.assertEqual(code, 7)
        payload = json.loads(output)
        self.assertEqual(payload["name"], "fake.beta")
        self.assertEqual(payload["status"], "PASS")
        self.assertIs(run_beta_check.call_args.kwargs["strict_exit_code"], True)
        self.assertTrue(
            str(run_beta_check.call_args.kwargs["out_dir"]).replace("\\", "/").endswith(".test_tmp/beta-cli")
        )

    def test_product_check_cli_json_uses_product_report(self) -> None:
        class FakeDoctorRunner:
            def run(self) -> object:
                return object()

        class FakeProductReport:
            def to_dict(self) -> dict[str, object]:
                return {"name": "nexo.product_check", "status": "PASS"}

            def render_markdown(self) -> str:
                return "# Nexo Product Check\n"

            def exit_code_for(self, *, strict: bool = False) -> int:
                return 0

        with patch.object(main, "_build_doctor_runner", return_value=FakeDoctorRunner()):
            with patch("nexo.beta_readiness.run_product_check", return_value=FakeProductReport()) as run_product_check:
                code, output = self._run_cli(["product-check", "--json", "--strict", "--out", ".test_tmp/product-cli"])

        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertEqual(payload["name"], "nexo.product_check")
        self.assertIs(run_product_check.call_args.kwargs["strict_exit_code"], True)
        self.assertTrue(
            str(run_product_check.call_args.kwargs["out_dir"]).replace("\\", "/").endswith(".test_tmp/product-cli")
        )

    def test_product_check_cli_json_is_strict_by_default(self) -> None:
        class FakeDoctorRunner:
            def run(self) -> object:
                return object()

        class FakeProductReport:
            def to_dict(self) -> dict[str, object]:
                return {"name": "nexo.product_check", "status": "WARN"}

            def render_markdown(self) -> str:
                return "# Nexo Product Check\n"

            def exit_code_for(self, *, strict: bool = False) -> int:
                return 7 if strict else 0

        with patch.object(main, "_build_doctor_runner", return_value=FakeDoctorRunner()):
            with patch("nexo.beta_readiness.run_product_check", return_value=FakeProductReport()):
                code, output = self._run_cli(["product-check", "--json"])

        self.assertEqual(code, 7)
        payload = json.loads(output)
        self.assertEqual(payload["name"], "nexo.product_check")

    def test_product_check_cli_separates_workspace_and_nexo_root(self) -> None:
        class FakeSettings:
            workspace_path = Path(".test_tmp/user-workspace")
            data_dir_name = ".chatbot_data"
            ollama_base_url = "http://127.0.0.1:11434"
            ollama_model = "llama3"

        class FakeDoctorRunner:
            def run(self) -> object:
                return object()

        class FakeProductReport:
            def to_dict(self) -> dict[str, object]:
                return {"name": "nexo.product_check", "status": "PASS"}

            def render_markdown(self) -> str:
                return "# Nexo Product Check\n"

            def exit_code_for(self, *, strict: bool = False) -> int:
                return 0

        distribution_root = Path("C:/nexo/source").resolve()
        with (
            patch.object(main, "Settings", return_value=FakeSettings()),
            patch.object(main, "_build_doctor_runner", return_value=FakeDoctorRunner()),
            patch("nexo.beta_readiness.nexo_distribution_root", return_value=distribution_root),
            patch("nexo.beta_readiness.run_product_check", return_value=FakeProductReport()) as run_product_check,
        ):
            code, output = self._run_cli(["product-check", "--json"])

        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertEqual(payload["name"], "nexo.product_check")
        kwargs = run_product_check.call_args.kwargs
        self.assertEqual(kwargs["project_root"], FakeSettings.workspace_path.resolve())
        self.assertEqual(kwargs["nexo_root"], distribution_root)
        self.assertNotEqual(kwargs["project_root"], kwargs["nexo_root"])

    def test_product_check_rejects_missing_out_value(self) -> None:
        with patch.object(main, "_build_doctor_runner", side_effect=AssertionError("doctor must not run")):
            code, output = self._run_cli(["product-check", "--out", "--json"])
        self.assertEqual(code, 2)
        self.assertIn("--out requiere un valor", output)

    def test_demo_cli_json_passes_decision(self) -> None:
        class FakeDemoReport:
            def to_dict(self) -> dict[str, object]:
                return {"name": "fake.demo", "status": "PASS", "decision": "reject"}

            def render_markdown(self) -> str:
                return "# fake demo\n"

        with patch("nexo.beta_readiness.run_demo", return_value=FakeDemoReport()) as run_demo:
            code, output = self._run_cli(["demo", "--json", "--decision", "reject", "--out", ".test_tmp/demo-cli"])

        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertEqual(payload["name"], "fake.demo")
        self.assertEqual(payload["decision"], "reject")
        self.assertEqual(run_demo.call_args.kwargs["decision"], "reject")

    def test_demo_cli_invalid_decision_is_usage_error(self) -> None:
        with patch("nexo.beta_readiness.run_demo", side_effect=ValueError("decision debe ser approve o reject")):
            code, output = self._run_cli(["demo", "--decision", "maybe"])

        self.assertEqual(code, 2)
        self.assertIn("approve|reject", output)

    def test_demo_cli_invalid_decision_json_is_machine_readable(self) -> None:
        with patch("nexo.beta_readiness.run_demo", side_effect=ValueError("decision debe ser approve o reject")):
            code, output = self._run_cli(["demo", "--json", "--decision", "maybe"])

        self.assertEqual(code, 2)
        payload = json.loads(output)
        self.assertIn("approve|reject", payload["error"])

    def test_init_cli_dispatch_creates_nexo_file(self) -> None:
        with patch.object(main, "create_nexo_instructions", return_value=Path("NEXO.md")) as create:
            code, output = self._run_cli(["init"])

        self.assertEqual(code, 0)
        self.assertIn("NEXO.md creado", output)
        create.assert_called_once()

    def test_run_allows_separated_daemon_option_values(self) -> None:
        calls: list[str] = []

        class FakeSettings:
            bot_name = "Nexo"

        class FakeEngine:
            settings = FakeSettings()
            agent_runtime = object()

        class FakeServer:
            def shutdown(self) -> None:
                calls.append("shutdown")

            def server_close(self) -> None:
                calls.append("server_close")

        with (
            patch.object(main, "_create_cli_engine", return_value=FakeEngine()),
            patch.object(main, "_start_daemon_thread") as start_daemon,
            patch.object(main, "_run_headless_wait", side_effect=lambda *_: calls.append("headless")),
            patch("nexo.http_server.generate_ephemeral_token", return_value="token"),
            patch("nexo.http_server.start_server", return_value=FakeServer()) as start_server,
            patch("nexo.commands.proc_commands.stop_all_managers", return_value=0),
        ):
            main.main(["run", "--daemon", "--tick-interval", "10", "--http-port", "8765"])

        self.assertEqual(calls, ["headless", "shutdown", "server_close"])
        self.assertEqual(start_daemon.call_args.args[1], 10)
        self.assertEqual(start_server.call_args.kwargs["port"], 8765)

    def test_run_rejects_missing_http_port_value_before_daemon(self) -> None:
        with patch.object(main, "_create_cli_engine", side_effect=AssertionError("engine must not start")):
            code, output = self._run_cli(["run", "--http-port", "--daemon"])

        self.assertEqual(code, 2)
        self.assertIn("--http-port requiere un valor", output)
        self.assertIn("--daemon", output)
        self.assertIn("Uso: nexo run", output)

    def test_run_rejects_missing_tick_interval_value_before_next_option(self) -> None:
        with patch.object(main, "_create_cli_engine", side_effect=AssertionError("engine must not start")):
            code, output = self._run_cli(["run", "--tick-interval", "--http-port", "8765"])

        self.assertEqual(code, 2)
        self.assertIn("--tick-interval requiere un valor", output)
        self.assertIn("--http-port", output)
        self.assertIn("Uso: nexo run", output)

    def test_run_rejects_out_of_range_http_ports_before_startup(self) -> None:
        for value in ("-1", "65536"):
            with self.subTest(value=value):
                with patch.object(main, "_create_cli_engine", side_effect=AssertionError("engine must not start")):
                    code, output = self._run_cli(["run", "--http-port", value])

                self.assertEqual(code, 2)
                self.assertIn("--http-port debe estar entre 0 y 65535", output)
                self.assertIn(value, output)
                self.assertIn("Uso: nexo run", output)

    def test_run_rejects_trailing_positional_args(self) -> None:
        # P5: "nexo run doctor" lanzaba el REPL descartando "doctor" en
        # silencio; ahora falla explicito con el uso correcto.
        code, output = self._run_cli(["run", "doctor"])

        self.assertEqual(code, 2)
        self.assertIn("no acepta argumentos posicionales", output)
        self.assertIn("doctor", output)

    def test_run_rejects_unknown_option(self) -> None:
        code, output = self._run_cli(["run", "--deamon"])
        self.assertEqual(code, 2)
        self.assertIn("Opcion no reconocida", output)

    def test_ui_rejects_trailing_arguments(self) -> None:
        with patch("nexo.terminal_face.run_terminal_face", side_effect=AssertionError("UI must not start")):
            code, output = self._run_cli(["ui", "doctor"])
        self.assertEqual(code, 2)
        self.assertIn("nexo ui no acepta argumentos", output)

    def test_ui_help_documents_s16_flags(self) -> None:
        with patch("nexo.terminal_face.run_terminal_face", side_effect=AssertionError("UI must not start")):
            code, output = self._run_cli(["ui", "--help"])
        self.assertEqual(code, 0)
        for flag in ("--continue", "--new", "--conversation", "--demo"):
            self.assertIn(flag, output)

    def test_ui_forwards_new_and_conversation(self) -> None:
        with patch("nexo.terminal_face.run_terminal_face", return_value=0) as launch:
            code_new, _ = self._run_cli(["ui", "--new"])
            code_conv, _ = self._run_cli(["ui", "--conversation", "conv-42"])
            code_bare, _ = self._run_cli(["ui"])
        self.assertEqual((code_new, code_conv, code_bare), (0, 0, 0))
        self.assertEqual(launch.call_args_list[0].kwargs, {"new": True})
        self.assertEqual(launch.call_args_list[1].kwargs, {"conversation": "conv-42"})
        self.assertEqual(launch.call_args_list[2].args, ())
        self.assertEqual(launch.call_args_list[2].kwargs, {})

    def test_ui_demo_sets_and_restores_nexo_tui_demo_env(self) -> None:
        import os

        observed: list[str | None] = []

        def fake_launch(**_kwargs: object) -> int:
            observed.append(os.environ.get("NEXO_TUI_DEMO"))
            return 0

        with (
            patch.dict(os.environ, {}, clear=False),
            patch("nexo.terminal_face.run_terminal_face", side_effect=fake_launch),
        ):
            os.environ.pop("NEXO_TUI_DEMO", None)
            code, _ = self._run_cli(["ui", "--demo"])
            self.assertEqual(code, 0)
            self.assertEqual(observed, ["1"])
            self.assertNotIn("NEXO_TUI_DEMO", os.environ)

    def test_ui_continue_picks_last_terminal_or_catalog_conversation(self) -> None:
        from nexo.conversation_catalog import ConversationCatalog
        from nexo.conversation_scope import ConversationScopeStore
        from nexo.terminal.lifecycle import TerminalLifecycleAdapter

        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp)
            catalog = ConversationCatalog(ConversationScopeStore(data_root))
            first = catalog.create("conv-first", title="Primera")
            second = catalog.create("conv-second", title="Segunda")
            adapter = TerminalLifecycleAdapter(catalog, data_root / "terminal")
            adapter.activate(first.conversation_id)
            self.assertNotEqual(first.conversation_id, second.conversation_id)

            with (
                patch("nexo.platform_paths.default_nexo_data_dir", return_value=data_root),
                patch("nexo.terminal_face.run_terminal_face", return_value=0) as launch,
            ):
                code, _ = self._run_cli(["ui", "--continue"])
            self.assertEqual(code, 0)
            launch.assert_called_once_with(conversation=first.conversation_id)

    def test_ui_continue_without_conversations_fails_with_code_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp)
            with (
                patch("nexo.platform_paths.default_nexo_data_dir", return_value=data_root),
                patch("nexo.terminal_face.run_terminal_face", side_effect=AssertionError("UI must not start")),
            ):
                code, output = self._run_cli(["ui", "--continue"])
            self.assertEqual(code, 2)
            self.assertIn("--new", output)

    def test_ui_rejects_contradictory_invalid_and_retired_flags(self) -> None:
        bad_invocations = [
            ["ui", "--new", "--continue"],
            ["ui", "--new", "--conversation", "conv-1"],
            ["ui", "--continue", "--conversation", "conv-1"],
            ["ui", "--demo", "--new"],
            ["ui", "--demo", "--continue"],
            ["ui", "--demo", "--conversation", "conv-1"],
            ["ui", "--conversation"],
            ["ui", "--conversation", "../escape"],
            ["ui", "--unknown"],
            ["ui", "--resume"],
            ["ui", "--classic"],
        ]
        with patch("nexo.terminal_face.run_terminal_face", side_effect=AssertionError("UI must not start")):
            for argv in bad_invocations:
                with self.subTest(argv=argv):
                    code, output = self._run_cli(argv)
                    self.assertEqual(code, 2)
                    self.assertTrue(output.strip())

    def test_bridge_dispatch_forwards_machine_facing_args(self) -> None:
        with patch("nexo.bridge.run_stdio_bridge", return_value=0) as run_bridge:
            code, output = self._run_cli(["bridge", "--workspace", "."])
        self.assertEqual(code, 0)
        self.assertEqual(output, "")
        run_bridge.assert_called_once_with(["--workspace", "."])

    def test_http_port_zero_reports_kernel_assigned_port(self) -> None:
        class FakeSettings:
            bot_name = "Nexo"

        class FakeEngine:
            settings = FakeSettings()
            agent_runtime = object()

        class FakeServer:
            server_address = ("127.0.0.1", 54321)

            def shutdown(self) -> None:
                pass

            def server_close(self) -> None:
                pass

        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            patch.object(main, "_create_cli_engine", return_value=FakeEngine()),
            patch.object(main, "_run_headless_wait"),
            patch("nexo.http_server.generate_ephemeral_token", return_value="token"),
            patch("nexo.http_server.start_server", return_value=FakeServer()),
            patch("nexo.commands.proc_commands.stop_all_managers", return_value=0),
        ):
            main.main(["run", "--http-port", "0"])

        rendered = output.getvalue()
        self.assertIn("127.0.0.1:54321", rendered)
        self.assertNotIn("127.0.0.1:0", rendered)

    def test_run_rejects_trailing_positional_after_option_value(self) -> None:
        code, output = self._run_cli(["run", "--http-port", "8765", "doctor"])

        self.assertEqual(code, 2)
        self.assertIn("no acepta argumentos posicionales", output)
        self.assertIn("doctor", output)

    def test_skills_rejects_unknown_flag_when_workspace_is_given(self) -> None:
        # Regresion: con --workspace presente, cualquier otra opcion desconocida
        # se aceptaba en silencio (la validacion solo miraba si habia --workspace).
        with tempfile.TemporaryDirectory() as tmp:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = main._run_skills_cli(["list", "--workspace", tmp, "--bogus"])
        self.assertEqual(code, 2)
        self.assertIn("Opcion no reconocida para nexo skills: --bogus", output.getvalue())


if __name__ == "__main__":
    unittest.main()
