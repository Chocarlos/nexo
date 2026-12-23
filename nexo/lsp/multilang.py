from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from nexo.lsp.models import LspDiagnostic


def json_diagnostics(target: Path, rel: str) -> tuple[LspDiagnostic, ...]:
    """Native JSON validation — always available, no external server.

    A malformed JSON file yields exactly one error diagnostic with the
    line/column reported by the stdlib parser. Valid JSON yields none.
    """
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return (
            LspDiagnostic(
                path=rel,
                line=None,
                column=None,
                severity="error",
                code="io",
                message=f"no se pudo leer el archivo: {exc}",
                source="json-native",
            ),
        )
    try:
        json.loads(text)
    except json.JSONDecodeError as exc:
        return (
            LspDiagnostic(
                path=rel,
                line=exc.lineno,
                column=exc.colno,
                severity="error",
                code="json-syntax",
                message=exc.msg,
                source="json-native",
            ),
        )
    return ()


def yaml_diagnostics(target: Path, rel: str) -> tuple[bool, tuple[LspDiagnostic, ...], str]:
    """YAML validation via PyYAML if importable; otherwise unavailable.

    Returns (available, diagnostics, reason). Never raises.
    """
    try:
        import yaml  # type: ignore
    except ModuleNotFoundError:
        return (False, (), "PyYAML no instalado; validacion YAML no disponible (fallback)")
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return (
            True,
            (
                LspDiagnostic(
                    path=rel,
                    line=None,
                    column=None,
                    severity="error",
                    code="io",
                    message=f"no se pudo leer: {exc}",
                    source="yaml",
                ),
            ),
            "",
        )
    try:
        yaml.safe_load(text)
    except yaml.YAMLError as exc:  # type: ignore[attr-defined]
        mark = getattr(exc, "problem_mark", None)
        return (
            True,
            (
                LspDiagnostic(
                    path=rel,
                    line=(mark.line + 1) if mark is not None else None,
                    column=(mark.column + 1) if mark is not None else None,
                    severity="error",
                    code="yaml-syntax",
                    message=str(getattr(exc, "problem", exc)).strip() or "YAML invalido",
                    source="yaml",
                ),
            ),
            "",
        )
    return (True, (), "")


def typescript_diagnostics(
    project_root: Path,
    *,
    runner=subprocess.run,
    timeout_seconds: int = 90,
) -> tuple[bool, tuple[LspDiagnostic, ...], str]:
    """Type-check JS/TS via `tsc --noEmit` when a tsconfig + tsc exist.

    No tsconfig or no tsc -> unavailable with a clear reason (safe fallback).
    """
    tsconfig = project_root / "tsconfig.json"
    if not tsconfig.exists():
        return (False, (), "sin tsconfig.json; type-check TS no aplicable (fallback)")
    if not shutil.which("tsc"):
        return (False, (), "tsc no instalado; type-check TS no disponible (fallback)")
    try:
        completed = runner(
            ["tsc", "--noEmit", "--pretty", "false"],
            cwd=str(project_root),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return (False, (), f"fallo al ejecutar tsc: {exc}")
    return (True, _parse_tsc_output(completed.stdout or "", completed.stderr or ""), "")


def _parse_tsc_output(stdout: str, stderr: str) -> tuple[LspDiagnostic, ...]:
    out: list[LspDiagnostic] = []
    for line in (stdout + "\n" + stderr).splitlines():
        line = line.strip()
        # Format: path(line,col): error TSxxxx: message
        if "): error TS" not in line and "): warning TS" not in line:
            continue
        try:
            location, _, rest = line.partition("): ")
            path_part, _, pos_part = location.partition("(")
            line_no, _, col_no = pos_part.partition(",")
            severity, _, code_msg = rest.partition(" ")
            code, _, message = code_msg.partition(": ")
            out.append(
                LspDiagnostic(
                    path=path_part.replace("\\", "/"),
                    line=int(line_no) if line_no.isdigit() else None,
                    column=int(col_no) if col_no.isdigit() else None,
                    severity="error" if severity.startswith("error") else "warning",
                    code=code.strip() or None,
                    message=message.strip(),
                    source="tsc",
                )
            )
        except (ValueError, AttributeError):
            continue
    return tuple(out)
