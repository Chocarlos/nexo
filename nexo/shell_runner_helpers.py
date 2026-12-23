from __future__ import annotations

import os
import re
import shlex
import sys
from pathlib import Path

_SECRET_ENV_EXACT_KEYS: frozenset[str] = frozenset(
    {
        "DATABASE_URL",
        "REDIS_URL",
        "POSTGRES_URL",
        "MONGODB_URI",
        "AMQP_URL",
    }
)
_SECRET_ENV_SUFFIXES: tuple[str, ...] = (
    "_PAT",
    "_DSN",
    "_URI",
    "_COOKIE",
    "_SESSION",
    "_BEARER",
    "_WEBHOOK",
    "_CONNSTR",
)
_SECRET_ENV_VALUE_PREFIXES: tuple[str, ...] = (
    "ghp_",
    "github_pat_",
    "glpat-",
    "sk-",
    "xoxb-",
    "AIza",
)
# Detecta URIs con credenciales incrustadas (scheme://usuario:clave@host) sin
# confundir '@' en rutas tras '/' (p.ej. https://example.com/@perfil).
_SECRET_ENV_CREDENTIAL_URI_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s/:@\"']*:[^\s/@\"']+@[A-Za-z0-9._\-\[\]:]+")


def looks_like_path_argument(value: str) -> bool:
    if value.startswith(("..", "./", ".\\", "/", "\\")):
        return True
    if len(value) >= 2 and value[1] == ":" and value[0].isalpha():
        return True
    if len(value) >= 3 and value[1] == ":" and value[2] in {"\\", "/"}:
        return True
    return "/" in value or "\\" in value


def resolve_project_cwd(value: str, project_root: Path) -> Path:
    candidate = Path(str(value or "")).resolve(strict=False)
    root = project_root.resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError("Accion pendiente invalida: cwd fuera del proyecto activo.") from exc
    return candidate


def normalized_executable(value: str) -> str:
    normalized = str(value or "").strip().replace("\\", "/")
    return normalized.rsplit("/", 1)[-1].lower()


def is_path_like_executable(value: str) -> bool:
    text = str(value or "")
    return "/" in text or "\\" in text or (len(text) >= 2 and text[1] == ":" and text[0].isalpha())


def is_current_python_executable(value: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    candidate = Path(text)
    if not candidate.is_absolute():
        return False
    try:
        return candidate.resolve(strict=False) == Path(sys.executable).resolve(strict=False)
    except OSError:
        return False


def is_recognized_test_profile(argv: list[str], safe_test_modules: frozenset[str]) -> bool:
    if not isinstance(argv, list) or len(argv) < 3:
        return False
    exe = normalized_executable(argv[0])
    is_python = exe in {"python", "python.exe", "py", "py.exe"} or is_current_python_executable(argv[0])
    return is_python and argv[1] == "-m" and argv[2] in safe_test_modules


def is_secret_env_key(key: str, secret_markers: tuple[str, ...]) -> bool:
    upper = str(key).upper()
    return any(marker in upper for marker in secret_markers)


def is_secret_env_entry(key: str, value: str, secret_markers: tuple[str, ...]) -> bool:
    """Detecta variables de entorno sensibles por clave y por valor."""
    if is_secret_env_key(key, secret_markers):
        return True
    normalized_key = str(key or "").strip().upper()
    if normalized_key in _SECRET_ENV_EXACT_KEYS or normalized_key.endswith(_SECRET_ENV_SUFFIXES):
        return True
    normalized_value = str(value or "").strip()
    if len(normalized_value) >= 2 and normalized_value[0] == normalized_value[-1] and normalized_value[0] in {'"', "'"}:
        normalized_value = normalized_value[1:-1].strip()
    if not normalized_value:
        return False
    if normalized_value.startswith(_SECRET_ENV_VALUE_PREFIXES):
        return True
    return _SECRET_ENV_CREDENTIAL_URI_RE.search(normalized_value) is not None


def split_command(raw: str) -> list[str]:
    lexer = shlex.shlex(raw, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    lexer.escape = ""
    return list(lexer)


def resolve_project_path_argument(value: str, project_root: Path) -> Path:
    normalized = value.strip().strip('"').strip("'").replace("\\", "/")
    candidate = Path(normalized)
    if len(normalized) >= 2 and normalized[1] == ":" and normalized[0].isalpha() and not candidate.is_absolute():
        raise ValueError("Los argumentos de ruta deben permanecer dentro del proyecto activo.")
    if not candidate.is_absolute():
        candidate = (project_root / candidate).resolve()
    else:
        candidate = candidate.resolve()
    try:
        candidate.relative_to(project_root.resolve())
    except ValueError as exc:
        raise ValueError("Los argumentos de ruta deben permanecer dentro del proyecto activo.") from exc
    return candidate


def argv_contains_network_source(argv: list[str]) -> bool:
    lowered = " ".join(argv).lower()
    if "http://" in lowered or "https://" in lowered or "git+" in lowered:
        return True
    return any(item.lower() in {"--index-url", "--extra-index-url", "--registry"} for item in argv)


def minimal_subprocess_env(extra: dict[str, str], secret_markers: tuple[str, ...]) -> dict[str, str]:
    allowed_keys = {
        "ALLUSERSPROFILE",
        "APPDATA",
        "COMSPEC",
        "HOME",
        "HOMEDRIVE",
        "HOMEPATH",
        "LOCALAPPDATA",
        "OLLAMA_HOST",
        "PATH",
        "PATHEXT",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMW6432",
        "SYSTEMDRIVE",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "WINDIR",
    }
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        if key.upper() in allowed_keys and not is_secret_env_entry(key, value, secret_markers):
            env[key] = value
    _merge_extra_env(env, extra, secret_markers)
    return env


def scrubbed_subprocess_env(extra: dict[str, str], secret_markers: tuple[str, ...]) -> dict[str, str]:
    """Entorno heredado SIN las claves que parecen secretos.

    Para herramientas del agente que necesitan el entorno de desarrollo del
    usuario (JAVA_HOME, GOPATH, VIRTUAL_ENV...) pero nunca sus credenciales.
    """
    env = {key: value for key, value in os.environ.items() if not is_secret_env_entry(key, value, secret_markers)}
    _merge_extra_env(env, extra, secret_markers)
    return env


def _merge_extra_env(env: dict[str, str], extra: dict[str, str], secret_markers: tuple[str, ...]) -> None:
    for key, value in extra.items():
        normalized = str(key).strip()
        rendered_value = str(value)
        if not normalized or is_secret_env_entry(normalized, rendered_value, secret_markers):
            continue
        env[normalized] = rendered_value
