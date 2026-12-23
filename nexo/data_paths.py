"""Nombres visibles de Nexo con compatibilidad hacia los heredados de `chatbot` (F2.10).

Fuente unica para la carpeta de datos del workspace, la carpeta de plugins y las
variables de entorno con prefijo. Reglas:

- Carpeta de datos: si el workspace ya tiene `.chatbot_data/` se sigue usando y
  NUNCA se crea `.nexo_data/` a su lado (el estado del usuario pareceria perdido).
  Instalaciones nuevas usan `.nexo_data/`. Nada se mueve solo: `nexo doctor`
  explica la migracion manual. Si existen ambas, gana `.chatbot_data/` y el doctor
  avisa de que `.nexo_data/` se ignora.
- Variables: `NEXO_<X>` gana sobre `CHATBOT_<X>`; la heredada solo se lee si la
  nueva no esta definida.
- Plugins de workspace: `nexo_plugins/`; si no existe y existe `chatbot_plugins/`,
  se usa la heredada.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

DATA_DIR_NAME = ".nexo_data"
LEGACY_DATA_DIR_NAME = ".chatbot_data"
DATA_DIR_NAMES = (DATA_DIR_NAME, LEGACY_DATA_DIR_NAME)

PLUGINS_DIR_NAME = "nexo_plugins"
LEGACY_PLUGINS_DIR_NAME = "chatbot_plugins"

ENV_PREFIX = "NEXO_"
LEGACY_ENV_PREFIX = "CHATBOT_"


def env_value(suffix: str, default: str | None = None, *, environ: Mapping[str, str] | None = None) -> str | None:
    """`NEXO_<suffix>` si esta definida; si no, `CHATBOT_<suffix>`; si no, `default`."""

    env = os.environ if environ is None else environ
    for name in (ENV_PREFIX + suffix, LEGACY_ENV_PREFIX + suffix):
        value = env.get(name)
        if value is not None:
            return value
    return default


def legacy_env_names_in_use(environ: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Variables `CHATBOT_*` definidas (para la nota de migracion del doctor)."""

    env = os.environ if environ is None else environ
    return tuple(sorted(name for name in env if name.startswith(LEGACY_ENV_PREFIX)))


def explicit_data_dir_name(environ: Mapping[str, str] | None = None) -> str | None:
    value = env_value("DATA_DIR", environ=environ)
    if value is None:
        return None
    return value.strip() or None


def resolve_data_dir_name(root: Path, *, environ: Mapping[str, str] | None = None) -> str:
    """Nombre de la carpeta de datos para `root`: explicito > heredada existente > nueva."""

    explicit = explicit_data_dir_name(environ)
    if explicit is not None:
        return explicit
    if (Path(root) / LEGACY_DATA_DIR_NAME).is_dir():
        return LEGACY_DATA_DIR_NAME
    return DATA_DIR_NAME


def adopt_legacy_data_dir_name(root: Path, data_dir_name: str, *, environ: Mapping[str, str] | None = None) -> str:
    """Si se pidio el nombre por defecto y `root` ya tiene la carpeta heredada, usa la heredada.

    Cubre el caso en que la raiz del proyecto descubierta no es el workspace con el
    que se resolvio `Settings.data_dir_name`. Un nombre explicito (variable de
    entorno o argumento distinto del defecto) se respeta tal cual.
    """

    if data_dir_name != DATA_DIR_NAME or explicit_data_dir_name(environ) is not None:
        return data_dir_name
    if (Path(root) / LEGACY_DATA_DIR_NAME).is_dir():
        return LEGACY_DATA_DIR_NAME
    return data_dir_name


def workspace_data_dir(workspace: Path, *, environ: Mapping[str, str] | None = None) -> Path:
    return Path(workspace) / resolve_data_dir_name(workspace, environ=environ)


def workspace_plugins_dir(workspace: Path) -> Path:
    preferred = Path(workspace) / PLUGINS_DIR_NAME
    legacy = Path(workspace) / LEGACY_PLUGINS_DIR_NAME
    if not preferred.is_dir() and legacy.is_dir():
        return legacy
    return preferred
