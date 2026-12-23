"""Edicion quirurgica con bloques SEARCH/REPLACE.

El modelo propone cambios sobre archivos existentes como bloques

    path=<ruta>
    <<<<<<< SEARCH
    lineas existentes
    =======
    lineas nuevas
    >>>>>>> REPLACE

Este modulo es PURO (sin disco, sin patcher): parsea los bloques y los aplica sobre un
texto con un matcher tolerante por niveles (exacto -> espacios/indentacion normalizados
-> anclas con SequenceMatcher). El patcher MATERIALIZA el resultado a contenido completo
contra disco ANTES de crear el PendingPatch, de modo que snapshot, gate AST, preview,
aprobaciones, rollback y payloads de bridge siguen viendo contenido completo.

Todo fallo de aplicacion produce un mensaje rico (lineas reales mas parecidas + sugerencia)
pensado para devolverse al modelo y que se autocorrija.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher

FUZZY_THRESHOLD = 0.85
AMBIGUITY_MARGIN = 0.05
MIN_FUZZY_LINES = 3
MIN_FUZZY_CHARS = 80
MAX_BLOCKS = 64
MAX_FUZZY_FILE_LINES = 20000
MAX_FUZZY_SEARCH_LINES = 400
MAX_FUZZY_CANDIDATES = 600
MAX_ANCHOR_FREQUENCY = 25
MIN_ANCHOR_CHARS = 4
FULL_SCAN_MAX_LINES = 4000
MIN_USEFUL_SIMILARITY = 0.35
SNIPPET_MAX_LINES = 14
SNIPPET_LINE_CHARS = 160

SURGICAL_FORMAT_INSTRUCTION = (
    "Para modificar un archivo existente entrega bloques SEARCH/REPLACE quirurgicos, sin reescribir el archivo:\n"
    "path=<ruta relativa>\n"
    "<<<<<<< SEARCH\n"
    "<lineas existentes, copiadas literalmente con su indentacion>\n"
    "=======\n"
    "<lineas nuevas>\n"
    ">>>>>>> REPLACE\n"
    "Incluye en SEARCH solo las lineas necesarias mas 1-2 lineas de contexto que lo hagan unico; "
    "un bloque por cambio, en orden; para borrar codigo deja REPLACE vacio. "
    "Si el archivo es nuevo o el cambio es masivo, entrega el archivo completo marcado con `path=<ruta>`."
)

SURGICAL_FORMAT_HINT = (
    "Para archivos existentes prefiere bloques SEARCH/REPLACE quirurgicos "
    "(`path=<ruta>` + `<<<<<<< SEARCH` / `=======` / `>>>>>>> REPLACE`); "
    "si el archivo es nuevo o el cambio es masivo, entrega el archivo completo marcado con `path=<ruta>`."
)

_SEARCH_RE = re.compile(r"^\s*<{5,9}\s*SEARCH\s*$")
_DIVIDER_RE = re.compile(r"^\s*={5,9}\s*$")
_REPLACE_RE = re.compile(r"^\s*>{5,9}\s*REPLACE\s*$")
_FENCE_RE = re.compile(r"^`{3,}(?P<info>.*)$")
_INFO_PATH_RE = re.compile(r"(?:path|file|target)=([^\s]+)")
_PATH_LINE_RE = re.compile(r"^(?:path|file|target|archivo|ruta)\s*[:=]\s*(?P<value>\S.*)$", re.IGNORECASE)
_OPERATION_LINE_RE = re.compile(r"^(?:operation|operacion)\s*[:=]\s*(?P<value>\w+)$", re.IGNORECASE)
_NEW_PATH_LINE_RE = re.compile(r"^(?:new_path|nuevo_path|destino)\s*[:=]\s*(?P<value>\S.*)$", re.IGNORECASE)
_BARE_PATH_RE = re.compile(r"^[`*_#>\-\s]*(?P<value>[A-Za-z0-9_./\\@+~-]+\.[A-Za-z0-9]{1,8})[`*_:\s]*$")

_OPERATION_ALIASES = {
    "replace": "",
    "reemplazar": "",
    "edit": "",
    "update": "",
    "create": "create",
    "crear": "create",
    "delete": "delete",
    "borrar": "delete",
    "eliminar": "delete",
    "rename": "rename",
    "renombrar": "rename",
    "mover": "rename",
}
_MAX_HEADER_LINES = 6


class SurgicalEditError(ValueError):
    """Un bloque SEARCH/REPLACE no se pudo aplicar; el mensaje es apto para el modelo."""


@dataclass(frozen=True)
class SurgicalBlock:
    path: str
    search: str
    replace: str
    operation: str = ""  # "", "create", "delete" o "rename"
    new_path: str = ""
    line: int = 0  # linea (1-based) del marcador SEARCH en el texto original


@dataclass(frozen=True)
class BlockParse:
    blocks: tuple[SurgicalBlock, ...]
    errors: tuple[str, ...]


@dataclass(frozen=True)
class EditResult:
    text: str
    level: str  # "exacto", "normalizado" o "aproximado"
    score: float
    start_line: int  # 1-based
    end_line: int  # 1-based, inclusivo


@dataclass(frozen=True)
class MaterializedFile:
    path: str
    content: str
    operation: str  # "create", "replace", "delete" o "rename"
    new_path: str = ""
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class MaterializeOutcome:
    files: tuple[MaterializedFile, ...]
    errors: tuple[str, ...]


def has_surgical_markers(text: str) -> bool:
    """True si el texto contiene al menos un marcador de apertura SEARCH."""
    return any(_SEARCH_RE.match(line) for line in text.splitlines())


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def _clean_path_value(raw: str) -> str:
    return raw.strip().strip("`").strip().strip('"').strip("'").strip().replace("\\", "/")


def _join_block(lines: list[str]) -> str:
    return "".join(f"{line}\n" for line in lines)


def _split_block(text: str) -> list[str]:
    if not text:
        return []
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _resolve_header(lines: list[str], start: int, floor: int) -> tuple[str, str, str]:
    """Busca path/operation/new_path en las lineas inmediatamente anteriores al marcador."""
    path = operation = new_path = ""
    seen = 0
    index = start - 1
    while index > floor and seen < _MAX_HEADER_LINES:
        raw = lines[index].strip()
        index -= 1
        if not raw:
            continue
        seen += 1
        fence = _FENCE_RE.match(raw)
        if fence:
            info_path = _INFO_PATH_RE.search(fence.group("info"))
            if info_path and not path:
                path = _clean_path_value(info_path.group(1))
            continue
        op_match = _OPERATION_LINE_RE.match(raw)
        if op_match:
            operation = operation or op_match.group("value").lower()
            continue
        new_path_match = _NEW_PATH_LINE_RE.match(raw)
        if new_path_match:
            new_path = new_path or _clean_path_value(new_path_match.group("value"))
            continue
        path_match = _PATH_LINE_RE.match(raw)
        if path_match:
            path = path or _clean_path_value(path_match.group("value"))
            continue
        bare = _BARE_PATH_RE.match(raw)
        if bare:
            path = path or _clean_path_value(bare.group("value"))
            continue
        break
    return path, operation, new_path


def _only_trivial_between(lines: list[str], start: int, stop: int) -> bool:
    for line in lines[start + 1 : stop]:
        stripped = line.strip()
        if stripped and not _FENCE_RE.match(stripped):
            return False
    return True


def parse_surgical_blocks(text: str) -> BlockParse:
    """Extrae los bloques SEARCH/REPLACE de una respuesta, independiente de los fences."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[SurgicalBlock] = []
    errors: list[str] = []
    prev_end = -1
    prev_path = ""
    index = 0
    while index < len(lines):
        if not _SEARCH_RE.match(lines[index]):
            index += 1
            continue
        start = index
        divider: int | None = None
        end: int | None = None
        scan = start + 1
        broken = ""
        while scan < len(lines):
            line = lines[scan]
            if divider is None and _DIVIDER_RE.match(line):
                divider = scan
            elif _REPLACE_RE.match(line):
                if divider is None:
                    broken = 'falta la linea "=======" entre SEARCH y REPLACE'
                else:
                    end = scan
                break
            elif _SEARCH_RE.match(line):
                broken = "otro SEARCH abre antes de cerrar el bloque anterior"
                break
            scan += 1
        if end is None or divider is None:
            reason = broken or 'falta cerrar el bloque con ">>>>>>> REPLACE"'
            errors.append(f"Bloque SEARCH/REPLACE mal formado (linea {start + 1}): {reason}.")
            index = max(scan, start + 1)
            continue
        if len(blocks) >= MAX_BLOCKS:
            errors.append(f"Demasiados bloques SEARCH/REPLACE (maximo {MAX_BLOCKS} por respuesta).")
            break
        path, raw_operation, new_path = _resolve_header(lines, start, prev_end)
        if not path and prev_path and prev_end >= 0 and _only_trivial_between(lines, prev_end, start):
            path = prev_path
        if not path:
            errors.append(
                f"Bloque SEARCH/REPLACE sin ruta (linea {start + 1}): antepone `path=<ruta>` justo antes de SEARCH."
            )
            index = end + 1
            prev_end = end
            continue
        operation = ""
        if raw_operation:
            if raw_operation not in _OPERATION_ALIASES:
                errors.append(f"Operacion no soportada en el bloque de {path} (linea {start + 1}): {raw_operation}.")
                index = end + 1
                prev_end = end
                continue
            operation = _OPERATION_ALIASES[raw_operation]
        blocks.append(
            SurgicalBlock(
                path=path,
                search=_join_block(lines[start + 1 : divider]),
                replace=_join_block(lines[divider + 1 : end]),
                operation=operation,
                new_path=new_path,
                line=start + 1,
            )
        )
        prev_end = end
        prev_path = path
        index = end + 1
    return BlockParse(blocks=tuple(blocks), errors=tuple(errors))


# ---------------------------------------------------------------------------
# Matcher
# ---------------------------------------------------------------------------


def _norm(line: str) -> str:
    return " ".join(line.split())


def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip(" \t"))]


def _first_content(lines: list[str]) -> str | None:
    return next((line for line in lines if line.strip()), None)


def _trim_blank_edges(lines: list[str]) -> list[str]:
    start, stop = 0, len(lines)
    while start < stop and not lines[start].strip():
        start += 1
    while stop > start and not lines[stop - 1].strip():
        stop -= 1
    return lines[start:stop]


def _split_text(text: str) -> tuple[list[str], bool]:
    """Divide el texto en lineas sin perder la distincion de newline final."""
    if not text:
        return [], False
    trailing = text.endswith("\n")
    lines = text.split("\n")
    if trailing:
        lines.pop()
    return lines, trailing


def _join_text(lines: list[str], trailing: bool) -> str:
    if not lines:
        return ""
    return "\n".join(lines) + ("\n" if trailing else "")


def _find_exact(lines: list[str], needle: list[str]) -> list[int]:
    width = len(needle)
    first = needle[0]
    return [
        index
        for index in range(len(lines) - width + 1)
        if lines[index] == first and lines[index : index + width] == needle
    ]


def _find_normalized(norm_lines: list[str], norm_needle: list[str]) -> list[int]:
    width = len(norm_needle)
    first = norm_needle[0]
    return [
        index
        for index in range(len(norm_lines) - width + 1)
        if norm_lines[index] == first and norm_lines[index : index + width] == norm_needle
    ]


def _reindent(replace_lines: list[str], search_lines: list[str], file_lines: list[str]) -> list[str]:
    """Traslada la diferencia de indentacion entre lo buscado y lo hallado al REPLACE."""
    search_first = _first_content(search_lines)
    file_first = _first_content(file_lines)
    if search_first is None or file_first is None:
        return replace_lines
    search_indent, file_indent = _indent(search_first), _indent(file_first)
    if search_indent == file_indent:
        return replace_lines
    if len(search_lines) == len(file_lines):
        # Delta consistente en todo el bloque; si no, no se toca el REPLACE.
        for search_line, file_line in zip(search_lines, file_lines, strict=True):
            if not search_line.strip():
                continue
            if _indent(file_line) != _indent(search_line).replace(search_indent, file_indent, 1):
                return replace_lines
    if file_indent.startswith(search_indent):
        extra = file_indent[len(search_indent) :]
        return [extra + line if line.strip() else line for line in replace_lines]
    if search_indent.startswith(file_indent):
        drop = search_indent[len(file_indent) :]
        return [line[len(drop) :] if line.startswith(drop) else line for line in replace_lines]
    return replace_lines


@dataclass(frozen=True)
class _Candidate:
    score: float
    start: int
    width: int

    @property
    def stop(self) -> int:
        return self.start + self.width


def _overlaps(left: _Candidate, right: _Candidate) -> bool:
    return left.start < right.stop and right.start < left.stop


def _candidate_windows(norm_lines: list[str], norm_needle: list[str], *, full_scan: bool) -> list[tuple[int, int]]:
    """Ventanas (inicio, ancho) donde vale la pena puntuar; ancladas en lineas distintivas."""
    total = len(norm_lines)
    width = len(norm_needle)
    index: dict[str, list[int]] = {}
    for position, line in enumerate(norm_lines):
        if len(line) >= MIN_ANCHOR_CHARS:
            index.setdefault(line, []).append(position)
    windows: dict[tuple[int, int], None] = {}
    anchors = [
        (offset, line)
        for offset, line in enumerate(norm_needle)
        if len(line) >= MIN_ANCHOR_CHARS and line in index and len(index[line]) <= MAX_ANCHOR_FREQUENCY
    ]
    anchors.sort(key=lambda item: len(index[item[1]]))
    sizes = (width, width - 1, width + 1) if width >= 4 else (width,)
    for offset, line in anchors:
        for position in index[line]:
            start = position - offset
            for size in sizes:
                if size < 1 or start < 0 or start + size > total:
                    continue
                windows[(start, size)] = None
                if len(windows) >= MAX_FUZZY_CANDIDATES:
                    return list(windows)
    if full_scan and not windows and total <= FULL_SCAN_MAX_LINES and width <= total:
        for start in range(total - width + 1):
            windows[(start, width)] = None
    return list(windows)


def _score_windows(
    norm_lines: list[str], norm_needle: list[str], windows: list[tuple[int, int]], *, floor: float
) -> list[_Candidate]:
    matcher = SequenceMatcher(None, autojunk=False)
    matcher.set_seq2("\n".join(norm_needle))
    scored: list[_Candidate] = []
    for start, size in windows:
        matcher.set_seq1("\n".join(norm_lines[start : start + size]))
        if matcher.real_quick_ratio() < floor or matcher.quick_ratio() < floor:
            continue
        score = matcher.ratio()
        if score >= floor:
            scored.append(_Candidate(score=score, start=start, width=size))
    scored.sort(key=lambda item: (-item.score, item.start))
    return scored


def _distinct(candidates: list[_Candidate]) -> list[_Candidate]:
    """Quita candidatos que se solapan con otro de mayor score."""
    kept: list[_Candidate] = []
    for candidate in candidates:
        if not any(_overlaps(candidate, other) for other in kept):
            kept.append(candidate)
    return kept


def _line_numbers(starts: list[int], limit: int = 5) -> str:
    shown = ", ".join(str(start + 1) for start in starts[:limit])
    return shown + ("..." if len(starts) > limit else "")


def _ambiguous_message(path: str, starts: list[int]) -> str:
    return (
        f"SEARCH es ambiguo en {path}: coincide en {len(starts)} lugares (lineas {_line_numbers(starts)}). "
        "Agrega 1-2 lineas de contexto unicas antes o despues para que identifique un solo lugar."
    )


def _truncate(line: str) -> str:
    return line if len(line) <= SNIPPET_LINE_CHARS else line[: SNIPPET_LINE_CHARS - 3] + "..."


def describe_mismatch(
    path: str,
    lines: list[str],
    search_lines: list[str],
    *,
    redact: Callable[[str], str] | None = None,
    show_snippet: bool = True,
) -> str:
    """Mensaje rico cuando SEARCH no coincide: lineas reales del mejor candidato + sugerencia."""
    core = _trim_blank_edges(search_lines)
    head = _truncate(core[0].strip()) if core else ""
    message = [f"SEARCH no coincide con el contenido actual de {path}."]
    if head:
        message.append(f'El SEARCH recibido empieza por: "{redact(head) if redact else head}".')
    if not show_snippet:
        message.append(
            "Por ser una ruta sensible no se muestran lineas del archivo: vuelve a leerlo y copia el SEARCH literal."
        )
        return " ".join(message)
    best: _Candidate | None = None
    if core and lines and len(lines) <= MAX_FUZZY_FILE_LINES and len(core) <= MAX_FUZZY_SEARCH_LINES:
        norm_lines = [_norm(line) for line in lines]
        norm_needle = [_norm(line) for line in core]
        windows = _candidate_windows(norm_lines, norm_needle, full_scan=True)
        scored = _score_windows(norm_lines, norm_needle, windows, floor=0.0)
        best = scored[0] if scored else None
    if best is None or best.score < MIN_USEFUL_SIMILARITY:
        message.append(
            f"No hay lineas parecidas en {path}: verifica la ruta y el contenido actual, "
            "o entrega el archivo completo marcado con `path=<ruta>`."
        )
        return " ".join(message)
    first = max(0, best.start - 1)
    last = min(len(lines), best.stop + 1, first + SNIPPET_MAX_LINES)
    rendered = []
    for number in range(first, last):
        text = _truncate(lines[number])
        rendered.append(f"{number + 1:>5} | {redact(text) if redact else text}")
    message.append(f"Lineas reales mas parecidas (lineas {best.start + 1}-{best.stop}, similitud {best.score:.2f}):")
    return (
        " ".join(message)
        + "\n"
        + "\n".join(rendered)
        + "\nCopia el SEARCH literal desde esas lineas (misma indentacion y espacios) "
        "o entrega el archivo completo marcado con `path=<ruta>`."
    )


def apply_edit(
    text: str,
    search: str,
    replace: str,
    *,
    path: str = "archivo",
    redact: Callable[[str], str] | None = None,
    show_snippet: bool = True,
) -> EditResult:
    """Aplica un bloque SEARCH/REPLACE sobre `text`; devuelve el texto nuevo o lanza SurgicalEditError."""
    lines, trailing = _split_text(text)
    search_lines = _split_block(search)
    replace_lines = _split_block(replace)
    if not search_lines:
        raise SurgicalEditError(f"SEARCH vacio sobre {path}: solo se admite para crear archivos nuevos.")
    if not any(line.strip() for line in search_lines):
        raise SurgicalEditError(f"SEARCH solo contiene lineas en blanco: no identifica nada en {path}.")

    # Nivel 1: exacto, por lineas completas.
    spots = _find_exact(lines, search_lines)
    if len(spots) > 1:
        raise SurgicalEditError(_ambiguous_message(path, spots))
    if spots:
        start, width = spots[0], len(search_lines)
        new_lines = lines[:start] + replace_lines + lines[start + width :]
        return EditResult(_join_text(new_lines, trailing), "exacto", 1.0, start + 1, start + width)

    core_search = _trim_blank_edges(search_lines)
    core_replace = _trim_blank_edges(replace_lines)
    norm_needle = [_norm(line) for line in core_search]
    norm_lines = [_norm(line) for line in lines]

    # Nivel 2: espacios e indentacion normalizados.
    spots = _find_normalized(norm_lines, norm_needle)
    if len(spots) > 1:
        raise SurgicalEditError(_ambiguous_message(path, spots))
    if spots:
        start, width = spots[0], len(core_search)
        adjusted = _reindent(core_replace, core_search, lines[start : start + width])
        new_lines = lines[:start] + adjusted + lines[start + width :]
        return EditResult(_join_text(new_lines, trailing), "normalizado", 1.0, start + 1, start + width)

    # Nivel 3: anclas + SequenceMatcher. Un SEARCH corto cambia de significado con un solo token
    # (0.9 de similitud entre `return 1` y `return 999`), asi que solo se tolera en bloques con
    # contexto suficiente.
    fuzzy_eligible = len(core_search) >= MIN_FUZZY_LINES or sum(map(len, norm_needle)) >= MIN_FUZZY_CHARS
    if fuzzy_eligible and len(lines) <= MAX_FUZZY_FILE_LINES and len(core_search) <= MAX_FUZZY_SEARCH_LINES:
        windows = _candidate_windows(norm_lines, norm_needle, full_scan=False)
        scored = _distinct(_score_windows(norm_lines, norm_needle, windows, floor=FUZZY_THRESHOLD))
        if scored:
            best = scored[0]
            if len(scored) > 1 and best.score - scored[1].score < AMBIGUITY_MARGIN:
                raise SurgicalEditError(_ambiguous_message(path, sorted(item.start for item in scored)))
            adjusted = _reindent(core_replace, core_search, lines[best.start : best.stop])
            new_lines = lines[: best.start] + adjusted + lines[best.stop :]
            return EditResult(_join_text(new_lines, trailing), "aproximado", best.score, best.start + 1, best.stop)

    raise SurgicalEditError(describe_mismatch(path, lines, search_lines, redact=redact, show_snippet=show_snippet))


# ---------------------------------------------------------------------------
# Materializacion
# ---------------------------------------------------------------------------


def _block_label(block: SurgicalBlock) -> str:
    return f"bloque de la linea {block.line}" if block.line else "bloque"


def _note_for(path: str, block: SurgicalBlock, result: EditResult) -> str:
    where = f"lineas {result.start_line}-{result.end_line}"
    if result.level == "aproximado":
        return (
            f"{path}: {_block_label(block)} aplicado por coincidencia aproximada "
            f"(similitud {result.score:.2f}, {where})"
        )
    return f"{path}: {_block_label(block)} aplicado con espacios normalizados ({where})"


def materialize_blocks(
    blocks: tuple[SurgicalBlock, ...] | list[SurgicalBlock],
    *,
    read_text: Callable[[str], str | None],
    redact: Callable[[str], str] | None = None,
    show_snippet: Callable[[str], bool] | None = None,
) -> MaterializeOutcome:
    """Convierte bloques en archivos de contenido COMPLETO leyendo el estado actual del disco.

    `read_text(path)` devuelve el texto actual o None si el archivo no existe; puede lanzar
    UnicodeDecodeError/OSError, que se reportan como error del archivo. Los bloques de un mismo
    path se aplican en orden, cada uno sobre el resultado del anterior. Todo-o-nada por llamada:
    si hay errores el caller descarta los archivos.
    """
    groups: dict[str, list[SurgicalBlock]] = {}
    for block in blocks:
        groups.setdefault(block.path, []).append(block)
    files: list[MaterializedFile] = []
    errors: list[str] = []
    for path, group in groups.items():
        try:
            current = read_text(path)
        except UnicodeDecodeError:
            errors.append(f"{path}: el archivo no es UTF-8 legible; entrega el archivo completo con `path=<ruta>`.")
            continue
        except OSError as exc:
            errors.append(f"{path}: no se pudo leer el archivo ({exc.__class__.__name__}).")
            continue
        outcome = _materialize_group(
            path,
            group,
            current,
            redact=redact,
            show_snippet=show_snippet(path) if show_snippet else True,
        )
        if isinstance(outcome, str):
            errors.append(outcome)
        else:
            files.append(outcome)
    return MaterializeOutcome(files=tuple(files), errors=tuple(errors))


def _materialize_group(
    path: str,
    group: list[SurgicalBlock],
    current: str | None,
    *,
    redact: Callable[[str], str] | None,
    show_snippet: bool,
) -> MaterializedFile | str:
    operations = {block.operation for block in group if block.operation}
    if len(operations) > 1:
        return f"{path}: los bloques piden operaciones distintas ({', '.join(sorted(operations))})."
    operation = next(iter(operations), "")
    new_path = next((block.new_path for block in group if block.new_path), "")
    if new_path and operation != "rename":
        return f"{path}: new_path solo es valido con operation: rename."

    if operation == "delete":
        if any(block.search.strip() or block.replace.strip() for block in group):
            return f"{path}: operation: delete no admite contenido en SEARCH/REPLACE."
        if current is None:
            return f"{path}: no existe el archivo a borrar."
        return MaterializedFile(path=path, content="", operation="delete")

    if operation == "create" and current is not None:
        return f"{path}: el archivo ya existe; usa bloques SEARCH/REPLACE para modificarlo."
    if operation == "rename":
        if not new_path:
            return f"{path}: operation: rename requiere new_path."
        if current is None:
            return f"{path}: no existe el archivo a renombrar."

    text = current
    notes: list[str] = []
    edited = False
    for block in group:
        if not block.search.strip():
            if operation == "rename" and not block.replace.strip():
                continue  # rename puro: el bloque solo porta la operacion
            # SEARCH vacio: contenido inicial de un archivo nuevo (o vacio).
            if text is not None and text.strip():
                return (
                    f"{path}: SEARCH vacio solo se admite para archivos nuevos; el archivo ya tiene contenido "
                    f"({_block_label(block)}). Usa un SEARCH con las lineas existentes."
                )
            text = block.replace
            edited = True
            continue
        if text is None:
            return (
                f"{path}: no existe el archivo; para crearlo usa SEARCH vacio (o operation: create) "
                "o entrega el archivo completo con `path=<ruta>`."
            )
        try:
            result = apply_edit(
                text,
                block.search,
                block.replace,
                path=path,
                redact=redact,
                show_snippet=show_snippet,
            )
        except SurgicalEditError as exc:
            return f"{path} ({_block_label(block)}): {exc}"
        text = result.text
        edited = True
        if result.level != "exacto":
            notes.append(_note_for(path, block, result))

    if operation == "rename":
        return MaterializedFile(
            path=path,
            content=text if (edited and text is not None) else "",
            operation="rename",
            new_path=new_path,
            notes=tuple(notes),
        )
    if text is None:
        return f"{path}: el bloque no produjo contenido."
    if current is None:
        return MaterializedFile(path=path, content=text, operation="create", notes=tuple(notes))
    if text == current:
        return f"{path}: los bloques SEARCH/REPLACE no cambian nada (REPLACE igual a SEARCH)."
    return MaterializedFile(path=path, content=text, operation="replace", notes=tuple(notes))
