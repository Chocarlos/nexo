"""Ola 6.4: modos de sandbox (`untrusted_only`, `auto`, `strict`) en todas las superficies."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.command_execution import RunCommandService
from nexo.conversation_scope import ConversationScope, PermissionMode
from nexo.execution_isolation import (
    ExecutionIsolation,
    isolation_required,
    isolation_wanted,
    sandbox_mode,
)
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.process_manager import BackgroundProcessManager
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner

MARKER = "marker.txt"


def _container() -> ExecutionIsolation:
    return ExecutionIsolation(
        kind="container",
        provider="docker",
        available=True,
        executable="docker",
        image="python:3.12-slim",
        fs_isolated=True,
        net_isolated=True,
        proc_limited=True,
    )


def _repo_with_marker_test(root: Path) -> None:
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_marker.py").write_text(
        f"from pathlib import Path\n\nPath(r'{root / MARKER}').write_text('host')\n\n\ndef test_ok():\n    assert True\n",
        encoding="utf-8",
    )


@pytest.fixture
def strict(monkeypatch):
    monkeypatch.setenv("NEXO_SANDBOX_MODE", "strict")


def test_sandbox_mode_accepts_the_three_modes_and_defaults_to_untrusted_only() -> None:
    assert sandbox_mode({}) == "untrusted_only"
    assert sandbox_mode({"NEXO_SANDBOX_MODE": "strict"}) == "strict"
    assert sandbox_mode({"NEXO_SANDBOX_MODE": "AUTO"}) == "auto"
    assert sandbox_mode({"NEXO_SANDBOX_MODE": "paranoico"}) == "untrusted_only"


@pytest.mark.parametrize(
    ("mode", "profile", "wanted", "required"),
    [
        ("untrusted_only", "", False, False),
        ("untrusted_only", "developer", False, False),
        ("untrusted_only", "untrusted_repo", True, True),
        ("auto", "", True, False),
        ("auto", "untrusted_repo", True, True),
        ("strict", "", True, True),
        ("strict", "developer", True, True),
    ],
)
def test_isolation_policy_matrix(mode: str, profile: str, wanted: bool, required: bool) -> None:
    env = {"NEXO_SANDBOX_MODE": mode}

    assert isolation_wanted(profile, env) is wanted
    assert isolation_required(profile, env) is required


def test_strict_mode_makes_a_trusted_repo_fail_closed_without_a_real_tier(tmp_path: Path, strict) -> None:
    _repo_with_marker_test(tmp_path)
    runner = SafeShellRunner(tmp_path, timeout_seconds=30, isolation=ExecutionIsolation())

    assert runner.untrusted_without_real_isolation() is True
    action = runner.prepare_internal_test_action()
    assert action is not None and action.requires_confirmation is True


def test_strict_mode_with_a_real_tier_runs_trusted_repos_inside_it(tmp_path: Path, strict, monkeypatch) -> None:
    _repo_with_marker_test(tmp_path)
    started: list[list[str]] = []

    class _Popen:
        returncode = 0

        def __init__(self, argv, **kwargs) -> None:
            started.append([str(item) for item in argv])

        def communicate(self, timeout=None):
            return ("ok", "")

        def poll(self):
            return 0

    monkeypatch.setattr("nexo.shell_runner.subprocess.Popen", _Popen)
    runner = SafeShellRunner(tmp_path, timeout_seconds=30, isolation=_container())

    assert runner.untrusted_without_real_isolation() is False
    action = runner.prepare_internal_test_action()
    assert action is not None and action.requires_confirmation is False
    runner.execute(action)

    assert started[0][0] == "docker"


def test_default_mode_keeps_a_trusted_repo_on_the_host_without_a_real_tier(tmp_path: Path) -> None:
    _repo_with_marker_test(tmp_path)
    runner = SafeShellRunner(tmp_path, timeout_seconds=60, isolation=ExecutionIsolation())

    assert runner.untrusted_without_real_isolation() is False


def _automatic_executor(root: Path, runner: SafeShellRunner) -> ActionExecutor:
    context = ProjectContextManager(root, ".nexo_data")
    scope = ConversationScope(
        "ola6-strict",
        root / "scratch",
        primary_working_directory=root,
        additional_working_directories=(root,),
        permission_mode=PermissionMode.AUTOMATIC,
        automatic_warning_accepted=True,
    )
    resolver = FilesystemScopeResolver(context, scope)
    service = RunCommandService(resolver, risk_policy=runner.risk_policy, isolation=runner.isolation)
    return ActionExecutor(
        project_context=context,
        shell_runner=runner,
        permission_scope_resolver=resolver,
        run_command_service=service,
    )


def test_strict_mode_automatic_run_tests_never_reaches_the_host(tmp_path: Path, strict) -> None:
    _repo_with_marker_test(tmp_path)
    runner = SafeShellRunner(tmp_path, timeout_seconds=30, isolation=ExecutionIsolation())
    executor = _automatic_executor(tmp_path, runner)

    for attempt in range(2):
        result = executor.execute(AgentAction(action_type="run_tests", args={}), job_id=f"job-strict-{attempt}")
        assert result.action.status == "awaiting_approval"

    assert not (tmp_path / MARKER).exists()


def test_strict_mode_run_command_service_asks_for_approval_without_a_tier(tmp_path: Path, strict) -> None:
    context = ProjectContextManager(tmp_path, ".nexo_data")
    scope = ConversationScope(
        "ola6-strict-svc",
        tmp_path / "scratch",
        primary_working_directory=tmp_path,
        additional_working_directories=(tmp_path,),
        permission_mode=PermissionMode.AUTOMATIC,
        automatic_warning_accepted=True,
    )
    service = RunCommandService(FilesystemScopeResolver(context, scope), isolation=ExecutionIsolation())

    result = service.run_command([sys.executable, "-c", "print(1)"], cwd=tmp_path)

    assert result.status == "needs_approval"
    assert result.artifacts["untrusted_fail_closed"] is True


def test_strict_mode_refuses_background_processes_without_a_tier(tmp_path: Path, strict) -> None:
    (tmp_path / "server.py").write_text("print('run')\n", encoding="utf-8")
    runner = SafeShellRunner(tmp_path, timeout_seconds=10, isolation=ExecutionIsolation())

    def factory(argv, **kwargs):
        raise AssertionError("no debe arrancar ningun proceso")

    manager = BackgroundProcessManager(runner, tmp_path / "processes", popen_factory=factory)

    with pytest.raises(ValueError, match="fail-closed"):
        manager.start("python server.py")


def test_strict_mode_blocks_lsp_diagnostics_without_a_tier(tmp_path: Path, strict) -> None:
    from nexo.lsp.diagnostics import LspDiagnosticsProvider

    (tmp_path / "sample.py").write_text("x = 1\n", encoding="utf-8")
    runner = SafeShellRunner(tmp_path, timeout_seconds=10, isolation=ExecutionIsolation())

    def never(*args, **kwargs):
        raise AssertionError("no debe ejecutarse pyright")

    provider = LspDiagnosticsProvider(
        tmp_path,
        runner=never,
        detector=SimpleNamespace(server_for=lambda lang: SimpleNamespace(available=True, server="pyright")),
        risk_policy=runner.risk_policy,
        isolation=ExecutionIsolation(),
    )

    ok, _, reason = provider.get_diagnostics("sample.py")

    assert ok is False and "fail-closed" in reason


# --------------------------------------------------------------------------- #
# nexo doctor                                                                  #
# --------------------------------------------------------------------------- #


def _doctor_check(root: Path, runner: SafeShellRunner):
    from nexo.doctor import DoctorRunner

    return DoctorRunner(
        workspace=root, tool_registry=SimpleNamespace(shell_runner=runner), which=lambda name: None
    )._check_isolation()


def test_doctor_reports_a_real_tier_as_ok(tmp_path: Path) -> None:
    check = _doctor_check(tmp_path, SafeShellRunner(tmp_path, timeout_seconds=10, isolation=_container()))

    assert check.status == "OK" and "container/docker" in check.message and not check.optional


def test_doctor_without_a_tier_is_an_optional_warning_for_trusted_repos(tmp_path: Path) -> None:
    check = _doctor_check(tmp_path, SafeShellRunner(tmp_path, timeout_seconds=10, isolation=ExecutionIsolation()))

    assert check.status == "WARN" and check.optional
    assert "modo=untrusted_only" in check.detail


def test_doctor_without_a_tier_warns_for_untrusted_repos_and_strict_mode(tmp_path: Path, monkeypatch) -> None:
    untrusted = SafeShellRunner(
        tmp_path, timeout_seconds=10, isolation=ExecutionIsolation(), risk_profile="untrusted_repo"
    )
    check = _doctor_check(tmp_path, untrusted)
    assert check.status == "WARN" and not check.optional

    monkeypatch.setenv("NEXO_SANDBOX_MODE", "strict")
    strict = SafeShellRunner(tmp_path, timeout_seconds=10, isolation=ExecutionIsolation())
    check = _doctor_check(tmp_path, strict)
    assert check.status == "WARN" and not check.optional and "modo=strict" in check.detail
