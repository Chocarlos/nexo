from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from nexo.shell_runner import FORBIDDEN_SEGMENTS, PendingAction, SafeShellRunner

EXPECTED_FORBIDDEN_SEGMENTS = ("&&", "||", "&", ";", "|", ">", ">>", "<", "^", "%", "`", "$(", "${")


class ShellRunnerSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"shell-security-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir()
        (self.root / "Makefile").write_text("default:\n\t@echo ok\n", encoding="utf-8")
        (self.root / "README.md").write_text("docs\n", encoding="utf-8")
        scripts = self.root / "scripts"
        scripts.mkdir()
        (scripts / "check.py").write_text("print('ok')\n", encoding="utf-8")
        for script_name in ("dashboard.py", "model.py", "guard.py", "record.py", "transform.py"):
            (self.root / script_name).write_text("print('ok')\n", encoding="utf-8")
            (scripts / script_name).write_text("print('ok')\n", encoding="utf-8")
        for script_name in ("task.ps1", "task.bat", "task.cmd"):
            (scripts / script_name).write_text("echo unsafe\n", encoding="utf-8")
        self.runner = SafeShellRunner(self.root, timeout_seconds=5)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_npm_script_requires_strict_confirmation(self) -> None:
        # run/test/build/start ejecutan scripts arbitrarios del package.json.
        for command, token in (
            ("npm run build", "npm run"),
            ("npm start", "npm start"),
            ("npm test", "npm test"),
        ):
            with self.subTest(command=command):
                pending = self.runner.prepare_command(command)
                self.assertEqual(pending.confirmation_policy, "confirm_strict")
                self.assertEqual(pending.confirmation_token, token)

    def test_make_target_requires_strict_confirmation(self) -> None:
        pending = self.runner.prepare_command("make build")
        self.assertEqual(pending.confirmation_policy, "confirm_strict")
        self.assertEqual(pending.confirmation_token, "make")

    def test_npm_install_strict_and_list_read_only_unchanged(self) -> None:
        # No-regresion: install sigue strict; list sigue read-only (auto).
        self.assertEqual(self.runner.prepare_command("npm install").confirmation_policy, "confirm_strict")
        self.assertFalse(self.runner.prepare_command("npm list").requires_confirmation)

    def test_blocks_powershell_subexpression(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("python scripts/check.py $(whoami)")

    def test_blocks_dangerous_network_and_system_commands(self) -> None:
        for command in (
            "curl http://example.com",
            "wget http://example.com",
            "Invoke-WebRequest http://example.com",
            "iwr http://example.com",
            "irm http://example.com",
            "Start-Process calc",
            "Remove-Item app.py",
            "del app.py",
            "rmdir temp",
            "Format-Volume C",
        ):
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    self.runner.prepare_command(command)

    def test_blocks_python_script_path_arguments_outside_project(self) -> None:
        for command in (
            "python scripts/check.py ../outside.txt",
            r"python scripts/check.py ..\outside.txt",
            r"python scripts/check.py dir/..\..\outside.txt",
            r"python scripts/check.py --output=..\outside.txt",
            r"python scripts/check.py --path=..\outside.txt",
            r"python scripts/check.py --path ..\outside.txt",
            "python scripts/check.py C:outside.txt",
            "python scripts/check.py --url=http://example.com/file.txt",
        ):
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    self.runner.prepare_command(command)

    def test_safe_commands_remain_allowed(self) -> None:
        self.assertFalse(self.runner.prepare_command("git status").requires_confirmation)
        self.assertFalse(self.runner.prepare_command("git log").requires_confirmation)
        self.assertFalse(self.runner.prepare_command("ollama list").requires_confirmation)
        python_action = self.runner.prepare_command("python scripts/check.py")
        self.assertTrue(python_action.requires_confirmation)

    def test_additional_allowed_command_modes_remain_classified(self) -> None:
        self.assertFalse(self.runner.prepare_command("python --version").requires_confirmation)
        self.assertTrue(self.runner.prepare_command("git add README.md").requires_confirmation)
        self.assertTrue(self.runner.prepare_command("pip download samplepkg").requires_confirmation)
        self.assertFalse(self.runner.prepare_command("npm list").requires_confirmation)
        self.assertTrue(self.runner.prepare_command("npm install").requires_confirmation)
        self.assertTrue(self.runner.prepare_command("npm start").requires_confirmation)
        self.assertTrue(self.runner.prepare_command("make target").requires_confirmation)
        self.assertTrue(self.runner.prepare_command("make target VAR=value").requires_confirmation)
        self.assertTrue(self.runner.prepare_command("python scripts/check.py --unused value").requires_confirmation)
        self.assertTrue(self.runner.prepare_command("python scripts/check.py --empty= ''").requires_confirmation)
        self.assertTrue(self.runner.prepare_command("python scripts/check.py --").requires_confirmation)

    def test_malformed_or_unsupported_commands_are_rejected(self) -> None:
        for command in (
            "",
            "Python --version",
            "python",
            "python README.md",
            "python missing.py",
            "git",
            "ollama run llama3",
            "pip install http://example.com/pkg.whl",
            "npm install https://example.com/pkg.tgz",
            "make --debug",
            "make src/app.py",
            "python scripts/check.py safe/rm",
        ):
            with self.subTest(command=command):
                with self.assertRaises((FileNotFoundError, ValueError)):
                    self.runner.prepare_command(command)

    def test_internal_test_action_falls_back_when_detector_has_no_command(self) -> None:
        (self.root / "tests").mkdir()
        with patch(
            "nexo.test_runner.TestFrameworkDetector.detect",
            return_value=SimpleNamespace(default_command=()),
        ):
            action = self.runner.prepare_internal_test_action()

        self.assertIsNotNone(action)
        assert action is not None
        self.assertEqual(action.argv[-3:], ["-m", "pytest", "-q"])

    def test_forbidden_words_inside_safe_python_script_names_are_allowed(self) -> None:
        for script_name in ("dashboard.py", "model.py", "guard.py", "record.py", "transform.py"):
            with self.subTest(script_name=script_name):
                action = self.runner.prepare_command(f"python {script_name}")
                self.assertEqual(Path(action.argv[1]), self.root / script_name)
                self.assertTrue(action.requires_confirmation)

    def test_real_forbidden_command_words_are_still_blocked(self) -> None:
        for command in (
            "cmd /c dir",
            "cmd.exe /c dir",
            "powershell -Command Get-Date",
            "pwsh -Command Get-Date",
            "rm temp",
            "rd temp",
            "python scripts/check.py rm",
        ):
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    self.runner.prepare_command(command)

    def test_forbidden_segments_are_still_blocked(self) -> None:
        self.assertEqual(set(FORBIDDEN_SEGMENTS), set(EXPECTED_FORBIDDEN_SEGMENTS))
        for segment in EXPECTED_FORBIDDEN_SEGMENTS:
            command = f"git status {segment} whoami"
            with self.subTest(segment=segment):
                with self.assertRaises(ValueError):
                    self.runner.prepare_command(command)

    def test_blocks_powershell_batch_and_cmd_scripts(self) -> None:
        for script_name in ("task.ps1", "task.bat", "task.cmd"):
            with self.subTest(script_name=script_name):
                with self.assertRaises(ValueError):
                    self.runner.prepare_command(f"python scripts/{script_name}")

    def test_allows_current_python_executable_named_python3_and_blocks_foreign_python3(self) -> None:
        current = "/opt/python/bin/python3.12"
        with patch(
            "nexo.shell_runner_helpers.is_current_python_executable",
            side_effect=lambda value: value == current,
        ):
            allowed = PendingAction(
                description="pytest linux",
                argv=[current, "-m", "pytest", "-q"],
                cwd=str(self.root),
                requires_confirmation=False,
                origin="agent",
            )
            self.assertEqual(self.runner._validate_pending_action(allowed), self.root.resolve())

            for bad_exe in ("/usr/bin/python3", "python3"):
                with self.subTest(executable=bad_exe):
                    rejected = PendingAction(
                        description="foreign python3",
                        argv=[bad_exe, "-m", "pytest", "-q"],
                        cwd=str(self.root),
                        requires_confirmation=False,
                        origin="agent",
                    )
                    with self.assertRaises(ValueError):
                        self.runner._validate_pending_action(rejected)

    def test_real_is_current_python_executable_rejects_relative_and_bare_names(self) -> None:
        import sys

        from nexo.shell_runner_helpers import is_current_python_executable

        self.assertTrue(is_current_python_executable(sys.executable))
        self.assertFalse(is_current_python_executable("python"))
        self.assertFalse(is_current_python_executable("python3"))
        self.assertFalse(is_current_python_executable("./python3"))
        (self.root / "tests").mkdir(exist_ok=True)
        outside_arg = PendingAction(
            description="pytest with traversal arg",
            argv=[sys.executable, "-m", "pytest", "../escape"],
            cwd=str(self.root),
            requires_confirmation=False,
            origin="agent",
        )
        with self.assertRaises(ValueError):
            self.runner._validate_pending_action(outside_arg)


if __name__ == "__main__":
    unittest.main()
