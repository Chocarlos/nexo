from __future__ import annotations

import shlex
import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.git_workflow import plan_managed_worktree_add, plan_managed_worktree_remove
from nexo.shell_runner import SafeShellRunner


def _cmd(argv: tuple[str, ...] | list[str]) -> str:
    return " ".join(shlex.quote(item) for item in argv)


class ShellRunnerExtendedTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"shell-ext-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        self.runner = SafeShellRunner(self.root, timeout_seconds=5)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    # ------------------------------------------------------------------ #
    # Git read                                                             #
    # ------------------------------------------------------------------ #

    def test_http_strict_action_blocked_without_grant_ref(self) -> None:
        # Borde del runner (P3): un confirm_strict de origen HTTP sin la
        # referencia de un grant redimido se bloquea fail-closed, aunque el argv
        # sea una accion valida (git worktree list, read-only por argv).
        from nexo.shell_runner import PendingAction

        pending = PendingAction(
            description="worktree list via http sin grant",
            argv=["git", "worktree", "list", "--porcelain"],
            cwd=str(self.root),
            requires_confirmation=True,
            origin="http",
            risk_class="SHELL_GIT_WRITE",
            confirmation_policy="confirm_strict",
        )
        with self.assertRaises(ValueError) as ctx:
            self.runner.execute(pending)
        self.assertIn("sin grant", str(ctx.exception))

        # Con la referencia del grant redimido, el borde NO bloquea: procede a
        # ejecutar (git worktree list es read-only por argv) y devuelve resultado.
        result = self.runner.execute(pending, strict_approval_ref="hgrant_demo")
        self.assertIsNotNone(result.command_text)

    def test_user_origin_strict_action_not_subject_to_http_guard(self) -> None:
        # Los flujos user (REPL) tienen su propio gate; el guard HTTP no aplica.
        from nexo.shell_runner import PendingAction

        pending = PendingAction(
            description="git status confirm_strict user",
            argv=["git", "status"],
            cwd=str(self.root),
            requires_confirmation=True,
            origin="user",
            risk_class="READ_ONLY",
            confirmation_policy="confirm_strict",
        )
        # No lanza el ValueError del guard HTTP (origin != http).
        result = self.runner.execute(pending)
        self.assertEqual(result.returncode, 0)

    def test_git_status_is_read_only(self) -> None:
        action = self.runner.prepare_command("git status")
        self.assertEqual(action.risk_class, "READ_ONLY")
        self.assertFalse(action.requires_confirmation)

    def test_git_log_is_read_only(self) -> None:
        action = self.runner.prepare_command("git log --oneline -5")
        self.assertEqual(action.risk_class, "READ_ONLY")

    # ------------------------------------------------------------------ #
    # Git write                                                            #
    # ------------------------------------------------------------------ #

    def test_git_add_requires_confirm(self) -> None:
        action = self.runner.prepare_command("git add app.py")
        self.assertEqual(action.risk_class, "SHELL_GIT_WRITE")
        self.assertEqual(action.confirmation_policy, "confirm")
        self.assertTrue(action.requires_confirmation)

    def test_git_stash_requires_strict_confirm(self) -> None:
        action = self.runner.prepare_command("git stash")
        self.assertEqual(action.risk_class, "SHELL_GIT_WRITE")
        self.assertEqual(action.confirmation_policy, "confirm_strict")
        self.assertEqual(action.confirmation_token, "git stash")

    def test_git_commit_requires_strict_confirm(self) -> None:
        action = self.runner.prepare_command("git commit -m 'msg'")
        self.assertEqual(action.risk_class, "SHELL_GIT_WRITE")
        self.assertEqual(action.confirmation_policy, "confirm_strict")
        self.assertEqual(action.confirmation_token, "git commit")

    def test_git_push_requires_strict_confirm(self) -> None:
        action = self.runner.prepare_command("git push origin main")
        self.assertEqual(action.risk_class, "SHELL_GIT_WRITE")
        self.assertEqual(action.confirmation_policy, "confirm_strict")
        self.assertEqual(action.confirmation_token, "git push")

    def test_git_merge_requires_strict_confirm(self) -> None:
        action = self.runner.prepare_command("git merge feature")
        self.assertEqual(action.risk_class, "SHELL_GIT_WRITE")
        self.assertEqual(action.confirmation_policy, "confirm_strict")
        self.assertEqual(action.confirmation_token, "git merge")

    def test_pip_install_token_is_operation_specific(self) -> None:
        # El token de dependencias ya no es generico ("dependency operation"):
        # cada operacion tiene el suyo, asi aprobar una no aprueba otra distinta.
        action = self.runner.prepare_command("pip install requests")
        self.assertEqual(action.confirmation_policy, "confirm_strict")
        self.assertEqual(action.confirmation_token, "pip install")

    def test_pip_uninstall_token_differs_from_install(self) -> None:
        action = self.runner.prepare_command("pip uninstall requests")
        self.assertEqual(action.confirmation_token, "pip uninstall")

    def test_npm_install_token_is_operation_specific(self) -> None:
        action = self.runner.prepare_command("npm install")
        self.assertEqual(action.confirmation_policy, "confirm_strict")
        self.assertEqual(action.confirmation_token, "npm install")

    def test_git_checkout_requires_strict_confirm(self) -> None:
        action = self.runner.prepare_command("git checkout main")
        self.assertEqual(action.risk_class, "SHELL_GIT_WRITE")
        self.assertEqual(action.confirmation_policy, "confirm_strict")
        self.assertEqual(action.confirmation_token, "git checkout")

    def test_git_unknown_subcommand_raises(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("git rebase main")

    def test_git_worktree_list_porcelain_is_read_only(self) -> None:
        action = self.runner.prepare_command("git worktree list --porcelain")
        self.assertEqual(action.risk_class, "READ_ONLY")
        self.assertFalse(action.requires_confirmation)

    def test_git_worktree_add_managed_requires_strict_confirm(self) -> None:
        plan = plan_managed_worktree_add(self.root, "feature/x")

        action = self.runner.prepare_command(_cmd(plan.argv))

        self.assertEqual(action.risk_class, "SHELL_GIT_WRITE")
        self.assertEqual(action.confirmation_policy, "confirm_strict")
        self.assertEqual(action.confirmation_token, "git worktree")

    def test_git_worktree_remove_managed_requires_strict_confirm(self) -> None:
        plan = plan_managed_worktree_remove(self.root, "feature/x")

        action = self.runner.prepare_command(_cmd(plan.argv))

        self.assertEqual(action.risk_class, "SHELL_GIT_WRITE")
        self.assertEqual(action.confirmation_policy, "confirm_strict")
        self.assertEqual(action.confirmation_token, "git worktree")

    def test_git_worktree_rejects_force_and_unmanaged_paths(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("git worktree remove --force unmanaged")
        outside = self.root.parent / "outside-worktree"
        with self.assertRaises(ValueError):
            self.runner.prepare_command(_cmd(["git", "worktree", "remove", str(outside)]))

    # ------------------------------------------------------------------ #
    # Pip                                                                  #
    # ------------------------------------------------------------------ #

    def test_pip_list_is_read_only(self) -> None:
        action = self.runner.prepare_command("pip list")
        self.assertEqual(action.risk_class, "READ_ONLY")
        self.assertFalse(action.requires_confirmation)

    def test_pip_show_is_read_only(self) -> None:
        action = self.runner.prepare_command("pip show requests")
        self.assertEqual(action.risk_class, "READ_ONLY")

    def test_pip_install_requires_confirm(self) -> None:
        action = self.runner.prepare_command("pip install requests")
        self.assertEqual(action.risk_class, "SHELL_BUILD_TOOL")
        self.assertTrue(action.requires_confirmation)

    def test_pip_blocks_network_sources(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("pip install https://example.com/pkg.whl")
        with self.assertRaises(ValueError):
            self.runner.prepare_command("pip install requests --index-url https://example.com/simple")

    def test_pip_uninstall_requires_confirm(self) -> None:
        action = self.runner.prepare_command("pip uninstall requests")
        self.assertEqual(action.risk_class, "SHELL_BUILD_TOOL")

    def test_pip_unknown_subcommand_raises(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("pip wheel requests")

    # ------------------------------------------------------------------ #
    # npm                                                                  #
    # ------------------------------------------------------------------ #

    def test_npm_list_is_read_only(self) -> None:
        action = self.runner.prepare_command("npm list")
        self.assertEqual(action.risk_class, "READ_ONLY")
        self.assertFalse(action.requires_confirmation)

    def test_npm_install_requires_confirm(self) -> None:
        action = self.runner.prepare_command("npm install")
        self.assertEqual(action.risk_class, "SHELL_BUILD_TOOL")
        self.assertTrue(action.requires_confirmation)

    def test_npm_run_requires_confirm(self) -> None:
        action = self.runner.prepare_command("npm run build")
        self.assertEqual(action.risk_class, "SHELL_BUILD_TOOL")

    def test_npm_unknown_subcommand_raises(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("npm publish")

    # ------------------------------------------------------------------ #
    # make                                                                 #
    # ------------------------------------------------------------------ #

    def test_make_without_makefile_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.runner.prepare_command("make test")

    def test_make_with_makefile_requires_confirm(self) -> None:
        (self.root / "Makefile").write_text("test:\n\techo hi\n", encoding="utf-8")
        action = self.runner.prepare_command("make test")
        self.assertEqual(action.risk_class, "SHELL_BUILD_TOOL")
        self.assertTrue(action.requires_confirmation)

    def test_make_blocks_external_makefile_and_directory_flags(self) -> None:
        (self.root / "Makefile").write_text("test:\n\techo hi\n", encoding="utf-8")
        for command in ("make -f ../Makefile test", "make -C .. test", "make ../test"):
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    self.runner.prepare_command(command)

    # ------------------------------------------------------------------ #
    # Forbidden shell operators                                            #
    # ------------------------------------------------------------------ #

    def test_pipe_is_forbidden(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("git log | head -5")

    def test_semicolon_is_forbidden(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("git status; git log")

    def test_redirect_is_forbidden(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.prepare_command("git log > out.txt")


if __name__ == "__main__":
    unittest.main()
