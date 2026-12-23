"""Ola 6.1: cierre del perimetro de ejecucion del agente.

Cada prueba reproduce un fallo confirmado por lectura de codigo el 24-10-2026
(beads NEXO-dhr.*). Estas pruebas deben fallar sin el arreglo correspondiente.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.activity import ActivityLogger
from nexo.agent_action_commands import _central_pending
from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.command_execution import RunCommandService
from nexo.conversation_scope import ConversationScope, PermissionMode
from nexo.execution_isolation import ExecutionIsolation, sandbox_mode
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.inventory import ProjectInventory
from nexo.patcher import RepoPatcher
from nexo.post_patch import PostPatchVerifier
from nexo.process_manager import BackgroundProcessManager
from nexo.project_context import ProjectContextManager
from nexo.risk_policy import RiskClass
from nexo.shell_runner import PendingAction, SafeShellRunner, as_agent_origin
from nexo.validator import ResponseValidator

MARKER = "marker.txt"


def _container_isolation() -> ExecutionIsolation:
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
    """Repo cuyo test escribe un marcador: delata cualquier ejecucion en el host."""
    (root / "app.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_marker.py").write_text(
        f"from pathlib import Path\n\nPath(r'{root / MARKER}').write_text('host')\n\n\n"
        "def test_ok():\n    assert True\n",
        encoding="utf-8",
    )


def _verifier(root: Path, runner: SafeShellRunner) -> PostPatchVerifier:
    context = ProjectContextManager(root, ".nexo_data")
    inventory = ProjectInventory(
        project_context=context,
        index_file=context.profile.index_file,
        max_file_chars=12000,
    )
    inventory.refresh()
    validator = ResponseValidator(project_context=context, inventory=inventory, patcher=RepoPatcher(context))
    return PostPatchVerifier(
        inventory=inventory,
        validator=validator,
        shell_runner=runner,
        activity_logger=ActivityLogger(context.profile.log_file),
    )


class _CapturingPopen:
    """Sustituye subprocess.Popen del runner: registra argv y env, no ejecuta nada."""

    calls: list[dict[str, object]] = []
    returncode = 0

    def __init__(self, argv, **kwargs) -> None:
        type(self).calls.append({"argv": [str(item) for item in argv], "env": kwargs.get("env")})

    def communicate(self, timeout=None):
        return ("ok", "")

    def poll(self):
        return 0


@pytest.fixture
def capturing_popen(monkeypatch):
    _CapturingPopen.calls = []
    monkeypatch.setattr("nexo.shell_runner.subprocess.Popen", _CapturingPopen)
    return _CapturingPopen


# --------------------------------------------------------------------------- #
# NEXO-dhr.1 (6.1-A): la verificacion post-patch respeta la aprobacion         #
# --------------------------------------------------------------------------- #


def test_post_patch_untrusted_without_isolation_does_not_run_repo_suite(tmp_path: Path) -> None:
    _repo_with_marker_test(tmp_path)
    runner = SafeShellRunner(
        tmp_path, timeout_seconds=30, isolation=ExecutionIsolation(), risk_profile="untrusted_repo"
    )

    report = _verifier(tmp_path, runner).verify(applied_paths=("app.py",))

    assert not (tmp_path / MARKER).exists(), "la suite del repo corrio en el host sin aprobacion"
    assert report.structural.passed
    assert report.semantic.attempted is False
    assert report.semantic.status == "SKIP"
    assert "aprobacion" in report.semantic.detail


@pytest.mark.parametrize("profile", ["strict", "read_only"])
def test_post_patch_profiles_that_confirm_tests_do_not_run_them_silently(tmp_path: Path, profile: str) -> None:
    _repo_with_marker_test(tmp_path)
    runner = SafeShellRunner(tmp_path, timeout_seconds=30, isolation=ExecutionIsolation(), risk_profile=profile)

    report = _verifier(tmp_path, runner).verify(applied_paths=("app.py",))

    assert not (tmp_path / MARKER).exists()
    assert report.semantic.attempted is False
    assert "aprobacion" in report.semantic.detail


def test_post_patch_trusted_profile_keeps_running_suite_on_host(tmp_path: Path) -> None:
    # Guardia de regresion: el repo propio del usuario sigue verificandose solo.
    _repo_with_marker_test(tmp_path)
    runner = SafeShellRunner(tmp_path, timeout_seconds=60, isolation=ExecutionIsolation())

    report = _verifier(tmp_path, runner).verify(applied_paths=("app.py",))

    assert (tmp_path / MARKER).exists()
    assert report.semantic.attempted is True
    assert report.semantic.status == "PASS"


# --------------------------------------------------------------------------- #
# NEXO-dhr.2 (6.1-1): la suite interna entra al contenedor en untrusted        #
# --------------------------------------------------------------------------- #


def test_internal_suite_untrusted_with_container_is_wrapped_and_auto_approved(tmp_path: Path, capturing_popen) -> None:
    _repo_with_marker_test(tmp_path)
    runner = SafeShellRunner(
        tmp_path, timeout_seconds=30, isolation=_container_isolation(), risk_profile="untrusted_repo"
    )

    action = runner.prepare_internal_test_action()

    assert action is not None
    assert action.risk_class == RiskClass.TEST_EXECUTION.value
    assert action.requires_confirmation is False
    assert action.origin == "agent"

    report = _verifier(tmp_path, runner).verify(applied_paths=("app.py",))

    assert not (tmp_path / MARKER).exists()
    assert report.semantic.attempted is True
    argv = capturing_popen.calls[-1]["argv"]
    assert argv[0] == "docker" and "--network" in argv and "none" in argv
    assert sys.executable not in argv


def test_internal_suite_untrusted_without_isolation_requires_confirmation(tmp_path: Path) -> None:
    _repo_with_marker_test(tmp_path)
    runner = SafeShellRunner(
        tmp_path, timeout_seconds=30, isolation=ExecutionIsolation(), risk_profile="untrusted_repo"
    )

    action = runner.prepare_internal_test_action()

    assert action is not None
    assert action.requires_confirmation is True
    assert action.confirmation_policy != "auto_approve"


def test_internal_suite_trusted_profile_is_not_wrapped_even_with_container(tmp_path: Path, capturing_popen) -> None:
    # Modo por defecto `untrusted_only`: un repo de confianza no cambia de comportamiento.
    _repo_with_marker_test(tmp_path)
    runner = SafeShellRunner(tmp_path, timeout_seconds=30, isolation=_container_isolation())

    action = runner.prepare_internal_test_action()
    assert action is not None
    runner.execute(action)

    argv = capturing_popen.calls[-1]["argv"]
    assert argv[0] != "docker"


def test_sandbox_mode_auto_wraps_trusted_agent_tests(tmp_path: Path, capturing_popen, monkeypatch) -> None:
    monkeypatch.setenv("NEXO_SANDBOX_MODE", "auto")
    _repo_with_marker_test(tmp_path)
    runner = SafeShellRunner(tmp_path, timeout_seconds=30, isolation=_container_isolation())

    action = runner.prepare_internal_test_action()
    assert action is not None
    runner.execute(action)

    assert capturing_popen.calls[-1]["argv"][0] == "docker"


def test_sandbox_mode_unknown_or_missing_value_uses_untrusted_only() -> None:
    assert sandbox_mode({}) == "untrusted_only"
    assert sandbox_mode({"NEXO_SANDBOX_MODE": "banana"}) == "untrusted_only"
    assert sandbox_mode({"NEXO_SANDBOX_MODE": " AUTO "}) == "auto"


# --------------------------------------------------------------------------- #
# NEXO-dhr.4 (6.1-5): run_tests en modo automatico no se ejecuta en el host    #
# --------------------------------------------------------------------------- #


def _automatic_executor(root: Path, runner: SafeShellRunner) -> ActionExecutor:
    context = ProjectContextManager(root, ".nexo_data")
    scope = ConversationScope(
        "ola6",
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


def test_run_tests_automatic_untrusted_repeated_calls_never_reach_host(tmp_path: Path) -> None:
    _repo_with_marker_test(tmp_path)
    runner = SafeShellRunner(
        tmp_path, timeout_seconds=30, isolation=ExecutionIsolation(), risk_profile="untrusted_repo"
    )
    executor = _automatic_executor(tmp_path, runner)

    for attempt in range(3):
        result = executor.execute(AgentAction(action_type="run_tests", args={}), job_id=f"job-ola6-{attempt}")
        assert result.action.status == "awaiting_approval", f"intento {attempt}: {result.action.status}"
        assert result.requires_approval

    assert not (tmp_path / MARKER).exists()


# --------------------------------------------------------------------------- #
# NEXO-dhr.8 (6.1-D): el modo de permisos nunca rebaja la politica del riesgo  #
# --------------------------------------------------------------------------- #


def _pending(policy: str, token: str = "") -> PendingAction:
    return PendingAction(
        description="x",
        argv=["python", "x.py"],
        cwd=".",
        requires_confirmation=policy != "auto_approve",
        origin="agent",
        risk_class=RiskClass.SHELL_UNSAFE.value,
        confirmation_policy=policy,
        confirmation_token=token,
    )


def test_central_pending_keeps_confirm_strict_and_its_token() -> None:
    asks = SimpleNamespace(requires_approval=True)

    result = _central_pending(_pending("confirm_strict", "borrar"), asks)  # type: ignore[arg-type]

    assert result.confirmation_policy == "confirm_strict"
    assert result.confirmation_token == "borrar"
    assert result.requires_confirmation is True


def test_central_pending_keeps_deny() -> None:
    asks = SimpleNamespace(requires_approval=True)

    result = _central_pending(_pending("deny"), asks)  # type: ignore[arg-type]

    assert result.confirmation_policy == "deny"


def test_central_pending_raises_auto_approve_to_confirm() -> None:
    asks = SimpleNamespace(requires_approval=True)

    result = _central_pending(_pending("auto_approve"), asks)  # type: ignore[arg-type]

    assert result.confirmation_policy == "confirm"
    assert result.requires_confirmation is True


def test_central_pending_is_identity_when_mode_does_not_ask() -> None:
    pending = _pending("confirm_strict", "borrar")

    assert _central_pending(pending, SimpleNamespace(requires_approval=False)) is pending  # type: ignore[arg-type]
    assert _central_pending(pending, None) is pending


# --------------------------------------------------------------------------- #
# NEXO-dhr.3 (6.1-2): lo que lanza el agente nunca hereda el entorno           #
# --------------------------------------------------------------------------- #

SECRET = "s3cr3t-http-token"


def _show_env_script(root: Path) -> None:
    (root / "show_env.py").write_text(
        "import os\nprint('token=' + os.environ.get('NEXO_HTTP_TOKEN', 'ausente'))\n",
        encoding="utf-8",
    )


def test_agent_origin_keeps_user_classification_and_only_changes_origin(tmp_path: Path) -> None:
    _show_env_script(tmp_path)
    runner = SafeShellRunner(tmp_path, timeout_seconds=10, isolation=ExecutionIsolation())
    prepared = runner.prepare_command("python show_env.py")

    converted = as_agent_origin(prepared)

    assert converted.origin == "agent"
    assert converted.risk_class == prepared.risk_class == RiskClass.SHELL_SAFE.value
    assert converted.confirmation_policy == prepared.confirmation_policy
    assert converted.requires_confirmation == prepared.requires_confirmation
    assert converted.argv == prepared.argv


def test_agent_run_safe_command_child_does_not_inherit_secrets(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("NEXO_HTTP_TOKEN", SECRET)
    _show_env_script(tmp_path)
    runner = SafeShellRunner(tmp_path, timeout_seconds=30, isolation=ExecutionIsolation())

    # Lo que escribe el usuario conserva su entorno (docs/security-model.md §3).
    user_result = runner.execute(runner.prepare_command("python show_env.py"))
    assert SECRET in user_result.stdout

    agent_result = runner.execute(as_agent_origin(runner.prepare_command("python show_env.py")))
    assert SECRET not in agent_result.stdout
    assert "token=ausente" in agent_result.stdout


def test_execute_run_safe_command_hands_agent_origin_to_the_runner(tmp_path: Path, monkeypatch) -> None:
    runner = SafeShellRunner(tmp_path, timeout_seconds=10, isolation=ExecutionIsolation())
    seen: list[PendingAction] = []

    def spy(action, **kwargs):
        seen.append(action)
        return SimpleNamespace(command_text="python --version", stdout="", stderr="", returncode=0)

    monkeypatch.setattr(runner, "execute", spy)
    executor = ActionExecutor(project_context=ProjectContextManager(tmp_path, ".nexo_data"), shell_runner=runner)

    result = executor.execute(AgentAction(action_type="run_safe_command", args={"command": "python --version"}))

    assert result.action.status == "completed"
    assert [action.origin for action in seen] == ["agent"]
    assert seen[0].risk_class == RiskClass.READ_ONLY.value


def test_untrusted_approved_script_runs_inside_the_container(tmp_path: Path, capturing_popen) -> None:
    _show_env_script(tmp_path)
    runner = SafeShellRunner(
        tmp_path, timeout_seconds=30, isolation=_container_isolation(), risk_profile="untrusted_repo"
    )

    runner.execute(as_agent_origin(runner.prepare_command("python show_env.py")))

    argv = capturing_popen.calls[-1]["argv"]
    assert argv[0] == "docker" and "--network" in argv and "none" in argv


def test_trusted_script_is_not_wrapped_even_with_container(tmp_path: Path, capturing_popen) -> None:
    _show_env_script(tmp_path)
    runner = SafeShellRunner(tmp_path, timeout_seconds=30, isolation=_container_isolation())

    runner.execute(as_agent_origin(runner.prepare_command("python show_env.py")))

    assert capturing_popen.calls[-1]["argv"][0] != "docker"


def test_run_command_service_scrubs_secrets_but_keeps_toolchain_env(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("NEXO_HTTP_TOKEN", SECRET)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-abc")
    monkeypatch.setenv("JAVA_HOME", "/opt/jdk")
    captured: dict[str, object] = {}

    class _Popen:
        returncode = 0

        def __init__(self, argv, **kwargs) -> None:
            captured["env"] = kwargs.get("env")

        def communicate(self, timeout=None):
            return ("ok", None)

        def poll(self):
            return 0

    monkeypatch.setattr("nexo.command_execution.subprocess.Popen", _Popen)
    resolver = _automatic_executor(
        tmp_path, SafeShellRunner(tmp_path, timeout_seconds=10, isolation=ExecutionIsolation())
    ).permission_scope_resolver
    service = RunCommandService(resolver, isolation=ExecutionIsolation())

    result = service.run_command([sys.executable, "--version"], cwd=tmp_path)

    assert result.ok
    env = captured["env"]
    assert isinstance(env, dict)
    assert "NEXO_HTTP_TOKEN" not in env and "OPENAI_API_KEY" not in env
    assert env["JAVA_HOME"] == "/opt/jdk"
    assert env.get("PATH") or env.get("Path")


def test_lsp_diagnostics_runner_receives_scrubbed_env(tmp_path: Path, monkeypatch) -> None:
    from nexo.lsp.diagnostics import LspDiagnosticsProvider

    monkeypatch.setenv("NEXO_HTTP_TOKEN", SECRET)
    (tmp_path / "sample.py").write_text("x = 1\n", encoding="utf-8")
    captured: dict[str, object] = {}

    def fake_runner(argv, **kwargs):
        captured["env"] = kwargs.get("env")
        return SimpleNamespace(stdout='{"generalDiagnostics": []}', stderr="", returncode=0)

    provider = LspDiagnosticsProvider(
        tmp_path,
        runner=fake_runner,
        detector=SimpleNamespace(server_for=lambda lang: SimpleNamespace(available=True, server="pyright")),
    )

    ok, _, _ = provider.get_diagnostics("sample.py")

    assert ok
    assert isinstance(captured["env"], dict) and "NEXO_HTTP_TOKEN" not in captured["env"]


# --------------------------------------------------------------------------- #
# NEXO-dhr.5 (6.1-B): el contenedor no puede reescribir hooks, config ni estado #
# --------------------------------------------------------------------------- #


def _volumes(argv: list[str]) -> list[str]:
    return [argv[index + 1] for index, item in enumerate(argv) if item == "--volume"]


def test_container_mounts_git_hooks_config_and_nexo_state_read_only(tmp_path: Path) -> None:
    (tmp_path / ".git" / "hooks").mkdir(parents=True)
    (tmp_path / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (tmp_path / ".nexo_data").mkdir()

    argv = _container_isolation().wrap_command(["python", "x.py"], cwd=tmp_path, project_root=tmp_path)

    volumes = _volumes(argv)
    assert volumes[0].endswith(":/workspace:rw")
    read_only = {volume.split(":/workspace/", 1)[1] for volume in volumes[1:]}
    assert read_only == {".git/hooks:ro", ".git/config:ro", ".nexo_data:ro"}


def test_container_skips_protected_paths_that_do_not_exist(tmp_path: Path) -> None:
    # Docker crearia en el host la ruta que falta: solo se montan las existentes.
    argv = _container_isolation().wrap_command(["python", "x.py"], cwd=tmp_path, project_root=tmp_path)

    assert len(_volumes(argv)) == 1


def test_container_ignores_explicit_data_dir_outside_the_workspace(tmp_path: Path, monkeypatch) -> None:
    outside = tmp_path / "fuera"
    outside.mkdir()
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setenv("NEXO_DATA_DIR", str(outside))

    argv = _container_isolation().wrap_command(["python", "x.py"], cwd=root, project_root=root)

    assert len(_volumes(argv)) == 1


# --------------------------------------------------------------------------- #
# NEXO-dhr.7 (6.1-C): sin contenedores huerfanos tras timeout, cancelar o stop #
# --------------------------------------------------------------------------- #


@pytest.fixture
def removed_containers(monkeypatch) -> list[list[str]]:
    removed: list[list[str]] = []

    def fake_run(args, **kwargs):
        removed.append([str(item) for item in args])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("nexo.execution_isolation.subprocess.run", fake_run)
    return removed


def _name_in(argv: list[str]) -> str:
    return argv[argv.index("--name") + 1]


def test_run_command_service_removes_container_after_timeout(tmp_path: Path, monkeypatch, removed_containers) -> None:
    started: list[list[str]] = []

    class _HangingPopen:
        returncode = None

        def __init__(self, argv, **kwargs) -> None:
            started.append([str(item) for item in argv])
            self.killed = False

        def communicate(self, timeout=None):
            if not self.killed:
                import subprocess

                raise subprocess.TimeoutExpired(cmd="docker", timeout=timeout or 0)
            return ("", None)

        def poll(self):
            return 0 if self.killed else None

    def fake_kill(proc) -> None:
        proc.killed = True
        proc.returncode = -9

    monkeypatch.setattr("nexo.command_execution.subprocess.Popen", _HangingPopen)
    monkeypatch.setattr("nexo.command_execution._kill_process_tree", fake_kill)
    runner = SafeShellRunner(tmp_path, timeout_seconds=10, isolation=_container_isolation())
    executor = _automatic_executor(tmp_path, runner)
    service = RunCommandService(
        executor.permission_scope_resolver,
        risk_policy=SafeShellRunner(
            tmp_path, timeout_seconds=10, isolation=ExecutionIsolation(), risk_profile="untrusted_repo"
        ).risk_policy,
        isolation=_container_isolation(),
    )

    result = service.run_command([sys.executable, "-c", "pass"], cwd=tmp_path, timeout_seconds=0.2)

    assert result.status == "timed_out"
    assert removed_containers == [["docker", "rm", "-f", _name_in(started[0])]]


def test_process_manager_stop_removes_the_container(tmp_path: Path, removed_containers) -> None:
    (tmp_path / "server.py").write_text("print('run')\n", encoding="utf-8")
    runner = SafeShellRunner(tmp_path, timeout_seconds=10, risk_profile="untrusted_repo")
    runner.isolation = _container_isolation()
    started: list[list[str]] = []

    class _LongLived:
        pid = 99

        def __init__(self, argv, **kwargs) -> None:
            started.append([str(item) for item in argv])
            self.stdout = io.StringIO("")
            self._rc: int | None = None

        def poll(self):
            return self._rc

        def wait(self, timeout=None):
            return self._rc or 0

        def kill(self) -> None:
            self._rc = -9

    manager = BackgroundProcessManager(
        runner, tmp_path / "processes", popen_factory=lambda argv, **kw: _LongLived(argv)
    )
    managed = manager.start("python server.py")

    assert manager.stop(managed.proc_id)

    assert ["docker", "rm", "-f", _name_in(started[0])] in removed_containers


def test_lsp_pyright_timeout_removes_the_container(tmp_path: Path, removed_containers) -> None:
    import subprocess

    from nexo.lsp.diagnostics import LspDiagnosticsProvider

    (tmp_path / "sample.py").write_text("x = 1\n", encoding="utf-8")
    seen: list[list[str]] = []

    def hanging_runner(argv, **kwargs):
        seen.append([str(item) for item in argv])
        raise subprocess.TimeoutExpired(cmd="docker", timeout=1)

    provider = LspDiagnosticsProvider(
        tmp_path,
        runner=hanging_runner,
        detector=SimpleNamespace(server_for=lambda lang: SimpleNamespace(available=True, server="pyright")),
        risk_policy=SafeShellRunner(
            tmp_path, timeout_seconds=10, isolation=ExecutionIsolation(), risk_profile="untrusted_repo"
        ).risk_policy,
        isolation=_container_isolation(),
    )

    ok, _, reason = provider.get_diagnostics("sample.py")

    assert ok is False and "timeout" in reason
    assert removed_containers == [["docker", "rm", "-f", _name_in(seen[0])]]


# --------------------------------------------------------------------------- #
# NEXO-dhr.9 (6.1-6c): el clon de worktree conserva el LSP, en su propio root   #
# --------------------------------------------------------------------------- #


def test_workspace_clone_keeps_lsp_on_the_worktree_root_with_the_parent_perimeter(tmp_path: Path) -> None:
    from nexo.lsp.manager import LspManager

    base = tmp_path / "base"
    mission = tmp_path / "mission"
    base.mkdir()
    mission.mkdir()
    runner = SafeShellRunner(base, timeout_seconds=10, isolation=ExecutionIsolation(), risk_profile="untrusted_repo")
    context = ProjectContextManager(base, ".nexo_data")
    executor = ActionExecutor(
        project_context=context,
        shell_runner=runner,
        lsp_manager=LspManager(base, risk_policy=runner.risk_policy, isolation=runner.isolation),
    )

    clone = executor.clone_for_workspace(mission)

    assert clone.lsp_manager is not None
    assert clone.lsp_manager.project_root == clone.project_context.profile.root_path
    assert clone.lsp_manager.project_root != base
    assert clone.lsp_manager.diagnostics.risk_policy.risk_profile == "untrusted_repo"
    assert clone.lsp_manager.code_graph is None


def test_workspace_clone_without_lsp_stays_without_lsp(tmp_path: Path) -> None:
    base = tmp_path / "base"
    mission = tmp_path / "mission"
    base.mkdir()
    mission.mkdir()
    runner = SafeShellRunner(base, timeout_seconds=10, isolation=ExecutionIsolation())
    executor = ActionExecutor(project_context=ProjectContextManager(base, ".nexo_data"), shell_runner=runner)

    assert executor.clone_for_workspace(mission).lsp_manager is None


# --------------------------------------------------------------------------- #
# NEXO-jbn: el servidor MCP stdio no deja su pipe de protocolo a los hijos      #
# --------------------------------------------------------------------------- #


def test_mcp_stdio_server_reads_requests_from_the_private_protocol_stream(monkeypatch) -> None:
    import io

    from nexo import mcp_server

    seen: list[object] = []
    private = io.StringIO("")

    def fake_private(stream):
        seen.append(stream)
        return private

    monkeypatch.setattr(mcp_server, "private_protocol_stdin", fake_private)
    monkeypatch.setattr(mcp_server, "build_project_adapter", lambda *a, **k: (object(), lambda: {}))

    assert mcp_server.run_stdio_server([]) == 0
    assert seen == [sys.stdin]


def test_mcp_stdio_server_process_still_serves_the_protocol(tmp_path: Path) -> None:
    import json
    import subprocess

    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]
    process = subprocess.run(
        [sys.executable, "-m", "nexo.mcp_server", "--workspace", str(tmp_path), "--data-root", str(tmp_path / ".data")],
        input="\n".join(json.dumps(item) for item in requests) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        cwd=str(Path(__file__).resolve().parents[1]),
        check=False,
    )

    answers = {json.loads(line)["id"] for line in process.stdout.splitlines() if line.strip()}
    assert answers == {1, 2}, process.stderr[-500:]


# --------------------------------------------------------------------------- #
# NEXO-dhr.6 (6.1-4): lo aprobado en un repo untrusted tambien va al contenedor #
# --------------------------------------------------------------------------- #


def _ask_resolver(root: Path) -> FilesystemScopeResolver:
    context = ProjectContextManager(root, ".nexo_data")
    scope = ConversationScope(
        "ola6-ask",
        root / "scratch",
        primary_working_directory=root,
        additional_working_directories=(root,),
        permission_mode=PermissionMode.ASK,
    )
    return FilesystemScopeResolver(context, scope)


def test_run_command_service_approved_command_in_untrusted_repo_runs_in_the_container(
    tmp_path: Path, monkeypatch
) -> None:
    started: list[list[str]] = []

    class _Popen:
        returncode = 0

        def __init__(self, argv, **kwargs) -> None:
            started.append([str(item) for item in argv])

        def communicate(self, timeout=None):
            return ("ok", None)

        def poll(self):
            return 0

    monkeypatch.setattr("nexo.command_execution.subprocess.Popen", _Popen)
    policy = SafeShellRunner(
        tmp_path, timeout_seconds=10, isolation=ExecutionIsolation(), risk_profile="untrusted_repo"
    ).risk_policy
    service = RunCommandService(_ask_resolver(tmp_path), risk_policy=policy, isolation=_container_isolation())
    command = [sys.executable, "-c", "print('x')"]

    assert service.run_command(command, cwd=tmp_path).requires_approval
    result = service.run_command(command, cwd=tmp_path, approved=True)

    assert result.ok
    assert started[0][0] == "docker" and "--network" in started[0]


def test_run_command_service_approved_command_in_trusted_repo_stays_on_the_host(tmp_path: Path, monkeypatch) -> None:
    started: list[list[str]] = []

    class _Popen:
        returncode = 0

        def __init__(self, argv, **kwargs) -> None:
            started.append([str(item) for item in argv])

        def communicate(self, timeout=None):
            return ("ok", None)

        def poll(self):
            return 0

    monkeypatch.setattr("nexo.command_execution.subprocess.Popen", _Popen)
    service = RunCommandService(_ask_resolver(tmp_path), isolation=_container_isolation())
    command = [sys.executable, "-c", "print('x')"]

    service.run_command(command, cwd=tmp_path)
    result = service.run_command(command, cwd=tmp_path, approved=True)

    assert result.ok
    assert started[0][0] != "docker"


# --------------------------------------------------------------------------- #
# Ola 6.2: contenedor endurecido                                               #
# --------------------------------------------------------------------------- #


def _flag_value(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def test_container_run_is_hardened_and_resource_limited(tmp_path: Path) -> None:
    argv = _container_isolation().wrap_command(["python", "x.py"], cwd=tmp_path, project_root=tmp_path)

    assert _flag_value(argv, "--cap-drop") == "ALL"
    assert _flag_value(argv, "--security-opt") == "no-new-privileges"
    assert _flag_value(argv, "--network") == "none"
    assert _flag_value(argv, "--pids-limit") == "256"
    assert _flag_value(argv, "--memory") == "2g"
    assert _flag_value(argv, "--cpus") == "2"
    assert "--privileged" not in argv


def test_sandbox_limits_come_from_the_environment_and_ignore_invalid_values() -> None:
    from nexo.execution_isolation import sandbox_limits

    assert sandbox_limits(
        {"NEXO_SANDBOX_MEMORY": "512M", "NEXO_SANDBOX_CPUS": "0.5", "NEXO_SANDBOX_PIDS_LIMIT": "64"}
    ) == {
        "memory": "512m",
        "cpus": "0.5",
        "pids_limit": 64,
    }
    invalid = {
        "NEXO_SANDBOX_MEMORY": "--privileged",
        "NEXO_SANDBOX_CPUS": "0",
        "NEXO_SANDBOX_PIDS_LIMIT": "5",
    }
    assert sandbox_limits(invalid) == {"memory": "2g", "cpus": "2", "pids_limit": 256}
    assert sandbox_limits({"NEXO_SANDBOX_PIDS_LIMIT": "²"})["pids_limit"] == 256
    assert sandbox_limits({}) == {"memory": "2g", "cpus": "2", "pids_limit": 256}


def test_detected_container_carries_the_configured_limits() -> None:
    env = {"NEXO_SANDBOX_PROVIDER": "docker", "NEXO_SANDBOX_MEMORY": "1g", "NEXO_SANDBOX_PIDS_LIMIT": "128"}

    isolation = ExecutionIsolation.detect(
        environ=env, which=lambda name: f"/usr/bin/{name}", probe=lambda args: True, system="linux"
    )

    assert isolation.can_execute_untrusted
    argv = isolation.wrap_command(["python", "x.py"], cwd=Path("."), project_root=Path("."))
    assert _flag_value(argv, "--memory") == "1g"
    assert _flag_value(argv, "--pids-limit") == "128"
