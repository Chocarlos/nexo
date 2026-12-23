"""Adversarial tests for the trust model / execution isolation (GAP-NEXO-005).

Validates that Nexo does NOT claim a sandbox it lacks, and that an untrusted
repo without real isolation does not auto-execute the repo's code.
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nexo.execution_isolation import ExecutionIsolation
from nexo.risk_policy import KNOWN_RISK_PROFILES, ProjectRiskPolicy, RiskClass
from nexo.shell_runner import PendingAction, SafeShellRunner, _is_secret_env_key


class TestExecutionIsolation(unittest.TestCase):
    def test_detect_is_not_real(self) -> None:
        iso = ExecutionIsolation.detect(environ={"NEXO_SANDBOX_PROVIDER": "none"})
        self.assertEqual(iso.kind, "none")
        self.assertFalse(iso.is_real)
        payload = iso.to_dict()
        self.assertFalse(payload["is_real"])
        self.assertTrue(payload["warning"])  # honest warning, not empty

    def test_real_requires_fs_and_net(self) -> None:
        self.assertTrue(ExecutionIsolation(kind="container", fs_isolated=True, net_isolated=True).is_real)
        self.assertFalse(ExecutionIsolation(fs_isolated=True, net_isolated=False).is_real)
        self.assertFalse(ExecutionIsolation(proc_limited=True).is_real)

    def test_detect_container_real_when_image_exists(self) -> None:
        iso = ExecutionIsolation.detect(
            environ={"NEXO_SANDBOX_PROVIDER": "docker", "NEXO_SANDBOX_IMAGE": "local:py"},
            which=lambda name: f"/usr/bin/{name}",
            probe=lambda args: tuple(args) == ("/usr/bin/docker", "image", "inspect", "local:py"),
            system="Linux",
        )
        self.assertEqual(iso.kind, "container")
        self.assertTrue(iso.can_execute_untrusted)
        self.assertTrue(iso.net_isolated)
        self.assertEqual(iso.warning(), "")

    def test_detect_container_not_real_when_image_missing(self) -> None:
        iso = ExecutionIsolation.detect(
            environ={"NEXO_SANDBOX_PROVIDER": "docker"},
            which=lambda name: f"/usr/bin/{name}",
            probe=lambda args: False,
            system="Linux",
        )
        self.assertEqual(iso.kind, "container")
        self.assertFalse(iso.can_execute_untrusted)
        self.assertIn("no hace pull", iso.reason)

    def test_container_wraps_with_network_none_and_workspace_mount(self) -> None:
        root = Path.cwd().resolve()
        iso = ExecutionIsolation(
            kind="container",
            provider="docker",
            executable="docker",
            image="local:py",
            available=True,
            fs_isolated=True,
            net_isolated=True,
            proc_limited=True,
        )
        wrapped = iso.wrap_command(["python", "-m", "pytest", str(root / "tests")], cwd=root, project_root=root)
        self.assertIn("--network", wrapped)
        self.assertIn("none", wrapped)
        self.assertIn("--tmpfs", wrapped)
        self.assertIn(f"{root}:/workspace:rw", wrapped)
        self.assertIn("/workspace/tests", wrapped)

    def test_wsl2_does_not_execute_untrusted_until_the_wrapper_is_probed(self) -> None:
        iso = ExecutionIsolation(
            kind="wsl2",
            provider="wsl2",
            executable="wsl.exe",
            available=True,
            fs_isolated=True,
            net_isolated=True,
            proc_limited=True,
        )
        self.assertTrue(iso.is_real)
        self.assertFalse(iso.can_execute_untrusted)


class TestProviderSelectionMatrix(unittest.TestCase):
    """T4: ramas de seleccion de provider y deteccion WSL2/container que el
    gate no cubria (provider select, fallback chain, fail-closed)."""

    @staticmethod
    def _no_which(name: str) -> str | None:
        return None

    @staticmethod
    def _no_probe(args) -> bool:
        return False

    def test_disabled_values_fail_closed(self) -> None:
        for value in ("none", "off", "false", "0", "disabled", ""):
            with self.subTest(value=value):
                iso = ExecutionIsolation.detect(
                    environ={"NEXO_SANDBOX_PROVIDER": value},
                    which=self._no_which,
                    probe=self._no_probe,
                    system="Linux",
                )
                self.assertEqual(iso.kind, "none")
                self.assertFalse(iso.is_real)
                self.assertFalse(iso.can_execute_untrusted)

    def test_vm_provider_reserved_not_available(self) -> None:
        iso = ExecutionIsolation.detect(
            environ={"NEXO_SANDBOX_PROVIDER": "vm"},
            which=self._no_which,
            probe=self._no_probe,
            system="Linux",
        )
        self.assertEqual(iso.kind, "vm")
        self.assertFalse(iso.available)
        self.assertFalse(iso.can_execute_untrusted)
        self.assertIn("reservado", iso.reason)

    def test_unknown_provider_fails_closed_with_reason(self) -> None:
        iso = ExecutionIsolation.detect(
            environ={"NEXO_SANDBOX_PROVIDER": "firecracker"},
            which=self._no_which,
            probe=self._no_probe,
            system="Linux",
        )
        self.assertEqual(iso.kind, "none")
        self.assertFalse(iso.can_execute_untrusted)
        self.assertIn("desconocido", iso.reason)
        self.assertIn("firecracker", iso.reason)

    def test_wsl2_forced_without_executable(self) -> None:
        iso = ExecutionIsolation.detect(
            environ={"NEXO_SANDBOX_PROVIDER": "wsl2"},
            which=self._no_which,
            probe=self._no_probe,
            system="Windows",
        )
        self.assertEqual(iso.kind, "wsl2")
        self.assertFalse(iso.available)
        self.assertIn("no detectado", iso.reason)

    def test_wsl2_forced_without_usable_distro(self) -> None:
        iso = ExecutionIsolation.detect(
            environ={"NEXO_SANDBOX_PROVIDER": "wsl2"},
            which=lambda name: "C:/Windows/wsl.exe" if name in {"wsl.exe", "wsl"} else None,
            probe=self._no_probe,
            system="Windows",
        )
        self.assertEqual(iso.kind, "wsl2")
        self.assertFalse(iso.available)
        self.assertIn("distro", iso.reason)

    _WSL = "C:/Windows/wsl.exe"

    def _wsl_which(self, name: str) -> str | None:
        return self._WSL if name in {"wsl.exe", "wsl"} else None

    def test_wsl2_without_bubblewrap_is_reported_but_never_trusted(self) -> None:
        # Sin bubblewrap WSL2 comparte los discos de Windows y la red: no es aislamiento.
        iso = ExecutionIsolation.detect(
            environ={"NEXO_SANDBOX_PROVIDER": "wsl2"},
            which=self._wsl_which,
            probe=lambda args: "bwrap" not in args,
            system="Windows",
        )
        self.assertTrue(iso.available)
        self.assertFalse(iso.fs_isolated)
        self.assertFalse(iso.net_isolated)
        self.assertFalse(iso.is_real)
        self.assertFalse(iso.wrapper_ready)
        self.assertFalse(iso.can_execute_untrusted)
        self.assertIn("bubblewrap", iso.reason)

    def test_wsl2_with_bubblewrap_that_cannot_create_namespaces_is_not_real(self) -> None:
        iso = ExecutionIsolation.detect(
            environ={"NEXO_SANDBOX_PROVIDER": "wsl2"},
            which=self._wsl_which,
            probe=lambda args: "--unshare-all" not in args,
            system="Windows",
        )
        self.assertTrue(iso.available)
        self.assertFalse(iso.is_real)
        self.assertFalse(iso.can_execute_untrusted)
        self.assertIn("namespaces", iso.reason)

    def test_wsl2_with_working_bubblewrap_is_real_and_executes_untrusted(self) -> None:
        iso = ExecutionIsolation.detect(
            environ={"NEXO_SANDBOX_PROVIDER": "wsl2"},
            which=self._wsl_which,
            probe=lambda args: True,
            system="Windows",
        )
        self.assertTrue(iso.is_real)
        self.assertTrue(iso.wrapper_ready)
        self.assertTrue(iso.can_execute_untrusted)

    def test_container_desired_tries_docker_then_podman(self) -> None:
        iso = ExecutionIsolation.detect(
            environ={"NEXO_SANDBOX_PROVIDER": "container", "NEXO_SANDBOX_IMAGE": "local:py"},
            which=lambda name: "/usr/bin/podman" if name == "podman" else None,
            probe=lambda args: tuple(args) == ("/usr/bin/podman", "image", "inspect", "local:py"),
            system="Linux",
        )
        self.assertEqual(iso.provider, "podman")
        self.assertTrue(iso.can_execute_untrusted)

    def test_container_forced_without_engines(self) -> None:
        iso = ExecutionIsolation.detect(
            environ={"NEXO_SANDBOX_PROVIDER": "docker"},
            which=self._no_which,
            probe=self._no_probe,
            system="Linux",
        )
        self.assertEqual(iso.kind, "container")
        self.assertFalse(iso.available)
        self.assertIn("solicitado", iso.reason)

    def test_auto_on_windows_prefers_container_over_wsl2(self) -> None:
        # Un container con imagen local es el tier mas fuerte: auto lo prefiere.
        iso = ExecutionIsolation.detect(
            environ={"NEXO_SANDBOX_IMAGE": "local:py"},
            which=lambda name: f"C:/bin/{name}",
            probe=lambda args: True,
            system="Windows",
        )
        self.assertEqual(iso.kind, "container")
        self.assertTrue(iso.can_execute_untrusted)

    def test_auto_on_windows_reports_wsl2_without_bubblewrap_as_not_executable(self) -> None:
        iso = ExecutionIsolation.detect(
            environ={},
            which=lambda name: "C:/Windows/wsl.exe" if name in {"wsl.exe", "wsl"} else None,
            probe=lambda args: args[0] == "C:/Windows/wsl.exe" and "bwrap" not in args,
            system="Windows",
        )
        self.assertEqual(iso.kind, "wsl2")
        self.assertTrue(iso.available)
        self.assertFalse(iso.can_execute_untrusted)

    def test_auto_on_windows_uses_wsl2_with_bubblewrap_when_there_is_no_container(self) -> None:
        iso = ExecutionIsolation.detect(
            environ={},
            which=lambda name: "C:/Windows/wsl.exe" if name in {"wsl.exe", "wsl"} else None,
            probe=lambda args: args[0] == "C:/Windows/wsl.exe",
            system="Windows",
        )
        self.assertEqual(iso.kind, "wsl2")
        self.assertTrue(iso.can_execute_untrusted)

    def test_auto_on_linux_uses_bubblewrap_when_there_is_no_container(self) -> None:
        iso = ExecutionIsolation.detect(
            environ={},
            which=lambda name: "/usr/bin/bwrap" if name == "bwrap" else None,
            probe=lambda args: args[0] == "/usr/bin/bwrap",
            system="Linux",
        )
        self.assertEqual((iso.kind, iso.provider), ("os", "bwrap"))
        self.assertTrue(iso.can_execute_untrusted)

    def test_bubblewrap_forced_outside_linux_is_not_available(self) -> None:
        iso = ExecutionIsolation.detect(
            environ={"NEXO_SANDBOX_PROVIDER": "bwrap"},
            which=lambda name: "/usr/bin/bwrap",
            probe=lambda args: True,
            system="Windows",
        )
        self.assertFalse(iso.can_execute_untrusted)
        self.assertIn("Linux", iso.reason)

    def test_auto_without_any_provider_is_honest_none(self) -> None:
        iso = ExecutionIsolation.detect(
            environ={},
            which=self._no_which,
            probe=self._no_probe,
            system="Linux",
        )
        self.assertEqual(iso.kind, "none")
        self.assertIn("no se detecto", iso.reason)
        self.assertTrue(iso.warning())


class TestWrapCommandMatrix(unittest.TestCase):
    """T4: ramas de wrap_command (engine, cidfile/name, filtrado de env,
    mapeo de rutas y fail-closed fuera del workspace)."""

    @staticmethod
    def _container(provider: str = "docker", executable: str = "") -> ExecutionIsolation:
        return ExecutionIsolation(
            kind="container",
            provider=provider,
            executable=executable or provider,
            image="local:py",
            available=True,
            fs_isolated=True,
            net_isolated=True,
            proc_limited=True,
        )

    def test_non_container_returns_argv_unchanged(self) -> None:
        root = Path.cwd().resolve()
        for iso in (
            ExecutionIsolation(),  # none
            ExecutionIsolation(kind="wsl2", provider="wsl2", available=True, fs_isolated=True, net_isolated=True),
        ):
            with self.subTest(kind=iso.kind):
                argv = ["python", "-m", "pytest"]
                self.assertEqual(iso.wrap_command(argv, cwd=root, project_root=root), argv)

    def test_podman_engine_is_used_in_wrapper(self) -> None:
        root = Path.cwd().resolve()
        wrapped = self._container("podman", "/usr/bin/podman").wrap_command(
            ["python", "-m", "pytest"], cwd=root, project_root=root
        )
        self.assertEqual(wrapped[0], "/usr/bin/podman")
        self.assertIn("--network", wrapped)
        self.assertEqual(wrapped[wrapped.index("--network") + 1], "none")

    def test_cidfile_and_name_flags_are_emitted(self) -> None:
        root = Path.cwd().resolve()
        cidfile = root / ".test_tmp" / "cid.txt"
        wrapped = self._container().wrap_command(
            ["python", "--version"], cwd=root, project_root=root, cidfile=cidfile, name="nexo-job-1"
        )
        self.assertIn("--cidfile", wrapped)
        self.assertEqual(wrapped[wrapped.index("--cidfile") + 1], str(cidfile))
        self.assertIn("--name", wrapped)
        self.assertEqual(wrapped[wrapped.index("--name") + 1], "nexo-job-1")

    def test_extra_env_filters_secretlike_keys(self) -> None:
        root = Path.cwd().resolve()
        wrapped = self._container().wrap_command(
            ["python", "--version"],
            cwd=root,
            project_root=root,
            extra_env={
                "NEXO_SAFE_FLAG": "1",
                "OPENAI_API_KEY": "sk-x",
                "MY_TOKEN": "t",
                "DB_PASSWORD": "p",
                "AWS_SECRET": "s",
                "PRIVATE_URL": "u",
                "AUTH_HEADER": "h",
            },
        )
        joined = " ".join(wrapped)
        self.assertIn("NEXO_SAFE_FLAG=1", joined)
        for leak in ("OPENAI_API_KEY", "MY_TOKEN", "DB_PASSWORD", "AWS_SECRET", "PRIVATE_URL", "AUTH_HEADER"):
            self.assertNotIn(leak, joined)

    def test_cwd_outside_workspace_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            outside = root.parent
            with self.assertRaises(ValueError):
                self._container().wrap_command(["python"], cwd=outside, project_root=root)

    def test_subdir_cwd_maps_to_container_workdir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            sub = root / "pkg" / "sub"
            sub.mkdir(parents=True)
            wrapped = self._container().wrap_command(["python"], cwd=sub, project_root=root)
            self.assertIn("--workdir", wrapped)
            self.assertEqual(wrapped[wrapped.index("--workdir") + 1], "/workspace/pkg/sub")

    def test_absolute_workspace_paths_are_mapped_and_python_normalized(self) -> None:
        import sys

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            target = root / "tests" / "test_x.py"
            wrapped = self._container().wrap_command(
                [sys.executable, str(target), str(root.parent / "fuera.py")],
                cwd=root,
                project_root=root,
            )
            image_index = wrapped.index("local:py")
            containerized = wrapped[image_index + 1 :]
            self.assertEqual(containerized[0], "python")
            self.assertEqual(containerized[1], "/workspace/tests/test_x.py")
            # Rutas absolutas FUERA del workspace no se mapean (quedan tal cual,
            # inaccesibles dentro del contenedor).
            self.assertEqual(containerized[2], str(root.parent / "fuera.py"))


class TestUntrustedProfile(unittest.TestCase):
    def test_profile_registered(self) -> None:
        self.assertIn("untrusted_repo", KNOWN_RISK_PROFILES)

    def test_test_execution_not_auto_approved(self) -> None:
        policy = ProjectRiskPolicy.load(Path(".").resolve()).with_profile("untrusted_repo")
        self.assertNotEqual(policy.decision_for_class(RiskClass.TEST_EXECUTION).confirmation_policy, "auto_approve")
        self.assertNotEqual(policy.decision_for_class(RiskClass.SHELL_BUILD_TOOL).confirmation_policy, "auto_approve")


class ShellRunnerBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        (self.root / ".git").mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _local_runner(self, *, risk_profile: str = "") -> SafeShellRunner:
        return SafeShellRunner(self.root, 20, isolation=ExecutionIsolation(), risk_profile=risk_profile)

    def _untrusted_runner(self) -> SafeShellRunner:
        runner = self._local_runner()
        runner.risk_policy = runner.risk_policy.with_profile("untrusted_repo")
        return runner


class TestShellTrustModel(ShellRunnerBase):
    def test_untrusted_repo_does_not_auto_run_tests(self) -> None:
        runner = self._untrusted_runner()
        action = runner.prepare_test_command("python -m pytest")
        self.assertTrue(action.requires_confirmation)
        self.assertTrue(runner._untrusted_without_isolation())

    def test_trusted_default_auto_runs_tests(self) -> None:
        # Regresion: el comportamiento por defecto (perfil normal) no cambia.
        runner = self._local_runner()
        action = runner.prepare_test_command("python -m pytest")
        self.assertFalse(action.requires_confirmation)

    def test_isolation_status_is_honest(self) -> None:
        runner = self._local_runner()
        status = runner.isolation_status()
        self.assertFalse(status["is_real"])
        self.assertIn(status["kind"], {"none", "wsl2", "container"})
        self.assertFalse(status["untrusted_without_real_isolation"])

    def test_isolation_status_flags_untrusted(self) -> None:
        runner = self._untrusted_runner()
        self.assertTrue(runner.isolation_status()["untrusted_without_real_isolation"])

    def test_network_command_blocked(self) -> None:
        runner = self._local_runner()
        with self.assertRaises(ValueError):
            runner.prepare_command("curl http://example.com")

    def test_path_outside_workspace_denied(self) -> None:
        runner = self._local_runner()
        with self.assertRaises(ValueError):
            runner.prepare_test_command("python -m pytest ../evil.py")


class TestProfilePropagation(ShellRunnerBase):
    """GAP-NEXO-005: el perfil de riesgo DEBE propagarse al constructor del runner.

    Antes solo el YAML del workspace aplicaba `untrusted_repo`; via env
    (`NEXO_RISK_PROFILE`) o per-job HTTP el perfil nunca llegaba a
    SafeShellRunner, asi que la ejecucion de tests/scripts no se endurecia.
    """

    def test_risk_profile_arg_reaches_policy(self) -> None:
        runner = self._local_runner(risk_profile="untrusted_repo")
        self.assertEqual(runner.risk_policy.risk_profile, "untrusted_repo")
        self.assertTrue(runner._untrusted_without_isolation())

    def test_untrusted_via_constructor_gates_test_command(self) -> None:
        runner = self._local_runner(risk_profile="untrusted_repo")
        action = runner.prepare_test_command("python -m pytest")
        self.assertTrue(action.requires_confirmation)

    def test_untrusted_via_constructor_gates_internal_tests(self) -> None:
        # El path de tests autonomos post-patch tambien hereda la estrictez de
        # la politica una vez el perfil esta cargado (sin gate explicito extra).
        (self.root / "tests").mkdir()
        runner = self._local_runner(risk_profile="untrusted_repo")
        action = runner.prepare_internal_test_action()
        if action is not None:
            self.assertTrue(action.requires_confirmation)

    def test_untrusted_via_constructor_gates_build_tool(self) -> None:
        runner = self._local_runner(risk_profile="untrusted_repo")
        action = runner.prepare_command("pip install requests")
        # SHELL_BUILD_TOOL bajo untrusted_repo -> confirm_strict (nunca auto).
        self.assertTrue(action.requires_confirmation)

    def test_default_constructor_unchanged(self) -> None:
        runner = self._local_runner()
        self.assertEqual(runner.risk_policy.risk_profile, "")
        self.assertFalse(runner._untrusted_without_isolation())

    def test_untrusted_with_real_container_allows_recognized_test_profile(self) -> None:
        iso = ExecutionIsolation(
            kind="container",
            provider="docker",
            executable="docker",
            image="local:py",
            available=True,
            fs_isolated=True,
            net_isolated=True,
            proc_limited=True,
        )
        runner = SafeShellRunner(self.root, 20, risk_profile="untrusted_repo", isolation=iso)
        action = runner.prepare_test_command("python -m pytest")
        self.assertFalse(runner._untrusted_without_isolation())
        self.assertFalse(action.requires_confirmation)
        self.assertEqual(action.argv[0], "python")


class TestSecretEnvScrub(unittest.TestCase):
    def test_secret_env_keys_detected(self) -> None:
        self.assertTrue(_is_secret_env_key("OPENAI_API_KEY"))
        self.assertTrue(_is_secret_env_key("MY_SECRET_TOKEN"))
        self.assertFalse(_is_secret_env_key("PATH"))

    def test_agent_extra_env_filters_secret_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            runner = SafeShellRunner(root, 5)
            action = PendingAction(
                description="pytest",
                argv=["python", "--version"],
                cwd=str(root),
                origin="agent",
                env={"OPENAI_API_KEY": "sk-abcdefghijklmnop", "NEXO_SAFE_FLAG": "1"},
            )
            env = runner._resolve_subprocess_env(action)
            self.assertNotIn("OPENAI_API_KEY", env)
            self.assertEqual(env["NEXO_SAFE_FLAG"], "1")

    def test_container_timeout_force_removes_cid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            iso = ExecutionIsolation(
                kind="container",
                provider="docker",
                executable="docker",
                image="local:py",
                available=True,
                fs_isolated=True,
                net_isolated=True,
                proc_limited=True,
            )
            # Modo por defecto `untrusted_only`: solo un repo untrusted corre en el contenedor.
            runner = SafeShellRunner(root, 1, isolation=iso, risk_profile="untrusted_repo")
            action = PendingAction(
                description="pytest",
                argv=["python", "-m", "pytest"],
                cwd=str(root),
                origin="agent",
                risk_class="TEST_EXECUTION",
                requires_confirmation=False,
            )
            proc = mock.MagicMock()
            proc.pid = 4321
            proc.communicate.side_effect = [
                subprocess.TimeoutExpired(cmd="docker", timeout=1),
                ("", ""),
            ]

            def fake_popen(argv, **kwargs):
                cidfile = Path(argv[argv.index("--cidfile") + 1])
                cidfile.write_text("cid-123", encoding="utf-8")
                return proc

            with (
                mock.patch("nexo.shell_runner.subprocess.Popen", side_effect=fake_popen),
                mock.patch("nexo.shell_runner.subprocess.run") as run,
            ):
                with self.assertRaises(subprocess.TimeoutExpired):
                    runner.execute(action)

            self.assertTrue(any(call.args[0] == ["docker", "rm", "-f", "cid-123"] for call in run.call_args_list))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
