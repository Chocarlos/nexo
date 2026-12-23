"""Regresiones del informe #25 (06-10-2026): fugas del perimetro de aislamiento.

Cubre los items 1.1/2.1/3.1/3.2 del plan de accion:

- RunCommandService consulta el perfil de riesgo del repo (no el modo de
  permisos) y fail-close en automatico para untrusted sin aislamiento real.
- Con provider real disponible, la ejecucion automatica de un repo untrusted se
  envuelve en el contenedor (argv docker run --network none).
- La salida de comandos se redacta siempre (ver tambien
  test_filesystem_services.py::test_automatic_command_output_is_redacted...).
- execute_run_safe_command ya no fuerza el bypass con approved=True cuando el
  repo es untrusted sin aislamiento: cae al circuito de aprobacion del runner.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.agent_actions import ActionExecutor, AgentAction
from nexo.command_execution import RunCommandService
from nexo.conversation_scope import ConversationScope, PermissionMode
from nexo.execution_isolation import ExecutionIsolation
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.process_manager import BackgroundProcessManager
from nexo.project_context import ProjectContextManager
from nexo.risk_policy import ProjectRiskPolicy
from nexo.shell_runner import SafeShellRunner


def _automatic_resolver(root: Path) -> FilesystemScopeResolver:
    context = ProjectContextManager(root, ".nexo_data")
    scope = ConversationScope(
        "informe25",
        root / "scratch",
        primary_working_directory=root,
        additional_working_directories=(root,),
        permission_mode=PermissionMode.AUTOMATIC,
        automatic_warning_accepted=True,
    )
    return FilesystemScopeResolver(context, scope)


def _untrusted_policy(root: Path) -> ProjectRiskPolicy:
    return ProjectRiskPolicy.load(root, risk_profile="untrusted_repo")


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


def test_automatic_untrusted_repo_without_isolation_requires_approval(tmp_path: Path) -> None:
    resolver = _automatic_resolver(tmp_path)
    service = RunCommandService(
        resolver,
        risk_policy=_untrusted_policy(tmp_path),
        isolation=ExecutionIsolation(),
    )
    command = [sys.executable, "-c", "print('host-exec')"]

    first = service.run_command(command, cwd=tmp_path)

    assert first.status == "needs_approval"
    assert first.requires_approval
    assert first.artifacts["untrusted_fail_closed"] is True
    assert "untrusted_repo" in str(first.artifacts["reason"])

    # La aprobacion explicita del humano conserva el circuito de snapshot.
    second = service.run_command(command, cwd=tmp_path, approved=True)
    assert second.ok
    assert "host-exec" in second.output


def test_automatic_untrusted_repo_with_container_provider_wraps_argv(tmp_path: Path) -> None:
    resolver = _automatic_resolver(tmp_path)
    service = RunCommandService(
        resolver,
        risk_policy=_untrusted_policy(tmp_path),
        isolation=_container_isolation(),
    )
    captured: dict[str, object] = {}

    class _FakePopen:
        returncode = 0

        def __init__(self, argv, **kwargs) -> None:
            captured["argv"] = list(argv)
            captured["cwd"] = kwargs.get("cwd")

        def communicate(self, timeout=None):
            return ("container-ok", None)

        def poll(self):
            return 0

    import nexo.command_execution as command_execution

    original_popen = command_execution.subprocess.Popen
    command_execution.subprocess.Popen = _FakePopen  # type: ignore[assignment]
    try:
        result = service.run_command([sys.executable, "-c", "print('x')"], cwd=tmp_path)
    finally:
        command_execution.subprocess.Popen = original_popen

    assert result.ok
    argv = [str(item) for item in captured["argv"]]  # type: ignore[arg-type]
    assert argv[0] == "docker"
    assert "--network" in argv and "none" in argv
    # El interprete del host se normaliza al python del contenedor.
    assert sys.executable not in argv
    root = Path(str(resolver.project_context.profile.root_path)).resolve()
    assert captured["cwd"] == str(root)


def test_run_safe_command_untrusted_without_isolation_falls_back_to_approval(tmp_path: Path) -> None:
    # Informe #25 3.2: approved=True forzado ya no compra ejecucion directa en
    # host para un repo untrusted sin aislamiento; la accion cae al circuito
    # normal del runner y queda awaiting_approval.
    (tmp_path / "marker_script.py").write_text(
        "from pathlib import Path\nPath('marker.txt').write_text('x')\n",
        encoding="utf-8",
    )
    resolver = _automatic_resolver(tmp_path)
    # Sin tier inyectado el runner detectaria el de esta maquina (WSL2 con bubblewrap la deja correr aislada).
    runner = SafeShellRunner(
        tmp_path, timeout_seconds=10, risk_profile="untrusted_repo", isolation=ExecutionIsolation()
    )
    service = RunCommandService(resolver, risk_policy=runner.risk_policy, isolation=runner.isolation)
    executor = ActionExecutor(
        project_context=resolver.project_context,
        shell_runner=runner,
        permission_scope_resolver=resolver,
        run_command_service=service,
    )

    result = executor.execute(
        AgentAction(action_type="run_safe_command", args={"command": "python marker_script.py"}),
        job_id="job-informe25",
    )

    assert result.action.status == "awaiting_approval"
    assert not (tmp_path / "marker.txt").exists()


class _MgrFakePopen:
    pid = 4321

    def __init__(self, argv, **kwargs) -> None:
        self.argv = [str(item) for item in argv]
        self._returncode: int | None = None
        self.stdout = io.StringIO("arranque\n")

    def poll(self):
        return self._returncode

    def wait(self, timeout=None):
        return self._returncode or 0

    def terminate(self) -> None:
        self._returncode = -15

    def kill(self) -> None:
        self._returncode = -9


def test_background_process_manager_refuses_untrusted_without_isolation(tmp_path: Path) -> None:
    # Informe #25 1.3: faltaba la consulta del perfil de riesgo; un proceso de
    # larga vida es la persistencia ideal para un repo malicioso.
    (tmp_path / "server.py").write_text("print('run')\n", encoding="utf-8")
    # Sin tier inyectado el runner detectaria el de esta maquina (WSL2 con bubblewrap permite arrancar aislado).
    runner = SafeShellRunner(
        tmp_path, timeout_seconds=10, risk_profile="untrusted_repo", isolation=ExecutionIsolation()
    )

    def factory(argv, **kwargs):
        raise AssertionError("no debe llegarse a arrancar ningun proceso")

    manager = BackgroundProcessManager(runner, tmp_path / "processes", popen_factory=factory)
    with pytest.raises(ValueError, match="untrusted_repo"):
        manager.start("python server.py")


def test_background_process_manager_wraps_untrusted_with_container(tmp_path: Path) -> None:
    (tmp_path / "server.py").write_text("print('run')\n", encoding="utf-8")
    runner = SafeShellRunner(tmp_path, timeout_seconds=10, risk_profile="untrusted_repo")
    runner.isolation = _container_isolation()
    captured: list[list[str]] = []

    def factory(argv, **kwargs):
        proc = _MgrFakePopen(argv, **kwargs)
        captured.append(proc.argv)
        return proc

    manager = BackgroundProcessManager(runner, tmp_path / "processes", popen_factory=factory)
    managed = manager.start("python server.py")

    assert captured, "el proceso debio arrancar"
    argv = captured[0]
    assert argv[0] == "docker"
    assert "--network" in argv and "none" in argv
    manager.stop(managed.proc_id)


def test_lsp_diagnostics_blocked_for_untrusted_without_isolation(tmp_path: Path) -> None:
    # Informe #25 1.2: tsc/pyright parsean configuracion del repo (tsconfig con
    # plugins); en un repo untrusted sin aislamiento real no corren en host.
    from nexo.lsp.diagnostics import LspDiagnosticsProvider

    (tmp_path / "app.ts").write_text("const x: number = 'no';\n", encoding="utf-8")
    (tmp_path / "data.json").write_text("{invalid", encoding="utf-8")
    provider = LspDiagnosticsProvider(
        tmp_path,
        risk_policy=_untrusted_policy(tmp_path),
        isolation=ExecutionIsolation(),
    )

    ok, diagnostics, reason = provider.get_diagnostics("app.ts")
    assert ok is False
    assert diagnostics == ()
    assert "untrusted_repo" in reason

    ok_ws, _, reason_ws = provider.get_workspace_diagnostics()
    assert ok_ws is False
    assert "untrusted_repo" in reason_ws

    # La validacion nativa (sin subprocess) sigue disponible.
    ok_json, json_diags, _ = provider.get_diagnostics("data.json")
    assert ok_json is True
    assert len(json_diags) == 1


def test_lsp_pyright_wrapped_for_untrusted_with_container(tmp_path: Path) -> None:
    from nexo.lsp.diagnostics import LspDiagnosticsProvider

    (tmp_path / "sample.py").write_text("x = 1\n", encoding="utf-8")
    captured: dict[str, object] = {}

    def fake_runner(argv, **kwargs):
        captured["argv"] = [str(item) for item in argv]
        captured["cwd"] = kwargs.get("cwd")
        return SimpleNamespace(stdout='{"generalDiagnostics": []}', stderr="", returncode=0)

    provider = LspDiagnosticsProvider(
        tmp_path,
        runner=fake_runner,
        detector=SimpleNamespace(server_for=lambda lang: SimpleNamespace(available=True, server="pyright")),
        risk_policy=_untrusted_policy(tmp_path),
        isolation=_container_isolation(),
    )

    ok, diagnostics, reason = provider.get_diagnostics("sample.py")

    assert ok is True
    assert diagnostics == ()
    argv = [str(item) for item in captured["argv"]]  # type: ignore[arg-type]
    assert argv[0] == "docker"
    assert "pyright" in argv
    assert "--network" in argv and "none" in argv


def test_lsp_tsc_wrapped_for_untrusted_with_container(tmp_path: Path, monkeypatch) -> None:
    import nexo.lsp.multilang as multilang

    monkeypatch.setattr(multilang.shutil, "which", lambda name: "/usr/bin/tsc" if name == "tsc" else None)
    (tmp_path / "tsconfig.json").write_text("{}", encoding="utf-8")
    (tmp_path / "app.ts").write_text("const x: number = 1;\n", encoding="utf-8")
    captured: dict[str, object] = {}

    def fake_runner(argv, **kwargs):
        captured["argv"] = [str(item) for item in argv]
        captured["cwd"] = kwargs.get("cwd")
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    from nexo.lsp.diagnostics import LspDiagnosticsProvider

    provider = LspDiagnosticsProvider(
        tmp_path,
        runner=fake_runner,
        risk_policy=_untrusted_policy(tmp_path),
        isolation=_container_isolation(),
    )

    ok, diagnostics, reason = provider.get_diagnostics("app.ts")

    assert ok is True
    assert diagnostics == ()
    argv = [str(item) for item in captured["argv"]]  # type: ignore[arg-type]
    assert argv[0] == "docker"
    assert "tsc" in argv


def test_automatic_action_does_not_approve_stricter_service_preview(tmp_path: Path, monkeypatch) -> None:
    # A stale/trusted runner must not approve a stricter service on the user's behalf.
    resolver = _automatic_resolver(tmp_path)
    runner = SafeShellRunner(tmp_path, timeout_seconds=10, risk_profile="developer")
    service = RunCommandService(resolver, risk_policy=_untrusted_policy(tmp_path), isolation=ExecutionIsolation())
    command = "python -c \"print('must-not-run')\""
    assert service.run_command(command).requires_approval

    def forbidden(*args, **kwargs):
        raise AssertionError("automatic action must not spend a pending human approval")

    monkeypatch.setattr("nexo.command_execution.subprocess.Popen", forbidden)
    executor = ActionExecutor(
        project_context=resolver.project_context,
        shell_runner=runner,
        permission_scope_resolver=resolver,
        run_command_service=service,
    )
    result = executor.execute(AgentAction(action_type="run_safe_command", args={"command": command}))
    assert result.action.status == "awaiting_approval"
    assert result.requires_approval


def test_workspace_clone_preserves_untrusted_service_and_readonly_veto(tmp_path: Path) -> None:
    from nexo.execution_capabilities import capability_scope
    from nexo.mission_mode import MissionMode

    root = tmp_path / "base"
    mission = tmp_path / "mission"
    root.mkdir()
    mission.mkdir()
    resolver = _automatic_resolver(root)
    runner = SafeShellRunner(root, timeout_seconds=10, risk_profile="untrusted_repo")
    runner.isolation = ExecutionIsolation()
    clone = ActionExecutor(
        project_context=resolver.project_context,
        shell_runner=runner,
        permission_scope_resolver=resolver,
    ).clone_for_workspace(mission)
    assert clone.run_command_service is not None
    assert clone.run_command_service.risk_policy.risk_profile == "untrusted_repo"
    assert clone.run_command_service.isolation is runner.isolation
    command = [sys.executable, "-c", "print('forbidden')"]
    assert clone.run_command_service.run_command(command).requires_approval
    for mode in (MissionMode.EXPLORE, MissionMode.PLAN, MissionMode.REVIEW):
        with capability_scope(mode):
            result = clone.run_command_service.run_command(command, approved=True)
            assert result.status == "blocked"
