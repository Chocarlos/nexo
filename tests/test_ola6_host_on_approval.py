"""Ola 6.4: «ejecutar en mi equipo lo que apruebo» (NEXO_SANDBOX_HOST_ON_APPROVAL).

Opt-in explicito: solo lo que un humano aprobo a mano sale del tier. Lo auto-aprobado
sigue dentro y, sin la opcion, todo sigue dentro.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from nexo.command_execution import RunCommandService
from nexo.conversation_scope import ConversationScope, PermissionMode
from nexo.execution_isolation import ExecutionIsolation, sandbox_host_on_approval
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.isolation_settings import IsolationPreferences
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner, as_agent_origin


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


class _Popen:
    calls: list[list[str]] = []
    returncode = 0

    def __init__(self, argv, **kwargs) -> None:
        type(self).calls.append([str(item) for item in argv])

    def communicate(self, timeout=None):
        return ("ok", "")

    def poll(self):
        return 0


@pytest.fixture
def popen(monkeypatch):
    _Popen.calls = []
    monkeypatch.setattr("nexo.shell_runner.subprocess.Popen", _Popen)
    monkeypatch.setattr("nexo.command_execution.subprocess.Popen", _Popen)
    monkeypatch.delenv("NEXO_SANDBOX_HOST_ON_APPROVAL", raising=False)
    return _Popen


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("NEXO_SANDBOX_HOST_ON_APPROVAL", "1")


def _repo(root: Path) -> None:
    (root / "run_me.py").write_text("print(1)\n", encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_x.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")


def _untrusted(root: Path) -> SafeShellRunner:
    return SafeShellRunner(root, timeout_seconds=30, isolation=_container(), risk_profile="untrusted_repo")


@pytest.mark.parametrize(
    ("value", "expected"),
    [("1", True), ("true", True), (" YES ", True), ("on", True), ("0", False), ("", False), ("quizas", False)],
)
def test_option_is_off_unless_explicitly_enabled(value: str, expected: bool) -> None:
    assert sandbox_host_on_approval({"NEXO_SANDBOX_HOST_ON_APPROVAL": value}) is expected
    assert sandbox_host_on_approval({}) is False


def test_a_human_approved_command_stays_in_the_tier_by_default(tmp_path: Path, popen) -> None:
    _repo(tmp_path)
    runner = _untrusted(tmp_path)
    action = as_agent_origin(runner.prepare_command("python run_me.py"))
    assert action.requires_confirmation  # solo llega a execute tras la aprobacion humana

    runner.execute(action)

    assert popen.calls[-1][0] == "docker"


def test_a_human_approved_command_runs_on_the_host_when_the_user_opted_in(tmp_path: Path, popen, on) -> None:
    _repo(tmp_path)
    runner = _untrusted(tmp_path)

    runner.execute(as_agent_origin(runner.prepare_command("python run_me.py")))

    assert popen.calls[-1][0] != "docker"


def test_what_needed_no_approval_stays_in_the_tier_even_when_opted_in(tmp_path: Path, popen, on) -> None:
    _repo(tmp_path)
    runner = _untrusted(tmp_path)
    action = runner.prepare_internal_test_action()
    assert action is not None and action.requires_confirmation is False

    runner.execute(action)

    assert popen.calls[-1][0] == "docker"


def test_an_approved_test_profile_keeps_a_runnable_interpreter_on_the_host(tmp_path: Path, popen, on) -> None:
    # read_only exige aprobar los tests; con el tier real el interprete se normaliza a `python`,
    # que en el host sin tier no existe: aprobado y en el host debe usar el interprete actual.
    _repo(tmp_path)
    runner = SafeShellRunner(tmp_path, timeout_seconds=30, isolation=_container(), risk_profile="read_only")
    action = runner.prepare_test_command("python -m pytest -q")
    assert action.requires_confirmation

    runner.execute(action)

    assert popen.calls[-1][0] != "docker"
    assert popen.calls[-1][0] == sys.executable


def _service(root: Path, mode: PermissionMode) -> RunCommandService:
    context = ProjectContextManager(root, ".nexo_data")
    scope = ConversationScope(
        "host-choice",
        root / "scratch",
        primary_working_directory=root,
        additional_working_directories=(root,),
        permission_mode=mode,
        automatic_warning_accepted=mode is PermissionMode.AUTOMATIC,
    )
    return RunCommandService(
        FilesystemScopeResolver(context, scope), risk_policy=_untrusted(root).risk_policy, isolation=_container()
    )


def _approve_and_run(service: RunCommandService, root: Path):
    command = [sys.executable, "-c", "print(1)"]
    assert service.run_command(command, cwd=root).requires_approval
    return service.run_command(command, cwd=root, approved=True)


def test_run_command_approved_by_the_human_goes_to_the_host_only_when_opted_in(
    tmp_path: Path, popen, monkeypatch
) -> None:
    default = _approve_and_run(_service(tmp_path, PermissionMode.ASK), tmp_path)
    assert default.ok and popen.calls[-1][0] == "docker"

    monkeypatch.setenv("NEXO_SANDBOX_HOST_ON_APPROVAL", "1")
    chosen = _approve_and_run(_service(tmp_path, PermissionMode.ASK), tmp_path)
    assert chosen.ok and popen.calls[-1][0] != "docker"


def test_run_command_without_human_approval_never_leaves_the_tier(tmp_path: Path, popen, on) -> None:
    result = _service(tmp_path, PermissionMode.AUTOMATIC).run_command([sys.executable, "-c", "print(1)"], cwd=tmp_path)

    assert result.ok and popen.calls[-1][0] == "docker"


def test_the_option_does_not_bypass_fail_closed_without_a_tier(tmp_path: Path, on) -> None:
    runner = SafeShellRunner(
        tmp_path, timeout_seconds=30, isolation=ExecutionIsolation(), risk_profile="untrusted_repo"
    )

    assert runner.untrusted_without_real_isolation() is True
    action = runner.prepare_internal_test_action()
    assert action is None or action.requires_confirmation is True


# --------------------------------------------------------------------------- #
# Preferencia: validacion, entorno y almacenamiento                            #
# --------------------------------------------------------------------------- #


def test_preference_accepts_only_real_booleans() -> None:
    assert IsolationPreferences().updated({"host_on_approval": True}).host_on_approval is True
    for bad in ("yes", 1, 0, None):
        with pytest.raises(ValueError):
            IsolationPreferences().updated({"host_on_approval": bad})


def test_preference_maps_to_the_environment_as_one_or_zero() -> None:
    assert IsolationPreferences(host_on_approval=True).to_environ()["NEXO_SANDBOX_HOST_ON_APPROVAL"] == "1"
    assert IsolationPreferences().to_environ()["NEXO_SANDBOX_HOST_ON_APPROVAL"] == "0"
    assert IsolationPreferences.current({"NEXO_SANDBOX_HOST_ON_APPROVAL": "true"}).host_on_approval is True
    assert IsolationPreferences.current({}).host_on_approval is False


def test_doctor_says_when_approved_commands_run_on_the_machine(tmp_path: Path, on) -> None:
    from types import SimpleNamespace

    from nexo.doctor import DoctorRunner

    runner = SafeShellRunner(tmp_path, timeout_seconds=10, isolation=_container())
    check = DoctorRunner(workspace=tmp_path, tool_registry=SimpleNamespace(shell_runner=runner))._check_isolation()

    assert "corre en tu equipo" in check.detail
