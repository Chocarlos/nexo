"""Ventana de lectura AST-aware para la tool read_file del loop nativo.

Presentacion (numeracion, encabezados, pies) y conciencia AST de Python:
expandir el rango hasta cerrar la funcion o clase que quedo cortada y resumir
los simbolos llamados o importados en el bloque leido.

Decision (pjm #0218): el AST sale de ``ast.parse`` directo del archivo que se
esta leyendo, no del grafo de codigo. ``GraphNode`` no tiene ``end_line``, el
grafo puede quedar desactualizado justo cuando el propio loop edita archivos
a mitad de turno, y parsear un archivo acotado cuesta microsegundos frente a
la llamada de red que esta lectura ahorra. El grafo sigue siendo el
acelerador de las tools de navegacion; aqui manda la version fresca.

Todo es best-effort y fail-closed a la lectura exacta que pidio el modelo:
cualquier fallo de parseo o presupuesto deja el rango intacto.
"""

from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from nexo.context_items import ExtractionStatus
from nexo.filesystem_scope import MutationPathChangedError, open_guarded_parent
from nexo.multi_edit import MAX_EDIT_FILE_BYTES
from nexo.redaction import redact_sensitive_text

if TYPE_CHECKING:
    from nexo.file_extraction import PathFileExtractionResult

# Fuente Python mayor que esto no se parsea (limite de coste, no de memoria).
MAX_PY_SOURCE_BYTES = 512 * 1024
# Distancia maxima (en lineas, exclusive) hasta el cierre del nodo para
# auto-expandir el rango: "a menos de 20 lineas del cierre".
EXPANSION_MAX_DISTANCE = 20
# Tope de simbolos del pie de bloque.
FOOTER_MAX_SYMBOLS = 12

_PY_BLOCK_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def render_numbered_lines(lines: list[str], start_line: int, *, anchors: list[str] | None = None) -> str:
    """Numeracion compacta; las anclas opcionales identifican las lineas completas."""
    return "\n".join(
        f"{start_line + index:>5}{f'|{anchors[index]}' if anchors is not None else ''}: {line}"
        for index, line in enumerate(lines)
    )


def format_range_header(start: int, end: int, total: int | None) -> str:
    if total is None:
        return f"[Lineas {start}-{end}]"
    return f"[Lineas {start}-{end} de {total}]"


def format_truncation_footer(last_line: int, total: int | None) -> str:
    if total is None:
        return f"[Archivo truncado en linea {last_line}. Usa start_line/end_line para leer el resto]"
    return f"[Archivo truncado en linea {last_line} de {total}. Usa start_line/end_line para leer el resto]"


def read_py_source(path: Path) -> str | None:
    """Lee la fuente a parsear; None si no existe, falla la lectura o excede
    el presupuesto de bytes (el llamador sigue sin expansion)."""
    try:
        if path.stat().st_size > MAX_PY_SOURCE_BYTES:
            return None
        with path.open("rb") as handle:
            content = handle.read(MAX_PY_SOURCE_BYTES + 1)
        if len(content) > MAX_PY_SOURCE_BYTES:
            return None
        return content.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    except OSError:
        return None


def _parse(source: str) -> ast.Module | None:
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return None


def _innermost_block(tree: ast.Module, line: int) -> ast.AST | None:
    """Nodo FunctionDef/AsyncFunctionDef/ClassDef mas interno que envuelve ``line``."""
    best: ast.AST | None = None
    best_span = -1
    for node in ast.walk(tree):
        if not isinstance(node, _PY_BLOCK_NODES):
            continue
        end = getattr(node, "end_lineno", None)
        if end is None or not (node.lineno <= line <= end):
            continue
        span = end - node.lineno
        if best is None or span < best_span:
            best, best_span = node, span
    return best


def expand_py_end_line(source: str, start_line: int, end_line: int, max_chars: int) -> tuple[int, str]:
    """Expande ``end_line`` hasta cerrar el bloque que envuelve esa linea.

    Solo si faltan menos de ``EXPANSION_MAX_DISTANCE`` lineas para el cierre y
    el slice expandido sigue cabiendo en ``max_chars``. Devuelve
    ``(end_line_final, nota)``; sin expansion la nota es vacia.
    """
    tree = _parse(source)
    if tree is None:
        return end_line, ""
    node = _innermost_block(tree, end_line)
    node_end = getattr(node, "end_lineno", None) if node is not None else None
    if node_end is None:
        return end_line, ""
    distance = int(node_end) - end_line
    if distance <= 0 or distance >= EXPANSION_MAX_DISTANCE:
        return end_line, ""
    lines = source.splitlines()
    if len("\n".join(lines[start_line - 1 : int(node_end)])) > max_chars:
        return end_line, ""
    kind = "class" if isinstance(node, ast.ClassDef) else "def"
    name = getattr(node, "name", "")
    return int(node_end), f"[Expandido hasta linea {int(node_end)} para cerrar {kind} {name}]"


def _call_name(func: ast.expr) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        base = _call_name(func.value)
        return f"{base}.{func.attr}" if base else func.attr
    return ""


def py_block_symbols_footer(source: str, start_line: int, end_line: int) -> str:
    """Pie de maximo dos lineas con los simbolos llamados o importados en el
    rango; vacio si no hay nada que resumir o la fuente no parsea."""
    tree = _parse(source)
    if tree is None:
        return ""
    calls: list[str] = []
    imports: list[str] = []
    for node in ast.walk(tree):
        lineno = getattr(node, "lineno", None)
        if lineno is None or not (start_line <= lineno <= end_line):
            continue
        if isinstance(node, ast.Call):
            name = _call_name(node.func)
            if name:
                calls.append(name)
        elif isinstance(node, ast.Import):
            imports.extend(alias.asname or alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.extend(alias.asname or alias.name for alias in node.names)
    parts: list[str] = []
    unique_calls = [name for i, name in enumerate(calls) if name not in calls[:i]]
    unique_imports = [name for i, name in enumerate(imports) if name not in imports[:i]]
    if unique_calls:
        parts.append("llama a: " + ", ".join(unique_calls[:FOOTER_MAX_SYMBOLS]))
    if unique_imports:
        parts.append("importa: " + ", ".join(unique_imports[:FOOTER_MAX_SYMBOLS]))
    if not parts:
        return ""
    return "[Simbolos del bloque] " + " | ".join(parts)


def validate_read_window(start_line: int | None, end_line: int | None) -> None:
    """Fence propia de la ventana: 1-based inclusiva, se pide completa."""
    if start_line is None and end_line is None:
        return
    if start_line is None or end_line is None:
        raise ValueError("start_line y end_line se requieren juntos")
    for name, value in (("start_line", start_line), ("end_line", end_line)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{name} debe ser entero")
        if value < 1:
            raise ValueError(f"{name} debe ser >= 1")
    if end_line < start_line:
        raise ValueError("end_line debe ser >= start_line")


def render_read_window(extraction: PathFileExtractionResult, *, ast_note: str, py_source: str | None) -> str:
    """Salida numerada de una lectura por rango: encabezado, nota de expansion
    AST opcional, cuerpo numerado y pie de simbolos del bloque."""
    total = extraction.total_lines
    window_start = int(extraction.start_line or 0)
    window_end = int(extraction.end_line or 0)
    if window_end < window_start:
        known = f"tiene {total} lineas" if total is not None else "esta vacio o no pudo contarse"
        return f"[El archivo {known}; start_line {window_start} esta mas alla del final]"
    lines = extraction.text.split("\n") if extraction.text else []
    notes = [format_range_header(window_start, window_end, total)]
    if ast_note:
        notes.append(ast_note)
    body = render_numbered_lines(lines, window_start)
    footers: list[str] = []
    if extraction.extraction_status == ExtractionStatus.TRUNCATED.value:
        footers.append("[Rango recortado por el presupuesto de caracteres; pide un rango mas corto]")
    if py_source is not None:
        symbols = py_block_symbols_footer(py_source, window_start, window_end)
        if symbols:
            footers.append(symbols)
    sections = [line for line in ("\n".join(notes), body, "\n".join(footers)) if line]
    return "\n".join(sections)


_MAX_ANCHORED_LINES = 100
_CONTEXT_LINE_CHARS = 160


@dataclass(frozen=True)
class EditReadSnapshot:
    source: str
    sha256: str

    @property
    def lines(self) -> list[str]:
        return self.source.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def read_edit_snapshot(path: Path) -> EditReadSnapshot | None:
    """Read a single bounded UTF-8 snapshot for both display and edit precondition."""
    try:
        root = Path(path.anchor)
        with open_guarded_parent(root, path.relative_to(root).as_posix()) as guard:
            raw = guard.read_bytes(max_bytes=MAX_EDIT_FILE_BYTES)
        if b"\x00" not in raw:
            return EditReadSnapshot(raw.decode("utf-8"), hashlib.sha256(raw).hexdigest())
    except (OSError, ValueError, MutationPathChangedError):
        pass
    return None


def _line_anchor(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8")).hexdigest()[:10]


def render_anchored_read(extraction: PathFileExtractionResult, snapshot: EditReadSnapshot) -> str | None:
    if extraction.extractor != "text" or extraction.sensitive_category:
        return None
    start_line = extraction.start_line or 1
    visible = extraction.text
    if extraction.start_line is None and extraction.extraction_status == ExtractionStatus.TRUNCATED.value:
        visible = visible.removesuffix("\n\n[contenido truncado]")
    if not visible:
        return None
    visible_lines = visible.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    source_lines = snapshot.lines[start_line - 1 : start_line - 1 + len(visible_lines)]
    if len(source_lines) != len(visible_lines) or source_lines[:-1] != visible_lines[:-1]:
        return None
    truncated = extraction.extraction_status == ExtractionStatus.TRUNCATED.value
    if not source_lines or not (
        source_lines[-1] == visible_lines[-1] or (truncated and source_lines[-1].startswith(visible_lines[-1]))
    ):
        return None
    if not truncated and extraction.start_line is None and len(visible_lines) != len(snapshot.lines):
        return None
    count = min(len(visible_lines), _MAX_ANCHORED_LINES)
    body = render_numbered_lines(
        visible_lines[:count], start_line, anchors=[_line_anchor(line) for line in source_lines[:count]]
    )
    note = ""
    if count < len(visible_lines) or extraction.extraction_status == ExtractionStatus.TRUNCATED.value:
        note = f"\n{format_truncation_footer(start_line + count - 1, extraction.total_lines)}"
    return f"{format_edit_digest(snapshot.sha256)}\n{body}{note}"


def format_edit_digest(value: str) -> str:
    # A full opaque string is redacted by the native observation path. Display fixed groups
    # so the model sees the complete digest without an exception to the free-text redactor.
    groups = " ".join(value[index : index + 8] for index in range(0, len(value), 8))
    return f"[SHA-256 (une los grupos): {groups}]"


def search_match_context(path: Path, query: str, context: int | None, *, anchors: bool) -> dict[str, object]:
    snapshot = read_edit_snapshot(path)
    if snapshot is None:
        return {}
    lines = snapshot.lines
    folded = query.casefold()
    match = next((index for index, line in enumerate(lines) if folded in line.casefold()), None)
    if match is None:
        return {}
    width = context or 0
    start = max(0, match - width)
    selected = lines[start : match + width + 1]
    rendered = render_numbered_lines(
        [redact_sensitive_text(line, _CONTEXT_LINE_CHARS) for line in selected],
        start + 1,
        anchors=[_line_anchor(line) for line in selected] if anchors else None,
    )
    details: dict[str, object] = {"matched_line": match + 1, "context": rendered}
    if path.suffix.casefold() == ".py":
        tree = _parse(snapshot.source)
        node = _innermost_block(tree, match + 1) if tree is not None else None
        if isinstance(node, _PY_BLOCK_NODES):
            details["symbol"] = redact_sensitive_text(node.name, _CONTEXT_LINE_CHARS)
    if anchors:
        details["expected_sha256"] = snapshot.sha256
    return details
