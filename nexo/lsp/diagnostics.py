from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from nexo.execution_isolation import (
    DETECTION_LOCK,
    ExecutionIsolation,
    isolation_required,
    isolation_wanted,
    new_container_name,
)
from nexo.lsp.capabilities import LspCapabilityDetector, language_for_path
from nexo.lsp.models import LspDiagnostic
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import ProjectRiskPolicy
from nexo.shell_runner import scrubbed_subprocess_env

_PYRIGHT_SEVERITY = {
    "error": "error",
    "warning": "warning",
    "information": "information",
    "hint": "hint",
}


@dataclass(frozen=True)
class PyrightParseResult:
    diagnostics: tuple[LspDiagnostic, ...]
    parsed_ok: bool
    failure_reason: str = ""


def parse_pyright_json(raw: str, project_root: Path) -> tuple[LspDiagnostic, ...]:
    """Legacy tuple wrapper for callers that only need validated diagnostics."""

    result = parse_pyright_result(raw, project_root)
    return result.diagnostics if result.parsed_ok else ()


def parse_pyright_result(raw: str, project_root: Path) -> PyrightParseResult:
    """Parse `pyright --outputjson` stdout without turning failures into success.

    Valid output must be a JSON object containing ``generalDiagnostics`` as a list.
    The list may be empty; malformed or contract-incompatible output is reported
    explicitly via ``parsed_ok=False``.
    """
    if not raw:
        return PyrightParseResult((), False, "pyright stdout vacio")
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return PyrightParseResult((), False, "pyright stdout no es JSON valido")
    if not isinstance(data, dict):
        return PyrightParseResult((), False, "pyright JSON no es un objeto")
    raw_diagnostics = data.get("generalDiagnostics")
    if not isinstance(raw_diagnostics, list):
        return PyrightParseResult((), False, "pyright JSON no contiene generalDiagnostics como lista")
    out: list[LspDiagnostic] = []
    for item in raw_diagnostics:
        if not isinstance(item, dict):
            return PyrightParseResult((), False, "pyright generalDiagnostics contiene elementos invalidos")
        rng = item.get("range") or {}
        start = rng.get("start") or {} if isinstance(rng, dict) else {}
        file_path = str(item.get("file", ""))
        try:
            rel = str(Path(file_path).resolve().relative_to(project_root.resolve()).as_posix())
        except (ValueError, OSError):
            rel = file_path
        out.append(
            LspDiagnostic(
                path=rel,
                line=(int(start.get("line", 0)) + 1) if isinstance(start, dict) and "line" in start else None,
                column=(int(start.get("character", 0)) + 1)
                if isinstance(start, dict) and "character" in start
                else None,
                severity=_PYRIGHT_SEVERITY.get(str(item.get("severity", "")).lower(), "information"),
                code=str(item.get("rule")) if item.get("rule") else None,
                message=str(item.get("message", "")).strip(),
                source="pyright",
            )
        )
    return PyrightParseResult(tuple(out), True, "")


class LspDiagnosticsProvider:
    """Runs a one-shot diagnostics pass via the installed server (pyright).

    One-shot CLI (`pyright --outputjson`) instead of a persistent LSP process:
    simpler, deterministic, testable, and good enough for validation gating.
    Absent server -> empty result with a clear fallback reason.

    Informe #25 1.2 (GAP-NEXO-005): tsc/pyright parsean configuracion del repo
    inspeccionado (tsconfig.json con plugins, proyecos pyright) y por tanto
    cuentan como ejecucion de codigo del repo. Con perfil untrusted_repo sin
    aislamiento real NO corren en el host (fail-closed con motivo explicito);
    con provider real disponible se envuelven en el contenedor.
    """

    def __init__(
        self,
        project_root: Path,
        *,
        detector: LspCapabilityDetector | None = None,
        timeout_seconds: int = 60,
        runner=subprocess.run,
        risk_policy: ProjectRiskPolicy | None = None,
        isolation: ExecutionIsolation | None = None,
    ) -> None:
        self.project_root = Path(project_root)
        self.detector = detector or LspCapabilityDetector()
        self.timeout_seconds = timeout_seconds
        self._runner = runner
        self.risk_policy = risk_policy
        self._isolation = isolation

    def _isolation_ready(self) -> ExecutionIsolation:
        # Cerrojo y primer-resultado-gana: el gate y el envoltorio de una operacion leen el mismo tier.
        found = self._isolation
        if found is None:
            with DETECTION_LOCK:
                found = self._isolation
                if found is None:
                    found = self._isolation = ExecutionIsolation.detect()
        return found

    def _risk_profile(self) -> str:
        return str(getattr(self.risk_policy, "risk_profile", "") or "")

    def _untrusted_without_isolation(self) -> bool:
        """Fail-closed: el repo exige aislamiento (untrusted o modo strict) y no hay tier real."""
        if self.risk_policy is None or not isolation_required(self._risk_profile()):
            return False
        return not self._isolation_ready().can_execute_untrusted

    def _untrusted_gate_reason(self) -> str:
        return (
            "perfil untrusted_repo sin aislamiento real: diagnostics tsc/pyright "
            "ejecutarian configuracion del repo en el host y quedan bloqueados (fail-closed)"
        )

    def _wrapped_server_invocation(self, argv: list[str]) -> tuple[list[str], Path, str]:
        """argv, cwd y nombre de contenedor para invocar el server: envuelto en
        contenedor solo con repo untrusted y provider real (nombre no vacio); en
        cualquier otro caso, host como siempre."""
        if self.risk_policy is None or not isolation_wanted(self._risk_profile()):
            return argv, self.project_root, ""
        isolation = self._isolation_ready()
        if not isolation.can_execute_untrusted:
            return argv, self.project_root, ""
        container_name = new_container_name()
        wrapped = isolation.wrap_command(
            argv,
            cwd=self.project_root,
            project_root=self.project_root,
            name=container_name,
        )
        return wrapped, self.project_root.resolve(), container_name

    def _release_container(self, container_name: str) -> None:
        """Tras un timeout el cliente muere pero el contenedor sigue: se retira."""
        if container_name:
            self._isolation_ready().force_remove(container_name)

    def get_diagnostics(self, path: str) -> tuple[bool, tuple[LspDiagnostic, ...], str]:
        from nexo.lsp.multilang import (
            json_diagnostics,
            typescript_diagnostics,
            yaml_diagnostics,
        )

        language = language_for_path(path) or "python"
        target = self.project_root / path if not Path(path).is_absolute() else Path(path)
        try:
            rel = str(target.resolve().relative_to(self.project_root.resolve()).as_posix())
        except (ValueError, OSError):
            rel = str(path)

        if language == "json":
            # Native JSON validation — always available, no server needed.
            return (True, json_diagnostics(target, rel), "")
        if language == "yaml":
            return yaml_diagnostics(target, rel)
        if self._untrusted_without_isolation():
            return (False, (), self._untrusted_gate_reason())
        if language in {"javascript", "typescript"}:
            return typescript_diagnostics(self.project_root, runner=self._ts_runner())

        status = self.detector.server_for(language)
        if not status.available:
            return (False, (), status.reason or "language server no disponible")
        if language != "python":
            return (
                False,
                (),
                f"diagnostics one-shot soportado solo para python (lenguaje={language})",
            )
        return self._run_pyright(str(target), status.server)

    def _ts_runner(self):
        """Runner para tsc: entorno sin secretos y, con repo untrusted + provider
        real, envuelto en contenedor."""

        def _runner(argv, **kwargs):
            wrapped, cwd, container_name = self._wrapped_server_invocation(list(argv))
            kwargs["cwd"] = str(cwd)
            kwargs["env"] = scrubbed_subprocess_env()
            try:
                return self._runner(wrapped, **kwargs)
            except subprocess.TimeoutExpired:
                self._release_container(container_name)
                raise

        return _runner

    def get_workspace_diagnostics(self) -> tuple[bool, tuple[LspDiagnostic, ...], str]:
        if self._untrusted_without_isolation():
            return (False, (), self._untrusted_gate_reason())
        status = self.detector.server_for("python")
        if not status.available:
            return (False, (), status.reason or "language server no disponible")
        return self._run_pyright(str(self.project_root), status.server)

    def _run_pyright(self, target: str, server: str) -> tuple[bool, tuple[LspDiagnostic, ...], str]:
        executable = "pyright" if server.startswith("pyright") else server
        argv, cwd, container_name = self._wrapped_server_invocation([executable, "--outputjson", target])
        try:
            completed = self._runner(
                argv,
                cwd=str(cwd),
                env=scrubbed_subprocess_env(),
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            self._release_container(container_name)
            return (False, (), f"{executable} excedio timeout de {self.timeout_seconds}s")
        except OSError as exc:
            return (False, (), f"{executable} no disponible: {exc}")
        except subprocess.SubprocessError as exc:
            return (False, (), f"fallo al ejecutar {executable}: {exc}")
        parsed = parse_pyright_result(completed.stdout or "", self.project_root)
        if parsed.parsed_ok:
            return (True, parsed.diagnostics, "")
        stderr = redact_sensitive_text((completed.stderr or "").strip(), 600)
        reason = parsed.failure_reason
        if getattr(completed, "returncode", 0):
            reason = f"{reason}; returncode={completed.returncode}"
        if stderr:
            reason = f"{reason}; stderr={stderr}"
        return (False, (), reason)
