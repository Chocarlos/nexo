"""Registro de repositorios activos (limite comercial C3).

Persiste un registro de directorios en los que el usuario ha activado
Nexo. Usa un archivo ``active_repos.json`` junto al artefacto de
licencia. Si el registro se corrompe y hay un limite comercial aplicable,
el registro de nuevos repositorios fallo cerrado (el archivo se aparta como
``.corrupt`` sin perderlo); sin limite aplicable (uso Free sin enforcement,
Enterprise) la corrupcion nunca bloquea el runtime local.

La seccion critica leer-decidir-escribir se serializa entre procesos con un
lock del SO sobre ``active_repos.json.lock`` (patron de
``WorkspaceLockManager``): CLI, daemon y bridge pueden registrar a la vez sin
perder ni duplicar entradas (NEXO-2a4.38).
"""

from __future__ import annotations

import json
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from nexo.licensing import LicenseGate, default_license_path

REGISTRY_SCHEMA = "nexo.active_repos"
REGISTRY_VERSION = 1
REGISTRY_FILE_NAME = "active_repos.json"

_PROCESS_LOCK = threading.RLock()


class ActiveRepoWriteError(OSError):
    """No se pudo persistir el registro de repositorios activos."""


class ActiveRepoStartBlocked(RuntimeError):
    """Arranque sobre un repositorio que el limite comercial no permite registrar."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ActiveRepoRegistry:
    """Registro de directorios con Nexo activado, sujeto a limites comerciales."""

    def __init__(
        self,
        registry_path: Path | None = None,
        license_gate: LicenseGate | None = None,
    ) -> None:
        self.registry_path = (
            Path(registry_path) if registry_path is not None else default_license_path().with_name(REGISTRY_FILE_NAME)
        )
        self.license_gate = license_gate or LicenseGate()
        self._lock = _PROCESS_LOCK
        self._guard_path = self.registry_path.with_suffix(self.registry_path.suffix + ".lock")

    def active_repos(self) -> list[str]:
        """Devuelve la lista de repos activos, fail-open si hay corrupcion."""
        with self._lock:
            doc = self._read_document()
            repos = doc.get("repos")
            if not isinstance(repos, list):
                return []
            return [str(r) for r in repos if isinstance(r, str)]

    def register(self, raw_path: str | Path) -> tuple[bool, str]:
        """Intenta registrar un nuevo repositorio.

        Resuelve la ruta a absoluta. Si ya esta, devuelve exito sin cambios.
        Si se alcanza el limite max_active_repositories (cuando aplica y >= 0),
        devuelve (False, motivo).
        """
        try:
            resolved = str(Path(raw_path).resolve(strict=False))
        except RuntimeError:
            return False, "Error al resolver la ruta absoluta del repositorio."

        with self._lock:
            try:
                with self._cross_process_guard():
                    return self._register_unlocked(resolved)
            except ActiveRepoWriteError as exc:
                return False, (
                    f"No se pudo guardar el registro de repositorios activos: {exc}. "
                    "Revisa permisos y espacio en disco y vuelve a intentarlo."
                )

    def _register_unlocked(self, resolved: str) -> tuple[bool, str]:
        quarantined = self._quarantine_corrupt_registry()
        if quarantined is not None and self.license_gate.limit_value("max_active_repositories") is not None:
            return False, (
                f"El registro de repositorios activos estaba corrupto; se aparto como {quarantined}. "
                "Por seguridad no se registra ningun repositorio en esta llamada: vuelve a intentarlo "
                "y registra de nuevo tus repositorios, o restaura el archivo si lo prefieres."
            )
        repos = self.active_repos()
        if resolved in repos:
            return True, "El repositorio ya esta registrado."

        limit = self.license_gate.limit_value("max_active_repositories")
        if limit is not None and limit >= 0 and len(repos) >= limit:
            return False, f"Limite de {limit} repositorios activos alcanzado. Actualiza tu plan para registrar mas."

        repos.append(resolved)
        doc = self._read_document()
        doc["schema"] = REGISTRY_SCHEMA
        doc["version"] = REGISTRY_VERSION
        doc["repos"] = repos
        try:
            self._write_document(doc)
        except ActiveRepoWriteError as exc:
            return False, (
                f"No se pudo guardar el registro de repositorios activos en {self.registry_path}: {exc}. "
                "Revisa permisos y espacio en disco y vuelve a intentarlo."
            )
        return True, "Repositorio registrado con exito."

    def check_project_open(self, raw_path: str | Path) -> str:
        """Registra el repo al abrir/activar un proyecto. Devuelve ``""`` o el motivo de bloqueo.

        Solo bloquea cuando hay un limite comercial aplicable; sin el, el registro es
        de mejor esfuerzo y un fallo de escritura nunca impide abrir el proyecto.
        """
        try:
            ok, message = self.register(raw_path)
        except Exception as exc:  # noqa: BLE001 - el registro nunca tumba la apertura sin limite
            ok, message = False, f"No se pudo registrar el repositorio activo ({type(exc).__name__})."
        try:
            limit = self.license_gate.limit_value("max_active_repositories")
        except Exception:  # noqa: BLE001 - sin licencia legible se degrada como sin limite
            limit = None
        if ok or limit is None:
            return ""
        return message

    def _quarantine_corrupt_registry(self) -> Path | None:
        """Aparta el registro si existe pero es ilegible; devuelve la nueva ruta o None."""
        try:
            raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raw = None
        else:
            if isinstance(raw, dict) and isinstance(raw.get("repos", []), list):
                return None
        target = self.registry_path.with_name(self.registry_path.name + ".corrupt")
        counter = 1
        while target.exists():
            counter += 1
            target = self.registry_path.with_name(f"{self.registry_path.name}.corrupt{counter}")
        try:
            self.registry_path.replace(target)
        except OSError:
            return None
        return target

    def _read_document(self) -> dict[str, object]:
        try:
            raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(k): v for k, v in raw.items()}

    def _write_document(self, doc: dict[str, object]) -> None:
        try:
            self.registry_path.parent.mkdir(parents=True, exist_ok=True)
            rendered = json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True)
            tmp = self.registry_path.with_suffix(self.registry_path.suffix + ".tmp")
            tmp.write_text(rendered + "\n", encoding="utf-8")
            tmp.replace(self.registry_path)
        except OSError as exc:
            raise ActiveRepoWriteError(str(exc)) from exc

    @contextmanager
    def _cross_process_guard(self):
        """Serializa la seccion critica leer-decidir-escribir entre procesos.

        Mismo patron que ``WorkspaceLockManager._cross_process_guard``: lock del
        SO sobre un archivo centinela ``.lock`` junto al registro. Fail-closed:
        sin lock del SO la mutacion se rechaza; ``check_project_open`` degrada y
        sin limite comercial aplicable el arranque local nunca se bloquea.
        """
        try:
            self.registry_path.parent.mkdir(parents=True, exist_ok=True)
            handle = self._guard_path.open("a+b")
        except OSError as exc:
            raise ActiveRepoWriteError(f"bloqueo entre procesos no disponible ({exc})") from exc
        locked = False
        try:
            handle.seek(0)
            try:
                _lock_file(handle)
            except (OSError, ImportError) as exc:
                raise ActiveRepoWriteError(f"bloqueo entre procesos no disponible ({exc})") from exc
            locked = True
            yield
        finally:
            if locked:
                try:
                    handle.seek(0)
                    _unlock_file(handle)
                except (OSError, ImportError):  # pragma: no cover - liberacion best-effort
                    pass
            try:
                handle.close()
            except OSError:  # pragma: no cover - limpieza best-effort
                pass


def _lock_file(handle: BinaryIO) -> None:
    """Toma el lock exclusivo del SO sobre el centinela; espera hasta obtenerlo."""
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


def _unlock_file(handle: BinaryIO) -> None:
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def default_active_repo_registry() -> ActiveRepoRegistry:
    """Registry por defecto (junto a license.json)."""
    return ActiveRepoRegistry()


def register_startup_project(project_path: str | Path) -> str:
    """Registra el proyecto que se liga al arrancar; devuelve ``""`` o el bloqueo.

    Sin limite comercial aplicable el registro es de mejor esfuerzo y un fallo
    nunca bloquea el arranque local; con limite alcanzado devuelve el motivo por
    el que el arranque sobre ese repositorio debe rechazarse.
    """
    return default_active_repo_registry().check_project_open(project_path)
