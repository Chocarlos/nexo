"""La deteccion del tier de aislamiento es perezosa: crear un motor no sondea WSL2.

`wsl.exe --exec` arranca la distro parada (hasta 25 s de sondeo) y bloqueaba tanto el arranque del sidecar como el
primer comando de cada conversacion nueva, aunque un repo de confianza con el modo por defecto nunca use el tier.
"""

from __future__ import annotations

import io
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.core import ChatbotEngine
from nexo.execution_isolation import ExecutionIsolation, known_isolation
from nexo.process_manager import BackgroundProcessManager
from nexo.shell_runner import SafeShellRunner

_TIER = ExecutionIsolation(
    kind="wsl2",
    provider="wsl2",
    available=True,
    fs_isolated=True,
    net_isolated=True,
    proc_limited=True,
    wrapper_ready=True,
)


@pytest.fixture
def detections(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Cuenta las detecciones reales; ninguna prueba de este archivo debe tocar `wsl.exe`."""
    calls: list[int] = []

    def fake_detect(cls: type[ExecutionIsolation], **_kwargs: object) -> ExecutionIsolation:
        calls.append(1)
        return _TIER

    monkeypatch.setattr(ExecutionIsolation, "detect", classmethod(fake_detect))
    monkeypatch.delenv("NEXO_SANDBOX_MODE", raising=False)
    monkeypatch.delenv("NEXO_SANDBOX_PROVIDER", raising=False)
    return calls


def test_building_a_runner_does_not_probe_the_tier(tmp_path: Path, detections: list[int]) -> None:
    runner = SafeShellRunner(tmp_path, timeout_seconds=10)

    assert detections == []
    assert runner.isolation_if_known is None


def test_first_use_detects_once_and_memoizes(tmp_path: Path, detections: list[int]) -> None:
    runner = SafeShellRunner(tmp_path, timeout_seconds=10)

    assert runner.isolation is _TIER
    assert runner.isolation is _TIER
    assert runner.isolation_if_known is _TIER
    assert detections == [1]


def test_an_injected_tier_is_used_as_is_and_never_detected(tmp_path: Path, detections: list[int]) -> None:
    injected = ExecutionIsolation(reason="inyectado")
    runner = SafeShellRunner(tmp_path, timeout_seconds=10, isolation=injected)

    assert runner.isolation is injected
    assert runner.isolation_if_known is injected
    assert detections == []


def test_assigning_a_tier_replaces_the_detection(tmp_path: Path, detections: list[int]) -> None:
    runner = SafeShellRunner(tmp_path, timeout_seconds=10)
    other = ExecutionIsolation(reason="otro")

    runner.isolation = other

    assert runner.isolation is other
    assert detections == []


def test_threads_racing_for_the_first_use_probe_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def slow_detect(cls: type[ExecutionIsolation], **_kwargs: object) -> ExecutionIsolation:
        calls.append(1)
        time.sleep(0.2)
        return _TIER

    monkeypatch.setattr(ExecutionIsolation, "detect", classmethod(slow_detect))
    runner = SafeShellRunner(tmp_path, timeout_seconds=10)
    seen: list[ExecutionIsolation] = []
    gate = threading.Barrier(8)

    def worker() -> None:
        gate.wait()
        seen.append(runner.isolation)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert calls == [1]
    assert len(seen) == 8 and all(item is _TIER for item in seen)


def test_a_trusted_repo_in_the_default_mode_never_needs_the_tier(tmp_path: Path, detections: list[int]) -> None:
    runner = SafeShellRunner(tmp_path, timeout_seconds=10)

    assert runner.untrusted_without_real_isolation() is False
    assert runner._isolates_agent_runs() is False
    assert detections == []


@pytest.mark.parametrize(
    ("profile", "mode"),
    [("untrusted_repo", None), ("", "strict"), ("", "auto")],
)
def test_a_repo_or_mode_that_asks_for_isolation_does_probe_the_tier(
    tmp_path: Path, detections: list[int], monkeypatch: pytest.MonkeyPatch, profile: str, mode: str | None
) -> None:
    if mode is not None:
        monkeypatch.setenv("NEXO_SANDBOX_MODE", mode)
    runner = SafeShellRunner(tmp_path, timeout_seconds=10, risk_profile=profile)

    assert runner._isolates_agent_runs() is True
    assert detections == [1]


class _FakePopen:
    pid = 4321

    def __init__(self, argv, **_kwargs) -> None:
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


def test_starting_a_background_process_in_a_trusted_repo_does_not_probe_the_tier(
    tmp_path: Path, detections: list[int]
) -> None:
    (tmp_path / "server.py").write_text("print('run')\n", encoding="utf-8")
    runner = SafeShellRunner(tmp_path, timeout_seconds=10)
    started: list[list[str]] = []

    def factory(argv, **kwargs):
        proc = _FakePopen(argv, **kwargs)
        started.append(proc.argv)
        return proc

    manager = BackgroundProcessManager(runner, tmp_path / "processes", popen_factory=factory)
    managed = manager.start("python server.py")

    assert started and started[0][0] != "wsl.exe"
    assert detections == []
    manager.stop(managed.proc_id)


def test_services_inherit_only_a_tier_the_runner_already_knows(tmp_path: Path, detections: list[int]) -> None:
    runner = SafeShellRunner(tmp_path, timeout_seconds=10)

    assert known_isolation(runner) is None
    assert detections == []

    assert runner.isolation is _TIER
    assert known_isolation(runner) is _TIER


def test_known_isolation_falls_back_to_the_attribute_of_a_test_double() -> None:
    double = SimpleNamespace(isolation=_TIER)

    assert known_isolation(double) is _TIER
    assert known_isolation(SimpleNamespace()) is None
    assert known_isolation(None) is None


def test_creating_a_real_engine_does_not_probe_the_tier(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(cls: type[ExecutionIsolation], **_kwargs: object) -> ExecutionIsolation:
        raise AssertionError("crear el motor no debe sondear WSL2")

    monkeypatch.setattr(ExecutionIsolation, "detect", classmethod(boom))
    monkeypatch.delenv("NEXO_SANDBOX_MODE", raising=False)
    monkeypatch.delenv("NEXO_SANDBOX_PROVIDER", raising=False)
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")
    root = tmp_path / "repo"
    root.mkdir()
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")

    engine = ChatbotEngine.create_for_conversation(
        conversation_id="lazy-isolation",
        data_root=tmp_path / "data",
        primary_working_directory=root,
        open_as_project=True,
        resume_jobs=False,
    )

    assert engine.shell_runner.isolation_if_known is None


def test_a_tier_injected_while_the_probe_runs_is_not_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probing = threading.Event()
    release = threading.Event()

    def blocked_detect(cls: type[ExecutionIsolation], **_kwargs: object) -> ExecutionIsolation:
        probing.set()
        release.wait(timeout=5)
        return _TIER

    monkeypatch.setattr(ExecutionIsolation, "detect", classmethod(blocked_detect))
    runner = SafeShellRunner(tmp_path, timeout_seconds=10)
    injected = ExecutionIsolation(reason="inyectado durante el sondeo")
    seen: list[ExecutionIsolation] = []
    reader = threading.Thread(target=lambda: seen.append(runner.isolation))
    reader.start()
    assert probing.wait(timeout=5)

    runner.isolation = injected
    release.set()
    reader.join(timeout=5)

    assert seen == [injected]
    assert runner.isolation is injected


def _scope_resolver(root: Path):
    from nexo.conversation_scope import ConversationScope, PermissionMode
    from nexo.filesystem_scope import FilesystemScopeResolver
    from nexo.project_context import ProjectContextManager

    context = ProjectContextManager(root, ".nexo_data")
    scope = ConversationScope(
        "lazy-isolation",
        root / "scratch",
        primary_working_directory=root,
        additional_working_directories=(root,),
        permission_mode=PermissionMode.AUTOMATIC,
        automatic_warning_accepted=True,
    )
    return FilesystemScopeResolver(context, scope)


def _racing_detect(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Primer sondeo lento con tier real, cualquier otro rapido y sin tier: si dos hilos sondean, discrepan."""
    calls: list[int] = []
    lock = threading.Lock()

    def detect(cls: type[ExecutionIsolation], **_kwargs: object) -> ExecutionIsolation:
        with lock:
            calls.append(1)
            first = len(calls) == 1
        if first:
            time.sleep(0.3)
            return _TIER
        return ExecutionIsolation()

    monkeypatch.setattr(ExecutionIsolation, "detect", classmethod(detect))
    return calls


def _race(read) -> list[object]:
    seen: list[object] = []
    gate = threading.Barrier(6)

    def worker() -> None:
        gate.wait()
        seen.append(read())

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return seen


def test_run_command_service_threads_racing_for_the_first_use_see_one_tier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nexo.command_execution import RunCommandService

    calls = _racing_detect(monkeypatch)
    service = RunCommandService(_scope_resolver(tmp_path))

    seen = _race(lambda: service.isolation)

    assert calls == [1]
    assert all(item is _TIER for item in seen)


def test_lsp_provider_threads_racing_for_the_first_use_see_one_tier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nexo.lsp.diagnostics import LspDiagnosticsProvider

    calls = _racing_detect(monkeypatch)
    provider = LspDiagnosticsProvider(tmp_path)

    seen = _race(provider._isolation_ready)

    assert calls == [1]
    assert all(item is _TIER for item in seen)


def test_the_background_probe_resolves_the_tier_without_blocking_the_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probing = threading.Event()
    release = threading.Event()

    def slow_detect(cls: type[ExecutionIsolation], **_kwargs: object) -> ExecutionIsolation:
        probing.set()
        release.wait(timeout=5)
        return _TIER

    monkeypatch.setattr(ExecutionIsolation, "detect", classmethod(slow_detect))
    runner = SafeShellRunner(tmp_path, timeout_seconds=10)

    started = time.monotonic()
    runner.resolve_isolation_in_background()
    runner.resolve_isolation_in_background()  # idempotente: no lanza un segundo hilo
    assert time.monotonic() - started < 1
    assert probing.wait(timeout=5)
    assert runner.isolation_if_known is None  # sigue sondeando: quien llama no esperó

    release.set()
    deadline = time.monotonic() + 5
    while runner.isolation_if_known is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert runner.isolation_if_known is _TIER


def test_whoever_needs_the_tier_while_the_background_probe_runs_waits_for_that_same_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    probing = threading.Event()

    def slow_detect(cls: type[ExecutionIsolation], **_kwargs: object) -> ExecutionIsolation:
        calls.append(1)
        probing.set()
        time.sleep(0.3)
        return _TIER

    monkeypatch.setattr(ExecutionIsolation, "detect", classmethod(slow_detect))
    runner = SafeShellRunner(tmp_path, timeout_seconds=10)
    runner.resolve_isolation_in_background()
    assert probing.wait(timeout=5)

    assert runner.isolation is _TIER
    assert calls == [1]


def test_a_failing_background_probe_is_swallowed_and_the_first_real_use_detects_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[int] = []

    def flaky_detect(cls: type[ExecutionIsolation], **_kwargs: object) -> ExecutionIsolation:
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("wsl.exe no responde")
        return _TIER

    monkeypatch.setattr(ExecutionIsolation, "detect", classmethod(flaky_detect))
    runner = SafeShellRunner(tmp_path, timeout_seconds=10)
    runner.resolve_isolation_in_background()
    deadline = time.monotonic() + 5
    while len(attempts) < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.05)

    assert runner.isolation_if_known is None
    assert runner.isolation is _TIER
    assert attempts == [1, 1]


@pytest.mark.parametrize("value", ["0", "false", "no", "off"])
def test_the_sidecar_can_opt_out_of_the_background_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, detections: list[int], value: str
) -> None:
    from nexo.bridge import WARM_ISOLATION_ENV, _probe_isolation_in_background

    monkeypatch.setenv(WARM_ISOLATION_ENV, value)
    runner = SafeShellRunner(tmp_path, timeout_seconds=10)

    _probe_isolation_in_background(SimpleNamespace(shell_runner=runner))
    time.sleep(0.1)

    assert detections == []
    assert runner.isolation_if_known is None


def test_the_sidecar_probes_in_the_background_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, detections: list[int]
) -> None:
    from nexo.bridge import WARM_ISOLATION_ENV, _probe_isolation_in_background

    monkeypatch.delenv(WARM_ISOLATION_ENV, raising=False)
    runner = SafeShellRunner(tmp_path, timeout_seconds=10)

    _probe_isolation_in_background(SimpleNamespace(shell_runner=runner))
    deadline = time.monotonic() + 5
    while runner.isolation_if_known is None and time.monotonic() < deadline:
        time.sleep(0.01)

    assert runner.isolation_if_known is _TIER
    assert detections == [1]
    _probe_isolation_in_background(SimpleNamespace())  # un motor sin runner no rompe nada
