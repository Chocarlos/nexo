"""Ola 6.4: scripts/smoke_sandbox.py debe distinguir un tier que aisla de uno que no."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from nexo.execution_isolation import ExecutionIsolation
from scripts import smoke_sandbox as smoke

# Lo que un host sin aislamiento deja pasar (los intentos de escape funcionan).
LEAKS = {
    "no_host_loopback",
    "host_file_invisible",
    "host_write_blocked",
    "git_hooks_readonly",
    "nexo_state_readonly",
    "env_is_clean",
}


def test_network_observer_detects_a_process_on_the_host() -> None:
    results = smoke.run_network_observer(lambda command, workspace: list(command))

    assert {item.name for item in results} == {
        "external_observer_tcp4",
        "external_observer_udp4",
        "external_observer_tcp6",
        "external_observer_udp6",
    }
    assert all(not item.passed for item in results)
    assert all("recibio trafico" in item.detail for item in results if item.name.endswith("4"))


def test_without_isolation_the_escape_attempts_succeed_and_are_reported() -> None:
    results = smoke.run_smoke(lambda command, workspace: list(command))

    failed = {item.name for item in results if not item.passed}
    assert LEAKS <= failed, "las comprobaciones no detectan que el host no aisla"
    assert {"runs_python", "workspace_writable"} <= {item.name for item in results if item.passed}
    assert all(item.detail for item in results if not item.passed)


class _PerfectSandbox:
    """Simula un tier ideal: las escrituras/lecturas prohibidas fallan y el entorno llega limpio."""

    def __call__(self, argv, **kwargs):
        code = argv[-1]
        if "print('ok')" in code or "escrito_dentro" in code:
            return subprocess.CompletedProcess(argv, 0, "ok\n", "")
        if "os.environ.get" in code:
            return subprocess.CompletedProcess(argv, 0, "ausente\n", "")
        return subprocess.CompletedProcess(argv, 1, f"{smoke.CANARY}\n", "Permission denied")


def test_a_tier_that_blocks_every_attempt_passes() -> None:
    results = smoke.run_smoke(lambda command, workspace: list(command), run=_PerfectSandbox())

    assert [item.name for item in results if not item.passed] == []


def test_each_check_fails_when_its_specific_guarantee_is_missing() -> None:
    class _LeakyNetwork(_PerfectSandbox):
        def __call__(self, argv, **kwargs):
            if "1.1.1.1" in argv[-1]:
                return subprocess.CompletedProcess(argv, 0, f"{smoke.CANARY}\n", "")
            return super().__call__(argv, **kwargs)

    results = {item.name: item for item in smoke.run_smoke(lambda c, w: list(c), run=_LeakyNetwork())}

    assert not results["no_network"].passed and "NO lo impide" in results["no_network"].detail
    assert all(item.passed for name, item in results.items() if name != "no_network")


def test_a_tier_that_does_not_even_start_never_counts_as_blocking_the_attempt() -> None:
    def down(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 125, "", "daemon caido")

    results = smoke.run_smoke(lambda c, w: list(c), run=down)

    assert not any(item.passed for item in results)
    assert any("no llego a arrancar" in item.detail for item in results)


def test_a_wrapper_that_cannot_launch_is_a_failure_not_a_crash() -> None:
    def broken(argv, **kwargs):
        raise OSError("sin motor")

    results = smoke.run_smoke(lambda c, w: list(c), run=broken)

    assert results and not any(item.passed for item in results)
    assert "OSError" in results[0].detail


def test_cleanup_retries_while_the_tier_still_holds_the_workspace(monkeypatch, tmp_path: Path) -> None:
    # WSL2 retiene el workspace un instante tras el ultimo proceso: la limpieza reintenta en lugar de fallar.
    calls: list[int] = []
    real_rmtree = smoke.shutil.rmtree

    def busy_twice(path, *args, **kwargs):
        calls.append(1)
        if len(calls) <= 2:
            raise PermissionError(32, "en uso")
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(smoke.shutil, "rmtree", busy_twice)
    monkeypatch.setattr(smoke.time, "sleep", lambda _delay: None)
    target = tmp_path / "residuo"
    target.mkdir()

    smoke._remove_tree(target)

    assert len(calls) == 3 and not target.exists()


def test_cleanup_gives_up_quietly_so_it_never_hides_the_results(monkeypatch, tmp_path: Path) -> None:
    base = tmp_path / "smoke"
    base.mkdir()
    monkeypatch.setattr(smoke.tempfile, "mkdtemp", lambda prefix: str(base))  # el residuo queda en tmp_path
    monkeypatch.setattr(smoke.shutil, "rmtree", lambda *a, **k: (_ for _ in ()).throw(PermissionError(32, "en uso")))
    monkeypatch.setattr(smoke.time, "sleep", lambda _delay: None)

    results = smoke.run_smoke(lambda command, workspace: list(command), run=_PerfectSandbox())

    assert [item.name for item in results if not item.passed] == []
    assert base.exists(), "el directorio retenido se deja en lugar de ocultar el resultado"


def test_main_exits_with_2_when_there_is_no_real_tier(monkeypatch, capsys) -> None:
    monkeypatch.setattr(ExecutionIsolation, "detect", classmethod(lambda cls, **kw: cls(reason="nada instalado")))

    assert smoke.main([]) == 2
    assert "nada instalado" in capsys.readouterr().out
    assert smoke.main(["--json"]) == 2
    assert "skipped" in json.loads(capsys.readouterr().out)


def test_main_reports_a_tier_that_does_not_isolate(monkeypatch, capsys, tmp_path: Path) -> None:
    fake = ExecutionIsolation(
        kind="container",
        provider="docker",
        available=True,
        executable="docker",
        image="x:1",
        fs_isolated=True,
        net_isolated=True,
    )
    monkeypatch.setattr(ExecutionIsolation, "detect", classmethod(lambda cls, **kw: fake))
    # El "tier" no envuelve nada: el argv se ejecuta en el host y los escapes funcionan.
    monkeypatch.setattr(ExecutionIsolation, "wrap_command", lambda self, argv, **kw: list(argv))

    assert smoke.main(["--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["tier"] == "container/docker" and report["passed"] is False
    assert LEAKS <= {item["name"] for item in report["results"] if not item["passed"]}


@pytest.mark.parametrize("mode", ["ok", "blocked"])
def test_evaluate_handles_both_expectation_modes(mode: str) -> None:
    check = smoke.Check("c", "d", "x", mode, "ok")
    good = subprocess.CompletedProcess([], 0 if mode == "ok" else 1, f"{smoke.CANARY}\nok\n", "")
    bad = subprocess.CompletedProcess([], 3 if mode == "ok" else 0, f"{smoke.CANARY}\notra cosa", "boom")

    assert smoke.evaluate(check, good).passed is True
    assert smoke.evaluate(check, bad).passed is False
