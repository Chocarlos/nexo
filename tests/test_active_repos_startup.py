"""Registro de repos activos en el arranque y entre procesos (NEXO-2a4.38, C3).

Probes adversariales del arreglo:
- arranque con --workspace (forma bridge/MCP) y con Settings (REPL/libreria)
  registran el repositorio activo;
- reinicio sobre el proyecto persistido del scope tambien registra;
- con limite comercial alcanzado el arranque sobre un repo nuevo se rechaza y el
  scope persistido NO adopta el proyecto bloqueado;
- procesos concurrentes (CLI + daemon + bridge) nunca pierden ni duplican
  registros: cada ok=True queda persistido y el limite nunca se excede.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from nexo.active_repos import ActiveRepoRegistry
from nexo.licensing import LICENSE_ENFORCEMENT_ENV, LICENSE_FILE_ENV

_REPO_ROOT = Path(__file__).resolve().parents[1]

_CHILD_CODE = """
import sys, time
from pathlib import Path

registry_path, ready_path, go_path = sys.argv[1:4]
repos = sys.argv[4:]
from nexo.active_repos import ActiveRepoRegistry

registry = ActiveRepoRegistry(Path(registry_path))
Path(ready_path).write_text("listo", encoding="utf-8")
deadline = time.time() + 60.0
while not Path(go_path).exists():
    if time.time() > deadline:
        raise SystemExit(3)
    time.sleep(0.01)
for repo in repos:
    ok, _ = registry.register(repo)
    print("OK" if ok else "FAIL")
"""


def _child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os_environ().items() if not k.startswith(("NEXO_", "CHATBOT_"))}
    # Sin la variable el default depende de la llave publica empaquetada (C6): los hijos corren en modo
    # informativo salvo que el test pida enforcement por extra.
    env[LICENSE_ENFORCEMENT_ENV] = "0"
    env.update(extra or {})
    return env


def os_environ() -> dict[str, str]:
    import os

    return dict(os.environ)


def _spawn_and_race(
    registry_path: Path,
    go_path: Path,
    plan: list[list[str]],
    extra_env: dict[str, str] | None = None,
) -> list[str]:
    """Levanta un proceso hijo por lote de repos y los libera a la vez."""
    env = _child_env(extra_env)
    procs: list[tuple[subprocess.Popen, Path]] = []
    for index, repos in enumerate(plan):
        ready = registry_path.parent / f"ready-{index}"
        proc = subprocess.Popen(
            [sys.executable, "-c", _CHILD_CODE, str(registry_path), str(ready), str(go_path), *repos],
            cwd=str(_REPO_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        procs.append((proc, ready))
    try:
        deadline = time.time() + 120.0
        for _, ready in procs:
            while not ready.exists():
                if time.time() > deadline:
                    raise AssertionError("los procesos hijos no reportaron estar listos")
                time.sleep(0.05)
        go_path.write_text("ya", encoding="utf-8")
        outputs: list[str] = []
        for proc, _ in procs:
            out, err = proc.communicate(timeout=180)
            if proc.returncode != 0:
                raise AssertionError(f"proceso hijo fallo ({proc.returncode}): {err}")
            outputs.append(out)
        return outputs
    finally:
        for proc, _ in procs:
            if proc.poll() is None:  # pragma: no cover - limpieza ante fallo
                proc.kill()


def test_multiprocess_registrations_are_never_lost(tmp_path: Path) -> None:
    """6 procesos x 3 repos: los 18 registros exitosos deben quedar persisted."""
    registry_path = tmp_path / "active_repos.json"
    go_path = tmp_path / "go"
    plan: list[list[str]] = []
    expected: list[str] = []
    for child in range(6):
        repos: list[str] = []
        for repo in range(3):
            repo_dir = tmp_path / f"repo-{child}-{repo}"
            repo_dir.mkdir()
            repos.append(str(repo_dir))
            expected.append(str(repo_dir.resolve()))
        plan.append(repos)

    outputs = _spawn_and_race(registry_path, go_path, plan)

    ok_count = sum(out.split().count("OK") for out in outputs)
    assert ok_count == 18, "todos los registros deben exitir sin limite aplicable"
    repos = ActiveRepoRegistry(registry_path).active_repos()
    assert sorted(repos) == sorted(expected), (
        "los registros concurrentes entre procesos se pierden: CLI/daemon/bridge "
        "pueden sobreescribirse el archivo entero"
    )


def test_multiprocess_limit_race_never_loses_or_exceeds(tmp_path: Path) -> None:
    """Free enforcement (limite 1): cada OK persiste y el registro nunca excede 1."""
    registry_path = tmp_path / "active_repos.json"
    go_path = tmp_path / "go"
    plan: list[list[str]] = []
    for child in range(4):
        repo_dir = tmp_path / f"repo-{child}"
        repo_dir.mkdir()
        plan.append([str(repo_dir)])

    outputs = _spawn_and_race(
        registry_path,
        go_path,
        plan,
        extra_env={
            LICENSE_ENFORCEMENT_ENV: "1",
            LICENSE_FILE_ENV: str(tmp_path / "license-inexistente.json"),
        },
    )

    ok_count = sum(out.split().count("OK") for out in outputs)
    repos = ActiveRepoRegistry(registry_path).active_repos()
    assert len(repos) <= 1, "el limite entre procesos nunca se excede"
    assert ok_count == len(repos), (
        "cada registro exitoso debe quedar persistido: sin bloqueo entre procesos "
        "dos procesos pueden reportar exito y quedar solo uno en el archivo"
    )


def _enforced_free_env(monkeypatch, tmp_path: Path) -> ActiveRepoRegistry:
    """Enforcement ON sin licencia local: Free con max_active_repositories=1."""
    monkeypatch.setenv(LICENSE_ENFORCEMENT_ENV, "1")
    monkeypatch.setenv(LICENSE_FILE_ENV, str(tmp_path / "license.json"))
    for name in ("NEXO_WORKSPACE", "CHATBOT_WORKSPACE"):
        monkeypatch.delenv(name, raising=False)
    from nexo.active_repos import default_active_repo_registry

    return default_active_repo_registry()


def test_startup_workspace_open_as_project_registers(tmp_path: Path, monkeypatch) -> None:
    from nexo.core import ChatbotEngine

    registry = _enforced_free_env(monkeypatch, tmp_path)
    repo = tmp_path / "repo-bridge"
    repo.mkdir()
    data_root = tmp_path / "data-root"
    engine = ChatbotEngine.create_for_conversation(
        conversation_id="conv-bridge",
        data_root=data_root,
        primary_working_directory=repo,
        open_as_project=True,
    )
    try:
        assert str(repo.resolve()) in registry.active_repos()
    finally:
        close = getattr(engine, "close", None)
        if callable(close):
            close()


def test_startup_blocked_project_refuses_and_scope_not_persisted(tmp_path: Path, monkeypatch) -> None:
    from nexo.conversation_scope import ConversationScopeStore
    from nexo.core import ChatbotEngine

    registry = _enforced_free_env(monkeypatch, tmp_path)
    repo_a = tmp_path / "repo-a"
    repo_a.mkdir()
    repo_b = tmp_path / "repo-b"
    repo_b.mkdir()
    ok, _ = registry.register(repo_a)
    assert ok, "el primer repo consume el limite Free de 1"

    data_root = tmp_path / "data-root"
    with pytest.raises(Exception) as excinfo:
        ChatbotEngine.create_for_conversation(
            conversation_id="conv-blocked",
            data_root=data_root,
            primary_working_directory=repo_b,
            open_as_project=True,
        )
    assert "Limite" in str(excinfo.value)
    assert repo_b.resolve().as_posix() not in [Path(r).as_posix() for r in registry.active_repos()]

    persisted = ConversationScopeStore(data_root).get_or_create("conv-blocked")
    assert not persisted.has_project, "el scope persistido no debe adoptar el proyecto bloqueado"


def test_engine_create_registers_settings_workspace(tmp_path: Path, monkeypatch) -> None:
    from nexo.core import ChatbotEngine

    registry = _enforced_free_env(monkeypatch, tmp_path)
    repo = tmp_path / "repo-create"
    repo.mkdir()
    monkeypatch.setenv("NEXO_WORKSPACE", str(repo))
    engine = ChatbotEngine.create()
    try:
        assert str(repo.resolve()) in registry.active_repos()
    finally:
        close = getattr(engine, "close", None)
        if callable(close):
            close()

    # Con el limite ya consumido, arrancar sobre otro repo se rechaza antes de construir el engine.
    other = tmp_path / "repo-other"
    other.mkdir()
    monkeypatch.setenv("NEXO_WORKSPACE", str(other))
    with pytest.raises(Exception) as excinfo:
        ChatbotEngine.create()
    assert "Limite" in str(excinfo.value)


def test_restart_on_persisted_project_registers(tmp_path: Path, monkeypatch) -> None:
    from nexo.conversation_scope import ConversationScopeStore
    from nexo.core import ChatbotEngine

    registry = _enforced_free_env(monkeypatch, tmp_path)
    repo = tmp_path / "repo-persisted"
    repo.mkdir()
    data_root = tmp_path / "data-root"
    store = ConversationScopeStore(data_root)
    scope = store.get_or_create("conv-restart")
    scope = scope.open_as_project(repo, data_root=store.data_root)
    store.save(scope)

    engine = ChatbotEngine.create_for_conversation(conversation_id="conv-restart", data_root=data_root)
    try:
        assert str(repo.resolve()) in registry.active_repos()
    finally:
        close = getattr(engine, "close", None)
        if callable(close):
            close()
