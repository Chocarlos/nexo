"""Ola 6.2: sesiones de sandbox persistentes (`docker exec`), sin daemon real."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo import sandbox_session
from nexo.command_execution import RunCommandService
from nexo.conversation_scope import ConversationScope, PermissionMode
from nexo.execution_isolation import ExecutionIsolation
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.project_context import ProjectContextManager
from nexo.sandbox_session import (
    SandboxSession,
    SandboxSessionPool,
    close_all_sandbox_sessions,
    sandbox_session_mode,
    session_pool,
)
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


class _FakeDocker:
    """Imita lo minimo de `docker run -d / inspect / rm` y registra cada llamada."""

    def __init__(self, *, fail_start: bool = False) -> None:
        self.calls: list[list[str]] = []
        self.running: set[str] = set()
        self.fail_start = fail_start

    def __call__(self, args, **kwargs):
        argv = [str(item) for item in args]
        self.calls.append(argv)
        verb = argv[1]
        if verb == "run":
            if self.fail_start:
                return SimpleNamespace(returncode=125, stdout="", stderr="boom")
            self.running.add(argv[argv.index("--name") + 1])
            return SimpleNamespace(returncode=0, stdout="cid\n", stderr="")
        if verb == "inspect":
            name = argv[-1]
            alive = name in self.running
            return SimpleNamespace(returncode=0 if alive else 1, stdout="true\n" if alive else "", stderr="")
        if verb == "rm":
            self.running.discard(argv[-1])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def verbs(self) -> list[str]:
        return [call[1] for call in self.calls]


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def _clean_sessions():
    yield
    close_all_sandbox_sessions()


def test_session_mode_defaults_to_oneshot_and_ignores_unknown_values() -> None:
    assert sandbox_session_mode({}) == "oneshot"
    assert sandbox_session_mode({"NEXO_SANDBOX_SESSION": "rara"}) == "oneshot"
    assert sandbox_session_mode({"NEXO_SANDBOX_SESSION": " Persistent "}) == "persistent"


def test_session_starts_a_hardened_long_lived_container(tmp_path: Path) -> None:
    docker = _FakeDocker()
    session = SandboxSession(_container(), tmp_path, run=docker)

    assert session.ensure_running()

    start = next(call for call in docker.calls if call[1] == "run")
    assert start[:4] == ["docker", "run", "-d", "--rm"]
    assert "--init" in start and "--network" in start and "none" in start
    assert start[start.index("--cap-drop") + 1] == "ALL"
    assert start[-3] == "python:3.12-slim" and start[-2] == "sleep" and start[-1].isdigit()
    assert session.name in docker.running


def test_session_exec_argv_enters_the_running_container_with_the_workdir(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    docker = _FakeDocker()
    session = SandboxSession(_container(), tmp_path, run=docker)
    assert session.ensure_running()

    argv = session.exec_argv(
        [sys.executable, "tests/x.py"], cwd=tmp_path / "sub", extra_env={"FOO": "1", "MY_TOKEN": "x"}
    )

    assert argv[:2] == ["docker", "exec"]
    assert argv[argv.index("--workdir") + 1] == "/workspace/sub"
    assert "FOO=1" in argv and not any("MY_TOKEN" in item for item in argv)
    assert argv[argv.index(session.name) :] == [session.name, "python", "tests/x.py"]


def test_session_trusts_a_recent_liveness_check_and_reprobes_after_the_ttl(tmp_path: Path) -> None:
    docker = _FakeDocker()
    clock = _Clock()
    session = SandboxSession(_container(), tmp_path, run=docker, clock=clock)
    assert session.ensure_running()
    calls_after_start = len(docker.calls)

    assert session.ensure_running()
    assert len(docker.calls) == calls_after_start

    clock.now += 31
    assert session.ensure_running()
    assert docker.calls[-1][1] == "inspect"


def test_session_restarts_when_the_container_died(tmp_path: Path) -> None:
    docker = _FakeDocker()
    clock = _Clock()
    session = SandboxSession(_container(), tmp_path, run=docker, clock=clock)
    assert session.ensure_running()
    docker.running.clear()
    clock.now += 31

    assert session.ensure_running()

    assert docker.verbs().count("run") == 2


def test_session_that_cannot_start_reports_false(tmp_path: Path) -> None:
    session = SandboxSession(_container(), tmp_path, run=_FakeDocker(fail_start=True))

    assert session.ensure_running() is False


def test_session_start_raising_os_error_reports_false(tmp_path: Path) -> None:
    def broken(args, **kwargs):
        raise OSError("sin daemon")

    assert SandboxSession(_container(), tmp_path, run=broken).ensure_running() is False


def test_session_reset_removes_the_container_and_uses_a_fresh_name(tmp_path: Path, monkeypatch) -> None:
    removed: list[list[str]] = []
    monkeypatch.setattr(
        "nexo.execution_isolation.subprocess.run",
        lambda args, **kwargs: removed.append([str(item) for item in args]) or SimpleNamespace(returncode=0),
    )
    docker = _FakeDocker()
    session = SandboxSession(_container(), tmp_path, run=docker)
    session.ensure_running()
    old = session.name

    session.reset()

    assert removed == [["docker", "rm", "-f", old]]
    assert session.name != old


def test_pool_shares_one_session_per_root_and_returns_none_when_it_cannot_start(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    docker = _FakeDocker()
    pool = SandboxSessionPool(_container(), run=docker)

    first = pool.exec_argv(tmp_path / "a", ["python", "x.py"], cwd=tmp_path / "a")
    again = pool.exec_argv(tmp_path / "a", ["python", "y.py"], cwd=tmp_path / "a")
    other = pool.exec_argv(tmp_path / "b", ["python", "x.py"], cwd=tmp_path / "b")

    assert first is not None and again is not None and other is not None
    assert first[first.index("python") - 1] == again[again.index("python") - 1]  # mismo contenedor
    assert other[other.index("python") - 1] != first[first.index("python") - 1]
    assert docker.verbs().count("run") == 2  # un contenedor por raiz
    broken = SandboxSessionPool(_container(), run=_FakeDocker(fail_start=True))
    assert broken.exec_argv(tmp_path, ["python"], cwd=tmp_path) is None


def test_pool_close_root_and_close_all_count_the_sessions_they_close(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("nexo.execution_isolation.subprocess.run", lambda args, **kwargs: SimpleNamespace(returncode=0))
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    pool = SandboxSessionPool(_container(), run=_FakeDocker())
    pool.exec_argv(tmp_path / "a", ["python"], cwd=tmp_path / "a")
    pool.exec_argv(tmp_path / "b", ["python"], cwd=tmp_path / "b")

    assert pool.close_root(tmp_path / "a") is True
    assert pool.close_root(tmp_path / "a") is False
    assert pool.close_all() == 1


# --------------------------------------------------------------------------- #
# Integracion: SafeShellRunner y RunCommandService usan la sesion              #
# --------------------------------------------------------------------------- #


class _CapturingPopen:
    calls: list[list[str]] = []
    timeout_once = False
    returncode = 0

    def __init__(self, argv, **kwargs) -> None:
        type(self).calls.append([str(item) for item in argv])

    def communicate(self, timeout=None):
        if type(self).timeout_once:
            type(self).timeout_once = False
            raise subprocess.TimeoutExpired(cmd="docker", timeout=1)
        return ("ok", "")

    def poll(self):
        return 0


@pytest.fixture
def persistent(monkeypatch):
    docker = _FakeDocker()
    isolation = _container()
    monkeypatch.setenv("NEXO_SANDBOX_SESSION", "persistent")
    monkeypatch.setitem(sandbox_session._SHARED_POOLS, isolation, SandboxSessionPool(isolation, run=docker))
    removed: list[list[str]] = []

    def fake_run(args, **kwargs):
        removed.append([str(item) for item in args])
        docker.running.discard(str(args[-1]))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("nexo.execution_isolation.subprocess.run", fake_run)
    _CapturingPopen.calls = []
    _CapturingPopen.timeout_once = False
    monkeypatch.setattr("nexo.shell_runner.subprocess.Popen", _CapturingPopen)
    monkeypatch.setattr("nexo.command_execution.subprocess.Popen", _CapturingPopen)
    monkeypatch.setattr("nexo.shell_runner._kill_process_tree", lambda proc: None)
    return SimpleNamespace(docker=docker, isolation=isolation, removed=removed)


def _script(root: Path) -> None:
    (root / "run_me.py").write_text("print(1)\n", encoding="utf-8")


def _untrusted_runner(root: Path, isolation: ExecutionIsolation) -> SafeShellRunner:
    return SafeShellRunner(root, timeout_seconds=30, isolation=isolation, risk_profile="untrusted_repo")


def test_runner_in_persistent_mode_execs_inside_the_session(tmp_path: Path, persistent) -> None:
    _script(tmp_path)
    runner = _untrusted_runner(tmp_path, persistent.isolation)

    runner.execute(as_agent_origin(runner.prepare_command("python run_me.py")))
    runner.execute(as_agent_origin(runner.prepare_command("python run_me.py")))

    assert [call[1] for call in _CapturingPopen.calls] == ["exec", "exec"]
    assert persistent.docker.verbs().count("run") == 1


def test_runner_in_oneshot_mode_keeps_using_run_rm(tmp_path: Path, persistent, monkeypatch) -> None:
    monkeypatch.setenv("NEXO_SANDBOX_SESSION", "oneshot")
    _script(tmp_path)
    runner = _untrusted_runner(tmp_path, persistent.isolation)

    runner.execute(as_agent_origin(runner.prepare_command("python run_me.py")))

    assert _CapturingPopen.calls[0][:3] == ["docker", "run", "--rm"]
    assert persistent.docker.calls == []


def test_runner_falls_back_to_a_one_shot_container_when_the_session_cannot_start(tmp_path: Path, persistent) -> None:
    _script(tmp_path)
    persistent.docker.fail_start = True
    runner = _untrusted_runner(tmp_path, persistent.isolation)

    runner.execute(as_agent_origin(runner.prepare_command("python run_me.py")))

    assert _CapturingPopen.calls[0][:3] == ["docker", "run", "--rm"]


def test_runner_timeout_discards_the_session(tmp_path: Path, persistent) -> None:
    _script(tmp_path)
    runner = _untrusted_runner(tmp_path, persistent.isolation)
    action = as_agent_origin(runner.prepare_command("python run_me.py"))
    _CapturingPopen.timeout_once = True

    with pytest.raises(subprocess.TimeoutExpired):
        runner.execute(action)

    assert any(call[1] == "rm" for call in persistent.removed)


def test_removing_a_worktree_closes_its_session(tmp_path: Path, persistent) -> None:
    runner = _untrusted_runner(tmp_path, persistent.isolation)
    pool = session_pool(persistent.isolation)
    assert pool is not None
    worktree = tmp_path / ".nexo_worktrees" / "wt1"
    worktree.mkdir(parents=True)
    pool.exec_argv(worktree, ["python"], cwd=worktree)
    assert persistent.docker.running

    runner._release_sandbox_for_removed_worktree(
        SimpleNamespace(argv=["git", "worktree", "remove", str(worktree)])  # type: ignore[arg-type]
    )

    assert persistent.docker.running == set()


def test_run_command_service_in_persistent_mode_execs_inside_the_session(tmp_path: Path, persistent) -> None:
    context = ProjectContextManager(tmp_path, ".nexo_data")
    scope = ConversationScope(
        "ola6-session",
        tmp_path / "scratch",
        primary_working_directory=tmp_path,
        additional_working_directories=(tmp_path,),
        permission_mode=PermissionMode.AUTOMATIC,
        automatic_warning_accepted=True,
    )
    policy = _untrusted_runner(tmp_path, persistent.isolation).risk_policy
    service = RunCommandService(
        FilesystemScopeResolver(context, scope), risk_policy=policy, isolation=persistent.isolation
    )

    result = service.run_command([sys.executable, "-c", "print(1)"], cwd=tmp_path)

    assert result.ok
    assert _CapturingPopen.calls[0][:2] == ["docker", "exec"]
