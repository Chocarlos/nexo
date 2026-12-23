"""Preferencias de aislamiento de ejecucion del usuario (Ola 6.4).

El aislamiento se configura con variables ``NEXO_SANDBOX_*`` que leen
``nexo.execution_isolation`` y ``nexo.sandbox_session``. Este modulo es la capa del
Desktop sobre esas variables: valida lo que el usuario elige, lo guarda en
``<data_root>/isolation.json`` y lo vuelca al entorno del sidecar.

Reglas:

- Una variable ya definida en el entorno del proceso al arrancar PREVALECE sobre
  lo guardado (``apply_saved_preferences`` no la pisa); la UI lo informa con
  ``env_locked``. Lo que el usuario cambia en la UI durante la sesion si se aplica
  al proceso en vivo.
- ``mode`` y ``session`` se leen en cada ejecucion y aplican al instante. El
  proveedor, la imagen y los limites se resuelven al detectar el tier, al arrancar:
  cambiarlos pide reiniciar (``restart_required``).
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Mapping, MutableMapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from nexo.execution_isolation import (
    DEFAULT_CONTAINER_IMAGE,
    DEFAULT_SANDBOX_CPUS,
    DEFAULT_SANDBOX_MEMORY,
    DEFAULT_SANDBOX_MODE,
    DEFAULT_SANDBOX_PIDS_LIMIT,
    DEFAULT_SESSION_MODE,
    SANDBOX_CPUS_ENV,
    SANDBOX_HOST_ON_APPROVAL_ENV,
    SANDBOX_IMAGE_ENV,
    SANDBOX_MEMORY_ENV,
    SANDBOX_MODE_ENV,
    SANDBOX_MODES,
    SANDBOX_PIDS_LIMIT_ENV,
    SANDBOX_PROVIDER_ENV,
    SANDBOX_SESSION_ENV,
    SESSION_MODES,
    is_valid_cpus,
    is_valid_memory,
    is_valid_pids_limit,
    sandbox_host_on_approval,
    sandbox_limits,
    sandbox_mode,
    sandbox_session_mode,
)
from nexo.storage import atomic_write_json

PREFERENCES_FILENAME = "isolation.json"
PROVIDERS: tuple[str, ...] = ("auto", "none", "container", "docker", "podman", "wsl2", "bwrap")
_IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/:@-]{0,199}$")

# Campo de preferencia -> variable de entorno que lo implementa.
ENV_BY_FIELD: Mapping[str, str] = {
    "mode": SANDBOX_MODE_ENV,
    "provider": SANDBOX_PROVIDER_ENV,
    "image": SANDBOX_IMAGE_ENV,
    "memory": SANDBOX_MEMORY_ENV,
    "cpus": SANDBOX_CPUS_ENV,
    "pids_limit": SANDBOX_PIDS_LIMIT_ENV,
    "session": SANDBOX_SESSION_ENV,
    "host_on_approval": SANDBOX_HOST_ON_APPROVAL_ENV,
}
# Se resuelven al detectar el tier (arranque): cambiarlos exige reiniciar.
RESTART_FIELDS: tuple[str, ...] = ("provider", "image", "memory", "cpus", "pids_limit")


@dataclass(frozen=True)
class IsolationPreferences:
    mode: str = DEFAULT_SANDBOX_MODE
    provider: str = "auto"
    image: str = DEFAULT_CONTAINER_IMAGE
    memory: str = DEFAULT_SANDBOX_MEMORY
    cpus: str = DEFAULT_SANDBOX_CPUS
    pids_limit: int = DEFAULT_SANDBOX_PIDS_LIMIT
    session: str = DEFAULT_SESSION_MODE
    host_on_approval: bool = False

    @classmethod
    def current(cls, environ: Mapping[str, str] | None = None) -> IsolationPreferences:
        """Lo que rige ahora segun el entorno (valores invalidos caen al defecto)."""
        env = os.environ if environ is None else environ
        limits = sandbox_limits(env)
        provider = str(env.get(SANDBOX_PROVIDER_ENV, "")).strip().lower()
        image = str(env.get(SANDBOX_IMAGE_ENV, "")).strip()
        return cls(
            mode=sandbox_mode(env),
            provider=provider if provider in PROVIDERS else "auto",
            image=image if _IMAGE_RE.match(image) else DEFAULT_CONTAINER_IMAGE,
            memory=str(limits["memory"]),
            cpus=str(limits["cpus"]),
            pids_limit=int(limits["pids_limit"]),
            session=sandbox_session_mode(env),
            host_on_approval=sandbox_host_on_approval(env),
        )

    def updated(self, changes: Mapping[str, Any]) -> IsolationPreferences:
        """Copia con ``changes`` aplicados; falla con ``ValueError`` ante un campo o valor invalido."""
        unknown = sorted(set(changes) - set(ENV_BY_FIELD))
        if unknown:
            raise ValueError(f"Campos de aislamiento no admitidos: {', '.join(unknown)}")
        return replace(self, **{name: _validated(name, value) for name, value in changes.items()})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_environ(self) -> dict[str, str]:
        return {
            ENV_BY_FIELD[name]: ("1" if value else "0") if isinstance(value, bool) else str(value)
            for name, value in self.to_dict().items()
        }


def _validated(name: str, value: Any) -> Any:
    if name == "host_on_approval":
        if type(value) is not bool:
            raise ValueError("host_on_approval debe ser booleano")
        return value
    if name == "pids_limit":
        if type(value) is not int or not is_valid_pids_limit(value):
            raise ValueError("pids_limit debe ser un entero entre 16 y 32768")
        return value
    if not isinstance(value, str):
        raise ValueError(f"{name} debe ser texto")
    text = value.strip()
    if name == "mode" and text not in SANDBOX_MODES:
        raise ValueError(f"mode debe ser uno de: {', '.join(SANDBOX_MODES)}")
    if name == "session" and text not in SESSION_MODES:
        raise ValueError(f"session debe ser uno de: {', '.join(SESSION_MODES)}")
    if name == "provider" and text not in PROVIDERS:
        raise ValueError(f"provider debe ser uno de: {', '.join(PROVIDERS)}")
    if name == "image" and not _IMAGE_RE.match(text):
        raise ValueError("image no es una referencia de imagen valida")
    if name == "memory" and not is_valid_memory(text):
        raise ValueError("memory debe ser un tamano como 512m o 2g")
    if name == "cpus" and not is_valid_cpus(text):
        raise ValueError("cpus debe ser un numero positivo como 2 o 0.5")
    return text.lower() if name in {"memory"} else text


class IsolationPreferencesStore:
    """Persistencia de las preferencias bajo el data root del usuario."""

    def __init__(self, data_root: Path | str) -> None:
        self.path = Path(data_root) / PREFERENCES_FILENAME

    def load(self) -> IsolationPreferences | None:
        """Lo guardado, o ``None`` si no hay archivo o esta danado (nunca rompe el arranque)."""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict):
            return None
        try:
            return IsolationPreferences().updated({k: v for k, v in raw.items() if k in ENV_BY_FIELD})
        except ValueError:
            return None

    def save(self, preferences: IsolationPreferences) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.path, preferences.to_dict(), ensure_ascii=True)


# Variables que Nexo mismo puso en el entorno (por la UI o al aplicar lo guardado):
# el resto, definidas desde fuera, son las que "bloquean" lo guardado al reiniciar.
_set_by_nexo: set[str] = set()
_startup_restart_values: dict[str, Any] | None = None
_state_lock = threading.Lock()


def _restart_values(preferences: IsolationPreferences) -> dict[str, Any]:
    return {name: getattr(preferences, name) for name in RESTART_FIELDS}


def apply_saved_preferences(data_root: Path | str, environ: MutableMapping[str, str] | None = None) -> set[str]:
    """Vuelca lo guardado al entorno SIN pisar variables ya definidas; devuelve las bloqueadas."""
    env = os.environ if environ is None else environ
    saved = IsolationPreferencesStore(data_root).load()
    locked: set[str] = set()
    with _state_lock:
        if saved is not None:
            for variable, value in saved.to_environ().items():
                if variable in env:
                    locked.add(variable)
                else:
                    env[variable] = value
                    _set_by_nexo.add(variable)
        _remember_startup(IsolationPreferences.current(env))
    return locked


def _remember_startup(preferences: IsolationPreferences) -> None:
    global _startup_restart_values
    if _startup_restart_values is None:
        _startup_restart_values = _restart_values(preferences)


def apply_preferences(
    preferences: IsolationPreferences,
    environ: MutableMapping[str, str] | None = None,
    *,
    preserve_external: bool = False,
) -> None:
    """Aplica una eleccion del usuario al proceso en vivo."""
    env = os.environ if environ is None else environ
    with _state_lock:
        _remember_startup(IsolationPreferences.current(env))
        for name, value in preferences.to_environ().items():
            if preserve_external and name in env and name not in _set_by_nexo:
                continue
            env[name] = value
            _set_by_nexo.add(name)


def restart_required(preferences: IsolationPreferences, environ: Mapping[str, str] | None = None) -> bool:
    """True si ``preferences`` difiere en algo que solo se resuelve al arrancar."""
    with _state_lock:
        _remember_startup(IsolationPreferences.current(environ))
        return _restart_values(preferences) != _startup_restart_values


def env_locked(environ: Mapping[str, str] | None = None) -> list[str]:
    """Variables NEXO_SANDBOX_* definidas desde fuera de Nexo (prevalecen al reiniciar)."""
    env = os.environ if environ is None else environ
    with _state_lock:
        return sorted(name for name in ENV_BY_FIELD.values() if name in env and name not in _set_by_nexo)


def reset_runtime_state() -> None:
    """Solo para pruebas: olvida lo que el proceso recuerda del arranque."""
    global _startup_restart_values
    with _state_lock:
        _set_by_nexo.clear()
        _startup_restart_values = None
