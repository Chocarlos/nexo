"""Pistas de observacion para el bucle de tools del turno (Plus 1, 2 y 3).

Lo que el arnes ya sabe -sintaxis de lo recien escrito, impacto en el grafo,
fallos previos de un archivo- llega al modelo en el momento justo: como texto
anadido a la observacion de ``write_file``/``apply_file_diff`` (y de
``read_file``). Las reglas del modulo:

- Best-effort y fail-open: el fallo de una pista no altera, retrasa ni tumba la
  tool; el resultado original se devuelve intacto.
- Solo fuentes de agente (``AGENT_HINT_SOURCES``): ``/read-file``, HTTP y MCP
  devuelven exactamente lo que devolvian.
- El estado de la tool no cambia: la escritura ocurrio y sigue siendo ``ok``.
  No hay rollback automatico; el modelo corrige en el paso siguiente.
- Lectura fresca del disco (como ``tool_read_window``, pjm #0218): el grafo y el
  inventario pueden ir por detras justo cuando el propio turno crea modulos
  nuevos, asi que no deciden si un import local resuelve.
"""

from __future__ import annotations

import ast
import importlib
import json
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Any

from nexo.filesystem_scope import FilesystemLocation
from nexo.tool_read_window import read_py_source
from nexo.turn_edit_memory import (
    TEST_TOOLS,
    TURN_MEMORY_SOURCES,
    TurnEditTracker,
    is_test_path,
    record_test_outcome,
)
from nexo.turn_edit_memory import enabled as turn_memory_enabled

if TYPE_CHECKING:
    from nexo.code_graph import CodeKnowledgeGraph
    from nexo.operational_memory import OperationalMemory
    from nexo.tools import AgentToolRegistry, ToolResult

# Superficies que reciben pistas. Misiones deterministas (``mission_controller``,
# ``runtime_job``) y superficies externas (http, mcp, composer) quedan fuera.
AGENT_HINT_SOURCES = frozenset({"turn_tool_loop", "subagent", "agent_runtime"})
WRITE_TOOLS = frozenset({"write_file", "apply_file_diff", "multi_edit_file"})

# Clases de pista que se anuncian en el evento ``observation_hint`` (lo cuentan las evaluaciones).
HINT_KINDS = ("syntax_alert", "import_alert", "impact", "memory")
HINT_EVENT = "observation_hint"

_MAX_FOOTER_ITEMS = 5
_MAX_MEMORY_FAILURES = 2
_MAX_MEMORY_TEXT = 200
_MAX_IMPORT_ALERTS = 3
_MAX_MESSAGE_CHARS = 160
_MAX_SOURCE_LINE_CHARS = 160
# JSON "con comentarios" por convencion: no se valida como JSON estricto.
_JSONC_PREFIXES = ("tsconfig", "jsconfig", ".eslintrc", ".babelrc")
_JSONC_DIRS = frozenset({".vscode", ".devcontainer"})
_TS_SUFFIXES = frozenset({".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"})
_IMPORT_GUARD_NAMES = frozenset({"ImportError", "ModuleNotFoundError", "Exception", "BaseException"})
_NATIVE_MODULE_SUFFIXES = frozenset({".pyd", ".so", ".pyi"})
_TOML_POSITION_RE = re.compile(r"\s*\(at line (\d+), column (\d+)\)\s*$")


# ───────────────────────── Plus 3: aviso de sintaxis ─────────────────────────


def post_write_diagnostics(abs_path: Path, rel: str, *, project_root: Path | None = None) -> str:
    """Aviso si el archivo recien escrito no parsea (o importa un modulo local
    que no existe); cadena vacia si todo esta bien o el tipo no se comprueba.

    Cubre Python, JSON, YAML y TOML; TS/JS solo con el extra ``graph-ts``.
    Lee el archivo ya escrito (lectura fresca) y omite lo que excede
    ``MAX_PY_SOURCE_BYTES`` o parece binario.
    """
    suffix = abs_path.suffix.lower()
    checker = _CHECKERS.get(suffix)
    if checker is None and suffix in _TS_SUFFIXES:
        checker = _check_typescript
    if checker is None:
        return ""
    source = read_py_source(abs_path)
    if source is None or "\x00" in source:
        return ""
    if source.startswith("﻿"):
        source = source[1:]  # BOM de utf-8-sig: el interprete y los parsers lo aceptan
    try:
        return checker(source, abs_path, rel, project_root)
    except Exception:  # noqa: BLE001 - el diagnostico es una ayuda, nunca un fallo de la tool
        return ""


def _check_python(source: str, abs_path: Path, rel: str, project_root: Path | None) -> str:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return _alert(
            "AST",
            rel,
            exc.lineno,
            exc.offset,
            type(exc).__name__,
            exc.msg,
            exc.text or _line_at(source, exc.lineno),
        )
    except (ValueError, RecursionError, MemoryError):
        return ""
    return _unresolved_import_alert(tree, abs_path, rel, project_root) if "import" in source else ""


def _check_json(source: str, abs_path: Path, rel: str, project_root: Path | None) -> str:
    if _is_jsonc(abs_path):
        return ""
    try:
        json.loads(source)
    except json.JSONDecodeError as exc:
        return _alert("JSON", rel, exc.lineno, exc.colno, "JSONDecodeError", exc.msg, _line_at(source, exc.lineno))
    except (ValueError, RecursionError):
        return ""
    return ""


def _check_yaml(source: str, abs_path: Path, rel: str, project_root: Path | None) -> str:
    try:
        import yaml
    except ImportError:
        return ""
    if "{{" in source or "{%" in source:
        return ""  # plantilla (Helm, Jinja): no es YAML hasta renderizarla
    try:
        for _ in yaml.load_all(source, Loader=yaml.SafeLoader):
            pass
    except yaml.constructor.ConstructorError:
        return ""  # etiquetas propias (!Ref, !!python/...): la sintaxis es valida
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        lineno = mark.line + 1 if mark is not None else None
        column = mark.column + 1 if mark is not None else None
        message = exc.problem or exc.context or "error de YAML"
        return _alert("YAML", rel, lineno, column, type(exc).__name__, message, _line_at(source, lineno))
    except yaml.YAMLError as exc:
        return _alert("YAML", rel, None, None, type(exc).__name__, str(exc), "")
    return ""


def _check_toml(source: str, abs_path: Path, rel: str, project_root: Path | None) -> str:
    try:
        tomllib = importlib.import_module("tomllib")
    except ModuleNotFoundError:
        return ""  # Python 3.10 no trae tomllib: se omite
    try:
        tomllib.loads(source)
    except tomllib.TOMLDecodeError as exc:
        message = str(exc)
        lineno = getattr(exc, "lineno", None)
        column = getattr(exc, "colno", None)
        located = _TOML_POSITION_RE.search(message)
        if located is not None:
            message = message[: located.start()]
            lineno = lineno or int(located.group(1))
            column = column or int(located.group(2))
        return _alert("TOML", rel, lineno, column, "TOMLDecodeError", message, _line_at(source, lineno))
    return ""


def _check_typescript(source: str, abs_path: Path, rel: str, project_root: Path | None) -> str:
    from nexo.code_graph_ts import first_syntax_error

    located = first_syntax_error(abs_path.name, source.encode("utf-8"))
    if located is None:
        return ""
    lineno, column = located
    return _alert(
        "AST", rel, lineno, column, "SyntaxError", "error de sintaxis (tree-sitter)", _line_at(source, lineno)
    )


_CHECKERS = {
    ".py": _check_python,
    ".json": _check_json,
    ".yaml": _check_yaml,
    ".yml": _check_yaml,
    ".toml": _check_toml,
}


def _is_jsonc(path: Path) -> bool:
    name = path.name.lower()
    return name.startswith(_JSONC_PREFIXES) or any(part in _JSONC_DIRS for part in path.parts)


def _line_at(source: str, lineno: int | None) -> str:
    if not lineno or lineno < 1:
        return ""
    lines = source.split("\n")  # como los parsers: splitlines() tambien parte en \f y
    return lines[lineno - 1] if lineno <= len(lines) else ""


def _alert(
    kind: str, rel: str, lineno: int | None, column: int | None, error: str, message: str, line_text: str
) -> str:
    """``[Alerta KIND] ruta:linea:col Error: mensaje`` + la linea con marcador."""
    where = rel
    if lineno:
        where = f"{where}:{lineno}" + (f":{column}" if column else "")
    text = " ".join(str(message or "").split())[:_MAX_MESSAGE_CHARS]
    head = f"[Alerta {kind}] {where} {error}: {text}. El archivo quedo escrito asi; corrigelo antes de seguir."
    if not lineno or not line_text.strip():
        return head
    shown = line_text.rstrip("\r\n").replace("\t", " ")[:_MAX_SOURCE_LINE_CHARS]
    prefix = f"{lineno:>5}: "
    lines = [head, prefix + shown]
    if column and 1 <= column <= len(shown) + 1:
        lines.append(" " * (len(prefix) + column - 1) + "^")
    return "\n".join(lines)


# ───────────────────────── imports locales que no existen ─────────────────────────


def _unresolved_import_alert(tree: ast.AST, abs_path: Path, rel: str, project_root: Path | None) -> str:
    if project_root is None:
        return ""
    try:
        abs_path.resolve().relative_to(project_root.resolve())
    except (ValueError, OSError):
        return ""  # fuera del workspace no hay raiz de imports que comprobar
    collector = _ImportCollector()
    collector.visit(tree)
    missing: list[str] = []
    for module, lineno in collector.found:
        hint = _missing_local_module(module, project_root)
        if hint:
            missing.append(f"[Alerta import] {rel}:{lineno} import local no resuelto: {module} ({hint})")
            if len(missing) >= _MAX_IMPORT_ALERTS:
                break
    return "\n".join(missing)


class _ImportCollector(ast.NodeVisitor):
    """Imports absolutos del archivo, sin los protegidos por try/except ImportError."""

    def __init__(self) -> None:
        self.found: list[tuple[str, int]] = []
        self._guarded = 0

    def generic_visit(self, node: ast.AST) -> None:
        # Only statement suites can contain imports. Expressions never contain an import statement.
        for field in ("body", "orelse", "finalbody", "handlers", "cases"):
            suite = getattr(node, field, ())
            if isinstance(suite, list):
                for child in suite:
                    self.visit(child)

    def _visit_try_like(self, node: ast.Try) -> None:
        guarded = any(_handler_catches_import_error(handler) for handler in node.handlers)
        self._guarded += int(guarded)
        for child in node.body:
            self.visit(child)
        self._guarded -= int(guarded)
        for child in (*node.handlers, *node.orelse, *node.finalbody):
            self.visit(child)

    def visit_Try(self, node: ast.Try) -> None:
        self._visit_try_like(node)

    def visit_TryStar(self, node: Any) -> None:
        # ``except*`` (3.11+); ast.TryStar no existe en el target de mypy (3.10) y en
        # 3.10 este metodo nunca se invoca. Comparte los campos con ast.Try.
        self._visit_try_like(node)

    def visit_Import(self, node: ast.Import) -> None:
        if not self._guarded:
            self.found.extend((alias.name, node.lineno) for alias in node.names)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if not self._guarded and not node.level and node.module:
            self.found.append((node.module, node.lineno))


def _handler_catches_import_error(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    names = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(_expr_name(item) in _IMPORT_GUARD_NAMES for item in names)


def _expr_name(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _missing_local_module(module: str, root: Path) -> str:
    """Pista de lo que falta si ``module`` es local (su raiz esta en el workspace)
    y no resuelve; vacia si resuelve o no es un modulo local."""
    parts = module.split(".")
    if not all(part.isidentifier() for part in parts):
        return ""
    top = root / parts[0]
    if not ((root / f"{parts[0]}.py").is_file() or (top / "__init__.py").is_file()):
        return ""  # libreria estandar/externa o carpeta sin __init__.py: no se comprueba
    cursor = root
    for index, part in enumerate(parts):
        is_last = index == len(parts) - 1
        if _module_part_exists(cursor, part, is_last=is_last):
            cursor = cursor / part
            continue
        relative = "/".join(parts[: index + 1])
        return f"no existe {relative}.py ni {relative}/" if is_last else f"no existe el paquete {relative}/"
    return ""


def _module_part_exists(parent: Path, part: str, *, is_last: bool) -> bool:
    if (parent / part).is_dir():
        return True  # paquete (o namespace package)
    if not is_last:
        return False  # un modulo suelto no tiene submodulos
    if (parent / f"{part}.py").is_file():
        return True
    try:
        return any(item.suffix in _NATIVE_MODULE_SUFFIXES for item in parent.glob(f"{part}.*"))
    except OSError:
        return True  # sin certeza no se alerta


# ───────────────────────── Plus 1: impacto en el grafo ─────────────────────────


def impact_footer(code_graph: CodeKnowledgeGraph | None, rel: str, *, for_write: bool = False) -> str:
    """``[Impacto (grafo)] ...``: quien usa ``rel`` y que tests lo cubren, en una linea.

    ``rel`` es la ruta del grafo (relativa al proyecto). Cadena vacia si el grafo
    no esta listo o esta truncado, si ``rel`` no es un modulo suyo o si no hay
    dependientes ni tests. Tras escribir (``for_write``) el texto se orienta a la
    accion: revisar callers y correr los tests sugeridos.
    """
    if code_graph is None:
        return ""
    try:
        report = code_graph.try_impact_surface(rel)
    except Exception:  # noqa: BLE001 - el grafo es un acelerador, nunca un requisito
        return ""
    if report is None or report.truncated:
        return ""
    tests = sorted({*report.affected_tests, *(path for path in report.direct_dependents if is_test_path(path))})
    dependents = [path for path in report.direct_dependents if path != rel and path not in tests]
    if not dependents and not tests:
        return ""
    risk = f"riesgo {report.risk_level.value.upper()}"
    if for_write:
        first = f"revisa los dependientes: {_join_limited(dependents)}" if dependents else "sin dependientes directos"
        second = f"tests sugeridos para run_tests: {_join_limited(tests)}" if tests else "sin tests asociados"
    else:
        noun = "dependiente directo" if len(dependents) == 1 else "dependientes directos"
        first = f"{len(dependents)} {noun}: {_join_limited(dependents)}" if dependents else "sin dependientes directos"
        second = f"tests: {_join_limited(tests)}" if tests else "sin tests asociados"
    return f"[Impacto (grafo)] {first} | {second} | {risk}"


def _join_limited(items: list[str]) -> str:
    shown = ", ".join(items[:_MAX_FOOTER_ITEMS])
    return f"{shown} (+{len(items) - _MAX_FOOTER_ITEMS})" if len(items) > _MAX_FOOTER_ITEMS else shown


# ───────────────────────── Plus 2: memoria operativa por archivo ─────────────────────────


def operational_memory_footer(memory: OperationalMemory | None, rel: str) -> str:
    """Fallos previos conocidos de ``rel`` y el arreglo que funciono, en hasta 4 lineas.

    Lee ``OperationalMemory`` (textos ya redactados al guardarse). Cadena vacia si
    no hay nada vigente de ese archivo. El arreglo sale de ``RepairPattern``: el
    ``successful_fix_summary`` de ``FailurePattern`` casi siempre esta vacio.
    """
    if memory is None:
        return ""
    try:
        snapshot = memory.snapshot()
    except Exception:  # noqa: BLE001 - la memoria es una ayuda
        return ""
    from nexo.operational_memory import _is_expired

    key = rel.replace("\\", "/").strip().strip("/")  # igual que OperationalMemory._normalize_path
    now = datetime.now(timezone.utc)
    failures = sorted(
        (
            pattern
            for pattern in snapshot.failure_patterns
            if pattern.status == "active"
            and pattern.module_path == key
            and not _is_expired(pattern.last_seen, pattern.expires_after_days, now)
        ),
        key=lambda pattern: (-pattern.frequency, -pattern.failed_fix_count, pattern.error_signature),
    )[:_MAX_MEMORY_FAILURES]
    repair = max(
        (
            pattern
            for pattern in snapshot.repair_patterns
            if pattern.status == "active"
            and pattern.tests_passed
            and pattern.module_path == key
            and not _is_expired(pattern.last_seen, pattern.expires_after_days, now)
        ),
        key=lambda pattern: pattern.last_seen,
        default=None,
    )
    if not failures and repair is None:
        return ""
    lines = ["[Memoria del archivo] fallos previos conocidos:" if failures else "[Memoria del archivo]"]
    for pattern in failures:
        rollback = f", rollback {pattern.failed_fix_count}" if pattern.failed_fix_count else ""
        stable = ", estable" if pattern.stable else ""
        fix = f" -> arreglo: {_clip(pattern.successful_fix_summary)}" if pattern.successful_fix_summary else ""
        lines.append(f"  - {_clip(pattern.error_signature)} ({pattern.frequency}x{rollback}{stable}){fix}")
    if repair is not None:
        lines.append(f"  arreglo que funciono: {_clip(repair.change_type)}, {repair.attempts} intento(s), tests verdes")
    return "\n".join(lines)


def _clip(text: str) -> str:
    return " ".join(text.split())[:_MAX_MEMORY_TEXT]


# ───────────────────────── gancho unico del registry ─────────────────────────


def apply_observation_hints(
    registry: AgentToolRegistry, name: str, kwargs: dict[str, object], result: ToolResult, source: str
) -> ToolResult:
    """``result`` con las pistas que correspondan a la tool; el original si no hay.

    Gancho unico de ``AgentToolRegistry.execute``: se llama con el resultado ya
    registrado como evidencia (el ledger guarda lo que hizo la tool, no el
    comentario del arnes). Tras escribir: aviso de sintaxis, impacto y memoria del
    archivo. Al leer (lectura completa o ventana desde la linea 1): impacto y
    memoria. Tras ``run_tests`` alimenta la memoria operativa (2c) sin tocar el
    resultado.
    """
    if source not in AGENT_HINT_SOURCES:
        return result
    try:
        if name in WRITE_TOOLS and result.ok:
            hinted = _with_write_hints(registry, kwargs, result)
            _best_effort(_track_write, registry, result, source)
            return hinted
        if name == "read_file" and result.ok:
            return _with_read_hints(registry, kwargs, result)
        if name in TEST_TOOLS:
            _best_effort(_track_tests, registry, result, source)
    except Exception:  # noqa: BLE001 - una pista nunca tumba la tool
        return result
    return result


def _best_effort(func: Callable[..., None], *args: object) -> None:
    try:
        func(*args)
    except Exception:  # noqa: BLE001 - la memoria operativa nunca altera la tool
        return


def _with_write_hints(registry: AgentToolRegistry, kwargs: dict[str, object], result: ToolResult) -> ToolResult:
    written = str(result.artifacts.get("path") or "")
    if not written:
        return result
    abs_path = Path(written)
    shown = str(kwargs.get("path") or "").replace("\\", "/") or abs_path.name
    root = _import_root(registry, abs_path)
    started = perf_counter()
    alert = post_write_diagnostics(abs_path, shown, project_root=root)
    elapsed_ms = (perf_counter() - started) * 1000
    footers = _footers(registry, abs_path, for_write=True)
    _best_effort(_announce, registry, result.name, alert, footers)
    hinted = _append_hints(result, alert, footers)
    if result.name == "multi_edit_file":
        return replace(hinted, artifacts={**hinted.artifacts, "diagnostics_ms": round(elapsed_ms, 3)})
    return hinted


def _with_read_hints(registry: AgentToolRegistry, kwargs: dict[str, object], result: ToolResult) -> ToolResult:
    if kwargs.get("start_line") not in (None, 1):
        return result  # una ventana intermedia no repite el pie de cada ventana
    absolute = str(result.artifacts.get("absolute_path") or "")
    if not absolute:
        return result
    footers = _footers(registry, Path(absolute), for_write=False)
    _best_effort(_announce, registry, result.name, "", footers)
    return _append_hints(result, "", footers)


def _announce(registry: AgentToolRegistry, tool: str, alert: str, footers: list[str]) -> None:
    """Evento ``observation_hint`` con las CLASES de pista dadas al modelo (nunca su texto)."""
    bus = getattr(registry, "event_bus", None)
    if bus is None:
        return
    kinds: list[str] = []
    if alert.startswith("[Alerta import]"):
        kinds.append("import_alert")
    elif alert:
        kinds.append("syntax_alert")
        if "[Alerta import]" in alert:
            kinds.append("import_alert")
    kinds.extend("impact" if footer.startswith("[Impacto") else "memory" for footer in footers)
    if not kinds:
        return
    from nexo.event_bus import AgentEvent

    bus.emit(
        AgentEvent(event_type=HINT_EVENT, source="tool_observation_hints", payload={"tool_name": tool, "kinds": kinds})
    )


def _footers(registry: AgentToolRegistry, abs_path: Path, *, for_write: bool) -> list[str]:
    rel = _project_relative(registry, abs_path)
    if not rel:
        return []
    footers = (
        impact_footer(getattr(registry, "code_graph", None), rel, for_write=for_write),
        operational_memory_footer(getattr(registry, "operational_memory", None), rel),
    )
    return [footer for footer in footers if footer]


def _project_relative(registry: AgentToolRegistry, abs_path: Path) -> str:
    """Ruta relativa al proyecto activo (la clave del grafo y de la memoria); vacia
    si el archivo no esta en el, p.ej. en una conversacion sin proyecto."""
    try:
        root = Path(registry.project_context.profile.root_path).resolve()
        return abs_path.resolve().relative_to(root).as_posix()
    except (AttributeError, TypeError, ValueError, OSError):
        return ""


def _import_root(registry: AgentToolRegistry, abs_path: Path) -> Path | None:
    """Raiz contra la que resuelven los imports del archivo: la carpeta de trabajo
    (proyecto, principal o adicional) que lo contiene. Con scope de conversacion
    ``project_context.profile.root_path`` es el scratch, no el codigo del usuario."""
    try:
        resolved = registry.filesystem_scope_resolver.resolve(abs_path)
    except Exception:  # noqa: BLE001 - sin raiz solo se comprueba la sintaxis
        return None
    if resolved.location in (FilesystemLocation.EXTERNAL, FilesystemLocation.SCRATCH):
        return None
    return resolved.authorization_root


def _append_hints(result: ToolResult, alert: str, footers: list[str]) -> ToolResult:
    parts = [part for part in (alert, *footers) if part]
    if not parts:
        return result
    base = str(result.output)
    separator = "" if not base or base.endswith("\n") else "\n"  # el contenido de un archivo ya suele acabar en \n
    output = base + separator + "\n".join(parts)
    artifacts = dict(result.artifacts)
    if alert:
        artifacts["post_write_diagnostics"] = alert
    if footers:
        artifacts["observation_footers"] = list(footers)
    return replace(result, output=output, artifacts=artifacts)


# ───────────────────────── 2c: memoria operativa desde el chat ─────────────────────────


def _track_write(registry: AgentToolRegistry, result: ToolResult, source: str) -> None:
    tracker, memory = _turn_memory(registry, source)
    if tracker is None or memory is None:
        return
    rel = _project_relative(registry, Path(str(result.artifacts.get("path") or "")))
    if rel and not is_test_path(rel):
        tracker.note_write(_conversation_key(registry), rel)


def _track_tests(registry: AgentToolRegistry, result: ToolResult, source: str) -> None:
    tracker, memory = _turn_memory(registry, source)
    if tracker is None or memory is None:
        return
    record_test_outcome(
        memory,
        tracker,
        _conversation_key(registry),
        status=result.status,
        returncode=result.artifacts.get("returncode"),
        output=str(result.output),
        skipped=bool(result.artifacts.get("skipped")),
    )


def _turn_memory(registry: AgentToolRegistry, source: str) -> tuple[TurnEditTracker | None, OperationalMemory | None]:
    if source not in TURN_MEMORY_SOURCES or not turn_memory_enabled():
        return None, None
    return getattr(registry, "turn_edit_tracker", None), getattr(registry, "operational_memory", None)


def _conversation_key(registry: AgentToolRegistry) -> str:
    try:
        return str(getattr(registry.filesystem_scope_resolver.conversation_scope, "conversation_id", "") or "")
    except Exception:  # noqa: BLE001 - sin scope todo cae en la misma clave
        return ""
