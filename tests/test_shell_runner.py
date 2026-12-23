from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.execution_isolation import ExecutionIsolation
from nexo.shell_runner import SafeShellRunner


class ShellRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"shell-runner-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        scripts = self.root / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        (scripts / "check.py").write_text("print('ok')\n", encoding="utf-8")
        (scripts / "mi prueba.py").write_text("print('ok')\n", encoding="utf-8")
        (self.root / "tests").mkdir(parents=True, exist_ok=True)
        (self.root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (self.root / "Makefile").write_text("all:\n\techo build\n", encoding="utf-8")
        self.runner = SafeShellRunner(self.root, timeout_seconds=5, isolation=ExecutionIsolation())

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_allow_read_only_git_commands(self) -> None:
        self.assertFalse(self.runner.prepare_command("git status").requires_confirmation)
        self.assertFalse(self.runner.prepare_command("git diff").requires_confirmation)
        self.assertFalse(self.runner.prepare_command("git log --oneline").requires_confirmation)

    def test_allow_python_script_inside_project(self) -> None:
        action = self.runner.prepare_command("python scripts/check.py")

        self.assertTrue(action.requires_confirmation)
        self.assertEqual(Path(action.argv[1]), (self.root / "scripts" / "check.py"))

    def test_allow_internal_test_action(self) -> None:
        action = self.runner.prepare_internal_test_action()

        self.assertIsNotNone(action)
        self.assertEqual(action.argv[1:], ["-m", "pytest", "-q"])

    # ------------------------------------------------------------------ #
    # P0-1: prepare_test_command NUNCA relaja la decision de riesgo real.   #
    # ------------------------------------------------------------------ #

    def test_prepare_test_command_preserves_arbitrary_script_classification(self) -> None:
        # Regresion P0-1: un script arbitrario del proyecto via run_tests NO
        # debe degradarse a SANDBOX auto-aprobado. Conserva su clase real y
        # exige confirmacion.
        action = self.runner.prepare_test_command("python scripts/check.py")

        self.assertEqual(action.origin, "agent")
        self.assertNotEqual(action.risk_class, "SANDBOX")
        self.assertNotEqual(action.risk_class, "TEST_EXECUTION")
        self.assertTrue(action.requires_confirmation)
        self.assertEqual(Path(action.argv[1]), self.root / "scripts" / "check.py")

    def test_prepare_test_command_does_not_auto_approve_git_push(self) -> None:
        action = self.runner.prepare_test_command("git push")
        self.assertTrue(action.requires_confirmation)
        self.assertEqual(action.risk_class, "SHELL_GIT_WRITE")
        self.assertEqual(action.confirmation_policy, "confirm_strict")

    def test_prepare_test_command_does_not_auto_approve_pip_install(self) -> None:
        action = self.runner.prepare_test_command("pip install .")
        self.assertTrue(action.requires_confirmation)
        self.assertEqual(action.risk_class, "SHELL_BUILD_TOOL")
        self.assertEqual(action.confirmation_policy, "confirm_strict")

    def test_prepare_test_command_does_not_auto_approve_npm_run_test(self) -> None:
        action = self.runner.prepare_test_command("npm run test")
        self.assertTrue(action.requires_confirmation)
        self.assertEqual(action.risk_class, "SHELL_BUILD_TOOL")
        self.assertEqual(action.confirmation_policy, "confirm_strict")

    def test_prepare_test_command_does_not_auto_approve_make_all(self) -> None:
        action = self.runner.prepare_test_command("make all")
        self.assertTrue(action.requires_confirmation)
        self.assertEqual(action.risk_class, "SHELL_BUILD_TOOL")
        self.assertEqual(action.confirmation_policy, "confirm_strict")

    def test_prepare_test_command_allows_recognized_pytest_profile(self) -> None:
        action = self.runner.prepare_test_command("python -m pytest -q tests")
        self.assertEqual(action.origin, "agent")
        self.assertEqual(action.risk_class, "TEST_EXECUTION")
        self.assertFalse(action.requires_confirmation)
        self.assertEqual(action.argv[1:], ["-m", "pytest", "-q", "tests"])

    def test_prepare_test_command_allows_recognized_unittest_profile(self) -> None:
        action = self.runner.prepare_test_command("python -m unittest -v")
        self.assertEqual(action.risk_class, "TEST_EXECUTION")
        self.assertFalse(action.requires_confirmation)
        self.assertEqual(action.argv[1:3], ["-m", "unittest"])

    def test_prepare_test_command_test_profile_target_outside_project_blocked(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_test_command("python -m pytest ..\\outside")

    def test_prepare_test_command_rejects_shell_operators(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_test_command("python -m pytest && git push")

    def test_execute_fails_closed_on_fabricated_auto_approval(self) -> None:
        # Defensa en profundidad: aunque alguien construya una accion
        # auto-aprobada con argv riesgoso, execute() la re-clasifica y bloquea
        # ANTES de lanzar el subproceso.
        from nexo.shell_runner import PendingAction

        fabricated = PendingAction(
            description="downgrade",
            argv=["git", "push"],
            cwd=str(self.root),
            requires_confirmation=False,
            origin="agent",
            risk_class="TEST_EXECUTION",
        )
        with self.assertRaises(ValueError):
            self.runner.execute(fabricated)

    def test_agent_origin_execution_sanitizes_secret_env(self) -> None:
        import os

        from nexo.shell_runner import PendingAction

        os.environ["NEXO_TEST_FAKE_API_TOKEN"] = "super-secret"
        try:
            action = PendingAction(
                description="probe",
                argv=["python", "--version"],
                cwd=str(self.root),
                requires_confirmation=False,
                origin="agent",
            )
            env = self.runner._resolve_subprocess_env(action)
            self.assertIsInstance(env, dict)
            assert env is not None
            self.assertNotIn("NEXO_TEST_FAKE_API_TOKEN", env)
            # El entorno minimo conserva claves operativas no sensibles.
            self.assertTrue(any(key.upper() == "PATH" for key in env))
        finally:
            os.environ.pop("NEXO_TEST_FAKE_API_TOKEN", None)

    def test_agent_test_execution_does_not_leak_secret_env_to_process(self) -> None:
        # Prueba real: un pytest ejecutado por la ruta del agente NO debe ver
        # variables de entorno que parecen secretos. El probe pasa (returncode 0)
        # solo si el secreto esta ausente en el proceso hijo.
        import os

        os.environ["NEXO_LEAK_CHECK_API_TOKEN"] = "leaked-value"
        (self.root / "test_secret_probe.py").write_text(
            "import os\n\n\ndef test_no_secret():\n    assert 'NEXO_LEAK_CHECK_API_TOKEN' not in os.environ\n",
            encoding="utf-8",
        )
        try:
            action = self.runner.prepare_test_command("python -m pytest -q test_secret_probe.py")
            self.assertEqual(action.risk_class, "TEST_EXECUTION")
            result = self.runner.execute(action)
            self.assertEqual(result.returncode, 0, msg=f"{result.stdout}\n{result.stderr}")
        finally:
            os.environ.pop("NEXO_LEAK_CHECK_API_TOKEN", None)

    def test_block_chain_with_double_ampersand(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("git status && del file")

    def test_block_chain_with_single_ampersand(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("git status & whoami")

    def test_block_backtick_injection(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("git status ` whoami")

    def test_block_pipe_to_powershell(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("git status | powershell -Command Get-Date")

    def test_block_script_outside_project(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("python ..\\outside.py")

    def test_block_python_inline_code(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("python -c \"import os; os.system('dir')\"")

    def test_block_network_commands(self) -> None:
        for command in (
            "curl http://example.com",
            "wget http://example.com",
            "Invoke-WebRequest http://example.com",
        ):
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    self.runner.prepare_command(command)

    def test_block_redirections_and_caret(self) -> None:
        for command in (
            "git status > out.txt",
            "git status ; git log",
            "git status ^& whoami",
        ):
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    self.runner.prepare_command(command)

    def test_block_path_argument_outside_project(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("python scripts/check.py ..\\outside.txt")

    def test_quoted_script_path_with_spaces_is_unquoted_in_argv(self) -> None:
        action = self.runner.prepare_command('python "scripts/mi prueba.py" "arg con espacio"')

        self.assertEqual(Path(action.argv[1]), self.root / "scripts" / "mi prueba.py")
        self.assertEqual(action.argv[2], "arg con espacio")
        self.assertNotIn('"', action.argv[1])

    def test_single_quoted_path_argument_preserves_spaces(self) -> None:
        action = self.runner.prepare_command("python 'scripts/mi prueba.py' 'valor con espacio'")

        self.assertEqual(Path(action.argv[1]), self.root / "scripts" / "mi prueba.py")
        self.assertEqual(action.argv[2], "valor con espacio")

    def test_mixed_separator_traversal_is_blocked(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command(r"python scripts/check.py subdir/..\..\outside.txt")


if __name__ == "__main__":
    unittest.main()
