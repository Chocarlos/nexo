from __future__ import annotations

import os
import platform
import shutil
import socket
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import requests

from nexo.conversation_scope import ConversationScope
from nexo.data_paths import (
    DATA_DIR_NAME,
    LEGACY_DATA_DIR_NAME,
    legacy_env_names_in_use,
    resolve_data_dir_name,
    workspace_data_dir,
)
from nexo.execution_isolation import (
    ExecutionIsolation,
    isolation_required,
    sandbox_host_on_approval,
    sandbox_mode,
)
from nexo.http_contracts import redact_base_url
from nexo.ollama_client import loopback_proxies

DoctorStatus = str
OK: DoctorStatus = "OK"
WARN: DoctorStatus = "WARN"
FAIL: DoctorStatus = "FAIL"


OLLAMA_TAGS_TIMEOUT_SECONDS = 1.0


def resolve_ollama_base_url(ollama_base_url: str | None = None) -> str:
    return (ollama_base_url or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")).rstrip("/")


def _get_local_ollama_tags(url: str, **kwargs: Any) -> requests.Response:
    proxies = loopback_proxies(url)
    if proxies is None:
        raise ValueError("El diagnostico no sondea Ollama remoto.")
    response = requests.get(url, allow_redirects=False, proxies=proxies, **kwargs)
    if isinstance(response.status_code, int) and 300 <= response.status_code < 400:
        response.close()
        raise ValueError("Ollama intento redirigir el diagnostico local.")
    return response


class _PrefetchedTagsGet:
    """requests.get que sirve la sonda /api/tags ya lanzada en segundo plano.

    Solo atiende la URL y el timeout exactos de las sondas del doctor; cualquier
    otra peticion delega en requests.get. Varias sondas comparten la respuesta
    (o relanzan la misma excepcion), como si cada una hubiera ido a la red.
    """

    def __init__(self, url: str) -> None:
        self._url = url
        self._response: object | None = None
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._fetch, name="nexo-doctor-ollama-tags", daemon=True)
        self._thread.start()

    def _fetch(self) -> None:
        try:
            self._response = _get_local_ollama_tags(self._url, timeout=OLLAMA_TAGS_TIMEOUT_SECONDS)
        except BaseException as exc:  # se relanza en el hilo de la sonda
            self._error = exc

    def __call__(self, url: str, **kwargs: Any) -> object:
        if url != self._url or kwargs != {"timeout": OLLAMA_TAGS_TIMEOUT_SECONDS}:
            return requests.get(url, **kwargs)
        self._thread.join()
        if self._error is not None:
            raise self._error
        return self._response


def prefetch_ollama_tags(ollama_base_url: str | None = None) -> Callable[..., object] | None:
    """Lanza ya la sonda /api/tags del doctor para solaparla con la composicion.

    Solo contra loopback. Los endpoints remotos no se comprueban mediante
    las sondas locales del doctor.
    """
    base_url = resolve_ollama_base_url(ollama_base_url)
    if loopback_proxies(base_url) is None:
        return None
    return _PrefetchedTagsGet(f"{base_url}/api/tags")


@dataclass(frozen=True)
class DoctorCheck:
    name: str
    status: DoctorStatus
    message: str
    detail: str = ""
    optional: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "status": self.status,
            "message": self.message,
            "detail": self.detail,
            "optional": self.optional,
        }


@dataclass(frozen=True)
class DoctorReport:
    checks: tuple[DoctorCheck, ...]

    @property
    def exit_code(self) -> int:
        return self.exit_code_for(strict=False)

    def exit_code_for(self, *, strict: bool = False) -> int:
        if any(check.status == FAIL for check in self.checks):
            return 2
        if strict and any(check.status == WARN and not check.optional for check in self.checks):
            return 1
        return 0

    @property
    def ok_count(self) -> int:
        return sum(check.status == OK for check in self.checks)

    @property
    def warn_count(self) -> int:
        return sum(check.status == WARN for check in self.checks)

    @property
    def blocking_warn_count(self) -> int:
        return sum(check.status == WARN and not check.optional for check in self.checks)

    @property
    def optional_warn_count(self) -> int:
        # Checks no-bloqueantes: opcionales, offline por configuracion o de
        # entorno. NO son advertencias accionables ni ocultan fallos (los FAIL
        # cuentan aparte); por eso se separan de `warn` en el resumen (NX-DOCTOR).
        return sum(check.status == WARN and check.optional for check in self.checks)

    @property
    def fail_count(self) -> int:
        return sum(check.status == FAIL for check in self.checks)

    def to_dict(self) -> dict[str, object]:
        return {
            "status": "FAIL" if self.fail_count else ("WARN" if self.blocking_warn_count else "OK"),
            "exit_code": self.exit_code,
            "strict_exit_code": self.exit_code_for(strict=True),
            "checks": [check.to_dict() for check in self.checks],
            "summary": {
                "ok": self.ok_count,
                "warn": self.warn_count,
                "blocking_warn": self.blocking_warn_count,
                "optional_warn": self.optional_warn_count,
                "fail": self.fail_count,
            },
        }

    def render(self, *, color: bool = False) -> str:
        """Render legible de los checks.

        ``color=False`` (default) emite texto plano: es el contrato de los
        consumidores no-CLI (overlay TUI, handler bridge). La CLI pasa
        ``color=True`` (solo con TTY y sin NO_COLOR) para pintar marcadores
        y resultado con los tokens semanticos de nexo/terminal_theme.py.
        """
        from nexo.terminal_theme import current_theme, paint

        theme = current_theme()

        def styled(text: str, hex_color: str, *, bold: bool = False) -> str:
            return paint(text, hex_color, bold=bold, enabled=color)

        lines = [styled("Nexo Doctor", theme.accent, bold=True)]
        marker_colors = {OK: theme.ok, WARN: theme.warn, FAIL: theme.bad}
        icon = {OK: "[OK]", WARN: "[!]", FAIL: "[x]"}
        for check in self.checks:
            # Los WARN opcionales (offline/config/entorno, no bloqueantes) usan un
            # marcador distinto del `[!]` de una advertencia accionable real.
            if check.status == WARN and check.optional:
                marker = "[-]"
                marker_color = theme.dim
            else:
                marker = icon.get(check.status, "[?]")
                marker_color = marker_colors.get(check.status, theme.dim)
            lines.append(f"{styled(marker, marker_color, bold=True)} {check.message}")
            if check.detail:
                lines.append(styled(f"    {check.detail}", theme.dim))
        # NX-DOCTOR: `warn` cuenta SOLO advertencias bloqueantes (accionables);
        # los checks opcionales/offline-por-config/entorno van en `opcional` para
        # que el smoke de cierre no reporte warnings falsos sin ocultar fallos.
        lines.append(
            styled("Resumen:", theme.muted) + f" ok={self.ok_count}, opcional={self.optional_warn_count}, "
            f"warn={self.blocking_warn_count}, fail={self.fail_count}"
        )
        if self.fail_count:
            lines.append(styled("Resultado: FAIL; hay checks obligatorios en fallo.", theme.bad, bold=True))
        elif self.blocking_warn_count:
            lines.append(styled("Resultado: utilizable con advertencias obligatorias pendientes.", theme.warn))
        elif self.optional_warn_count:
            lines.append(
                styled(
                    "Resultado: OK; checks opcionales/offline no evaluados por config, sin advertencias bloqueantes.",
                    theme.ok,
                )
            )
        return "\n".join(lines)


class DoctorRunner:
    def __init__(
        self,
        *,
        workspace: Path,
        data_dir: Path | None = None,
        ollama_base_url: str | None = None,
        ollama_model: str | None = None,
        api_host: str = "127.0.0.1",
        api_port: int = 7654,
        requests_get: Callable[..., object] | None = None,
        which: Callable[[str], str | None] | None = None,
        model_registry: object | None = None,
        provider_registry: object | None = None,
        selection_snapshot: dict[str, object] | None = None,
        tool_registry: object | None = None,
        tool_evidence_ledger: object | None = None,
        graph_snapshot: dict[str, object] | None = None,
        conversation_scope: ConversationScope | None = None,
        hardware_probe: Callable[[], dict[str, object]] | None = None,
    ) -> None:
        self.workspace = workspace.resolve()
        self.data_dir = data_dir
        self.ollama_base_url = resolve_ollama_base_url(ollama_base_url)
        self.ollama_model = ollama_model or os.getenv("OLLAMA_MODEL", "llama3")
        self.api_host = api_host
        self.api_port = int(api_port)
        self._requests_get = requests_get or _get_local_ollama_tags
        self._which_injected = which is not None
        self._which = which or shutil.which
        self.model_registry = model_registry
        self.provider_registry = provider_registry
        self.selection_snapshot = selection_snapshot or {}
        self.tool_registry = tool_registry
        self.tool_evidence_ledger = tool_evidence_ledger
        self.graph_snapshot = graph_snapshot
        self._hardware_probe = hardware_probe
        resolver = getattr(tool_registry, "filesystem_scope_resolver", None)
        self.conversation_scope = conversation_scope or getattr(resolver, "conversation_scope", None)

    def run(self, on_check: Callable[[DoctorCheck], None] | None = None) -> DoctorReport:
        """Ejecuta los checks; ``on_check`` recibe cada resultado al registrarse (progreso).

        Las sondas de red (Ollama, backends de modelo, API local) esperan timeouts
        de 1-2 s cada una contra servicios apagados: corren en hilos, en paralelo
        con los checks locales, y se registran en el mismo orden de siempre.
        """
        checks: list[DoctorCheck] = []

        def record(*results: DoctorCheck | None) -> None:
            for result in results:
                if result is None:
                    continue
                checks.append(result)
                if on_check is not None:
                    on_check(result)

        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="nexo-doctor") as probes:
            ollama_probe = probes.submit(self._check_ollama)
            model_probe = probes.submit(self._check_model)
            backends_probe = probes.submit(self._check_model_backends)
            api_probe = probes.submit(self._check_api_port)
            for step in (
                self._check_python,
                self._check_venv,
                self._check_conversation_scope,
                self._check_workspace,
                self._check_data_dir,
                self._check_requirements,
                self._check_permissions,
                self._check_filesystem_tools,
                self._check_tool_registry,
                self._check_tool_evidence,
                self._check_git,
                self._check_tests,
                self._check_pyright,
                self._check_code_graph,
                self._check_isolation,
                self._check_sovereignty,
                self._check_license,
            ):
                record(step())
            record(ollama_probe.result(), model_probe.result())
            record(self._check_skills(), self._check_extras())
            record(*backends_probe.result())
            record(self._check_model_selection())
            record(self._check_hardware_resources())
            record(api_probe.result(), self._check_config())
        return DoctorReport(checks=tuple(checks))

    def _check_skills(self) -> DoctorCheck:
        try:
            from nexo.skills.loader import discover_skills

            result = discover_skills(self.workspace)
        except (ImportError, OSError, ValueError) as exc:
            return DoctorCheck("skills", FAIL, "Catalogo de Skills no disponible", str(exc))
        builtin = [record for record in result.records if record.source == "builtin"]
        builtin_bad = [record for record in builtin if record.status != "available"]
        if builtin_bad:
            return DoctorCheck(
                "skills",
                FAIL,
                "Skills builtin invalidas o incompatibles",
                ", ".join(record.manifest.skill_id for record in builtin_bad),
            )
        if result.errors:
            return DoctorCheck(
                "skills",
                WARN,
                "Hay Skills de workspace en cuarentena",
                "; ".join(result.errors[:3]),
                optional=True,
            )
        return DoctorCheck("skills", OK, "Skills declarativas verificadas", f"builtin={len(builtin)}")

    def _check_extras(self) -> DoctorCheck:
        try:
            from nexo.extras import ExtraManager

            records = ExtraManager(self.workspace).list_installed()
        except (ImportError, OSError, ValueError) as exc:
            return DoctorCheck("extras", FAIL, "Catalogo de extras no disponible", str(exc))
        tampered = [record.manifest.extra_id for record in records if record.status != "installed"]
        if tampered:
            return DoctorCheck("extras", FAIL, "Integridad de extras comprometida", ", ".join(tampered))
        detail = f"instalados={len(records)}; core=no depende de extras"
        return DoctorCheck(
            "extras",
            OK if records else WARN,
            "Extras locales verificados" if records else "No hay extras instalados",
            detail,
            optional=not records,
        )

    def _check_conversation_scope(self) -> DoctorCheck:
        scope = self.conversation_scope
        if scope is None:
            return DoctorCheck(
                "conversation_scope",
                WARN,
                "ConversationScope no conectado en este diagnostico",
                "Las sesiones de proyecto heredadas siguen siendo compatibles.",
                optional=True,
            )
        if not scope.scratch_directory.is_dir():
            return DoctorCheck(
                "conversation_scope",
                FAIL,
                "Directorio privado de conversacion no disponible",
                str(scope.scratch_directory),
            )
        unavailable = [str(item.path) for item in scope.working_directory_statuses() if not item.available]
        detail = (
            f"conversation={scope.conversation_id}; permission={scope.permission_mode.value}; "
            f"project={'si' if scope.has_project else 'no'}; working_dirs={len(scope.active_working_directories)}"
        )
        if unavailable:
            return DoctorCheck(
                "conversation_scope",
                WARN,
                "ConversationScope restaurado con carpetas no disponibles",
                f"{detail}; no disponibles={', '.join(unavailable)}",
            )
        return DoctorCheck("conversation_scope", OK, "ConversationScope persistente operativo", detail)

    def _check_python(self) -> DoctorCheck:
        version = sys.version_info
        text = f"Python {platform.python_version()} detectado"
        if version.major == 3 and version.minor >= 10:
            return DoctorCheck("python", OK, text)
        return DoctorCheck("python", FAIL, text, "Nexo requiere Python 3.10 o superior.")

    def _check_venv(self) -> DoctorCheck:
        if getattr(sys, "base_prefix", sys.prefix) != sys.prefix or os.getenv("VIRTUAL_ENV"):
            return DoctorCheck("venv", OK, "Entorno virtual activo", os.getenv("VIRTUAL_ENV", sys.prefix))
        if (self.workspace / ".venv").exists():
            return DoctorCheck(
                "venv", WARN, "Existe .venv pero no parece estar activo", str(self.workspace / ".venv"), optional=True
            )
        return DoctorCheck(
            "venv", WARN, "No se detecto venv activo", "Recomendado para instalaciones locales.", optional=True
        )

    def _check_data_dir(self) -> DoctorCheck:
        """F2.10: explica la carpeta de datos en uso y la migracion manual (nada se mueve solo)."""

        legacy = (self.workspace / LEGACY_DATA_DIR_NAME).is_dir()
        current = (self.workspace / DATA_DIR_NAME).is_dir()
        in_use = resolve_data_dir_name(self.workspace)
        legacy_env = legacy_env_names_in_use()
        env_note = (
            f" Variables heredadas en uso: {', '.join(legacy_env)}; renombralas a NEXO_* (NEXO_* gana si existen ambas)."
            if legacy_env
            else ""
        )
        migration = (
            f"Para migrar: cierra Nexo y renombra {LEGACY_DATA_DIR_NAME} a {DATA_DIR_NAME} en {self.workspace}. "
            "Nexo no mueve datos por su cuenta."
        )
        if legacy and current:
            return DoctorCheck(
                "data_dir",
                WARN,
                f"Existen {LEGACY_DATA_DIR_NAME} y {DATA_DIR_NAME}; Nexo usa {LEGACY_DATA_DIR_NAME} e ignora {DATA_DIR_NAME}",
                "Revisa cual tiene tu estado y deja solo una. " + migration + env_note,
                optional=True,
            )
        if in_use == LEGACY_DATA_DIR_NAME:
            return DoctorCheck(
                "data_dir",
                OK,
                f"Carpeta de datos heredada {LEGACY_DATA_DIR_NAME} en uso (compatible)",
                migration + env_note,
            )
        if legacy_env:
            return DoctorCheck("data_dir", WARN, f"Carpeta de datos: {in_use}", env_note.strip(), optional=True)
        return DoctorCheck("data_dir", OK, f"Carpeta de datos: {in_use}")

    def _check_workspace(self) -> DoctorCheck:
        if not self.workspace.exists():
            return DoctorCheck("workspace", FAIL, "Workspace no existe", str(self.workspace))
        if not self.workspace.is_dir():
            return DoctorCheck("workspace", FAIL, "Workspace no es un directorio", str(self.workspace))
        markers = [".git", "README.md", "requirements.txt", "pyproject.toml"]
        found = [marker for marker in markers if (self.workspace / marker).exists()]
        status = OK if found else WARN
        return DoctorCheck(
            "workspace",
            status,
            "Workspace valido" if found else "Workspace sin marcadores de proyecto",
            ", ".join(found) or str(self.workspace),
            optional=not found,
        )

    def _check_requirements(self) -> DoctorCheck:
        candidates = [
            self.workspace / "requirements.txt",
            self.workspace / "pyproject.toml",
            self.workspace / "setup.cfg",
        ]
        found = [path.name for path in candidates if path.exists()]
        if found:
            return DoctorCheck("requirements", OK, "Dependencias declaradas detectadas", ", ".join(found))
        return DoctorCheck("requirements", WARN, "No se detectaron archivos de dependencias", optional=True)

    def _check_permissions(self) -> DoctorCheck:
        target_dir = self.data_dir or (workspace_data_dir(self.workspace) / ".doctor")
        probe: Path | None = None
        created_dirs: list[Path] = []
        current = target_dir
        while not current.exists() and current.parent != current:
            created_dirs.append(current)
            current = current.parent
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            probe = target_dir / f"write_probe_{uuid4().hex}.tmp"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
        except OSError as exc:
            return DoctorCheck("permissions", FAIL, "Permisos de escritura insuficientes", str(exc))
        finally:
            if probe is not None:
                probe.unlink(missing_ok=True)
            for directory in created_dirs:
                try:
                    directory.rmdir()
                except OSError:
                    # Solo se retiran los directorios creados por esta probe y solo
                    # mientras sigan vacios; si algo mas los uso, se conservan.
                    break
        return DoctorCheck("permissions", OK, "Permisos de workspace correctos", str(target_dir))

    def _check_filesystem_tools(self) -> DoctorCheck:
        if self.tool_registry is None:
            return DoctorCheck("filesystem_tools", WARN, "Tools de filesystem no conectadas al doctor", optional=True)
        details: list[str] = []
        failures: list[str] = []
        # detect_project_type es lectura pura; inspect_project refrescaria (y
        # persistiria) el inventario, y el doctor debe ser libre de side-effects.
        for name, kwargs in (
            ("list_dir", {"path": ""}),
            ("list_roots", {}),
            ("detect_project_type", {}),
        ):
            result = self._execute_tool(name, **kwargs)
            if getattr(result, "ok", False):
                details.append(f"{name}=OK")
            else:
                failures.append(f"{name}: {getattr(result, 'blocked_reason', '') or getattr(result, 'output', '')}")
        for candidate_name in ("README.md", "models.yaml"):
            candidate = self.workspace / candidate_name
            if not candidate.exists():
                continue
            result = self._execute_tool("read_file", path=candidate_name)
            if getattr(result, "ok", False):
                details.append(f"read_file {candidate_name}=OK")
            else:
                failures.append(
                    f"read_file {candidate_name}: {getattr(result, 'blocked_reason', '') or getattr(result, 'output', '')}"
                )
        # Un search_repo real indexa todo el repo (~90 s en frio en un repo
        # mediano): el doctor solo verifica que la tool este registrada; el indice
        # se construye bajo demanda en el primer uso real.
        if self._tool_registered("search_repo"):
            details.append("search_repo=registrada")
        else:
            failures.append("search_repo: tool no registrada")
        traversal = self._execute_tool("read_file", path="../nexo_path_traversal_probe.txt")
        if getattr(traversal, "ok", False):
            failures.append("path traversal no fue bloqueado")
        else:
            details.append("path_traversal=blocked")
        if failures:
            return DoctorCheck("filesystem_tools", FAIL, "Filesystem/tools con errores reales", "; ".join(failures[:4]))
        return DoctorCheck("filesystem_tools", OK, "Filesystem/tools operativos", "; ".join(details))

    def _check_tool_registry(self) -> DoctorCheck:
        if self.tool_registry is None:
            return DoctorCheck("tool_registry", WARN, "Tool registry no disponible en este contexto", optional=True)
        specs = getattr(self.tool_registry, "specs", ())
        names = [str(getattr(spec, "name", "")) for spec in specs if str(getattr(spec, "name", ""))]
        required = {
            "add_working_directory",
            "apply_file_diff",
            "delete_path",
            "list_dir",
            "list_roots",
            "move_path",
            "open_as_project",
            "read_file",
            "read_many_files",
            "rename_path",
            "run_command",
            "search_files",
            "write_file",
        }
        missing = sorted(required.difference(names))
        if missing:
            return DoctorCheck("tool_registry", FAIL, "Tool registry incompleto", ", ".join(missing))
        return DoctorCheck("tool_registry", OK, f"Tool registry OK ({len(names)} registradas)", ", ".join(names[:10]))

    def _check_tool_evidence(self) -> DoctorCheck:
        if self.tool_evidence_ledger is None:
            return DoctorCheck("tool_evidence", WARN, "ToolEvidenceLedger no disponible", optional=True)
        recent_fn = getattr(self.tool_evidence_ledger, "recent", lambda **_: ())
        recent = recent_fn(limit=8)
        if not recent:
            return DoctorCheck(
                "tool_evidence",
                WARN,
                "Sin tool evidence reciente",
                str(getattr(self.tool_evidence_ledger, "file_path", "")),
                optional=True,
            )
        last = recent[-1]
        message = "ToolEvidenceLedger registra acciones reales"
        detail = f"{getattr(last, 'tool_name', '')} -> {getattr(last, 'status', '')}"
        return DoctorCheck("tool_evidence", OK, message, detail)

    def _tool_registered(self, name: str) -> bool:
        # AgentToolRegistry.specs es una propiedad (tupla de ToolSpec).
        specs: object = getattr(self.tool_registry, "specs", None) or ()
        if callable(specs):
            specs = specs()
        if not isinstance(specs, (tuple, list)):
            return False
        return any(getattr(spec, "name", "") == name for spec in specs)

    def _execute_tool(self, name: str, **kwargs: object):
        try:
            return self.tool_registry.execute(name, _source="command_context", **kwargs)
        except Exception as exc:
            return type("_FailedToolResult", (), {"ok": False, "blocked_reason": str(exc), "output": ""})()

    def _check_git(self) -> DoctorCheck:
        if self._which("git"):
            return DoctorCheck("git", OK, "Git disponible")
        return DoctorCheck("git", WARN, "Git no disponible en PATH", optional=True)

    def _check_tests(self) -> DoctorCheck:
        commands = []
        if (self.workspace / "pytest.ini").exists() or (self.workspace / "tests").is_dir():
            commands.append("python -m pytest")
        if (self.workspace / "scripts" / "test_clean.py").exists():
            commands.append("python scripts/test_clean.py")
        if (self.workspace / "package.json").exists():
            commands.append("npm test")
        if commands:
            return DoctorCheck("tests", OK, "Tests detectados", ", ".join(commands))
        return DoctorCheck("tests", WARN, "No se detectaron comandos de tests", optional=True)

    def _check_pyright(self) -> DoctorCheck:
        pyright = self._which("pyright")
        if pyright:
            return DoctorCheck("pyright", OK, "Pyright disponible", pyright)
        scripts_dirs: list[Path] = []
        if not self._which_injected:
            scripts_dirs.append(Path(sys.executable).resolve().parent)
        workspace_scripts = self.workspace / ".venv" / ("Scripts" if os.name == "nt" else "bin")
        if workspace_scripts not in scripts_dirs:
            scripts_dirs.append(workspace_scripts)
        for scripts_dir in scripts_dirs:
            local_pyright = scripts_dir / ("pyright.cmd" if os.name == "nt" else "pyright")
            local_pyright_exe = scripts_dir / "pyright.exe"
            if local_pyright.exists():
                return DoctorCheck("pyright", OK, "Pyright disponible", self._pyright_detail(local_pyright))
            if os.name == "nt" and local_pyright_exe.exists():
                return DoctorCheck("pyright", OK, "Pyright disponible", self._pyright_detail(local_pyright_exe))
        return DoctorCheck("pyright", WARN, "Pyright no instalado", optional=True)

    def _pyright_detail(self, path: Path) -> str:
        resolved = path.resolve()
        workspace_venv = (self.workspace / ".venv").resolve()
        detail = str(resolved)
        if workspace_venv in resolved.parents:
            if getattr(sys, "base_prefix", sys.prefix) == sys.prefix and not os.getenv("VIRTUAL_ENV"):
                return f"{detail} (workspace .venv detectado; no activo en este proceso)"
            return f"{detail} (workspace .venv activo)"
        return detail

    def _check_code_graph(self) -> DoctorCheck:
        """Estado del graph layer (vista A/C). Siempre OPCIONAL: nunca rompe doctor.

        Lee un snapshot ya sanitizado (``CodeKnowledgeGraph.stats()``); si falta o esta
        malformado, reporta degradacion (fallback BFS/risk-policy), nunca FAIL. El grafo
        es un acelerador y un guardia, jamas un bloqueante.
        """
        snapshot = self.graph_snapshot
        if not isinstance(snapshot, dict):
            return DoctorCheck(
                "code_graph",
                WARN,
                "Graph layer no configurado (deshabilitado o sin grafo)",
                "Fallback activo: pipeline usa BFS y patcher la politica de riesgo.",
                optional=True,
            )
        try:
            backend = str(snapshot.get("backend", "") or "desconocido")
            ready = bool(snapshot.get("ready", False))
            building = bool(snapshot.get("building", False))
            aborted = bool(snapshot.get("build_aborted", False))
            truncated = bool(snapshot.get("truncated", False))
            node_count = int(snapshot.get("node_count", 0) or 0)
            edge_count = int(snapshot.get("edge_count", 0) or 0)
            files_tracked = int(snapshot.get("files_tracked", 0) or 0)
            built_at = str(snapshot.get("built_at", "") or "")
        except (TypeError, ValueError) as exc:
            return DoctorCheck("code_graph", WARN, "Graph layer: snapshot ilegible", str(exc), optional=True)
        detail = (
            f"backend={backend}; nodos={node_count}; aristas={edge_count}; "
            f"archivos={files_tracked}; truncado={'si' if truncated else 'no'}"
        )
        if built_at:
            detail += f"; build={built_at}"
        if aborted:
            return DoctorCheck(
                "code_graph",
                WARN,
                "Graph layer: build abortado (timeout); fallback BFS activo",
                detail,
                optional=True,
            )
        if ready:
            message = f"Graph layer activo ({backend}, {node_count} nodos)"
            if truncated:
                message += " [truncado]"
            return DoctorCheck("code_graph", OK, message, detail, optional=True)
        if building:
            return DoctorCheck("code_graph", OK, "Graph layer construyendose en background", detail, optional=True)
        return DoctorCheck(
            "code_graph",
            WARN,
            "Graph layer aun no construido; fallback BFS activo",
            detail,
            optional=True,
        )

    def _check_isolation(self) -> DoctorCheck:
        """Tier de aislamiento que usa el runner y si el modo/perfil lo exige."""
        runner = getattr(self.tool_registry, "shell_runner", None)
        status_for = getattr(runner, "isolation_status", None)
        status: dict[str, Any] = {}
        raw_status = status_for() if callable(status_for) else ExecutionIsolation.detect().to_dict()
        if isinstance(raw_status, dict):
            status = dict(raw_status)
        mode = sandbox_mode()
        profile = str(status.get("risk_profile") or os.getenv("NEXO_RISK_PROFILE", "")).strip().lower()
        tier = f"{status.get('kind', 'none')}/{status.get('provider', 'none')}"
        reason = str(status.get("reason") or "")
        notes = [f"modo={mode}", f"perfil={profile or 'default'}"]
        if reason:
            notes.append(reason)
        if sandbox_host_on_approval():
            notes.append(
                "lo que apruebas a mano corre en tu equipo, no en el aislamiento (NEXO_SANDBOX_HOST_ON_APPROVAL)"
            )
        if sys.platform == "win32":
            notes.append(
                "Windows: lo que lanza el agente en el host corre en un Job Object (sin huerfanos); no aisla disco ni red"
            )
        if status.get("can_execute_untrusted"):
            return DoctorCheck(
                "isolation", OK, f"Aislamiento de ejecucion real: {tier} (modo {mode})", "; ".join(notes)
            )
        if isolation_required(profile):
            return DoctorCheck(
                "isolation",
                WARN,
                "Sin aislamiento real y el perfil/modo lo exige: el agente pedira aprobacion para ejecutar codigo del repositorio",
                "; ".join(notes),
            )
        return DoctorCheck(
            "isolation",
            WARN,
            "Sin aislamiento real: los repositorios no confiables requeriran aprobacion manual para ejecutar su codigo",
            "; ".join(notes),
            optional=True,
        )

    def _check_sovereignty(self) -> DoctorCheck:
        """Evalua la postura de egreso Q1-A de los 6 canales sin trafico ni exagerar local_strict."""
        from nexo.config import Settings
        from nexo.egress_policy import assess_egress_posture

        settings = Settings()
        runner = getattr(self.tool_registry, "shell_runner", None)
        status_for = getattr(runner, "isolation_status", None)
        raw_status = status_for() if callable(status_for) else None
        isolation = dict(raw_status) if isinstance(raw_status, dict) else ExecutionIsolation.detect()
        profile = (
            str(isolation.get("risk_profile") or settings.risk_profile).strip().lower()
            if isinstance(isolation, dict)
            else str(settings.risk_profile or "").strip().lower()
        )
        net_iso = (
            bool(isolation.net_isolated and isolation.can_execute_untrusted)
            if isinstance(isolation, ExecutionIsolation)
            else bool(isolation.get("net_isolated") and isolation.get("can_execute_untrusted"))
            if isinstance(isolation, dict)
            else False
        )
        posture = assess_egress_posture(
            privacy_mode=settings.model_privacy_mode,
            allow_cloud_fallback=settings.allow_cloud_fallback,
            web_search_backend=settings.web_search_backend,
            web_search_url=settings.web_search_url,
            ollama_base_url=self.ollama_base_url,
            risk_profile=profile,
            isolation=isolation,
            telemetry_enabled=False,
            daemon_contained=net_iso,
        )
        channel_summary = ", ".join(f"{name}={ch.status}" for name, ch in posture.channels.items())
        if posture.sovereignty_mode == "local_strict":
            return DoctorCheck(
                "sovereignty",
                OK,
                "Soberania de red efectiva: local_strict (6/6 canales contenidos)",
                channel_summary,
            )
        if posture.sovereignty_mode == "local_uncontained":
            return DoctorCheck(
                "sovereignty",
                WARN,
                "privacy_strict configurado sin contencion de red en los 6 canales (local_uncontained)",
                channel_summary,
            )
        if posture.sovereignty_mode == "egress_opt_in":
            return DoctorCheck(
                "sovereignty",
                WARN,
                "Soberania de red: egress_opt_in (canales externos habilitados por configuracion)",
                channel_summary,
                optional=True,
            )
        return DoctorCheck(
            "sovereignty",
            OK,
            "Soberania de red: local_first (egreso opt-in deshabilitado por defecto)",
            channel_summary,
        )

    def _check_license(self) -> DoctorCheck:
        try:
            from nexo.licensing import default_license_service

            payload = default_license_service().status().to_dict()
        except Exception as exc:
            return DoctorCheck("license", WARN, "Licencia local no evaluada", str(exc), optional=True)
        status = str(payload.get("status") or "free")
        effective_edition = str(payload.get("effective_edition") or "free")
        source = str(payload.get("source") or "default_free")
        expires_at = str(payload.get("expires_at") or "")
        degraded = bool(payload.get("degraded_to_free"))
        raw_messages = payload.get("messages")
        messages = [str(item) for item in raw_messages] if isinstance(raw_messages, list) else []
        detail_parts = [f"status={status}", f"source={source}"]
        if expires_at:
            detail_parts.append(f"expires_at={expires_at}")
        if messages:
            detail_parts.append("mensajes=" + " | ".join(str(item) for item in messages[:3]))
        detail = "; ".join(detail_parts)
        if degraded or source == "stored_invalid":
            return DoctorCheck(
                "license",
                WARN,
                f"Licencia local degradada a Free ({effective_edition})",
                detail,
                optional=True,
            )
        return DoctorCheck("license", OK, f"Licencia local efectiva: {effective_edition}", detail, optional=True)

    def _check_ollama(self) -> DoctorCheck:
        if self.model_registry is not None and not self._uses_enabled_provider("ollama"):
            return DoctorCheck("ollama", WARN, "Ollama no configurado como backend activo", optional=True)
        if loopback_proxies(self.ollama_base_url) is None:
            return DoctorCheck("ollama", WARN, "Ollama remoto omitido en el diagnostico local", optional=True)
        try:
            response = self._requests_get(f"{self.ollama_base_url}/api/tags", timeout=OLLAMA_TAGS_TIMEOUT_SECONDS)
            status_code = int(getattr(response, "status_code", 200) or 200)
            if status_code >= 400 and hasattr(response, "raise_for_status"):
                response.raise_for_status()
            return DoctorCheck("ollama", OK, "Ollama activo", self.ollama_base_url)
        except Exception as exc:
            return DoctorCheck(
                "ollama",
                WARN,
                "Ollama no respondio",
                f"{self.ollama_base_url} ({exc.__class__.__name__})",
                optional=True,
            )

    def _check_model(self) -> DoctorCheck:
        if self.model_registry is not None and not self._uses_enabled_provider("ollama"):
            return DoctorCheck("model", WARN, "Modelo Ollama no aplica al backend activo", optional=True)
        if loopback_proxies(self.ollama_base_url) is None:
            return DoctorCheck("model", WARN, "Modelo Ollama remoto omitido en el diagnostico local", optional=True)
        try:
            response = self._requests_get(f"{self.ollama_base_url}/api/tags", timeout=OLLAMA_TAGS_TIMEOUT_SECONDS)
            if hasattr(response, "raise_for_status"):
                response.raise_for_status()
            payload = response.json() if hasattr(response, "json") else {}
        except Exception as exc:
            return DoctorCheck(
                "model", WARN, f"Modelo local no verificado: {self.ollama_model}", exc.__class__.__name__, optional=True
            )
        models = payload.get("models", []) if isinstance(payload, dict) else []
        names = {str(item.get("name", "")).strip() for item in models if isinstance(item, dict)}
        if self.ollama_model in names or any(name.split(":", 1)[0] == self.ollama_model for name in names):
            return DoctorCheck("model", OK, f"Modelo local disponible: {self.ollama_model}")
        detail = ", ".join(sorted(name for name in names if name)[:6]) or "sin modelos listados"
        return DoctorCheck("model", WARN, f"Modelo local no disponible: {self.ollama_model}", detail, optional=True)

    def _check_api_port(self) -> DoctorCheck:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.settimeout(0.25)
                result = sock.connect_ex((self.api_host, self.api_port))
            finally:
                sock.close()
        except OSError as exc:
            return DoctorCheck(
                "api",
                WARN,
                "No se pudo sondear la API local",
                exc.__class__.__name__,
                optional=True,
            )
        if result == 0:
            return DoctorCheck("api", OK, f"API local disponible en {self.api_host}:{self.api_port}")
        return DoctorCheck(
            "api",
            WARN,
            f"API local no activa en {self.api_host}:{self.api_port}",
            "Arranca con nexo run --daemon --http-port 7654.",
            optional=True,
        )

    def _check_config(self) -> DoctorCheck:
        found = []
        for name in ("models.yaml", "user_models.yaml", "risk_policy.default.yaml", "NEXO.md", "AGENTS.md"):
            if (self.workspace / name).exists():
                found.append(name)
        if found:
            return DoctorCheck("config", OK, "Configuracion local detectada", ", ".join(found))
        return DoctorCheck(
            "config", WARN, "Configuracion local minima", "Puedes ejecutar nexo init para crear NEXO.md.", optional=True
        )

    def _check_model_backends(self) -> tuple[DoctorCheck, ...]:
        if self.model_registry is None or self.provider_registry is None:
            return ()
        aliases = getattr(self.model_registry, "aliases", None)
        resolve = getattr(self.model_registry, "resolve", None)
        health_for_alias = getattr(self.provider_registry, "health_for_alias", None)
        if not callable(aliases) or not callable(resolve) or not callable(health_for_alias):
            return ()
        checks: list[DoctorCheck] = []
        for alias in aliases():
            try:
                profile = resolve(alias)
                health = health_for_alias(alias)
            except Exception as exc:
                checks.append(
                    DoctorCheck(
                        f"model_backend:{alias}",
                        WARN,
                        f"Backend {alias} no pudo diagnosticarse",
                        str(exc),
                        optional=True,
                    )
                )
                continue
            title = self._provider_title(getattr(health, "provider", "") or getattr(profile, "provider", ""))
            endpoint = redact_base_url(str(getattr(health, "endpoint", "") or getattr(profile, "base_url", "")))
            model = str(getattr(health, "model", "") or getattr(profile, "model", ""))
            performance_profile = str(getattr(profile, "performance_profile", "") or "")
            context_tokens = int(getattr(profile, "max_context_tokens", 0) or 0)
            detail_parts = []
            if endpoint:
                detail_parts.append(f"endpoint={endpoint}")
            if model:
                detail_parts.append(f"model={model}")
            if performance_profile:
                detail_parts.append(f"perfil={performance_profile}")
            if context_tokens:
                detail_parts.append(f"contexto={context_tokens}")
            if not getattr(profile, "enabled", True):
                checks.append(
                    DoctorCheck(
                        f"model_backend:{alias}",
                        WARN,
                        f"Backend {alias} ({title}) desactivado por configuracion",
                        "; ".join(detail_parts),
                        optional=True,
                    )
                )
                continue
            if getattr(health, "available", False):
                checks.append(
                    DoctorCheck(
                        f"model_backend:{alias}",
                        OK,
                        f"Backend {alias} ({title}) disponible",
                        "; ".join(detail_parts),
                        optional=True,
                    )
                )
                continue
            error = str(
                getattr(health, "error", "") or getattr(profile, "runtime_blocker", lambda: "")() or "no disponible"
            )
            if error:
                detail_parts.append(error)
            checks.append(
                DoctorCheck(
                    f"model_backend:{alias}",
                    WARN,
                    f"Backend {alias} ({title}) no disponible",
                    "; ".join(part for part in detail_parts if part),
                    optional=True,
                )
            )
        return tuple(checks)

    def _check_model_selection(self) -> DoctorCheck | None:
        selection = self.selection_snapshot.get("selection")
        if not isinstance(selection, dict):
            selection = getattr(self.model_registry, "selection", None)
            if selection is not None and hasattr(selection, "to_dict"):
                try:
                    selection = selection.to_dict()
                except Exception:
                    selection = None
        if not isinstance(selection, dict):
            return None
        fallback = selection.get("fallback_order", [])
        if isinstance(fallback, (list, tuple)):
            fallback_text = ", ".join(str(item) for item in fallback if str(item).strip()) or "n/a"
        else:
            fallback_text = "n/a"
        return DoctorCheck(
            "model_selection",
            OK,
            (
                "Seleccion de modelos: "
                f"{selection.get('mode', 'auto')} -> {selection.get('default_backend', 'local_default')}"
            ),
            (
                f"runtime_switching={'activo' if selection.get('allow_runtime_switching', True) else 'desactivado'}; "
                f"fallback={fallback_text}"
            ),
            optional=True,
        )

    def _check_hardware_resources(self) -> DoctorCheck:
        """Reporta RAM/VRAM realmente observables, presion de recursos y motivo si falta un contador."""
        probe_fn = self._hardware_probe
        if probe_fn is None:
            from nexo.model_benchmark import probe_local_hardware

            probe_fn = probe_local_hardware
        try:
            hw = dict(probe_fn() or {})
        except Exception as exc:  # noqa: BLE001
            return DoctorCheck(
                "hardware_resources",
                WARN,
                "Hardware local: contadores de RAM/VRAM no observables",
                f"ram_status=unknown; vram_status=unknown; motivo={exc.__class__.__name__}: {exc}",
                optional=True,
            )

        raw_cores = hw.get("cpu_cores")
        cpu_cores = (
            raw_cores if (isinstance(raw_cores, int) and not isinstance(raw_cores, bool) and raw_cores > 0) else 1
        )
        ram_total = hw.get("ram_total_mb")
        ram_avail = hw.get("ram_available_mb")
        ram_status = str(hw.get("ram_status") or ("measured" if isinstance(ram_total, int) else "unknown"))
        vram_status = str(hw.get("vram_status") or "unknown")
        raw_gpus = hw.get("gpus")
        gpus = [dict(g) for g in raw_gpus if isinstance(g, dict)] if isinstance(raw_gpus, list) else []

        ram_pressure = "unknown"
        ram_note = "ram=unknown (contador RAM del SO no disponible)"
        if (
            ram_status == "measured"
            and isinstance(ram_total, int)
            and not isinstance(ram_total, bool)
            and ram_total > 0
        ):
            if isinstance(ram_avail, int) and not isinstance(ram_avail, bool) and ram_avail >= 0:
                used_pct = round(100.0 * max(0, ram_total - ram_avail) / float(ram_total), 1)
                if ram_avail < 1024 or used_pct >= 90.0:
                    ram_pressure = "high"
                elif ram_avail < 2048 or used_pct >= 75.0:
                    ram_pressure = "moderate"
                else:
                    ram_pressure = "low"
                ram_note = f"ram={ram_avail}/{ram_total} MB libres (uso={used_pct}%, presion={ram_pressure})"
            else:
                ram_note = f"ram_total={ram_total} MB; disponible=unknown (contador de RAM libre no disponible)"

        vram_pressure = "unknown"
        vram_reason = str(hw.get("vram_reason") or "sin GPU CUDA o nvidia-smi observable en PATH")
        if vram_status == "measured" and gpus:
            free_values = [v for g in gpus if isinstance((v := g.get("vram_free_mb")), int) and not isinstance(v, bool)]
            gpu_labels = [
                f"{g.get('name', 'GPU')}:{g.get('vram_free_mb', '?')}/{g.get('vram_total_mb', '?')} MB" for g in gpus
            ]
            if free_values:
                best_free = max(free_values)
                vram_pressure = "high" if best_free < 1024 else ("moderate" if best_free < 2048 else "low")
            vram_note = f"vram={', '.join(gpu_labels)} (presion={vram_pressure})"
        else:
            vram_note = f"vram=unknown (motivo: {vram_reason})"

        pressure_overall = (
            "high"
            if ram_pressure == "high" or vram_pressure == "high"
            else ("moderate" if ram_pressure == "moderate" or vram_pressure == "moderate" else ram_pressure)
        )
        detail = f"cpu_cores={cpu_cores}; {ram_note}; {vram_note}; pressure={pressure_overall}"
        if pressure_overall == "high":
            return DoctorCheck(
                "hardware_resources",
                WARN,
                "Presion de recursos alta en RAM/VRAM local",
                detail,
                optional=False,
            )
        if ram_status != "measured":
            return DoctorCheck(
                "hardware_resources",
                WARN,
                f"Hardware local: RAM no observable; CPU={cpu_cores} nucleos",
                detail,
                optional=True,
            )
        vram_headline = gpus[0].get("name", "GPU") if (vram_status == "measured" and gpus) else "VRAM no observable"
        return DoctorCheck(
            "hardware_resources",
            OK,
            f"Hardware local: RAM {ram_avail}/{ram_total} MB (presion={pressure_overall}), {vram_headline}",
            detail,
        )

    def _uses_enabled_provider(self, provider_name: str) -> bool:
        if self.model_registry is None:
            return True
        iter_profiles = getattr(self.model_registry, "iter_profiles", None)
        if not callable(iter_profiles):
            return True
        for profile in iter_profiles():
            provider = str(getattr(profile, "provider", "")).strip().lower()
            enabled = bool(getattr(profile, "enabled", True))
            if provider == provider_name and enabled:
                return True
        return False

    @staticmethod
    def _provider_title(provider: str) -> str:
        normalized = str(provider or "").strip().lower()
        if normalized == "ollama":
            return "Ollama"
        if normalized == "anthropic":
            return "Anthropic"
        if normalized == "llamacpp":
            return "llama.cpp"
        if normalized.startswith("openai"):
            return "OpenAI-compatible"
        return normalized or "provider"
