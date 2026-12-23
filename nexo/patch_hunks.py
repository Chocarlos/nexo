"""Agrupacion de bloques (hunks) compartida por cliente y servidor.

El diff que ve el cliente se genera con ``splitlines()`` (sin finales de linea);
el servidor restaura por ``hunk_index``. Ambos lados DEBEN agrupar con la misma
funcion para que el indice apunte al mismo bloque aunque cambie CRLF/LF o el
salto de linea final.
"""

from __future__ import annotations

from collections.abc import Iterator
from difflib import SequenceMatcher, unified_diff

HUNK_CONTEXT = 3
# Limite de caracteres del diff que el bridge publica en turn.details (lo recorta y censura).
DIFF_CHAR_LIMIT = 20000
_FNV_OFFSET = 0xCBF29CE484222325
_FNV_PRIME = 0x100000001B3
_MASK64 = 0xFFFFFFFFFFFFFFFF

Opcode = tuple[str, int, int, int, int]


def hunk_groups(before: str, after: str) -> list[list[Opcode]]:
    """Grupos de opcodes identicos a los de ``unified_diff(splitlines())``."""
    old, new = before.splitlines(), after.splitlines()
    return [list(group) for group in SequenceMatcher(None, old, new).get_grouped_opcodes(HUNK_CONTEXT)]


def _hunk_lines(group: list[Opcode], old: list[str], new: list[str]) -> Iterator[str]:
    for tag, old_start, old_end, new_start, new_end in group:
        if tag == "equal":
            for line in old[old_start:old_end]:
                yield " " + line
            continue
        if tag in {"replace", "delete"}:
            for line in old[old_start:old_end]:
                yield "-" + line
        if tag in {"replace", "insert"}:
            for line in new[new_start:new_end]:
                yield "+" + line


def fingerprint_lines(lines: list[str]) -> str:
    """Huella FNV-1a de 64 bits sobre UTF-8 de las lineas (prefijo de signo incluido) unidas por LF."""
    value = _FNV_OFFSET
    for byte in "\n".join(lines).encode("utf-8", "surrogatepass"):
        value = ((value ^ byte) * _FNV_PRIME) & _MASK64
    return f"{value:016x}"


def hunk_fingerprint(before: str, after: str, index: int) -> str:
    """Huella del bloque ``index`` tal como lo ve el cliente en el diff."""
    groups = hunk_groups(before, after)
    if not 0 <= index < len(groups):
        raise ValueError("hunk no disponible")
    return fingerprint_lines(list(_hunk_lines(groups[index], before.splitlines(), after.splitlines())))


def hunk_text(before: str, after: str, index: int) -> str:
    """Texto del bloque ``index`` tal como lo muestra el diff (sin censurar)."""
    groups = hunk_groups(before, after)
    if not 0 <= index < len(groups):
        raise ValueError("hunk no disponible")
    return "\n".join(_hunk_lines(groups[index], before.splitlines(), after.splitlines()))


def render_unified(before: str, after: str, *, fromfile: str, tofile: str) -> list[str]:
    """Diff unificado que el cliente muestra; sus bloques coinciden con ``hunk_groups``."""
    return list(
        unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile=fromfile,
            tofile=tofile,
            n=HUNK_CONTEXT,
            lineterm="",
        )
    )
