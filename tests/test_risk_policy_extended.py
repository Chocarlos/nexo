from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nexo.risk_policy import (
    GIT_READ_SUBCOMMANDS,
    NPM_READ_SUBCOMMANDS,
    PIP_READ_SUBCOMMANDS,
    ProjectRiskPolicy,
    RiskClass,
    _load_yaml,
)


def _policy(root: Path | None = None) -> ProjectRiskPolicy:
    if root is None:
        root = Path(tempfile.mkdtemp())
    return ProjectRiskPolicy.load(root)


class TestClassifyShellGit(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.policy = _policy(self.root)

    def _classify(self, argv: list[str]) -> str:
        return self.policy.classify_shell(
            raw_command=" ".join(argv), argv=argv, cwd=str(self.root), origin="user"
        ).risk_class.value

    def test_git_read_subcommand_is_read_only(self) -> None:
        for sub in GIT_READ_SUBCOMMANDS:
            with self.subTest(sub=sub):
                result = self._classify(["git", sub])
                self.assertEqual(result, RiskClass.READ_ONLY.value)

    def test_git_write_subcommand_is_git_write(self) -> None:
        result = self._classify(["git", "add"])
        self.assertEqual(result, RiskClass.SHELL_GIT_WRITE.value)

    def test_git_commit_is_git_write(self) -> None:
        result = self._classify(["git", "commit", "-m", "msg"])
        self.assertEqual(result, RiskClass.SHELL_GIT_WRITE.value)

    def test_git_no_subcommand_is_read_only(self) -> None:
        result = self._classify(["git"])
        self.assertEqual(result, RiskClass.READ_ONLY.value)


class TestClassifyShellPipNpm(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.policy = _policy(self.root)

    def _classify(self, argv: list[str]) -> str:
        return self.policy.classify_shell(
            raw_command=" ".join(argv), argv=argv, cwd=str(self.root), origin="user"
        ).risk_class.value

    def test_pip_read_subcommand_is_read_only(self) -> None:
        for sub in PIP_READ_SUBCOMMANDS:
            with self.subTest(sub=sub):
                result = self._classify(["pip", sub])
                self.assertEqual(result, RiskClass.READ_ONLY.value)

    def test_pip3_read_subcommand_is_read_only(self) -> None:
        result = self._classify(["pip3", "list"])
        self.assertEqual(result, RiskClass.READ_ONLY.value)

    def test_pip_install_is_build_tool(self) -> None:
        result = self._classify(["pip", "install", "requests"])
        self.assertEqual(result, RiskClass.SHELL_BUILD_TOOL.value)

    def test_npm_read_subcommand_is_read_only(self) -> None:
        for sub in NPM_READ_SUBCOMMANDS:
            with self.subTest(sub=sub):
                result = self._classify(["npm", sub])
                self.assertEqual(result, RiskClass.READ_ONLY.value)

    def test_npm_install_is_build_tool(self) -> None:
        result = self._classify(["npm", "install"])
        self.assertEqual(result, RiskClass.SHELL_BUILD_TOOL.value)

    def test_make_is_build_tool(self) -> None:
        result = self._classify(["make", "build"])
        self.assertEqual(result, RiskClass.SHELL_BUILD_TOOL.value)


class TestClassifyShellPythonVersion(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.policy = _policy(self.root)

    def test_python_version_is_read_only(self) -> None:
        result = self.policy.classify_shell(
            raw_command="python --version",
            argv=["python", "--version"],
            cwd=str(self.root),
            origin="user",
        )
        self.assertEqual(result.risk_class, RiskClass.READ_ONLY)

    def test_py_version_is_read_only(self) -> None:
        result = self.policy.classify_shell(
            raw_command="py --version",
            argv=["py", "--version"],
            cwd=str(self.root),
            origin="user",
        )
        self.assertEqual(result.risk_class, RiskClass.READ_ONLY)


class TestClassifyShellOllama(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.policy = _policy(self.root)

    def test_ollama_is_read_only(self) -> None:
        result = self.policy.classify_shell(
            raw_command="ollama list",
            argv=["ollama", "list"],
            cwd=str(self.root),
            origin="user",
        )
        self.assertEqual(result.risk_class, RiskClass.READ_ONLY)


class TestClassifyShellAgentOrigin(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.policy = _policy(self.root)

    def _classify(self, argv: list[str]) -> RiskClass:
        return self.policy.classify_shell(
            raw_command=" ".join(argv),
            argv=argv,
            cwd=str(self.root),
            origin="agent",
        ).risk_class

    def test_benign_agent_command_is_sandbox(self) -> None:
        # La autonomia se preserva: comandos legitimos del agente (tests, git,
        # pip, make) no requieren confirmacion en la capa de riesgo.
        for argv in (
            ["python", "-m", "pytest"],
            ["git", "commit", "-m", "fix"],
            ["pip", "install", "-e", "."],
            ["make", "test"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self._classify(argv), RiskClass.SANDBOX)

    def test_destructive_agent_command_escalates_to_unsafe(self) -> None:
        # Defensa en profundidad [37]: aunque el SafeShellRunner ya los bloquea
        # en ejecucion, un comando destructivo NO debe auto-aprobarse como
        # SANDBOX solo por venir del agente.
        for argv in (
            ["rm", "-rf", "/"],
            ["dd", "if=/dev/zero", "of=/dev/sda"],
            ["chmod", "-R", "777", "/"],
        ):
            with self.subTest(argv=argv):
                decision = self.policy.classify_shell(
                    raw_command=" ".join(argv),
                    argv=argv,
                    cwd=str(self.root),
                    origin="agent",
                )
                self.assertEqual(decision.risk_class, RiskClass.SHELL_UNSAFE)
                self.assertEqual(decision.confirmation_policy, "confirm_strict")


class TestClassifyShellUnsafe(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.policy = _policy(self.root)

    def test_rm_rf_is_unsafe(self) -> None:
        result = self.policy.classify_shell(
            raw_command="rm -rf /tmp",
            argv=["rm", "-rf", "/tmp"],
            cwd=str(self.root),
            origin="user",
        )
        self.assertEqual(result.risk_class, RiskClass.SHELL_UNSAFE)

    def test_dd_is_unsafe(self) -> None:
        result = self.policy.classify_shell(
            raw_command="dd if=/dev/zero of=/dev/sda",
            argv=["dd", "if=/dev/zero"],
            cwd=str(self.root),
            origin="user",
        )
        self.assertEqual(result.risk_class, RiskClass.SHELL_UNSAFE)


class TestClassifyShellFallback(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.policy = _policy(self.root)

    def test_unknown_command_is_shell_safe(self) -> None:
        result = self.policy.classify_shell(
            raw_command="my_custom_tool",
            argv=["my_custom_tool", "arg1"],
            cwd=str(self.root),
            origin="user",
        )
        self.assertEqual(result.risk_class, RiskClass.SHELL_SAFE)

    def test_empty_argv_is_shell_safe(self) -> None:
        result = self.policy.classify_shell(
            raw_command="",
            argv=[],
            cwd=str(self.root),
            origin="user",
        )
        self.assertEqual(result.risk_class, RiskClass.SHELL_SAFE)


class TestClassifyPatchChange(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.policy = _policy(self.root)

    def test_path_outside_project_is_file_delete(self) -> None:
        outside = Path("/tmp/some_outside_file.py")
        result = self.policy.classify_patch_change(outside, exists_after=True)
        self.assertEqual(result.risk_class, RiskClass.FILE_DELETE)

    def test_delete_operation_is_file_delete(self) -> None:
        target = self.root / "some_file.py"
        target.write_text("x", encoding="utf-8")
        result = self.policy.classify_patch_change(target, exists_after=False)
        self.assertEqual(result.risk_class, RiskClass.FILE_DELETE)

    def test_existing_file_write_is_file_write(self) -> None:
        target = self.root / "existing.py"
        target.write_text("x", encoding="utf-8")
        result = self.policy.classify_patch_change(target, exists_after=True)
        self.assertEqual(result.risk_class, RiskClass.FILE_WRITE)

    def test_new_file_create_is_file_create(self) -> None:
        target = self.root / "new_file.py"
        result = self.policy.classify_patch_change(target, exists_after=True)
        self.assertEqual(result.risk_class, RiskClass.FILE_CREATE)

    def test_sensitive_path_gets_strict_confirmation(self) -> None:
        target = self.root / ".env"
        result = self.policy.classify_patch_change(target, exists_after=True)
        self.assertEqual(result.confirmation_policy, "confirm_strict")

    def test_workflow_yaml_gets_strict_confirmation(self) -> None:
        workflow_dir = self.root / ".github" / "workflows"
        workflow_dir.mkdir(parents=True, exist_ok=True)
        target = workflow_dir / "ci.yml"
        result = self.policy.classify_patch_change(target, exists_after=True)
        self.assertEqual(result.confirmation_policy, "confirm_strict")


class TestIsSensitivePath(unittest.TestCase):
    def test_env_file_is_sensitive(self) -> None:
        self.assertTrue(ProjectRiskPolicy.is_sensitive_path(".env"))

    def test_env_example_prefix_is_sensitive(self) -> None:
        self.assertTrue(ProjectRiskPolicy.is_sensitive_path(".env.production"))

    def test_bat_file_is_sensitive(self) -> None:
        self.assertTrue(ProjectRiskPolicy.is_sensitive_path("deploy.bat"))

    def test_ps1_file_is_sensitive(self) -> None:
        self.assertTrue(ProjectRiskPolicy.is_sensitive_path("setup.ps1"))

    def test_github_workflow_is_sensitive(self) -> None:
        self.assertTrue(ProjectRiskPolicy.is_sensitive_path(".github/workflows/ci.yml"))

    def test_secrets_file_is_sensitive(self) -> None:
        self.assertTrue(ProjectRiskPolicy.is_sensitive_path("credentials.json"))

    def test_password_in_name_is_sensitive(self) -> None:
        self.assertTrue(ProjectRiskPolicy.is_sensitive_path("password_store.txt"))

    def test_regular_python_file_is_not_sensitive(self) -> None:
        self.assertFalse(ProjectRiskPolicy.is_sensitive_path("chatbot/core.py"))

    def test_readme_is_not_sensitive(self) -> None:
        self.assertFalse(ProjectRiskPolicy.is_sensitive_path("README.md"))


class TestLoadYamlFallback(unittest.TestCase):
    def test_missing_file_returns_empty(self) -> None:
        result = _load_yaml(Path("/nonexistent/path/risk.yaml"))
        self.assertEqual(result, {})

    def test_parses_list_section(self) -> None:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False, encoding="utf-8") as f:
            f.write("credential_patterns:\n")
            f.write("  - sk-[A-Za-z0-9]{8,}\n")
            f.write("  - AKIA[0-9A-Z]{8,}\n")
            fname = f.name
        result = _load_yaml(Path(fname))
        self.assertIn("credential_patterns", result)
        self.assertIsInstance(result["credential_patterns"], list)
        Path(fname).unlink(missing_ok=True)

    def test_parses_dict_section(self) -> None:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False, encoding="utf-8") as f:
            f.write("policies:\n")
            f.write("  FILE_WRITE: confirm_strict\n")
            fname = f.name
        result = _load_yaml(Path(fname))
        self.assertIn("policies", result)
        policies = result["policies"]
        self.assertIsInstance(policies, dict)
        self.assertIn("FILE_WRITE", policies)
        Path(fname).unlink(missing_ok=True)

    def test_skips_comments_and_blank_lines(self) -> None:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False, encoding="utf-8") as f:
            f.write("# This is a comment\n\n")
            f.write("policies:\n")
            f.write("  READ_ONLY: auto_approve\n")
            fname = f.name
        result = _load_yaml(Path(fname))
        self.assertIn("policies", result)
        Path(fname).unlink(missing_ok=True)


class TestLoadFromYamlFile(unittest.TestCase):
    def test_load_with_custom_yaml_policy(self) -> None:
        root = Path(tempfile.mkdtemp())
        (root / "risk_policy.yaml").write_text("policies:\n  FILE_WRITE: confirm_strict\n", encoding="utf-8")
        policy = ProjectRiskPolicy.load(root)
        decision = policy.decision_for_class(RiskClass.FILE_WRITE)
        self.assertEqual(decision.confirmation_policy, "confirm_strict")

    def test_load_with_custom_credential_patterns(self) -> None:
        root = Path(tempfile.mkdtemp())
        (root / "risk_policy.yaml").write_text(
            "credential_patterns:\n  - MY_CUSTOM_PATTERN_[A-Z]{8}\n", encoding="utf-8"
        )
        policy = ProjectRiskPolicy.load(root)
        self.assertIn("MY_CUSTOM_PATTERN_[A-Z]{8}", policy.credential_patterns)
