"""Ola 6.4: preferencias de aislamiento (almacen, entorno) y su metodo del bridge."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from nexo import isolation_settings as iso
from nexo.core import ChatbotEngine
from nexo.execution_isolation import ExecutionIsolation
from tests.test_bridge_graph import _Client

NAMES = tuple(iso.ENV_BY_FIELD.values())


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    """Cada prueba parte sin variables NEXO_SANDBOX_* y las restaura al terminar."""
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)
    iso.reset_runtime_state()
    yield
    # El bridge y apply_preferences escriben en os.environ sin pasar por monkeypatch.
    for name in NAMES:
        os.environ.pop(name, None)
    iso.reset_runtime_state()


# --------------------------------------------------------------------------- #
# Preferencias y validacion                                                    #
# --------------------------------------------------------------------------- #


def test_current_preferences_default_to_the_documented_values() -> None:
    prefs = iso.IsolationPreferences.current({})

    assert prefs == iso.IsolationPreferences()
    assert (prefs.mode, prefs.provider, prefs.session) == ("untrusted_only", "auto", "oneshot")
    assert (prefs.memory, prefs.cpus, prefs.pids_limit) == ("2g", "2", 256)


def test_current_preferences_read_the_environment_and_ignore_invalid_values() -> None:
    env = {
        "NEXO_SANDBOX_MODE": "strict",
        "NEXO_SANDBOX_PROVIDER": "Docker",
        "NEXO_SANDBOX_IMAGE": "--privileged",
        "NEXO_SANDBOX_MEMORY": "512M",
        "NEXO_SANDBOX_PIDS_LIMIT": "5",
        "NEXO_SANDBOX_SESSION": "persistent",
    }

    prefs = iso.IsolationPreferences.current(env)

    assert (prefs.mode, prefs.provider, prefs.session, prefs.memory) == ("strict", "docker", "persistent", "512m")
    assert prefs.image == "python:3.12-slim" and prefs.pids_limit == 256


@pytest.mark.parametrize(
    "changes",
    [
        {"mode": "paranoico"},
        {"mode": 1},
        {"provider": "firecracker"},
        {"session": "eterna"},
        {"image": ""},
        {"image": "-v"},
        {"image": "a b"},
        {"memory": "--privileged"},
        {"memory": "0"},
        {"cpus": "0"},
        {"cpus": "-1"},
        {"pids_limit": 5},
        {"pids_limit": 40000},
        {"pids_limit": "256"},
        {"pids_limit": True},
        {"host_on_approval": "yes"},
        {"host_on_approval": 1},
        {"desconocido": "x"},
    ],
)
def test_updated_rejects_invalid_values(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        iso.IsolationPreferences().updated(changes)


def test_updated_normalizes_and_keeps_untouched_fields() -> None:
    prefs = iso.IsolationPreferences(mode="auto").updated({"memory": " 1G ", "pids_limit": 64})

    assert prefs.memory == "1g" and prefs.pids_limit == 64 and prefs.mode == "auto"


def test_to_environ_maps_every_field_to_its_variable() -> None:
    env = iso.IsolationPreferences(mode="strict", pids_limit=64).to_environ()

    assert set(env) == set(NAMES)
    assert env["NEXO_SANDBOX_MODE"] == "strict" and env["NEXO_SANDBOX_PIDS_LIMIT"] == "64"


# --------------------------------------------------------------------------- #
# Almacen y arranque                                                           #
# --------------------------------------------------------------------------- #


def test_store_round_trips_and_survives_a_damaged_file(tmp_path: Path) -> None:
    store = iso.IsolationPreferencesStore(tmp_path)
    assert store.load() is None

    prefs = iso.IsolationPreferences(mode="auto", memory="1g")
    store.save(prefs)
    assert store.load() == prefs

    store.path.write_text("{no es json", encoding="utf-8")
    assert store.load() is None
    store.path.write_text(json.dumps({"mode": "paranoico"}), encoding="utf-8")
    assert store.load() is None
    store.path.write_text(json.dumps([1, 2]), encoding="utf-8")
    assert store.load() is None


def test_saved_preferences_apply_at_startup_without_overriding_the_environment(tmp_path: Path) -> None:
    iso.IsolationPreferencesStore(tmp_path).save(iso.IsolationPreferences(mode="strict", session="persistent"))
    env = {"NEXO_SANDBOX_MODE": "auto"}

    locked = iso.apply_saved_preferences(tmp_path, env)

    assert env["NEXO_SANDBOX_MODE"] == "auto"  # lo definido desde fuera prevalece
    assert env["NEXO_SANDBOX_SESSION"] == "persistent"
    assert locked == {"NEXO_SANDBOX_MODE"}


def test_no_saved_file_leaves_the_environment_alone(tmp_path: Path) -> None:
    env: dict[str, str] = {}

    assert iso.apply_saved_preferences(tmp_path, env) == set()
    assert env == {}


def test_env_locked_lists_only_variables_defined_outside_nexo() -> None:
    env = {"NEXO_SANDBOX_MODE": "auto"}
    assert iso.env_locked(env) == ["NEXO_SANDBOX_MODE"]

    iso.apply_preferences(iso.IsolationPreferences(mode="strict"), env)  # lo pone la UI

    assert iso.env_locked(env) == []
    assert env["NEXO_SANDBOX_MODE"] == "strict"


def test_restart_is_required_only_for_what_is_resolved_at_startup() -> None:
    env: dict[str, str] = {}
    startup = iso.IsolationPreferences.current(env)

    assert iso.restart_required(startup, env) is False
    assert iso.restart_required(startup.updated({"mode": "strict", "session": "persistent"}), env) is False
    for change in ({"provider": "docker"}, {"image": "otra:1"}, {"memory": "1g"}, {"cpus": "1"}, {"pids_limit": 64}):
        assert iso.restart_required(startup.updated(change), env) is True


# --------------------------------------------------------------------------- #
# Metodo del bridge                                                            #
# --------------------------------------------------------------------------- #


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)
    # La deteccion real arranca WSL2 si esta parado (varios segundos) y depende de la maquina: estas
    # pruebas validan las preferencias y el contrato, no el tier instalado.
    monkeypatch.setattr(ExecutionIsolation, "detect", classmethod(lambda cls, **kw: cls(reason="sin tier (prueba)")))

    def factory(root, conversation):
        root.mkdir(exist_ok=True)
        return ChatbotEngine.create_for_conversation(
            conversation_id=conversation,
            data_root=tmp_path / "data",
            primary_working_directory=root,
            open_as_project=True,
            resume_jobs=False,
        )

    result = _Client(tmp_path, engine_factory=factory)
    yield result
    result.mux.close()


def view(client, kind: str = "isolation.get", **fields):
    result = client.call(kind, **fields)[-1]
    assert result["type"] == "isolation.changed", result
    return result["isolation"]


def set_view(client, **changes):
    prepared = view(client, "isolation.set", prepare=True, **changes)
    return view(client, "isolation.set", **changes, **prepared["confirmation"])


def test_prepare_isolation_leaves_settings_untouched_until_confirmed(client, tmp_path):
    original = view(client)["preferences"]
    prepared = view(client, "isolation.set", prepare=True, session="persistent")
    assert prepared["preferences"] == original
    assert client.call("isolation.set", session="persistent")[-1]["type"] == "error"
    assert not (tmp_path / "data" / "isolation.json").exists()
    committed = view(client, "isolation.set", session="persistent", **prepared["confirmation"])
    assert committed["preferences"]["session"] == "persistent"


def test_isolation_get_reports_preferences_and_the_real_tier(client) -> None:
    result = view(client)

    assert result["preferences"]["mode"] == "untrusted_only"
    assert set(result["status"]) == {
        "kind",
        "provider",
        "available",
        "real",
        "can_execute",
        "wrapper_ready",
        "reason",
        "risk_profile",
    }
    assert result["restart_required"] is False and result["env_locked"] == []


def test_isolation_set_saves_applies_and_reports(client, tmp_path, monkeypatch) -> None:
    result = set_view(client, mode="strict", session="persistent")

    assert result["preferences"]["mode"] == "strict" and result["preferences"]["session"] == "persistent"
    assert result["restart_required"] is False
    saved = json.loads((tmp_path / "data" / "isolation.json").read_text(encoding="utf-8"))
    assert saved["mode"] == "strict"
    assert os.environ["NEXO_SANDBOX_MODE"] == "strict"
    assert view(client)["preferences"]["mode"] == "strict"


def test_isolation_set_of_provider_or_limits_asks_for_a_restart(client) -> None:
    view(client)  # fija el arranque con los valores por defecto

    assert set_view(client, memory="1g")["restart_required"] is True
    assert set_view(client, memory="2g")["restart_required"] is False


@pytest.mark.parametrize(
    "fields",
    [{}, {"mode": "paranoico"}, {"pids_limit": 3}, {"image": "-v"}, {"extra": 1}, {"mode": "auto", "approved": True}],
)
def test_isolation_set_rejects_invalid_input_without_saving(client, tmp_path, fields) -> None:
    result = client.call("isolation.set", **fields)[-1]

    assert result["type"] == "error", result
    assert "isolation.set" in result["message"]
    assert not (tmp_path / "data" / "isolation.json").exists()


def test_isolation_get_rejects_unknown_fields(client) -> None:
    result = client.call("isolation.get", mode="auto")[-1]

    assert result["type"] == "error" and "no admitidos" in result["message"]


def test_isolation_settings_feature_is_announced_with_the_handlers(tmp_path) -> None:
    from nexo.bridge.handlers.isolation import features, handlers

    registry = handlers()
    assert features(registry) == {"isolation_settings": 1}
    assert features({}) == {}


# --------------------------------------------------------------------------- #
# NEXO-bt4: el handler no fuerza la deteccion del tier                         #
# --------------------------------------------------------------------------- #


def _detecting_runner():
    from types import SimpleNamespace

    def _boom() -> dict[str, object]:
        raise AssertionError("el handler no debe sondear el tier de forma bloqueante")

    return SimpleNamespace(
        isolation_if_known=None,
        resolve_isolation_in_background=lambda: _resolved.append(True),
        isolation_status=_boom,
    )


_resolved: list[bool] = []


def test_status_sin_tier_conocido_responde_detecting_y_sondea_en_background() -> None:
    from types import SimpleNamespace

    from nexo.bridge.handlers import isolation as isolation_handler

    resolved: list[bool] = []

    def _boom() -> dict[str, object]:
        raise AssertionError("el handler no debe sondear el tier de forma bloqueante")

    runner = SimpleNamespace(
        isolation_if_known=None,
        resolve_isolation_in_background=lambda: resolved.append(True),
        isolation_status=_boom,
    )
    status = isolation_handler._status(SimpleNamespace(shell_runner=runner))

    assert status["reason"] == "detecting" and status["kind"] == "unknown"
    assert status["can_execute"] is False and status["available"] is False
    assert resolved == [True]


def test_status_con_tier_conocido_no_relanza_el_sondeo() -> None:
    from types import SimpleNamespace

    from nexo.bridge.handlers import isolation as isolation_handler

    tier = {
        "kind": "wsl2",
        "provider": "wsl2",
        "available": True,
        "fs_isolated": True,
        "net_isolated": True,
        "can_execute_untrusted": True,
        "wrapper_ready": True,
        "reason": "wsl2 real",
    }
    resolved: list[bool] = []
    runner = SimpleNamespace(
        isolation_if_known=SimpleNamespace(),
        resolve_isolation_in_background=lambda: resolved.append(True),
        isolation_status=lambda: {**tier, "risk_profile": "untrusted_repo"},
    )
    status = isolation_handler._status(SimpleNamespace(shell_runner=runner))

    assert status["kind"] == "wsl2" and status["real"] is True and status["can_execute"] is True
    assert status["risk_profile"] == "untrusted_repo"
    assert resolved == []


def test_isolation_plan_respects_external_environment_lock(client, monkeypatch):
    monkeypatch.setenv("NEXO_SANDBOX_MODE", "strict")
    set_view(client, session="persistent")
    result = view(client)
    assert result["preferences"]["mode"] == "strict"
    assert "NEXO_SANDBOX_MODE" in result["env_locked"]
    refused = client.call("isolation.set", prepare=True, mode="auto")[-1]
    assert refused["type"] == "error"
    assert view(client)["preferences"]["mode"] == "strict"
